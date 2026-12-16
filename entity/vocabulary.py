"""The scalar keys people pick from: every (key, unit, quantity or code) in use in the organization,
the ones used near a shape first.

Nothing is curated: a key is in the vocabulary because something recorded it. Near a shape means,
in order: on the shape itself, on shapes that are the same kind's feature, in the shape's collection.
"""

from enum import Enum

import strawberry
from django.contrib.postgres.aggregates import ArrayAgg
from django.db.models import BooleanField, Count, ExpressionWrapper, Q, QuerySet
from kante.types import Info

from core import enums as core_enums
from core import models as core_models
from core.scoping import for_org, get_for_org
from entity import models

#: The most codes an option lists.
MAX_CODES = 50


@strawberry.enum(description="How near a shape a scalar key was used")
class ScalarKeyTier(int, Enum):
    SHAPE = 1
    KIND = 2
    COLLECTION = 3
    ORGANIZATION = 4


@strawberry.type(
    description="One scalar key in use: a key with its unit (quantities) or as a code, how often, by whom, and how near the asking shape"
)
class ScalarKeyOption:
    key: str
    unit: str | None = strawberry.field(
        description="(quantity) Its unit, as pint reads it"
    )
    code: bool = strawberry.field(
        description="Whether its values are codes, not quantities"
    )
    count: int = strawberry.field(
        description="How many scalars in the organization use it"
    )
    judged: int = strawberry.field(description="How many of them a person judged")
    apps: list[str] = strawberry.field(description="The apps that recorded it")
    codes: list[str] = strawberry.field(
        description=f"(code) The codes recorded, at most {MAX_CODES}"
    )
    tier: ScalarKeyTier


Variant = tuple[str, str | None, bool]


def _on_shapes(shapes: QuerySet) -> QuerySet:
    """The scalars derived or judged from these shapes (one hop)."""
    spaces = core_models.DerivationShape.objects.filter(
        annotation_id__in=shapes
    ).values("transformation__input_id")
    return core_models.ScalarDataset.objects.filter(coordinate_system_id__in=spaces)


def _variants(scalars: QuerySet) -> set[Variant]:
    return {
        (key, unit, code is not None)
        for key, unit, code in scalars.values_list("key", "unit", "code").distinct()
    }


def _same_feature_shapes(shape: core_models.Annotation) -> QuerySet:
    """Shapes that are the same kind's feature as ``shape`` (marking or classified as it)."""
    org = shape.collection.organization_id
    marked = list(
        models.InstanceMention.objects.filter(
            organization_id=org, verb="MARKS", annotation_id=shape.pk
        ).values_list("entity__kind_id", "feature")
    ) + list(
        models.ClassMention.objects.filter(
            organization_id=org, verb="CLASSIFIES", annotation_id=shape.pk
        ).values_list("kind_id", "feature")
    )
    if not marked:
        return core_models.Annotation.objects.none()
    same = Q(pk__in=[])
    for kind, feature in set(marked):
        same |= Q(
            pk__in=models.InstanceMention.objects.filter(
                organization_id=org, verb="MARKS", entity__kind_id=kind, feature=feature
            ).values("annotation_id")
        ) | Q(
            pk__in=models.ClassMention.objects.filter(
                organization_id=org,
                verb="CLASSIFIES",
                kind_id=kind,
                feature=feature,
            ).values("annotation_id")
        )
    return core_models.Annotation.objects.filter(same)


def scalar_keys(
    info: Info,
    annotation: strawberry.ID | None = None,
    search: str | None = None,
    limit: int = 50,
) -> list[ScalarKeyOption]:
    """Every scalar key in use, as (key, unit, code); nearest ``annotation`` first, then most used."""
    scalars = for_org(core_models.ScalarDataset, info)
    if search:
        scalars = scalars.filter(key__icontains=search.strip())
    tiers: dict[Variant, ScalarKeyTier] = {}
    if annotation is not None:
        shape = get_for_org(core_models.Annotation, info, id=annotation)
        nearer = [
            (ScalarKeyTier.SHAPE, core_models.Annotation.objects.filter(pk=shape.pk)),
            (ScalarKeyTier.KIND, _same_feature_shapes(shape)),
            (
                ScalarKeyTier.COLLECTION,
                core_models.Annotation.objects.filter(
                    collection_id=shape.collection_id
                ),
            ),
        ]
        for tier, shapes in nearer:
            for variant in _variants(
                scalars.filter(pk__in=_on_shapes(shapes).values("pk"))
            ):
                tiers.setdefault(variant, tier)
    judged = core_models.Transformation.objects.filter(
        origin=core_enums.OriginChoices.JUDGED.value
    ).values("input_id")
    grouped = (
        scalars.annotate(
            is_code=ExpressionWrapper(
                Q(code__isnull=False), output_field=BooleanField()
            )
        )
        .values("key", "unit", "is_code")
        .annotate(
            count=Count("pk"),
            judged=Count("pk", filter=Q(coordinate_system_id__in=judged)),
            apps=ArrayAgg(
                "creator_client__release__app__identifier",
                distinct=True,
                filter=Q(creator_client__release__app__isnull=False),
                default=[],
            ),
            codes=ArrayAgg(
                "code", distinct=True, filter=Q(code__isnull=False), default=[]
            ),
        )
        .order_by("-count", "key")
    )
    options = [
        ScalarKeyOption(
            key=row["key"],
            unit=row["unit"],
            code=row["is_code"],
            count=row["count"],
            judged=row["judged"],
            apps=sorted(row["apps"]),
            codes=sorted(row["codes"])[:MAX_CODES],
            tier=tiers.get(
                (row["key"], row["unit"], row["is_code"]),
                ScalarKeyTier.ORGANIZATION,
            ),
        )
        for row in grouped
    ]
    options.sort(key=lambda option: (option.tier.value, -option.count, option.key))
    return options[: max(1, min(limit, 500))]
