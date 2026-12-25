import datetime
import math
from typing import TYPE_CHECKING, Annotated, Optional, cast

import kante
import strawberry
from arkitekt_datalayer import models as datalayer_models
from arkitekt_datalayer.scalars import ByteCount
from arkitekt_datalayer.types import KulisseStore, MediaStore, ZarrStore
from django.db.models import Prefetch, QuerySet
from django.utils import timezone
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON
from strawberry_django.pagination import OffsetPaginationInput

from core import base_models, enums, filters, models, order, scalars
from core import descriptors as descriptors_logic
from core.inputs import SliceInput, WindowInput
from core.inputs.coords import CoordinateInput, RegionInput, at_map
from core.logic import compositions, scene_graph, space_graph
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import coords as coords_logic
from core.logic import file_link as file_link_logic
from core.logic import frame_relation as frame_relation_logic
from core.logic import graph as graph_logic
from core.logic import instrument as instrument_logic
from core.logic import light_path as light_path_logic
from core.logic import lineage as lineage_logic
from core.logic import phasor as phasor_logic
from core.logic import recording as recording_logic
from core.logic import regions as regions_logic
from core.logic import scene as scene_logic
from core.logic.sizes import array_dataset_size_bytes
from core.render import color_by as color_by_models
from core.render import filter_by as filter_by_models
from core.render.camera.models import CameraStateModel
from core.render.camera.types import CameraState
from core.render.layer.label import LabelRenderModel
from core.render.layer.models import LayerRenderGraphModel, PhasorRenderModel
from core.render.layer.types import (
    LabelColorBy,
    LabelFilterBy,
    LabelRender,
    LayerRenderGraph,
    MeshColorBy,
    MeshFilterBy,
    NetworkColorBy,
    NetworkFilterBy,
    PhasorRender,
)
from core.scoping import for_org, scope_queryset
from core.type_gen import create_stats_type
from core.types._shared import (
    DESCRIPTORS_DESCRIPTION,
    OrgScoped,
    apply_link_filters,
    build_prescoped_queryset,
    resolve_descriptors,
)
from core.types.auth import Client, ProvenanceEntry, Task, User
from core.types.coords import (
    AffinePlacement,
    AxisVoxelSize,
    CoordinateSystem,
    EdgeRegion,
    Fixture,
    LensPlacement,
    MeshCollection,
    NetworkCollection,
    PlacementField,
    PlacementStep,
    RegionPlacement,
    Resident,
    Transformation,
    VoxelSize,
)
from core.types.visualization import Visualization
from ctkit.models import CtStateModel
from ctkit.types import CtStateGraph
from devicekit.models import DeviceGraphModel
from devicekit.types import DeviceGraph
from embeddings.strawberry import Embedding, embedding_of
from emkit.hardware import EmHardwareModel
from emkit.hardware import device_graph as em_device_graph
from emkit.models import EmStateModel
from emkit.types import EmHardware, EmStateGraph
from kanne_server import scalars as kanne_scalars
from lightpath.objects.models import LightpathGraphModel, Pose3DModel
from lightpath.objects.types import LightpathGraph, Pose3D
from mrkit.hardware import MrHardwareModel, device_graph
from mrkit.models import MrStateModel
from mrkit.types import MrHardware, MrStateGraph
from optikit import path_types
from optikit.flat import flat_state
from optikit.models import OptikitStateModel, engaged_path
from optikit.path import (
    Changer,
    LightPathModel,
    OpticsModel,
    PartScope,
)
from optikit.path_types import Imaging, LightPath, Nominal, PartOptics, SeenSlot
from optikit.types import OptikitStateGraph
from recordkit.instrument import is_stored
from recordkit.parts import NOMINAL_BY_PART_KIND
from recordkit.types import (
    InstrumentEdge,
    InstrumentElement,
    instrument_edges,
    instrument_elements,
)
from rigkit.models import RigStateModel
from rigkit.types import RigStateGraph

if TYPE_CHECKING:
    # The picker, sparse and table types below are lazy annotations for the same reason.
    from core.types.column_options import ColorByOption

    # Only for the lazy annotation on the file-link fields below; importing it at runtime
    # would be a cycle, since `core.types.file_link` references this module in return.
    from core.types.file_link import FileLink

    # Same reason: `core.types.folder` imports this module for the layer/scene types.
    from core.types.folder import File, Folder
    from core.types.recording import ReadoutAt, Recording
    from core.types.sparse_dataset import SparseDataset
    from core.types.table_dataset import ColumnSummary, TableDataset


#: Key for the per-request latest-snapshot-per-scene map on the context's loader store.
_LATEST_SNAPSHOT_KEY = "latest_snapshot_by_scene"


# Where `ArrayDataset.fullLens` finds its prefetched answer: the dataset's unsliced lenses,
# oldest first. Its own attribute rather than the `lenses` relation, so the prefetch cannot
# narrow what `ArrayDataset.lenses` reads on the same row.
_FULL_LENSES_ATTR = "_prefetched_full_lenses"
#: The whole lens with its nomination, for the dataset's `defaultScene`/`latestSnapshot`: a second prefetch of the same row, under its own name so the two hints never collide.
_NOMINATING_LENS_ATTR = "_prefetched_nominating_lens"
_NOMINATING_LENS_PREFETCH = lambda info: Prefetch(  # noqa: E731
    "lenses",
    queryset=models.ArrayLens.objects.filter(slices=[])
    .select_related("default_scene")
    .order_by("pk"),
    to_attr=_NOMINATING_LENS_ATTR,
)


def _nominating_lens(dataset: models.ArrayDataset) -> "models.ArrayLens | None":
    """The dataset's whole lens, which holds its nomination; prefetched on a page, one query otherwise."""
    prefetched = getattr(dataset, _NOMINATING_LENS_ATTR, None)
    if prefetched is not None:
        return prefetched[0] if prefetched else None
    return (
        models.ArrayLens.objects.filter(dataset=dataset, slices=[])
        .select_related("default_scene")
        .order_by("pk")
        .first()
    )


def _latest_snapshot_map(info: Info) -> "dict[int, models.SceneSnapshot] | None":
    """The latest snapshot per scene id, organization-scoped, built once per request.

    One ``DISTINCT ON (scene_id)`` query (Postgres-specific) covers every scene the
    request can see, so a page of scenes or datasets reads its tiles from a dict
    instead of running one ``ORDER BY created_at LIMIT 1`` per row.

    Still whole-org rather than scoped to the ids on the page, and deliberately: the map is
    built lazily on the *first* row that asks, and a resolver has no view of the other rows'
    scenes at that moment. Scoping it would need the page's scene ids up front, which is a
    prefetch-shaped change rather than a filter. The index it rides
    (``scene_snapshot_latest_idx`` on ``(scene, -created_at)``) makes the scan cheap, and the
    map holds at most one row per scene.

    Returns None when the context carries no loader store (off-request use) --
    callers then fall back to their per-row query rather than paying a whole-org
    scan with nowhere to cache it.
    """
    loaders = getattr(info.context, "_loaders", None)
    if loaders is None:
        return None
    by_scene = loaders.get(_LATEST_SNAPSHOT_KEY)
    if by_scene is None:
        rows = (
            models.SceneSnapshot.objects.filter(
                organization=info.context.request.organization
            )
            .select_related("store")
            .order_by("scene_id", "-created_at", "-pk")
            .distinct("scene_id")
        )
        by_scene = {snap.scene_id: snap for snap in rows}
        loaders[_LATEST_SNAPSHOT_KEY] = by_scene
    return by_scene


def _default_scene_snapshot(
    info: Info, dataset: models.ArrayDataset
) -> "SceneSnapshot | None":
    """The newest picture of the scene this dataset nominates, or None if it nominates none.

    This replaced a walk. ``latestSnapshot`` used to derive its answer from *sole occupancy* --
    the newest picture of a scene whose only anchored dataset was this one -- which cost five
    whole-org queries to build a map and then declined to answer at all whenever the dataset
    shared a scene with any other. A gallery of datasets staged together, the common case, got
    no tiles for six queries a page.

    A nominated scene is both cheaper and more honest: ``default_scene_id`` is a local column,
    so the whole map is gone, and the answer is one a person chose rather than one inferred
    from an arrangement that may not even be drawn.

    **What it gives up**: the old answer guaranteed the picture showed this dataset and nothing
    else. A nominated scene may blend several. That is the trade, and the field description
    says so.
    """
    whole = _nominating_lens(dataset)
    return _scene_snapshot(info, whole.default_scene_id if whole is not None else None)


def _scene_snapshot(info: Info, scene_id: "int | None") -> "SceneSnapshot | None":
    """The newest picture of one scene, read from the per-request map when there is one.

    The lookup half of :func:`_default_scene_snapshot`, split out because a lens answers the
    same question with a scene id of its own -- its nomination when it is sliced -- and must
    read the same map rather than run a query per card.
    """
    if scene_id is None:
        return None
    by_scene = _latest_snapshot_map(info)
    if by_scene is None:
        return (
            models.SceneSnapshot.objects.filter(scene_id=scene_id)
            .order_by("-created_at", "-pk")
            .first()
        )
    return by_scene.get(scene_id)


@kante.django_type(
    models.ArrayDataset,
    filters=filters.ArrayDatasetFilter,
    ordering=order.ArrayDatasetOrder,
    pagination=True,
    description="A multi-dimensional array dataset. Its dimensions and their types live on the axes of its INTRINSIC (pixel grid) coordinate system; physical units live on the physical spaces it has edges into; its pyramid levels are DataArrays, each mapping into its grid",
)
class ArrayDataset(OrgScoped):
    """A multi-dimensional array dataset with named dimensions, described by its intrinsic pixel-grid coordinate system."""

    key: scalars.DerivationKey = kante.django_field(
        description="What the app that made it calls this output (`mask`); `root` on a root. See `DerivationKey`"
    )

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    creator: User | None = kante.django_field(description="The user who made it")

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description=(
            "The descriptors `createLens(input: {dataset: <this>, slices:})` would give the lens it returns, without making it: what that selection provides to an action's port "
            "(one plane of a stack is an IMAGE, a pinned frame or channel counts one). The slices are dataset indices, spelled as `createLens` takes them. Null where the cut would be "
            "refused -- an axis the dataset lacks, an axis sliced twice, a window that selects nothing"
        )
    )
    def descriptors_sliced(self, info: Info, slices: list[SliceInput]) -> JSON | None:
        """The descriptors of this dataset's lens for ``slices``, computed over an unsaved lens."""
        return coordinate_system_logic.sliced_descriptors(self, slices)

    @kante.django_field(
        description="This dataset's stored vector, as `<model id>:<floats>`. Null until it has been indexed."
    )
    def embedding(self) -> Embedding | None:
        return embedding_of(self)

    folder: Annotated["Folder", strawberry.lazy("core.types.folder")] | None = (
        kante.django_field(
            description="The folder this dataset is filed in. Organisational only: it says where a user keeps this dataset, never where the data sits in space -- that is `intrinsicSystem` and the edges out of it"
        )
    )

    source_compression: enums.SourceCompression | None = kante.django_field(
        description="What compression had done to its values before they came here: LOSSY for a JPEG photograph or most slide scans, whatever they are stored as now. Null when nobody said, and on data computed from other data: ask what it was computed from"
    )

    @kante.django_field(
        description=(
            "The files this dataset was converted from -- the CZI a converter read to write these arrays, named per series. **Read this alongside `derivedFrom`, not instead of "
            "it**: `derivedFrom` says which *data* this was computed from and relates two coordinate systems, while this says which *bytes* it was read out of and relates to no "
            "space at all, because a file has none. Both can be non-empty and complete"
        ),
        prefetch_related=["file_links__file"],
        graphql_type=list[
            Annotated["FileLink", strawberry.lazy("core.types.file_link")]
        ],
    )
    def source_files(
        self,
        root: models.ArrayDataset,
        info: Info,
        filters: filters.FileLinkFilter | None = strawberry.UNSET,
    ) -> list[models.FileLink]:
        """The links naming a file this dataset was produced from."""
        if not filters:
            prefetched = file_link_logic.prefetched_links(
                root, enums.FileLinkDirectionChoices.SOURCE
            )
            if prefetched is not None:
                return prefetched
        return apply_link_filters(
            file_link_logic.links_for(root, enums.FileLinkDirectionChoices.SOURCE),
            filters,
            info,
        )

    @kante.django_field(
        description="The files written out of this dataset: an OME-TIFF export, a rendered snapshot registered as a file. The mirror of `sourceFiles`",
        prefetch_related=["file_links__file"],
        graphql_type=list[
            Annotated["FileLink", strawberry.lazy("core.types.file_link")]
        ],
    )
    def exports(
        self,
        root: models.ArrayDataset,
        info: Info,
        filters: filters.FileLinkFilter | None = strawberry.UNSET,
    ) -> list[models.FileLink]:
        """The links naming a file written out of this dataset."""
        if not filters:
            prefetched = file_link_logic.prefetched_links(
                root, enums.FileLinkDirectionChoices.RENDITION
            )
            if prefetched is not None:
                return prefetched
        return apply_link_filters(
            file_link_logic.links_for(root, enums.FileLinkDirectionChoices.RENDITION),
            filters,
            info,
        )

    id: auto
    name: auto
    description: str | None
    created_at: datetime.datetime = kante.django_field(
        description="When this dataset was created"
    )
    size_bytes: ByteCount | None = kante.django_field(
        annotate=lambda info: array_dataset_size_bytes(),
        description="The bytes this dataset holds: every level of its pyramid, as their stores measured them when the upload finished. Null when no store could be measured",
    )
    # `name` and `description` are the only two fields `updateArrayDataset` can reach, which is
    # exactly why the audit trail is worth reading: a rename is the one thing about a dataset
    # that can change, so who changed it is the one history there is to keep.
    provenance_entries: list["ProvenanceEntry"] = kante.django_field(
        description="Every change made to this dataset: who created it, and every subsequent rename or redescription, attributed to the client, user and task it happened under. Only `name` and `description` can change -- the arrays, the axes and the coordinate systems built from them are fixed at creation"
    )
    created_through: Task | None = kante.django_field(
        description="The task this dataset was created through, if any"
    )
    anchors: list["CoordinateAnchor"] = kante.django_field(
        description="The coordinate anchors of this dataset, each pinning metadata spokes -- a microscope state, OME metadata, a value histogram, a channel label -- to some of its level-0 coordinates"
    )

    @kante.django_field(
        description="The instrument it was recorded with: every part, and what goes between them. Others can be recorded with it too. Null when nobody said, and on data computed from other data: ask what it was computed from",
        graphql_type=Optional["Instrument"],
    )
    def recorded_with(
        self, root: models.ArrayDataset, info: Info
    ) -> models.Instrument | None:
        return recording_logic.recorded_with_of(root)

    @kante.django_field(
        description="How it was recorded: what was held, repeated and read, and when. Null when nobody said",
        graphql_type=Optional[  # noqa: UP045 -- a string cannot `|`
            Annotated["Recording", strawberry.lazy("core.types.recording")]
        ],
    )
    def recording(
        self, root: models.ArrayDataset, info: Info
    ) -> models.Recording | None:
        return getattr(root, "recording", None)

    @kante.django_field(
        description="Every read that made one position, with what was held meanwhile, when it was, and which way the light went. An axis left out is named by what needs it. `at` can also name a loop of the recording that the data does not show"
    )
    def recording_at(
        self, root: models.ArrayDataset, info: Info, at: list[CoordinateInput]
    ) -> list[Annotated["ReadoutAt", strawberry.lazy("core.types.recording")]]:
        from core.types.recording import recording_at

        return recording_at(root, at_map(at) or {})

    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )
    # Described by their own fields: the help text names the deriver (core.derived).
    acquisition_start: datetime.datetime | None = kante.django_field(
        description=models.ArrayDataset._meta.get_field("acquisition_start").help_text
    )
    acquisition_end: datetime.datetime | None = kante.django_field(
        description=models.ArrayDataset._meta.get_field("acquisition_end").help_text
    )
    derivation_conflicts: list["DerivationConflict"] = kante.django_field(
        description="Anchors of this dataset that cannot all be true, found while deriving its columns: an anchor contradicting one it holds over. Each leaves its column null. Empty when the metadata is consistent"
    )
    data_arrays: list["DataArray"] = kante.django_field(
        description="The multiscale data arrays belonging to this dataset"
    )

    @kante.django_field(
        description="Whether its lineage starts here: no derivation edge from another container above it. A file it was converted out of does not count -- the file is the bytes the lineage came in as, and its series are the roots. Where `derivedLineage` asks from"
    )
    def is_lineage_root(self, info: Info) -> bool:
        dataset = cast("models.ArrayDataset", self)
        return lineage_logic.is_root("dataset", dataset.pk, dataset.organization_id)

    @kante.django_field(
        description="The dataset's INTRINSIC coordinate system: its level-0 pixel grid, the space every pyramid level and lens maps into and the space ROIs resolve against. Structural and unit-independent"
    )
    def intrinsic_system(self, info: Info) -> CoordinateSystem | None:
        """The dataset's INTRINSIC coordinate system."""
        return self.intrinsic_coordinate_system

    @kante.django_field(
        description="The edges from this dataset's pixel grid back into the lenses it was computed from, when it is a derived dataset: one for a deconvolution or a resample, several for a fusion of channels or tiles. Empty for a dataset that was acquired rather than derived. The order is the priority its creator declared: the first edge is the primary parent, the one that places the dataset. They are edges, not labels: each carries the map itself, so a client can compose it -- and they are why a derived dataset inherits its sources' placements instead of needing its own registration"
    )
    def derived_from(self, info: Info) -> list[Transformation]:
        """The stored derivation edges, primary parent first, if this dataset was computed from others."""
        return graph_logic.derivation_edges(self)

    @kante.django_field(
        description="The datasets computed from this one -- the other end of `derivedFrom`, and the way to ask what a source produced: the deconvolutions, segmentations and projections that named a space of this dataset as their parent. Derived from the same edges, never a stored back-reference that could disagree with them. Every child, not just those this dataset places: a fusion that named this source second is listed here, and so is a child whose derivation is UNMAPPABLE -- it came from here even though its geometry did not survive. The maps themselves are on each child's own `derivedFrom`"
    )
    def derived_datasets(self, info: Info) -> list["ArrayDataset"]:
        """The datasets whose derivation edges land in one of this dataset's spaces."""
        return graph_logic.derived_datasets(self)

    @kante.django_field(
        description=(
            "Everything computed from this dataset, whatever kind of container it is: the derived datasets `derivedDatasets` lists, and also the measurement tables, mesh "
            "collections and annotation collections that named this dataset as their source. A separate field rather than a widening of that one, which stays honestly about "
            "*datasets*. Same edges, same kind-blindness: an UNMAPPABLE child came from here even though its geometry did not survive"
        )
    )
    def derived_residents(self, info: Info) -> list[Resident]:
        """Every container whose derivation edges land in one of this dataset's spaces."""
        return graph_logic.derived_containers(self)

    @kante.django_field(
        description="How many containers `derivedResidents` lists: a count for a tile, without loading what they are"
    )
    def derived_residents_count(self, info: Info) -> int:
        """The number of containers derived from this dataset."""
        return len(graph_logic.derived_containers(self))

    @kante.django_field(
        prefetch_related=["data_arrays"],
        description="Whether this dataset carries a resolution pyramid. Derived: true when it has more than one level",
    )
    def multiscale(self, info: Info) -> bool:
        """Whether the dataset has more than one pyramid level."""
        return self.multiscale

    @kante.django_field(
        prefetch_related=["coordinate_system__axes"],
        description="The dataset's axis names, in array order. Derived from the axes of its intrinsic coordinate system",
    )
    def axis_names(self, info: Info) -> list[str]:
        """The dataset's axis names."""
        return self.axis_names

    @kante.django_field(
        prefetch_related=["data_arrays"],
        description=(
            "Whether every downsampled level of this pyramid was built by a method that only ever returns a value already present in the input -- NEAREST or MODE. Only meaningful "
            "when the values are object ids, and only *reportable* rather than enforceable: `createArrayDataset` refuses a non-compliant pyramid on a dataset already declared "
            "CATEGORIZED or carrying an INDEX axis, but a mask can be declared a mask afterwards, by the `keyedBy` FIELD edge authored when its object table is created -- and by then the levels exist. "
            "False means the levels above 0 hold ids that were interpolated into existence and belong to no object; treat level 0 as the only trustworthy one. Null when no level "
            "says how it was made, which is not the same as compliant. True for an unpyramided dataset: there is nothing that could be wrong"
        ),
    )
    def pyramid_is_label_compliant(self, info: Info) -> bool | None:
        """Whether every downsampled level was built by picking rather than averaging."""
        methods = [
            array.scale_method for array in self.data_arrays.all() if array.level != 0
        ]
        if not methods:
            return True
        if all(method is None for method in methods):
            return None
        return all(method in enums.LABEL_COMPLIANT_SCALE_METHODS for method in methods)

    @kante.django_field(
        description="What this dataset structurally is, materialized at creation from the axes of its intrinsic coordinate system and its level-0 shape: the one spatial spec its SPACE axes denote, then a modifier per non-spatial axis type: the acquisition ones (TIMESERIES, MULTICHANNEL, SPECTRAL, FLIM), then the ones that say what the values or positions are (DISPLACEMENT_FIELD, COORDINATE_FIELD, INDEXED). An axis counts only when it has more than one position. A 3D timelapse is [VOLUME, TIMESERIES, MULTICHANNEL]; a 2D flow field is [IMAGE, DISPLACEMENT_FIELD]. Last comes TRACE, for a dataset that is a curve along one measured axis: a decay is [SCALAR, FLIM, TRACE], a line profile per channel [PROFILE, MULTICHANNEL, TRACE]. A stack stored with a single plane is an IMAGE, and a single frame is not a TIMESERIES; `hasAxisTypes` is the filter for whether an axis is declared at all. Empty while the intrinsic system does not exist yet"
    )
    def spec(self, info: Info) -> list[enums.ArrayDatasetSpec]:
        """Every spec the dataset's axes satisfy."""
        return self.spec

    @kante.django_field(
        prefetch_related=["data_arrays"],
        description="The dataset's shape: that of its level-0 array",
    )
    def shape(self, info: Info) -> list[int]:
        """The dataset's shape."""
        return self.shape_list

    @kante.django_field(
        description=(
            "The compositions that draw this dataset: every scene, chart and grid with a layer through any lens of it -- its whole lens or a crop of it. Derived, never "
            "stored, kind by kind in registration order and oldest first within a kind. `scenes` is the scenes alone"
        )
    )
    def visualizations(self, info: Info) -> list[Visualization]:
        """The scenes, charts and grids with a layer through a lens of this dataset."""
        lens_ids = list(self.lenses.values_list("pk", flat=True))
        return [
            row
            for _composition, rows in compositions.drawing(lens_ids)
            for row in build_prescoped_queryset(info, rows).order_by("pk")
        ]

    @kante.django_field(
        description="The scenes this dataset is rendered in, reached through its lenses' layers. Derived, never stored: a scene is a composition and this is a fact of the graph, so there is no dataset-to-scene column that could disagree with it. A scene shows this dataset once a layer over one of its lenses is composed there -- typically by staging one of its spaces with createSceneFromCoordinateSystem"
    )
    def scenes(self, info: Info) -> list["Scene"]:
        """The scenes this dataset is rendered in, through its lenses' layers."""
        return list(
            models.Scene.objects.filter(
                layers__lens__arraylens__dataset=self
            ).distinct()
        )

    @kante.django_field(
        description=(
            "The array lenses over this dataset, oldest first. `sliced: true` keeps the ones that cut something out -- the crops and sub-volumes people work on; `sliced: false` the one that "
            "selects everything, which is `fullLens`. A list for people wants `sliced: true` and `fullLens` beside it"
        )
    )
    def lenses(self, info: Info, sliced: bool | None = None) -> list["ArrayLens"]:
        """The dataset's lenses, optionally only the sliced or only the unsliced ones."""
        lenses = self.lenses.order_by("pk")
        if sliced is None:
            return list(lenses)
        return list(lenses.exclude(slices=[]) if sliced else lenses.filter(slices=[]))

    @kante.django_field(
        # One query for a page of datasets rather than one a row: every tile links to this.
        prefetch_related=[
            lambda info: Prefetch(
                "lenses",
                queryset=models.ArrayLens.objects.filter(slices=[]).order_by("pk"),
                to_attr=_FULL_LENSES_ATTR,
            )
        ],
        description=(
            "The lens that selects this whole dataset: what a viewer opens for it, and the handle to pass wherever a `Lens` is asked for and the whole array is meant. Every dataset is "
            "created with one, and there is one; null only for a dataset with no pixel grid to select from -- reading never mints one"
        ),
    )
    def full_lens(self, info: Info) -> Optional["ArrayLens"]:
        """The whole lens over this dataset, if any."""
        prefetched = getattr(self, _FULL_LENSES_ATTR, None)
        if prefetched is not None:
            return prefetched[0] if prefetched else None
        return self.lenses.filter(slices=[]).order_by("pk").first()

    @kante.django_field(
        description=(
            "Where this dataset's voxels land on a lens: the route from its pixel grid into the lens' space, composed -- what pastes a crop's "
            "segmentation back into the image it was cut from. Null when the two never meet"
        )
    )
    def placement_on(
        self, root: models.ArrayDataset, info: Info, lens: strawberry.ID
    ) -> LensPlacement | None:
        """The dataset's route onto a lens, composed."""
        target = for_org(models.Lens, info).filter(pk=lens).first()
        if target is None or root.coordinate_system is None:
            return None
        return LensPlacement.of(
            space_graph.placement_onto(info, root.coordinate_system, target)
        )

    @kante.django_field(
        description=(
            "The lens keeping exactly one channel of this dataset, by its position along the channel axis: the selection a scene draws that channel through. "
            "Only one that exists -- a scene staged over the dataset makes them -- and null for a position the dataset does not have or no lens keeps yet"
        ),
        graphql_type=Optional["ArrayLens"],
    )
    def channel_lens(
        self, root: models.ArrayDataset, info: Info, index: int
    ) -> models.ArrayLens | None:
        axis = scene_logic._intensity_axis(root)
        if (
            axis is None
            or not 0 <= index < root.shape_list[root.axis_names.index(axis)]
        ):
            return None
        slices = coords_logic.normalize_slices(
            root.shape_list,
            root.axis_names,
            [base_models.SliceInputModel(axis=axis, start=index, stop=index + 1)],
        )
        return models.ArrayLens.objects.filter(dataset=root, slices=slices).first()

    @kante.django_field(
        prefetch_related=[_NOMINATING_LENS_PREFETCH],
        description=(
            "The scene to open for this dataset, and where `latestSnapshot` comes from: the nomination its whole lens holds (`fullLens.defaultScene`), so `setDefaultScene` here and "
            "`setLensDefaultScene` on that lens are one write. A nomination, not a derivation: it says nothing about where the data sits and is **not** the answer to which scenes show "
            "this dataset -- that is `scenes`, which the coordinate graph answers and which no stored column could contradict. Null until something sets it, with `setDefaultScene`, "
            "`setLensDefaultScene`, or `defaultFor` on either scene-creating mutation"
        ),
    )
    def default_scene(self, info: Info) -> Optional["Scene"]:
        """The scene this dataset nominates, through its whole lens."""
        whole = _nominating_lens(self)
        return whole.default_scene if whole is not None else None

    @kante.django_field(
        prefetch_related=[_NOMINATING_LENS_PREFETCH],
        description=(
            "The most recent picture of this dataset's `defaultScene`, for previewing it without loading the array. Null when no default scene is set. **A picture of the scene, not "
            "of the dataset**: snapshots are taken of compositions, so if the nominated scene stages other data too, the tile shows that data as well. This used to answer instead "
            "from *sole occupancy* -- the newest picture of a scene whose only anchored dataset was this one -- which guaranteed the picture showed nothing else but returned null "
            "for every dataset staged alongside another, and cost a five-query graph walk per request to decide"
        ),
    )
    def latest_snapshot(self, info: Info) -> Optional["SceneSnapshot"]:
        """The newest picture of the scene this dataset nominates."""
        return _default_scene_snapshot(info, self)


@strawberry.type(
    description="How much one step along an axis spans, measured against another grid's steps"
)
class AxisScaleFactor:
    axis: str = strawberry.field(description="The axis, by name")
    factor: float = strawberry.field(
        description="How many steps of the other grid one step along this axis spans"
    )


@kante.django_type(
    models.DataArray,
    filters=filters.DataArrayFilter,
    ordering=order.DataArrayOrder,
    pagination=True,
    description="One level of a dataset's resolution pyramid: a zarr-backed array, with its own voxel-index coordinate system and a stored edge into the dataset's intrinsic space",
)
class DataArray(OrgScoped):
    """One level of a dataset's resolution pyramid, with the edge that places it in the dataset's intrinsic space."""

    id: auto
    store: ZarrStore
    shape: list[int]
    chunk_shape: list[int]
    level: int
    scale_method: enums.ScaleMethod | None = strawberry.field(
        description="How this level's voxels were computed from the level above it. Null for level 0, which was downsampled from nothing, and null for a level whose writer did not say. Over a dataset whose values are object ids only NEAREST and MODE are honest -- see `ArrayDataset.pyramidIsLabelCompliant`"
    )

    @kante.django_field(
        select_related=["coordinate_system", "dataset__coordinate_system"],
        description="The coordinate system this level's voxels live in. Level 0 owns none: the dataset's INTRINSIC system IS the level-0 pixel grid, so this resolves to it. Higher levels own an ARRAY (voxel index) system",
    )
    def coordinate_system(self, info: Info) -> CoordinateSystem | None:
        """The system this level's voxels live in: its own ARRAY system, or intrinsic for level 0."""
        return self.space

    @kante.django_field(
        description="The edge from this level's voxel space into the dataset's intrinsic space. Its scale is absolute -- derived from the actual shapes, not from a nominal 2**level -- so a pyramid whose axes do not halve cleanly is described correctly. Null for level 0: its space IS the intrinsic space, and there is nothing to map",
    )
    def to_parent(self, info: Info) -> Transformation | None:
        """The stored level-to-intrinsic edge."""
        return self.to_parent

    @kante.django_field(
        select_related=["coordinate_system", "dataset__coordinate_system"],
        prefetch_related=[
            "coordinate_system__axes",
            "dataset__coordinate_system__axes",
        ],
        description=(
            "How many level-0 voxels one voxel of this level spans, per axis of this level, read off `toParent`: 4.0 on y and x for a level downsampled by four, 1.0 on an "
            "axis it keeps. Every 1.0 for level 0. Null when the edge does not condense into an affine map, which a stored level edge always does"
        ),
    )
    def relative_scale(self, info: Info) -> list[AxisScaleFactor] | None:
        """The level's scale against level 0, condensed from its stored edge."""
        space = self.space
        if space is None:
            return None
        names = [axis.name for axis in space.axes.all()]
        if self.to_parent is None:
            return [AxisScaleFactor(axis=name, factor=1.0) for name in names]
        parent = self.dataset.coordinate_system
        try:
            condensed = graph_logic.condense_path(
                [(self.to_parent, False)],
                source_axes=names,
                destination_axes=[axis.name for axis in parent.axes.all()],
            )
        except coords_logic.NonAffineTransformError:
            return None
        factors = []
        for column, name in enumerate(condensed.input_axes):
            factor = math.sqrt(
                sum(row[column] * row[column] for row in condensed.matrix)
            )
            factors.append(AxisScaleFactor(axis=name, factor=factor))
        return factors


def _named_instrument(
    spoke: models.OptikitState
    | models.RigState
    | models.MrState
    | models.CtState
    | models.EmState,
    info: Info,
    modality: enums.InstrumentModality,
) -> models.Instrument | None:
    """The instrument of this modality a state spoke names by ref."""
    ref = (spoke.state or {}).get("instrument")
    if ref is None:
        return None
    return (
        for_org(models.Instrument, info)
        .filter(ref=ref, modality=modality.value)
        .first()
    )


def _path_of(spoke: models.OptikitState) -> LightPathModel | None:
    """The light path a state was recorded as, read once per spoke. Null: an instrument graph."""
    state = OptikitStateModel(**(spoke.state or {}))
    if state.path_config is None or state.instrument is None:
        return None
    if not hasattr(spoke, "_light_path_cache"):
        instrument = models.Instrument.objects.filter(
            organization_id=spoke.anchor.organization_id, ref=state.instrument
        ).first()
        path = instrument and light_path_logic.read_path(instrument, state)
        spoke._light_path_cache = path  # pyright: ignore[reportAttributeAccessIssue]
    return spoke._light_path_cache  # pyright: ignore[reportAttributeAccessIssue]


@kante.django_type(
    models.OptikitState,
    pagination=True,
    description="The hardware truth: the recorded microscope (Optikit) state pinned to a coordinate anchor",
)
class OptikitState:
    """The hardware truth: the recorded microscope (Optikit) state pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(
        description="The recorded microscope state: the instrument's ref, how its elements were set, stage, focus and environment",
        graphql_type=OptikitStateGraph,
    )
    def state(self, root: models.OptikitState, info: Info) -> OptikitStateModel:
        """The recorded microscope state."""
        state = OptikitStateModel(**root.state)
        path = _path_of(root)
        return state if path is None else flat_state(path, state)

    @kante.django_field(
        description="The instrument the state names, null when it names none",
        graphql_type=Optional["Instrument"],
    )
    def instrument(
        self, root: models.OptikitState, info: Info
    ) -> models.Instrument | None:
        return _named_instrument(root, info, enums.InstrumentModality.OPTICAL)

    @kante.django_field(
        description="The light path at this coordinate: the instrument's part this state engaged. An element drops out when disengaged, or when another of its group is engaged",
        graphql_type=LightpathGraph | None,
    )
    def path(self, root: models.OptikitState, info: Info) -> LightpathGraphModel | None:
        instrument = _named_instrument(root, info, enums.InstrumentModality.OPTICAL)
        if instrument is None:
            return None
        path = _path_of(root)
        if path is not None:
            return light_path_logic.graph_of(instrument, path)
        return engaged_path(
            LightpathGraphModel(**instrument.graph), OptikitStateModel(**root.state)
        )

    @kante.django_field(
        description="What the light went through, and how each piece was set, complete with what its parts are sold as. Null for a state on an instrument graph: `path` and `state` hold that one",
        graphql_type=LightPath | None,
    )
    def light_path(self, root: models.OptikitState, info: Info) -> LightPath | None:
        path = _path_of(root)
        return None if path is None else path_types.light_path(path)

    @kante.django_field(
        description="What each detector saw -- magnification, pixel at the sample, resolution -- calculated from the light path, the machine's statements and the image's own scale. Empty without a `lightPath`",
        graphql_type=list[Imaging],
    )
    def imaging(self, root: models.OptikitState, info: Info) -> list[Imaging]:
        path = _path_of(root)
        if path is None:
            return []
        results = light_path_logic.imaged(root.anchor.dataset, path)
        return [path_types.imaging(result) for result in results]

    @kante.django_field(
        description="What this changer had in the beam in other images of the same microscope, which its path must name by a UNIT identifier. Seen, not installed",
        graphql_type=list[SeenSlot],
    )
    def alternatives(
        self, root: models.OptikitState, info: Info, changer: strawberry.ID
    ) -> list[SeenSlot]:
        path = _path_of(root)
        instrument = _named_instrument(root, info, enums.InstrumentModality.OPTICAL)
        if path is None or instrument is None:
            return []
        here = next((e for e in path.walk() if e.id == changer), None)
        if not isinstance(here, Changer):
            raise ValueError(f"The light path has no changer {changer!r}")
        return [
            SeenSlot(
                slot=seen.slot,
                active=path_types.element(seen.active) if seen.active else None,
                dataset_count=count,
            )
            for seen, count in light_path_logic.alternatives(instrument, here)
        ]


@kante.django_type(
    models.RigState,
    pagination=True,
    description="The hardware truth: the recorded electrophysiology rig state pinned to a coordinate anchor",
)
class RigState:
    """The hardware truth: the recorded electrophysiology rig state pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(
        description="The recorded rig state: clamp mode, holding level and the amplifier's measurements as quantities, everything else as per-device named settings",
        graphql_type=RigStateGraph,
    )
    def state(self, root: models.RigState, info: Info) -> RigStateModel:
        """The recorded rig state."""
        return RigStateModel(**root.state)

    @kante.django_field(
        description="The instrument the state names, null when it names none",
        graphql_type=Optional["Instrument"],
    )
    def instrument(self, root: models.RigState, info: Info) -> models.Instrument | None:
        return _named_instrument(root, info, enums.InstrumentModality.RIG)


@kante.django_type(
    models.MrState,
    pagination=True,
    description="The hardware truth: the recorded MRI scanner state pinned to a coordinate anchor",
)
class MrState:
    """The hardware truth: the recorded MRI scanner state pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(
        description="The recorded scanner state: field, sequence timing and encoding as quantities, everything else as per-device named settings",
        graphql_type=MrStateGraph,
    )
    def state(self, root: models.MrState, info: Info) -> MrStateModel:
        """The recorded scanner state."""
        return MrStateModel(**root.state)

    @kante.django_field(
        description="The instrument the state names, null when it names none",
        graphql_type=Optional["Instrument"],
    )
    def instrument(self, root: models.MrState, info: Info) -> models.Instrument | None:
        return _named_instrument(root, info, enums.InstrumentModality.MR)


@kante.django_type(
    models.CtState,
    pagination=True,
    description="The hardware truth: the recorded CT scanner state pinned to a coordinate anchor",
)
class CtState:
    """The hardware truth: the recorded CT scanner state pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(
        description="The recorded scanner state: tube, exposure and reconstruction as quantities, everything else as per-device named settings",
        graphql_type=CtStateGraph,
    )
    def state(self, root: models.CtState, info: Info) -> CtStateModel:
        """The recorded scanner state."""
        return CtStateModel(**root.state)

    @kante.django_field(
        description="The instrument the state names, null when it names none",
        graphql_type=Optional["Instrument"],
    )
    def instrument(self, root: models.CtState, info: Info) -> models.Instrument | None:
        return _named_instrument(root, info, enums.InstrumentModality.CT)


@kante.django_type(
    models.EmState,
    pagination=True,
    description="The hardware truth: the recorded electron microscope state pinned to a coordinate anchor",
)
class EmState:
    """The hardware truth: the recorded electron microscope state pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(
        description="The recorded microscope state: voltage, dose, lenses, detection and stage as quantities, everything else as per-device named settings",
        graphql_type=EmStateGraph,
    )
    def state(self, root: models.EmState, info: Info) -> EmStateModel:
        """The recorded microscope state."""
        return EmStateModel(**root.state)

    @kante.django_field(
        description="The electrons' wavelength at the specimen, calculated from the voltages. Null when none is stated",
        graphql_type=kanne_scalars.GenericQuantity | None,
    )
    def wavelength(self, root: models.EmState, info: Info) -> str | None:
        return EmStateModel(**root.state).wavelength()

    @kante.django_field(
        description="The instrument the state names, null when it names none",
        graphql_type=Optional["Instrument"],
    )
    def instrument(self, root: models.EmState, info: Info) -> models.Instrument | None:
        return _named_instrument(root, info, enums.InstrumentModality.EM)


@kante.django_type(
    models.ValueHistogram,
    pagination=True,
    description="The distribution of pixel values pinned to a coordinate anchor, including histogram bins, min/max and percentile limits",
)
class ValueHistogram:
    """The distribution of pixel values pinned to a coordinate anchor, including histogram bins, min/max and percentile limits"""

    id: auto
    p1: float | None
    p99: float | None
    histogram: list[float]
    bins: list[float]
    min: float | None
    max: float | None


@kante.django_type(
    models.Instrument,
    filters=filters.InstrumentFilter,
    ordering=order.InstrumentOrder,
    pagination=True,
    description="An instrument, stored once by content. One that datasets are `recordedWith` is its `elements` and the `edges` between them, whatever sort of machine it is. One that a state names by `ref` is older. OPTICAL: a microscope's light path, every element (alternatives included), the edges light can take and the groups of which one is engaged (`graph`). MR, CT, EM, RIG: a scanner's, electron microscope's or rig's components, their wiring and groups (`deviceGraph`). The content is immutable, the name is a label; a state of its modality names it by `ref` and says how it was set",
)
class Instrument(OrgScoped):
    """An instrument, stored once by content."""

    id: auto
    ref: str = kante.django_field(
        description="`sha256:` of its canonical JSON: the same hardware always gets the same ref"
    )
    modality: enums.InstrumentModality = kante.django_field(
        description="What sort of machine it is, by its parts: OTHER when it is several at once, or none"
    )
    name: str | None = kante.django_field(
        description="What the facility calls it (`updateInstrument`). Not part of its content"
    )
    created_at: datetime.datetime = kante.django_field(
        description="When it was first stored"
    )

    setup: Optional["Setup"] = kante.django_field(
        description="The setup it is a revision of, if grouped. Not part of its content"
    )

    @kante.django_field(
        description="When its datasets were first acquired: where it starts as a revision. Null when none says"
    )
    def first_used(
        self, root: models.Instrument, info: Info
    ) -> datetime.datetime | None:
        return instrument_logic.in_use(root)[0]

    @kante.django_field(
        description="When its datasets were last acquired. Null when none says"
    )
    def last_used(
        self, root: models.Instrument, info: Info
    ) -> datetime.datetime | None:
        return instrument_logic.in_use(root)[1]

    @kante.django_field(
        description="Its parts: what a `recording` sets and reads. Empty for one that states name",
        graphql_type=list[InstrumentElement],
    )
    def elements(self, root: models.Instrument, info: Info) -> list[InstrumentElement]:
        if not is_stored(root.graph):
            return []
        return instrument_elements(light_path_logic.read_instrument(root))

    @kante.django_field(
        description="What goes between its parts: light, electrons, X-rays, radio waves, fields and wires. Empty for one that states name",
        graphql_type=list[InstrumentEdge],
    )
    def edges(self, root: models.Instrument, info: Info) -> list[InstrumentEdge]:
        if not is_stored(root.graph):
            return []
        return instrument_edges(light_path_logic.read_instrument(root))

    @kante.django_field(
        description="Which machine it is as a whole, as far as a file said",
        graphql_type=list[path_types.PartIdentifier],
    )
    def identifiers(
        self, root: models.Instrument, info: Info
    ) -> list[path_types.PartIdentifier]:
        if not is_stored(root.graph):
            return []
        return light_path_logic.read_instrument(root).identifiers  # pyright: ignore[reportReturnType]

    @kante.django_field(
        description="(OPTICAL, named by states) Its light path: elements, edges and groups. Empty for any other",
        graphql_type=LightpathGraph,
    )
    def graph(self, root: models.Instrument, info: Info) -> LightpathGraphModel:
        optical = root.modality == enums.InstrumentModality.OPTICAL.value
        if not optical or is_stored(root.graph):
            return LightpathGraphModel()
        if light_path_logic.is_path(root):
            return light_path_logic.graph_of(root)
        return LightpathGraphModel(**root.graph)

    @kante.django_field(
        description="What the light goes through; how it was set is each state's or recording's. Null when no light does, or it was stored as a `graph`",
        graphql_type=LightPath | None,
    )
    def light_path(self, root: models.Instrument, info: Info) -> LightPath | None:
        path = light_path_logic.read_path(root)
        return None if path is None else path_types.light_path(path)

    @kante.django_field(
        description="(MR, CT, EM, RIG, named by states) Its components, connections and groups. Null for any other",
        graphql_type=DeviceGraph | None,
    )
    def device_graph(
        self, root: models.Instrument, info: Info
    ) -> DeviceGraphModel | None:
        optical = root.modality == enums.InstrumentModality.OPTICAL.value
        if optical or is_stored(root.graph):
            return None
        return DeviceGraphModel(**root.graph)

    @kante.django_field(
        description="(MR) Its typed parts: scanner, magnet, gradients, coils. Null when it was stored in free-form parts, which `deviceGraph` holds",
        graphql_type=MrHardware | None,
    )
    def mr_hardware(
        self, root: models.Instrument, info: Info
    ) -> MrHardwareModel | None:
        ours = root.modality == enums.InstrumentModality.MR.value
        if not ours or is_stored(root.graph):
            return None
        graph = device_graph(root.graph)
        return graph if isinstance(graph, MrHardwareModel) else None

    @kante.django_field(
        description="(EM) Its typed parts: source, lenses, apertures, energy filter, detectors, stage. Null when it was stored in free-form parts, which `deviceGraph` holds",
        graphql_type=EmHardware | None,
    )
    def em_hardware(
        self, root: models.Instrument, info: Info
    ) -> EmHardwareModel | None:
        ours = root.modality == enums.InstrumentModality.EM.value
        if not ours or is_stored(root.graph):
            return None
        graph = em_device_graph(root.graph)
        return graph if isinstance(graph, EmHardwareModel) else None

    @kante.django_field(
        description="The array datasets recorded with it, or with a state at one of their anchors that names it. Newest first",
        graphql_type=list[ArrayDataset],
    )
    def datasets(
        self,
        root: models.Instrument,
        info: Info,
        pagination: OffsetPaginationInput | None = None,
    ) -> list[models.ArrayDataset]:
        datasets = (
            for_org(models.ArrayDataset, info)
            .filter(id__in=instrument_logic.acquired_dataset_ids(root))
            .order_by("-created_at", "-id")
        )
        if pagination is not None:
            offset = pagination.offset or 0
            datasets = (
                datasets[offset:]
                if pagination.limit is None or pagination.limit < 0
                else datasets[offset : offset + pagination.limit]
            )
        return list(datasets)

    @kante.django_field(description="How many datasets `datasets` lists")
    def dataset_count(self, root: models.Instrument, info: Info) -> int:
        return (
            for_org(models.ArrayDataset, info)
            .filter(id__in=instrument_logic.acquired_dataset_ids(root))
            .count()
        )

    @kante.django_field(
        description="The parts its elements are keyed as (`partKey`), as stored: a merged one is still itself here, `standsFor` says what it joined"
    )
    def parts(self, info: Info) -> list["Part"]:
        return list(self.parts.order_by("kind", "key"))

    @kante.django_field(
        description="The uploaded models the elements name as `asset`, one per ref. A ref nothing matches yet is absent",
        graphql_type=list[KulisseStore],
    )
    def assets(
        self, root: models.Instrument, info: Info
    ) -> list[datalayer_models.KulisseStore]:
        if light_path_logic.is_path(root) or is_stored(root.graph):
            parts = light_path_logic.parts_of(root).values()
            refs = {light_path_logic.standing(part).asset for part in parts} - {None}
        else:
            refs = {e.get("asset") for e in root.graph.get("elements", [])} - {None}
        if not refs:
            return []
        stores = for_org(datalayer_models.KulisseStore, info)
        return list(
            stores.filter(ref__in=refs, populated=True)
            .order_by("ref", "-id")
            .distinct("ref")
        )


@kante.django_type(
    models.Part,
    filters=filters.PartFilter,
    ordering=order.PartOrder,
    pagination=True,
    description="What one piece of hardware is -- a lens type, one detector, a laser, a microscope stand -- by the key the app that saw it gave it. The same `app`, `scope` and `key` in any instrument is the same part. It holds what is true wherever it is used; where it sat and how it was set is a light path's. Parts found to be one are merged, keys and instruments untouched",
)
class Part(OrgScoped):
    """One piece of hardware, by its key."""

    id: auto
    key: str = kante.django_field(
        description="Its identity, namespaced by who issued the identifier"
    )
    kind: str = kante.django_field(
        description="The element kind it is, e.g. OBJECTIVE; BODY or SCHEMATIC for a whole microscope"
    )
    app: str = kante.django_field(
        description="The app that keys and describes it. Empty for one keyed before apps were recorded"
    )
    release: str | None = kante.django_field(
        description="The newest release of its app that described it"
    )
    pinned: list[str] = kante.django_field(
        description="The fields a person entered (`updatePart`), e.g. 'nominal.magnification': its app no longer writes them"
    )
    asset: str | None = kante.django_field(
        description="What it looks like: an uploaded model's ref (`sha256:<hex>`)"
    )
    view: str | None = kante.django_field(
        description="A display-only blok (BSX) that draws it, given its element"
    )
    files: list[Annotated["File", strawberry.lazy("core.types.folder")]] = (
        kante.django_field(description="Its drawings, STEP files and datasheets")
    )
    provenance_entries: list[ProvenanceEntry] = kante.django_field(
        description="Who said what of it, and when"
    )
    label: str = kante.django_field(
        description="The label of the element it was first seen as"
    )
    manufacturer: str | None = kante.django_field(description="As first seen")
    model: str | None = kante.django_field(description="As first seen")
    serial_number: str | None = kante.django_field(description="As first seen")
    created_at: datetime.datetime = kante.django_field(
        description="When it was first seen"
    )
    alias: Optional["Part"] = kante.django_field(
        description="The part it was merged into; null when it stands for itself"
    )

    @kante.django_field(
        description="How much its key names. Null for one keyed before scopes were recorded"
    )
    def scope(self, info: Info) -> PartScope | None:
        return PartScope(self.scope) if self.scope else None

    @kante.django_field(
        description="What it is sold as. Null when nobody said, or its kind has no such values",
        graphql_type=Nominal | None,
    )
    def nominal(self, root: models.Part, info: Info) -> Nominal | None:
        member = NOMINAL_BY_PART_KIND.get(root.kind)
        if member is None or not root.nominal:
            return None
        return path_types.nominal(member.model_validate(root.nominal))

    @kante.django_field(
        description="What a simulation needs: its surfaces and curves. Null when nobody said",
        graphql_type=PartOptics | None,
    )
    def optics(self, root: models.Part, info: Info) -> PartOptics | None:
        if not root.optics:
            return None
        return path_types.optics(OpticsModel.model_validate(root.optics))

    @kante.django_field(
        description="The model's frame in the part's", graphql_type=Pose3D | None
    )
    def asset_pose(self, root: models.Part, info: Info) -> Pose3DModel | None:
        return Pose3DModel(**root.asset_pose) if root.asset_pose else None

    @kante.django_field(description="The parts merged into this one")
    def aliases(self, info: Info) -> list["Part"]:
        return list(self.aliases.order_by("key"))

    @kante.django_field(
        description="The part it stands for: the one it was merged into, else itself",
        graphql_type="Part",
    )
    def stands_for(self, root: models.Part, info: Info) -> models.Part:
        return instrument_logic.standing_for(root)

    @kante.django_field(
        description="The instruments with it, or with a part merged into it. Newest first",
        graphql_type=list[Instrument],
    )
    def instruments(self, root: models.Part, info: Info) -> list[models.Instrument]:
        return list(
            instrument_logic.part_instruments(root).order_by("-created_at", "-id")
        )

    @kante.django_field(
        description="The array datasets acquired on an instrument with it. Newest first",
        graphql_type=list[ArrayDataset],
    )
    def datasets(
        self,
        root: models.Part,
        info: Info,
        pagination: OffsetPaginationInput | None = None,
    ) -> list[models.ArrayDataset]:
        datasets = (
            for_org(models.ArrayDataset, info)
            .filter(id__in=instrument_logic.part_dataset_ids(root))
            .order_by("-created_at", "-id")
        )
        if pagination is not None:
            offset = pagination.offset or 0
            datasets = (
                datasets[offset:]
                if pagination.limit is None or pagination.limit < 0
                else datasets[offset : offset + pagination.limit]
            )
        return list(datasets)

    @kante.django_field(description="How many datasets `datasets` lists")
    def dataset_count(self, root: models.Part, info: Info) -> int:
        return (
            for_org(models.ArrayDataset, info)
            .filter(id__in=instrument_logic.part_dataset_ids(root))
            .count()
        )


@strawberry.type(
    description="Hours a setup is open on one weekday, on its own wall clock"
)
class SetupOpening:
    weekday: int = strawberry.field(description="0 (Monday) to 6 (Sunday)")
    opens: str = strawberry.field(description="'HH:MM'")
    closes: str = strawberry.field(description="'HH:MM'; '00:00' is midnight")


@strawberry.type(
    description="When a setup can be booked: weekly hours in its time zone"
)
class SetupHours:
    timezone: str = strawberry.field(description="The IANA zone its hours are read in")
    weekly: list[SetupOpening] = strawberry.field(
        description="Its openings, by weekday; a day with none is closed"
    )


@kante.django_type(
    models.SetupBlock,
    description="A time a setup cannot be booked: maintenance, a service visit, another facility's booking",
)
class SetupBlock(OrgScoped):
    id: auto
    start: datetime.datetime
    end: datetime.datetime
    reason: str | None
    created_at: datetime.datetime


@kante.django_type(
    models.SetupPart,
    description="A part of a setup, for a time: a dataset taken with it then was taken on the setup",
)
class SetupPart:
    id: auto
    part: Part = kante.django_field(description="The part")
    since: datetime.datetime | None = kante.django_field(
        description="From when. Null: always"
    )
    until: datetime.datetime | None = kante.django_field(
        description="Up to when. Null: still there"
    )


@kante.django_type(
    models.Setup,
    filters=filters.SetupFilter,
    ordering=order.SetupOrder,
    pagination=True,
    description="One physical setup, by the `parts` it has or had (`setSetupParts`), and by instruments grouped in it by hand (`revisions`). A label over content: no instrument's ref changes",
)
class Setup(OrgScoped):
    """Instruments that are revisions of one physical setup."""

    id: auto
    name: str = kante.django_field(description="What the facility calls it")
    category: str | None = kante.django_field(
        description="What kind of machine it is: 'vibratome', 'confocal'"
    )
    description: str | None = kante.django_field(description="Free text about it")
    thing: strawberry.ID | None = kante.django_field(
        description="The rekuest agent (kind THING) it is: what books, places and carries it (@rekuest/agent)"
    )
    created_at: datetime.datetime = kante.django_field(description="When it was made")

    @kante.django_field(description="When it can be booked. Null: always")
    def hours(self, root: models.Setup, info: Info) -> SetupHours | None:
        row = models.SetupHours.objects.filter(setup=root).first()
        if row is None:
            return None
        return SetupHours(
            timezone=row.timezone, weekly=[SetupOpening(**o) for o in row.weekly]
        )

    @kante.django_field(
        description="Its blocks ending after `after` (now, left out), soonest first",
        graphql_type=list[SetupBlock],
    )
    def blocks(
        self, root: models.Setup, info: Info, after: datetime.datetime | None = None
    ) -> list[models.SetupBlock]:
        return list(root.blocks.filter(end__gt=after or timezone.now()))  # pyright: ignore[reportAttributeAccessIssue]

    @kante.django_field(
        description="Its instruments, oldest revision first: by when their datasets were first acquired, else by when they were stored",
        graphql_type=list[Instrument],
    )
    def revisions(self, root: models.Setup, info: Info) -> list[models.Instrument]:
        return instrument_logic.revisions(root)

    @kante.django_field(
        description="Its own frames (its stage, its bore): they hold whatever was mounted",
        graphql_type=list[CoordinateSystem],
    )
    def frames(self, root: models.Setup, info: Info) -> list[models.CoordinateSystem]:
        return list(
            models.CoordinateSystem.objects.filter(setup_frame__setup=root).order_by(
                "pk"
            )
        )

    @kante.django_field(
        description="The array datasets acquired on any of its revisions, or with any of its parts while it was there. Newest first",
        graphql_type=list[ArrayDataset],
    )
    def datasets(
        self,
        root: models.Setup,
        info: Info,
        pagination: OffsetPaginationInput | None = None,
    ) -> list[models.ArrayDataset]:
        datasets = (
            for_org(models.ArrayDataset, info)
            .filter(instrument_logic.setup_datasets(root))
            .order_by("-created_at", "-id")
        )
        if pagination is not None:
            offset = pagination.offset or 0
            datasets = (
                datasets[offset:]
                if pagination.limit is None or pagination.limit < 0
                else datasets[offset : offset + pagination.limit]
            )
        return list(datasets)

    @kante.django_field(description="How many datasets `datasets` lists")
    def dataset_count(self, root: models.Setup, info: Info) -> int:
        return (
            for_org(models.ArrayDataset, info)
            .filter(instrument_logic.setup_datasets(root))
            .count()
        )

    @kante.django_field(
        description="Its parts, each with the time it was there",
        graphql_type=list[SetupPart],
    )
    def parts(self, root: models.Setup, info: Info) -> list[models.SetupPart]:
        return light_path_logic.setup_parts(root)

    @kante.django_field(
        description="The array datasets taken with one of its parts that do not say when, so they may be from before or after it was there. Not in `datasets`. Newest first",
        graphql_type=list[ArrayDataset],
    )
    def undated_datasets(
        self, root: models.Setup, info: Info
    ) -> list[models.ArrayDataset]:
        return list(
            for_org(models.ArrayDataset, info)
            .filter(instrument_logic.undated_datasets(root))
            .order_by("-created_at", "-id")
        )


@kante.django_type(
    models.AcquisitionWindow,
    pagination=True,
    description="The time truth: when the data at a coordinate anchor's coordinates was acquired, from the first of it to the last",
)
class AcquisitionWindow:
    """When the data at a coordinate anchor's coordinates was acquired."""

    id: auto
    start: datetime.datetime = kante.django_field(
        description="When the first of the data at these coordinates was acquired"
    )
    end: datetime.datetime = kante.django_field(
        description="When the last of it was acquired. Equal to start for one instant"
    )


@kante.django_type(
    models.DerivationConflict,
    description="Anchors of a dataset that cannot all be true, found deriving one of its columns: an anchor contradicting one it holds over. The column is left null",
)
class DerivationConflict:
    """Anchors of a dataset that cannot all be true."""

    id: auto
    field: str = kante.django_field(
        description="The derived field the conflict left null, e.g. 'acquisition_start'"
    )
    reason: str = kante.django_field(
        description="What the anchors say that cannot all be true"
    )

    @kante.django_field(description="The IDs of the anchors that contradict each other")
    def anchors(self, info: Info) -> list[strawberry.ID]:
        return [strawberry.ID(str(anchor)) for anchor in self.anchors]


@kante.django_type(
    models.ChannelLabel,
    pagination=True,
    description="The channel truth: a human-readable label for a channel, pinned to a coordinate anchor",
)
class ChannelLabel:
    """The channel truth: a human-readable label for a channel, pinned to a coordinate anchor"""

    id: auto
    label: str


@kante.django_type(
    models.ValueMeaning,
    pagination=True,
    description="What the values at an anchor's coordinates are of, and in which unit",
)
class ValueMeaning:
    """What the values at an anchor's coordinates are of."""

    id: auto
    quantity: enums.ValueQuantity = kante.django_field(description="What they are of")
    unit: str | None = kante.django_field(
        description="Their unit, as the source spells it, e.g. 'cm/s' or 'HU'. Null: they have none, or nobody said"
    )


@kante.django_type(
    models.Segmentation,
    pagination=True,
    description="The values at an anchor's coordinates are a segmentation, and of which kind",
)
class Segmentation:
    """The values at an anchor's coordinates are a segmentation."""

    id: auto
    kind: enums.SegmentationKind


@kante.django_type(
    models.DefaultDisplay,
    pagination=True,
    description="How the values at an anchor's coordinates are drawn unless a layer says otherwise: what a new intensity layer over them takes for what it leaves unset, and what data derived from them inherits (the colour through any but a CATEGORIZED derivation, the window only through IDENTICAL ones)",
)
class DefaultDisplay:
    """How the values at an anchor's coordinates are drawn by default."""

    id: auto
    colormap: enums.ColorMap | None = kante.django_field(
        description="The colormap; 'intensity' beside a tint"
    )
    color: list[int] | None = kante.django_field(
        description="A solid RGBA tint, four components 0..255"
    )
    clim_min: float | None = kante.django_field(description="Lower contrast limit")
    clim_max: float | None = kante.django_field(description="Upper contrast limit")
    gamma: float | None = kante.django_field(description="Gamma correction")
    rgb: list[int] | None = kante.django_field(
        description="(dataset-wide anchor) The channel positions drawn as red, green and blue of one picture"
    )
    white_balance: list[float] | None = kante.django_field(
        description="(with `rgb`) Per-component gains, red, green, blue"
    )
    creator: User | None = kante.django_field(
        description="Who set it; null when ingest recorded it"
    )


@kante.django_type(
    models.PositionLabel,
    pagination=True,
    description="What a person calls the data at a coordinate anchor's positions, e.g. 'GFP'. Beside the channel label ingest recorded, and read before it: it is how a lens pinning those positions is named",
)
class PositionLabel:
    """What a person calls the data at a coordinate anchor's positions."""

    id: auto
    label: str = kante.django_field(description="The name")
    creator: User | None = kante.django_field(description="Who gave the name")
    created_at: datetime.datetime = kante.django_field(
        description="When the name was last given"
    )


@kante.django_type(
    models.PhasorHistogram,
    pagination=True,
    description="The distribution of a phasor pinned to a coordinate anchor: a 2D (g, s) density plus the summed profile it was computed from. What ValueHistogram is to an intensity channel -- it lets a client pick a sane value range for a phasor overlay without reading the cube",
)
class PhasorHistogram:
    """The distribution of a phasor pinned to a coordinate anchor."""

    id: auto
    axis: str
    harmonic: int
    bins: int
    g_min: float
    g_max: float
    s_min: float
    s_max: float
    total: int | None
    calibrated: bool

    @kante.django_field(
        description="The flattened bins x bins (g, s) density, row-major with s outermost"
    )
    def counts(self, info: Info) -> list[float]:
        return self.counts

    @kante.django_field(
        description="The summed profile along the phasor axis (a decay for a MICROTIME axis, a spectrum for a SPECTRUM one), one value per bin"
    )
    def profile(self, info: Info) -> list[float]:
        return self.profile


@kante.django_type(
    models.PhasorCalibration,
    pagination=True,
    description="The instrument-response correction taking a raw phasor to a calibrated one, pinned to a coordinate anchor. An acquisition fact, not a display choice: two layers over one dataset cannot coherently disagree about it. Its absence means the phasor is uncalibrated, which still renders",
)
class PhasorCalibration:
    """The instrument-response correction taking a raw phasor to a calibrated one."""

    id: auto
    axis: str
    harmonic: int
    phase_offset: float | None
    modulation_factor: float | None
    reference: str | None


@kante.django_type(
    models.CoordinateAnchor,
    filters=filters.CoordinateAnchorFilter,
    pagination=True,
    description=(
        "Describes the values at specific coordinates of an array, table or sparse dataset: what they are called, what they are of, whether they are a segmentation, how they are distributed. "
        "How they came to be is said by the dataset's `recording`; the microscope and scanner states and the metadata of older data still hang here. Exactly one of `dataset`, `table` and `sparse` is set"
    ),
)
class CoordinateAnchor:
    """The axis-agnostic hub that pins metadata spokes to specific coordinates of an array, table or sparse dataset."""

    id: auto
    dataset: ArrayDataset | None = kante.django_field(
        description="The array dataset this anchor pins into, or null otherwise"
    )
    table: (
        Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")] | None
    ) = kante.django_field(
        description="The table dataset this anchor pins into, or null otherwise"
    )
    sparse: (
        Annotated["SparseDataset", strawberry.lazy("core.types.sparse_dataset")] | None
    ) = kante.django_field(
        description="The sparse dataset this anchor pins into, or null otherwise"
    )
    # The reverse accessor from OptikitState.anchor is `microscope`, not `optikit_state`.
    microscope: OptikitState | None = kante.django_field(
        description="The microscope state recorded at this coordinate"
    )
    rig: RigState | None = kante.django_field(
        description="The electrophysiology rig state recorded at this coordinate"
    )
    mr: MrState | None = kante.django_field(
        description="The MRI scanner state recorded at this coordinate"
    )
    ct: CtState | None = kante.django_field(
        description="The CT scanner state recorded at this coordinate"
    )
    em: EmState | None = kante.django_field(
        description="The electron microscope state recorded at this coordinate"
    )
    value_histogram: ValueHistogram | None
    channel_label: ChannelLabel | None = kante.django_field(
        description="The channel label ingest recorded at this coordinate"
    )
    meaning: ValueMeaning | None = kante.django_field(
        description="What the values at this coordinate are of. Null: nobody said, or simply how much signal there was"
    )
    segmentation: Segmentation | None = kante.django_field(
        description="Whether the values at this coordinate are a segmentation, and which kind"
    )
    default_display: DefaultDisplay | None = kante.django_field(
        description="How the values at this coordinate are drawn unless a layer says otherwise (`setDefaultDisplay`)"
    )
    position_label: PositionLabel | None = kante.django_field(
        description="What a person calls the data at this coordinate (`setPositionLabel`): read before `channelLabel` when a lens is named"
    )
    acquisition_window: AcquisitionWindow | None = kante.django_field(
        description="When the data at these coordinates was acquired"
    )
    # Declared below this type, hence the forward reference.
    ome_metadata: Optional["OmeMetadata"] = kante.django_field(
        description="The OME image metadata recorded at this coordinate",
        deprecation_reason="Read `acquisitionMetadata` for what the source said, and `microscope` for the microscope",
    )
    acquisition_metadata: Optional["AcquisitionMetadata"] = kante.django_field(
        description="What the source format said at this coordinate (a DICOM header, a BIDS sidecar, an ABF header), as it said it"
    )
    # Lists, not single spokes: one anchor may carry a phasor at several harmonics, and over
    # several axes -- neither of which the anchor's coordinates can pin.
    phasor_histograms: list[PhasorHistogram]
    phasor_calibrations: list[PhasorCalibration]
    column_summaries: list[
        Annotated["ColumnSummary", strawberry.lazy("core.types.table_dataset")]
    ] = kante.django_field(
        description="(table) What clients computed over the table's columns at this coordinate: one summary per column summarised"
    )

    @kante.django_field(
        description=(
            "The coordinates this anchor is pinned to, e.g. {'c': 0, 't': 5}. For an array dataset these are level-0 pixel indices, i.e. coordinates of its INTRINSIC system; for a "
            "table dataset they are values of its coordinate columns, keyed by column name; for a sparse dataset they are positions along its enumerated axes. An anchor that omits an axis is global along it"
        )
    )
    def coordinates(self, info: Info) -> scalars.Any:
        """The coordinates this anchor is pinned to."""
        return self.coordinates

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.CoordinateAnchor], info: Info, **kwargs: object
    ) -> QuerySet[models.CoordinateAnchor]:
        """Scope the list to the request's organization, through the anchor's own denormalised column."""
        return build_prescoped_queryset(info, queryset)


@kante.django_type(
    models.OmeMetadata,
    pagination=True,
    description="The image truth: OME image metadata pinned to a coordinate anchor",
)
class OmeMetadata:
    """The image truth: OME image metadata pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(description="The OME image metadata")
    def metadata(self, info: Info) -> scalars.Any:
        """The OME image metadata."""
        return self.metadata


@kante.django_type(
    models.AcquisitionMetadata,
    pagination=True,
    description="The file truth: what the source format said, pinned to a coordinate anchor and kept as it said it",
)
class AcquisitionMetadata:
    """The file truth: acquisition metadata pinned to a coordinate anchor"""

    id: auto

    @kante.django_field(description="The acquisition metadata, as a JSON object")
    def metadata(self, info: Info) -> scalars.Any:
        """The acquisition metadata."""
        return self.metadata

    format: str | None = kante.django_field(
        description="The format it was read from, e.g. 'leica-lif'"
    )
    app: str | None = kante.django_field(description="The app that read it")
    release: str | None = kante.django_field(description="That app's release")


@kante.django_type(
    models.Scene,
    filters=filters.SceneFilter,
    pagination=True,
    ordering=order.SceneOrder,
    description=(
        "A composition that shows **where**: every screen axis is an axis of its world -- a place, with a time or space axis -- and each layer is placed there by the "
        "graph's edges, so refining a registration moves what is drawn. Values are drawn as appearance: an image's intensity as colour, a table's `area` as the colour "
        "or size of its points. The counterpart of a chart, which shows *how much*: there values are drawn as position. The same table lens may be drawn both ways -- "
        "nuclei at their `(y, x)` on the image here, at `(area, volume)` in a VALUES chart. If rotating the view makes sense, it is a scene. The scene carries no units "
        "of its own -- they are per-axis, on the axes of its world system"
    ),
)
class Scene(OrgScoped, Visualization):
    """A composition of layers over a shared world coordinate system."""

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    creator: User | None = kante.django_field(description="The user who made it")
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    id: auto
    name: auto
    created_at: datetime.datetime | None = kante.django_field(
        description="When this scene was created. Null for a scene made before the time was kept whose history records none"
    )
    layers: list["Layer"] = kante.django_field(
        filters=filters.LayerFilter,
        ordering=order.LayerOrder,
        pagination=True,
        description="The layers placed in this scene (a heterogeneous list of layer kinds)",
    )
    snapshots: list["SceneSnapshot"] = kante.django_field(
        filters=filters.SceneSnapshotFilter,
        ordering=order.SceneSnapshotOrder,
        pagination=True,
        description="The pre-rendered pictures of this composition, for previewing it without compositing the layers",
    )
    animations: list["Animation"] = kante.django_field(
        filters=filters.AnimationFilter,
        ordering=order.AnimationOrder,
        pagination=True,
        description="The named camera tours through this composition",
    )
    preferred_view: enums.PreferredView = kante.django_field(
        description="How a viewer should open this scene: flat, volumetric, or its own choice. A preference, not a constraint -- nothing server-side reads it, and a viewer that cannot render volumes is not wrong to show the slice view"
    )
    background_color: list[float] | None = kante.django_field(
        description="The viewer background, as RGBA. Null lets the viewer use its own"
    )

    @kante.django_field(
        description=(
            "The lenses that nominate this scene as the one to open for them, and take their thumbnail from it -- a container's whole lens where the container was nominated for. Several "
            "may: a scene staging a plate is a reasonable landing place for every well in it. Not the lenses this scene *shows* -- for that, ask each lens' `scenes`, which the "
            "coordinate graph derives"
        )
    )
    def default_for(self, info: Info) -> list["Lens"]:
        """The lenses nominating this scene."""
        return list(self.default_for_lenses.all())

    @kante.django_field(
        description="The most recent picture of this composition -- the tile to put on the scene. Null until something snapshots it"
    )
    def latest_snapshot(self, info: Info) -> Optional["SceneSnapshot"]:
        """The newest picture of this scene."""
        by_scene = _latest_snapshot_map(info)
        if by_scene is None:
            return self.snapshots.order_by("-created_at", "-pk").first()
        return by_scene.get(self.pk)

    world_coordinate_system: CoordinateSystem = kante.django_field(
        field_name="world",
        description="The shared space this scene composes its layers over. Never owned by the scene: many scenes can share it, it outlives each of them, and deleting a scene never deletes it",
    )
    # There is deliberately no `coordinateSystems` and no `annotations` here. Both used to
    # answer from the scene's reachable-system set, and that set is a property of the world
    # -- every scene over one world had the same answer, which is the same argument that
    # moved `registrations` off this type. They now hang off the space, as `placedSystems`
    # and `annotations`: ask `worldCoordinateSystem { ... }`.

    @kante.django_field(
        description="The annotation collection minted for this scene as its default drawing surface, or null before the first annotation is drawn on it. Bookkeeping, not placement: what places the collection is its registration edge into this scene's world"
    )
    def annotation_collection(self, info: Info) -> Optional["AnnotationCollection"]:
        """The scene's minted drawing surface, if any."""
        return getattr(self, "annotation_collection", None)


@kante.pydantic_type(
    base_models.SliceModel,
    description="A slice along a named axis, with optional start, stop and step",
)
class Slice:
    """A slice along a named axis, with optional start, stop and step"""

    axis: str
    start: int | None
    stop: int | None
    step: int | None


@kante.pydantic_type(
    base_models.WindowModel,
    description="A value window along a named axis of a container that is not an array: the positions kept, by value, with an open side as null",
)
class Window:
    axis: str
    min: float | None
    max: float | None


_WINDOW_FILTERS_DESCRIPTION = (
    "The lens' windows as row filters, always applied: a row is drawn when every one keeps it (`min <= column <= max`, an omitted side open), on top of whatever `filterBys` are active. "
    "The selection the layer draws, derived from the lens and never stored; empty for a whole lens"
)
_CLIP_DESCRIPTION = "The lens' windows as a clip box in the collection's own space: geometry outside it is not drawn. The selection the layer draws, derived from the lens; empty for a whole lens"

_LENS_SYSTEM_DESCRIPTION = (
    "The coordinate system the lens' selection is expressed in. A sliced array lens owns one (the space its slices cut out, with the derived edge recording the shift); "
    "every other lens selects within its container's own space and resolves to it"
)


@kante.django_interface(
    models.Lens,
    description=(
        "A selection over a container that lives in a coordinate system: one row per (container, selection), so the same selection asked for twice is the same id. "
        "An ArrayLens selects over an array dataset by index slices and, when sliced, owns the crop's space and the edge back into the dataset's grid; every other kind "
        "selects over its container by value windows in the container's own axes and lives in the container's space. Every container has its whole lens from creation."
    ),
)
class Lens:
    """A selection over a container. The concrete kind says what the container is and how it is selected over."""

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )

    id: auto
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.Lens], info: Info, **kwargs: object
    ) -> QuerySet[models.Lens]:
        """Scope the heterogeneous list to the request's organization, and load each row's container chain in a batch."""
        scoped = build_prescoped_queryset(info, queryset)
        return scoped.with_sources() if hasattr(scoped, "with_sources") else scoped

    @kante.django_field(
        description="What this lens selects over: an array by slices, or a table, a sparse dataset, a mesh, a network or an annotation collection by windows"
    )
    def kind(self, info: Info) -> enums.LensKind:
        """The container kind, from the row's own kind column."""
        return enums.LensKind(self.kind)

    @kante.django_field(
        select_related=["coordinate_system"], description=_LENS_SYSTEM_DESCRIPTION
    )
    def coordinate_system(self, info: Info) -> CoordinateSystem:
        """The system the lens' selection is expressed in: its own, or its container's."""
        return self.coordinate_system

    name: str | None = kante.django_field(
        description=(
            "What this selection is called, or null when nothing names it: the labels at the positions it pins (a person's `setPositionLabel` over a LABEL fact over an anchor's channel label) "
            "and the name of the annotation it was cut to, e.g. 'GFP · nucleus 3'. Derived and kept by the server, never set: naming channel 1 names every lens through channel 1. "
            "No part of the lens' identity, which is its container and its selection. `nameAnchors` says where it comes from"
        )
    )
    label: str = kante.django_field(
        description=(
            "What to call this lens in a list on one line, never empty: its `title`, its `origin` when the title is not already it, and its `detail` (`GFP · cells.zarr · y[0:32]`); "
            "a whole lens is called by its container. The title comes first because a row is cut at its end. A reader that lays the parts out itself asks for them instead"
        )
    )
    title: str = kante.django_field(
        description=(
            "What a layer drawing this lens is called, never empty: its `name` when something names it, else its container's name. The short half of `label`: what a picker's row "
            "says under a heading that already names the container (`origin`)"
        )
    )
    origin: str = kante.django_field(
        description="The name of the container this lens selects over, never empty: what `title` falls back to, and what a picker groups a container's lenses under"
    )
    detail: str = kante.django_field(
        description=(
            "What this lens selects that its name does not already say, or empty: `y[0:32]` for a crop of the channel named 'GFP', nothing for that channel itself. An axis held to "
            "one position at an anchor whose label is in `name` is left out; an unnamed lens keeps its whole selection (`c[1:2], y[0:32]`), a whole lens has none"
        )
    )

    @kante.django_field(
        description=(
            "The coordinate anchors whose labels make up `name`, in the order they appear in it: those of the container whose every pinned axis this lens holds to the same position, "
            "the most specific only. Each carries the person's `positionLabel` and the recorded `channelLabel`; the first that says something is the one used. Empty for a lens no "
            "position names or a LABEL fact does, and for a kind whose container carries no anchors"
        )
    )
    def name_anchors(self, info: Info) -> list["CoordinateAnchor"]:
        """The anchors naming this lens."""
        from core.logic import coords as coords_logic
        from core.logic import lens_names as lens_names_logic

        real = self._real()
        pinned = coords_logic.pins(real.selection)
        if not pinned or type(real) not in lens_names_logic.ANCHOR_FIELD:
            return []
        named = lens_names_logic.holding_anchors(
            pinned, lens_names_logic.labelled_anchors(real.container)
        )
        return named  # pyright: ignore[reportReturnType]

    created_at: datetime.datetime = kante.django_field(
        description="When this selection was first asked for; a whole lens, when its container was made"
    )
    creator: User | None = kante.django_field(
        description="Who made this selection: the first to ask for it. The container's creator for a whole lens, which exists from the container's creation. Asking for a selection that exists hands back the row and changes nothing"
    )
    created_through: Task | None = kante.django_field(
        description="The task this selection was made under, if any"
    )
    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )

    @kante.django_field(
        description=(
            "The scene to open for this lens: its own nomination (`setLensDefaultScene`, or `createSceneFromLens`), falling back to its container's whole lens' while it has none. A "
            "container's nomination is its whole lens', so a whole lens answers for the container. A nomination, not a derivation"
        ),
    )
    def default_scene(self, info: Info) -> Optional["Scene"]:
        """The scene this lens nominates: its own when it selects something and has one, otherwise its container's."""
        scene_id = self.nominated_scene_id
        return (
            models.Scene.objects.filter(pk=scene_id).first()
            if scene_id is not None
            else None
        )

    @kante.django_field(
        description="The coordinate anchors inside this selection: an anchor global along an axis, or pinned inside the lens' range on it. Empty for a container kind that carries no anchors (meshes, networks, annotation collections)"
    )
    def active_anchors(
        self,
        info: Info,
        within: Annotated[
            list[WindowInput] | None,
            strawberry.argument(
                description=(
                    "Narrow further to the anchors inside every one of these windows, in the container's own anchor coordinates (an array's indices, a table's values): "
                    "a time window, one channel (`min == max`). An anchor that says nothing about an axis is inside any window on it"
                )
            ),
        ] = None,
        pagination: OffsetPaginationInput | None = None,
    ) -> list[CoordinateAnchor]:
        """The anchors the selection keeps, optionally narrowed and paged, oldest first."""
        anchors = self.active_anchors
        if within:
            anchors = models.anchors_in_windows(
                anchors,
                [
                    base_models.WindowModel(
                        axis=window.axis, min=window.min, max=window.max
                    )
                    for window in within
                ],
            )
        anchors = anchors.order_by("pk")
        if pagination is not None:
            offset = pagination.offset or 0
            anchors = (
                anchors[offset:]
                if pagination.limit is None or pagination.limit < 0
                else anchors[offset : offset + pagination.limit]
            )
        return list(anchors)

    @kante.django_field(
        description=(
            "The scenes this lens is rendered in: those with a layer drawing through it or through any selection within it, of any kind. Derived, never stored, exactly as "
            "`ArrayDataset.scenes` is. A layer over one channel of a crop draws the crop, and a layer over any crop draws the whole lens -- so a whole lens answers for the whole "
            "container and a window or a crop for what it contains; a scene showing a selection that reaches outside this one is that selection's to report"
        )
    )
    def scenes(self, info: Info) -> list["Scene"]:
        """The scenes with a layer over this lens or a selection within it, whatever its kind."""
        return list(
            models.Scene.objects.filter(
                layers__lens_id__in=coordinate_system_logic.lens_ids_within(self)
            ).distinct()
        )


@kante.django_type(
    models.ArrayLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over an array dataset by index slices: what an action that works on pixels is handed. Its shape and axes are derived from the dataset and the slices",
)
class ArrayLens(Lens, OrgScoped):
    """A selection over an array dataset. Its shape and axes are derived from the dataset and the slices."""

    id: auto
    dataset: ArrayDataset
    cropped: bool = kante.django_field(
        description="Whether the selection narrows a SPACE axis: a crop, not a channel or a frame of the whole field"
    )

    @kante.django_field(
        select_related=["dataset"],
        description=(
            "The default colour of each channel the lens keeps, RGBA, in channel order: a tint, or where a single-hue colormap ends; null for a channel without one "
            "(a gradient map, or no default display). The default display is the authority (its dataset's, else what it was derived from). With `scene`, a channel "
            "that scene draws takes the colour its layer gives it instead -- a view of the lens, never stored"
        ),
    )
    def display_colors(
        self,
        root: models.ArrayLens,
        info: Info,
        scene: strawberry.ID | None = None,
    ) -> list[scalars.RGBAColor | None]:
        if (
            scene is not None
            and scope_queryset(models.Scene.objects.all(), info)
            .filter(pk=scene)
            .exists()
        ):
            return scene_logic.scene_display_colors(info, int(scene), root)
        return list(root.display_colors or [])

    @kante.django_field(
        description=(
            "The default colour of the one channel this lens keeps (its default display's tint, or where its single-hue colormap ends), spelled as text for a swatch: "
            "`#rrggbb` by default. Null when the lens keeps several channels or its channel has none; `displayColors` holds the colours themselves, one per channel"
        ),
    )
    def display_color(
        self, info: Info, format: enums.ColorFormat = enums.ColorFormat.HEX
    ) -> str | None:
        colors = list(self.display_colors or [])
        if len(colors) != 1 or not colors[0]:
            return None
        return scene_logic.format_colour(colors[0], format)

    @kante.django_field(
        description="What this selection structurally is: its dataset's `spec` vocabulary, read over the shape its slices cut out. Materialized when the lens is made -- a lens and its dataset are immutable -- and what the `arraySpec` filter reads. An axis counts only when the lens keeps more than one position along it, so one plane of a [VOLUME, MULTICHANNEL] stack is [IMAGE, MULTICHANNEL], one channel of that is [IMAGE], and one row of an image is [PROFILE, TRACE]. The whole lens answers what its dataset does"
    )
    def spec(self, info: Info) -> list[enums.ArrayDatasetSpec]:
        """Every spec the lens' axes satisfy at the shape it selects."""
        return self.spec

    @kante.django_field(
        select_related=["dataset"],
        description=(
            "The most recent picture of this lens' `defaultScene` -- the tile to put on this lens. A lens that nominates a scene shows that one; a crop that nominates nothing shows its "
            "dataset's (its whole lens'), so a crop nobody has staged yet still has a picture. Null when neither nominates a scene"
        ),
    )
    def latest_snapshot(self, info: Info) -> Optional["SceneSnapshot"]:
        """The newest picture of the scene this lens nominates, falling back to its dataset's."""
        return _scene_snapshot(info, self.nominated_scene_id)

    @kante.django_field(
        description=(
            "Which of the lens' axes face screen x, y, z, time and intensity under the default convention (spatial axes by name when named x/y/z, else last is x). "
            "A suggestion for a bare lens, before anything places it: a viewer that has the lens' placement reads which axis faces which screen axis off that map and its own view, "
            "since the mapping is the view's, not the selection's"
        )
    )
    def suggested_render_axes(self, info: Info) -> "RenderAxes":
        """The default axis mapping a layer over this lens would carry."""
        return coords_logic.resolve_render_axes(self.axis_specs)

    @kante.django_field(
        select_related=["dataset"],
        description=(
            "The descriptors `createLens(input: {lens: <this>, annotation:})` would give the lens it returns, without making it: what a crop of this lens to the shape's box "
            "provides to an action's port (one plane of a stack is an IMAGE, a pinned channel counts one). Null when the shape has no box or misses this lens -- the cut would be refused"
        ),
    )
    def descriptors_under(self, info: Info, annotation: strawberry.ID) -> JSON | None:
        """The descriptors of this lens' crop to an annotation, computed over an unsaved lens."""
        shape = scope_queryset(
            models.Annotation.objects.select_related("collection"), info
        ).get(id=annotation)
        return coordinate_system_logic.cut_descriptors(self, shape)

    @kante.django_field(
        description="The lens' axis names, in array order. A selection never drops or reorders an axis"
    )
    def axis_names(self, info: Info) -> list[str]:
        """The lens' axis names."""
        return self.axis_names

    @kante.django_field(
        description=(
            "Every column a label layer over this lens can be coloured or filtered by, with the control each one's role admits -- the same set `createLabelLayer(render: {colorBys: ...})` accepts. "
            "The nested form of the `labelColorByOptions` root query, which is where the search, narrowing and paging live; this one hands back the whole list. It walks the coordinate graph once "
            "per lens, so read it on a lens, not across a page of them"
        )
    )
    def color_by_options(
        self, info: Info, max_join_depth: int = 1
    ) -> list[Annotated["ColorByOption", strawberry.lazy("core.types.column_options")]]:
        """The picker's candidates, built by the one function the write path validates against."""
        from core.queries.column_options import (
            label_color_by_options as resolve_options,
        )

        return resolve_options(
            info, strawberry.ID(str(self.pk)), max_join_depth=max_join_depth
        )

    @kante.django_field(
        description="The shape this lens' slices cut out of its dataset"
    )
    def shape(self, info: Info) -> list[int]:
        """The lens' shape."""
        return self.shape_list

    @kante.django_field(
        select_related=["dataset", "coordinate_system"],
        description=(
            "This lens' voxel size: how far one step along each of its axes reaches, read along the edges to the first space with units. The `canonical` one of "
            "`voxelSizes` -- decided by the edges' validity, so a person's calibration outranks the pixel size a converter read from the file. Empty when the lens reaches "
            "no physical space, or none by a sane route. Every axis the route scales is listed (a time step too); a voxel's spatial size is the SPACE entries. Never "
            "raises, so it is the form to put in a fragment"
        ),
    )
    def voxel_size(self, info: Info) -> list[AxisVoxelSize]:
        """The canonical calibration's axes."""
        canonical = next(
            (
                calibration
                for calibration in _lens_calibrations(self)
                if calibration.canonical
            ),
            None,
        )
        return (
            [AxisVoxelSize.of(size) for size in canonical.sizes]
            if canonical is not None
            else []
        )

    @kante.django_field(
        select_related=["dataset", "coordinate_system"],
        description=(
            "Every physical space this lens reaches with the edges, each by its best route and with the voxel size that route gives, canonical first. Read when "
            "`voxelSize` is not what you expected: a rival calibration, its validity, its route, or why it was passed over (`problem`)"
        ),
    )
    def voxel_sizes(self, info: Info) -> list[VoxelSize]:
        """One entry per physical space reached."""
        return [
            VoxelSize(
                system=calibration.system,
                axes=[AxisVoxelSize.of(size) for size in calibration.sizes],
                canonical=calibration.canonical,
                validity=enums.PlacementValidity(calibration.validity),
                hops=calibration.hops,
                problem=calibration.problem,
                route=calibration.route,
            )
            for calibration in _lens_calibrations(self)
        ]

    @kante.django_field(
        description="The edge from this lens' space back into its dataset's intrinsic pixel space. A crop is a translation of the slice starts; a stepped lens also rescales. Without this edge an ROI drawn on a cropped lens has no defined path back to its dataset. Null for an unsliced lens: its space IS the intrinsic space, and there is no shift to record",
    )
    def to_parent(self, info: Info) -> Transformation | None:
        """The stored lens-to-parent edge."""
        return self.to_parent

    @kante.django_field(
        description="The datasets computed from this lens' selection: the direct other end of `derivedFrom`, which names a *lens* as a parent rather than a dataset. An unsliced lens reports what was derived from the whole intrinsic grid -- its space is that grid, so it can say nothing narrower. Like the forward field this reports every child, whether or not this lens is its primary parent and whether or not its geometry survived"
    )
    def derived_datasets(self, info: Info) -> list[ArrayDataset]:
        """The datasets whose derivation edges land in this lens' space."""
        return graph_logic.lens_derived_datasets(self)

    @kante.django_field(
        description="The slices, in the one normalized spelling: dataset axis order, explicit ints, a step always present. Empty for the whole lens"
    )
    def slices(self, info: Info) -> list[Slice]:
        """The stored slices."""
        return self.slices_list

    @kante.django_field(
        description="Everything needed to reduce one axis of this lens to a phasor: the bin count and width, the period the transform runs over, the laser rate, the instrument-response correction and the persisted distribution. Null when the lens has no MICROTIME or SPECTRUM axis. Derived -- none of it is stored on the lens, and a phasor render node references it rather than copying it, so two layers over one dataset cannot disagree about the instrument"
    )
    def phasor(
        self, info: Info, axis: str | None = None, harmonic: int = 1
    ) -> "PhasorContext | None":
        """The phasor context of one axis of this lens, at one harmonic."""
        return resolve_phasor_context(self, axis_name=axis, harmonic=harmonic)


def _lens_calibrations(lens: "models.ArrayLens") -> "list[graph_logic.Calibration]":
    """`graph_logic.lens_calibrations`, once per lens instance: `voxelSize` and `voxelSizes` asked together walk once."""
    cached = getattr(lens, "_calibrations_cache", None)
    if cached is None:
        cached = graph_logic.lens_calibrations(lens)
        lens._calibrations_cache = cached
    return cached


_WINDOWS_DESCRIPTION = "The windows, in the one normalized spelling: container axis order, floats, an open side as null. Empty for the whole lens"


@kante.django_type(
    models.TableLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over a table dataset by value windows on its columns: the rows kept. A window on a coordinate column bounds a region of space; one on a numeric measurement column is a gate (`area >= 50`), which bounds nothing in space. Lives in the table's own space",
)
class TableLens(Lens, OrgScoped):
    """A selection over a table dataset."""

    id: auto
    table_dataset: Annotated[
        "TableDataset", strawberry.lazy("core.types.table_dataset")
    ]

    @kante.django_field(
        description="What this selection structurally is: its table's `spec` vocabulary, read over what its windows leave free. Materialized when the lens is made, and what the `tableSpec` filter reads. A coordinate column a window pins to one value (min == max) no longer counts: one frame of a [POINTS_2D, TIMED, TRACKED] table is [POINTS_2D, TRACKED], and one z-plane of a POINTS_3D table is POINTS_2D. A window that only bounds changes nothing -- the server never scans the rows, so it cannot say they stopped spreading. The whole lens answers what its table does"
    )
    def spec(self, info: Info) -> list[enums.TableDatasetSpec]:
        """Every spec the table's columns satisfy under the lens' pins."""
        return self.spec

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list


@kante.django_type(
    models.SparseLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over a sparse dataset by windows on its axes: the positions kept, never re-indexed. Lives in the dataset's own space",
)
class SparseLens(Lens, OrgScoped):
    """A selection over a sparse dataset."""

    id: auto
    sparse_dataset: Annotated[
        "SparseDataset", strawberry.lazy("core.types.sparse_dataset")
    ]

    @kante.django_field(
        description="What this selection structurally is: its matrix's `spec` vocabulary, read over what its windows leave free. Materialized when the lens is made, and what the `sparseSpec` filter reads. An axis a window pins to one position (min == max) no longer counts, so one feature of a MATRIX is a VECTOR -- and a SLICE when it pins exactly the axes the matrix identifies itself by and a layout makes the read contiguous, which is what a SPARSE colour or filter picker entry accepts"
    )
    def spec(self, info: Info) -> list[enums.SparseDatasetSpec]:
        """Every spec the matrix satisfies under the lens' windows."""
        return self.spec

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list


@kante.django_type(
    models.MeshLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over a mesh collection by windows in its own space",
)
class MeshLens(Lens, OrgScoped):
    """A selection over a mesh collection."""

    id: auto
    mesh_collection: Annotated["MeshCollection", strawberry.lazy("core.types.coords")]

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list


@kante.django_type(
    models.NetworkLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over a network collection by windows in its own space",
)
class NetworkLens(Lens, OrgScoped):
    """A selection over a network collection."""

    id: auto
    network_collection: Annotated[
        "NetworkCollection", strawberry.lazy("core.types.coords")
    ]

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list


@kante.django_type(
    models.FixtureLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over a fixture by windows in its own space: a clip box, or the whole model",
)
class FixtureLens(Lens, OrgScoped):
    """A selection over a fixture."""

    id: auto
    fixture: Annotated["Fixture", strawberry.lazy("core.types.coords")] = (
        kante.django_field(description="The fixture this lens selects over")
    )

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list


@kante.django_type(
    models.AnnotationLens,
    filters=filters.LensFilter,
    ordering=order.LensOrder,
    pagination=True,
    description="A selection over an annotation collection by windows in its drawing space",
)
class AnnotationLens(Lens, OrgScoped):
    """A selection over an annotation collection."""

    id: auto
    annotation_collection: "AnnotationCollection"

    @kante.django_field(description=_WINDOWS_DESCRIPTION)
    def windows(self, info: Info) -> list[Window]:
        """The stored windows."""
        return self.windows_list

    @kante.django_field(
        description=(
            "The collection's annotations this lens keeps: those whose own reach -- vertices and pins, in the drawing space the windows are stated in -- meets every window. Every "
            "annotation for a whole lens. Decided per shape, so it costs a read of the collection"
        )
    )
    def annotations(self, info: Info) -> list["Annotation"]:
        """The shapes inside the windows: every one of the collection's for the whole lens."""
        del info
        return descriptors_logic.annotations_in_windows(
            self.annotation_collection, [] if self.is_whole else self.windows_list
        )


@kante.django_type(
    models.AnimationWaypoint,
    pagination=True,
    description="One camera pose in a tour, and how the viewer travels to it",
)
class AnimationWaypoint:
    """One camera pose in a tour, and how the viewer travels to it."""

    id: auto
    animation: "Animation" = kante.django_field(
        description="The tour this pose belongs to"
    )
    order: int = kante.django_field(
        description="The pose's index in the tour. Written by enumeration when the tour is authored, so it always runs 0, 1, 2 ... with no gaps"
    )
    name: str = kante.django_field(
        description="What this stop shows, e.g. 'the nucleus'"
    )
    duration_ms: int = kante.django_field(
        description="How long the viewer takes to travel TO this pose, in milliseconds. Ignored for the first pose, which is where the tour starts"
    )
    easing: enums.Easing = kante.django_field(
        description="How the viewer eases the camera along that travel"
    )

    @kante.django_field(
        description="Where the camera is: a position keyed by the world's axis names, plus the flat and volumetric views of it"
    )
    def camera(self, info: Info) -> CameraState:
        """The camera pose, rehydrated from its stored dump."""
        return CameraStateModel(**self.camera)


@kante.django_type(
    models.Animation,
    filters=filters.AnimationFilter,
    ordering=order.AnimationOrder,
    pagination=True,
    description="A named camera tour of a scene: the poses a viewer pans through, in order. A view artifact -- it cascades with the scene, no placement walk crosses it, and refining a registration moves the data but never the camera",
)
class Animation:
    """A named camera tour of a scene: the poses a viewer pans through, in order."""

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
    scene: "Scene" = kante.django_field(description="The scene this tour flies through")
    name: str
    description: str | None
    waypoints: list[AnimationWaypoint] = kante.django_field(
        description="The poses the viewer pans through, in tour order"
    )
    created_at: datetime.datetime
    creator: User | None
    created_through: Task | None = kante.django_field(
        description="The task this tour was created through, if any"
    )
    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.Animation], info: Info, **kwargs: object
    ) -> QuerySet[models.Animation]:
        """Scope the list to the request's organization: a bare list field would return every row in the table, across organizations."""
        return build_prescoped_queryset(info, queryset)


@kante.django_type(
    models.SceneSnapshot,
    filters=filters.SceneSnapshotFilter,
    ordering=order.SceneSnapshotOrder,
    pagination=True,
    description="A pre-rendered picture of a composition: every layer of the scene, blended. Clients use snapshots to preview without compositing the layers themselves. A picture of the scene, not of any one lens in it -- `Lens.latestSnapshot` and `ArrayDataset.latestSnapshot` offer the newest picture of the scene the lens nominates, which may stage other data too",
)
class SceneSnapshot:
    """A pre-rendered picture of a composition: every layer of the scene, blended."""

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
    scene: "Scene" = kante.django_field(
        description="The composition this is a picture of"
    )
    store: MediaStore = kante.django_field(
        description="The media store holding the rendered image. Ask it for an accessGrant to actually fetch the bytes"
    )
    name: str
    created_at: datetime.datetime
    creator: User | None
    created_through: Task | None = kante.django_field(
        description="The task this snapshot was created through, if any"
    )
    created_through_by: User | None = kante.django_field(
        description="The assigner of the creating task, if any"
    )

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.SceneSnapshot], info: Info, **kwargs: object
    ) -> QuerySet[models.SceneSnapshot]:
        """Scope the list to the request's organization: a bare list field would return every row in the table, across organizations, and this is not inherited from anywhere."""
        return build_prescoped_queryset(info, queryset)


@kante.type(
    description="Which axis of a data source maps to screen x, y, z, time and intensity. Derived from the axis types, never stored"
)
class RenderAxes:
    """Which axis of a data source maps to screen x, y, z, time and intensity."""

    x: str = strawberry.field(
        description="The axis mapped to screen x: the last (fastest-varying) spatial axis"
    )
    y: str = strawberry.field(
        description="The axis mapped to screen y: the second-to-last spatial axis"
    )
    z: str | None = strawberry.field(
        description="The axis mapped to screen z: the third-to-last spatial axis, if the data is volumetric"
    )
    t: str | None = strawberry.field(description="The time axis, if the data has one")
    intensity: str | None = strawberry.field(
        description="The channel axis, if the data has one"
    )
    phasor: str | None = strawberry.field(
        description="The axis a phasor may be taken over -- a MICROTIME (FLIM arrival time) or SPECTRUM (wavelength) axis -- if the data has one"
    )
    vector: str | None = strawberry.field(
        description="The DISPLACEMENT value axis, if the data has one: its positions are the components of a per-point offset, which is what a vector layer draws"
    )


@kante.type(
    description="Everything needed to reduce one axis of a lens to a phasor, at one harmonic. Derived from the dataset's physical space, its recording and its phasor spokes; nothing here is stored on the lens. A phasor render node states *which* axis and harmonic to reduce, and reads the rest from here -- the instrument is an acquisition fact, so two layers over one dataset cannot disagree about it"
)
class PhasorContext:
    """Everything needed to reduce one axis of a lens to a phasor, at one harmonic."""

    axis: str = strawberry.field(description="The axis the phasor is taken over")
    axis_type: enums.AxisType = strawberry.field(
        description="What that axis samples: MICROTIME (so the phase reads as a fluorescence lifetime) or SPECTRUM (so it reads as a spectral centre of mass)"
    )
    bins: int = strawberry.field(
        description="The number of bins along that axis on this lens: the N of the transform"
    )
    harmonic: int = strawberry.field(
        description="The harmonic this context was resolved for. It selects the calibration and the distribution below, which are both harmonic-specific"
    )
    bin_width: kanne_scalars.GenericQuantity | None = strawberry.field(
        description="The physical width of one bin, from the physical space that scales the axis: a duration ('0.098 ns') for a microtime axis, a wavelength step ('5 nm') for a spectrum axis. Null when the dataset has no physical space -- the phasor is then computable only in bin units"
    )
    window: kanne_scalars.GenericQuantity | None = strawberry.field(
        description="The period the transform actually runs over on THIS lens: bin_width x bins. It is the frequency to transform at, and the only one available over a spectrum axis. For an uncropped FLIM axis it should agree with laserFrequency -- but a lens that slices its phasor axis narrows it, and then it deliberately does not: the window follows the data, while the laser does not. Null when there is no physical space"
    )
    laser_frequency: kanne_scalars.Frequency | None = strawberry.field(
        description="How often the laser pulsed, as the recording says: the clock a FLIM phasor runs on, and what makes a phase an absolute lifetime. Prefer it over `window` for a lifetime, and note the two diverge on a lens that crops its microtime axis. Null when nobody said, or when lasers that were on pulsed differently"
    )
    calibration: "PhasorCalibration | None" = strawberry.field(
        description="The instrument-response correction at this axis and harmonic. Null means the phasor is uncalibrated -- which still renders, its hue is just not traceable to an absolute lifetime"
    )
    phasor_histogram: "PhasorHistogram | None" = strawberry.field(
        description="The persisted (g, s) density at this axis and harmonic, so a client can range the overlay's colormap without reading the cube. Null until a task has computed one"
    )


def resolve_phasor_context(
    lens: "models.ArrayLens", axis_name: str | None, harmonic: int
) -> "PhasorContext | None":
    """Assemble the phasor context of one axis of a lens.

    The three acquisition facts a phasor needs live in three different places -- the bin width
    in a physical-space edge, the laser rate in the recording, the correction in a calibration
    spoke -- and none of them is a property of the lens. Gathering them is this function's whole
    job; a client gets them in the same query as the render node, without a second round trip
    and without a copy on the node that could drift from the instrument.
    """
    axis_specs = lens.axis_specs

    if axis_name:
        axis = next((spec for spec in axis_specs if spec.name == axis_name), None)
        if axis is None or not coords_logic.is_phasor_axis(axis.type):
            return None
    else:
        axis = phasor_logic.phasor_axis(axis_specs)
        if axis is None:
            return None

    dataset = lens.dataset
    bins = lens.get_size_of_axis(axis.name)
    # A lens that *steps* the axis samples every k-th bin: the spacing the transform sees is
    # k dataset bins, and the period it covers is that spacing times the lens' bin count. The
    # context reports the lens' own grid, so a stepped lens renders right rather than being
    # handed a window k times too short.
    step = next(
        (
            int(slice_.step or 1)
            for slice_ in lens.slices_list
            if slice_.axis == axis.name
        ),
        1,
    )
    bin_width = _scaled_quantity(
        _resolve_bin_width(dataset, axis.name, len(axis_specs)), step
    )

    return PhasorContext(
        axis=axis.name,
        axis_type=enums.AxisType(axis.type),
        bins=bins,
        harmonic=harmonic,
        bin_width=bin_width,
        # The *lens'* bin count, not the dataset's: a lens that slices the axis narrows the
        # window the transform runs over, and saying otherwise would claim a period the data
        # does not cover.
        window=_scaled_quantity(bin_width, bins),
        laser_frequency=_resolve_laser_frequency(dataset),
        calibration=dataset.phasor_calibrations_at(axis.name, harmonic),
        phasor_histogram=dataset.phasor_histogram_at(axis.name, harmonic),
    )


def _resolve_bin_width(
    dataset: "models.ArrayDataset", axis_name: str, axis_count: int
) -> str | None:
    """The physical width of one bin along an axis, from the first physical space that scales it.

    **Takes the axis by name, and resolves it separately in each system.** It used to take one
    integer -- the axis' position in the *lens'* axis list -- and use it twice: once to index
    the composed matrix's diagonal, and once as `Axis.order` on the *physical* system. Nothing
    checked that the physical system's axis at that position was the same axis. Where the two
    orders differ, `binWidth` came back as a real number in the wrong axis' unit, and `window`
    (`binWidth x bins`) inherited it. `assert_unit_matches_type` cannot catch that: a SPECTRUM
    axis and a SPACE axis both demand `[length]`.

    The matrix index stays positional, and must: the composed matrix is built over the
    *intrinsic* system's axis order, which is what `axis_scale` indexes. What changes is that
    the position is now looked up in the system the matrix belongs to, and the unit in the
    system the unit belongs to.
    """
    intrinsic = dataset.intrinsic_coordinate_system
    if intrinsic is None:
        return None

    intrinsic_names = [axis.name for axis in intrinsic.axes.all()]
    if axis_name not in intrinsic_names:
        return None
    axis_index = intrinsic_names.index(axis_name)

    for system in (
        graph_logic.physical_neighbours(dataset.coordinate_system)
        if dataset.coordinate_system
        else []
    ):
        edge = models.Transformation.objects.filter(
            input=intrinsic, output=system
        ).first()
        if edge is None:
            continue

        scale = phasor_logic.axis_scale(
            phasor_logic.flatten_edge(edge.kind, edge.params, edge.step_pairs),
            axis_index,
            axis_count,
        )
        if scale is None:
            continue

        # By name. A physical space that does not carry this axis at all says nothing about
        # its bin width -- so move on to the next neighbour rather than reading whatever
        # happens to sit at the same position.
        unit = next(
            (axis.unit for axis in system.axes.all() if axis.name == axis_name), None
        )
        if unit:
            return phasor_logic.quantity(scale, unit)

    return None


def _scaled_quantity(quantity: str | None, factor: int) -> str | None:
    """Multiply a "magnitude unit" string by a factor, keeping the unit."""
    if quantity is None:
        return None
    magnitude, _, unit = quantity.partition(" ")
    return phasor_logic.quantity(float(magnitude) * factor, unit)


def _resolve_laser_frequency(dataset: "models.ArrayDataset") -> int | None:
    """The pulsed source's repetition rate: what the recording says.

    A dataset without a recording may have it on a microscope state, where a tunable
    source's own rate wins over the one its instrument states.
    """
    recording = recording_logic.recording_of(dataset)
    if recording is not None:
        rate = recording_logic.pulse_rate(recording)
        if rate is not None:
            return rate
    for spoke in models.OptikitState.objects.filter(anchor__dataset=dataset):
        state = spoke.state or {}
        instrument = (
            models.Instrument.objects.filter(
                organization_id=dataset.organization_id, ref=state["instrument"]
            ).first()
            if state.get("instrument")
            else None
        )
        path = light_path_logic.read_path(instrument) if instrument else None
        configs = state.get("path_config") or {}
        if path is not None:
            set_to = [configs.get(name) or {} for name in path.sources()]
        else:
            set_to = state.get("elements", [])
        rates = [{"repetition_rate": e.get("repetition_rate")} for e in set_to]
        frequency = phasor_logic.laser_frequency({"elements": rates})
        if frequency is None and instrument is not None:
            frequency = phasor_logic.laser_frequency(instrument.graph)
        if frequency is not None:
            return frequency
    return None


@kante.django_interface(
    models.Layer,
    description=(
        "A layer placed in a scene and alpha-blended over the layers below it. It carries view state only: a spatial fact is a coordinate system or a transformation edge, never a "
        "field here, and every spatial question a layer answers -- `pathToWorld`, `placement`, `placementValidity`, `placementInvariance` -- is derived from the graph on read and "
        "stored nowhere, so refining one edge updates every layer that looks through it. Which columns hold a point layer's coordinates is likewise the table dataset's declaration, "
        "not a per-layer copy. The concrete kind carries its own data source and render settings: IntensityLayer, RgbLayer, PhasorLayer and LabelLayer each state a recipe of fixed "
        "shape as fields, ImageLayer carries a composable render graph for the layers that genuinely composite, and AnnotationLayer, PointLayer, TrackLayer, MeshLayer and NetworkLayer "
        "draw through a lens over a collection or a table -- every layer, of every kind, draws through a lens of its source's kind."
    ),
)
class Layer:
    """A layer placed in a scene, carrying the shared placement and compositing settings. No spatial fields."""

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    creator: User | None = kante.django_field(description="The user who made it")
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    id: auto
    kind: enums.LayerKind
    name: str | None
    scene: Scene
    blending: enums.Blending
    opacity: float
    visible: bool
    order: int

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.Layer], info: Info, **kwargs: object
    ) -> QuerySet[models.Layer]:
        """Select the relations the placement logic reads in Python.

        The optimizer prefetches what the *selection set* names, and a client asking for
        `pathToWorld` names none of these -- but the resolver walks all of them. Without
        this, every layer costs a handful of round trips for relations the row could have
        carried along.

        The axes come as a `prefetch_related` because they are a reverse relation, which
        `select_related` cannot follow: `asAffine` reads the source system's axis order to
        label its matrix's columns, and asking for it per layer is a query per layer.

        Also scopes to the request's organization -- it once only selected relations, which
        made `layers` and `layer(id)` read every organization's layers.
        """
        queryset = build_prescoped_queryset(info, queryset)
        return queryset.select_related(
            *scene_graph.LAYER_PLACEMENT_RELATIONS
        ).prefetch_related(*scene_graph.LAYER_SOURCE_AXIS_PREFETCH)

    @kante.django_field(
        description="The path of transformation edges from this layer's source coordinate system to its scene's world system. A layer belongs to exactly one scene, so this is the one 'to world' question with a single right answer -- the path uses the layer's dataset facts plus the world's registrations, which are the same for every scene over that space. Null when the layer is unregistered or has no source system; empty when the source already is the world system. Every step is here in full, with its own validity, invariance and provenance, which is what to ask for when you care *how* the data got placed; `asAffine` is the same path composed, for when you only need the map",
    )
    def path_to_world(
        self,
        info: Info,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> list[PlacementStep] | None:
        """The layer's placement path, as (edge, inverted) steps."""
        steps = scene_graph.for_request(info, self.scene).placement_path(
            self, at=at_map(at, within)
        )
        if steps is None:
            return None
        return [
            PlacementStep(transformation=edge, inverted=inverted)
            for edge, inverted in steps
        ]

    @kante.django_field(
        description=(
            "This layer's whole `pathToWorld` composed into one affine map -- the same path, same edges, same order, with the flagged steps inverted. Derived on read and stored "
            "nowhere, exactly as the path itself is, so refining one registration moves it. **Null when `pathToWorld` is null** and for the same two reasons; `placement` is what "
            "tells them apart. A field map on the path (a times array, a warp) gives its axes as the values of an array: they are in `fields`, not in the matrix, and the rest "
            "stays affine. It errors rather than returning null when a path exists but does not compose: a key from pixels to a table's rows places nothing, and a singular step "
            "cannot be walked backwards -- the error names the transformation that stopped it. `outputAxes` names only the destination axes the path constrains, so pass "
            "`strict: true` to be refused a partial map instead of handed one"
        ),
    )
    def as_affine(
        self,
        info: Info,
        strict: bool = False,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> AffinePlacement | None:
        """The layer's placement path composed into one labelled affine map."""
        condensed = scene_graph.for_request(info, self.scene).condensed_placement(
            self, at=at_map(at, within)
        )
        if condensed is None:
            return None

        if strict and not condensed.total:
            world_axes = (
                [axis.name for axis in self.scene.world.axes.all()]
                if self.scene.world
                else []
            )
            missing = [
                axis
                for axis in world_axes
                if axis not in condensed.output_axes and axis not in condensed.fields
            ]
            raise ValueError(
                f"This layer's placement does not constrain every axis of its scene's world: it maps onto {condensed.output_axes} and says nothing about {missing}. "
                "That is an honest partial registration, not a failure -- drop `strict` to read the map over the axes it does name, or author a registration that places the data along the rest."
            )

        return _affine_placement(condensed)

    @kante.django_field(
        description=(
            "(CONDITIONAL layers) The regions this layer is placed through, one per region-bounded edge, each with the map that holds inside it. "
            "A slide whose sections each have their own plane is drawn once per region, clipped to it. Empty for a layer with one placement"
        )
    )
    def region_placements(self, info: Info) -> list[RegionPlacement]:
        layer = cast("models.Layer", self)
        graph = scene_graph.for_request(info, layer.scene)
        edges = graph.placement_regions(layer)
        shapes = {
            a.pk: a
            for a in models.Annotation.objects.filter(
                pk__in=[
                    e.selector["region"]["annotation"]
                    for e in edges
                    if "annotation" in e.selector["region"]
                ]
            ).select_related("collection")
        }
        placements = []
        for edge in edges:
            region = edge.selector["region"]
            condensed = graph.condensed_placement(
                layer, at=regions_logic.pins([region])
            )
            shape = shapes.get(region.get("annotation"))
            box = shape.intrinsic_bbox if shape is not None else None
            frame = (
                shape.collection.effective_bbox_system
                if shape is not None and box
                else None
            )
            placements.append(
                RegionPlacement(
                    region=_edge_region(region),
                    transformation=edge,  # type: ignore[arg-type]
                    as_affine=_affine_placement(condensed) if condensed else None,
                    box_min=box["min"] if box else None,
                    box_max=box["max"] if box else None,
                    box_system=strawberry.ID(str(frame.pk)) if frame else None,
                )
            )
        return placements

    @kante.django_field(
        description=(
            "Whether this layer has a place in its scene's world, and if not, why not. A null `pathToWorld` means three different things -- nobody has registered this data "
            "yet, its geometry did not survive the operation that produced it and it can never be placed, or it is registered per index and you have not said which index -- "
            "and a client should not have to guess which. UNREGISTERED is a gap to close; UNMAPPABLE is a fact to badge; CONDITIONAL is a placement to ask again for with `at`. "
            "Pass the same `at` you would pass `pathToWorld` to be told about that coordinate. Derived, never stored"
        ),
    )
    def placement(
        self,
        info: Info,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> enums.PlacementState:
        """PLACED, CONDITIONAL, UNREGISTERED or UNMAPPABLE."""
        return enums.PlacementState(
            scene_graph.for_request(info, self.scene).placement_state(
                self, at=at_map(at, within)
            )
        )

    @kante.django_field(
        description=(
            "How much this layer's placement is actually known: the weakest edge on its path to world. UNKNOWN while the path rests on an edge a client marked as guessed, and "
            "when there is no path at all; MANUAL once someone authored the registration; VALIDATED once it was checked, and by construction when the path is empty -- data in "
            "its own space is placed exactly. A layer placed per index reports one of its scoped routes rather than UNKNOWN; pass `at` for that coordinate's exact answer. "
            "Derived, never stored -- and distinct from a single edge's `validity`: this is the minimum over the whole path"
        ),
    )
    def placement_validity(
        self,
        info: Info,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> enums.PlacementValidity:
        """The weakest validity on the layer's placement path."""
        return enums.PlacementValidity(
            scene_graph.for_request(info, self.scene).placement_validity(
                self, at=at_map(at, within)
            )
        )

    @kante.django_field(
        description=(
            "Which geometric properties survive the whole walk from this layer's data to its scene's world: the weakest edge on its path. ISOMETRY means a distance measured in "
            "the data IS that distance in world; SIMILARITY means shapes and angles transfer and every length needs one common factor; AFFINE means only parallelism and area "
            "ratios do, so an angle or a distance read in the data means nothing in world; DIFFEOMORPHIC means nothing metric survives anywhere; NONE means there is no path at "
            "all. This is what says whether a scalar length in scene units (`pointSize`, `lineWidth`, a stroke width, a camera zoom) is well defined for this layer: it is, from "
            "SIMILARITY up. A layer placed per index reports one of its scoped routes rather than NONE; pass `at` for that coordinate's exact answer. Derived, never stored -- "
            "and distinct from a single edge's `invariance`, this being the minimum over the whole path. `placement` says which of the reasons a NONE layer has"
        ),
    )
    def placement_invariance(
        self,
        info: Info,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> enums.TransformInvariance:
        """The weakest invariance class on the layer's placement path."""
        return enums.TransformInvariance(
            scene_graph.for_request(info, self.scene).placement_invariance(
                self, at=at_map(at, within)
            )
        )

    @kante.django_field(
        description=(
            "Who this layer shows against whose frame its scene's world is: the first and last owned frames on its placement path compared. WITHIN (the "
            "same specimen: its own measurement), NORMALIZING (into an atlas), ACROSS (another specimen). UNKNOWN through a frame no one owns. Null without a path. With `placementInvariance`: "
            "a length is the specimen's own only WITHIN and from SIMILARITY up"
        ),
    )
    def placement_relation(self, info: Info) -> enums.FrameRelation | None:
        layer = cast(models.Layer, self)
        path = scene_graph.for_request(info, layer.scene).placement_path(layer)
        if path is None:
            return None
        ids = [graph_logic.layer_source_system(layer).pk] + [
            edge.input_id if inverted else edge.output_id for edge, inverted in path
        ]
        systems = models.CoordinateSystem.objects.filter(pk__in=ids).prefetch_related(
            "specimen_frame", "setup_frame", "atlases"
        )
        by_pk = {system.pk: system for system in systems}
        return frame_relation_logic.of_path(
            [by_pk[pk] for pk in ids], [edge for edge, _ in path]
        )


def _level_placements(layer: models.Layer, info: Info) -> list["LevelPlacement"]:
    """One placement per pyramid level of a lens-sourced layer, each anchored at that level's ARRAY system.

    Module-level and shared rather than a method repeated per type. Every kind that sources
    from a lens answers this identically -- the question is about the dataset's pyramid and
    the scene's registrations, and nothing in it depends on how the layer renders -- so five
    copies would be five places for one walk to drift.
    """
    return [
        LevelPlacement(
            data_array=array,
            path=None
            if steps is None
            else [
                PlacementStep(transformation=edge, inverted=inverted)
                for edge, inverted in steps
            ],
        )
        for array, steps in scene_graph.for_request(info, layer.scene).level_placements(
            layer
        )
    ]


#: The description every lens-sourced layer's `levelPaths` carries. One string because it is
#: one field, answered by one function.
_LEVEL_PATHS_DESCRIPTION = (
    "Per pyramid level, the path from that level's voxel grid to this scene's world system. What a multiscale renderer consumes directly: pick a level by zoom and use its path -- "
    "every level stars into the same intrinsic system, so the registration tail is shared. A level's path is null when the dataset is not registered into the scene"
)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description=(
        "The general image layer: array (lens) data rendered through a composable render graph. The kind for a layer that actually **composites** -- several channels blended "
        "together, a hand-authored transfer curve, a solid tint, per-channel opacity. When the recipe's shape is fixed instead, one of IntensityLayer, RgbLayer or PhasorLayer says "
        "so directly and carries its settings as fields, which is why those are not this type with a flag. Its rendering is described entirely by the render graph; its placement, "
        "entirely by the coordinate graph."
    ),
)
class ImageLayer(Layer):
    """A layer that composites array (lens) data through a render graph. All placement lives in the coordinate graph."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.IMAGE.value

    @kante.django_field(
        description="The composable in-layer render graph, if this layer defines one"
    )
    def render_graph(self, info: Info) -> LayerRenderGraph | None:
        if not self.render_graph:
            return None
        return LayerRenderGraphModel(**self.render_graph)

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description=(
        "A single-channel lens through one colormap -- or one solid tint -- with contrast limits and gamma, optionally projected over z. Which channel is drawn is the lens' selection, not a field here. The fluorescence workhorse, and the layer "
        "a renderer can take straight to a single-channel texture and a LUT without walking a tree. Its settings are fields rather than a render graph because there is nothing "
        "here to composite: the graph form of this was a blend node with a single child, and additively blending one thing is that thing. Anything that *would* need the tree -- "
        "a second channel, an authored transfer curve, per-channel opacity -- is an ImageLayer. A tint is not among them: it names the hue one ramp ends at, which is what "
        "`colormap` does, so it is a field here rather than a reason to author a graph."
    ),
)
class IntensityLayer(Layer):
    """One channel of a lens through a colormap or a tint, with contrast limits, gamma and an optional z-projection."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )
    colormap: enums.ColorMap
    color: list[int] | None
    clim_min: float | None
    clim_max: float | None
    gamma: float | None
    projection_mode: enums.ProjectionMode | None

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer)
            and obj.kind == enums.LayerKind.INTENSITY.value
        )

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description=(
        "Three single-channel lenses, each a crop of `lens`, as the red, green and blue components of one picture -- a photograph, a brightfield slide -- sharing one pair of contrast limits. A renderer can "
        "upload this as a single RGB texture in one pass. Its own kind rather than a three-child blend because the two are **indistinguishable as graphs**, and a three-marker "
        "fluorescence acquisition coloured red/green/blue is by far the commoner reading of that shape -- so as a graph the authored fact was destroyed at write time. Never "
        "inferred, for the same reason. There is no per-channel colormap here and no per-channel visibility: the channel *is* the colour, and the three are components of one "
        "picture rather than three signals to hide and reorder separately. Wanting to do that means wanting three layers, or an ImageLayer."
    ),
)
class RgbLayer(Layer):
    """Three channels of a lens as the red, green and blue components of one picture."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )
    red_lens: ArrayLens = kante.django_field(
        description="The single-channel lens drawn as red: a crop of `lens` with its channel axis at one position"
    )
    green_lens: ArrayLens = kante.django_field(
        description="The single-channel lens drawn as green: a crop of `lens` with its channel axis at one position"
    )
    blue_lens: ArrayLens = kante.django_field(
        description="The single-channel lens drawn as blue: a crop of `lens` with its channel axis at one position"
    )
    clim_min: float | None
    clim_max: float | None
    white_balance: list[float] | None = kante.django_field(
        description="Per-component gains [red, green, blue], multiplied into the components before the shared contrast limits. Null: no correction, the same as [1, 1, 1]",
    )

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.RGB.value

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description=(
        "One axis of a lens -- MICROTIME or SPECTRUM -- reduced per pixel to a phasor and coloured by it: over microtime the phase reads as a fluorescence lifetime, over a spectrum "
        "as a spectral centre of mass. Its recipe lives in `phasorRender` rather than in fields, as a label layer's lives in `labelRender`, because a phasor's transfer maps the "
        "*reduction's* output -- a (g, s) pair plus a photon count -- and carries a list of cursors. A phasor composited *with* an ordinary intensity channel is still expressible: "
        "that is an ImageLayer whose graph carries a `PhasorNode`."
    ),
)
class PhasorLayer(Layer):
    """A layer that reduces one axis of a lens to a phasor and colours the pixel by it."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.PHASOR.value
        )

    @kante.django_field(
        description="Which axis is reduced to a phasor, at which harmonic, and how the resulting (g, s) becomes color"
    )
    def phasor_render(self, info: Info) -> PhasorRender | None:
        if not self.phasor_render:
            return None
        return PhasorRenderModel(**self.phasor_render)

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description=(
        "A vector-valued lens -- an optical flow, a deformation field, an orientation map -- drawn as glyphs sampled from the grid. The sixth lens-backed kind, and the value "
        "domain is what earns it one, for LabelLayer's reason: the lens carries a DISPLACEMENT axis whose positions are the components of a per-point offset, so the axis is "
        "read as geometry, and none of the intensity vocabulary (a channel, a gamma, a projection) survives that. Which axis holds the components is derived "
        "(`vectorAxis`), never stored -- a per-layer copy could disagree with the axes themselves. What the layer carries is honestly view state: a glyph style, a sampling "
        "stride, a magnitude scale and a magnitude colormap window, and two layers over one field may disagree about all of it -- a coarse overview beside a dense inset."
    ),
)
class VectorLayer(Layer):
    """A layer drawing a vector-valued lens as glyphs sampled from the grid."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )
    glyph: enums.VectorGlyph
    glyph_stride: int | None
    glyph_scale: float | None
    colormap: enums.ColorMap
    color: list[int] | None
    clim_min: float | None
    clim_max: float | None

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.VECTOR.value
        )

    @kante.django_field(
        description=(
            "The lens axis whose positions are the vector components: the DISPLACEMENT value axis. Derived from the axis types on every read and stored nowhere, so two layers "
            "over one field cannot disagree about it. Component ORDER follows the spatial axes' array order -- position i displaces along the i-th spatial axis, slowest-varying "
            "first, so the last component displaces along x. Stated here because a standalone layer has no FIELD edge to name the order per-edge, and a renderer and a writer "
            "silently disagreeing about it draws every arrow transposed"
        )
    )
    def vector_axis(self, info: Info) -> str:
        """The DISPLACEMENT axis, resolved from the lens' axes."""
        return coords_logic.resolve_render_axes(self.lens.axis_specs).vector

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders array (lens) data whose values are discrete object ids -- a segmentation or an instance map. It shares the image layer's source and the same coordinate-graph placement, and none of its render settings: contrast limits, gamma, colormaps and intensity projections are all meaningless over ids.",
)
class LabelLayer(Layer):
    """A layer that renders a segmentation or instance map. Ids, not intensities."""

    id: auto
    lens: ArrayLens = kante.django_field(
        disable_optimization=True,
        description="The array lens this layer draws through: the selection, and the space the data is placed from. Read through the layer's own prefetch rather than the optimizer's, which cannot follow a polymorphic foreign key to the kind",
    )

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.LABEL.value

    @kante.django_field(
        description="How this layer's object ids become color: the hashing, the transparent background id, contour-or-fill, the selection, and any `colorBy`"
    )
    def label_render(self, info: Info) -> LabelRender | None:
        if not self.label_render:
            return None
        return LabelRenderModel(**self.label_render)

    @kante.django_field(description=_LEVEL_PATHS_DESCRIPTION)
    def level_paths(self, info: Info) -> list["LevelPlacement"]:
        """One placement per pyramid level, each anchored at that level's ARRAY system."""
        return _level_placements(self, info)


@kante.type(
    description="The placement of one pyramid level in a layer's scene: the level and its path to the world system"
)
class LevelPlacement:
    """The placement of one pyramid level in a layer's scene."""

    data_array: "DataArray" = strawberry.field(
        description="The pyramid level being placed"
    )
    path: list[PlacementStep] | None = strawberry.field(
        description="The path from this level's voxel grid to the scene's world system, or null when the dataset is not registered into the scene"
    )


@kante.type(
    description="A discrete coordinate an annotation is pinned to, e.g. a timepoint or a channel"
)
class Coordinate:
    """A discrete coordinate an annotation is pinned to, e.g. a timepoint or a channel."""

    name: str = strawberry.field(
        description="The name of the coordinate, e.g. 't' or 'c'"
    )
    value: int = strawberry.field(description="The value along that coordinate")


@kante.type(description="An axis-aligned bounding box, as a min and a max corner")
class BoundingBox:
    """An axis-aligned bounding box, as a min and a max corner."""

    min: list[float] = strawberry.field(
        description="The lower corner, in the coordinate order of the coordinate system"
    )
    max: list[float] = strawberry.field(
        description="The upper corner, in the coordinate order of the coordinate system"
    )


@kante.django_type(
    models.AnnotationCollection,
    filters=filters.AnnotationCollectionFilter,
    ordering=order.AnnotationCollectionOrder,
    pagination=True,
    description="A named set of human-drawn annotations, owning the coordinate system they are drawn in. The CRUD counterpart of a table dataset's machine-produced rows: shapes a person draws and edits, sharing one drawing space and one registration story",
)
class AnnotationCollection:
    """A named set of human-drawn annotations, owning the space they are drawn in."""

    key: scalars.DerivationKey = kante.django_field(
        description="What the app that made it calls this output (`mask`); `root` on a root. See `DerivationKey`"
    )

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="The lenses over this annotation collection, oldest first: its whole lens and every window someone has cut. `windowed: true` keeps the windows, `windowed: false` the whole lens, which is also `fullLens`"
    )
    def lenses(
        self, info: Info, windowed: bool | None = None
    ) -> list["AnnotationLens"]:
        """The container's lenses, optionally only the windowed or only the whole one."""
        lenses = self.lenses.order_by("pk")
        if windowed is None:
            return list(lenses)
        return list(
            lenses.exclude(windows=[]) if windowed else lenses.filter(windows=[])
        )

    @kante.django_field(
        description="The lens that selects this whole annotation collection: what a viewer opens for it, and the handle to pass wherever a `Lens` is asked for and all of it is meant. Every annotation collection is created with one"
    )
    def full_lens(self, info: Info) -> Optional["AnnotationLens"]:
        """The whole lens over this container."""
        return self.lenses.filter(windows=[]).order_by("pk").first()

    folder: Annotated["Folder", strawberry.lazy("core.types.folder")] | None = (
        kante.django_field(
            description="The folder this annotation collection is filed in. Organisational only: distinct from `scene`, which says which drawing surface minted it, and from `coordinateSystem`, which says where its shapes are drawn"
        )
    )

    @kante.django_field(
        description=(
            "The files this annotation collection was converted from -- the CZI a converter read to write these arrays, named per series. **Read this alongside `derivedFrom`, not instead of "
            "it**: `derivedFrom` says which *data* this was computed from and relates two coordinate systems, while this says which *bytes* it was read out of and relates to no "
            "space at all, because a file has none. Both can be non-empty and complete"
        ),
        prefetch_related=["file_links__file"],
    )
    def source_files(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming a file this annotation collection was produced from."""
        return apply_link_filters(
            file_link_logic.links_for(self, enums.FileLinkDirectionChoices.SOURCE),
            filters,
            info,
        )

    @kante.django_field(
        description="The files written out of this annotation collection: an OME-TIFF export, a rendered snapshot registered as a file. The mirror of `sourceFiles`",
        prefetch_related=["file_links__file"],
    )
    def exports(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming a file written out of this annotation collection."""
        return apply_link_filters(
            file_link_logic.links_for(self, enums.FileLinkDirectionChoices.RENDITION),
            filters,
            info,
        )

    id: auto
    name: auto
    description: str | None
    scene: Optional["Scene"] = kante.django_field(
        description="The scene this collection was minted for as its default drawing surface, or null for a freestanding or dataset-derived collection. Bookkeeping, not placement: the registration edge is what places it"
    )
    coordinate_system: CoordinateSystem = kante.django_field(
        description="The coordinate system the annotations' vectors are expressed in. The collection owns it; `derivedFrom` relates it to whatever the shapes are drawn over"
    )
    annotations: list["Annotation"] = kante.django_field(
        description="The annotations in this collection"
    )
    created_at: datetime.datetime
    creator: User | None
    provenance_entries: list["ProvenanceEntry"] = kante.django_field(
        description="Provenance entries for this annotation collection"
    )

    @kante.django_field(
        description="Every edge from this collection's space back into data the shapes are drawn over, in declared order -- the first is the primary parent, the one that places it. An identity into a scene's world for a scene-minted collection, an identity into a dataset's system for one drawn over an image. Empty for a freestanding collection"
    )
    def derived_from(self, info: Info) -> list["Transformation"]:
        """The edges relating this collection's space to the ones it is drawn over."""
        system = getattr(self, "coordinate_system", None)
        return graph_logic.collection_derivation_edges(system) if system else []

    @kante.django_field(
        description="Every column an annotation layer over this collection can be coloured by -- the same set `createAnnotationLayer(colorBys:)` accepts: tables this collection keys, never tables keyed by what the shapes were drawn over"
    )
    def color_by_options(
        self,
        root: models.AnnotationCollection,
        info: Info,
        max_join_depth: int = 1,
    ) -> list[Annotated["ColorByOption", strawberry.lazy("core.types.column_options")]]:
        """The picker's candidates, built by the walk the write path validates against."""
        from core.queries.column_options import (
            _annotation_options,
            _color_by_options,
        )

        return _color_by_options(
            _annotation_options(info, root, max_join_depth=max_join_depth)
        )

    @classmethod
    def get_queryset(
        cls,
        queryset: QuerySet[models.AnnotationCollection],
        info: Info,
        **kwargs: object,
    ) -> QuerySet[models.AnnotationCollection]:
        """Scope the list to the request's organization.

        A bare list field returns every row in the table, across organizations -- the
        hole the old `dataRois` field had.
        """
        return build_prescoped_queryset(info, queryset)


@kante.django_type(
    models.AnnotationSource,
    description=(
        "One thing a shape was made from: a shape (refined, converted, split, merged) or, for a JUDGED shape, a lens the person looked at. A record of the act, never an edge in "
        "space -- both shapes are placed by their collections, and editing either afterwards changes nothing here"
    ),
)
class AnnotationSource:
    """One source of a shape: a shape or a lens."""

    id: auto
    relation: enums.AnnotationRelation | None = kante.django_field(
        description="How the child came from the source shape. Null on a lens source"
    )
    role: str | None = kante.django_field(
        description="(a lens source) The part the lens played, in the words of `creatorClient`'s app: `traced_on`, `visible`. Null when unsaid"
    )
    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) that said so: the app whose word `role` is"
    )
    reason: str | None = kante.django_field(
        description="A free-form note on why or how, if one was given"
    )
    created_at: datetime.datetime = kante.django_field(
        description="When the child was made from the source"
    )
    creator: User | None = kante.django_field(
        description="Who made the child, or null when that user is gone"
    )

    child: "Annotation" = kante.django_field(description="The shape that was made")
    source: "Annotation | None" = kante.django_field(
        description="The shape it was made from. It cannot be deleted while this shape stands, unless the delete cascades to it. Null on a lens source"
    )

    @kante.django_field(
        only=["source_lens"],
        description="(JUDGED shapes) The lens the person judged the shape on: the channel or layer they looked at",
    )
    def lens(self, info: Info) -> Optional["Lens"]:
        lens = cast(models.AnnotationSource, self).source_lens_id
        if lens is None:
            return None
        return cast("Lens | None", for_org(models.Lens, info).filter(pk=lens).first())


@kante.django_type(
    models.Annotation,
    filters=filters.AnnotationFilter,
    ordering=order.AnnotationOrder,
    pagination=True,
    description="A human-drawn shape in an annotation collection's coordinate system. It belongs to the collection, not to a scene: delete the scene and the annotation survives",
)
class Annotation:
    """A human-drawn shape in its collection's coordinate system, described by its vectors and the discrete coordinates it is pinned to."""

    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was made through: its app, release and device"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was made through, if any: who asked for it",
    )
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    id: auto
    collection: AnnotationCollection = kante.django_field(
        description="The collection this annotation belongs to; its vectors are expressed in the collection's own coordinate system"
    )
    name: auto
    index: int | None = kante.django_field(
        description="The shape's index in its collection: positive, unique there, never handed out twice. A table keyed by the collection is looked up by it, never by `id`. Null only for a shape no mutation drew"
    )
    description: str | None
    kind: enums.AnnotationKind
    vectors: list[list[float]]
    created_with_transforms: int
    stroke_color: list[int] | None = kante.django_field(
        description="The stroke (outline) color of the geometry, as RGBA"
    )
    fill_color: list[int] | None = kante.django_field(
        description="The fill color of the geometry, as RGBA, or null for no fill"
    )
    stroke_width: float = kante.django_field(
        description="The stroke width of the geometry, in the drawing space's units. One number for every direction, so it is a well-defined length only where that space's axes share a scale"
    )
    filled: bool = kante.django_field(
        description="Whether the geometry is filled with fill_color"
    )
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )
    # Nullable: the creator FK is SET_NULL, so a shape outlives the user who drew it.
    creator: User | None = kante.django_field(
        description="The user that drew this annotation, or null when that user is gone or a client created it without one"
    )
    created_at: datetime.datetime | None = kante.django_field(
        description="When this annotation was drawn. Null for a shape drawn before the time was kept whose history records none"
    )
    provenance_entries: list["ProvenanceEntry"] = kante.django_field(
        description="Provenance entries for this annotation"
    )

    origin: enums.Origin = kante.django_field(
        description="JUDGED: a person drew it, looking at `judgedOn` (and any `derivedFrom` shapes). COMPUTED: a function made it"
    )

    @kante.django_field(
        description=(
            "(JUDGED shapes) The lenses the person judged the shape on, in declared order: the channels or layers they looked at, e.g. the marker a neurite was traced in. "
            "Metadata only: it neither pins the shape (`coordinates`) nor places it (the collection's own edges)"
        ),
    )
    def judged_on(self, info: Info) -> list["Lens"]:
        """The judged-on lenses as their kinds, scoped to the request's organization."""
        ids = list(
            cast(models.Annotation, self)
            .source_links.filter(source_lens__isnull=False)
            .order_by("pk")
            .values_list("source_lens_id", flat=True)
        )
        found = {
            lens.pk: lens for lens in for_org(models.Lens, info).filter(pk__in=ids)
        }
        return cast("list[Lens]", [found[pk] for pk in ids if pk in found])

    @kante.django_field(
        description="(JUDGED shapes) `judgedOn` with what was said of each lens: its role and the app that said it, in declared order"
    )
    def judged_sources(self, info: Info) -> list[AnnotationSource]:
        links = (
            cast(models.Annotation, self)
            .source_links.filter(source_lens__isnull=False)
            .select_related("creator_client__release__app")
            .order_by("pk")
        )
        return cast("list[AnnotationSource]", list(links))

    @kante.django_field(
        description="The coordinate system this annotation's vectors are expressed in: its collection's own system"
    )
    def coordinate_system(self, info: Info) -> CoordinateSystem | None:
        """The collection's coordinate system, surfaced for convenience."""
        return self.collection.coordinate_system_or_none

    @kante.django_field(
        description="The discrete coordinates this annotation is pinned to. A coordinate the annotation does not pin is one it spans"
    )
    def coordinates(self, info: Info) -> list[Coordinate]:
        """The annotation's discrete pins, unpacked from the stored name-keyed dict."""
        return [
            Coordinate(name=name, value=value)
            for name, value in (self.coordinates or {}).items()
        ]

    @kante.django_field(
        description=(
            "The annotation's bounding box in the nearest intrinsic space its collection's chain reaches, derived from every corner of its geometry (an affine-transformed box is not a box: min/max alone gives a "
            "strictly too-small answer under rotation or shear). Intrinsic, not world: world is scene-owned, and one collection can sit in two scenes under two registrations. **Not always a dataset's pixel grid**: "
            "a registration, or a derivation that changes rank, is not something a box can be pushed across -- it says nothing about the axes it does not name, so there is no extent to give them -- and the box then "
            "stays in the collection's own drawing space. Boxes compare only within one frame, which is why the spatial filters require a collection or coordinate system alongside"
        )
    )
    def intrinsic_bbox(self, info: Info) -> BoundingBox | None:
        """The annotation's bounding box in the frame its collection's chain reaches."""
        if not self.intrinsic_bbox:
            return None
        return BoundingBox(
            min=self.intrinsic_bbox["min"], max=self.intrinsic_bbox["max"]
        )

    @kante.django_field(
        description=(
            "The lenses cut to this annotation with `createLens(annotation:)`, oldest cut first. A record of the act, not a relation in space: a lens is immutable and a shape "
            "is not, so moving the shape afterwards leaves these where they were cut -- `lenses(filters: {relatedTo: {annotation, relation: OVERLAPS}})` is the question about where things are now. "
            "One lens may be listed by several shapes, since a lens is one row per selection. What was *computed* from the shape is `derivedResidents`"
        )
    )
    def derived_lenses(self, info: Info) -> list[ArrayLens]:
        """The array lenses a `LensCut` row ties to this shape, in the order they were cut."""
        return list(
            models.ArrayLens.objects.filter(
                cuts__annotation=self, organization=info.context.request.organization
            ).order_by("cuts__created_at", "cuts__id")
        )

    @kante.django_field(
        description=(
            "Where this annotation's vertices land on a lens: the route from its drawing space into the lens' space, composed. The one destination a client names, so the "
            "server can answer it -- what every app placing a traced path on an image used to walk itself. Null when the two never meet"
        )
    )
    def placement_on(
        self, root: models.Annotation, info: Info, lens: strawberry.ID
    ) -> LensPlacement | None:
        """The annotation's route onto a lens, composed."""
        target = for_org(models.Lens, info).filter(pk=lens).first()
        if target is None:
            return None
        return LensPlacement.of(space_graph.annotation_placement(info, root, target))

    @kante.django_field(
        description=(
            "The descriptors `createLens(input: {lens:, annotation: <this>})` would give the lens it returns, without making it: what the crop of that lens to this shape "
            "provides to an action's port. The reverse of `ArrayLens.descriptorsUnder`, for asking with the shape -- in the same request that draws it. "
            "Null when the shape has no box or misses the lens, or the lens is not an array lens"
        )
    )
    def descriptors_under(self, info: Info, lens: strawberry.ID) -> JSON | None:
        """The descriptors of a lens' crop to this annotation, computed over an unsaved lens."""
        within = (
            scope_queryset(models.ArrayLens.objects.select_related("dataset"), info)
            .filter(id=lens)
            .first()
        )
        return (
            coordinate_system_logic.cut_descriptors(within, self)
            if within is not None
            else None
        )

    @kante.django_field(
        description=(
            "Everything computed from this annotation, whatever kind of container it is: the data whose `derivedFrom` named this shape as an ANNOTATION source -- a crop "
            "written out as a dataset, an image straightened along a path, a table measured inside an ROI. The other end of those edges, exactly as "
            "`ArrayDataset.derivedResidents` is, and as kind-blind: the shape is usually named with no transform. A record of the act: editing the shape afterwards changes "
            "none of it. The edge itself, with the lens the pixels came from beside it, is on each child's own `derivedFrom`"
        )
    )
    def derived_residents(self, info: Info) -> list[Resident]:
        """Every container with a derivation edge naming this shape."""
        return graph_logic.annotation_derived_containers(self)

    @kante.django_field(
        description="How many containers `derivedResidents` lists: a count for a tile, without loading what they are"
    )
    def derived_residents_count(self, info: Info) -> int:
        """The number of containers derived from this shape."""
        return len(graph_logic.annotation_derived_containers(self))

    @kante.django_field(
        description=(
            "The shapes this one was made from, and how, in the order its creator named them: the other end of `derivedAnnotations`. Empty for a shape drawn from nothing. "
            "Shape to shape only -- what *data* a shape was computed from is its collection's `derivedFrom`, and what was computed from it is `derivedResidents`"
        )
    )
    def derived_from(self, info: Info) -> list[AnnotationSource]:
        """The shape links out of this shape, in declared order."""
        links = (
            cast(models.Annotation, self)
            .source_links.filter(source__isnull=False)
            .select_related("source", "creator")
            .order_by("pk")
        )
        return cast("list[AnnotationSource]", list(links))

    @kante.django_field(
        prefetch_related=["source_links"],
        description=(
            "The ids of the shapes this one was made from, in declared order: `derivedFrom` without the links, cheap enough for every shape of a scene's list. "
            "Empty for a shape drawn from nothing. What a viewer reads to tell a refinement from the shape it refines"
        ),
    )
    def source_ids(self, info: Info) -> list[strawberry.ID]:
        """The sources' ids, off the prefetched links."""
        return [
            strawberry.ID(str(link.source_id))
            for link in sorted(
                cast(models.Annotation, self).source_links.all(),
                key=lambda link: link.pk,
            )
            if link.source_id is not None
        ]

    @kante.django_field(
        description=(
            "The shapes made from this one -- refined, converted, split out of it or merged from it -- oldest first, in any collection. How each was made is on its own "
            "`derivedFrom`. Shapes, never containers: data computed from this shape is `derivedResidents`"
        )
    )
    def derived_annotations(self, info: Info) -> list["Annotation"]:
        """The children whose links name this shape."""
        return list(
            models.Annotation.objects.filter(
                source_links__source=self,
                collection__organization=info.context.request.organization,
            )
            .select_related("collection__coordinate_system")
            .order_by("source_links__pk")
        )

    @classmethod
    def get_queryset(
        cls, queryset: QuerySet[models.Annotation], info: Info, **kwargs: object
    ) -> QuerySet[models.Annotation]:
        """Scope the list to the request's organization, carrying the system along.

        Through the required collection FK -- the annotation carries no organization
        column of its own. A bare list field returns every row in the table, across
        organizations: the hole the old `dataRois` field had. The select_related is
        for the `coordinateSystem` resolver, which walks collection -> system per
        row and would otherwise cost two queries per annotation. At a root field a
        guest gets what is in their collaborations (``scope_queryset``).
        """
        return (
            scope_queryset(queryset, info)
            .select_related("collection__coordinate_system")
            .prefetch_related("collection__coordinate_system__axes")
        )


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders an annotation collection's drawn shapes (polygons, boxes, ellipses, lines, paths) in a scene. One layer per collection: per-shape styling lives on the annotations themselves.",
)
class AnnotationLayer(Layer):
    """A layer that renders an annotation collection's drawn shapes in a scene."""

    id: auto
    lens: AnnotationLens = kante.django_field(
        disable_optimization=True,
        description="The annotation lens this layer draws through",
    )

    @kante.django_field(description=_CLIP_DESCRIPTION)
    def clip(self, info: Info) -> list[Window]:
        """The lens' windows as a clip box."""
        del info
        return self.lens.windows_list

    @kante.django_field(
        description="The annotation collection whose shapes this layer renders: the container of the lens. Its own coordinate system is the layer's space"
    )
    def annotation_collection(self, info: Info) -> AnnotationCollection:
        """The lens' collection."""
        return self.lens.annotation_collection

    active_color_by: int | None = kante.django_field(
        description="Which entry of `colorBys` is drawn, as an index into it. Null draws each shape in its own stroke and fill"
    )

    @kante.django_field(
        field_name="annotation_color_bys",
        description="The colourings this layer offers, in the order a picker should show them. Each names a column of a table keyed by this collection: a shape takes the value of the row its `index` keys. Empty means there is nothing to pick",
        graphql_type=list[LabelColorBy],
    )
    def color_bys(
        self, root: models.Layer, info: Info
    ) -> list[color_by_models.LabelColorByModel]:
        """The published picker, rehydrated from its stored dumps."""
        del info
        return [
            color_by_models.LabelColorByModel(**entry)
            for entry in (root.annotation_color_bys or [])
        ]

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer)
            and obj.kind == enums.LayerKind.ANNOTATION.value
        )


def _role_column(layer: "models.Layer", role: str) -> str | None:
    """The name of the table dataset's column of a given role, or None."""
    columns = layer.lens.table_dataset.columns_by_role(role)
    return columns[0].name if columns else None


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders a point cloud (e.g. SMLM localisations, centroids) from a table dataset.",
)
class PointLayer(Layer):
    """A layer that renders a point cloud from a table dataset, placed and styled in a scene."""

    id: auto
    lens: TableLens = kante.django_field(
        disable_optimization=True,
        description="The table lens this layer draws through: the rows its windows keep, in the table's own space",
    )

    @kante.django_field(
        description="The table dataset the points are drawn from: the container of the lens. Its declared coordinate columns provide the coordinates and its own system provides the placement -- the column fields below are derived from its schema, never stored per layer"
    )
    def table_dataset(
        self, info: Info
    ) -> Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")]:
        """The lens' table."""
        return self.lens.table_dataset

    size_column: str | None
    point_size: float | None
    colormap: enums.ColorMap | None

    # The same two pickers a mesh layer publishes, over the same relation and
    # rehydrated by the same models. A point layer's objects have positions and
    # nothing else, so a colouring is the only thing that makes one point differ
    # from another, and the picker is the whole of it.
    active_color_by: int | None = kante.django_field(
        description="Which entry of `colorBys` is drawn, as an index into it. Null means every point takes the flat colour -- the distinction between a position and a measurement drawn at one"
    )

    @kante.django_field(
        field_name="point_color_bys",
        description="The colourings this layer offers, in the order a picker should show them. Each names a column of a table this layer's ids key into, or one slice of a sparse matrix they index, already checked to be reachable. Empty means there is nothing to pick",
        graphql_type=list[LabelColorBy],
    )
    def color_bys(
        self, root: models.Layer, info: Info
    ) -> list[color_by_models.LabelColorByModel]:
        """The published picker, rehydrated from its stored dumps."""
        del info
        return [
            color_by_models.LabelColorByModel(**entry)
            for entry in (root.point_color_bys or [])
        ]

    active_filter_bys: list[int] = kante.django_field(
        description="Which entries of `filterBys` are applied, as indices into it. They combine with AND: a point is drawn when every active rule keeps it. Empty applies none of them, so everything draws"
    )

    @kante.django_field(
        field_name="point_filter_bys",
        description="The filters this layer offers, in the order a picker should show them. Each keeps or drops points by a column of a table this layer's ids key into. Empty means nothing is offered and every point draws",
    )
    def filter_bys(self, info: Info) -> list[LabelFilterBy]:
        """The published filter picker, rehydrated from its stored dumps."""
        del info
        return [
            filter_by_models.LabelFilterByModel(**entry)
            for entry in (self.point_filter_bys or [])
        ]

    @kante.django_field(description=_WINDOW_FILTERS_DESCRIPTION)
    def window_filters(self, info: Info) -> list[LabelFilterBy]:
        """The lens' windows as row filters."""
        del info
        return filter_by_models.filters_for_windows(
            str(self.lens.table_dataset_id), self.lens.windows_list
        )

    @kante.django_field(
        description="The dataset's ID-role column identifying each point, if any"
    )
    def id_column(self, info: Info) -> str | None:
        """The point-id column."""
        return _role_column(self, enums.ColumnRoleChoices.ID.value)

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.POINT.value


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders trajectories (e.g. particle/cell tracks) from a table dataset, grouped by its TRACK_ID column.",
)
class TrackLayer(Layer):
    """A layer that renders trajectories from a table dataset, placed and styled in a scene."""

    id: auto
    lens: TableLens = kante.django_field(
        disable_optimization=True,
        description="The table lens this layer draws through: the rows its windows keep, in the table's own space",
    )

    @kante.django_field(description=_WINDOW_FILTERS_DESCRIPTION)
    def window_filters(self, info: Info) -> list[LabelFilterBy]:
        """The lens' windows as row filters."""
        del info
        return filter_by_models.filters_for_windows(
            str(self.lens.table_dataset_id), self.lens.windows_list
        )

    @kante.django_field(
        description="The table dataset the tracks are drawn from: the container of the lens. Its coordinate and TRACK_ID columns provide the trajectories -- the column fields below are derived from its schema, never stored per layer"
    )
    def table_dataset(
        self, info: Info
    ) -> Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")]:
        """The lens' table."""
        return self.lens.table_dataset

    color_by_column: str | None
    line_width: float | None
    tail_window: int | None = kante.django_field(
        description="How many timepoints of each track's past are drawn behind the current one; 0 draws the whole track. Null lets the viewer choose"
    )
    colormap: enums.ColorMap | None

    @kante.django_field(
        description="The dataset's TRACK_ID column, which groups rows into tracks"
    )
    def track_id_column(self, info: Info) -> str | None:
        """The track-id column."""
        return _role_column(self, enums.ColumnRoleChoices.TRACK_ID.value)

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.TRACK.value


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders a 3D mesh (surface reconstruction / isosurface) placed and styled in a scene.",
)
class MeshLayer(Layer):
    """A layer that renders a 3D mesh, placed and styled in a scene."""

    id: auto
    lens: MeshLens = kante.django_field(
        disable_optimization=True, description="The mesh lens this layer draws through"
    )

    @kante.django_field(description=_CLIP_DESCRIPTION)
    def clip(self, info: Info) -> list[Window]:
        """The lens' windows as a clip box."""
        del info
        return self.lens.windows_list

    @kante.django_field(
        description="The immutable, coordinate-system-anchored mesh collection this layer renders: the container of the lens. Its geometry is fetched from the collection's Parquet catalog, not through this API"
    )
    def collection(self, info: Info) -> MeshCollection | None:
        """The lens' collection."""
        return self.lens.mesh_collection

    material_color: list[int] | None
    wireframe: bool
    shading: enums.MeshShading
    max_level: int | None
    active_color_by: int | None = kante.django_field(
        description="Which entry of `colorBys` is drawn, as an index into it. Null means the flat `materialColor` is what is drawn -- the distinction between a surface and a measurement rendered on one"
    )

    @kante.django_field(
        field_name="mesh_color_bys",
        description="The colourings this layer offers, in the order a picker should show them. Each is a column of a table this collection's FIELD edge keys into, already checked to be reachable and to exist. Empty means there is nothing to pick and the material color is the rendering",
    )
    def color_bys(self, info: Info) -> list[MeshColorBy]:
        """The published picker, rehydrated from its stored dumps."""
        return [
            color_by_models.MeshColorByModel(**entry)
            for entry in (self.mesh_color_bys or [])
        ]

    active_filter_bys: list[int] = kante.django_field(
        description="Which entries of `filterBys` are applied, as indices into it. They combine with AND: an object is drawn when every active rule keeps it. Empty applies none of them, so everything draws"
    )

    @kante.django_field(
        field_name="mesh_filter_bys",
        description="The filters this layer offers, in the order a picker should show them. Each keeps or drops objects by a column of a table this collection's FIELD edge keys into, already checked to be reachable and to exist. Empty means nothing is offered and every object draws",
    )
    def filter_bys(self, info: Info) -> list[MeshFilterBy]:
        """The published filter picker, rehydrated from its stored dumps."""
        return [
            filter_by_models.MeshFilterByModel(**entry)
            for entry in (self.mesh_filter_bys or [])
        ]

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.MESH.value


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders a fixture -- a coverslip, a dish, a holder -- placed in a scene. The model's own materials are drawn unless `materialColor` overrides them.",
)
class FixtureLayer(Layer):
    """A layer that renders a fixture, placed and styled in a scene."""

    id: auto
    lens: FixtureLens = kante.django_field(
        disable_optimization=True,
        description="The fixture lens this layer draws through",
    )

    @kante.django_field(description=_CLIP_DESCRIPTION)
    def clip(self, info: Info) -> list[Window]:
        """The lens' windows as a clip box."""
        del info
        return self.lens.windows_list

    @kante.django_field(
        description="The fixture this layer renders: the container of the lens. Its geometry is the glTF file in the model's `store`, fetched whole rather than through this API"
    )
    def fixture(self, info: Info) -> Fixture | None:
        """The lens' fixture."""
        return self.lens.fixture

    material_color: list[int] | None = kante.django_field(
        description="One RGBA colour replacing every material of the model, each component 0..255. Null draws the model's own materials as authored"
    )
    wireframe: bool = kante.django_field(
        description="Whether the model is drawn as a wireframe instead of solid surfaces"
    )

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.FIXTURE.value
        )


@kante.django_type(
    models.Layer,
    filters=filters.LayerFilter,
    ordering=order.LayerOrder,
    pagination=True,
    description="A layer that renders a node/edge network -- a traced arbor, a vessel tree, a connectome -- placed and styled in a scene. Its segments are drawn as camera-facing quads rather than GL lines, which is what makes a width in scene units meaningful.",
)
class NetworkLayer(Layer):
    """A layer that renders a node/edge network, placed and styled in a scene."""

    id: auto
    lens: NetworkLens = kante.django_field(
        disable_optimization=True,
        description="The network lens this layer draws through",
    )

    @kante.django_field(description=_CLIP_DESCRIPTION)
    def clip(self, info: Info) -> list[Window]:
        """The lens' windows as a clip box."""
        del info
        return self.lens.windows_list

    @kante.django_field(
        description="The immutable, coordinate-system-anchored network collection this layer renders: the container of the lens. Its nodes and edges are fetched from the collection's Parquet catalog, not through this API"
    )
    def collection(self, info: Info) -> NetworkCollection | None:
        """The lens' collection."""
        return self.lens.network_collection

    material_color: list[int] | None
    line_width: float | None = kante.django_field(
        description="The flat width of every segment, in scene units. A well-defined length only from `placementInvariance` SIMILARITY up. Overridden where `nodeSizeColumn` or `edgeWidthColumn` is set"
    )
    node_size_column: str | None = kante.django_field(
        description="The per-node column giving each node's radius, so a segment tapers between its endpoints -- the shape traced morphology actually has. Wins over `edgeWidthColumn`, being the more specific statement"
    )
    edge_width_column: str | None = kante.django_field(
        description="The per-edge column giving each segment one uniform width. Ignored when `nodeSizeColumn` is set"
    )
    directed: bool = kante.django_field(
        description="Whether the edge direction is drawn, e.g. as arrowheads. A render setting, never a fact about the graph: an edge is always stored source-to-target"
    )
    show_nodes: bool = kante.django_field(
        description="Whether a glyph is drawn at each node as well as the segments between them"
    )
    max_level: int | None
    active_color_by: int | None = kante.django_field(
        description="Which entry of `colorBys` is drawn, as an index into it. Null means the flat `materialColor` is what is drawn"
    )

    @kante.django_field(
        field_name="network_color_bys",
        description="The colourings this layer offers, in the order a picker should show them. A COLUMN or SPARSE entry colours whole objects, already checked reachable; a GRAPH entry colours per node, by a value the collection itself carries, already checked against its manifest. Empty means there is nothing to pick and the material color is the rendering",
    )
    def color_bys(self, info: Info) -> list[NetworkColorBy]:
        """The published picker, rehydrated from its stored dumps."""
        return [
            color_by_models.NetworkColorByModel(**entry)
            for entry in (self.network_color_bys or [])
        ]

    active_filter_bys: list[int] = kante.django_field(
        description="Which entries of `filterBys` are applied, as indices into it. They combine with AND: something is drawn when every active rule keeps it. Empty applies none of them, so everything draws"
    )

    @kante.django_field(
        field_name="network_filter_bys",
        description="The filters this layer offers, in the order a picker should show them. A COLUMN or SPARSE rule keeps or drops whole objects; a GRAPH rule hides individual nodes and segments by a per-node value the collection carries. Empty means nothing is offered and everything draws",
    )
    def filter_bys(self, info: Info) -> list[NetworkFilterBy]:
        """The published filter picker, rehydrated from its stored dumps."""
        return [
            filter_by_models.NetworkFilterByModel(**entry)
            for entry in (self.network_filter_bys or [])
        ]

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        return (
            isinstance(obj, models.Layer) and obj.kind == enums.LayerKind.NETWORK.value
        )


# The aggregate behind the homepage statistics sidebars. It replaces the Image-shaped
# `imagesStats`, which was the only aggregate the schema exposed while ArrayDataset was taking
# over as the primary container -- see `create_stats_type` for the one-query-per-field
# memoization and the org scoping every aggregate goes through.
ArrayDatasetStats, ArrayDatasetStatsResolver = create_stats_type(
    models.ArrayDataset,
    allowed_fields={"pk": "id"},
    allowed_datetime_fields={"created_at": "created_at"},
    filters=filters.ArrayDatasetFilter,
)


def _affine_placement(condensed: "graph_logic.CondensedPlacement") -> AffinePlacement:
    return AffinePlacement(
        matrix=condensed.matrix,
        input_axes=condensed.input_axes,
        output_axes=condensed.output_axes,
        total=condensed.total,
        fields=[
            PlacementField.from_form(axis, form, condensed.input_axes)
            for axis, form in condensed.fields.items()
        ],
    )


def _edge_region(region: dict) -> EdgeRegion:
    return EdgeRegion(
        annotation=strawberry.ID(str(region["annotation"]))
        if "annotation" in region
        else None,
        mask=strawberry.ID(str(region["mask"])) if "mask" in region else None,
        label=region.get("label"),
    )
