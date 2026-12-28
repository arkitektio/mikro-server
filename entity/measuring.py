"""Measurements: acquired data of a specimen, always filed under a MEASUREMENT event.

Only SPECIMEN kinds are measured. A structure is inside one: it is MARKED in the data
that measured its specimen, never measured itself. Analysis output (data with a derivation edge)
is never a measurement: it reaches the thing through what it was computed from.
"""

import datetime
from collections.abc import Callable
from typing import cast

from django.db.models import Count, IntegerField, OuterRef, Q, QuerySet, Subquery
from django.db.models.functions import Coalesce
from kante.types import Info

from core import models as core_models
from core.creation import CreationContext
from core.logic import graph as graph_logic
from core.logic import recording as recording_logic
from entity import ancestry, blinding, enums, features, models

MEASURES = enums.InstanceVerbChoices.MEASURES.value
MEASURABLE = frozenset({enums.KindCategoryChoices.SPECIMEN.value})

#: Places that are data: a link from one MEASURES; from a shape or a mask label it MARKS.
_DATA = frozenset(
    {
        "@mikro/arraydataset",
        "@mikro/tabledataset",
        "@mikro/sparsedataset",
        "@mikro/scalardataset",
        "@mikro/coordinateanchor",
    }
)

Data = (
    core_models.ArrayDataset
    | core_models.TableDataset
    | core_models.SparseDataset
    | core_models.ScalarDataset
)


def measurable(kind: models.EntityKind) -> bool:
    return kind.category in MEASURABLE


def data_of(name: str, fields: dict) -> Data | None:
    """The data a MEASURES source names: an anchor's container, or the scalar."""
    if name == "scalar":
        return fields["scalar"]
    anchor: core_models.CoordinateAnchor = fields["anchor"]
    return anchor.dataset or anchor.table or anchor.sparse


def derived(data: Data) -> bool:
    """Computed from other data: it has a derivation edge (a registration into a world is none)."""
    if isinstance(data, core_models.ArrayDataset):
        return bool(graph_logic.derivation_edges(data))
    system = data.coordinate_system
    return system is not None and bool(graph_logic.collection_derivation_edges(system))


def check(kind: models.EntityKind, name: str, fields: dict) -> None:
    """Refuse a MEASURES link to a kind that is not measured, or from data that was not acquired."""
    if not measurable(kind):
        raise ValueError(
            f"{kind.key} is a {kind.category}: only a SPECIMEN is measured. "
            "A structure is inside one: MARK it in the data that measured its specimen"
        )
    data = data_of(name, fields)
    if data is None:
        raise ValueError(
            "This anchor belongs to no data: a measurement is acquired data"
        )
    if derived(data):
        raise ValueError(
            f"'{data.name}' was computed from other data, so it measures nothing: "
            "it is about the thing through what it was computed from"
        )


def admits(place: features.Place) -> Callable[[models.EntityKind], bool]:
    """Which kinds a place may link to: any from a shape or mask label (MARKS), measurable ones from acquired data."""
    if place.identifier not in _DATA:
        return lambda kind: True
    row = place.row
    data = (
        data_of("anchor", {"anchor": row})
        if isinstance(row, core_models.CoordinateAnchor)
        else cast(Data, row)
    )
    if data is None or derived(data):
        return lambda kind: False
    return measurable


def check_recategorized(kind: models.EntityKind, category: str) -> None:
    """Refuse making a measured kind anything but a SPECIMEN."""
    if (
        category not in MEASURABLE
        and models.InstanceMention.objects.filter(
            entity__kind=kind, verb=MEASURES
        ).exists()
    ):
        raise ValueError(
            f"Its {kind.key}s are measured; it stays a SPECIMEN while they are"
        )


# --- events ---------------------------------------------------------------------------------

Span = tuple[datetime.datetime | None, datetime.datetime | None]


def window(name: str, fields: dict) -> Span:
    """When data was acquired, as its recording says; unknown otherwise."""
    if name != "anchor":
        return None, None
    return recording_logic.span_at(fields["anchor"])


def envelope(spans: list[Span]) -> Span:
    """The span every known one falls in; unknown when none is."""
    starts = [s for s, _ in spans if s is not None]
    ends = [t for t in (e or s for s, e in spans) if t is not None]
    return (min(starts) if starts else None, max(ends) if ends else None)


def _same_data(name: str, fields: dict) -> dict:
    """Mention fields naming the same data: the scalar, or any anchor of the container."""
    if name == "scalar":
        return {"scalar": fields["scalar"]}
    anchor: core_models.CoordinateAnchor = fields["anchor"]
    for field in ("dataset", "table", "sparse"):
        pk = getattr(anchor, f"{field}_id")
        if pk is not None:
            return {f"anchor__{field}_id": pk}
    return {"anchor": anchor}


def _measured_by(name: str, fields: dict) -> models.Event | None:
    """The measurement some of the same data is already from."""
    sibling = (
        models.InstanceMention.objects.filter(verb=MEASURES, **_same_data(name, fields))
        .exclude(event=None)
        .select_related("event")
        .first()
    )
    return None if sibling is None else sibling.event


def check_undated(name: str, fields: dict) -> None:
    """Refuse a time for data that has one, or that a measurement already has: that is where it is edited."""
    event = _measured_by(name, fields)
    if event is not None:
        raise ValueError(
            f"This data is from measurement {event.pk} already: say there when it was taken"
        )
    start, _ = window(name, fields)
    if start is not None:
        raise ValueError(
            f"Its recording says when it was taken ({start:%Y-%m-%d %H:%M}): leave `start` out"
        )


def event_for(
    info: Info, name: str, fields: dict, taken: Span = (None, None)
) -> models.Event:
    """The measurement acquired data is from: the one its other data is from, else a new one over its window, or when it was ``taken``."""
    event = _measured_by(name, fields)
    if event is not None:
        return event
    start, end = window(name, fields) if taken[0] is None else taken
    ctx = CreationContext.from_info(info)
    return models.Event.objects.create(
        organization=ctx.organization,
        category=enums.EventCategoryChoices.MEASUREMENT.value,
        start=start,
        end=end,
        creator=ctx.user,
    )


def _measures(info: Info) -> QuerySet[models.InstanceMention]:
    """Live MEASURES mentions of live entities by MEASUREMENTs the caller may see."""
    return (
        models.InstanceMention.objects.filter(  # `objects` leaves trashed mentions out
            verb=MEASURES,
            event__category=enums.EventCategoryChoices.MEASUREMENT.value,
            entity__trash__isnull=True,
        ).exclude(event_id__in=blinding.view_of(info).hidden_events)
    )


def measured_q(
    info: Info,
    prefix: str = "",
    after: datetime.datetime | None = None,
    before: datetime.datetime | None = None,
) -> Q:
    """Entities measured, themselves or a part of them; with a bound, by one measurement started inside it."""
    found = _measures(info)
    if after is not None:
        found = found.filter(event__start__gte=after)
    if before is not None:
        found = found.filter(event__start__lte=before)
    return Q(**{f"{prefix}pk__in": ancestry.ancestors(found.values("entity_id"))})


def last_measured_expression(info: Info, prefix: str = "") -> Subquery:
    """When each entity, or a part of it, was last measured: the latest start, null when never."""
    return Subquery(
        _measures(info)
        .filter(
            entity__ancestor_links__ancestor_id=OuterRef(f"{prefix}pk"),
            event__start__isnull=False,
        )
        .order_by("-event__start")
        .values("event__start")[:1]
    )


def kind_measured_q(info: Info, prefix: str = "") -> Q:
    """Kinds with a measured entity: measured itself or through a part."""
    measured = models.Entity.objects.filter(measured_q(info))
    return Q(**{f"{prefix}pk__in": measured.values("kind_id")})


def kind_last_measured_expression(info: Info, prefix: str = "") -> Subquery:
    """When an entity of each kind, or a part of one, was last measured; null when never."""
    return Subquery(
        _measures(info)
        .filter(
            entity__ancestor_links__ancestor__kind_id=OuterRef(f"{prefix}pk"),
            entity__ancestor_links__ancestor__trash__isnull=True,
            event__start__isnull=False,
        )
        .order_by("-event__start")
        .values("event__start")[:1]
    )


def participations(info: Info) -> QuerySet[models.Participant]:
    """Live participations the caller may see: hidden events and withheld roles left out."""
    view = blinding.view_of(info)
    found = models.Participant.objects.exclude(event_id__in=view.hidden_events)
    for event, roles in view.withheld.items():
        found = found.exclude(event_id=event, role__in=roles)
    return found


def used_q(
    info: Info,
    prefix: str = "",
    after: datetime.datetime | None = None,
    before: datetime.datetime | None = None,
) -> Q:
    """Entities that took part in an event, in any role; with a bound, in one started inside it."""
    # A null in the subquery would empty its negation.
    found = participations(info).filter(entity__isnull=False)
    if after is not None:
        found = found.filter(event__start__gte=after)
    if before is not None:
        found = found.filter(event__start__lte=before)
    return Q(**{f"{prefix}pk__in": found.values("entity_id")})


def last_used_expression(info: Info, prefix: str = "") -> Subquery:
    """When each entity last took part in an event: the latest start, null when never."""
    return Subquery(
        participations(info)
        .filter(entity_id=OuterRef(f"{prefix}pk"), event__start__isnull=False)
        .order_by("-event__start")
        .values("event__start")[:1]
    )


def entity_count_expression(prefix: str = "") -> Coalesce:
    """How many live entities each kind has."""
    counted = (
        models.Entity.objects.filter(
            kind_id=OuterRef(f"{prefix}pk")
        )  # `objects` leaves trash out
        .order_by()
        .values("kind_id")
        .annotate(n=Count("pk"))
        .values("n")
    )
    return Coalesce(Subquery(counted, output_field=IntegerField()), 0)
