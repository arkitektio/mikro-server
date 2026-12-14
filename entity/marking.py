"""Marking structures while annotating: what a shape about to be drawn may be, and the thing it makes.

A structure (a neuron, a nucleus) is never measured: it lies inside the sample some data
measures, and a shape or mask label MARKS it there. The sample is the nearest entity that
``subjects`` names for the data under the shape -- the most specific one, when the data
measures a slice and the animal it was cut from. Several at the same distance (a plate, a
tiled slide) are not guessed between: a caller names one.

``markingOptions`` lists, before any shape exists, the features of the structures inside that
sample a shape of one kind may be; ``createInstanceMention(newEntity:)`` makes a new structure
and its first mark in one transaction, named and placed by the server.
"""

from typing import cast

import strawberry
from django.db.models import Count, Q, TextField
from django.db.models.functions import Cast
from kante.types import Info

from core import enums as core_enums
from core import models as core_models
from core.descriptors import axis_count_descriptors
from core.scoping import for_org, get_for_org
from core.types.lineage import LineageNodeKind, LineageRootInput
from entity import (
    ancestry,
    conditions,
    containment,
    enums,
    features,
    logic,
    measuring,
    models,
    subjects,
    types,
)
from entity.inputs import KindFeatureFilter
from mikro_server.vocabulary import ANNOTATION_KIND, GEOMETRY_AXIS_TYPES

STRUCTURE = enums.KindCategoryChoices.STRUCTURE.value
SPECIMEN = enums.KindCategoryChoices.SPECIMEN.value
MARKS = enums.InstanceVerbChoices.MARKS.value
ONE = enums.FeatureCardinalityChoices.ONE.value

#: Structures of one sample read per ask, newest first (and those linked lately).
CANDIDATES = 300
#: How many recent marks from shapes rank their features first.
RECENT = 200


# --- the sample ------------------------------------------------------------------------------


def samples_of(info: Info, start: LineageRootInput) -> list[models.Entity]:
    """The things the data under ``start`` measures, nearest only, the most specific of them: a slice, not the animal it was cut from."""
    rows = subjects.subjects(info, start, up=subjects.MAX_UP)
    if not rows:
        return []
    nearest = min(row.depth for row in rows)
    ids = {
        cast(models.InstanceMention, row.mention).entity_id
        for row in rows
        if row.depth == nearest
    }
    held = set(
        models.EntityAncestry.objects.filter(
            ancestor_id__in=ids, descendant_id__in=ids, depth__gte=1
        ).values_list("ancestor_id", flat=True)
    )
    return list(
        models.Entity.objects.filter(pk__in=ids - held)
        .select_related("kind")
        .order_by("pk")
    )


def specimen_under(
    info: Info,
    *,
    collection: strawberry.ID | None = None,
    dataset: strawberry.ID | None = None,
    specimen: strawberry.ID | None = None,
) -> models.Entity | None:
    """The specimen a collection's shapes lie on (the images they overlap) or a dataset measures; ``specimen`` when named. Several are refused."""
    if specimen is not None:
        return get_for_org(models.Entity, info, pk=specimen)
    if (collection is None) == (dataset is None):
        raise ValueError("Name the collection or the dataset under it: exactly one")
    say = "Say which with `specimen`"
    if dataset is not None:
        return nearest_sample(
            info,
            LineageRootInput(kind=LineageNodeKind.DATASET, id=dataset),
            say=say,
        )
    found = get_for_org(core_models.AnnotationCollection, info, pk=collection)
    shapes = list(
        core_models.Annotation.objects.filter(collection=found)
        .select_related("collection")
        .order_by("-pk")[: subjects.SHAPES_READ]
    )
    if not shapes:
        raise ValueError(
            f"Collection {found.pk} has no shapes yet, so nothing says which image it is on: name it with `dataset`"
        )
    ids = {
        sample.pk
        for image in subjects.images_under(info, shapes)
        for sample in samples_of(
            info,
            LineageRootInput(
                kind=LineageNodeKind.DATASET, id=strawberry.ID(str(image))
            ),
        )
    }
    held = set(
        models.EntityAncestry.objects.filter(
            ancestor_id__in=ids, descendant_id__in=ids, depth__gte=1
        ).values_list("ancestor_id", flat=True)
    )
    named = list(models.Entity.objects.filter(pk__in=ids - held).order_by("pk"))
    if len(named) > 1:
        listed = ", ".join(f"'{e.name}' ({e.pk})" for e in named)
        raise ValueError(
            f"The images under collection {found.pk} measure several samples: {listed}. {say}"
        )
    return named[0] if named else None


def kind_features(
    info: Info, filters: KindFeatureFilter | None = None
) -> list[types.KindFeature]:
    """Features of kinds, as ``filters`` narrow them: for a shape, inside the specimen where it is drawn. By kind label, then as declared."""
    filters = filters or KindFeatureFilter()
    kinds = for_org(models.EntityKind, info).only("key", "label", "features")
    if filters.kinds is not None:
        kinds = kinds.filter(pk__in=filters.kinds)
    sample: models.Entity | None = None
    if filters.markable_in is not None:
        where = filters.markable_in
        sample = specimen_under(
            info,
            collection=where.collection,
            dataset=where.dataset,
            specimen=where.specimen,
        )
        if sample is None:
            return []
        inside = set(
            for_org(models.Entity, info)
            .filter(
                kind__category=STRUCTURE,
                pk__in=ancestry.descendants([sample.pk], itself=False),
            )
            .values_list("kind_id", flat=True)
        )
        # What may be inside, as curators declared it for the sample and what it is part of
        # (a slice of a mouse holds what the mouse does): offered before any of it is recorded.
        above = list(
            models.Entity.objects.filter(
                pk__in=ancestry.ancestors([sample.pk], itself=True)
            ).values_list("kind_id", "kind__contains_mode")
        )
        offering = {sample.kind_id} if where.own_kind else {k for k, _ in above}
        may = containment.offered(
            offering | inside,
            {k for k, mode in above if mode == containment.RULE},
        )
        kinds = kinds.filter(pk__in=inside | may)
    shape = (
        str(filters.annotation_kind.value).upper() if filters.annotation_kind else None
    )
    words = (filters.search or "").lower().split()
    found = []
    for kind in kinds.order_by("label", "pk"):
        for declared, feature in zip(
            features.declared(kind), types.kind_features(kind), strict=True
        ):
            if shape is not None and not features.declares_shape(declared, shape):
                continue
            text = (
                f"{feature.key} {feature.label or ''} {kind.label} {kind.key}".lower()
            )
            if not all(word in text for word in words):
                continue
            when = features.when_of(features.declared(kind), declared["key"])
            if when and sample is not None:
                feature.suggested = sample.pk in conditions.meeting(
                    info, when, [sample.pk]
                )
                if when["mode"] == conditions.RULE and not feature.suggested:
                    continue
            found.append(feature)
    return found


def nearest_sample(
    info: Info, start: LineageRootInput, *, say: str
) -> models.Entity | None:
    """The one sample of ``start``, none when its data measures nothing; several are refused, naming them, with ``say`` telling how to pick."""
    found = samples_of(info, start)
    if len(found) > 1:
        named = ", ".join(f"'{e.name}' ({e.pk})" for e in found)
        raise ValueError(f"The data here measures several samples: {named}. {say}")
    return found[0] if found else None


def start_of(name: str, fields: dict) -> LineageRootInput | None:
    """Where a mention's source sits in the lineage: a shape itself, a mask label's dataset."""
    if name == "annotation":
        annotation: core_models.Annotation = fields["annotation"]
        return LineageRootInput(
            kind=LineageNodeKind.ANNOTATION, id=strawberry.ID(str(annotation.pk))
        )
    anchor: core_models.CoordinateAnchor | None = fields.get("segmentation")
    if anchor is None:
        return None
    for column, kind in (
        ("dataset_id", LineageNodeKind.DATASET),
        ("table_id", LineageNodeKind.TABLE_DATASET),
        ("sparse_id", LineageNodeKind.SPARSE_DATASET),
    ):
        pk = getattr(anchor, column)
        if pk is not None:
            return LineageRootInput(kind=kind, id=strawberry.ID(str(pk)))
    return None


# --- a new thing with its first mention ------------------------------------------------------


def new_entity(
    info: Info,
    *,
    verb: str,
    source: logic.SourceSpec,
    kind: str | None,
    kind_key: str | None,
    name: str | None,
    part_of: str | None,
) -> models.Entity:
    """The thing a mention is about, made with it (the caller holds the transaction).

    A kind new by key is a STRUCTURE for a MARKS, a SPECIMEN for a MEASURES. No name: the
    kind's next (`Neuron 8`), asked with the kind locked so two at once cannot both take it. No
    ``part_of``, for a MARKS of a kind that is not measured: the sample of the data under it.
    """
    the_kind = logic.resolve_kind(
        info, id=kind, key=kind_key, made_as=STRUCTURE if verb == MARKS else SPECIMEN
    )
    if part_of is None and verb == MARKS and not measuring.measurable(the_kind):
        start = start_of(*logic._source_fields(info, source))
        if start is not None:
            sample = nearest_sample(
                info, start, say="Name the one the new thing is in: `newEntity.partOf`"
            )
            part_of = str(sample.pk) if sample is not None else None
    return logic.create_entity(info, kind=the_kind, name=name, part_of=part_of)


def place(
    info: Info, mention: models.InstanceMention, source: logic.SourceSpec
) -> None:
    """Put the unplaced structure a MARKS is of into the sample the data under it measures; a placed one stays."""
    thing = mention.entity
    if thing.part_of_id is not None or thing.kind.category != STRUCTURE:
        return
    start = start_of(*logic._source_fields(info, source))
    if start is None:
        return
    sample = nearest_sample(
        info, start, say="Place it yourself with `setPartOf`, naming the sample"
    )
    if sample is not None and sample.pk != thing.pk:
        logic.set_part_of(info, entity=str(thing.pk), part_of=str(sample.pk))


# --- what a shape about to be drawn may mark --------------------------------------------------


@strawberry.type(
    description="One feature of one structure a shape about to be drawn may mark: `soma` of Neuron 7"
)
class MarkingOption:
    value: str = strawberry.field(
        description="`<entity id>:<feature key>`, as `featureOptions(values:)` takes it back"
    )
    label: str = strawberry.field(
        description="`soma of Neuron 7`; the thing's name for the whole of it"
    )
    description: str | None = strawberry.field(
        description="Its kind, why it is offered first (marked here, marked lately), and what the feature is"
    )
    group: str = strawberry.field(description="Its kind's label")
    entity: strawberry.ID
    feature: str
    taken: bool = strawberry.field(
        description="The feature is ONE and already marked: another mark is refused until that one is unlinked"
    )
    marks: int = strawberry.field(
        description="How many shapes and mask labels mark this feature of it"
    )
    suggested: bool = strawberry.field(
        default=False,
        description="The feature's `when` holds for the thing: offered first",
    )


def _collection_of(
    info: Info, start: LineageRootInput
) -> core_models.AnnotationCollection | None:
    kind = LineageNodeKind(start.kind)
    if kind == LineageNodeKind.ANNOTATION_COLLECTION:
        return get_for_org(core_models.AnnotationCollection, info, pk=start.id)
    if kind == LineageNodeKind.ANNOTATION:
        return get_for_org(core_models.Annotation, info, pk=start.id).collection
    return None


def _would_be(
    annotation_kind: core_enums.AnnotationKind | None,
    collection: core_models.AnnotationCollection | None,
) -> dict:
    """The descriptors a shape will have, as far as they are known before it is drawn."""
    stated: dict = {}
    if annotation_kind is not None:
        stated[ANNOTATION_KIND] = str(annotation_kind.value).upper()
    system = collection.coordinate_system_or_none if collection is not None else None
    if system is not None:
        axis_types = [axis.type for axis in system.axes.all()]
        stated.update(axis_count_descriptors(axis_types, GEOMETRY_AXIS_TYPES))
    return stated


def marking_options(
    info: Info,
    start: LineageRootInput,
    within: strawberry.ID | None = None,
    annotation_kind: core_enums.AnnotationKind | None = None,
    search: str | None = None,
    limit: int = 30,
) -> list[MarkingOption]:
    """The features of the structures inside a sample declared for a shape of ``annotation_kind``, matching every word typed, best first."""
    if within is not None:
        sample: models.Entity | None = get_for_org(models.Entity, info, pk=within)
    else:
        sample = nearest_sample(
            info, start, say="Say which with `within`: the sample to mark in"
        )
    if sample is None:
        return []

    collection = _collection_of(info, start)
    shape = str(annotation_kind.value).upper() if annotation_kind else None
    place = features.Place(
        "@mikro/annotation",
        None,
        "the shape to be drawn",
        descriptors=_would_be(annotation_kind, collection),
    )
    marks = for_org(models.InstanceMention, info).filter(verb=MARKS)
    here: set[tuple[int, str]] = set()
    if collection is not None:
        here = set(
            marks.filter(annotation__collection=collection).values_list(
                "entity_id", "feature"
            )
        )
    recent: dict[tuple[int, str], int] = {}
    for pair in (
        marks.filter(annotation__isnull=False)
        .order_by("-created_at")
        .values_list("entity_id", "feature")[:RECENT]
    ):
        recent.setdefault(pair, len(recent))

    structures = (
        for_org(models.Entity, info)
        .filter(
            kind__category=STRUCTURE,
            pk__in=ancestry.descendants([sample.pk], itself=False),
        )
        .select_related("kind")
    )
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
        structures = structures.annotate(
            kind_features_text=Cast("kind__features", TextField())
        ).filter(anything)
    linked = {pk for pk, _ in here | recent.keys()}
    newest = structures.order_by("-id").values("pk")[:CANDIDATES]
    candidates = list(structures.filter(Q(pk__in=linked) | Q(pk__in=newest)))

    counted = {
        (row["entity_id"], row["feature"]): row["n"]
        for row in marks.filter(entity_id__in=[e.pk for e in candidates])
        .values("entity_id", "feature")
        .order_by()
        .annotate(n=Count("id"))
    }
    fitting: dict[tuple[int, str], bool] = {}
    # Who meets each conditioned feature's `when`: one lookup per feature, not per thing.
    waiting: dict[tuple[int, str], tuple[dict, list[int]]] = {}
    for entity in candidates:
        held = features.declared(entity.kind)
        for feature in held:
            if when := features.when_of(held, feature["key"]):
                waiting.setdefault((entity.kind_id, feature["key"]), (when, []))[
                    1
                ].append(entity.pk)
    meets = {
        key: conditions.meeting(info, when, ids) for key, (when, ids) in waiting.items()
    }
    ranked: list[tuple[tuple, MarkingOption]] = []
    for entity in candidates:
        for feature in features.declared(entity.kind):
            label = feature.get("label") or feature["key"].replace(".", " › ")
            text = f"{feature['key']} {label} {entity.name} {entity.kind.label} {entity.kind.key}".lower()
            if not all(word in text for word in words):
                continue
            kind_feature = (entity.kind_id, feature["key"])
            if kind_feature not in fitting:
                fitting[kind_feature] = features.fits(feature, place) and (
                    shape is None or features.declares_shape(feature, shape)
                )
            if not fitting[kind_feature]:
                continue
            when = features.when_of(features.declared(entity.kind), feature["key"])
            suggested = (
                bool(when) and entity.pk in meets[(entity.kind_id, feature["key"])]
            )
            if when and when["mode"] == conditions.RULE and not suggested:
                continue
            pair = (entity.pk, feature["key"])
            n = counted.get(pair, 0)
            taken = feature.get("cardinality") == ONE and n > 0
            general = feature["key"] == features.GENERAL
            said = [entity.kind.label]
            if suggested:
                said.append("suggested")
            if pair in here:
                said.append("marked here")
            elif pair in recent:
                said.append("marked lately")
            if taken:
                said.append("taken")
            if feature.get("description") and not general:
                said.append(feature["description"])
            option = MarkingOption(
                value=f"{entity.pk}:{feature['key']}",
                label=entity.name if general else f"{label} of {entity.name}",
                description=" · ".join(said),
                group=entity.kind.label,
                entity=strawberry.ID(str(entity.pk)),
                feature=feature["key"],
                taken=taken,
                marks=n,
                suggested=suggested,
            )
            rank = (
                taken,
                not suggested,
                pair not in here,
                recent.get(pair, RECENT),
                -entity.pk,
            )
            ranked.append((rank, option))
    ranked.sort(key=lambda r: r[0])
    return [option for _, option in ranked[:limit]]
