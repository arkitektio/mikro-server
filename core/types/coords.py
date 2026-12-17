"""GraphQL types for the coordinate system graph (RFC-5 inspired).

The API ships transformations as **edges** -- ``(input, output, params)`` -- and
leaves the walking to the client. There is deliberately no ``toWorld`` field on
a dataset or a system and no server-side matrix composition: the same dataset
can sit in two scenes under two different registrations, so any single answer
the server gave would be wrong in one of them. The one sanctioned path query
hangs off a *layer* -- ``Layer.pathToWorld`` and ``ImageLayer.levelPaths`` return
ordered lists of :class:`PlacementStep` edges, because a layer belongs to exactly
one scene and so has one destination -- and composing them is still the client's
job. Everything else about a space is asked of the space: its ``registrations``,
its ``placedSystems``, its ``annotations``, its ``inView``.

``Transformation`` is one Django model discriminated by ``kind``, exposed as an
interface whose concrete types unpack ``params`` into typed fields -- the same
shape as ``Layer``. Subtypes reachable only through the interface are *not*
auto-discovered by strawberry and vanish from the SDL without an error, so they
are registered in :data:`transformation_types` and threaded into the schema's
``types=[...]``.
"""

import datetime
from typing import TYPE_CHECKING, Annotated, Union, cast

import kante
import strawberry
from arkitekt_datalayer.types import (
    FabriksStore,
    KonnektionStore,
    KulisseStore,
)
from asgiref.sync import sync_to_async
from django.db.models import Q
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON

from core import enums, filters, models, order, scalars
from core.inputs.coords import BoundingBoxInput, CoordinateInput, RegionInput, at_map
from core.logic import compositions, space_graph
from core.logic import coords as coords_logic
from core.logic import file_link as file_link_logic
from core.logic import graph as graph_logic
from core.types._shared import (
    DESCRIPTORS_DESCRIPTION,
    OrgScoped,
    apply_link_filters,
    build_prescoped_queryset,
    resolve_descriptors,
)
from core.types.auth import Client, ProvenanceEntry, Task, User
from kanne_server import scalars as kanne_scalars

if TYPE_CHECKING:
    # Only for the lazy annotations below (`scenes`, and the owner union's members):
    # importing them at runtime would be a cycle, since both of these modules import
    # this one's CoordinateSystem.
    from core.types.array_dataset import (
        Annotation,
        AnnotationCollection,
        AnnotationLens,
        ArrayDataset,
        ArrayLens,
        CoordinateAnchor,
        DataArray,
        FixtureLens,
        MeshLens,
        NetworkLens,
        Scene,
        SparseLens,
        TableLens,
    )
    from core.types.column_options import ColorByOption
    from core.types.file_link import FileLink
    from core.types.folder import Folder
    from core.types.scalar_dataset import ScalarDataset
    from core.types.sparse_dataset import SparseDataset
    from core.types.table_dataset import TableDataset
    from core.types.visualization import Visualization


@kante.django_type(
    models.Axis,
    filters=filters.AxisFilter,
    pagination=True,
    description="One named, typed dimension of a coordinate system. Its `order` is its index into the array shape",
)
class Axis:
    """One named, typed dimension of a coordinate system."""

    id: auto
    order: int
    name: str
    type: enums.AxisType
    # The kanne Unit scalar, not a free-form string: a unit that pint cannot parse
    # is rejected at the API boundary rather than stored and discovered later by
    # whoever tries to convert with it. Null exactly when the axis holds indices
    # rather than measurements: a dataset's or level's pixel grid, a mesh's voxel
    # grid, a table's INDEX axis. Per-axis on purpose -- kind alone cannot say it,
    # since a table's INTRINSIC space is calibrated exactly when its columns were.
    unit: kanne_scalars.Unit | None
    long_name: str | None
    description: str | None

    @strawberry.field(
        description="The metric group this axis is in: the axes that share one distance with it. What it declared, else 'space' for a SPACE axis, else null -- an axis that shares a distance with nothing. A rotation, a distance and a scene's render axes need one group; a per-axis scale, an offset and an affine map do not"
    )
    def metric_group(self) -> str | None:
        return coords_logic.effective_metric_group(self.type, self.metric_group)


# The container a system hangs off, as one field rather than seven mostly-null ones. Every
# member but MeshCollection lives in a module that imports this one, so each is annotated
# lazily -- the same treatment `CoordinateSystem.scenes` already needs.
#
# The arms mirror `core.logic.graph.CONTAINERS`, which is the list; adding a member there
# without adding it here is how a resident becomes unreturnable.
Resident = Annotated[
    Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")]
    | Annotated["DataArray", strawberry.lazy("core.types.array_dataset")]
    | Annotated["ArrayLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["TableLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["SparseLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["MeshLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["NetworkLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["AnnotationLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["FixtureLens", strawberry.lazy("core.types.array_dataset")]
    | Annotated["MeshCollection", strawberry.lazy("core.types.coords")]
    | Annotated["NetworkCollection", strawberry.lazy("core.types.coords")]
    | Annotated["Fixture", strawberry.lazy("core.types.coords")]
    | Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")]
    | Annotated["AnnotationCollection", strawberry.lazy("core.types.array_dataset")]
    | Annotated["SparseDataset", strawberry.lazy("core.types.sparse_dataset")]
    | Annotated["ScalarDataset", strawberry.lazy("core.types.scalar_dataset")],
    strawberry.union(
        "Resident",
        description="A piece of data living in a coordinate system. Data belongs to a space; the space belongs to nobody",
    ),
]


def _placeable_ids(info: Info, system: models.CoordinateSystem) -> set[int]:
    """The systems placeable in this one, computed once per space per request (:func:`graph_logic.placeable_system_ids_memo`).

    Not routed through `space_graph.for_request`, which also fetches every resident of every
    candidate space -- far more than this needs. Shared with the `placeableIn` filters, so a
    picker asking `placedSystems` beside its candidate lists walks the space once.
    """
    return graph_logic.placeable_system_ids_memo(
        getattr(info.context, "_loaders", None), system
    )


@kante.django_type(
    models.CoordinateSystem,
    filters=filters.CoordinateSystemFilter,
    ordering=order.CoordinateSystemOrder,
    pagination=True,
    description="A named coordinate space: a node in the transformation graph. Its axes are ordered, and that order is the order of the array's dimensions",
)
class CoordinateSystem(OrgScoped):
    """A named coordinate space: a node in the transformation graph."""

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
    name: auto
    axes: list[Axis] = kante.django_field(
        description="The system's axes, in the order the data has them: for a system backed by an array, its store's dimension order; for a table, its coordinate columns as declared. No ordering by type is imposed on either. What matters downstream is that the *spatial* axes are in array order, which is what the render axes are derived from"
    )
    epoch: datetime.datetime | None = kante.django_field(
        description="The wall-clock instant this system's time axis has its origin at: `wall_clock = epoch + t * unit`. A property of the space, not of any composition over it. Meaningful only for a unit-carrying system with a TIME axis (a shared world space); null when the clock is unanchored -- the time axis is still a perfectly composable relative coordinate"
    )
    reference: str | None = kante.django_field(
        description="The frame this space is, by which callers find it again instead of minting a second one: a URI (`nifti:mni152`) names a frame shared by everyone in the organization, a plain key (`stage`) one of `referenceApp`'s own. The spatial counterpart of `epoch`, an identity rather than a value. Null for a space nobody needs to find again"
    )
    reference_app: str | None = kante.django_field(
        description="The identifier of the app an app-scoped `reference` belongs to; null for a URI reference, which belongs to nobody"
    )
    scenes: list[Annotated["Scene", strawberry.lazy("core.types.array_dataset")]] = (
        kante.django_field(
            filters=filters.SceneFilter,
            ordering=order.SceneOrder,
            pagination=True,
            description="The scenes that compose over this system as their world. A SHARED space lists every scene sharing it and outlives each of them: a scene adopts a space, never owns it, and deleting a scene never deletes the space. The inverse of `Scene.worldCoordinateSystem`",
        )
    )

    @kante.django_field(
        description=(
            "Everything laid out over this system as its world, of every kind: its scenes, then its charts. The inverse of `Visualization.worldCoordinateSystem`. "
            "Unpaginated -- for a filtered or paged list of one kind, ask `scenes` here or the top-level `charts`"
        )
    )
    def visualizations(
        self, info: Info
    ) -> list[Annotated["Visualization", strawberry.lazy("core.types.visualization")]]:
        """The compositions over this space, kind by kind in registration order, oldest first within a kind."""
        # Read off the registry, so a composition from another app is listed without this
        # module naming it -- the way the delete refusal and the orphan sweep learn of it.
        return [
            row
            for composition in compositions.compositions()
            for row in build_prescoped_queryset(
                info, getattr(self, composition.world_relation).all()
            ).order_by("pk")
        ]

    provenance_entries: list[ProvenanceEntry] = kante.django_field(
        description="Provenance entries for this coordinate system: who created it, and every subsequent change"
    )
    created_at: datetime.datetime

    @kante.django_field(
        prefetch_related=["axes"],
        description=(
            "Whether this is a physical space: every axis carries a unit (a calibration, a stage frame, a world). False for a unitless index space -- a pixel grid, a pyramid "
            "level, a lens grid -- and for a space with no axes. `a.u.` counts as a unit. The same rule `CoordinateSystemFilter.physical` filters by"
        ),
    )
    def physical(self, info: Info) -> bool:
        """Every axis has a unit."""
        axes = list(self.axes.all())
        return bool(axes) and all(axis.unit for axis in axes)

    @kante.django_field(
        description=(
            "Every physical space this space reaches with the edges, each by its best route and with the size one step along each axis measures there, canonical first -- "
            "ranked as `ArrayLens.voxelSizes` ranks them (the weakest validity on the route, then fewest hops), so a calibration several steps away is found. Empty for a "
            "space that is itself physical, or that reaches none"
        )
    )
    def voxel_sizes(self, info: Info) -> list["VoxelSize"]:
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
            for calibration in graph_logic.system_calibrations(self)
        ]

    # Nullable: the creator FK is SET_NULL, so a system outlives the user who made it.
    creator: User | None

    # What replaced `kind`. A space used to be labelled by which container pointed back at
    # it -- INTRINSIC, ARRAY, PHYSICAL, SHARED -- but the honest question about a space is
    # what data lives in it, and that is a list rather than an enum. A space nothing lives in
    # is a pure reference frame: a world, an atlas.
    @kante.django_field(
        prefetch_related=list(graph_logic.RESIDENT_RELATIONS),
        description=(
            "The data living in this space. Empty for a pure reference frame -- a world, an atlas -- which is what a space with no residents *is*; there is no separate "
            "kind to consult. Several residents may share one space: a dataset's own pyramid levels live in its grid, and a hundred tiles acquired on one stage can be "
            "registered into one stage frame. A container appears once: its whole lens is the container's handle, not a second resident, so only the lenses that select "
            "something are listed beside it"
        ),
    )
    def residents(self, info: Info) -> list[Resident]:
        """Everything whose `coordinateSystem` is this one, outermost container first; a whole lens is its container and is not listed twice."""
        return [
            resident
            for relation in graph_logic.RESIDENT_RELATIONS
            for resident in getattr(self, relation).all()
            if not (isinstance(resident, models.Lens) and resident.is_whole)
        ]

    # This used to hang off `Scene`, where its own description conceded it was a property of
    # the space rather than of the scene. Unprefetchable: `Transformation.input`/`output` are
    # `related_name="+"`, so there is no reverse accessor to prefetch and asking a list of
    # systems for their registrations is one query each.
    @kante.django_field(
        description=(
            "Every edge landing in this space -- the claims that place something here. They belong to the space, so every scene composing over this system sees the same "
            "list, each entry unique for its data-tree, and `layers.pathToWorld` searches exactly these plus the datasets' own facts. On a shared world these are the "
            "registrations a client authored; on a container's own grid they are the lens crops and derived children that land in it. Composing the matrices stays the "
            "client's job. Not filtered by kind, so a table's own system also lists the FIELD edge of any mask keying it -- that one places nothing (a FIELD has no "
            "inverse, so no path walks it backwards); it is a dereference, and `attributePlans` is what reads it"
        ),
    )
    def registrations(self, info: Info) -> list["Transformation"]:
        """The edges into this space."""
        return list(models.Transformation.objects.filter(output=self.pk).order_by("pk"))

    # `Scene.coordinateSystems` used to answer this, from a closure the scene built over its
    # world's edges alone -- which under-reported (a placed dataset's physical space, its
    # pyramid grids and its derived children were reachable and never listed) and
    # over-reported (an unregistered layer's own systems were seeded and never removed).
    # There is one correct implementation, it belongs to the space, and this is it.
    @kante.django_field(
        description=(
            "Every space whose data can be composed here: those reaching this one across steps that compose into one affine map, walking the transformation edges. Composed, not merely connected -- a space reaching this one only across a FIELD relates to it by the values of an array and yields no matrix to draw with, so it is not here. The same set the `placeableIn` "
            "filters answer from, so a picker and a layer mutation cannot disagree. Distinct from `coordinateGraph`, which walks the undirected *neighbourhood* -- this is "
            "directed, and asks who can get in"
        ),
    )
    def placed_systems(self, info: Info) -> list["CoordinateSystem"]:
        """The spaces with an affinely composable path into this one; see `graph_logic.placeable_system_ids_in`."""
        # The residents come along: a plain list is opaque to the optimizer, so a client
        # selecting `residents` would otherwise pay six reverse queries per space.
        return list(
            models.CoordinateSystem.objects.filter(
                pk__in=_placeable_ids(info, self)
            ).prefetch_related(*graph_logic.RESIDENT_RELATIONS)
        )

    @kante.django_field(
        description=(
            "The annotations drawn in a space that can reach this one. Reachability, not containment: an annotation belongs to a collection, and outlives every scene "
            "composing over this space. A property of the space rather than of any scene over it, which is why it hangs off the system -- ask it of a scene as "
            "`worldCoordinateSystem { annotations }`"
        ),
    )
    def annotations(
        self, info: Info
    ) -> list[Annotated["Annotation", strawberry.lazy("core.types.array_dataset")]]:
        """The annotations whose collection's system can reach this space."""
        # A collection's own system hangs one edge off whatever it is drawn over, and that
        # edge lands *in* the placeable set rather than being part of it -- so a collection
        # also counts when any of its (non-UNMAPPABLE) edges lands in a placeable space.
        placeable = _placeable_ids(info, self)
        anchored = (
            models.Transformation.objects.filter(
                input__annotation_collections__isnull=False, output__in=placeable
            )
            .exclude(kind=enums.TransformKind.UNMAPPABLE.value)
            .values_list("input_id", flat=True)
        )
        return list(
            models.Annotation.objects.filter(
                Q(collection__coordinate_system__in=placeable)
                | Q(collection__coordinate_system__in=anchored)
            ).select_related("collection__coordinate_system")
        )

    @kante.django_field(
        prefetch_related=["axes"],
        description=(
            "Which registered sources are in view of an axis-aligned region asked in *this* system's coordinates, each with its extent here, the path of edges that places "
            "it, and its in-view coordinate anchors. The field hangs off the coordinate system because the system IS the frame the region is written in -- there is no "
            "ambient world to be wrong about, and no camera: a region is a box, and projecting a frustum into one is the client's job. `region` names a leading prefix of "
            "this system's axes and says nothing about the rest, so a 2D box asked of a 4D space constrains only its first two axes. Sources the server cannot bound (a "
            "mesh collection's vertices and a table's rows live in Parquet it never opens) come back with an empty `extent` and an `extentState` saying why, rather than "
            "being culled -- refusing to bound something is not the same as knowing it is out of view. Nothing is stored: the extent is composed per request from the "
            "shapes and the edges, so refining a registration moves everything that looks through it and no cached box can disagree. A source registered per index -- a "
            "per-channel or per-timepoint correction -- comes back with `extentState: CONDITIONAL` and no extent unless you pass `at`: it is genuinely in the space, but "
            "which box it occupies depends on the coordinate. Individual annotations are out of "
            "scope; selecting those needs the region pulled back into their frame, and this server composes forward only"
        ),
    )
    def in_view(
        self,
        info: Info,
        region: BoundingBoxInput,
        at: list[CoordinateInput] | None = None,
        within: list[RegionInput] | None = None,
    ) -> list["SourcePlacement"]:
        """The sources whose extent meets a region asked in this system; see `core.logic.space_graph`."""
        graph = space_graph.for_request(info, self)
        keyed = space_graph.region_from_bounds(self, region.min, region.max)
        # Anchors are thousands of rows on a long timelapse, so they are resolved only when
        # the selection set actually names them.
        wants_anchors = any(
            field.name == "anchors"
            for selection in info.selected_fields
            for field in selection.selections
            if hasattr(field, "name")
        )

        placements = []
        for hit in graph.in_view(
            keyed, with_anchors=wants_anchors, at=at_map(at, within)
        ):
            path = [
                PlacementStep(transformation=edge, inverted=inverted)
                for edge, inverted in hit.path
            ]
            extent = [
                AxisExtent(axis=axis, min=bounds[0], max=bounds[1])
                for axis, bounds in (hit.extent or {}).items()
            ]
            placements.append(
                SourcePlacement(
                    source=hit.source.container,
                    system=hit.source.system,
                    extent=extent,
                    extent_state=enums.ExtentState(hit.extent_state),
                    invariance=enums.TransformInvariance(
                        graph_logic.weakest_invariance(
                            graph_logic.invariance_of(edge) for edge, _ in hit.path
                        )
                    ),
                    validity=enums.PlacementValidity(
                        graph_logic.weakest_validity(
                            edge.validity for edge, _ in hit.path
                        )
                    ),
                    path=path,
                    anchors=hit.anchors,
                )
            )
        return placements

    # The read half of the staleness comparison: geometry records what the chain was when it
    # was authored (`Annotation.createdWithTransforms`), and this is what the chain is now.
    # Both readings come from `graph_logic.transform_version`, which counts the edges' history
    # rows -- derived on demand rather than denormalized, because a refinement anywhere on the
    # chain would otherwise have to fan out and rewrite every system below it, and one of those
    # writes would eventually be missed.
    @kante.django_field(
        description=(
            "How many times the transformation chain from this system down to its dataset's intrinsic pixel space has been written, as it stands now. Compare it with an "
            "annotation's `createdWithTransforms` to detect staleness: the two agreeing means the geometry was authored against the chain still in force, and them differing "
            "means an edge on the path has been written since. Only the comparison is meaningful -- the number counts history rows, so it also moves when an edge is merely "
            "renamed, which errs towards recomputing a box that did not need it rather than trusting one that did. 0 for a system that IS an intrinsic space, or one with no "
            "path down to pixels (a unit-carrying or shared space -- its coordinates are meaningful on their own). Provenance only: it never takes part in resolving a coordinate"
        ),
    )
    def transform_version(self, info: Info) -> int:
        """The current chain version, the counterpart to `Annotation.createdWithTransforms`."""
        return graph_logic.transform_version(self)


@strawberry.type(description="Where along one axis a transformation applies")
class Selector:
    """One axis name and one discrete index on it."""

    axis: str = strawberry.field(
        description="The axis of the input system this edge is scoped to"
    )
    index: int = strawberry.field(
        description="The position along that axis at which this map holds"
    )


@strawberry.type(description="The boundary an edge holds inside")
class EdgeRegion:
    annotation: strawberry.ID | None = strawberry.field(
        description="The area annotation bounding the edge"
    )
    mask: strawberry.ID | None = strawberry.field(
        description="The label mask bounding the edge"
    )
    label: int | None = strawberry.field(
        description="With `mask`: the label whose pixels the edge holds on"
    )


@strawberry.type(
    description="One shape a derivation edge names, and the label value it became"
)
class DerivationShape:
    """A member of a derivation edge into a drawing space."""

    annotation: (
        Annotated["Annotation", strawberry.lazy("core.types.array_dataset")] | None
    ) = strawberry.field(description="The shape; null once it is deleted")
    label: int | None = strawberry.field(
        description="The value the shape's voxels carry in the derived data; null when the data was only computed along or within it"
    )


@kante.django_interface(
    models.Transformation,
    description="A directed edge of the coordinate graph, mapping `input` to `output`. Direction is always forward. The concrete kind (Scale, Translation, Affine, Sequence, ...) carries the parameters",
)
class Transformation(OrgScoped):
    """A directed edge of the coordinate graph, mapping `input` to `output`."""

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
    kind: enums.TransformKind
    name: str | None

    # Resolved and joined, not left to the optimizer. `CoordinateSystem` is org-scoped (it has
    # a `get_queryset`), and for such a type the optimizer turns a plain FK into
    # `Prefetch("input", queryset=<scoped>)`. The axis fields below hint `input__axes` as a
    # string, and Django refuses one lookup seen with two querysets -- "'input' lookup was
    # already seen with a different queryset" -- which is what broke every pyramid level's
    # `toParent.transformations`. The scoping is redundant here anyway: the endpoint is
    # reached through an edge the request already read scoped, and an edge never spans
    # organizations. `select_related` keeps it one join; the axes ride the same hint.
    @kante.django_field(
        select_related=["input"],
        prefetch_related=["input__axes"],
        description="The system this edge maps from",
    )
    def input(self, info: Info) -> CoordinateSystem:
        """The input system."""
        return self.input

    @kante.django_field(
        select_related=["output"],
        prefetch_related=["output__axes"],
        description="The system this edge maps to",
    )
    def output(self, info: Info) -> CoordinateSystem:
        """The output system."""
        return self.output

    # A field, not a column. Every write to this edge already leaves a history row through
    # `provenance`, so counting them answers "has this been rewritten since you last looked"
    # without a counter that a writer can forget to bump -- and only `updateTransformation`
    # ever remembered to. The cache-key contract clients are given
    # (`docs/attribute-plans-api.md`: refetch a plan when any `(id, version)` on it changes)
    # is unchanged: a fresh edge reads 1, and every subsequent write moves it.
    #
    # Prefetched rather than counted per row: a plan query asks for this on its edge and on
    # every step of its path, which is a query each without the hint.
    @kante.django_field(
        prefetch_related=["provenance_entries"],
        description=(
            "How many times this edge has been written, counting the row that created it -- so a new edge reads 1. Only comparison is meaningful: this and the edge's `id` "
            "together are the cache key for anything derived from the edge, and a change means refetch. It counts the same provenance rows `provenanceEntries` lists, so the "
            "audit trail and the token cannot disagree; a rename moves it too, which errs towards refetching something that did not change rather than trusting something that did"
        ),
    )
    def version(self, info: Info) -> int:
        """How many times this edge has been written, read off its provenance."""
        # `getattr`, because the annotation above declares the *GraphQL* field's type while
        # `self` here is the Django row, where the same name is the history manager. Reading
        # it through the manager is what lets the prefetch hint above serve this.
        return len(self.provenance_entries.all())

    validity: enums.PlacementValidity = kante.django_field(
        description="How much this map is actually known: VALIDATED for a map the server derived (or one someone checked), INFERRED for numbers read from metadata, MANUAL for an authored registration, UNKNOWN for one its author marked as a guess. A layer's validity is the weakest edge on its path to world"
    )

    @kante.field(
        description=(
            "Where along one axis this edge applies, or null for an edge that holds everywhere -- which is almost every edge. "
            'A per-channel correction is scoped to {axis: "c", index: 2}; several such edges over one axis are one piecewise map. '
            "A path query crosses a scoped edge only when it fixes that coordinate with `at`"
        )
    )
    def selector(self, info: Info) -> Selector | None:
        """The edge's per-index scope, unpacked from the stored JSON."""
        stored = self.selector  # type: ignore[attr-defined]
        if not stored or "region" in stored:
            return None
        return Selector(axis=stored["axis"], index=stored["index"])

    @kante.field(
        description=(
            "Where in the input system this edge holds, or null when it is not bounded by a region: an area annotation, or one label of a mask. "
            "A path query crosses a bounded edge only when it stands inside with `within`"
        )
    )
    def region(self, info: Info) -> EdgeRegion | None:
        stored = (self.selector or {}).get("region")  # type: ignore[attr-defined]
        if not stored:
            return None
        return EdgeRegion(
            annotation=strawberry.ID(str(stored["annotation"]))
            if "annotation" in stored
            else None,
            mask=strawberry.ID(str(stored["mask"])) if "mask" in stored else None,
            label=stored.get("label"),
        )

    origin: enums.Origin = kante.django_field(
        description="(derivation edges) COMPUTED: a function made the child from this source. JUDGED: a person did, looking at it. Every derivation edge of one child says the same"
    )
    role: str | None = kante.django_field(
        description="(derivation edges) The part the source played, in the word of the app that says so (`creatorClient`): `traced_on`, `corrected`. Nothing acts on it. Null when unsaid"
    )
    value_relation: enums.ValueRelation | None = kante.django_field(
        description="(derivation edges) What the operation this edge records did to the *values*, orthogonal to `kind`: IDENTICAL (a crop -- statistics transfer), TRANSFORMED (a deconvolution -- same quantity, new numbers), CATEGORIZED (a threshold -- values became labels, and a bootstrapped scene renders the data as a label map). Null when unstated, and never present on a registration -- values do not cross a claim between spaces"
    )

    @kante.django_field(
        prefetch_related=["shapes__annotation"],
        description=(
            "(derivation edges into an annotation collection's space) The shapes this data was computed from: the ROI a crop was cut to, the path an image was straightened "
            "along (no label), or the shapes whose ids a label map carries (each with its label). Empty on every other edge. A record of the act and no part of the map"
        ),
    )
    def shapes(self, info: Info) -> list[DerivationShape]:
        """The shapes this edge names, in label order."""
        members = sorted(
            self.shapes.all(),  # type: ignore[attr-defined]
            key=lambda member: (member.label is None, member.label or 0, member.pk),
        )
        return [
            DerivationShape(annotation=member.annotation, label=member.label)
            for member in members
        ]

    # On the interface, so every concrete kind inherits it: an edge is refined in place
    # (`updateTransformation`), which makes this the *only* place the previous states of a
    # placement exist. It is also what `CoordinateSystem.transformVersion` counts, so the
    # audit trail and the staleness token are one record rather than two that can disagree.
    provenance_entries: list[ProvenanceEntry] = kante.django_field(
        description="Provenance entries for this edge: who authored it, and every refinement since. A refinement rewrites the edge in place, so this audit trail is where the placement's earlier states live -- and counting these rows along a chain is what `CoordinateSystem.transformVersion` reports"
    )
    created_at: datetime.datetime
    creator: User | None

    # Optimizer *hints*, not a relation-selecting get_queryset (the interface's only narrows
    # by organization): the axis lists are derived from the
    # endpoints' axes, so those have to ride along with the edge. Passing them as hints
    # lets the optimizer merge them into the queryset it is already building; replacing
    # the queryset instead would throw away the caller's prefetch (the endpoints' axes
    # arrive prefetched, and re-querying them per edge is the N+1 this whole field is
    # meant to spare the client).
    @kante.django_field(
        prefetch_related=["input__axes", "output__axes"],
        description="The names of the input axes this edge's parameters are ordered by. `scale`, `translation` and the columns of `affine` follow this order -- which is the input system's axis order, NOT the reading layer's axis names, and the two differ often enough that indexing the arrays against them silently misplaces them. A BY_DIMENSION's are its parts' input axes, in part order; an axis it does not name is one it says nothing about",
    )
    def input_axes(self, info: Info) -> list[str]:
        """The axis order this edge's parameters are written in, on the input side."""
        return graph_logic.edge_axis_names(self, "input")

    @kante.django_field(
        prefetch_related=["input__axes", "output__axes"],
        description="The names of the output axes this edge produces. A BY_DIMENSION's are its parts' output axes, in part order: placing a (c,y,x) dataset into a (t,z,y,x) world names y and x, and says nothing about t and z",
    )
    def output_axes(self, info: Info) -> list[str]:
        """The axis order this edge's parameters are written in, on the output side."""
        return graph_logic.edge_axis_names(self, "output")

    # Derived, never stored: a column here would be free to contradict `params`, and `params`
    # would be right -- the same principle that makes `CoordinateSystem.kind` read its owner
    # FKs. `kind`, `params` and `steps` are local columns on the row, so this costs no query.
    @kante.django_field(
        description=(
            "Which geometric properties survive this edge's map, derived from `kind`: ISOMETRY (distances, angles and areas all transfer), SIMILARITY (angles and length ratios "
            "transfer, absolute lengths scale by one common factor), AFFINE (parallelism and area ratios transfer, angles and distances do not), DIFFEOMORPHIC (topology at best, "
            "and only locally -- the Jacobian varies with position), NONE (nothing corresponds). A SEQUENCE is the weakest of its steps, a BY_DIMENSION reads the map it carries. Stated by "
            "kind, never by inspecting the numbers: an AFFINE edge reads AFFINE even when its matrix happens to be rigid, because separating those needs an SVD. A layer's "
            "`placementInvariance` is the minimum of this over its whole path to world"
        ),
    )
    def invariance(self, info: Info) -> enums.TransformInvariance:
        """The invariance class of this edge's map; see `graph_logic.invariance_of`."""
        return enums.TransformInvariance(graph_logic.invariance_of(self))

    @kante.django_field(
        description=(
            "Who this edge keeps, from the owners of its two ends (a specimen at a time, a setup, an atlas): WITHIN one owner, MOUNTING, NORMALIZING, "
            "CROSSWALK, or ACROSS two specimens. An end with no owner (a grid, a lens) sits in the other's frame, so placements and derivations are WITHIN. "
            "Null for a key. Stored: set on save and when an end's owner changes"
        ),
    )
    def frame_relation(self, info: Info) -> enums.FrameRelation | None:
        value = cast(models.Transformation, self).frame_relation
        return enums.FrameRelation(value) if value else None


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="The identity map: input and output coordinates are the same",
)
class IdentityTransformation(Transformation):
    """The identity map: input and output coordinates are the same."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.IDENTITY.value
        )


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A per-axis multiplication, with one entry per input axis",
)
class ScaleTransformation(Transformation):
    """A per-axis multiplication, with one entry per input axis."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.SCALE.value
        )

    @kante.django_field(
        description="The per-axis scale factors, in the axis order of the input system, expressed in the units of the output system's axes (dimensionless between pixel systems, e.g. within a pyramid). Absolute, not relative to another level"
    )
    def scale(self, info: Info) -> list[float]:
        """The per-axis scale factors."""
        return self.params.get("scale", [])


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A per-axis offset, with one entry per input axis",
)
class TranslationTransformation(Transformation):
    """A per-axis offset, with one entry per input axis."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.TRANSLATION.value
        )

    @kante.django_field(
        description="The per-axis offsets, in the axis order of the input system"
    )
    def translation(self, info: Info) -> list[float]:
        """The per-axis offsets."""
        return self.params.get("translation", [])


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A general affine map, given as an M x (N+1) matrix with rows outermost",
)
class AffineTransformation(Transformation):
    """A general affine map, given as an M x (N+1) matrix with rows outermost."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.AFFINE.value
        )

    @kante.django_field(
        description="The affine matrix, M x (N+1), rows outermost. The last column is the translation"
    )
    def affine(self, info: Info) -> list[list[float]]:
        """The affine matrix."""
        return self.params.get("affine", [])


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A rotation, given as an orthonormal matrix",
)
class RotationTransformation(Transformation):
    """A rotation, given as an orthonormal matrix."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.ROTATION.value
        )

    @kante.django_field(description="The rotation matrix")
    def affine(self, info: Info) -> list[list[float]]:
        """The rotation matrix."""
        return self.params.get("affine", [])


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A permutation of axes, mapping each input axis to an output axis by name",
)
class MapAxisTransformation(Transformation):
    """A permutation of axes, mapping each input axis to an output axis by name."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.MAP_AXIS.value
        )

    @kante.django_field(
        description="The names of the input axes, positionally matched to `outputAxes`"
    )
    def input_axes(self, info: Info) -> list[str]:
        """The input axis names."""
        return self.input_axes or []

    @kante.django_field(
        description="The names of the output axes, positionally matched to `inputAxes`"
    )
    def output_axes(self, info: Info) -> list[str]:
        """The output axis names."""
        return self.output_axes or []


@kante.type(
    description=(
        "One step of a SEQUENCE transformation: a kind and its parameters, in the axis order of the sequence's input. A step is not an edge -- it has no endpoints, no id and no history "
        "of its own -- so it is read here and refined nowhere: the sequence is the ingest's statement of a crop or a pyramid level, derived from the data's own shapes"
    )
)
class TransformationStep:
    """One step of a sequence: a kind and the parameters that kind reads."""

    kind: enums.TransformKind = strawberry.field(
        description="The kind of this step, which fixes which of the parameters below is read"
    )
    scale: list[float] = strawberry.field(
        description="(SCALE) The per-axis factors, in the axis order of the sequence's input; empty on any other kind"
    )
    translation: list[float] = strawberry.field(
        description="(TRANSLATION) The per-axis offsets, in the axis order of the sequence's input; empty on any other kind"
    )
    affine: list[list[float]] = strawberry.field(
        description="(AFFINE / ROTATION) The matrix, M x (N+1), rows outermost; empty on any other kind"
    )
    reason: str | None = strawberry.field(
        description="(UNMAPPABLE) Why nothing corresponds, if the author said"
    )

    @classmethod
    def from_steps(cls, steps: list[dict], info: Info) -> list["TransformationStep"]:
        """The stored steps (`Transformation.steps`) as this type."""
        return [
            cls(
                kind=enums.TransformKind(step["kind"]),
                scale=(step.get("params") or {}).get("scale") or [],
                translation=(step.get("params") or {}).get("translation") or [],
                affine=(step.get("params") or {}).get("affine") or [],
                reason=(step.get("params") or {}).get("reason"),
            )
            for step in steps
        ]


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="An ordered composition of steps, applied first to last: one edge, carrying its map as `steps`. The ingest writes one for a stepped lens and for a downsampled pyramid level (a scale, then the half-voxel translation)",
)
class SequenceTransformation(Transformation):
    """An ordered composition of steps, applied first to last: one edge carrying its map."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.SEQUENCE.value
        )

    @kante.django_field(
        description="The steps, applied first to last, each in the axis order of this edge's input. Composing them is composing the edge"
    )
    def steps(self, info: Info) -> list[TransformationStep]:
        """The sequence's steps, read off the row."""
        return TransformationStep.from_steps(self.steps or [], info)


@strawberry.type(
    description=(
        "The array a FIELD part reads, as its writer declared it. `values` says what the numbers are -- SCALAR (one value: a time, an id), COORDINATE (positions) or "
        "DISPLACEMENT (offsets) -- `spatial` whether it gives a SPACE axis (it bends straight lines, so drawing it needs the field evaluated), and `dereference` whether "
        "its values are ids keying the rows of a table rather than positions"
    )
)
class FieldPart:
    """A FIELD part's array and what its values are."""

    field: "CoordinateSystem" = strawberry.field(
        description="The coordinate system of the array whose values are the map. Equal to the edge's `input` when the array's own pixels are the map, as for a label mask"
    )
    unit: str | None = strawberry.field(
        description="The unit of the values, when stated; they are converted into the output axes' unit when read"
    )
    min: float | None = strawberry.field(
        description="The smallest value, as declared by the writer"
    )
    max: float | None = strawberry.field(
        description="The largest value, as declared by the writer"
    )
    values: str = strawberry.field(
        description="What the numbers are: SCALAR, COORDINATE or DISPLACEMENT"
    )
    spatial: bool = strawberry.field(
        description="Whether it gives a SPACE axis: no matrix states such a map"
    )
    dereference: bool = strawberry.field(
        description="Whether its values are ids keying the rows of a table, so it places nothing"
    )


@strawberry.type(
    description="One part of a BY_DIMENSION: its own input axes onto its own output axes, by one kind. Each kind fills only its own field: `scale`, `translation`, `affine`, or `field` for a FIELD"
)
class TransformationPart:
    """One BY_DIMENSION part, as stored."""

    kind: enums.PartKind = strawberry.field(description="How this part maps its axes")
    input_axes: list[str] = strawberry.field(
        description="The input axes this part maps; for a FIELD, the axes its array is read along, in the array's own order"
    )
    output_axes: list[str] = strawberry.field(
        description="The output axes they map onto; for a FIELD, the axes its values give, in value-axis order"
    )
    scale: list[float] = strawberry.field(
        description="(SCALE) One factor per input axis of the part; empty on any other kind"
    )
    translation: list[float] = strawberry.field(
        description="(TRANSLATION) One offset per input axis of the part; empty on any other kind"
    )
    affine: list[list[float]] = strawberry.field(
        description="(AFFINE, ROTATION) One row per output axis, one column per input axis plus the offset; empty on any other kind"
    )
    field: FieldPart | None = strawberry.field(
        description="(FIELD) The array whose values are the map; null on any other kind"
    )
    constant: list[int] = strawberry.field(
        default_factory=list,
        description="(CONSTANT) The id per output axis every input point keys; empty on any other kind",
    )

    @classmethod
    def from_edge(
        cls, edge: models.Transformation, info: Info
    ) -> list["TransformationPart"]:
        """The stored parts as this type, their arrays read once and scoped as any system read is."""
        ids = [
            part["field"]
            for part in edge.parts or []
            if part.get("field") not in (None, "self")
        ]
        systems = (
            {
                system.pk: system
                for system in build_prescoped_queryset(
                    info, models.CoordinateSystem.objects.filter(pk__in=ids)
                )
            }
            if ids
            else {}
        )
        parts = []
        for part in edge.parts or []:
            params = part.get("params") or {}
            field = None
            if part.get("kind") == enums.PartKind.FIELD.value:
                system = (
                    edge.input
                    if part.get("field") == "self"
                    else systems.get(part.get("field"))
                )
                if system is not None:
                    field = FieldPart(
                        field=system,
                        unit=params.get("unit"),
                        min=params.get("min"),
                        max=params.get("max"),
                        values=params.get("values") or "SCALAR",
                        spatial=bool(params.get("spatial")),
                        dereference=bool(params.get("dereference")),
                    )
            parts.append(
                cls(
                    kind=enums.PartKind(part["kind"]),
                    input_axes=list(part.get("input_axes") or []),
                    output_axes=list(part.get("output_axes") or []),
                    scale=params.get("scale") or [],
                    translation=params.get("translation") or [],
                    affine=params.get("affine") or [],
                    field=field,
                    constant=params.get("constant") or [],
                )
            )
        return parts


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description=(
        "Parts side by side, each mapping its own input axes onto its own output axes by one kind -- a pixel size on (y, x), the instants of each frame read from an array on t, "
        "a label mask's ids. Disjoint on both sides, so every axis has one map. An axis no part names is one the edge says nothing about: nothing passes through implicitly, "
        "which is how a registration crosses a rank boundary -- a (c,y,x) dataset placed into a (t,z,y,x) world names y and x and says nothing about c, t and z. `inputAxes` "
        "and `outputAxes` are the parts' axes, in part order"
    ),
)
class ByDimensionTransformation(Transformation):
    """Parts side by side over named axes."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.BY_DIMENSION.value
        )

    @kante.django_field(
        only=["parts", "input"],
        description="The parts, in order: each maps its own axes by one kind",
    )
    def parts(self, info: Info) -> list[TransformationPart]:
        """The edge's parts."""
        return TransformationPart.from_edge(self, info)


@kante.django_type(
    models.Transformation,
    filters=filters.TransformationFilter,
    pagination=True,
    description="A declared NON-correspondence: the two systems are related -- one was computed from the other -- and no point of either maps to a point of the other. It has no parameters, no rank and no matrix, and no placement search will walk it, in either direction. This is what a per-object measurement table's relation to the image it was measured from looks like",
)
class UnmappableTransformation(Transformation):
    """A declared non-correspondence: related spaces, and no map between them."""

    id: auto

    @classmethod
    def is_type_of(cls, obj: object, info: Info) -> bool:
        """Discriminate on the model's `kind` column.

        The model check comes first: `_entities` resolves the `_Entity` union by
        asking every member, so this also sees rows of other models."""
        return (
            isinstance(obj, models.Transformation)
            and obj.kind == enums.TransformKind.UNMAPPABLE.value
        )

    @kante.django_field(
        description="Why the geometry does not survive, if the author said. Purely descriptive: the kind is what the graph acts on, and an absent reason does not make the edge any less of a statement"
    )
    def reason(self, info: Info) -> str | None:
        """Why nothing corresponds."""
        return self.params.get("reason")


@strawberry.type(
    description="How far one step along a lens axis reaches in a physical space: the voxel size along that axis"
)
class AxisVoxelSize:
    """One lens axis' voxel size in one physical space."""

    axis: str = strawberry.field(description="The lens axis")
    size: float = strawberry.field(
        description="How far one step along it reaches, in `unit`. A stepped lens' step is its own: `step: 2` reaches twice its dataset's voxel"
    )
    unit: str = strawberry.field(
        description="The unit of `size`: the unit of the physical axis it mostly lands on"
    )
    type: enums.AxisType = strawberry.field(
        description="That physical axis' kind. A calibration scales a time step or a spectral bin as well; a voxel's spatial size is the SPACE entries"
    )
    physical_axis: str = strawberry.field(
        description="The physical axis it mostly lands on"
    )

    @classmethod
    def of(cls, size: "graph_logic.AxisVoxelSize") -> "AxisVoxelSize":
        return cls(
            axis=size.axis,
            size=size.size,
            unit=size.unit,
            type=enums.AxisType(size.type),
            physical_axis=size.physical_axis,
        )


@strawberry.type(
    description=(
        "A lens' voxel size in one physical space it reaches with the edges: one of the first spaces on its way whose axes all carry units, by the best route there. "
        "Several can be reached and they can disagree -- an imported pixel size and a later calibration -- so each is listed, and exactly one is `canonical`: the best by "
        "the ranking placements use (the weakest `validity` on the route, highest first; then fewest hops; then the oldest edges). So a MANUAL calibration outranks the "
        "INFERRED one a converter read from the file, and a VALIDATED one outranks both. Nothing about it is stored: the edges decide"
    )
)
class VoxelSize:
    """A lens' voxel size in one physical space."""

    # Resolved by the caller, inside its own (thread-wrapped) resolver, like `PlacementField.field`.
    system: CoordinateSystem = strawberry.field(description="The physical space")
    axes: list[AxisVoxelSize] = strawberry.field(
        description="One entry per lens axis the route scales, in the lens' axis order. An axis in `a.u.` is not listed: it measures nothing"
    )
    canonical: bool = strawberry.field(
        description="Whether this is the lens' one voxel size, the one `ArrayLens.voxelSize` answers"
    )
    validity: enums.PlacementValidity = strawberry.field(
        description="The weakest validity on the route: the first thing the ranking compares"
    )
    hops: int = strawberry.field(
        description="How many edges the route takes, from the lens' own space"
    )
    problem: str | None = strawberry.field(
        description="Why this route cannot be a calibration -- it relates a SPACE axis to another kind of axis, measures space in arbitrary units, or does not compose -- or null. A route with a problem is never canonical"
    )
    route: list[Transformation] = strawberry.field(
        description="The edges of the route, from the lens' own space to this one"
    )


@kante.type(
    description="One step of a placement path: a transformation edge, plus whether it is traversed against its stored direction. Each step carries its own map, its own `validity` and its own `invariance`, which is what this shape is for -- a client that only wants the composed answer should ask the layer for `asAffine` instead of composing these itself"
)
class PlacementStep:
    """One step of a placement path: an edge, and the direction it is walked in."""

    transformation: models.Transformation = strawberry.field(
        description="The transformation edge this step walks along",
        graphql_type=Transformation,
    )
    inverted: bool = strawberry.field(
        description="True when the edge is traversed output-to-input, so its map must be inverted before composing. Only ever set on a step that has an inverse -- a rank-changing edge and a warp field are never offered backwards"
    )


@kante.type(
    description=(
        "A whole placement path composed into one affine map, labelled with the axes it is written over. `matrix` is M x (N+1) with rows outermost -- the same layout an "
        "AffineTransformation's `affine` uses -- its columns in `inputAxes` order and its last column the translation. **`outputAxes` names only the destination axes the path "
        "actually constrains**: a (c,y,x) dataset registered on (y,x) into a (t,z,y,x) world gets two rows, not four, because the registration says nothing about t and z and a "
        "zero row there would pin the data at their origin rather than leave it unstated. `total` is whether the map covers every destination axis"
    )
)
class AffinePlacement:
    """One placement path condensed into a single affine map, over named axes."""

    matrix: list[list[float]] = strawberry.field(
        description="The composed map, M x (N+1), rows outermost. One row per axis in `outputAxes`, one column per axis in `inputAxes`, plus a final translation column"
    )
    input_axes: list[str] = strawberry.field(
        description="The axes the matrix's columns are in, which is the layer's own source coordinate system's axis order"
    )
    output_axes: list[str] = strawberry.field(
        description="The destination axes the matrix's rows are in, in the world's own axis order. An axis the path says nothing about has no row at all"
    )
    total: bool = strawberry.field(
        description="Whether `outputAxes` and `fields` together cover every axis of the destination space. False for a partial registration -- an honest map over the axes it names, and silence about the rest"
    )
    fields: list["PlacementField"] = strawberry.field(
        default_factory=list,
        description="The destination axes given by an array's values rather than by a row of `matrix`: the time of each frame of an event-triggered movie, the positions a warp field gives. An axis is in `outputAxes` or here, never both",
    )


@strawberry.type(
    description="One region of a layer placed per region: the boundary, the edge that holds inside it, and the map that edge gives"
)
class RegionPlacement:
    region: EdgeRegion = strawberry.field(description="The boundary")
    transformation: "Transformation" = strawberry.field(
        description="The edge that holds inside the boundary"
    )
    as_affine: AffinePlacement | None = strawberry.field(
        description="The layer's placement standing inside the region: `asAffine(within:)`"
    )
    box_min: list[float] | None = strawberry.field(
        description="The boundary's box, lower corner, in `boxSystem` (an annotation's bounding box). Null for a mask label"
    )
    box_max: list[float] | None = strawberry.field(
        description="The boundary's box, upper corner, in `boxSystem`"
    )
    box_system: strawberry.ID | None = strawberry.field(
        description="The coordinate system the box is in: draw the layer clipped to it when it is the layer's dataset grid"
    )


@strawberry.type(
    description=(
        "One destination axis of a placement given by an array's values: the world coordinate of a source position `x` (a vector over `AffinePlacement.inputAxes`) is "
        "`scale * field[inner · x](component) + base · x`, where `field` is the array of `dataset`, read at the fractional position each row of `inner` gives, one row per "
        "axis the array is indexed by, and `component` picks the value-axis position of a vector field (null for a scalar one). `inner` and `base` rows hold one "
        "coefficient per source axis and a final constant. `base` is the constant offset for a positions field and adds the source position for a DISPLACEMENT field. "
        "The array's values are the positions of the sample *centres*; between samples the map interpolates linearly, so a fractional index (a pyramid level's) is still a "
        "position. The server never reads the values: fetch the array and evaluate it. A field read along one source axis -- a lookup, the time of each frame -- also "
        "states `inputAxis`, `innerScale` and `innerOffset`, and its values strictly increase, so it can be inverted by binary search"
    )
)
class PlacementField:
    """One destination axis of a composed placement given by a field."""

    output_axis: str = strawberry.field(
        description="The destination axis this field gives"
    )
    inner: list[list[float]] = strawberry.field(
        description="Source position to array position: one row per axis the array is indexed by, one coefficient per source axis plus a constant"
    )
    base: list[float] = strawberry.field(
        description="The affine part added to the scaled value: one coefficient per source axis plus a constant. Zero coefficients unless the field holds DISPLACEMENT offsets"
    )
    component: int | None = strawberry.field(
        description="The value-axis position of a vector field (COORDINATE or DISPLACEMENT) this axis reads; null for a scalar field"
    )
    scale: float = strawberry.field(
        description="Array value to destination coordinate: the factor, including the unit conversion from the array's values"
    )
    offset: float = strawberry.field(
        description="Array value to destination coordinate: the constant, `base`'s last entry"
    )
    input_axis: str | None = strawberry.field(
        description="For a field read along one source axis -- a lookup: that axis. Null otherwise"
    )
    inner_scale: float | None = strawberry.field(
        description="For a lookup: source index to array index, the factor"
    )
    inner_offset: float | None = strawberry.field(
        description="For a lookup: source index to array index, the offset"
    )
    # Resolved by the caller, inside its own (thread-wrapped) resolver: a plain strawberry
    # resolver here runs in the async loop and may not touch the ORM.
    field: CoordinateSystem = strawberry.field(
        description="The coordinate system of the array whose values are the map"
    )
    dataset: (
        Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")] | None
    ) = strawberry.field(
        description="The dataset whose values are the map. Read its level-0 store to evaluate the field"
    )

    @classmethod
    def from_form(
        cls, axis: str, form: coords_logic.FieldForm, source_axes: list[str]
    ) -> "PlacementField":
        """One composed field as the wire type. Queries: call it from a sync resolver."""
        field = models.CoordinateSystem.objects.get(pk=form.field)
        single = form.single_term()
        return cls(
            output_axis=axis,
            inner=[[*row.coefficients, row.constant] for row in form.inner],
            base=[*form.base.coefficients, form.base.constant],
            component=form.component,
            scale=form.scale,
            offset=form.base.constant,
            input_axis=source_axes[single[0]] if single else None,
            inner_scale=single[1] if single else None,
            inner_offset=single[2] if single else None,
            field=field,
            dataset=graph_logic.system_dataset(field),
        )


@kante.type(
    description="Where points of a source land on a lens -- an annotation's vertices, a dataset's voxels: the route from the source's space to the lens' space, and that route composed"
)
class LensPlacement:
    """A source placed on a lens."""

    columns: list[str] = strawberry.field(
        description="The source axes a point carries, in order: an annotation's vertex components (its `coordinates` give the pinned rest), or every axis of a dataset"
    )
    path: list[PlacementStep] = strawberry.field(
        description="Forward into the nearest space both reach, then back out to the lens. Empty when the source lives in the lens' own space"
    )
    validity: enums.PlacementValidity = strawberry.field(
        description="The weakest validity on the path"
    )
    affine: AffinePlacement | None = strawberry.field(
        description="The path composed: columns in the source space's axis order, rows in the lens'. Null exactly when `problem` says why"
    )
    problem: str | None = strawberry.field(
        default=None,
        description="Why the path does not compose (a singular step walked backwards, a key), naming the edge",
    )

    @classmethod
    def of(cls, placed: "space_graph.Placement | None") -> "LensPlacement | None":
        """The wire form of a route, composed. Queries: call it from a sync resolver."""
        if placed is None:
            return None
        affine, problem = None, None
        stuck = next(
            (
                edge
                for edge, inverted in placed.path
                if inverted and not graph_logic.is_reverse_traversable(edge)
            ),
            None,
        )
        try:
            if stuck is not None:
                raise coords_logic.NonAffineTransformError(
                    f"transformation {stuck.pk} ({stuck.kind}) has no inverse to walk back to the lens"
                )
            condensed = graph_logic.condense_path(
                placed.path,
                source_axes=placed.source_axes,
                destination_axes=placed.destination_axes,
            )
            affine = AffinePlacement(
                matrix=condensed.matrix,
                input_axes=condensed.input_axes,
                output_axes=condensed.output_axes,
                total=condensed.total,
                fields=[
                    PlacementField.from_form(axis, form, condensed.input_axes)
                    for axis, form in condensed.fields.items()
                ],
            )
        except coords_logic.NonAffineTransformError as error:
            problem = str(error)
        return cls(
            columns=placed.columns,
            path=[
                PlacementStep(transformation=edge, inverted=inverted)
                for edge, inverted in placed.path
            ],
            validity=enums.PlacementValidity(
                graph_logic.weakest_validity(edge.validity for edge, _ in placed.path)
            ),
            affine=affine,
            problem=problem,
        )


@kante.type(
    description="One axis of a source's extent: the range it occupies along a single named axis of the queried coordinate system"
)
class AxisExtent:
    """One axis of an extent. An axis a source does not constrain has no entry at all."""

    axis: str = strawberry.field(
        description="The name of the axis, as it is named on the queried coordinate system"
    )
    min: float = strawberry.field(
        description="The lower bound along this axis, inclusive"
    )
    max: float = strawberry.field(
        description="The upper bound along this axis, inclusive"
    )


InViewSource = Annotated[
    # `Union[...]`, not `X | Y`: typing caches unions by their members regardless of order,
    # so `|` here hands `FileLinkContainer` (the same four types) this order in the SDL.
    Union[  # noqa: UP007 -- see above
        Annotated["ArrayDataset", strawberry.lazy("core.types.array_dataset")],
        # Lazy even though it is defined in this module: it is defined *below* this union,
        # and the alternative is moving a type to satisfy an import order.
        Annotated["MeshCollection", strawberry.lazy("core.types.coords")],
        Annotated["TableDataset", strawberry.lazy("core.types.table_dataset")],
        Annotated["AnnotationCollection", strawberry.lazy("core.types.array_dataset")],
    ],
    strawberry.union(
        "InViewSource",
        description=(
            "A container registered into a coordinate system: the data that can be in view of a region asked in it. Deliberately narrower than `residents` -- a pyramid "
            "level and a lens are systems *of* a dataset rather than separate things in the space, and including them would return the same data several times"
        ),
    ),
]


@kante.type(
    description="One source in view of a region: where it sits in the queried coordinate system, how it got there, and which of its coordinate anchors are in view"
)
class SourcePlacement:
    """One container in view of a region asked in a coordinate system."""

    source: InViewSource = strawberry.field(
        description="The container in view: an array dataset, a mesh collection, a table dataset or an annotation collection"
    )
    system: CoordinateSystem = strawberry.field(
        description=(
            "The source's own coordinate system that `extent` is anchored at and `path` starts from -- its pixel grid, its lens crop, or its collection's space. Which one it "
            "is follows from where the registration into the queried system actually attaches, which is what keeps the walk running forward"
        )
    )
    extent: list[AxisExtent] = strawberry.field(
        description=(
            "The source's axis-aligned extent in the queried system's coordinates, one entry per axis it constrains -- and only those. Usually a proper subset: a (c,y,x) "
            "dataset registered onto the (y,x) of a (t,z,y,x) world is a slab, extended along t and z, and an entry there would be a number nothing measured. Empty when "
            "`extentState` is not KNOWN"
        )
    )
    extent_state: enums.ExtentState = strawberry.field(
        description="Whether the server can state this source's extent, and if not, why not. An empty `extent` alone would conflate a Parquet the server never reads with a warp field on the path"
    )
    invariance: enums.TransformInvariance = strawberry.field(
        description="Which geometric properties survive the walk from this source's data into the queried system: the weakest edge on `path`. The classes nest, so a composition belongs to the weakest group any of its factors belongs to"
    )
    validity: enums.PlacementValidity = strawberry.field(
        description="How much this placement is actually known: the weakest edge on `path`. VALIDATED for a source that already IS the queried system, a placement exact by construction"
    )
    path: list[PlacementStep] = strawberry.field(
        description="The ordered edges from `system` into the queried system, in stored direction with the inversions flagged. Empty when the source's own system IS the queried system. The server returns the steps; composing them stays the client's job, exactly as for `Layer.pathToWorld`"
    )
    anchors: list[
        Annotated["CoordinateAnchor", strawberry.lazy("core.types.array_dataset")]
    ] = strawberry.field(
        description=(
            "The source's coordinate anchors whose slab overlaps the region. An anchor pins some axes and is global along every axis it omits. For an array dataset the slab is one voxel "
            "wide where it pins and the container's full extent where it does not; for a table or a sparse dataset a pin is one position of a coordinate column, and an omitted axis is "
            "unbounded, since the server holds no extent for a table. A mesh, network or annotation collection carries no anchors and reports none"
        )
    )


@kante.type(
    description="The connected component of the coordinate graph around one system: every coordinate system it relates to, and every edge between them. Reachability is undirected -- an edge pointing *into* the system you started from (the edge into a physical space, say) relates to it just as much as one pointing out -- but every edge is returned in its true stored direction, so composing a path is still the client's job and still needs the inversions flagged"
)
class CoordinateGraph:
    """The subgraph reachable from one coordinate system, edges included."""

    root: CoordinateSystem = strawberry.field(
        description="The coordinate system the walk started from"
    )
    systems: list[CoordinateSystem] = strawberry.field(
        description="Every coordinate system reachable from the root, the root included, ordered by ID"
    )
    transformations: list[Transformation] = strawberry.field(
        description="Every edge with both endpoints in `systems`, ordered by ID. A SEQUENCE's steps are part of their edge, not edges of their own"
    )


@kante.type(
    description=(
        "The provenance component around one piece of data: every container it was computed from or that was computed from it, transitively, and the derivation edges between "
        "them. The lineage counterpart of `coordinateGraph`, and the difference is which edges are *walked*: that one crosses every edge touching a space, so a registration "
        "pulls in everything else registered into the same world -- the neighbourhood, not the provenance. This crosses derivation edges only, in both directions, because "
        "asking a source what came out of it and asking a product what went into it are the same graph read from two ends"
    )
)
class LineageGraph:
    """The derivation component around one container: its ancestors, its descendants, and the edges."""

    root: CoordinateSystem = strawberry.field(
        description="The coordinate system the walk started from. Its container is the node the graph is centred on"
    )
    nodes: list[Resident] = strawberry.field(
        description=(
            "Every container in the component, the root's own included, ordered by kind and then by ID. Containers rather than spaces: a lineage is a story about data, and a "
            "dataset's pixel grid, its pyramid levels and its lenses are one node in it rather than three. Empty when the root space belongs to no container -- a world was "
            "computed from nothing and nothing was computed from it"
        )
    )
    edges: list[Transformation] = strawberry.field(
        description=(
            "Every derivation edge with both containers in `nodes`, ordered by ID. Stored direction throughout -- child to source -- so the arrow points the way provenance "
            "reads. **Kind-blind**: an UNMAPPABLE edge is here, and is the point of the kind existing, since 'this came from that and the geometry did not survive' is exactly "
            "how a measurement table hangs off the mask it was measured from. Filter on `kind` for the chain that actually places things; a registration is never here at all"
        )
    )


@kante.django_type(
    models.MeshCollection,
    filters=filters.MeshCollectionFilter,
    pagination=True,
    description="An immutable collection of meshes, stored as one fabriks prefix. Ask its `store` for an access grant and query the Parquet directly (e.g. with DuckDB) rather than paginating meshes through GraphQL",
)
class MeshCollection(OrgScoped):
    """An immutable collection of meshes, backed by Parquet stores rather than rows."""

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
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="The lenses over this mesh collection, oldest first: its whole lens and every window someone has cut. `windowed: true` keeps the windows, `windowed: false` the whole lens, which is also `fullLens`"
    )
    def lenses(
        self, info: Info, windowed: bool | None = None
    ) -> list[Annotated["MeshLens", strawberry.lazy("core.types.array_dataset")]]:
        """The container's lenses, optionally only the windowed or only the whole one."""
        lenses = self.lenses.order_by("pk")
        if windowed is None:
            return list(lenses)
        return list(
            lenses.exclude(windows=[]) if windowed else lenses.filter(windows=[])
        )

    @kante.django_field(
        description="The lens that selects this whole mesh collection: what a viewer opens for it, and the handle to pass wherever a `Lens` is asked for and all of it is meant. Every mesh collection is created with one"
    )
    def full_lens(
        self, info: Info
    ) -> Annotated["MeshLens", strawberry.lazy("core.types.array_dataset")] | None:
        """The whole lens over this container."""
        return self.lenses.filter(windows=[]).order_by("pk").first()

    folder: Annotated["Folder", strawberry.lazy("core.types.folder")] | None = (
        kante.django_field(
            description="The folder this mesh collection is filed in. Organisational only: it says where a user keeps this collection, never where the meshes sit in space -- that is `coordinateSystem` and the edges out of it"
        )
    )

    @kante.django_field(
        description=(
            "The files this mesh collection was converted from -- the CZI a converter read to write these arrays, named per series. **Read this alongside `derivedFrom`, not instead of "
            "it**: `derivedFrom` says which *data* this was computed from and relates two coordinate systems, while this says which *bytes* it was read out of and relates to no "
            "space at all, because a file has none. Both can be non-empty and complete"
        ),
        prefetch_related=["file_links__file"],
    )
    def source_files(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming a file this mesh collection was produced from."""
        return apply_link_filters(
            file_link_logic.links_for(self, enums.FileLinkDirectionChoices.SOURCE),
            filters,
            info,
        )

    @kante.django_field(
        description="The files written out of this mesh collection: an OME-TIFF export, a rendered snapshot registered as a file. The mirror of `sourceFiles`",
        prefetch_related=["file_links__file"],
    )
    def exports(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """The links naming a file written out of this mesh collection."""
        return apply_link_filters(
            file_link_logic.links_for(self, enums.FileLinkDirectionChoices.RENDITION),
            filters,
            info,
        )

    id: auto
    name: str | None

    @kante.django_field(
        select_related=["store"],
        description="What to call this collection: its name, or its store's key when it has none",
    )
    def label(self, info: Info) -> str:
        """The collection's label."""
        return self.label

    @kante.django_field(
        select_related=["store"],
        description="The format version this collection's store conforms to, read off the store's manifest and namespaced (`fabriks/1`). Null while the store has not been read",
    )
    def spec_version(self, info: Info) -> str | None:
        """The store's format version, namespaced."""
        return self.spec_version

    # The collection's OWN system, not the dataset's. It used to borrow the source's,
    # which forced the vertices to be exactly in that pixel grid; `derivedFrom` is where
    # the relation now lives, and it can say something a borrowed system could not.
    coordinate_system: CoordinateSystem = kante.django_field(
        description="The coordinate system the collection's vertices are expressed in. The collection owns it; `derivedFrom` relates it to the data the meshes were extracted from"
    )
    # A store, not a URL: it carries the datalayer access grant the client needs to read it, and
    # it is organization-scoped. A bare URL would sit outside the datalayer entirely -- nothing
    # would sign it and nothing would own it.
    store: FabriksStore = kante.django_field(
        description=(
            "The **fabriks store** holding this collection: one prefix with `fabriks.json`, both catalogs and every octree level. Ask it for a single access grant and you can read all of it -- "
            "the manifest, the indexes and the geometry. Its `grid` and `encoding` were read from that manifest rather than declared through this API, so they describe what was actually "
            "written. Never null: a collection whose bytes are not addressable is not a collection"
        )
    )

    @kante.django_field(
        description="The octree grid, as read from the store's manifest. Its `cellSize` is in voxels, one size per vertex component -- the same order the catalog's bbox columns use, which is not necessarily the coordinate system's axis order"
    )
    def grid(self, info: Info) -> scalars.Any:
        """The octree grid."""
        return self.grid

    @kante.django_field(
        description="The geometry encoding: how positions, normals and indices are quantized and compressed"
    )
    def encoding(self, info: Info) -> scalars.Any:
        """The geometry encoding."""
        return self.encoding

    @kante.django_field(
        description=(
            "Every column this collection's objects can be coloured or filtered by, with the control each one's role admits -- the same set `createMeshLayer(colorBys:)` and `filterBys` accept. The "
            "nested form of the `colorByOptions` root query, which is where the search, narrowing and paging live; this one hands back the whole list. It walks the coordinate graph once per "
            "collection, so read it on a collection, not across a page of them"
        )
    )
    def color_by_options(
        self, info: Info, max_join_depth: int = 1
    ) -> list[Annotated["ColorByOption", strawberry.lazy("core.types.column_options")]]:
        """The picker's candidates, built by the one function the write path validates against."""
        from core.queries.column_options import color_by_options as resolve_options

        return resolve_options(
            info, strawberry.ID(str(self.pk)), max_join_depth=max_join_depth
        )

    @kante.django_field(
        description="Every edge from this collection's space back into data the meshes were extracted from, in declared order -- the first is the primary parent, the one that places it. An identity when the meshes are in that grid as-is, a scale when they came off a downsampled one, UNMAPPABLE where the lineage is recorded but no geometry is claimed. Empty for a mesh derived from no data at all. The same relation a derived dataset's `derivedFrom` records"
    )
    def derived_from(self, info: Info) -> list["Transformation"]:
        """The edges relating this collection's space to the ones it came from."""
        system = getattr(self, "coordinate_system", None)
        return graph_logic.collection_derivation_edges(system) if system else []


@strawberry.type(
    description=(
        "One object of a mesh collection: a row of its object catalog, not a row here -- the meshes live in the collection's Parquet store. What the data computed from "
        "that one surface hangs off (a MESH_OBJECT derivation). Asked for with `meshObject(collection:, object:)`"
    )
)
class MeshObject:
    """One object of a mesh collection, by its catalog id."""

    object_id: int = strawberry.field(
        description="The object's id in the collection's object catalog: what a picked mesh reports"
    )
    _collection: strawberry.Private["models.MeshCollection"]

    @strawberry.field(
        description="`<collection>:<object>`: a stable handle, unique across collections"
    )
    def id(self) -> strawberry.ID:
        """The collection and the object, together."""
        return strawberry.ID(f"{self._collection.pk}:{self.object_id}")

    @strawberry.field(description="The mesh collection the object belongs to")
    def collection(self) -> "MeshCollection":
        """The owning collection."""
        return self._collection

    @strawberry.field(
        description=(
            "Everything computed from this one object: the data whose `derivedFrom` named it as a MESH_OBJECT source. The object-level twin of "
            "`Annotation.derivedResidents`, kind-blind like it. These are listed on the collection's own lineage too: an object is part of its collection"
        )
    )
    async def derived_residents(self, info: Info) -> list[Resident]:
        """Every container with a derivation edge naming this object."""
        # A plain strawberry type, not a django one: its ORM read leaves the event loop itself.
        return await sync_to_async(graph_logic.mesh_object_derived_containers)(
            self._collection, self.object_id
        )

    @strawberry.field(
        description="How many containers `derivedResidents` lists: a count for a card, without loading what they are"
    )
    async def derived_residents_count(self, info: Info) -> int:
        """The number of containers derived from this object."""
        return len(
            await sync_to_async(graph_logic.mesh_object_derived_containers)(
                self._collection, self.object_id
            )
        )


@kante.django_type(
    models.NetworkCollection,
    filters=filters.NetworkCollectionFilter,
    pagination=True,
    description="An immutable collection of networks, stored as one konnektion prefix. Ask its `store` for an access grant and query the Parquet directly (e.g. with DuckDB) rather than paginating nodes through GraphQL",
)
class NetworkCollection(OrgScoped):
    """An immutable collection of node/edge networks, backed by Parquet stores rather than rows."""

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
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="The lenses over this network collection, oldest first: its whole lens and every window someone has cut. `windowed: true` keeps the windows, `windowed: false` the whole lens, which is also `fullLens`"
    )
    def lenses(
        self, info: Info, windowed: bool | None = None
    ) -> list[Annotated["NetworkLens", strawberry.lazy("core.types.array_dataset")]]:
        """The container's lenses, optionally only the windowed or only the whole one."""
        lenses = self.lenses.order_by("pk")
        if windowed is None:
            return list(lenses)
        return list(
            lenses.exclude(windows=[]) if windowed else lenses.filter(windows=[])
        )

    @kante.django_field(
        description="The lens that selects this whole network collection: what a viewer opens for it, and the handle to pass wherever a `Lens` is asked for and all of it is meant. Every network collection is created with one"
    )
    def full_lens(
        self, info: Info
    ) -> Annotated["NetworkLens", strawberry.lazy("core.types.array_dataset")] | None:
        """The whole lens over this container."""
        return self.lenses.filter(windows=[]).order_by("pk").first()

    folder: Annotated["Folder", strawberry.lazy("core.types.folder")] | None = (
        kante.django_field(
            description="The folder this network collection is filed in. Organisational only: it says where a user keeps this collection, never where the networks sit in space -- that is `coordinateSystem` and the edges out of it"
        )
    )

    @kante.django_field(
        description=(
            "The files this network collection was converted from -- the CZI a converter read to write these arrays, named per series. **Read this alongside `derivedFrom`, not instead of "
            "it**: `derivedFrom` says which *data* this was computed from and relates two coordinate systems, while this says which *bytes* it was read out of and relates to no "
            "space at all, because a file has none. Both can be non-empty and complete"
        ),
    )
    def source_files(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """None: ``FileLink`` has no network collection column.

        ``createNetworkCollection`` refuses ``sourceFiles`` (``file_link.container_field``)
        and no export kind names a network collection, so there is never a link to answer.
        """
        del info, filters
        return []

    @kante.django_field(
        description="The files written out of this network collection: an OME-TIFF export, a rendered snapshot registered as a file. The mirror of `sourceFiles`",
    )
    def exports(
        self, info: Info, filters: filters.FileLinkFilter | None = strawberry.UNSET
    ) -> list[Annotated["FileLink", strawberry.lazy("core.types.file_link")]]:
        """None, as for ``sourceFiles``: no link names a network collection."""
        del info, filters
        return []

    id: auto
    name: str | None

    @kante.django_field(
        select_related=["store"],
        description="What to call this collection: its name, or its store's key when it has none",
    )
    def label(self, info: Info) -> str:
        """The collection's label."""
        return self.label

    @kante.django_field(
        select_related=["store"],
        description="The format version this collection's store conforms to, read off the store's manifest and namespaced (`konnektion/1`). Null while the store has not been read",
    )
    def spec_version(self, info: Info) -> str | None:
        """The store's format version, namespaced."""
        return self.spec_version

    # The collection's OWN system, not the dataset's. It used to borrow the source's,
    # which forced the node positions to be exactly in that pixel grid; `derivedFrom` is where
    # the relation now lives, and it can say something a borrowed system could not.
    coordinate_system: CoordinateSystem = kante.django_field(
        description="The coordinate system the collection's node positions are expressed in. The collection owns it; `derivedFrom` relates it to the data the network was traced in"
    )
    # A store, not a URL: it carries the datalayer access grant the client needs to read it, and
    # it is organization-scoped. A bare URL would sit outside the datalayer entirely -- nothing
    # would sign it and nothing would own it.
    store: KonnektionStore = kante.django_field(
        description=(
            "The **konnektion store** holding this collection: one prefix with `konnektion.json`, both catalogs and every octree level. Ask it for a single access grant and you can read all of it -- "
            "the manifest, the indexes and the geometry. Its `grid` and `encoding` were read from that manifest rather than declared through this API, so they describe what was actually "
            "written. Never null: a collection whose bytes are not addressable is not a collection"
        )
    )

    @kante.django_field(
        description="The octree grid, as read from the store's manifest. Its `cellSize` is in voxels, one size per position component -- the same order the catalog's bbox columns use, which is not necessarily the coordinate system's axis order"
    )
    def grid(self, info: Info) -> scalars.Any:
        """The octree grid."""
        return self.grid

    @kante.django_field(
        description="The geometry encoding: how positions, edges, node ids, radii and ghosts are quantized and compressed, and which coarsening operations each level ran"
    )
    def encoding(self, info: Info) -> scalars.Any:
        """The geometry encoding."""
        return self.encoding

    @kante.django_field(
        description=(
            "Everything a layer over this collection can be coloured or filtered by -- the same set `createNetworkLayer(colorBys:)` and `filterBys` accept. The graph attributes the collection "
            "itself carries come first (Strahler order, degree, depth, component, a stored radius, a writer's own column -- per node), then every reachable table column and sparse slice (per "
            "object). The nested form of the `networkColorByOptions` root query, which is where the search, narrowing and paging live; this one hands back the whole list. It walks the coordinate "
            "graph once per collection, so read it on a collection, not across a page of them"
        )
    )
    def color_by_options(
        self, info: Info, max_join_depth: int = 1
    ) -> list[Annotated["ColorByOption", strawberry.lazy("core.types.column_options")]]:
        """The picker's candidates, built by the one function the write path validates against.

        Through the *network* resolver, emphatically: this used to delegate to the mesh-rooted
        root query with a network pk, which looked the id up in the wrong table -- DoesNotExist
        when no mesh row shared it, and silently another collection's options when one did.
        """
        from core.queries.column_options import (
            network_color_by_options as resolve_options,
        )

        return resolve_options(
            info, strawberry.ID(str(self.pk)), max_join_depth=max_join_depth
        )

    @kante.django_field(
        description="Every edge from this collection's space back into data the network was traced in, in declared order -- the first is the primary parent, the one that places it. An identity when the network is in that grid as-is, a scale when it was traced on a downsampled one, UNMAPPABLE where the lineage is recorded but no geometry is claimed. Empty for a network derived from no data at all. The same relation a derived dataset's `derivedFrom` records"
    )
    def derived_from(self, info: Info) -> list["Transformation"]:
        """The edges relating this collection's space to the ones it came from."""
        system = getattr(self, "coordinate_system", None)
        return graph_logic.collection_derivation_edges(system) if system else []


@kante.django_type(
    models.Fixture,
    filters=filters.FixtureFilter,
    pagination=True,
    description="A piece of hardware around the sample -- a coverslip, a dish, a holder -- stored as one binary glTF. Ask its `store` for an `accessGrant` and load the file whole; its space's axes carry the units its vertices are in",
)
class Fixture(OrgScoped):
    """A fixture, backed by one glTF file rather than rows."""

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
    created_through: Task | None = kante.django_field(
        description="The task it was made through, if any"
    )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="The lenses over this model, oldest first: its whole lens and every clip box someone has cut. `windowed: true` keeps the clip boxes, `windowed: false` the whole lens, which is also `fullLens`"
    )
    def lenses(
        self, info: Info, windowed: bool | None = None
    ) -> list[Annotated["FixtureLens", strawberry.lazy("core.types.array_dataset")]]:
        """The model's lenses, optionally only the windowed or only the whole one."""
        lenses = self.lenses.order_by("pk")
        if windowed is None:
            return list(lenses)
        return list(
            lenses.exclude(windows=[]) if windowed else lenses.filter(windows=[])
        )

    @kante.django_field(
        description="The lens that selects this whole model: what a layer draws through, and the handle to pass wherever a `Lens` is asked for. Every model is created with one"
    )
    def full_lens(
        self, info: Info
    ) -> Annotated["FixtureLens", strawberry.lazy("core.types.array_dataset")] | None:
        """The whole lens over this model."""
        return self.lenses.filter(windows=[]).order_by("pk").first()

    folder: Annotated["Folder", strawberry.lazy("core.types.folder")] | None = (
        kante.django_field(
            description="The folder this model is filed in. Organisational only: it says where a user keeps the model, never where it sits in space -- that is `coordinateSystem` and the edges out of it"
        )
    )

    id: auto
    name: str | None
    created_at: datetime.datetime = kante.django_field(
        description="When the model was registered"
    )

    @kante.django_field(
        select_related=["store"],
        description="What to call this model: its name, or its file's original name when it has none",
    )
    def label(self, info: Info) -> str:
        """The model's label."""
        return self.label

    coordinate_system: CoordinateSystem = kante.django_field(
        description="The unit-carrying coordinate system the model's vertices are expressed in. Its axes carry the unit the exporter wrote, so an IDENTITY registration into a micrometre world converts by the units"
    )
    store: KulisseStore = kante.django_field(
        description="The kulisse store holding the model: one self-contained binary glTF and what it says about itself (nodes, joints, bounds). Ask it for an `accessGrant` and fetch the file whole: a viewer loads a model in one request"
    )

    @kante.django_field(
        description="The model's axis-aligned bounding box in its own space, as `{min: [x, y, z], max: [x, y, z]}` in the axes' order and unit, read from the file's accessor bounds at registration. Null when the file declares none"
    )
    def bounds(self, info: Info) -> scalars.Any | None:
        """The stored box."""
        return self.bounds

    @kante.django_field(
        description="Every edge from this model's space back into data it was made from, in declared order. Usually empty: a model of hardware derives from nothing and is placed by a registration instead"
    )
    def derived_from(self, info: Info) -> list["Transformation"]:
        """The edges relating this model's space to the ones it came from."""
        system = getattr(self, "coordinate_system", None)
        return graph_logic.collection_derivation_edges(system) if system else []


# Subtypes reachable only through the Transformation interface are not
# auto-discovered by strawberry: without this list they are silently dropped from
# the SDL, with no error at import and no error at query time -- the field simply
# is not there. Mirrors core/types/layers.py.
transformation_types = [
    IdentityTransformation,
    ScaleTransformation,
    TranslationTransformation,
    AffineTransformation,
    RotationTransformation,
    MapAxisTransformation,
    SequenceTransformation,
    ByDimensionTransformation,
    UnmappableTransformation,
]
