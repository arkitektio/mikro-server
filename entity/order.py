import strawberry
import strawberry_django
from django.db.models import Case, FloatField, Func, Q, QuerySet, TextField, Value, When
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.db.models.functions import Cast
from kante.types import Info
from strawberry import auto
from strawberry_django import Ordering

from core.scoping import for_org
from entity import blinding, logic, measuring, models


@strawberry.input(
    description="Order by the value each entity holds under one attribute"
)
class AttributeOrder:
    key: str
    order: Ordering


def _by_attribute(info: Info, key: str, prefix: str) -> tuple[Q | None, list, Q]:
    """Rows that may show `key` (declared active on their kind, not withheld), choice ranks, rows ranked."""
    specs = {
        kind: next(a for a in attributes if a["key"] == key)
        for kind, attributes in for_org(models.EntityKind, info)
        .filter(attributes__contains=[{"key": key}])
        .values_list("pk", "attributes")
    }
    withheld = [
        e for e, keys in blinding.view_of(info).attributes.items() if key in keys
    ]
    shown = Q(**{f"{prefix}kind_id__in": list(specs)}) & ~Q(
        **{f"{prefix}pk__in": withheld}
    )
    ranks = [
        When(
            shown
            & Q(**{f"{prefix}kind_id": kind, f"{prefix}attributes__{key}": value}),
            then=Value(rank),
        )
        for kind, spec in specs.items()
        if spec["type"] == "CHOICE"
        for rank, value in enumerate(logic.choice_values(spec))
    ]
    choice_kinds = [kind for kind, spec in specs.items() if spec["type"] == "CHOICE"]
    return shown if specs else None, ranks, Q(**{f"{prefix}kind_id__in": choice_kinds})


@strawberry_django.order_type(models.EntityKind)
class EntityKindOrder:
    label: auto
    key: auto
    created_at: auto

    @strawberry_django.order_field(description="By how many entities it has")
    def entity_count(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        queryset = queryset.annotate(
            _count_order=measuring.entity_count_expression(prefix)
        )
        return queryset, [value.resolve("_count_order")]

    @strawberry_django.order_field(
        description="By when one of its entities, or a part of one, was last measured; never measured last either way"
    )
    def last_measured(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        queryset = queryset.annotate(
            _measured_order=measuring.kind_last_measured_expression(info, prefix)
        )
        nulls_last = {
            Ordering.ASC: Ordering.ASC_NULLS_LAST,
            Ordering.DESC: Ordering.DESC_NULLS_LAST,
        }
        return queryset, [nulls_last.get(value, value).resolve("_measured_order")]


@strawberry_django.order_type(models.Entity)
class EntityOrder:
    name: auto
    created_at: auto
    id: auto

    @strawberry_django.order_field(
        description="When it expires: its own day, else its kind's"
    )
    def expires_on(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        queryset = queryset.annotate(
            _expires=logic.expiry_expression(info.context.request.organization, prefix)
        )
        return queryset, [value.resolve("_expires")]

    reference: auto

    @strawberry_django.order_field(
        description="By when it, or a part of it, was last measured; never measured last either way"
    )
    def last_measured(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        queryset = queryset.annotate(
            _measured_order=measuring.last_measured_expression(info, prefix)
        )
        nulls_last = {
            Ordering.ASC: Ordering.ASC_NULLS_LAST,
            Ordering.DESC: Ordering.DESC_NULLS_LAST,
        }
        return queryset, [nulls_last.get(value, value).resolve("_measured_order")]

    @strawberry_django.order_field(
        description="By when it last took part in an event; never used last either way"
    )
    def last_used(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        queryset = queryset.annotate(
            _used_order=measuring.last_used_expression(info, prefix)
        )
        nulls_last = {
            Ordering.ASC: Ordering.ASC_NULLS_LAST,
            Ordering.DESC: Ordering.DESC_NULLS_LAST,
        }
        return queryset, [nulls_last.get(value, value).resolve("_used_order")]

    @strawberry_django.order_field(description="By the name of what it is part of")
    def part_of(
        self, info: Info, queryset: QuerySet, value: Ordering, prefix: str
    ) -> tuple[QuerySet, list]:
        return queryset, [value.resolve(f"{prefix}part_of__name")]

    @strawberry_django.order_field(
        description="By the value it holds under `key`, as its kind declares it: a number as a number, a DATE as a date, a CHOICE in the order of its choices, other text by collation. Unset, archived or withheld values sort as null"
    )
    def attribute(
        self, info: Info, queryset: QuerySet, value: AttributeOrder, prefix: str
    ) -> tuple[QuerySet, list]:
        shown, ranks, ranked = _by_attribute(info, value.key, prefix)
        if shown is None:  # no kind declares it: every value sorts as null
            return queryset, []
        held = KeyTransform(value.key, f"{prefix}attributes")
        text = KeyTextTransform(value.key, f"{prefix}attributes")
        if ranks:
            queryset = queryset.annotate(_attr_rank=Case(*ranks, default=None))
        queryset = queryset.annotate(
            _attr_type=Func(held, function="jsonb_typeof", output_field=TextField())
        ).annotate(
            _attr_number=Case(
                When(
                    shown & ~ranked & Q(_attr_type="number"),
                    then=Cast(text, FloatField()),
                ),
                default=None,
            ),
            _attr_text=Case(
                When(shown & ~ranked & ~Q(_attr_type="number"), then=text), default=None
            ),
        )
        order = value.order
        return queryset, [
            *([order.resolve("_attr_rank")] if ranks else []),
            order.resolve("_attr_number"),
            order.resolve("_attr_text"),
        ]


@strawberry_django.order_type(models.Protocol)
class ProtocolOrder:
    name: auto
    created_at: auto


@strawberry_django.order_type(models.Event)
class EventOrder:
    start: auto
    created_at: auto


@strawberry_django.order_type(models.PlannedEvent)
class PlannedEventOrder:
    start: auto
    created_at: auto


@strawberry_django.order_type(models.Project)
class ProjectOrder:
    name: auto
    created_at: auto


@strawberry_django.order_type(models.Storage)
class StorageOrder:
    name: auto
    created_at: auto
    id: auto


@strawberry_django.order_type(models.Placement)
class PlacementOrder:
    placed_at: auto
    removed_at: auto
    id: auto
