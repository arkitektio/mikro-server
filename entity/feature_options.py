"""Feature options: "soma of Neuron 7", the features of things a place may link to, as one search.

A picker lists the features of entities whose name, kind or features match what is typed, only
those this place (a dataset, a shape) fits, so a link names a feature and its thing in one go.
First what this place already links to, then what was linked lately from places like it, then
things made around the data's acquisition, nearest first.
"""

import re
from datetime import datetime, timedelta

import strawberry
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from kante.types import Info

from core import models as core_models
from core.scoping import for_org, get_for_org
from entity import features, measuring, models

#: The places a link comes from, by the identifier a feature's linkables name.
PLACES = {
    "@mikro/arraydataset": core_models.ArrayDataset,
    "@mikro/tabledataset": core_models.TableDataset,
    "@mikro/sparsedataset": core_models.SparseDataset,
    "@mikro/scalardataset": core_models.ScalarDataset,
    "@mikro/annotation": core_models.Annotation,
}

#: Mentions from a place (``here``), and from any place of its kind (``alike``), by identifier.
_FROM = {
    "@mikro/arraydataset": ("anchor__dataset", "anchor__dataset__isnull"),
    "@mikro/tabledataset": ("anchor__table", "anchor__table__isnull"),
    "@mikro/sparsedataset": ("anchor__sparse", "anchor__sparse__isnull"),
    "@mikro/scalardataset": ("scalar", "scalar__isnull"),
    "@mikro/annotation": ("annotation", "annotation__isnull"),
}

CANDIDATES = 300
#: How many recent links from this kind of place rank their features first.
RECENT = 200
#: Things made this close to the data's acquisition count as made around it.
AROUND = timedelta(days=1)


@strawberry.type(
    description="One feature of one thing a place may link to: `soma` of Neuron 7"
)
class FeatureOption:
    value: str = strawberry.field(
        description="`<entity id>:<feature key>`, as `values` takes it back"
    )
    label: str = strawberry.field(
        description="`soma of Neuron 7`; the thing's name for the whole of it"
    )
    description: str | None = strawberry.field(
        description="Its kind, why it is offered first (linked here, linked lately, made around the acquisition), and what the feature is"
    )
    group: str = strawberry.field(description="Its kind's label")
    entity: strawberry.ID
    feature: str


def _label(feature: dict) -> str:
    return feature.get("label") or feature["key"].replace(".", " › ")


def _option(
    entity: models.Entity, feature: dict, hint: str | None = None
) -> FeatureOption:
    general = feature["key"] == features.GENERAL
    said = [entity.kind.label, *([hint] if hint else [])]
    if feature.get("description") and not general:
        said.append(feature["description"])
    return FeatureOption(
        value=f"{entity.pk}:{feature['key']}",
        label=entity.name if general else f"{_label(feature)} of {entity.name}",
        description=" · ".join(said),
        group=entity.kind.label,
        entity=strawberry.ID(str(entity.pk)),
        feature=feature["key"],
    )


def _chosen(entities, values: list[str]) -> list[FeatureOption]:  # noqa: ANN001 -- an Entity queryset
    wanted = [v.split(":", 1) for v in values if ":" in v]
    found = {
        str(e.pk): e
        for e in entities.filter(pk__in=[pk for pk, _ in wanted if pk.isdigit()])
    }
    return [
        _option(found[pk], feature)
        for pk, key in wanted
        if pk in found
        for feature in features.declared(found[pk].kind)
        if feature["key"] == key
    ]


def _context(
    info: Info, identifier: str, id: strawberry.ID
) -> tuple[
    features.Place, set[tuple[int, str]], dict[tuple[int, str], int], datetime | None
]:
    """What ranks options for a place: the place, what it links to, what places like it linked lately (newest 0), when its data was acquired."""
    model = PLACES.get(identifier)
    if model is None:
        raise ValueError(f"Nothing links from {identifier}: one of {', '.join(PLACES)}")
    row = get_for_org(model, info, pk=id)
    at, alike = _FROM[identifier]
    mentions = for_org(models.InstanceMention, info)
    here = set(mentions.filter(**{at: row}).values_list("entity_id", "feature"))
    recent: dict[tuple[int, str], int] = {}
    for pair in (
        mentions.filter(**{alike: False})
        .order_by("-created_at")
        .values_list("entity_id", "feature")[:RECENT]
    ):
        recent.setdefault(pair, len(recent))
    acquired: datetime | None = getattr(row, "acquisition_start", None)
    return features.Place(identifier, row, "this place"), here, recent, acquired


def _around(entities, acquired: datetime | None):  # noqa: ANN001, ANN202 -- Entity querysets
    if acquired is None:
        return entities.none()
    return entities.filter(created_at__range=(acquired - AROUND, acquired + AROUND))


def _apart(entity: models.Entity, acquired: datetime | None) -> float | None:
    """Seconds between the thing's making and the data's acquisition, when within ``AROUND``."""
    if acquired is None:
        return None
    apart = abs((entity.created_at - acquired).total_seconds())
    return apart if apart <= AROUND.total_seconds() else None


def feature_options(
    info: Info,
    identifier: str,
    id: strawberry.ID,
    search: str | None = None,
    values: list[str] | None = None,
    limit: int = 30,
) -> list[FeatureOption]:
    """The features of things this place may link to, matching every word typed, best first; ``values`` reads chosen ones back."""
    entities = for_org(models.Entity, info).select_related("kind")
    if values:
        return _chosen(entities, values)

    place, here, recent, acquired = _context(info, identifier, id)

    words = (search or "").lower().split()
    if words:
        anything = Q()
        for word in words:
            anything |= (
                Q(name__icontains=word)
                | Q(kind__label__icontains=word)
                | Q(kind__key__icontains=word)
                | Q(kind_features_text__icontains=word)
            )
        candidates = list(
            entities.annotate(kind_features_text=Cast("kind__features", TextField()))
            .filter(anything)
            .order_by("-id")[:CANDIDATES]
        )
    else:
        linked = {pk for pk, _ in here | recent.keys()}
        near = Q()
        if acquired is not None:
            near = Q(created_at__range=(acquired - AROUND, acquired + AROUND))
        latest = entities.order_by("-id").values("pk")[:30]
        candidates = list(
            entities.filter(
                Q(pk__in=linked)
                | Q(pk__in=latest)
                | (near if acquired else Q(pk__in=[]))
            )[:CANDIDATES]
        )

    admitted = measuring.admits(place)
    fitting: dict[tuple[int, str], bool] = {}
    ranked: list[tuple[tuple, FeatureOption]] = []
    for entity in candidates:
        if not admitted(entity.kind):
            continue
        apart = (
            abs((entity.created_at - acquired).total_seconds()) if acquired else None
        )
        around = apart is not None and apart <= AROUND.total_seconds()
        for feature in features.declared(entity.kind):
            text = f"{feature['key']} {_label(feature)} {entity.name} {entity.kind.label} {entity.kind.key}".lower()
            if not all(word in text for word in words):
                continue
            kind_feature = (entity.kind_id, feature["key"])
            if kind_feature not in fitting:
                fitting[kind_feature] = features.fits(feature, place)
            if not fitting[kind_feature]:
                continue
            pair = (entity.pk, feature["key"])
            hint = (
                "linked here"
                if pair in here
                else "linked lately"
                if pair in recent
                else "made around the acquisition"
                if around
                else None
            )
            rank = (
                pair not in here,
                recent.get(pair, RECENT),
                apart if around else float("inf"),
                -entity.pk,
            )
            ranked.append((rank, _option(entity, feature, hint)))
    ranked.sort(key=lambda r: r[0])
    return [option for _, option in ranked[:limit]]


@strawberry.type(description="A kind a place may be one of, best first")
class KindOption:
    value: strawberry.ID = strawberry.field(description="The kind's id")
    label: str
    description: str | None = strawberry.field(
        description="Why it is offered first: linked here, linked lately, things made around the acquisition"
    )


def kind_options(
    info: Info,
    identifier: str,
    id: strawberry.ID,
    search: str | None = None,
    limit: int = 20,
) -> list[KindOption]:
    """Kinds a place may be a thing of: what it is now, kinds linked lately from places like it, kinds of things made around its acquisition, then the rest by name."""
    place, here, recent, acquired = _context(info, identifier, id)
    entities = for_org(models.Entity, info)
    linked = {pk for pk, _ in here | recent.keys()}
    kind_of = dict(entities.filter(pk__in=linked).values_list("pk", "kind_id"))
    here_kinds = {kind_of[pk] for pk, _ in here if pk in kind_of}
    recent_kinds: dict[int, int] = {}
    for (pk, _), order in sorted(recent.items(), key=lambda item: item[1]):
        if pk in kind_of:
            recent_kinds.setdefault(kind_of[pk], order)
    around_kinds = set(_around(entities, acquired).values_list("kind_id", flat=True))

    kinds = for_org(models.EntityKind, info)
    if search:
        kinds = kinds.filter(Q(label__icontains=search) | Q(key__icontains=search))
    admitted = measuring.admits(place)
    ranked = []
    for kind in kinds.order_by("label")[:CANDIDATES]:
        if not admitted(kind):
            continue
        if not any(
            features.fits(feature, place) for feature in features.declared(kind)
        ):
            continue
        hint = (
            "linked here"
            if kind.pk in here_kinds
            else "linked lately"
            if kind.pk in recent_kinds
            else "things made around the acquisition"
            if kind.pk in around_kinds
            else None
        )
        rank = (
            kind.pk not in here_kinds,
            recent_kinds.get(kind.pk, RECENT),
            kind.pk not in around_kinds,
        )
        option = KindOption(
            value=strawberry.ID(str(kind.pk)), label=kind.label, description=hint
        )
        ranked.append((rank, option))
    ranked.sort(key=lambda r: r[0])
    return [option for _, option in ranked[:limit]]


@strawberry.type(description="A thing of one kind a place may be of, best first")
class ThingOption:
    value: strawberry.ID = strawberry.field(description="The entity's id")
    label: str
    description: str | None = strawberry.field(
        description="Why it is offered first: linked here, linked lately, made around the acquisition"
    )


def thing_options(
    info: Info,
    identifier: str,
    id: strawberry.ID,
    kind: strawberry.ID,
    search: str | None = None,
    limit: int = 20,
) -> list[ThingOption]:
    """Things of one kind a place may be of: what it is now, linked lately from places like it, made around its acquisition (nearest first), then the newest."""
    _, here, recent, acquired = _context(info, identifier, id)
    entities = for_org(models.Entity, info).filter(kind_id=kind)
    if search:
        entities = entities.filter(name__icontains=search)
    here_things = {pk for pk, _ in here}
    recent_things: dict[int, int] = {}
    for (pk, _), order in sorted(recent.items(), key=lambda item: item[1]):
        recent_things.setdefault(pk, order)
    candidates = list(
        entities.filter(
            Q(pk__in=here_things | recent_things.keys())
            | Q(pk__in=_around(entities, acquired).values("pk")[:CANDIDATES])
            | Q(pk__in=entities.order_by("-id").values("pk")[:CANDIDATES])
        )
    )
    ranked = []
    for entity in candidates:
        apart = _apart(entity, acquired)
        hint = (
            "linked here"
            if entity.pk in here_things
            else "linked lately"
            if entity.pk in recent_things
            else "made around the acquisition"
            if apart is not None
            else None
        )
        rank = (
            entity.pk not in here_things,
            recent_things.get(entity.pk, RECENT),
            apart if apart is not None else float("inf"),
            -entity.pk,
        )
        option = ThingOption(
            value=strawberry.ID(str(entity.pk)), label=entity.name, description=hint
        )
        ranked.append((rank, option))
    ranked.sort(key=lambda r: r[0])
    return [option for _, option in ranked[:limit]]


_NUMBERED = re.compile(r"(\d+)\s*$")


def next_thing_name(info: Info, kind: strawberry.ID) -> str:
    """A name for a new thing of a kind: its label and the next number after its things' (`Sample 13`)."""
    the_kind = get_for_org(models.EntityKind, info, pk=kind)
    names = (
        for_org(models.Entity, info)
        .filter(kind=the_kind)
        .values_list("name", flat=True)
    )
    numbers = [int(m.group(1)) for name in names if (m := _NUMBERED.search(name))]
    return f"{the_kind.label} {max(numbers, default=len(numbers)) + 1}"
