import strawberry_django
from django.db.models import QuerySet
from kante.types import Info
from strawberry import auto
from strawberry_django import Ordering

from entity import logic, models


@strawberry_django.order_type(models.EntityKind)
class EntityKindOrder:
    label: auto
    key: auto
    created_at: auto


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


@strawberry_django.order_type(models.Protocol)
class ProtocolOrder:
    name: auto
    created_at: auto


@strawberry_django.order_type(models.ProtocolEvent)
class ProtocolEventOrder:
    start: auto
    created_at: auto


@strawberry_django.order_type(models.MeasurementEvent)
class MeasurementEventOrder:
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
