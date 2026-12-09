import strawberry_django
from strawberry import auto

from entity import models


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
    expires_on: auto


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
