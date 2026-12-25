from typing import cast

import kante
import strawberry
from arkitekt_datalayer.datalayer import get_current_datalayer
from kante.types import Info
from pydantic import BaseModel, Field

from core import models, scalars, types
from core.creation import CreationContext
from core.inputs.file_link import ExportOfInput, ExportOfSpec
from core.logic import deletion as deletion_logic
from core.logic import file_link as file_link_logic
from core.logic import file_metadata as file_metadata_logic
from core.mutations._generic import make_delete, parse_json_object, self_owner
from core.scoping import get_for_org


class FromFileLikeModel(BaseModel):
    file: str = Field(description="The uploaded big-file store to create the file from")
    file_name: str = Field(description="The name of the file")
    folder: str | None = Field(
        default=None,
        description="The ID of the folder to put the file in (defaults to the current default folder)",
    )
    export_of: list[ExportOfSpec] | None = Field(
        default=None, description="The containers this file was written from"
    )


@kante.pydantic_input(
    FromFileLikeModel,
    description="Input for creating a file record from an uploaded big-file store",
)
class FromFileLike:
    """Input for creating a file record from an uploaded big-file store"""

    file: scalars.FileLike = strawberry.field(
        description="The uploaded big-file store to create the file from"
    )
    file_name: str = strawberry.field(description="The name of the file")
    folder: strawberry.ID | None = strawberry.field(
        default=None,
        description="The ID of the folder to put the file in (defaults to the current default folder)",
    )
    export_of: list[ExportOfInput] | None = strawberry.field(
        default=None,
        description=(
            "Optional statement of what this file was written from: the dataset exported to OME-TIFF, the mesh collection written to STL. Recorded as a link between data and "
            "bytes, deliberately not as a coordinate-graph edge -- a file has no space, so there is no map to state. The mirror of `sourceFiles` on a container's create mutation; "
            "use `linkFile` to record an export against a file that already exists"
        ),
    )


def from_file_like(
    info: Info,
    input: FromFileLike,
) -> types.File:
    parsed = input.to_pydantic()
    store = get_for_org(models.BigFileStore, info, id=parsed.file)
    dl = get_current_datalayer()
    store.fill_info(dl)

    ctx = CreationContext.from_info(info)
    folder = (
        get_for_org(models.Folder, info, id=parsed.folder)
        if parsed.folder
        else models.Folder.objects.get_current_default(ctx)
    )

    file = models.File.objects.create(
        folder=folder,
        creator=ctx.user,
        organization=ctx.organization,
        membership=ctx.membership,
        # The supplied name, not the store's. `fileName` was required and then ignored, so a
        # client that passed "cells.czi" got whatever name the upload grant happened to
        # record -- the store's is the fallback, not the answer.
        name=parsed.file_name or store.original_file_name,
        # The store's own measurement, not a second HEAD. `fill_info` above has just read
        # this, so re-reading it here could only produce a number that disagrees -- and the
        # call it replaces passed the raw `key` rather than `build_object_key(...)`, so under
        # a bucket with a configured `subpath` it would have been asking about the wrong
        # object. Null when the measurement failed, which `File.size` allows.
        size=store.size_bytes,
        content_type=store.content_type,
        store=store,
        **ctx.provenance_kwargs(),
    )

    file_link_logic.write_export_links(
        info, file=file, export_of=parsed.export_of or [], ctx=ctx
    )

    return strawberry.cast(types.File, file)


class DeleteFileInputModel(BaseModel):
    id: str = Field(description="The ID of the file to delete")
    cascade: bool = Field(default=False, description=deletion_logic.CASCADE_DESCRIPTION)


@kante.pydantic_input(
    DeleteFileInputModel, description="Input for deleting a file by ID"
)
class DeleteFileInput:
    """Input for deleting a file by ID"""

    id: strawberry.ID = strawberry.field(description="The ID of the file to delete")
    cascade: bool = strawberry.field(
        default=False, description=deletion_logic.CASCADE_DESCRIPTION
    )


class UpdateFileInputModel(BaseModel):
    id: str = Field(description="The ID of the file to rename")
    name: str = Field(description="The new name")


@kante.pydantic_input(
    UpdateFileInputModel,
    description="Input for renaming a file. The name is the whole of what is editable: the bytes are the store's, and a different file is a new upload",
)
class UpdateFileInput:
    """Input for renaming a file"""

    id: strawberry.ID = strawberry.field(description="The ID of the file to rename")
    name: str = strawberry.field(description="The new name")


def update_file(info: Info, input: UpdateFileInput) -> types.File:
    """Rename a file. Only its record changes: the stored object keeps its key."""
    parsed = input.to_pydantic()
    name = parsed.name.strip()
    if not name:
        raise ValueError("A file needs a name")
    file = get_for_org(models.File, info, id=parsed.id)
    file.name = name
    file.save()
    return cast(types.File, strawberry.cast(types.File, file))


class SetFileMetadataInputModel(BaseModel):
    file: str = Field(description="The ID of the file that says it")
    metadata_string: str = Field(
        description="What it says, as a JSON string. Must be a JSON object. Replaces what was read of this part before"
    )
    series_identifier: str | None = Field(
        default=None,
        description="The part of the file it is of: the `seriesIdentifier` its datasets name in `sourceFiles`. Omit for the whole file",
        max_length=1000,
    )
    format: str | None = Field(
        default=None,
        description="The format it was read from, e.g. 'leica-lif', 'nikon-nd2', 'dicom'",
        max_length=200,
    )


@kante.pydantic_input(
    SetFileMetadataInputModel,
    description="Input for keeping what a file says of itself (Leica's XML, a DICOM header, an OME document) beside its bytes",
)
class SetFileMetadataInput:
    """Input for keeping what a file says of itself beside its bytes"""

    file: strawberry.ID = strawberry.field(
        description="The ID of the file that says it"
    )
    metadata_string: str = strawberry.field(
        description="What it says, as a JSON string. Must be a JSON object. Replaces what was read of this part before"
    )
    series_identifier: str | None = strawberry.field(
        default=None,
        description="The part of the file it is of: the `seriesIdentifier` its datasets name in `sourceFiles`. Omit for the whole file",
    )
    format: str | None = strawberry.field(
        default=None,
        description="The format it was read from, e.g. 'leica-lif', 'nikon-nd2', 'dicom'",
    )


def set_file_metadata(info: Info, input: SetFileMetadataInput) -> types.FileMetadata:
    """Keep what a file, or one image in it, says of itself."""
    parsed = input.to_pydantic()
    metadata = parse_json_object(parsed.metadata_string, "metadataString")
    if not metadata:
        raise ValueError("metadataString is empty: there is nothing to keep")
    row = file_metadata_logic.write_file_metadata(
        file=get_for_org(models.File, info, id=parsed.file),
        series_identifier=parsed.series_identifier or "",
        format=parsed.format,
        metadata=metadata,
        ctx=CreationContext.from_info(info),
    )
    return cast(types.FileMetadata, strawberry.cast(types.FileMetadata, row))


delete_file = make_delete(
    models.File, DeleteFileInput, owner=self_owner, lineage_kind="file"
)
