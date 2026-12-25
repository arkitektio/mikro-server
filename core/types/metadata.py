import datetime
from typing import TYPE_CHECKING, Annotated

import kante
import strawberry
import strawberry_django
from kante.types import Info
from strawberry import auto

from core import models, scalars
from core.types.auth import Client, Task, User

if TYPE_CHECKING:
    from core.types.folder import File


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


@kante.django_type(
    models.FileMetadata,
    description="What a file says of itself, as an app read it out: Leica's XML, a DICOM header, an OME document. Kept once with the bytes, however many datasets were made of them",
)
class FileMetadata:
    """What a file, or one image in it, says of itself."""

    id: auto
    file: Annotated["File", strawberry.lazy("core.types.folder")] = kante.django_field(
        description="The file that says it"
    )
    series_identifier: str = kante.django_field(
        description="The part of the file it is of, as `FileLink.seriesIdentifier` names it. Empty: the whole file"
    )
    format: str | None = kante.django_field(
        description="The format it was read from, e.g. 'leica-lif'"
    )
    read_at: datetime.datetime = kante.django_field(
        description="When it was last read out of the file"
    )
    creator: User | None = kante.django_field(description="Who read it last")
    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was read through: its app, release and device"
    )
    created_through: Task | None = kante.django_field(
        description="The task it was read through, if any"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned that task: who asked for it",
    )

    @kante.django_field(description="What it says, as a JSON object")
    def metadata(self, info: Info) -> scalars.Any:
        """What it says."""
        return self.metadata
