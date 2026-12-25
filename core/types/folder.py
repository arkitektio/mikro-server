"""The two organisational types: a raw `File`, and the `Folder` things are filed in.

Split out of the former `core/types/image.py`, which held these alongside `Image`, `Table`,
`ROI` and the twenty-odd `View` types. Those are gone; these two are all that survived, and
they were never image-specific -- a folder files array datasets, table datasets, mesh
collections and annotation collections just as readily.
"""

import datetime
import logging
from typing import TYPE_CHECKING, Annotated, Optional, cast

import kante
import strawberry
from arkitekt_datalayer.scalars import ByteCount
from arkitekt_datalayer.types import BigFileStore
from django.db.models import Prefetch, QuerySet
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON
from strawberry_django.pagination import OffsetPaginationInput

from core import enums, filters, models, order
from core.logic import file_duplicates
from core.scoping import for_org
from core.types._shared import (
    DESCRIPTORS_DESCRIPTION,
    OrgScoped,
    apply_link_filters,
    build_prescoped_queryset,
    resolve_descriptors,
)
from core.types.auth import Client, Organization, ProvenanceEntry, Task, User
from embeddings.strawberry import Embedding, embedding_of

if TYPE_CHECKING:
    # Runtime imports here would cycle: each of these modules imports this one back.
    from core.types.array_dataset import AnnotationCollection, ArrayDataset
    from core.types.coords import Fixture, MeshCollection
    from core.types.file_link import FileLink
    from core.types.metadata import FileMetadata
    from core.types.table_dataset import TableDataset

logger = logging.getLogger(__name__)


#: Where a page of files keeps its SOURCE links, with each array dataset's tile fields.
_SOURCE_LINKS_ATTR = "_prefetched_source_links"


def _source_links_prefetch(info: Info) -> Prefetch:
    """A page of files' SOURCE links in one query, and what their datasets' tiles read.

    The tile fields (`shape`, `axisNames`, `multiscale`, `fullLens`, `defaultScene`) carry
    their own prefetch hints, but those apply to a list of datasets, not to datasets reached
    through a link's `container` union. So the link queryset prefetches the same rows, under
    the same attribute names the dataset resolvers read (`core.types.array_dataset`).
    """
    from core.types.array_dataset import _FULL_LENSES_ATTR, _NOMINATING_LENS_ATTR

    whole = models.ArrayLens.objects.filter(slices=[]).order_by("pk")
    links = (
        models.FileLink.objects.filter(
            direction=enums.FileLinkDirectionChoices.SOURCE.value
        )
        .select_related(
            "dataset", "table_dataset", "mesh_collection", "annotation_collection"
        )
        .prefetch_related(
            "dataset__data_arrays",
            "dataset__coordinate_system__axes",
            Prefetch("dataset__lenses", queryset=whole, to_attr=_FULL_LENSES_ATTR),
            Prefetch(
                "dataset__lenses",
                queryset=whole.select_related("default_scene"),
                to_attr=_NOMINATING_LENS_ATTR,
            ),
        )
        .order_by("pk")
    )
    return Prefetch("links", queryset=links, to_attr=_SOURCE_LINKS_ATTR)


def _asks_only_sources(filters_input: filters.FileLinkFilter | None) -> bool:
    """Whether a `derivedContainers` filter is answered by the prefetched links: none, or `direction: SOURCE` alone."""
    if filters_input is strawberry.UNSET or filters_input is None:
        return True
    for name, value in vars(filters_input).items():
        if value is strawberry.UNSET or value is None:
            continue
        if name == "direction" and value == enums.FileLinkDirection.SOURCE:
            continue
        return False
    return True


@kante.django_type(
    models.File,
    filters=filters.FileFilter,
    pagination=True,
    federated=True,
    ordering=order.FileOrder,
    description="A file in its original format (e.g. a microscopy vendor file), stored in a BigFileStore. Files are the raw bytes that array datasets, table datasets and mesh collections are converted from.",
)
class File:
    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    id: auto
    name: auto
    created_at: datetime.datetime = kante.django_field(
        description="When this file was registered"
    )
    store: BigFileStore
    folder: Optional["Folder"] = kante.django_field(
        description="The folder this file is filed in, or null once its folder was deleted (deleting a folder unfiles what is in it and destroys nothing). Organisational only: it says where a user keeps the file, nothing about its contents"
    )

    @kante.django_field(
        description=(
            "The containers converted out of this file: the datasets a converter wrote from it, one per series. **Not a derivation** -- a file has no coordinate system, so these "
            "links claim no geometry and place nothing; they say only that this file's bytes and that data are the same thing"
        ),
        prefetch_related=[_source_links_prefetch],
    )
    def derived_containers(
        self,
        info: Info,
        filters: filters.FileLinkFilter | None = strawberry.UNSET,
        pagination: OffsetPaginationInput | None = None,
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming this file as a source: from the page's prefetch when the filter allows, one query otherwise."""
        prefetched = getattr(self, _SOURCE_LINKS_ATTR, None)
        if prefetched is not None and _asks_only_sources(filters):
            links = list(prefetched)
        else:
            links = apply_link_filters(
                self.links.filter(
                    direction=enums.FileLinkDirectionChoices.SOURCE.value
                ).order_by("pk"),
                filters,
                info,
            )
        if pagination is None:
            return list(links)
        offset = pagination.offset or 0
        if pagination.limit is None or pagination.limit < 0:
            return list(links[offset:])
        return list(links[offset : offset + pagination.limit])

    @kante.django_field(
        description="How many containers `derivedContainers` lists, optionally of one kind: a count for a tile, without loading the links",
        prefetch_related=[_source_links_prefetch],
    )
    def derived_containers_count(
        self, info: Info, kind: enums.FileLinkContainerKind | None = None
    ) -> int:
        """The number of SOURCE links of this file, from the page's prefetch when there is one."""
        column = filters.FILE_LINK_CONTAINER_COLUMNS[kind] if kind is not None else None
        prefetched = getattr(self, _SOURCE_LINKS_ATTR, None)
        if prefetched is not None:
            return sum(
                1
                for link in prefetched
                if column is None or getattr(link, f"{column}_id") is not None
            )
        links = self.links.filter(direction=enums.FileLinkDirectionChoices.SOURCE.value)
        if column is not None:
            links = links.filter(**{f"{column}__isnull": False})
        return links.count()

    @kante.django_field(
        description="The containers this file was written from: the dataset exported to OME-TIFF, the mesh collection written to STL. The mirror of `derivedContainers`",
        prefetch_related=["links__file"],
    )
    def exported_from(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming this file as a rendition."""
        return apply_link_filters(
            self.links.filter(
                direction=enums.FileLinkDirectionChoices.RENDITION.value
            ).order_by("pk"),
            filters,
            info,
        )

    @kante.django_field(
        description="What this file says of itself, as apps read it out: one entry per part read (the images of a LIF), and one of the whole file where that was read. Ask for `metadata` inside only where it is shown: a header can be large",
        prefetch_related=["metadata"],
    )
    def metadata(
        self, info: Info
    ) -> list[Annotated["FileMetadata", strawberry.lazy("core.types.metadata")]]:
        """The parts of this file that were read, in the order of their names."""
        return sorted(self.metadata.all(), key=lambda row: row.series_identifier)

    provenance_entries: list["ProvenanceEntry"] = kante.django_field(
        description="Provenance entries for this file"
    )
    creator: User = kante.django_field(description="The user who created this file")
    created_through: Task | None = kante.django_field(
        description="The task this file was created through, if any"
    )
    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )
    organization: Organization = kante.django_field(
        description="The organization this file belongs to"
    )
    size: float | None = kante.django_field(description="The size of the file in bytes")
    content_type: str | None = kante.django_field(
        description="The content type of the file"
    )

    @kante.django_field(
        description=(
            "The other files of this organization holding the same bytes: the same store, or one whose `digest` and size are this file's. Empty while this file's "
            "digest is owed (`store.digest` is null), and read only -- nothing is merged; both files stand until someone deletes one"
        ),
        select_related=["store"],
    )
    def duplicates(self, info: Info) -> list["File"]:
        """The files sharing this one's bytes, oldest first."""
        return cast(
            list[File],
            list(
                file_duplicates.duplicates_of(
                    cast(models.File, self), for_org(models.File, info)
                )
            ),
        )

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.File], info: Info, **kwargs: object
    ) -> QuerySet[models.File]:
        return build_prescoped_queryset(info, queryset)


@strawberry.type(
    description="Files holding one set of bytes: the same digest and size. What keeping one of them would free is `redundantBytes`"
)
class DuplicateFileGroup:
    digest: str = strawberry.field(
        description="The bytes' digest (`BigFileStore.digest`)"
    )
    size: ByteCount = strawberry.field(description="The size of each copy, in bytes")
    files: list[File] = strawberry.field(
        description="The files holding these bytes, oldest first"
    )
    redundant_bytes: ByteCount = strawberry.field(
        description="The bytes stored more than once: the size times the copies past the first"
    )


@kante.django_type(
    models.Folder,
    filters=filters.FolderFilter,
    ordering=order.FolderOrder,
    pagination=True,
    description="A folder is a collection of the things mikro stores. It mimics a folder in a file system and is the top-level container for organising data.",
)
class Folder(OrgScoped):
    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors, description=DESCRIPTORS_DESCRIPTION
    )

    id: auto
    files: list["File"]
    # The four containers `FileLink` calls "a thing holding data". Being in a folder says
    # nothing about where any of them sit in space.
    array_datasets: list[
        Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")]
    ] = kante.django_field(description="The array datasets filed in this folder")
    table_datasets: list[
        Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")]
    ] = kante.django_field(description="The table datasets filed in this folder")
    mesh_collections: list[
        Annotated["MeshCollection", strawberry.lazy("core.types.coords")]
    ] = kante.django_field(description="The mesh collections filed in this folder")
    annotation_collections: list[
        Annotated["AnnotationCollection", strawberry.lazy("core.types.array_dataset")]
    ] = kante.django_field(
        description="The annotation collections filed in this folder"
    )
    fixtures: list[Annotated["Fixture", strawberry.lazy("core.types.coords")]] = (
        kante.django_field(description="The fixtures filed in this folder")
    )
    parent: Optional["Folder"]
    children: list["Folder"]
    description: str | None
    name: str
    provenance_entries: list["ProvenanceEntry"] = kante.django_field(
        description="Provenance entries for this folder"
    )
    is_default: bool

    @kante.django_field(
        description="This folder's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    created_at: datetime.datetime
    creator: User
    created_through: Task | None = kante.django_field(
        description="The task this folder was created through, if any"
    )
    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )

    @kante.django_field()
    def pinned(self, info: Info) -> bool:
        return (
            cast(models.Folder, self)
            .pinned_by.filter(id=info.context.request.user.id)
            .exists()
        )

    @kante.django_field()
    def tags(self, info: Info) -> list[str]:
        # Was `cast(models.Image, self)` before the split -- a copy-paste that happened to
        # work because the cast is a no-op at runtime.
        return cast(models.Folder, self).tags.slugs()

    @kante.django_field(
        description="The folders this one sits in, outermost first and its own parent last: the path a file browser shows above it. Empty for a root folder",
        graphql_type=list["Folder"],
    )
    def ancestors(self, root: models.Folder) -> list[models.Folder]:
        # A walk up `parent`, one row per level: folders are filing, so a chain is a
        # handful deep. The cap and the seen-set keep a corrupted cycle from hanging the
        # request -- `parent` is a plain FK, nothing in the schema forbids one.
        chain: list[models.Folder] = []
        seen = {root.pk}
        current = root.parent
        while current is not None and current.pk not in seen and len(chain) < 64:
            seen.add(current.pk)
            chain.append(current)
            current = current.parent
        chain.reverse()
        return chain
