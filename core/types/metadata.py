import strawberry
import strawberry_django

from core import models, scalars
from core.types.auth import Client, Task, User


@strawberry_django.type(
    models.MetaSchema,
    description="Schema for unstructured metadata attached to a file.",
)
class MetaSchema:
    """Schema for unstructured metadata attached to a file."""

    id: strawberry.ID
    name: str
    schema: scalars.Any
    creator: User | None = strawberry_django.field(description="The user who made it")
    creator_client: Client | None = strawberry_django.field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    created_through: Task | None = strawberry_django.field(
        description="The task it was made through, if any"
    )
    assigner: User | None = strawberry_django.field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )


@strawberry_django.type(
    models.UnstructuredMeta, description="Unstructured metadata attached to a file."
)
class UnstructuredMeta:
    """Unstructured metadata attached to a file."""

    id: strawberry.ID
    name: str
    meta: scalars.Any
    schema: MetaSchema | None
