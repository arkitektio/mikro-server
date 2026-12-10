"""Measurements: acquired data of a subject or specimen, always filed under a MeasurementEvent.

Only SUBJECT and SPECIMEN kinds are measured. A structure is inside one: it is MARKED in the data
that measured its specimen, never measured itself. Analysis output (data with a derivation edge)
is never a measurement: it reaches the thing through what it was computed from.
"""

import datetime
from collections.abc import Callable
from typing import cast

from django.db.models import Q
from kante.types import Info

from core import models as core_models
from core.creation import CreationContext
from core.logic import graph as graph_logic
from entity import enums, features, models

MEASURES = enums.InstanceVerbChoices.MEASURES.value
MEASURABLE = frozenset(
    {enums.KindCategoryChoices.SUBJECT.value, enums.KindCategoryChoices.SPECIMEN.value}
)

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
            f"{kind.key} is a {kind.category}: only a SUBJECT or a SPECIMEN is measured. "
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
    """Refuse making a measured kind anything but a SUBJECT or a SPECIMEN."""
    if (
        category not in MEASURABLE
        and models.InstanceMention.objects.filter(
            entity__kind=kind, verb=MEASURES
        ).exists()
    ):
        raise ValueError(
            f"Its {kind.key}s are measured; it stays a SUBJECT or a SPECIMEN while they are"
        )


# --- events ---------------------------------------------------------------------------------

Span = tuple[datetime.datetime | None, datetime.datetime | None]


def window(name: str, fields: dict) -> Span:
    """When data was acquired, as its metadata says: the anchor's window, else its dataset's; unknown otherwise."""
    if name != "anchor":
        return None, None
    anchor: core_models.CoordinateAnchor = fields["anchor"]
    spoke = getattr(anchor, "acquisition_window", None)
    if spoke is not None:
        return spoke.start, spoke.end
    dataset = anchor.dataset
    if dataset is not None and dataset.acquisition_start is not None:
        return dataset.acquisition_start, dataset.acquisition_end
    return None, None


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


def event_for(info: Info, name: str, fields: dict) -> models.MeasurementEvent:
    """The measurement acquired data is from: the one its other data is from, else a new one over its window."""
    sibling = (
        models.InstanceMention.objects.filter(verb=MEASURES, **_same_data(name, fields))
        .exclude(event=None)
        .select_related("event")
        .first()
    )
    if sibling is not None and not head(sibling.event).retracts:
        return sibling.event
    start, end = window(name, fields)
    ctx = CreationContext.from_info(info)
    return models.MeasurementEvent.objects.create(
        organization=ctx.organization, start=start, end=end, creator=ctx.user
    )


def head(event: models.MeasurementEvent) -> models.MeasurementEvent:
    """The newest record of a measurement: what its data reads."""
    while True:
        newer = models.MeasurementEvent.objects.filter(supersedes=event).first()
        if newer is None:
            return event
        event = newer


def chain(event: models.MeasurementEvent) -> set[int]:
    """Every record of one measurement: what it corrects and what corrects it."""
    found, frontier = {event.pk}, {event.pk}
    while frontier:
        rows = models.MeasurementEvent.objects.filter(
            Q(pk__in=frontier) | Q(supersedes_id__in=frontier)
        ).values_list("pk", "supersedes_id")
        step = {pk for row in rows for pk in row if pk is not None}
        frontier = step - found
        found |= step
    return found
