import datetime
import hashlib

import strawberry

from core import enums, models, scalars
from core.creation import app_identifier_of
from core.inputs.axes import AxisConstraintInput, IntRangeInput
from core.inputs.coords import (
    AnnotationRelationInput,
    BoundingBoxInput,
    CoordinateInput,
    DescendantOfInput,
    LensRelationInput,
)
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import coords as coords_logic
from core.logic import descriptor_filter
from core.logic import instrument as instrument_logic
from core.logic.descriptor_filter import DescriptorConstraintInput, FitsConstraintInput
from core.scoping import for_org
from core.types.lineage import LineageNodeKind

#: What a `requires` filter says of itself, on every structure that has one.
REQUIRES_DESCRIPTION = (
    "Filter to the objects satisfying every one of these descriptor constraints: the `requires` of a port, handed on unchanged, so a picker offers what the port accepts. "
    "Answered in SQL from the descriptors stored on every row. A key the structure does not declare is refused rather than ignored"
)
from collections.abc import Callable, Sequence
from enum import Enum

import kante
from arkitekt_service.collaborations.filters import SharingFilterMixin
from django.apps import apps as django_apps
from django.db.models import (
    BooleanField,
    Count,
    Exists,
    ExpressionWrapper,
    F,
    Func,
    IntegerField,
    Model,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
)
from django.db.models.expressions import BaseExpression
from django.db.models.functions import Coalesce
from kante.types import Info
from koherent.models import Task as KoherentTask
from koherent.strawberry import TaskCallFilter, task_call_q
from pydantic import ValidationError
from strawberry import auto
from strawberry_django.filters import FilterLookup

from core.input_unions import describe_validation_error
from core.logic import file_duplicates, recording_search, space_graph
from core.logic import file_link as file_link_logic
from core.logic import graph as graph_logic
from embeddings.search import hybrid_search
from optikit.path import said
from recordkit.filter_inputs import ReadFilterInput, ReadSought


@strawberry.input
class FolderChildrenFilter:
    show_children: bool | None = None
    search: str | None = None
    kinds: list[enums.FolderChildKind] | None = strawberry.field(
        default=None,
        description="Only these kinds of thing. Filtered before paging, so a page of tables is a page of tables however many folders and files sit beside them",
    )
    show_converted: bool | None = strawberry.field(
        default=None,
        description=(
            "Also list the containers that were converted from a file (those with a SOURCE file link). Hidden unless this is true, because the file they were made from "
            "is listed already. Any SOURCE link hides a container, wherever its file is kept; a RENDITION link (an export) never does"
        ),
    )


@strawberry.input(
    description=(
        "One container a file link points at: `kind` says which sort of thing it is, `id` says which one. Structured rather than a bare ID because a link can name four "
        "different kinds of container and their ids are drawn from separate sequences -- dataset 3 and table dataset 3 both exist, and an unqualified 3 could not choose"
    )
)
class FileLinkContainerRef:
    """One container a file link points at."""

    kind: enums.FileLinkContainerKind = strawberry.field(
        description="Which sort of container. It fixes which column the filter reads"
    )
    id: strawberry.ID = strawberry.field(
        description="The container's ID, in the sequence its `kind` names"
    )


@strawberry.input(
    description=(
        "What a lens picker is asking for: a destination space, and optionally which sort of candidate. Structured rather than a bare space id because `derivedOnly` and "
        "`asLayer` are qualifications *of* the placeability question -- a lens is not derived or label-shaped in the abstract, it is those things on the way into a particular space"
    )
)
class LensPlaceableFilter:
    """The destination space of a `placeableIn` question, and the narrowings of it."""

    space: strawberry.ID = strawberry.field(
        description="The space to be placed into. A *space*, not a scene: every scene over one world offers the same candidates, so a scene-shaped argument would ask for more than the answer depends on. Pass `scene.worldCoordinateSystem.id` to ask it of a scene"
    )
    derived_only: bool | None = strawberry.field(
        default=None,
        description=(
            "Keep only the lenses that *needed* a lineage tree to get here: the segmentations, deconvolutions and projections placed by an ancestor's registration. What the space "
            "registers directly is dropped, even when it is itself a derived dataset -- it does not need its lineage to be placeable. A narrowing of the candidate list and nothing "
            "more: every lens it keeps is one `createLayer` accepts, and every lens it drops is too"
        ),
    )
    as_layer: enums.LayerKind | None = strawberry.field(
        default=None,
        description=(
            "Keep only the lenses that could source a layer of this kind, named as `LayerKind` names it. The six array kinds require the lens to be drawable at all -- an x and a y axis "
            "of more than one pixel, the gate layer creation applies -- and three ask something further: `LABEL` a primary derivation declaring CATEGORIZED, `RGB` a channel axis with at "
            "least three positions to cut the components from, and `PHASOR` a MICROTIME or SPECTRUM axis. `RGB` is capacity only -- whether those three channels *are* red, green and blue "
            "is not a question any axis can answer, which is why RGB is never inferred. The five container kinds keep the lenses over the container the kind draws: `POINT` and `TRACK` a "
            "table with coordinate columns, `MESH` a mesh collection, `NETWORK` a network collection, `ANNOTATION` an annotation collection; a sparse lens answers `placeableIn` without "
            "`asLayer` only, since nothing draws a matrix. Note that *omitting* this applies no renderability gate, so `IMAGE` is a real narrowing rather than a no-op: the unqualified "
            "filter answers what is placeable, which is a spatial question, not what is drawable"
        ),
    )


#: The extensions each `FileMimeGroup` recognizes. Deliberately a filter-side table and not a
#: stored column: nothing to migrate, nothing to backfill, and no way for the label to drift
#: from the file it describes -- change this dict and every existing file reclassifies.
#:
#: Extension first, `contentType` only as a fallback, because a CZI/LIF/ND2 uploads as
#: `application/octet-stream`: a content-type rule would file every vendor image under OTHER,
#: which is exactly the set worth being able to find.
_MIME_GROUP_EXTENSIONS: dict[str, tuple[str, ...]] = {
    enums.FileMimeGroup.IMAGE.value: (
        "czi",
        "lif",
        "nd2",
        "oib",
        "oif",
        "lsm",
        "ims",
        "scn",
        "svs",
        "ndpi",
        "vsi",
        "dv",
        "ome.tiff",
        "ome.tif",
        "tiff",
        "tif",
        "png",
        "jpg",
        "jpeg",
        "gif",
        "bmp",
    ),
    enums.FileMimeGroup.TABLE.value: (
        "csv",
        "tsv",
        "parquet",
        "feather",
        "arrow",
        "xlsx",
        "xls",
    ),
    enums.FileMimeGroup.MESH.value: ("stl", "obj", "ply", "off", "glb", "gltf"),
    enums.FileMimeGroup.ANNOTATION.value: ("geojson", "roi", "xml"),
    enums.FileMimeGroup.DOCUMENT.value: (
        "pdf",
        "txt",
        "md",
        "rst",
        "docx",
        "json",
        "yaml",
        "yml",
    ),
    enums.FileMimeGroup.ARCHIVE.value: ("zip", "tar", "gz", "tgz", "bz2", "7z"),
}

#: The `contentType` prefix each group falls back to when the extension says nothing.
_MIME_GROUP_PREFIXES: dict[str, tuple[str, ...]] = {
    enums.FileMimeGroup.IMAGE.value: ("image/",),
    enums.FileMimeGroup.TABLE.value: ("text/csv", "text/tab-separated-values"),
    enums.FileMimeGroup.DOCUMENT.value: ("text/", "application/pdf"),
    enums.FileMimeGroup.ARCHIVE.value: (
        "application/zip",
        "application/x-tar",
        "application/gzip",
    ),
}


def _mime_group_q(prefix: str, group: enums.FileMimeGroup) -> Q:
    """Files whose extension -- or failing that, whose content type -- puts them in this group.

    OTHER is the complement rather than a list of its own: anything no group claims. Built
    that way so the groups stay exhaustive by construction, and adding an extension to one of
    them removes it from OTHER in the same edit.
    """
    value = group.value if hasattr(group, "value") else group

    def claim(name: str) -> Q:
        query = Q()
        for extension in _MIME_GROUP_EXTENSIONS.get(name, ()):
            query |= Q(**{f"{prefix}name__iendswith": f".{extension}"})
        for content_type in _MIME_GROUP_PREFIXES.get(name, ()):
            query |= Q(**{f"{prefix}content_type__istartswith": content_type})
        return query

    if value != enums.FileMimeGroup.OTHER.value:
        return claim(value)

    claimed = Q()
    for name in _MIME_GROUP_EXTENSIONS:
        claimed |= claim(name)
    return ~claimed


def _file_ids_with_links(direction: str | None = None) -> QuerySet:
    """The ids of every file carrying a link, or only one in the given direction.

    A values-list for a `pk__in` test rather than a join to negate: see `not_derived`.
    """
    links = models.FileLink.objects.all()
    if direction is not None:
        links = links.filter(direction=direction)
    return links.values("file_id")


def _link_exclusion(prefix: str, ids: QuerySet, *, negate: bool) -> Q:
    """`pk__in` these ids, or its complement."""
    matches = Q(**{f"{prefix}id__in": ids})
    return ~matches if negate else matches


def _containers_with_source_file(column: str) -> QuerySet:
    """The ids of every container of one kind some file was converted into.

    A values-list for a `pk__in` test, for the same reason as `_file_ids_with_links`.
    """
    return models.FileLink.objects.filter(
        direction=enums.FileLinkDirectionChoices.SOURCE.value,
        **{f"{column}__isnull": False},
    ).values(f"{column}_id")


def _container_link_q(
    prefix: str, ref: "FileLinkContainerRef", direction: str | None = None
) -> Q:
    """Files linked to the container this ref names, optionally in one direction only.

    The kind -> column mapping comes from `core.logic.file_link.column_for_kind`, which is
    composed from the same two tables the writers use -- so a filter and a mutation cannot
    disagree about which column a kind means.
    """
    column = file_link_logic.column_for_kind(ref.kind)
    lookup = {f"{prefix}links__{column}_id": ref.id}
    if direction is not None:
        lookup[f"{prefix}links__direction"] = direction
    return Q(**lookup)


# Mixins: reusable filter fields shared across filter types. All methods are
# prefix-aware so they compose correctly when the filter is nested inside
# another filter (the prefix carries the relation path).


@strawberry.input
class IdsFilterMixin:
    @kante.filter_field(description="Filter by list of IDs")
    def ids(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}id__in": value})


@strawberry.input
class ColumnOptionFilter:
    """Narrowings of a picker's options, shared by every options query.

    One input for all four -- `colorByOptions` and `filterByOptions` over a mesh collection,
    `labelColorByOptions` and `labelFilterByOptions` over a lens -- because they narrow one set: which columns are reachable, which roles
    they declare and which table they read from are questions about the candidates, not about
    what a caller intends to do with them.

    A plain input rather than a `kante.filter_type`, and applied in Python rather than in SQL,
    because there is no single queryset behind an option: it is a (join path, table, column)
    triple derived from a graph walk and a schema walk. The same reason `FolderChildrenFilter`
    is shaped this way.
    """

    search: str | None = strawberry.field(
        default=None,
        description="Case-insensitive substring, matched against the column's name, its `longName` and the name of the table it lives in. The same `icontains` the list queries' `search` uses",
    )
    controls: list[enums.ColumnControl] | None = strawberry.field(
        default=None,
        description="Keep only the options admitting these controls: MEASURE for the ones taking a colormap and a range, CATEGORICAL for the ones taking a value set",
    )
    roles: list[enums.ColumnRole] | None = strawberry.field(
        default=None,
        description="Keep only the options whose column declares one of these roles. Finer than `controls`, which groups the roles into the two the pickers actually branch on",
    )
    table: strawberry.ID | None = strawberry.field(
        default=None,
        description="Keep only the options whose value is **read from** this table -- the terminal one, not a table the `joinPath` passes through on the way. An option hopping from A into B is kept by `table: B` and dropped by `table: A`",
    )
    direct_only: bool | None = strawberry.field(
        default=None,
        description="Keep only the options whose `joinPath` is empty -- the columns of the tables the collection's ids key directly, with no `references` hop",
    )


@strawberry.input
class NameSearchFilterMixin:
    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})


# The two mixins below are the semantic twins of the two above, for the models that carry an
# embedding (``embeddings.models.EmbeddedDescriptionMixin``: Folder, ArrayDataset,
# TableDataset). Same lexical leg, OR "the query means the description"; lexical hits rank
# first, then by similarity. Nested use (``prefix``) stays lexical -- the filter agent's
# parent is what gets ordered, not the child.
@strawberry.input
class SemanticSearchFilterMixin:
    """``search`` = full-text on the name OR semantic similarity to name + description."""

    @kante.filter_field(
        description="Search by name (full-text) or by the meaning of the query against name and description. Ranked: an exact match, then a prefix, then other textual matches by trigram similarity, then by meaning; an explicit `ordering` replaces that ranking"
    )
    def search(
        self, info: Info, queryset: QuerySet, value: str, prefix: str
    ) -> tuple[QuerySet, Q]:
        """Annotate the distance and OR the semantic predicate onto the full-text one."""
        return hybrid_search(
            queryset, prefix, value, Q(**{f"{prefix}name__search": value}), "name"
        )


@strawberry.input
class SemanticNameSearchFilterMixin:
    """``search`` = substring of the name OR semantic similarity to name + description."""

    @kante.filter_field(
        description="Search by name (case-insensitive substring) or by the meaning of the query against name and description. Ranked: an exact match, then a prefix, then other textual matches by trigram similarity, then by meaning; an explicit `ordering` replaces that ranking"
    )
    def search(
        self, info: Info, queryset: QuerySet, value: str, prefix: str
    ) -> tuple[QuerySet, Q]:
        """Annotate the distance and OR the semantic predicate onto the substring one."""
        return hybrid_search(
            queryset, prefix, value, Q(**{f"{prefix}name__icontains": value}), "name"
        )


@strawberry.input
class CreatedAtFilterMixin:
    @kante.filter_field(description="Filter for items created before this datetime")
    def created_before(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}created_at__lt": value})

    @kante.filter_field(description="Filter for items created after this datetime")
    def created_after(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}created_at__gt": value})


@strawberry.input
class OwnedFilterMixin(CreatedAtFilterMixin):
    @kante.filter_field(description="Filter by the creator's subject ID")
    def owner(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}creator__sub": value})


@strawberry.input
class PinnedFilterMixin:
    @kante.filter_field(
        description="Filter by whether the current user has pinned the item"
    )
    def pinned(self, info: Info, value: bool, prefix: str) -> Q:
        if value:
            return Q(**{f"{prefix}pinned_by": info.context.request.user})
        return ~Q(**{f"{prefix}pinned_by": info.context.request.user})


@strawberry.input
class TagsFilterMixin:
    @kante.filter_field(description="Filter by tag names")
    def tags(
        self, info: Info, queryset: QuerySet, value: list[str], prefix: str
    ) -> tuple[QuerySet, Q]:
        # Multiple matching tags would duplicate rows on the join.
        return queryset.distinct(), Q(**{f"{prefix}tags__name__in": value})


@strawberry.input
class DerivationKeyFilterMixin:
    @kante.filter_field(
        description="Only what its app called this output (`mask`): the `key` it was created with. Roots carry `root`"
    )
    def key(self, info: Info, value: scalars.DerivationKey, prefix: str) -> Q:
        return Q(**{f"{prefix}key": value})


@strawberry.input
class CreatedThroughFilterMixin:
    @kante.filter_field(
        description="Filter by the rekuest task id the item was created through"
    )
    def created_through_task(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}created_through__task_id": value})

    @kante.filter_field(
        description="Filter by the database ID of the task the item was created through (the `createdThrough { id }` field)"
    )
    def created_through(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match items created through the task with this database ID."""
        return Q(**{f"{prefix}created_through_id": value})

    @kante.filter_field(
        description="Filter by what was called to make the item: the action, and the args it ran with"
    )
    def made_by(self, info: Info, value: TaskCallFilter, prefix: str) -> Q:
        """Match items whose creating task ran this action with these args."""
        return task_call_q(value, f"{prefix}created_through__")

    @kante.filter_field(
        description="Filter by the sub of the user that assigned the creating task"
    )
    def assigned_by(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        # Hits the denormalized FK on the model itself; the join through the
        # (very large) task table would scale with the user's task count.
        return Q(**{f"{prefix}created_through_by__sub": value})

    @kante.filter_field(
        description="Filter by the database ID of the user that assigned the creating task (the `createdThroughBy { id }` field)"
    )
    def created_through_by(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match items whose creating task was assigned by the user with this database ID."""
        return Q(**{f"{prefix}created_through_by_id": value})


@strawberry.input
class CreatedWithAppFilterMixin:
    """For models that record their client: the app a row was made with."""

    @kante.filter_field(
        description="Filter by the app it was made with (its identifier, e.g. 'openuc'): through one of the app's clients, by a task or not"
    )
    def created_with_app(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}creator_client__release__app__identifier": value})


# Store filters


# Folder filter (needed by ImageFilter/FileFilter as a nested filter)


@kante.filter_type(models.Folder)
class FolderFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    SemanticSearchFilterMixin,
    OwnedFilterMixin,
    PinnedFilterMixin,
    TagsFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    id: auto
    name: FilterLookup[str] | None
    description: FilterLookup[str] | None
    is_default: bool | None

    @kante.filter_field(
        description="Filter for folders with (true) or without (false) a parent"
    )
    def parentless(self, info: Info, value: bool, prefix: str) -> Q:
        if value:
            return Q(**{f"{prefix}parent": None})
        return ~Q(**{f"{prefix}parent": None})

    @kante.filter_field(
        description="Filter by the parent folder (list the children of a folder)"
    )
    def parent(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match folders that are direct children of the folder with this ID."""
        return Q(**{f"{prefix}parent_id": value})


@kante.filter_type(models.File)
class FileFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.File, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None
    size: FilterLookup[int] | None
    content_type: FilterLookup[str] | None

    @kante.filter_field(description="Filter by the folder this file belongs to")
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}folder_id__in": value})

    @kante.filter_field(
        description="Filter for files that share their bytes (`store.digest` and size) with another file of the organization (`true`), or with none (`false`). A file whose digest is still owed shares with none"
    )
    def duplicated(self, info: Info, value: bool, prefix: str) -> Q:
        """Match files whose digest and size another file of the organization has too."""
        q = Q(
            **{
                f"{prefix}pk__in": file_duplicates.duplicated(
                    for_org(models.File, info)
                ).values("pk")
            }
        )
        return q if value else ~q

    @kante.filter_field(
        description=(
            "Filter for files nothing was exported into: the raw sources a converter read, as opposed to the files written out of data already here. Reads the file's links, "
            "which replaced the `origins` M2M -- that column was never written by any resolver, so this filter used to answer `true` for every file in the database"
        )
    )
    def not_derived(self, info: Info, value: bool, prefix: str) -> Q:
        """Match files nothing here was exported into."""
        # A subquery, not `~Q(links__direction=...)`. Negating a to-many lookup is correct on
        # its own, but the moment a second `links__` lookup lands in the same query -- say
        # `{notDerived: true, sourceOf: {...}}` -- Django builds a second join and the
        # negation stops meaning what it reads as. `_derived_dataset_ids` already draws this
        # line on the dataset side; this is the same shape.
        return _link_exclusion(
            prefix,
            _file_ids_with_links(
                direction=enums.FileLinkDirectionChoices.RENDITION.value
            ),
            negate=value,
        )

    @kante.filter_field(
        description=(
            "Filter for files no data references at all -- the uploads nothing was ever converted from and nothing was ever written into. The orphans, in other words: what a "
            "cleanup view wants. `notDerived` is the weaker question (nothing was *exported* into it), so every unlinked file is also notDerived, and not the reverse"
        )
    )
    def unlinked(self, info: Info, value: bool, prefix: str) -> Q:
        """Match files with no links in either direction."""
        return _link_exclusion(prefix, _file_ids_with_links(), negate=value)

    @kante.filter_field(
        description=(
            "Filter to the files this container was produced from -- the CZI a converter read to write its arrays. The file-side mirror of `ArrayDatasetFilter.sourceFile`, and the "
            "reason this takes a `{kind, id}` rather than a bare ID: dataset 3 and table 3 both exist, so an unqualified id could not say which was meant"
        )
    )
    def source_of(
        self, info: Info, queryset: QuerySet, value: "FileLinkContainerRef", prefix: str
    ) -> tuple[QuerySet, Q]:
        """Match files this container was produced from."""
        return queryset.distinct(), _container_link_q(
            prefix, value, direction=enums.FileLinkDirectionChoices.SOURCE.value
        )

    @kante.filter_field(
        description="Filter to the files written out of this container -- the OME-TIFF a dataset was exported to. The opposite direction from `sourceOf`"
    )
    def exported_from(
        self, info: Info, queryset: QuerySet, value: "FileLinkContainerRef", prefix: str
    ) -> tuple[QuerySet, Q]:
        """Match files written out of this container."""
        return queryset.distinct(), _container_link_q(
            prefix, value, direction=enums.FileLinkDirectionChoices.RENDITION.value
        )

    @kante.filter_field(
        description="Filter to the files linked to this container in *either* direction: read into it or written out of it. Use `sourceOf` or `exportedFrom` when the direction matters"
    )
    def linked_to(
        self, info: Info, queryset: QuerySet, value: "FileLinkContainerRef", prefix: str
    ) -> tuple[QuerySet, Q]:
        """Match files linked to this container in either direction."""
        return queryset.distinct(), _container_link_q(prefix, value)

    @kante.filter_field(
        description="Filter to files linked under this series of a multi-series file -- 'series-3' of a LIF. Matches on any link, in either direction"
    )
    def series_identifier(
        self, info: Info, queryset: QuerySet, value: str, prefix: str
    ) -> tuple[QuerySet, Q]:
        """Match files with a link naming this series."""
        return queryset.distinct(), Q(**{f"{prefix}links__series_identifier": value})

    @kante.filter_field(
        description="Filter by whether the file's bytes ever arrived: false finds the `File` rows whose upload was granted and never completed, which carry no store at all"
    )
    def has_store(self, info: Info, value: bool, prefix: str) -> Q:
        """Match files that do or do not have a store."""
        return Q(**{f"{prefix}store__isnull": not value})

    @kante.filter_field(
        description=(
            "Filter by whether the upload completed. **Implies a store**: a file with no store at all is `hasStore: false`, not `populated: false`, so the two are not "
            "complementary and combining `hasStore: false` with `populated: false` matches nothing"
        )
    )
    def populated(self, info: Info, value: bool, prefix: str) -> Q:
        """Match files whose store is (or is not) populated. Storeless files match neither."""
        return Q(**{f"{prefix}store__populated": value})

    @kante.filter_field(
        description="Filter by whether anybody read out what the file says of itself, or attached metadata to it"
    )
    def has_metadata(
        self, info: Info, queryset: QuerySet, value: bool, prefix: str
    ) -> tuple[QuerySet, Q]:
        """Match files that do or do not carry metadata."""
        has_meta = Q(**{f"{prefix}metadata__isnull": False}) | Q(
            **{f"{prefix}unstructured_metas__isnull": False}
        )
        return queryset.distinct(), has_meta if value else ~has_meta

    @kante.filter_field(
        description=(
            "Filter by file extension, case-insensitively and with the leading dot optional: `czi`, `.czi` and `CZI` are the same request, and `ome.tiff` matches only the "
            'double extension. A normalizing convenience over `name: {iEndsWith: ".czi"}`, which is still there if you want the raw lookup'
        )
    )
    def extension(self, info: Info, value: str, prefix: str) -> Q:
        """Match files whose name ends in this extension."""
        suffix = value.strip().lstrip(".")
        if not suffix:
            return Q()
        return Q(**{f"{prefix}name__iendswith": f".{suffix}"})

    @kante.filter_field(
        description=(
            "Filter to the files holding one sort of thing. Derived from the extension at query time and stored nowhere -- see `FileMimeGroup`, which explains why this reads "
            "the name rather than `contentType`. A curated list, so treat it as a picker convenience and filter on `name` or `contentType` when you need an exact answer"
        )
    )
    def mime_group(self, info: Info, value: enums.FileMimeGroup, prefix: str) -> Q:
        """Match files whose extension puts them in this group."""
        return _mime_group_q(prefix, value)


#: The column of a `FileLink` each container kind is named in.
FILE_LINK_CONTAINER_COLUMNS: dict[enums.FileLinkContainerKind, str] = {
    enums.FileLinkContainerKind.DATASET: "dataset",
    enums.FileLinkContainerKind.TABLE_DATASET: "table_dataset",
    enums.FileLinkContainerKind.MESH_COLLECTION: "mesh_collection",
    enums.FileLinkContainerKind.ANNOTATION_COLLECTION: "annotation_collection",
}


@kante.filter_type(models.FileLink)
class FileLinkFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    """Filters for the links between a file and the data it encodes."""

    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.FileLink, queryset, value, prefix)

    id: auto
    direction: enums.FileLinkDirection | None
    series_identifier: FilterLookup[str] | None
    value_relation: enums.ValueRelation | None

    @kante.filter_field(description="Filter by the file side of the link")
    def file(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match links whose file side is this file."""
        return Q(**{f"{prefix}file_id": value})

    @kante.filter_field(
        description="Filter by the sort of container the link names: only the array datasets, only the tables, and so on"
    )
    def container_kind(
        self, info: Info, value: enums.FileLinkContainerKind, prefix: str
    ) -> Q:
        """Match links whose container side is of this kind."""
        return Q(**{f"{prefix}{FILE_LINK_CONTAINER_COLUMNS[value]}__isnull": False})


# Multi-dimensional data system filters


READ_DESCRIPTION = (
    "Only what was recorded like this, by its `recording`: some read of it for which all of this is true. "
    '`read: {parts: [{kind: LASER, wavelength: {min: "556 nm", max: "566 nm"}}, {kind: OBJECTIVE, numericalAperture: {min: 1.3}}]}` '
    "for a 561 nm laser through a high aperture. What nobody recorded is not found"
)


def recorded_ids(value: ReadFilterInput, column: str) -> QuerySet:
    """The ids of the containers with a read like this; `column` is the recording's that names them."""
    try:
        sought = ReadSought.model_validate(said(strawberry.asdict(value)))
    except ValidationError as error:
        raise ValueError(describe_validation_error(error)) from error
    found = recording_search.recorded_with(sought).filter(
        **{f"{column}__isnull": False}
    )
    return found.values(f"{column}_id")


def _read_q(value: ReadFilterInput, column: str, prefix: str) -> Q:
    return Q(**{f"{prefix}id__in": recorded_ids(value, column)})


@kante.filter_type(models.ArrayDataset)
class ArrayDatasetFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    SemanticNameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    id: auto
    name: FilterLookup[str] | None
    description: FilterLookup[str] | None

    @kante.filter_field(
        description=(
            "Filter to the datasets satisfying every one of these descriptor constraints: the `requires` of a port, handed on unchanged, so a picker offers what the port accepts. "
            "Answered in SQL from the descriptors stored on every dataset (`@mikro/value_kind` restored whenever a derivation edge leaving it is drawn). A key datasets do not declare is refused rather than ignored"
        )
    )
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.ArrayDataset, queryset, value, prefix)

    @kante.filter_field(
        description="Only the datasets acquired on this instrument: a state of its modality at one of their anchors names it"
    )
    def instrument(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        instrument = for_org(models.Instrument, info).filter(pk=value).first()
        if instrument is None:
            return Q(**{f"{prefix}pk__in": []})
        return Q(
            **{f"{prefix}id__in": instrument_logic.acquired_dataset_ids(instrument)}
        )

    @kante.filter_field(description=READ_DESCRIPTION)
    def read(self, info: Info, value: ReadFilterInput, prefix: str) -> Q:
        return _read_q(value, "dataset", prefix)

    @kante.filter_field(
        description="Only the datasets acquired on an instrument with this part (or a part merged into it): it was in the instrument, whether or not a channel used it"
    )
    def part(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        part = for_org(models.Part, info).filter(pk=value).first()
        if part is None:
            return Q(**{f"{prefix}pk__in": []})
        return Q(**{f"{prefix}id__in": instrument_logic.part_dataset_ids(part)})

    @kante.filter_field(
        description="Only the datasets acquired on any revision of this setup"
    )
    def setup(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        setup = for_org(models.Setup, info).filter(pk=value).first()
        if setup is None:
            return Q(**{f"{prefix}pk__in": []})
        return Q(
            **{
                f"{prefix}id__in": models.ArrayDataset.objects.filter(
                    instrument_logic.setup_datasets(setup)
                ).values("id")
            }
        )

    @kante.filter_field(
        description="Only objects at least one of these implementations can handle: their `Fits` as `Implementation.fits.compiledPath`, with their agent's hardware."
    )
    def fits(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[FitsConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.fits(models.ArrayDataset, queryset, value, prefix)

    # Filing, not placement. `dataset` below and `placeableIn` ask where the data *is*;
    # these two ask where a user *keeps* it.
    @kante.filter_field(description="Filter by the folder this dataset is filed in")
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match array datasets filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match array datasets filed in any of the given folders."""
        return Q(**{f"{prefix}folder_id__in": value})

    # What a dataset is, is materialized onto `stored_spec` at creation (see ArrayDataset.spec and
    # core.logic.graph.create_pixel_axes), so this reads the column rather than re-deriving the
    # spec in SQL. A stored list holds exactly one spatial member plus a modifier per non-spatial
    # axis type, so JSONB containment gives the all-of semantics directly: two spatial members can
    # never co-occur in a stored list, so `[IMAGE, VOLUME]` matches nothing, and a headless
    # dataset (empty list) is excluded by any non-empty request without a special guard.

    @kante.filter_field(
        description="Filter to datasets satisfying every one of these specs, e.g. [VOLUME, TIMESERIES] for 3D timelapses. Materialized at creation from the axes of the intrinsic coordinate system and the level-0 shape; an axis counts only when it has more than one position, so a stack of one plane is an IMAGE and a single frame is not a TIMESERIES (use `hasAxisTypes` to ask whether an axis is declared at all). A dataset carries one spatial spec (by how many such SPACE axes it has) plus a modifier per non-spatial axis type it has more than one position along (TIMESERIES, MULTICHANNEL, SPECTRAL, FLIM, DISPLACEMENT_FIELD, COORDINATE_FIELD, INDEXED), and TRACE when it is a curve along one measured axis -- `[TRACE]` finds what a chart can draw whole. Two spatial specs together match nothing"
    )
    def spec(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[enums.ArrayDatasetSpec],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        if not value:
            return queryset, Q()
        return queryset, Q(
            **{f"{prefix}stored_spec__contains": [spec.value for spec in value]}
        )

    @kante.filter_field(
        description="Filter to datasets whose intrinsic coordinate system carries every one of these axis types, e.g. [TIME, CHANNEL]. The raw form of `spec`: it asks whether an axis is declared at all, where a spec counts it only when it has more than one position"
    )
    def has_axis_types(
        self, info: Info, queryset: QuerySet, value: list[enums.AxisType], prefix: str
    ) -> tuple[QuerySet, Q]:
        types = {axis_type.value for axis_type in value}
        if not types:
            return queryset, Q()
        queryset, alias = _annotate_axis_type_count(queryset, prefix, types)
        return queryset, Q(**{alias: len(types)})

    @kante.filter_field(
        description="Filter to datasets whose axes match every one of these: [{type: SPACE, size: {gte: 512}, count: {gte: 2}}] for at least two spatial axes of 512 or more pixels, [{type: TIME, count: {exact: 0}}] for none in time. Read off the intrinsic system and the full-resolution shape"
    )
    def axes(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[AxisConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return axes_filtered(queryset, value, prefix)

    @kante.filter_field(
        description="Only the datasets said to be this: what compression had done to their values before they came here. One nobody said anything of is neither"
    )
    def source_compression(
        self, info: Info, value: enums.SourceCompression, prefix: str
    ) -> Q:
        return Q(**{f"{prefix}source_compression": value.value})

    @kante.filter_field(
        description="Filter by whether the dataset carries a resolution pyramid: true for the multiscale ones, false for those with a single level"
    )
    def multiscale(
        self, info: Info, queryset: QuerySet, value: bool, prefix: str
    ) -> tuple[QuerySet, Q]:
        # The same derivation as the `multiscale` property -- more than one level -- as a query.
        alias = f"_{prefix.replace('__', '_')}level_count"
        queryset = _annotate_once(
            queryset, alias, Count(f"{prefix}data_arrays", distinct=True)
        )
        return queryset, Q(**{f"{alias}__gt": 1}) if value else Q(
            **{f"{alias}__lte": 1}
        )

    @kante.filter_field(
        description="Filter by whether the dataset has an edge into a space with real units. False finds the data that is still only pixels, with no pixel size or stage pose recorded. Unrelated to a phasor histogram's `calibrated`, which is about reference correction"
    )
    def has_physical_space(
        self, info: Info, queryset: QuerySet, value: bool, prefix: str
    ) -> tuple[QuerySet, Q]:
        # A physical space is not a thing a dataset owns (RFC-9): it is an edge out of the
        # dataset's space into one whose axes carry units. So "has a physical space" is a
        # question about the graph, and it is asked as one -- an edge whose far side has a
        # united axis.
        physical_space = models.Transformation.objects.filter(
            input_id=OuterRef(f"{prefix}coordinate_system_id"),
            output__axes__unit__isnull=False,
        ).exclude(kind=enums.TransformKindChoices.UNMAPPABLE.value)
        queryset = _annotate_once(
            queryset, "_has_physical_space", Exists(physical_space)
        )
        return queryset, Q(_has_physical_space=value)

    @kante.filter_field(
        description="Filter to datasets rendered in this scene, through their lenses' layers. What is actually staged there -- for what merely could be, use `placeableIn`"
    )
    def scene(
        self, info: Info, queryset: QuerySet, value: strawberry.ID, prefix: str
    ) -> tuple[QuerySet, Q]:
        # The inverse of the `scenes` field, which is itself derived rather than stored:
        # a scene is a composition, so there is no dataset-to-scene column to filter on.
        # Two to-many hops (lenses, then layers), either of which can repeat the row.
        return queryset.distinct(), Q(**{f"{prefix}lenses__layers__scene_id": value})

    @kante.filter_field(
        description="Filter to datasets placeable into this coordinate system: those with a lens whose space reaches it across steps that compose into one affine map, walking the transformation edges. A route crossing a FIELD is not one -- it relates the two spaces by the values of an array, which no renderer can draw with, so such a dataset is not offered and `createLayer` would refuse it. Takes a *space*, not a scene, because that is all the answer depends on -- every scene over one world offers the same candidates. Pass `scene.worldCoordinateSystem.id` to ask it of a scene. What could be staged there -- for what already is, use `scene`"
    )
    def placeable_in(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        space = _placeable_destination(info, value)
        if space is None:
            return Q(pk__in=[])
        placeable = graph_logic.placeable_system_ids_memo(
            getattr(info.context, "_loaders", None), space
        )
        return Q(
            **{f"{prefix}id__in": set(graph_logic.residence_map(placeable).values())}
        )

    @kante.filter_field(
        description="Filter to the datasets computed from this one -- the deconvolutions, segmentations and projections that named a space of it as their parent. Every child, not just the ones it places: a fusion that named it second is listed, and so is a child whose derivation is UNMAPPABLE, since it still came from here"
    )
    def derived_from(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}id__in": _derived_dataset_ids(source_id=value)})

    @kante.filter_field(
        description="Filter to the datasets computed from a dataset (or a lens' dataset), transitively: its children, theirs, down to `depth`. `derivedFrom` is the one-hop case"
    )
    def descendant_of(self, info: Info, value: DescendantOfInput, prefix: str) -> Q:
        spec = value.to_pydantic()
        if (spec.dataset is None) == (spec.lens is None):
            raise ValueError("`descendantOf` takes a dataset or a lens, exactly one")
        root = spec.dataset
        if spec.lens is not None:
            root = (
                for_org(models.ArrayLens, info)
                .filter(pk=spec.lens)
                .values_list("dataset_id", flat=True)
                .first()
            )
        if root is None:
            return Q(**{f"{prefix}pk__in": []})
        return Q(**{f"{prefix}id__in": _descendant_dataset_ids(int(root), spec.depth)})

    @kante.filter_field(
        description="Filter to the datasets with an anchor recording a segmentation of this kind: the instance or semantic label maps"
    )
    def segmentation(
        self,
        info: Info,
        queryset: QuerySet,
        value: enums.SegmentationKind,
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return queryset.distinct(), Q(
            **{f"{prefix}anchors__segmentation__kind": value.value}
        )

    @kante.filter_field(
        description="Filter to the label maps whose values are shapes of this kind: a derivation edge of theirs names shapes with the label each became (`DerivedFromInput.labels`), e.g. PATH for an instance map with one id per traced path"
    )
    def labelled_by(self, info: Info, value: enums.AnnotationKind, prefix: str) -> Q:
        edges = models.DerivationShape.objects.filter(
            label__isnull=False, annotation__kind=value.value
        ).values("transformation__input_id")
        return Q(**{f"{prefix}coordinate_system__in": edges})

    @kante.filter_field(
        description="Filter for datasets that were acquired rather than computed: true for the roots, those with no derivation edge into another dataset's space"
    )
    def not_derived(self, info: Info, value: bool, prefix: str) -> Q:
        derived = Q(**{f"{prefix}id__in": _derived_dataset_ids()})
        return ~derived if value else derived

    @kante.filter_field(
        description=(
            "Filter to the datasets converted from this file -- every series of it, unless `sourceSeriesIdentifier` narrows that. A file link, not a derivation: this asks which "
            "bytes the arrays were read out of, where `derivedFrom` asks which data they were computed from. A dataset can honestly answer both"
        )
    )
    def source_file(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match datasets converted from this file."""
        return Q(
            **{
                f"{prefix}file_links__file_id": value,
                f"{prefix}file_links__direction": enums.FileLinkDirectionChoices.SOURCE.value,
            }
        )

    @kante.filter_field(
        description="Filter to the datasets converted from one series of a file. Pair it with `sourceFile`; alone it matches that series identifier in any file"
    )
    def source_series_identifier(self, info: Info, value: str, prefix: str) -> Q:
        """Match datasets converted from this series of a file."""
        return Q(
            **{
                f"{prefix}file_links__series_identifier": value,
                f"{prefix}file_links__direction": enums.FileLinkDirectionChoices.SOURCE.value,
            }
        )

    @kante.filter_field(
        description="Filter by whether the dataset was converted out of a file: true for the series a converter read from an upload, false for data written straight in (by an app, an agent, a script). Pair `false` with `notDerived` for the acquired data that came without a file"
    )
    def has_source_file(self, info: Info, value: bool, prefix: str) -> Q:
        """Match datasets with, or without, a SOURCE file link."""
        return _link_exclusion(
            prefix, _containers_with_source_file("dataset"), negate=not value
        )

    # Overlap, read off the derived columns (core.derived): a dataset whose acquisition began
    # before the window closed and ended after it opened. One with no stated time never matches.
    @kante.filter_field(
        description="Filter to datasets acquired, at least in part, after this moment: their `acquisitionEnd` is at or after it. With `acquiredBefore`, the datasets whose acquisition overlaps the window. A dataset with no stated acquisition time never matches"
    )
    def acquired_after(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}acquisition_end__gte": value})

    @kante.filter_field(
        description="Filter to datasets acquired, at least in part, before this moment: their `acquisitionStart` is at or before it. With `acquiredAfter`, the datasets whose acquisition overlaps the window. A dataset with no stated acquisition time never matches"
    )
    def acquired_before(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}acquisition_start__lte": value})

    @kante.filter_field(
        description="Filter by whether the dataset's anchors contradict each other: true finds the nonsensical metadata (`derivationConflicts`), false the consistent"
    )
    def has_derivation_conflicts(self, info: Info, value: bool, prefix: str) -> Q:
        # A subquery, not a join: a dataset with a conflict on both ends would come back twice.
        conflicted = Q(
            **{
                f"{prefix}pk__in": models.DerivationConflict.objects.values(
                    "dataset_id"
                )
            }
        )
        return conflicted if value else ~conflicted

    @kante.filter_field(
        description="Filter by whether the dataset nominates a scene to open (through its whole lens). False finds the ones with no thumbnail"
    )
    def has_default_scene(self, info: Info, value: bool, prefix: str) -> Q:
        """Match datasets whose whole lens does or does not nominate a scene."""
        nominating = models.ArrayLens.objects.filter(
            dataset_id=OuterRef(f"{prefix}pk" if prefix else "pk"),
            slices=[],
            default_scene__isnull=False,
        )
        return Q(Exists(nominating)) if value else ~Q(Exists(nominating))


@kante.filter_type(models.Animation)
class AnimationFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(description="Filter by the scene this tour flies through")
    def scene(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scene_id": value})


@kante.filter_type(models.SceneSnapshot)
class SceneSnapshotFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    PinnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    id: auto
    name: FilterLookup[str] | None

    # No `dataset` filter: a snapshot is a picture of a composition and has no dataset FK to
    # hang one off. Which datasets a picture shows is a placement question, and answering it
    # means a graph walk per scene, which a list filter should not pay for. The nearest thing
    # is `sceneSnapshots(filters: {scene: <a dataset's defaultScene>})` -- the scene a dataset
    # nominates, which is a choice rather than a derivation.

    @kante.filter_field(description="Filter by the scene this snapshot is a picture of")
    def scene(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scene_id": value})

    @kante.filter_field(
        description="Filter by a list of scenes (fetch the tiles for a set of scenes in one query, the way a picker does)"
    )
    def scenes(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match snapshots of any of the given scenes."""
        return Q(**{f"{prefix}scene_id__in": value})


@kante.filter_type(models.DataArray)
class DataArrayFilter(IdsFilterMixin):
    id: auto
    level: FilterLookup[int] | None

    @kante.filter_field(description="Filter by the dataset this array belongs to")
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}dataset_id": value})


@kante.filter_type(models.AnnotationCollection)
class AnnotationCollectionFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.AnnotationCollection, queryset, value, prefix
        )

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Filter by the folder this annotation collection is filed in"
    )
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match annotation collections filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match annotation collections filed in any of the given folders."""
        return Q(**{f"{prefix}folder_id__in": value})

    @kante.filter_field(
        description="Filter by the scene this collection was minted for as its default drawing surface"
    )
    def scene(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scene_id": value})

    @kante.filter_field(
        description="Filter by the coordinate system the annotations are drawn in (the collection's own)"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}coordinate_system__id": value})

    @kante.filter_field(
        description="Filter by the dataset the shapes are drawn over, following the derivation edge"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(
            **{f"{prefix}coordinate_system__in": _systems_derived_from_dataset(value)}
        )

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})


@strawberry.input(
    description="A role a lens played for a shape, and optionally which lens and whose word"
)
class JudgedAsInput:
    role: str = strawberry.field(
        description="The role, as the app spells it: `traced_on`"
    )
    lens: strawberry.ID | None = strawberry.field(
        default=None, description="Only where this lens played it"
    )
    app: str | None = strawberry.field(
        default=None,
        description="Only where this app said so (its identifier): two apps' same word need not mean the same",
    )


@kante.filter_type(models.Annotation)
class AnnotationFilter(
    CreatedWithAppFilterMixin, IdsFilterMixin, CreatedAtFilterMixin, SharingFilterMixin
):
    id: auto
    name: FilterLookup[str] | None
    description: FilterLookup[str] | None
    kind: auto

    @kante.filter_field(
        description=(
            "Filter to the annotations satisfying every one of these descriptor constraints: the `requires` of a port, handed on unchanged, so a picker offers what the port accepts. "
            "Answered in SQL from the descriptors stored on every annotation: `@mikro/annotation_kind` is the kind (named as the descriptor names it, e.g. PATH) and the axis counts are those of the collection's drawing space. A key annotations do not declare is refused rather than ignored"
        )
    )
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Annotation, queryset, value, prefix)

    @kante.filter_field(
        description="Filter by the collection this annotation belongs to"
    )
    def collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}collection_id": value})

    @kante.filter_field(
        description="Filter to the shapes with these indices: from a row of a table the collection keys back to its shape. Indices are unique per collection only, so pair it with `collection`"
    )
    def indices(self, info: Info, value: list[int], prefix: str) -> Q:
        return Q(**{f"{prefix}index__in": value})

    @kante.filter_field(
        description="Filter by the coordinate system this annotation is drawn in (its collection's own)"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}collection__coordinate_system__id": value})

    @kante.filter_field(
        description="Filter to the shapes judged on this lens: the channel or layer a person drew them over. A stored fact, not geometry; `relatedTo` asks where shapes lie"
    )
    def judged_on(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}source_links__source_lens_id": value})

    @kante.filter_field(
        description="Filter to the shapes a lens played this role for (`traced_on`): any lens, or the one named; any app's word, or one app's"
    )
    def judged_as(self, info: Info, value: JudgedAsInput, prefix: str) -> Q:
        links = models.AnnotationSource.objects.filter(
            source_lens__isnull=False, role=value.role
        )
        if value.lens is not None:
            links = links.filter(source_lens_id=value.lens)
        if value.app is not None:
            links = links.filter(creator_client__release__app__identifier=value.app)
        return Q(**{f"{prefix}pk__in": links.values("child_id")})

    @kante.filter_field(
        description="Only shapes a person drew (JUDGED) or a function made (COMPUTED)"
    )
    def origin(self, info: Info, value: enums.Origin, prefix: str) -> Q:
        return Q(**{f"{prefix}origin": value.value})

    @kante.filter_field(
        description="Filter to the annotations related to a lens, or to a dataset's whole lens, by `relation`. The mirror of `LensFilter.relatedTo`"
    )
    def related_to(self, info: Info, value: AnnotationRelationInput, prefix: str) -> Q:
        spec = value.to_pydantic()
        if spec.lens is not None and spec.dataset is not None:
            raise ValueError("`relatedTo` takes a lens or a dataset, not both")
        if spec.dataset is not None:
            lens = (
                for_org(models.ArrayLens, info)
                .filter(dataset_id=spec.dataset, slices=[])
                .order_by("pk")
                .first()
            )
        elif spec.lens is not None:
            lens = for_org(models.Lens, info).filter(pk=spec.lens).first()
        else:
            return Q()
        if lens is None:
            return Q(**{f"{prefix}pk__in": []})
        related = space_graph.annotations_related_to(info, lens, spec.relation)
        return Q(
            **{
                f"{prefix}pk__in": models.Annotation.objects.filter(related).values(
                    "pk"
                )
            }
        )

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    def _require_frame(self, op: str) -> None:
        # Boxes only compare within one frame: every collection's bbox lives in its
        # own nearest-intrinsic space, so an unscoped spatial predicate would compare
        # numbers from different spaces and call the mismatches results.
        if (
            self.collection is strawberry.UNSET
            and self.coordinate_system is strawberry.UNSET
        ):
            raise ValueError(
                f"`{op}` compares boxes within one frame: pass `collection` or `coordinateSystem` alongside it."
            )

    @kante.filter_field(
        description="Filter to annotations pinned to every one of these coordinates, e.g. [{name: 't', value: 3}]. GIN-backed containment on the stored coordinate dict; an annotation that spans a coordinate does not match a pin on it"
    )
    def pinned_to(self, info: Info, value: list[CoordinateInput], prefix: str) -> Q:
        if not value:
            return Q()
        return Q(
            **{
                f"{prefix}coordinates__contains": {
                    coordinate.name: coordinate.value for coordinate in value
                }
            }
        )

    @kante.filter_field(
        description="Filter to annotations whose intrinsic bounding box overlaps this box (GiST-backed). Only meaningful within one frame: pass `collection` or `coordinateSystem` alongside, and bound every axis of that frame -- a box of lower rank is refused rather than zero-filled on the missing coordinates"
    )
    def intersects(self, info: Info, value: BoundingBoxInput, prefix: str) -> Q:
        self._require_frame("intersects")
        rank = self._frame_rank()
        if rank is not None and (len(value.min) != rank or len(value.max) != rank):
            raise ValueError(
                f"`intersects` names a box of rank {len(value.min)} in a frame of {rank} axes. A probe bounds every axis of its frame: a coordinate left out would be read as 0, "
                "which is a position, not an absence."
            )
        return Q(**{f"{prefix}bbox_cube__overlaps": (value.min, value.max)})

    def _frame_rank(self) -> int | None:
        """How many axes the frame the predicate was scoped to has: the collection's box frame, or the named system."""
        if self.collection is not strawberry.UNSET and self.collection is not None:
            collection = models.AnnotationCollection.objects.filter(
                pk=self.collection
            ).first()
            frame = collection.effective_bbox_system if collection is not None else None
            return frame.axes.count() if frame is not None else None
        if (
            self.coordinate_system is not strawberry.UNSET
            and self.coordinate_system is not None
        ):
            system = models.CoordinateSystem.objects.filter(
                pk=self.coordinate_system
            ).first()
            return system.axes.count() if system is not None else None
        return None

    @kante.filter_field(
        description="Filter to annotations whose intrinsic bounding box contains this point (GiST-backed). Only meaningful within one frame: pass `collection` or `coordinateSystem` alongside"
    )
    def contains_point(self, info: Info, value: list[float], prefix: str) -> Q:
        self._require_frame("containsPoint")
        return Q(**{f"{prefix}bbox_cube__contains_point": value})


def _lens_spec_q(kind: "type[models.Lens]", value: "Sequence[Enum]", prefix: str) -> Q:
    """The lenses of one kind whose stored spec holds every one of these members. An empty list asks nothing."""
    if not value:
        return Q()
    return Q(
        **{
            f"{prefix}kind": kind.KIND,
            f"{prefix}stored_spec__contains": [member.value for member in value],
        }
    )


@kante.filter_type(models.Lens)
class LensFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    id: auto

    @kante.filter_field(
        description=(
            "Filter to the lenses satisfying every one of these descriptor constraints: the `requires` of a port, handed on unchanged, so a picker offers what the port accepts. "
            "Answered in SQL from the descriptors stored on every lens, restored when what they count changes (a derivation edge, a shape drawn). A key only some kinds declare holds of no lens of another kind. A key no lens declares is refused rather than ignored"
        )
    )
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Lens, queryset, value, prefix)

    @kante.filter_field(
        description="Only objects at least one of these implementations can handle: their `Fits` as `Implementation.fits.compiledPath`, with their agent's hardware."
    )
    def fits(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[FitsConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.fits(models.Lens, queryset, value, prefix)

    @kante.filter_field(
        description="Filter by the kind of container the lens selects over"
    )
    def kind(self, info: Info, value: enums.LensKind, prefix: str) -> Q:
        # By the base row's own kind column, indexed with its organization, rather than by a
        # join into the kind's table.
        return Q((f"{prefix}kind", value.value))

    @kante.filter_field(
        description="Filter by whether the lens is a crop: false keeps the lenses over the whole field (a channel, a frame, the whole dataset) and drops those narrowing a SPACE axis; true keeps only the crops. Every lens that is not an array lens counts as uncropped"
    )
    def cropped(self, info: Info, value: bool, prefix: str) -> Q:
        crops = Q(**{f"{prefix}arraylens__cropped": True})
        return crops if value else ~crops

    # One filter per vocabulary, because a GraphQL argument has one type and the three enums
    # share member names (SCALAR is an array's and a matrix's). Each reads the spec
    # materialized on the row and keeps only its own kind, so `arraySpec: [IMAGE]` never
    # answers a table. JSONB containment gives the all-of semantics, as on the datasets.
    @kante.filter_field(
        description="Filter to the array lenses whose selection satisfies every one of these specs, e.g. [IMAGE] for every plane, single-channel or not, or [PROFILE, TRACE] for what a chart draws as a trace. The spec is the selection's, not the dataset's: an axis counts only when the lens keeps more than one position along it, so one plane of a stack matches [IMAGE] and its dataset [VOLUME]"
    )
    def array_spec(
        self, info: Info, value: list[enums.ArrayDatasetSpec], prefix: str
    ) -> Q:
        return _lens_spec_q(models.ArrayLens, value, prefix)

    @kante.filter_field(
        description="Filter to the table lenses whose selection satisfies every one of these specs, e.g. [POINTS_2D, TRACKED]. The spec is the selection's: a coordinate column a window pins to one value (min == max) does not count, so one frame of a tracking table does not match [TIMED]"
    )
    def table_spec(
        self, info: Info, value: list[enums.TableDatasetSpec], prefix: str
    ) -> Q:
        return _lens_spec_q(models.TableLens, value, prefix)

    @kante.filter_field(
        description="Filter to the sparse lenses whose selection satisfies every one of these specs, e.g. [SLICE] for the lenses a SPARSE colour or filter picker entry accepts. An axis a window pins to one position does not count"
    )
    def sparse_spec(
        self, info: Info, value: list[enums.SparseDatasetSpec], prefix: str
    ) -> Q:
        return _lens_spec_q(models.SparseLens, value, prefix)

    @kante.filter_field(description="Filter to the array lenses over this dataset")
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}arraylens__dataset_id": value})

    @kante.filter_field(
        description="Filter to the array lenses over data that measured the same specimen in the same session (MEASUREMENT event) as this lens' dataset: the other contrasts of one MRI session. Nothing when that dataset measured nothing"
    )
    def measured_with(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        # Mentions belong to the entity app, which core never imports: reached by name.
        mention = django_apps.get_model("entity", "InstanceMention")
        measures = mention.objects.filter(verb="MEASURES")
        datasets = models.ArrayLens.objects.filter(pk=value).values("dataset_id")
        pairs = set(
            measures.filter(anchor__dataset_id__in=datasets).values_list(
                "entity_id", "event_id"
            )
        )
        if not pairs:
            return Q(pk__in=[])
        same = Q()
        for entity, event in pairs:
            same |= Q(entity_id=entity, event_id=event)
        return Q(
            **{
                f"{prefix}arraylens__dataset_id__in": measures.filter(same).values(
                    "anchor__dataset_id"
                )
            }
        )

    @kante.filter_field(description="Filter to the lenses over this table dataset")
    def table_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}tablelens__table_dataset_id": value})

    @kante.filter_field(description="Filter to the lenses over this sparse dataset")
    def sparse_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}sparselens__sparse_dataset_id": value})

    @kante.filter_field(description="Filter to the lenses over this mesh collection")
    def mesh_collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}meshlens__mesh_collection_id": value})

    @kante.filter_field(description="Filter to the lenses over this network collection")
    def network_collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}networklens__network_collection_id": value})

    @kante.filter_field(
        description="Filter to the lenses over this annotation collection"
    )
    def annotation_collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}annotationlens__annotation_collection_id": value})

    @kante.filter_field(description="Filter to the lenses over this fixture")
    def fixture(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}fixturelens__fixture_id": value})

    @kante.filter_field(
        description=(
            "Filter by whether the lens cuts anything out of its container. True keeps the crops, sub-volumes and windows; false the whole lenses, one per container -- a list meant for "
            "people usually wants true"
        )
    )
    def sliced(self, info: Info, value: bool, prefix: str) -> Q:
        whole = Q()
        for kind in models.Lens.KIND_BY_CONTAINER.values():
            column = "slices" if kind is models.ArrayLens else "windows"
            whole |= Q(**{f"{prefix}{kind.__name__.lower()}__{column}": []})
        return ~whole if value else whole

    @kante.filter_field(
        description=(
            "Filter array lenses by whether their dataset was acquired rather than computed: true keeps the lenses over the roots, false those over a derived dataset -- the "
            "same line `ArrayDatasetFilter.notDerived` draws. Only array lenses are judged: a lens over a table, sparse dataset, mesh, network or annotation collection passes "
            "true and fails false"
        )
    )
    def not_derived(self, info: Info, value: bool, prefix: str) -> Q:
        # A pk subquery, not `~Q(arraylens__dataset_id__in=...)`: negating across the child join
        # would read NULL for every non-array lens and drop it, emptying a mixed list of its
        # tables and meshes.
        derived = Q(
            **{
                f"{prefix}pk__in": models.ArrayLens.objects.filter(
                    dataset_id__in=_derived_dataset_ids()
                ).values("pk")
            }
        )
        return ~derived if value else derived

    @kante.filter_field(
        description=(
            "Search by the lens' own name or, since most lenses have none and are known by their container's, by its container's label: the name of a dataset, table, sparse dataset or "
            "annotation collection, the name or store key of a mesh or network collection (case-insensitive substring)"
        )
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return (
            Q(**{f"{prefix}name__icontains": value})
            | Q(**{f"{prefix}arraylens__dataset__name__icontains": value})
            | Q(**{f"{prefix}tablelens__table_dataset__name__icontains": value})
            | Q(**{f"{prefix}sparselens__sparse_dataset__name__icontains": value})
            | Q(**{f"{prefix}meshlens__mesh_collection__name__icontains": value})
            | Q(**{f"{prefix}meshlens__mesh_collection__store__key__icontains": value})
            | Q(**{f"{prefix}networklens__network_collection__name__icontains": value})
            | Q(
                **{
                    f"{prefix}networklens__network_collection__store__key__icontains": value
                }
            )
            | Q(
                **{
                    f"{prefix}annotationlens__annotation_collection__name__icontains": value
                }
            )
            | Q(**{f"{prefix}fixturelens__fixture__name__icontains": value})
            | Q(
                **{
                    f"{prefix}fixturelens__fixture__store__original_file_name__icontains": value
                }
            )
        )

    @kante.filter_field(
        description=(
            "Filter to lenses placeable into a coordinate system: those whose space reaches it across steps that compose into one affine map, walking the transformation edges. Takes a *space*, not a "
            "scene -- pass `scene.worldCoordinateSystem.id` to ask it of a scene. `derivedOnly` and `asLayer` narrow the answer for a particular picker; with neither, this is "
            "the whole set layer creation would accept"
        )
    )
    def placeable_in(self, info: Info, value: "LensPlaceableFilter", prefix: str) -> Q:
        space = _placeable_destination(info, value.space)
        if space is None:
            return Q(pk__in=[])

        # `bool(...)` rather than `is not None`: an omitted nested field can arrive as
        # `strawberry.UNSET` rather than None (see `AnnotationFilter._require_frame`), and
        # UNSET is not None -- which would send every unparameterised query down the
        # narrowed path below. Falsiness is right for UNSET, None and False alike.
        # Memoized per request: a picker asks several `asLayer`s of one space in one request.
        placeable = graph_logic.placeable_container_ids_memo(
            getattr(info.context, "_loaders", None),
            space,
            derived_only=bool(value.derived_only),
        )
        dataset_ids = placeable[models.ArrayDataset]
        if not value.as_layer:
            # The plain path, and it stays plain indexed `<container>_id__in` lookups, one per
            # kind: placeability is a property of the container, so every lens of a placeable
            # container is placeable and no `distinct()` is needed.
            placeable_lenses = Q(**{f"{prefix}arraylens__dataset_id__in": dataset_ids})
            for container_model, lens_model in models.Lens.KIND_BY_CONTAINER.items():
                if lens_model is not models.ArrayLens:
                    placeable_lenses |= Q(
                        **{
                            f"{prefix}{lens_model.__name__.lower()}__{lens_model.CONTAINER_FIELD}_id__in": placeable[
                                container_model
                            ]
                        }
                    )
            return placeable_lenses

        if value.as_layer in _COLLECTION_LAYER_KINDS:
            lens_model, container_ids = _COLLECTION_LAYER_KINDS[value.as_layer](
                placeable
            )
            return Q(
                **{
                    f"{prefix}{lens_model.__name__.lower()}__{lens_model.CONTAINER_FIELD}_id__in": container_ids
                }
            )

        if value.as_layer == enums.LayerKind.LABEL:
            dataset_ids = graph_logic.categorized_dataset_ids(dataset_ids)
        # Renderability is per *lens* -- a slice can crop x to a single column -- so the
        # answer stops being a dataset question and the filter keys on lens ids.
        return Q(
            **{
                f"{prefix}id__in": _renderable_lens_ids(
                    dataset_ids, requires=_LENS_KIND_REQUIREMENTS.get(value.as_layer)
                )
            }
        )

    @kante.filter_field(
        description="Filter to the lenses this annotation was judged on: what a person drew it over. A stored fact, not geometry; `relatedTo` asks where the shape lies"
    )
    def judged(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}judged_links__child_id": value})

    @kante.filter_field(
        description="Filter to the lenses related to an annotation by `relation`. The mirror of `AnnotationFilter.relatedTo`"
    )
    def related_to(self, info: Info, value: LensRelationInput, prefix: str) -> Q:
        spec = value.to_pydantic()
        if spec.annotation is None:
            return Q()
        return _lenses_related(
            info, strawberry.ID(spec.annotation), spec.relation, prefix
        )


def _lenses_related(
    info: Info,
    annotation_id: strawberry.ID,
    relation: enums.AnnotationLensRelation,
    prefix: str,
) -> Q:
    """The lenses related to one annotation by `relation`; an annotation that is not here matches none."""
    annotation = (
        for_org(models.Annotation, info)
        .filter(pk=annotation_id)
        .select_related("collection__coordinate_system")
        .first()
    )
    if annotation is None:
        return Q(**{f"{prefix}pk__in": []})
    related = space_graph.lenses_related_to(info, annotation, relation)
    return Q(**{f"{prefix}pk__in": models.Lens.objects.filter(related).values("pk")})


@kante.filter_type(models.Scene)
class SceneFilter(
    CreatedWithAppFilterMixin, IdsFilterMixin, CreatedAtFilterMixin, SharingFilterMixin
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Scene, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None
    blending: auto

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(
        description="Filter to the scenes with a layer drawing through this lens or any selection within it, of any kind: the same set the lens' own `scenes` answers"
    )
    def lens(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        lens = for_org(models.Lens, info).filter(pk=value).first()
        within = (
            coordinate_system_logic.lens_ids_within(lens)
            if lens is not None
            else [int(value)]
        )
        return Q(
            **{
                f"{prefix}pk__in": models.Layer.objects.filter(
                    lens_id__in=within
                ).values("scene_id")
            }
        )

    @kante.filter_field(
        description=(
            "Filter to the scenes drawing something computed from this annotation: a layer over a container whose derivation names the shape (what its `derivedResidents` lists), "
            "or over a selection of one. Where an analysis of a drawn shape put its results; with `ordering: [{createdAt: DESC}]` and a limit of 1, the latest"
        )
    )
    def shows_derived_from_annotation(
        self, info: Info, value: strawberry.ID, prefix: str
    ) -> Q:
        derived = models.DerivationShape.objects.filter(annotation_id=value).values(
            "transformation__input_id"
        )
        layers = models.Layer.objects.filter(
            Q(lens__coordinate_system__in=derived)
            | Q(lens__arraylens__dataset__coordinate_system__in=derived)
            | Q(lens__meshlens__mesh_collection__coordinate_system__in=derived)
            | Q(lens__tablelens__table_dataset__coordinate_system__in=derived)
            | Q(lens__sparselens__sparse_dataset__coordinate_system__in=derived)
        )
        return Q(**{f"{prefix}pk__in": layers.values("scene_id")})

    # Named `defaultForLens`, not `defaultFor`, because the *field* `Scene.defaultFor` is already
    # the list of lenses nominating this scene. One name meaning a list on the type and a single
    # id on its filter is the sort of thing that reads fine while being written and confuses
    # everyone afterwards.
    @kante.filter_field(
        description="Filter to the scene this lens nominates as its default -- a container's whole lens for the container. A choice someone made, not the set of scenes that show the lens; for that, ask the lens' `scenes`"
    )
    def default_for_lens(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match the scene a given lens nominates."""
        return Q(**{f"{prefix}default_for_lenses__id": value})


@kante.filter_type(models.Layer)
class LayerFilter(CreatedWithAppFilterMixin, IdsFilterMixin, SharingFilterMixin):
    id: auto
    kind: auto
    blending: auto

    @kante.filter_field(description="Filter by the scene this layer is placed in")
    def scene(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scene_id": value})

    @kante.filter_field(description="Filter image layers by the lens they render")
    def lens(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}lens_id": value})


#: The model behind each spoke; FK spokes (phasor) included, hence ids, not joins.
ANCHOR_SPOKE_MODELS: dict[enums.AnchorSpoke, type[Model]] = {
    enums.AnchorSpoke.MICROSCOPE: models.OptikitState,
    enums.AnchorSpoke.RIG: models.RigState,
    enums.AnchorSpoke.MR: models.MrState,
    enums.AnchorSpoke.CT: models.CtState,
    enums.AnchorSpoke.EM: models.EmState,
    enums.AnchorSpoke.ACQUISITION_WINDOW: models.AcquisitionWindow,
    enums.AnchorSpoke.ACQUISITION_METADATA: models.AcquisitionMetadata,
    enums.AnchorSpoke.OME_METADATA: models.OmeMetadata,
    enums.AnchorSpoke.VALUE_HISTOGRAM: models.ValueHistogram,
    enums.AnchorSpoke.CHANNEL_LABEL: models.ChannelLabel,
    enums.AnchorSpoke.POSITION_LABEL: models.PositionLabel,
    enums.AnchorSpoke.MEANING: models.ValueMeaning,
    enums.AnchorSpoke.SEGMENTATION: models.Segmentation,
    enums.AnchorSpoke.DEFAULT_DISPLAY: models.DefaultDisplay,
    enums.AnchorSpoke.PHASOR_HISTOGRAM: models.PhasorHistogram,
    enums.AnchorSpoke.PHASOR_CALIBRATION: models.PhasorCalibration,
}


@kante.filter_type(models.CoordinateAnchor)
class CoordinateAnchorFilter(IdsFilterMixin, SharingFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.CoordinateAnchor, queryset, value, prefix
        )

    @kante.filter_field(
        description="Only anchors carrying at least one of these spokes, e.g. those that say how the data was acquired"
    )
    def spokes(self, info: Info, value: list[enums.AnchorSpoke], prefix: str) -> Q:
        q = Q(**{f"{prefix}pk__in": []})
        for spoke in value:
            q |= Q(
                **{
                    f"{prefix}id__in": ANCHOR_SPOKE_MODELS[spoke].objects.values(
                        "anchor_id"
                    )
                }
            )
        return q

    id: auto
    dataset: FilterLookup[strawberry.ID] | None
    table: FilterLookup[strawberry.ID] | None
    sparse: FilterLookup[strawberry.ID] | None


# Task provenance filters


@kante.filter_type(KoherentTask)
class TaskFilter(IdsFilterMixin, CreatedAtFilterMixin):
    task_id: FilterLookup[str] | None
    parent_task_id: FilterLookup[str] | None
    root_task_id: FilterLookup[str] | None
    agent_client_id: FilterLookup[str] | None
    issuer: FilterLookup[str] | None

    @kante.filter_field(
        description="Filter by what was called: the action, and the args it ran with"
    )
    def call(self, info: Info, value: TaskCallFilter, prefix: str) -> Q:
        """Match tasks that ran this action with these args."""
        return task_call_q(value, prefix)

    @kante.filter_field(description="Filter by the assigner's subject ID")
    def assigner(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}assigner__sub": value})

    @kante.filter_field(description="Filter by the assigner's database user ID")
    def assigner_id(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match tasks assigned by the user with this database ID."""
        return Q(**{f"{prefix}assigner_id": value})

    @kante.filter_field(
        description="Search by task id or executing agent client id (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        """Match tasks whose task id or executing agent client id contains the given text."""
        return Q(**{f"{prefix}task_id__icontains": value}) | Q(
            **{f"{prefix}agent_client_id__icontains": value}
        )


@kante.filter_type(models.CoordinateSystem)
class CoordinateSystemFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.CoordinateSystem, queryset, value, prefix
        )

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Filter to the space holding this reference, in the scope it resolves to: a URI (`nifti:mni152`) finds the organization's one space for that frame, a plain key (`stage`) finds the calling app's own -- never another app's space under the same key"
    )
    def reference(self, info: Info, value: str, prefix: str) -> Q:
        reference, app = coordinate_system_logic.resolve_reference(
            value, app_identifier_of(getattr(info.context.request, "_client", None))
        )
        return Q(**{f"{prefix}reference": reference, f"{prefix}reference_app": app})

    # `kind` is gone with ownership (RFC-9). What a space *is* follows from what lives in it,
    # and "nothing lives here" -- a pure reference frame, a world -- is the only distinction
    # the old four-value label was really carrying.
    @kante.filter_field(
        description="Filter to the spaces nothing lives in: pure reference frames, the worlds and atlases sources are registered into. False finds the spaces some data actually occupies"
    )
    def uninhabited(self, info: Info, value: bool, prefix: str) -> Q:
        # One list, in `core.logic.graph.CONTAINERS`. A hand-written copy here answers
        # "nothing lives in this space" while something does.
        condition = Q(
            **{
                f"{prefix}{related_name}__isnull": True
                for related_name in graph_logic.RESIDENT_RELATIONS
            }
        )
        return condition if value else ~condition

    @kante.filter_field(
        description="Filter to the spaces this dataset's data lives in: its own grid, and the grids of its pyramid levels and lenses"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return (
            Q(**{f"{prefix}datasets__id": value})
            | Q(**{f"{prefix}lenses__arraylens__dataset_id": value})
            | Q(**{f"{prefix}data_arrays__dataset_id": value})
        )

    @kante.filter_field(
        description="Filter by a scene composing over this system as its world"
    )
    def scene(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scenes__pk": value})

    @kante.filter_field(
        description=(
            "Filter to the physical spaces -- every axis carries a unit: a calibration, a stage frame, a world -- or, with false, to the unitless index spaces: pixel grids, "
            "pyramid levels, lens grids. `a.u.` counts as a unit. A space with no axes is not physical"
        )
    )
    def physical(
        self, info: Info, queryset: QuerySet, value: bool, prefix: str
    ) -> tuple[QuerySet, Q]:
        has_axes = Exists(
            models.Axis.objects.filter(coordinate_system_id=OuterRef(f"{prefix}pk"))
        )
        unitless_axis = Exists(
            models.Axis.objects.filter(
                Q(unit__isnull=True) | Q(unit=""),
                coordinate_system_id=OuterRef(f"{prefix}pk"),
            )
        )
        queryset = _annotate_once(
            queryset,
            "_physical_space",
            ExpressionWrapper(has_axes & ~unitless_axis, output_field=BooleanField()),
        )
        return queryset, Q(_physical_space=value)


@kante.filter_type(models.Axis)
class AxisFilter(IdsFilterMixin):
    id: auto
    name: FilterLookup[str] | None
    type: auto

    @kante.filter_field(
        description="Filter by the coordinate system this axis belongs to"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}coordinate_system_id": value})


@kante.filter_type(models.Transformation)
class TransformationFilter(
    CreatedWithAppFilterMixin, IdsFilterMixin, OwnedFilterMixin, SharingFilterMixin
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.Transformation, queryset, value, prefix
        )

    id: auto
    kind: auto

    # Not `auto`: that would mint a second SDL enum from the TextChoices twin
    # (PlacementValidityChoices) beside the strawberry PlacementValidity every
    # other field uses.
    @kante.filter_field(
        description="Filter by how much the edge's map is actually known, e.g. UNKNOWN to list every placement that is still an assumption"
    )
    def validity(self, info: Info, value: enums.PlacementValidity, prefix: str) -> Q:
        return Q(**{f"{prefix}validity": value.value})

    @kante.filter_field(
        description="Only edges that keep this: ACROSS lists every registration joining two specimens directly"
    )
    def frame_relation(self, info: Info, value: enums.FrameRelation, prefix: str) -> Q:
        return Q(**{f"{prefix}frame_relation": value.value})

    @kante.filter_field(
        description="Only derivation edges a function (COMPUTED) or a person (JUDGED) made"
    )
    def origin(self, info: Info, value: enums.Origin, prefix: str) -> Q:
        return Q(**{f"{prefix}origin": value.value})

    @kante.filter_field(
        description="Filter by the coordinate system this transformation maps from"
    )
    def input(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}input_id": value})

    @kante.filter_field(
        description="Filter by the coordinate system this transformation maps to"
    )
    def output(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}output_id": value})

    # There is deliberately no `scene` filter. One used to walk `scenes__id`, the membership
    # M2M RFC-6 deleted -- so it had been raising `FieldError` ever since, unnoticed because
    # nothing selects it. It has no honest replacement either: an edge is not a member of a
    # composition. An edge *into a space* is `output: <systemId>` above, and the field form
    # of that same question is `CoordinateSystem.registrations`.


@kante.filter_type(models.MeshCollection)
class MeshCollectionFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.MeshCollection, queryset, value, prefix
        )

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Search by the collection's label: its name, or its store's key (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        """Match the collection by its name or, when it has none, by its store's key."""
        return Q(**{f"{prefix}name__icontains": value}) | Q(
            **{f"{prefix}store__key__icontains": value}
        )

    @kante.filter_field(
        description="Filter by the folder this mesh collection is filed in"
    )
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match mesh collections filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match mesh collections filed in any of the given folders."""
        return Q(**{f"{prefix}folder_id__in": value})

    @kante.filter_field(
        description="Filter by the coordinate system the mesh geometry is expressed in (the collection's own)"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}coordinate_system__id": value})

    @kante.filter_field(
        description="Filter by the dataset the meshes were extracted from, following the derivation edge"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(
            **{f"{prefix}coordinate_system__in": _systems_derived_from_dataset(value)}
        )


@kante.filter_type(models.Setup)
class SetupFilter(IdsFilterMixin):
    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})


@kante.filter_type(models.Part)
class PartFilter(IdsFilterMixin):
    @kante.filter_field(
        description="Search by key, label, model or serial number (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return (
            Q(**{f"{prefix}key__icontains": value})
            | Q(**{f"{prefix}label__icontains": value})
            | Q(**{f"{prefix}model__icontains": value})
            | Q(**{f"{prefix}serial_number__icontains": value})
        )

    @kante.filter_field(description="Only parts of these element kinds, e.g. OBJECTIVE")
    def kinds(self, info: Info, value: list[str], prefix: str) -> Q:
        return Q(**{f"{prefix}kind__in": value})

    @kante.filter_field(description="Only parts these apps key and describe")
    def apps(self, info: Info, value: list[str], prefix: str) -> Q:
        return Q(**{f"{prefix}app__in": value})

    @kante.filter_field(
        description="True: only parts that stand for themselves; false: only those merged into another"
    )
    def standing(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}alias__isnull": value})


@kante.filter_type(models.Instrument)
class InstrumentFilter(IdsFilterMixin):
    @kante.filter_field(
        description="Search by name or ref (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value}) | Q(
            **{f"{prefix}ref__icontains": value}
        )

    @kante.filter_field(description="Only the revisions of this setup")
    def setup(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}setup_id": value})

    @kante.filter_field(
        description="Only instruments with this part, or a part merged into it"
    )
    def part(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        part = for_org(models.Part, info).filter(pk=value).first()
        if part is None:
            return Q(**{f"{prefix}pk__in": []})
        return Q(
            **{f"{prefix}pk__in": instrument_logic.part_instruments(part).values("pk")}
        )

    @kante.filter_field(
        description="True: only instruments in no setup; false: only grouped ones"
    )
    def ungrouped(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}setup__isnull": value})

    @kante.filter_field(description="Only instruments of these modalities")
    def modality(
        self, info: Info, value: list[enums.InstrumentModality], prefix: str
    ) -> Q:
        return Q(**{f"{prefix}modality__in": [m.value for m in value]})


@kante.filter_type(models.Fixture)
class FixtureFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Fixture, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Search by the model's label: its name, or its file's original name (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        """Match the model by its name or by the name of the file it was uploaded as."""
        return Q(**{f"{prefix}name__icontains": value}) | Q(
            **{f"{prefix}store__original_file_name__icontains": value}
        )

    @kante.filter_field(description="Filter by the folder this fixture is filed in")
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match fixtures filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(
        description="Filter by the coordinate system the model's vertices are expressed in (the model's own)"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}coordinate_system__id": value})


@kante.filter_type(models.NetworkCollection)
class NetworkCollectionFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(
            models.NetworkCollection, queryset, value, prefix
        )

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Search by the collection's label: its name, or its store's key (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        """Match the collection by its name or, when it has none, by its store's key."""
        return Q(**{f"{prefix}name__icontains": value}) | Q(
            **{f"{prefix}store__key__icontains": value}
        )

    @kante.filter_field(
        description="Filter by the folder this network collection is filed in"
    )
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match network collections filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match network collections filed in any of the given folders."""
        return Q(**{f"{prefix}folder_id__in": value})

    @kante.filter_field(
        description="Filter by the coordinate system the network geometry is expressed in (the collection's own)"
    )
    def coordinate_system(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}coordinate_system__id": value})

    @kante.filter_field(
        description="Filter by the dataset the networkes were extracted from, following the derivation edge"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(
            **{f"{prefix}coordinate_system__in": _systems_derived_from_dataset(value)}
        )


@kante.filter_type(models.SparseDataset)
class SparseDatasetFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.SparseDataset, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None
    description: FilterLookup[str] | None

    @kante.filter_field(
        description="Filter by the folder this sparse dataset is filed in"
    )
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match sparse datasets filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(
        description="Filter to datasets holding a layout indexed on this axis -- the ones that can answer about it in one contiguous read rather than by scanning"
    )
    def indexes_axis(self, info: Info, value: str, prefix: str) -> Q:
        """Match sparse datasets whose stored layouts index an axis of this name."""
        return Q(**{f"{prefix}coordinate_system__axes__name": value})


@strawberry.input(description="Data, and whether what was made from it counts too")
class MeasuredFromInput:
    kind: LineageNodeKind = strawberry.field(description="What it is")
    id: strawberry.ID = strawberry.field(description="Its ID")
    via_derived: bool = strawberry.field(
        default=True,
        description="Also what was measured from anything made from it: a deconvolution, a crop, a mask",
    )


def _measured_from_q(info: Info, value: MeasuredFromInput, kind: str, prefix: str) -> Q:
    """The rows of ``kind`` measured from ``value``: children of its MEASURED edges."""
    from core.logic import measured as measured_logic

    found = measured_logic.measured_from(
        [(value.kind.value, int(value.id))],
        organization=info.context.request.organization,
        via_derived=value.via_derived,
    )
    ids = [entry.node.pk for entry in found if entry.node.kind == kind]
    return Q(**{f"{prefix}id__in": ids})


@strawberry.input(description="A lineage node: what a scalar was derived from")
class ScalarSourceInput:
    kind: str = strawberry.field(
        description="Its lineage kind: dataset, tabledataset, sparsedataset, meshcollection, networkcollection, annotationcollection, fixture or annotation"
    )
    id: strawberry.ID = strawberry.field(description="Its ID")


@kante.filter_type(models.ScalarDataset)
class ScalarDatasetFilter(
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    NameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.ScalarDataset, queryset, value, prefix)

    id: auto
    key: FilterLookup[str] | None
    code: FilterLookup[str] | None

    @kante.filter_field(
        description="Only the heads: scalars no correction supersedes (default: every scalar)"
    )
    def current(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}superseded_by__isnull": value})

    @kante.filter_field(
        description="Only scalars a person judged (JUDGED: `judgedFrom`) or not (COMPUTED)"
    )
    def origin(self, info: Info, value: enums.Origin, prefix: str) -> Q:
        judged = models.Transformation.objects.filter(
            origin=enums.OriginChoices.JUDGED.value
        ).values("input_id")
        q = Q(**{f"{prefix}coordinate_system_id__in": judged})
        return q if value == enums.Origin.JUDGED else ~q

    @kante.filter_field(
        description="The scalars computed from this node, one hop: their edge lands in one of its spaces, or names the shape"
    )
    def derived_from(self, info: Info, value: ScalarSourceInput, prefix: str) -> Q:
        from core.logic import scalar as scalar_logic

        ids = scalar_logic.scalar_ids_derived_from(
            value.kind, str(value.id), info.context.request.organization.id
        )
        return Q(**{f"{prefix}id__in": ids})

    @kante.filter_field(
        description="The scalars measured from this data (its MEASURED derivation edges), and by default from what was made from it"
    )
    def measured_from(self, info: Info, value: MeasuredFromInput, prefix: str) -> Q:
        return _measured_from_q(info, value, "scalardataset", prefix)


@kante.filter_type(models.TableDataset)
class TableDatasetFilter(
    CreatedWithAppFilterMixin,
    DerivationKeyFilterMixin,
    IdsFilterMixin,
    SemanticNameSearchFilterMixin,
    OwnedFilterMixin,
    CreatedThroughFilterMixin,
    SharingFilterMixin,
):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.TableDataset, queryset, value, prefix)

    id: auto

    @kante.filter_field(
        description="The tables measured from this data (its MEASURED derivation edges), and by default from what was made from it"
    )
    def measured_from(self, info: Info, value: MeasuredFromInput, prefix: str) -> Q:
        return _measured_from_q(info, value, "tabledataset", prefix)

    name: FilterLookup[str] | None
    description: FilterLookup[str] | None

    @kante.filter_field(description=READ_DESCRIPTION)
    def read(self, info: Info, value: ReadFilterInput, prefix: str) -> Q:
        return _read_q(value, "table", prefix)

    @kante.filter_field(
        description="Filter by the folder this table dataset is filed in"
    )
    def folder(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        """Match table datasets filed in the folder with this ID."""
        return Q(**{f"{prefix}folder_id": value})

    @kante.filter_field(description="Filter by a list of folder IDs")
    def folders(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        """Match table datasets filed in any of the given folders."""
        return Q(**{f"{prefix}folder_id__in": value})

    @kante.filter_field(
        description="Filter by whether the table was converted out of a file: true for the tables a converter read from an upload, false for those written straight in"
    )
    def has_source_file(self, info: Info, value: bool, prefix: str) -> Q:
        """Match table datasets with, or without, a SOURCE file link."""
        return _link_exclusion(
            prefix, _containers_with_source_file("table_dataset"), negate=not value
        )

    @kante.filter_field(
        description="Filter by the dataset the table was computed from, following its derivation edge"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(
            **{f"{prefix}coordinate_system__in": _systems_derived_from_dataset(value)}
        )

    @kante.filter_field(
        description="Filter to the tables this dataset keys: a label mask whose pixel values are their row ids (a DATASET identification at creation). Not `dataset`, which follows derivation edges"
    )
    def keyed_by(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        grids = models.ArrayDataset.objects.filter(pk=value).values(
            "coordinate_system_id"
        )
        keyed = models.Transformation.objects.filter(
            graph_logic.dereference_q(), graph_logic.field_part_q(), input_id__in=grids
        ).values("output_id")
        return Q(**{f"{prefix}coordinate_system_id__in": keyed})

    # Materialized onto `stored_spec` at creation, as an array dataset's is, so JSONB
    # containment gives the all-of semantics directly: a stored list holds exactly one
    # placement member, so two of them together match nothing.
    @kante.filter_field(
        description="Filter to tables satisfying every one of these specs, e.g. [POINTS_3D, TRACKED] for 3D tracks, or [SERIES] for a value against a single measured coordinate, which a chart draws without an axis to choose. Materialized at creation from the declared columns: one placement member (by how many SPACE coordinate columns the table has) plus a modifier per declared fact. Declared, not measured -- TIMED says a TIME coordinate column exists. Two placement members together match nothing. `hasColumnRole` is the raw form"
    )
    def spec(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[enums.TableDatasetSpec],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        if not value:
            return queryset, Q()
        return queryset, Q(
            **{f"{prefix}stored_spec__contains": [spec.value for spec in value]}
        )

    @kante.filter_field(
        description="Filter to tables that declare a column of this role, e.g. TRACK_ID"
    )
    def has_column_role(self, info: Info, value: enums.ColumnRole, prefix: str) -> Q:
        return Q(**{f"{prefix}columns__role": value.value})

    @kante.filter_field(
        description="Filter to table datasets placeable into this coordinate system: those whose own coordinate system reaches it across steps that compose into one affine map, walking the transformation edges. Takes a *space*, not a scene -- pass `scene.worldCoordinateSystem.id` to ask it of a scene"
    )
    def placeable_in(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        space = _placeable_destination(info, value)
        if space is None:
            return Q(pk__in=[])
        placeable = graph_logic.placeable_system_ids_memo(
            getattr(info.context, "_loaders", None), space
        )
        return Q(**{f"{prefix}coordinate_system_id__in": placeable})


def _placeable_destination(
    info: Info, value: strawberry.ID
) -> "models.CoordinateSystem | None":
    """The space a `placeableIn` filter is asking about, or None when there is no such space here.

    Organization-scoped, unlike the scene lookup this replaced: the walk it feeds reads another
    org's edges otherwise, and while the rows that come back are scoped by the parent field
    anyway, "which of my datasets are placeable in your world" is still an answer this server
    has no reason to give. `None` rather than a raise, because a filter naming a space that is
    not there should return nothing, not fail the whole query.
    """
    return for_org(models.CoordinateSystem, info).filter(pk=value).first()


def _requires_rgb_capacity(
    axes: "Sequence[coords_logic.AxisSpec]",
    names: "Sequence[str]",
    shape: "Sequence[int]",
) -> bool:
    """Whether this lens has a channel axis with the three positions an RGB layer indexes.

    Structural capacity only. Whether those three channels *are* red, green and blue is a
    fact about the acquisition that no axis can carry, which is why RGB is never inferred
    and always stated -- see `enums.BootstrapLayerKind`. A picker offering this narrowing is
    answering "could I", not "should I".
    """
    intensity = coords_logic.resolve_render_axes(axes).intensity
    if intensity is None:
        return False
    return shape[names.index(intensity)] >= 3


def _requires_phasor_axis(
    axes: "Sequence[coords_logic.AxisSpec]",
    names: "Sequence[str]",
    shape: "Sequence[int]",
) -> bool:
    """Whether this lens carries a MICROTIME or SPECTRUM axis -- the batched form of `assert_phasor_axis`."""
    return coords_logic.resolve_render_axes(axes).phasor is not None


def _requires_vector_axis(
    axes: "Sequence[coords_logic.AxisSpec]",
    names: "Sequence[str]",
    shape: "Sequence[int]",
) -> bool:
    """Whether this lens carries a drawable DISPLACEMENT axis -- the batched form of `assert_vector_axis`.

    The same three conditions that mutation refuses on, asked as a predicate: the axis
    exists, it carries 2 or 3 components, and no more components than there are spatial
    axes to draw them along. A picker offering less than the mutation checks would offer
    a lens creation then refuses.
    """
    render = coords_logic.resolve_render_axes(axes)
    if render.vector is None or render.vector not in names:
        return False
    components = shape[names.index(render.vector)]
    spatial = 2 if render.z is None else 3
    return 2 <= components <= 3 and components <= spatial


#: What each lens-layer kind asks of a lens *beyond* renderability, which every member requires.
#: IMAGE, INTENSITY and LABEL are absent because they ask nothing extra: any drawable lens
#: yields a general or a single-channel layer, and LABEL's extra condition is about the
#: dataset's derivation rather than its axes, so it narrows `dataset_ids` earlier instead.
_LENS_KIND_REQUIREMENTS: "dict[enums.LayerKind, Callable[[Sequence[coords_logic.AxisSpec], Sequence[str], Sequence[int]], bool]]" = {
    enums.LayerKind.RGB: _requires_rgb_capacity,
    enums.LayerKind.PHASOR: _requires_phasor_axis,
    enums.LayerKind.VECTOR: _requires_vector_axis,
}


def _point_table_ids(table_ids: "set[int]", *, track: bool) -> set[int]:
    """Of these tables, the ones a point layer draws -- POINTS_2D or more -- and, for a track layer, the ones that are also TRACKED.

    The batched form of the gates `createPointLayer` and `createTrackLayer` apply, read off
    the same stored spec, so a picker never offers a table lens a layer mutation would refuse.
    """
    if not table_ids:
        return set()
    drawable = Q()
    for spec in coords_logic.POINT_TABLE_SPECS:
        drawable |= Q(
            stored_spec__contains=[spec.value, enums.TableDatasetSpec.TRACKED.value]
            if track
            else [spec.value]
        )
    return set(
        models.TableDataset.objects.filter(drawable, pk__in=table_ids).values_list(
            "pk", flat=True
        )
    )


#: The collection layer kinds: which lens model answers, over which of the placeable containers.
_COLLECTION_LAYER_KINDS: "dict[enums.LayerKind, Callable[[dict[type, set[int]]], tuple[type, set[int]]]]" = {
    enums.LayerKind.POINT: lambda placeable: (
        models.TableLens,
        _point_table_ids(placeable[models.TableDataset], track=False),
    ),
    enums.LayerKind.TRACK: lambda placeable: (
        models.TableLens,
        _point_table_ids(placeable[models.TableDataset], track=True),
    ),
    enums.LayerKind.MESH: lambda placeable: (
        models.MeshLens,
        placeable[models.MeshCollection],
    ),
    enums.LayerKind.NETWORK: lambda placeable: (
        models.NetworkLens,
        placeable[models.NetworkCollection],
    ),
    enums.LayerKind.ANNOTATION: lambda placeable: (
        models.AnnotationLens,
        placeable[models.AnnotationCollection],
    ),
    enums.LayerKind.FIXTURE: lambda placeable: (
        models.FixtureLens,
        placeable[models.Fixture],
    ),
}


def _renderable_lens_ids(
    dataset_ids: "set[int]",
    requires: "Callable[[Sequence[coords_logic.AxisSpec], Sequence[str], Sequence[int]], bool] | None" = None,
) -> set[int]:
    """Of these datasets' lenses, the ids of the ones that can actually be drawn.

    ``requires`` is an optional second gate applied to the same walk, for the kinds that ask
    something of the axes on top of renderability -- an RGB layer needs three channels to cut
    its components from, a phasor layer needs an axis to transform over.

    The batched form of the check `core.mutations.layer.assert_renderable` makes one lens at
    a time, so a picker never offers a lens creation would then refuse. Per *lens*, not per
    dataset, because a slice can crop x or y to a single column and that lens is undrawable
    while its dataset is fine. Loaded through `ArrayLens.objects.with_sources()`, which fetches
    every lens' dataset, axes and arrays in one query per relation, so the per-lens properties
    read nothing further.
    """
    if not dataset_ids:
        return set()
    renderable: set[int] = set()
    for lens in models.ArrayLens.objects.with_sources().filter(
        dataset_id__in=dataset_ids
    ):
        axes, names = lens.axis_specs, lens.axis_names
        dataset_shape = lens.dataset.shape_list
        # A dataset whose axes and arrays disagree, or that has no array at all, has nothing to
        # draw -- and a picker is the wrong place to discover the mismatch.
        if len(names) != len(dataset_shape):
            continue
        shape = coords_logic.lens_shape(dataset_shape, names, lens.slices_list)
        if not coords_logic.is_renderable(axes, names, shape):
            continue
        if requires is not None and not requires(axes, names, shape):
            continue
        renderable.add(lens.pk)
    return renderable


def _annotate_once(
    queryset: QuerySet, alias: str, expression: BaseExpression
) -> QuerySet:
    """Add an annotation unless the alias is already taken by an identical one.

    An alias is global to the queryset while a filter is not: `AND`/`OR` recurse with
    the same prefix, so two branches may annotate one queryset. Django keeps the first
    annotation of a repeated alias and silently drops the second, so callers must name
    an alias for the *expression* it stands for -- then a repeat is the same question
    asked twice, and skipping it is right. Never call this with an alias whose
    expression can vary.
    """
    if alias in queryset.query.annotations:
        return queryset
    return queryset.annotate(**{alias: expression})


def _derived_dataset_ids(
    source_id: strawberry.ID | None = None, source_ids: "set[int] | None" = None
) -> QuerySet:
    """The ids of every dataset that was derived, or only those derived from one source.

    `graph_logic.derivation_edges` expressed as a query, and it has to agree with it.
    An edge is a derivation when it leaves a space a dataset *lives in* (so
    `input__datasets` is what names the child, and a mesh or table collection's edge is
    excluded -- it does not set out from one) and lands in a space some *other* dataset's
    data lives in. The Coalesce is `graph_logic.system_dataset` in SQL: whichever resident
    the output space has is the dataset it came from.

    The self-exclusion is the load-bearing part. A level edge and a lens edge land in the
    dataset's own grid, which would otherwise make a dataset its own parent.
    `derivation_edges` drops them with `source.pk != dataset.pk`; the same test here
    compares two columns of the one row, so no subquery correlation is needed. A
    physical-space edge needs no exclusion any more -- it lands in a space *nothing* lives in,
    so the Coalesce is null and the `_source_dataset__isnull` filter drops it.

    Kind-blind, exactly as `derivation_edges` is: an UNMAPPABLE derivation is still a
    derivation, and it is the one machine-readable answer to why a dataset cannot be
    placed. Filtering it here would restore the silence that kind was invented to break.
    """
    source_dataset = Coalesce(
        "output__datasets__id",
        "output__lenses__arraylens__dataset_id",
        "output__data_arrays__dataset_id",
    )
    # The other containers a derivation may land in: a table, a sparse dataset, a mesh, a
    # network, an annotation collection, each keyed to itself as `container_map` keys it.
    # Any of them is another container than the child dataset, so no self-exclusion applies.
    source_collection = Coalesce(
        "output__table_datasets__id",
        "output__sparse_datasets__id",
        "output__mesh_collections__id",
        "output__network_collections__id",
        "output__annotation_collections__id",
    )
    edges = (
        models.Transformation.objects.filter(input__datasets__isnull=False)
        .exclude(
            graph_logic.dereference_q()
        )  # a key is never a derivation (`is_derivation_edge`)
        .annotate(_source_dataset=source_dataset, _source_collection=source_collection)
    )
    if source_ids is not None:
        edges = edges.filter(_source_dataset__in=source_ids).exclude(
            _source_dataset=F("input__datasets__id")
        )
    elif source_id is not None:
        edges = edges.filter(_source_dataset=source_id).exclude(
            _source_dataset=F("input__datasets__id")
        )
    else:
        edges = edges.filter(
            (
                Q(_source_dataset__isnull=False)
                & ~Q(_source_dataset=F("input__datasets__id"))
            )
            | Q(_source_collection__isnull=False)
        )
    return edges.values_list("input__datasets__id", flat=True)


def _descendant_dataset_ids(root: int, depth: int) -> set[int]:
    """The datasets computed from `root`, transitively, up to `depth` derivations down."""
    found: set[int] = set()
    frontier = {root}
    for _ in range(max(depth, 0)):
        children = set(_derived_dataset_ids(source_ids=frontier)) - found - {root}
        if not children:
            break
        found |= children
        frontier = children
    return found


def _in_range(field: str, value: IntRangeInput) -> Q:
    bounds = ("exact", "gt", "gte", "lt", "lte")
    return Q(
        **{
            f"{field}__{bound}": getattr(value, bound)
            for bound in bounds
            if getattr(value, bound) is not None
        }
    )


class _LengthAlong(Func):
    """``shape ->> order``: how many positions a level's array has along one axis."""

    template = "((%(expressions)s)::int)"
    arg_joiner = " ->> "

    def __init__(self, shape: F, order: OuterRef) -> None:
        super().__init__(shape, order, output_field=IntegerField())


def axes_filtered(
    queryset: QuerySet, entries: Sequence[AxisConstraintInput], prefix: str = ""
) -> tuple[QuerySet, Q]:
    """Array datasets whose intrinsic axes match every entry; one annotation an entry, named for it."""
    matched = Q()
    for entry in entries:
        axes = models.Axis.objects.filter(
            coordinate_system_id=OuterRef(f"{prefix}coordinate_system_id")
        )
        if entry.type is not None:
            axes = axes.filter(type=enums.AxisType(entry.type).value)
        if entry.name:
            axes = axes.filter(name__iexact=entry.name)
        if entry.size is not None:
            length = models.DataArray.objects.filter(
                dataset_id=OuterRef(OuterRef(f"{prefix}pk")), level=0
            ).annotate(_length=_LengthAlong(F("shape"), OuterRef("order")))
            axes = axes.annotate(
                _size=Subquery(
                    length.values("_length")[:1], output_field=IntegerField()
                )
            ).filter(_in_range("_size", entry.size))
        key = hashlib.sha1(repr(_entry_key(entry)).encode()).hexdigest()[:12]
        alias = f"_{prefix.replace('__', '_')}axes_{key}"
        if entry.count is None:
            queryset = _annotate_once(queryset, alias, Exists(axes))
            matched &= Q(**{alias: True})
        else:
            counted = (
                axes.order_by()
                .values("coordinate_system_id")
                .annotate(_count=Count("pk"))
                .values("_count")
            )
            how_many = Coalesce(Subquery(counted, output_field=IntegerField()), 0)
            queryset = _annotate_once(queryset, alias, how_many)
            matched &= _in_range(alias, entry.count)
    return queryset, matched


def _entry_key(entry: AxisConstraintInput) -> tuple:
    def bounds(value: IntRangeInput | None) -> tuple | None:
        if value is None:
            return None
        return (value.exact, value.gt, value.gte, value.lt, value.lte)

    kind = enums.AxisType(entry.type).value if entry.type is not None else None
    return (kind, entry.name, bounds(entry.size), bounds(entry.count))


def _annotate_axis_type_count(
    queryset: QuerySet, prefix: str, types: set[str]
) -> tuple[QuerySet, str]:
    """Annotate how many of `types` a dataset's intrinsic axes match, and return the alias to compare against.

    Counts the distinct axis *types* matched, which is how an all-of test is written:
    it equals `len(types)` exactly when every requested type is present.

    The alias names the expression, because an alias is global to the queryset while
    a filter is not: `AND`/`OR` recurse with the same prefix, so two branches can
    annotate one queryset. Two branches asking the same question then share the one
    annotation (identical expression, so the guard skips the second), and two asking
    different questions get different aliases instead of one silently shadowing the
    other. The Count is distinct because another filter may join in rows that
    multiply these out.
    """
    axes = f"{prefix}coordinate_system__axes"
    alias = f"_{prefix.replace('__', '_')}matched_axis_types__{'_'.join(sorted(types))}"
    expression = Count(
        f"{axes}__type", filter=Q(**{f"{axes}__type__in": list(types)}), distinct=True
    )
    return _annotate_once(queryset, alias, expression), alias


def _systems_derived_from_dataset(dataset_id: strawberry.ID) -> QuerySet:
    """The collection systems whose derivation edge lands in this dataset.

    A subquery rather than a join: `Transformation.input`/`output` are declared
    `related_name="+"`, so there is no reverse accessor to filter across, and a collection
    keeps no dataset column of its own -- the edge is the only place that fact lives, and
    duplicating it onto the collection is the copy this whole graph exists to avoid.
    """
    return (
        models.Transformation.objects.filter(
            input__isnull=False,
        )
        .filter(
            Q(output__datasets__id=dataset_id)
            | Q(output__lenses__arraylens__dataset_id=dataset_id)
            | Q(output__data_arrays__dataset_id=dataset_id)
        )
        .values("input_id")
    )
