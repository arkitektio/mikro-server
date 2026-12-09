"""Feature options: "soma of Neuron 7", the features of things a place may link to, as one search.

A picker lists the features of entities whose name, kind or features match what is typed, only
those this place (a dataset, a shape) fits, so a link names a feature and its thing in one go.
First what this place already links to, then what was linked lately from places like it, then
things made around the data's acquisition, nearest first.
"""

from datetime import datetime, timedelta

import strawberry
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from kante.types import Info

from core import models as core_models
from core.scoping import for_org, get_for_org
from entity import features, models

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

    model = PLACES.get(identifier)
    if model is None:
        raise ValueError(f"Nothing links from {identifier}: one of {', '.join(PLACES)}")
    row = get_for_org(model, info, pk=id)
    place = features.Place(identifier, row, "this place")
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

    fitting: dict[tuple[int, str], bool] = {}
    ranked: list[tuple[tuple, FeatureOption]] = []
    for entity in candidates:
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
