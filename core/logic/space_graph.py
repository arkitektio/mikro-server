"""One shared space's slice of the coordinate graph, fetched once and searched in memory.

The space-rooted twin of :mod:`core.logic.scene_graph`. Both compose the same
:class:`core.logic.edge_universe.EdgeUniverse`; what differs is the seeds and the question.
A scene's graph seeds from its layers and asks "where does this layer sit"; this one seeds
from every resident of every space placeable here and asks "what is in here at all". A space
needs no scene to answer that, and two scenes over one space get the same answer -- because
registrations are a property of the space and nothing here consults a scene.

**Everything composes forward.** There is no matrix inverse in this codebase and there is
not going to be one here. A source is anchored at the system that actually carries its
registration, so the walk runs *with* the edges rather than against them; the rare edge
authored backwards yields a null extent with a state saying so, rather than a number nobody
computed.

**Nothing is stored.** A per-(source, space) box would be a cache that goes stale the
moment anyone refines a registration, and this repo already carries that bug once
(``Annotation.bbox_cube`` against ``created_with_transforms``, whose bulk recompute is
documented as a separate operation that does not exist). The extent is derived per request
from the shapes and the edges, which cannot disagree with themselves.

**An extent is partial, and that is the point.** Composing at one fixed rank is right
inside a dataset and wrong across a registration: a (c,y,x) dataset registered onto the
(y,x) of a (z,y,x) world is a *slab*, extended along z. The extent names the axes it
constrains and stays silent about the rest, because a number written for z would cull the
dataset out of every view it is really in.
"""

import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TypeVar

from authentikate.models import Organization
from django.db.models import Q
from kante.types import Info

from core import enums, models
from core.logic import coords as coords_logic
from core.logic import edge_universe, graph_cache
from core.logic import graph as graph_logic
from core.logic.organization import organization_row

#: Where a `SpaceGraph` memo lives on the request context, keyed by space pk.
_LOADER_KEY = "space_graphs"
T = TypeVar("T")
_MEETING_KEY = "meeting_spaces"
_REACHABLE_KEY = "reachable_lens_ids"


@dataclass(frozen=True)
class Source:
    """One container registered into the space, and the system its registration is anchored at."""

    container: object
    system: "models.CoordinateSystem"
    dataset_id: int | None
    #: The fact-tree node this source searches from. Distinct from ``dataset_id``, which is
    #: the *array dataset* whose shapes and anchors are read below and is None for a
    #: collection: a mesh collection is its own container and searches from itself.
    container_key: tuple | None


@dataclass(frozen=True)
class Hit:
    """One source in view: where it is, how it got there, and which of its anchors are in view."""

    source: Source
    extent: dict[str, list[float]] | None
    extent_state: str
    path: list[tuple["models.Transformation", bool]]
    anchors: list["models.CoordinateAnchor"]


def _resident_box(
    resident: object, shapes: dict[int, list[int]]
) -> tuple[list[float], list[float]] | None:
    """A resident's extent in the space it lives in, half-open around the voxel centre.

    Asked of the **data**, not of the space -- a space has no extent of its own, and under
    residence several residents may share one. A shape ``S`` spans ``[-0.5, S - 0.5]``, the
    convention :func:`coords.vectors_bbox` encodes. Through a resized level's edge (its
    half-voxel translation) level 1's ``[-0.5, 31.5]`` maps onto level 0's ``[-0.5, 63.5]``,
    the same box; a level built by trimmed halvings truthfully maps onto less of it, and a
    strided one onto a box shifted half a level-0 voxel back -- each level's own edge says which.

    None where the server holds no geometry: a mesh collection's vertices and a table's rows
    are in Parquet it never opens. A windowed lens is bounded exactly where its windows bound
    it -- the box has infinities elsewhere, which :func:`coords.bounded_axes` retires once the
    box is in the space -- so a window over a table the server cannot bound still has an
    extent on the axes the window names.
    """
    if isinstance(resident, models.Lens) and not isinstance(resident, models.ArrayLens):
        names = [axis.name for axis in resident.coordinate_system.axes.all()]
        return coords_logic.window_box(names, resident.windows_list)
    if isinstance(resident, models.ArrayLens):
        # In the lens' own space, with the voxels a step skips left out of the box. The lens'
        # system carries its dataset's axes (prefetched with the residents) and `shapes` the
        # level-0 shape, so this costs no query.
        dataset_shape = shapes.get(resident.dataset_id) or []
        names = [axis.name for axis in resident.coordinate_system.axes.all()]
        if not dataset_shape or len(names) != len(dataset_shape):
            return None
        return coords_logic.lens_voxel_box(dataset_shape, names, resident.slices_list)
    elif isinstance(resident, models.DataArray):
        shape = resident.shape
    elif isinstance(resident, models.ArrayDataset):
        shape = shapes.get(resident.pk) or []
    else:
        return None

    if not shape:
        return None
    return [-0.5] * len(shape), [float(size) - 0.5 for size in shape]


class SpaceGraph:
    """Every source registered into one space, with the edges that place them, fetched up front."""

    def __init__(
        self,
        space: "models.CoordinateSystem",
        *,
        organization: Organization | None,
        loaders: dict | None = None,
    ) -> None:
        """Fetch the space's residents, then the edge universe rooted at the space."""
        self.space = space
        self.organization = organization

        # The space itself stays a candidate: when data lives directly in it -- a scene rooted
        # on a dataset's own grid -- that data is in view of itself, with an empty path.
        self._candidate_ids = graph_logic.placeable_system_ids_in(space)

        # **Fetch the residents, not the spaces.** Residence puts `coordinate_system_id` on
        # the data row, so asking "what lives in these spaces" is one indexed `IN` per data
        # model over rows that carry their own shape and dataset -- where the ownership model
        # had to fetch the spaces and then follow seven FKs back out of them.
        #
        # This is the one place an organization has to be honoured, and the reason the whole
        # universe below is scoped too: what escapes to a client here is whole *containers*,
        # and a shared space can have co-tenants whose data this request may not see.
        self._residents: list[object] = []
        if self._candidate_ids:
            for model in (container.model for container in graph_logic.CONTAINERS):
                query = (
                    model.objects.filter(
                        coordinate_system_id__in=self._candidate_ids,
                        organization=organization,
                    )
                    if hasattr(model, "organization")
                    else model.objects.filter(
                        coordinate_system_id__in=self._candidate_ids
                    )
                )
                self._residents.extend(
                    query.select_related("coordinate_system").prefetch_related(
                        "coordinate_system__axes"
                    )
                )

        # Seeded by dataset id, not by space: a hundred tiles share one stage space, and
        # `residence_map` would collapse them to one resident and lose ninety-nine. The
        # resident rows carry the ids already, so there is nothing to look up.
        dataset_ids = {
            resident.pk
            if isinstance(resident, models.ArrayDataset)
            else getattr(resident, "dataset_id", None)
            for resident in self._residents
        }
        dataset_ids.discard(None)

        # A collection seeds by its own system, like any other container. It used to go in
        # through a separate `collection_systems` argument, because the universe could only
        # resolve it by fetching its derivation edge first.
        collection_systems = {
            resident.coordinate_system_id
            for resident in self._residents
            if isinstance(
                resident, tuple(c.model for c in graph_logic.COLLECTION_CONTAINERS)
            )
            and resident.coordinate_system_id
        }

        self.universe = edge_universe.EdgeUniverse(
            space,
            organization=organization,
            seed_datasets=dataset_ids,
            seed_systems=collection_systems,
            loaders=loaders,
        )

        self._shapes: dict[int, list[int]] | None = None
        self._anchors: dict[tuple[str, int], list[models.CoordinateAnchor]] | None = (
            None
        )
        self._sources: list[Source] | None = None
        self._paths: dict[int, list[tuple[models.Transformation, bool]] | None] = {}
        self._system_forms: dict[int, dict[str, coords_logic.AxedForm] | None] = {}
        self._lens_extents: dict[int, dict[str, list[float]] | None] | None = None

    def tags(self) -> set[tuple[str, int]]:
        """What this graph is built from, for `graph_cache`."""
        systems = set(self._candidate_ids) | self.universe.systems() | {self.space.pk}
        return {("cs", pk) for pk in systems}

    def adjacency(
        self,
        container_key: tuple | None,
        *,
        at: dict[str, int] | None = None,
        admit_scoped: bool = False,
    ) -> dict:
        """The searchable universe for one container: its lineage's facts plus this space's claims."""
        return self.universe.adjacency(container_key, at=at, admit_scoped=admit_scoped)

    def shapes(self) -> dict[int, list[int]]:
        """Every reachable dataset's level-0 shape, in one query.

        Batched rather than read off ``ArrayDataset.shape_list``, which is a query per dataset
        and would make the cost of this whole graph grow with its source count.
        """
        if self._shapes is None:
            rows = (
                models.DataArray.objects.filter(
                    dataset_id__in=self.universe.dataset_ids, level=0
                ).values_list("dataset_id", "shape")
                if self.universe.dataset_ids
                else []
            )
            self._shapes = {dataset_id: shape for dataset_id, shape in rows}
        return self._shapes

    def _anchors_of(
        self, kind: str, container_id: int
    ) -> list["models.CoordinateAnchor"]:
        """One container's anchors, from the anchors of every reachable dataset and every table and sparse dataset living here, loaded once and only once anyone asks.

        Lazy on purpose: a 1000-timepoint four-channel dataset has thousands of anchor rows,
        and a client asking only for extents should not pay for them. Keyed by the container
        kind as well as its id, because an anchor pins into exactly one of three container
        tables whose ids collide.
        """
        if self._anchors is None:
            self._anchors = {}
            table_ids = {
                resident.pk
                for resident in self._residents
                if isinstance(resident, models.TableDataset)
            }
            sparse_ids = {
                resident.pk
                for resident in self._residents
                if isinstance(resident, models.SparseDataset)
            }
            query = (
                Q(dataset_id__in=self.universe.dataset_ids)
                if self.universe.dataset_ids
                else Q(pk__in=[])
            )
            if table_ids:
                query |= Q(table_id__in=table_ids)
            if sparse_ids:
                query |= Q(sparse_id__in=sparse_ids)
            for anchor in models.CoordinateAnchor.objects.filter(query):
                if anchor.dataset_id is not None:
                    self._anchors.setdefault(
                        ("ArrayDataset", anchor.dataset_id), []
                    ).append(anchor)
                elif anchor.table_id is not None:
                    self._anchors.setdefault(
                        ("TableDataset", anchor.table_id), []
                    ).append(anchor)
                elif anchor.sparse_id is not None:
                    self._anchors.setdefault(
                        ("SparseDataset", anchor.sparse_id), []
                    ).append(anchor)
        return self._anchors.get((kind, container_id), [])

    def sources(self) -> list[Source]:
        """Every container registered into the space, anchored at the system that carries its claim.

        The anchor system matters and is not always intrinsic. A dataset registered through a
        *sliced lens* anchors at the lens' system, whose shape is an exact box that composes
        forward; anchoring it at intrinsic instead would force the walk backwards across the
        lens edge and give no extent at all. Where a fact tree carries rival claims into one
        space the walk still returns one route (RFC-9); which one is a property of the edges,
        not of anything asked here.
        """
        if self._sources is not None:
            return self._sources

        by_container: dict[tuple, Source] = {}
        for resident in self._residents:
            system = resident.coordinate_system
            if system is None:
                continue
            if isinstance(resident, models.ArrayDataset):
                dataset_id = resident.pk
            elif isinstance(resident, (models.ArrayLens, models.DataArray)):
                dataset_id = resident.dataset_id
            elif isinstance(resident, models.Lens):
                # A windowed lens lives in its container's own system, and the container
                # itself is a resident there: it speaks for the lens.
                continue
            else:
                # A collection has no array dataset of its own: no shapes, no coordinate
                # anchors. It used to borrow its *source* dataset's id here, which then read
                # that image's shape as if it were the mesh's. It searches from its own
                # container key instead, which the universe now has directly.
                dataset_id = None

            key = (type(resident).__name__, resident.pk)
            candidate = Source(
                container=resident,
                system=system,
                dataset_id=dataset_id,
                container_key=self.universe.container_of(system.pk),
            )
            # A dataset's own levels and lenses live in its grid too, and reporting each of
            # them as a separate thing in view would return the same pixels several times.
            # The dataset itself is the thing a client asked about; a level or a lens counts
            # only where no dataset of its own is in the set.
            if (
                isinstance(resident, (models.ArrayLens, models.DataArray))
                and ("ArrayDataset", dataset_id) in by_container
            ):
                continue
            by_container[key] = candidate

        # Drop the levels and lenses a dataset in the set already speaks for.
        dataset_pks = {pk for kind, pk in by_container if kind == "ArrayDataset"}
        self._sources = sorted(
            (
                source
                for key, source in by_container.items()
                if not (
                    key[0] in ("ArrayLens", "DataArray")
                    and source.dataset_id in dataset_pks
                )
            ),
            key=lambda source: (type(source.container).__name__, source.container.pk),
        )
        return self._sources

    def path(
        self, source: Source, *, at: dict[str, int] | None = None
    ) -> list[tuple["models.Transformation", bool]] | None:
        """The path of edges from a source's system into the space, or None when there is none."""
        return graph_logic._bfs_path(
            self.adjacency(source.container_key, at=at), source.system.pk, self.space.pk
        )

    def conditional_path(
        self, source: Source, *, at: dict[str, int] | None = None
    ) -> list[tuple["models.Transformation", bool]] | None:
        """The path a source has only through its selector-scoped edges, if it has one.

        Asked exactly when :meth:`path` found nothing. A source registered per channel *is* in
        this space, and returning nothing for it made a per-channel registration invisible to
        every spatial query -- the data was there, the graph knew where, and the answer was
        silence.

        What comes back is a route, not a map: its scoped edge holds at one index, so no extent
        is computed from it. The hit says CONDITIONAL and carries the path, which is what lets a
        client see what it would have to fix to get a box.
        """
        return graph_logic._bfs_path(
            self.adjacency(source.container_key, at=at, admit_scoped=True),
            source.system.pk,
            self.space.pk,
        )

    def _forms(
        self, source: Source, path: list[tuple["models.Transformation", bool]]
    ) -> dict[str, coords_logic.AxedForm] | None:
        """The composed functionals from a source's frame into the space, or None when there are none."""
        if any(inverted for _, inverted in path):
            return None
        steps = [graph_logic._edge_step(edge) for edge, _ in path]
        source_axes = [axis.name for axis in source.system.axes.all()]
        return coords_logic.compose_forms(steps, source_axes)

    def placement(
        self,
        source: Source,
        region: dict[str, list[float]],
        *,
        at: dict[str, int] | None = None,
    ) -> Hit | None:
        """One source's placement in the space, or None when it is not in view.

        The states are ordered, and the order is a precedence: a source whose geometry the
        server cannot read is UNREADABLE whatever its path looks like, and only then does the
        path's own shape get a say.

        A source is never culled for being unbounded. Refusing to bound something is not the
        same as knowing it is out of view, and a client that has been handed a null extent
        with a reason can fetch the geometry and cull it locally.
        """
        path = self.path(source, at=at)
        if path is None:
            # Nothing unconditional. A selector-scoped route is still a placement, so the source
            # is returned with the route and no box: which box depends on the coordinate this
            # query did not fix, and inventing one would put the data somewhere it is not.
            conditional = self.conditional_path(source, at=at)
            if conditional is None:
                return None
            return Hit(
                source=source,
                extent=None,
                extent_state=enums.ExtentState.CONDITIONAL.value,
                path=conditional,
                anchors=[],
            )

        box = _resident_box(source.container, self.shapes())
        if box is None:
            return Hit(
                source=source,
                extent=None,
                extent_state=enums.ExtentState.UNREADABLE.value,
                path=path,
                anchors=[],
            )

        forms = self._forms(source, path)
        if forms is None:
            return Hit(
                source=source,
                extent=None,
                extent_state=enums.ExtentState.INVERTED.value,
                path=path,
                anchors=[],
            )

        try:
            extent = coords_logic.bounded_axes(
                coords_logic.axed_bbox(box[0], box[1], forms)
            )
        except coords_logic.NonAffineTransformError:
            return Hit(
                source=source,
                extent=None,
                extent_state=enums.ExtentState.NON_AFFINE.value,
                path=path,
                anchors=[],
            )

        if not coords_logic.boxes_overlap(extent, region):
            return None

        return Hit(
            source=source,
            extent=extent,
            extent_state=enums.ExtentState.KNOWN.value,
            path=path,
            anchors=[],
        )

    def anchors_in(
        self,
        source: Source,
        region: dict[str, list[float]],
        *,
        at: dict[str, int] | None = None,
    ) -> list["models.CoordinateAnchor"]:
        """The source's anchors whose slab overlaps the region.

        An anchor is already a slab rather than a point: ``coordinates`` pins some axes to
        discrete level-0 indices and is **global along every axis it omits**. So a pinned axis
        is one voxel wide and an omitted one spans the container's whole extent, and the slab
        then composes and intersects exactly like any other box -- no separate treatment of
        discrete versus spatial axes. This is the geometric generalization of
        :attr:`Lens.active_anchors`' "does not contradict" rule, which can stay a ``Q`` only
        because a lens and its anchors share one frame.

        Anchor coordinates are always level-0 *intrinsic* indices, so the slab is pushed from
        the dataset's intrinsic system -- not from the source's anchor system, which may be a
        lens or a level whose indices are its own. The two frames look alike, which is exactly
        how a half-voxel goes missing.

        A table's or a sparse dataset's anchors pin *values* of its coordinate columns rather
        than voxels: a pinned axis is the one position (no half-voxel to pad), an omitted one
        is unbounded, since the server holds no extent for a table. Pushed from the container's
        own system, which is the frame the values are in.
        """
        if isinstance(source.container, (models.TableDataset, models.SparseDataset)):
            return self._value_anchors_in(source, region, at=at)
        if source.dataset_id is None:
            return []
        anchors = self._anchors_of("ArrayDataset", source.dataset_id)
        if not anchors:
            return []

        dataset = (
            source.container
            if isinstance(source.container, models.ArrayDataset)
            else None
        )
        intrinsic = dataset.intrinsic_coordinate_system if dataset is not None else None
        if intrinsic is None:
            return []

        shape = self.shapes().get(source.dataset_id) or []
        if not shape:
            return []

        # Unscoped only, and `at` when the caller fixed one: an anchor's slab is pushed into
        # the space, which is a map, so it may not ride a scoped edge the question did not fix.
        # A source whose only route is scoped therefore reports no anchors until `at` is given,
        # which matches its CONDITIONAL extent -- both are the same missing coordinate.
        path = graph_logic._bfs_path(
            self.adjacency(source.container_key, at=at), intrinsic.pk, self.space.pk
        )
        if path is None or any(inverted for _, inverted in path):
            return []

        axis_names = [axis.name for axis in intrinsic.axes.all()]
        if len(shape) != len(axis_names):
            # An intrinsic system has exactly one axis per dimension of its store -- that is
            # what `assert_axes_describe_the_store` holds every create to. If the two ever
            # disagree, the box below would be built by pairing them off positionally and
            # filling the shortfall with a *fabricated* half-unit extent, which is a real
            # answer to a question that cannot be answered. Joining the early returns above is
            # the honest reply: a query does not raise on inconsistent stored data, it reports
            # nothing in view. The writer is where this is caught loudly.
            return []

        try:
            forms = coords_logic.compose_forms(
                [graph_logic._edge_step(edge) for edge, _ in path], axis_names
            )
        except coords_logic.NonAffineTransformError:
            return []

        in_view: list[models.CoordinateAnchor] = []
        for anchor in anchors:
            coordinates = anchor.coordinates or {}
            mins: list[float] = []
            maxs: list[float] = []
            for index, name in enumerate(axis_names):
                if name in coordinates:
                    value = float(coordinates[name])
                    mins.append(value - 0.5)
                    maxs.append(value + 0.5)
                else:
                    # The whole extent of an axis the anchor does not pin. `shape` and
                    # `axis_names` are the same length -- checked above -- so this index is
                    # always real; it used to fall back to a fabricated 0.5.
                    mins.append(-0.5)
                    maxs.append(float(shape[index]) - 0.5)
            if coords_logic.boxes_overlap(
                coords_logic.axed_bbox(mins, maxs, forms), region
            ):
                in_view.append(anchor)
        return in_view

    def _value_anchors_in(
        self,
        source: Source,
        region: dict[str, list[float]],
        *,
        at: dict[str, int] | None = None,
    ) -> list["models.CoordinateAnchor"]:
        """A table's or sparse dataset's anchors whose pinned values, pushed into the space, fall in the region."""
        anchors = self._anchors_of(type(source.container).__name__, source.container.pk)
        if not anchors:
            return []
        path = graph_logic._bfs_path(
            self.adjacency(source.container_key, at=at), source.system.pk, self.space.pk
        )
        if path is None or any(inverted for _, inverted in path):
            return []
        axis_names = [axis.name for axis in source.system.axes.all()]
        try:
            forms = coords_logic.compose_forms(
                [graph_logic._edge_step(edge) for edge, _ in path], axis_names
            )
        except coords_logic.NonAffineTransformError:
            return []
        in_view: list[models.CoordinateAnchor] = []
        for anchor in anchors:
            coordinates = anchor.coordinates or {}
            mins = [
                float(coordinates[name]) if name in coordinates else -math.inf
                for name in axis_names
            ]
            maxs = [
                float(coordinates[name]) if name in coordinates else math.inf
                for name in axis_names
            ]
            if coords_logic.boxes_overlap(
                coords_logic.bounded_axes(coords_logic.axed_bbox(mins, maxs, forms)),
                region,
            ):
                in_view.append(anchor)
        return in_view

    def path_into(
        self, system: "models.CoordinateSystem"
    ) -> list[tuple["models.Transformation", bool]] | None:
        """The forward route from one of this space's placeable systems into it, or None."""
        if system.pk not in self._paths:
            path = graph_logic._bfs_path(
                self.adjacency(self.universe.container_of(system.pk)),
                system.pk,
                self.space.pk,
            )
            self._paths[system.pk] = (
                None if path is None or any(inverted for _, inverted in path) else path
            )
        return self._paths[system.pk]

    def _forms_into(
        self, system: "models.CoordinateSystem"
    ) -> dict[str, coords_logic.AxedForm] | None:
        """`path_into` composed; memoized, since every shape of a collection asks it."""
        if system.pk not in self._system_forms:
            path = self.path_into(system)
            forms = None
            if path is not None:
                try:
                    forms = coords_logic.compose_forms(
                        [graph_logic._edge_step(edge) for edge, _ in path],
                        [axis.name for axis in system.axes.all()],
                    )
                except coords_logic.NonAffineTransformError:
                    forms = None
            self._system_forms[system.pk] = forms
        return self._system_forms[system.pk]

    def extent_of(
        self, system: "models.CoordinateSystem", mins: list[float], maxs: list[float]
    ) -> dict[str, list[float]] | None:
        """A box given in one of this space's placeable systems, pushed into the space.

        None wherever :meth:`placement` would refuse a number: no unconditional route, a route
        walked against an edge, or a step with no closed form.
        """
        forms = self._forms_into(system)
        if forms is None:
            return None
        try:
            return coords_logic.bounded_axes(coords_logic.axed_bbox(mins, maxs, forms))
        except coords_logic.NonAffineTransformError:
            return None

    def lens_ids(self) -> set[int]:
        """Every lens living in a space placeable here: the candidates `lens_extents` bounds, without bounding them. No query."""
        return {
            resident.pk
            for resident in self._residents
            if isinstance(resident, models.Lens)
        }

    def lens_extents(self) -> dict[int, dict[str, list[float]] | None]:
        """Every lens living in a space placeable here, with its own extent in this space; computed once.

        Per *lens*, which :meth:`sources` deliberately is not: it folds a lens into its dataset
        so a viewport is not handed the same pixels twice, and that fold is exactly the answer
        a per-lens question cannot use.

        No query beyond the ones the graph has made. The residents arrive with their system's
        axes prefetched -- a sliced lens' system carries its dataset's axes, an unsliced one
        *is* the dataset's -- and :meth:`shapes` holds every level-0 shape.
        """
        if self._lens_extents is not None:
            return self._lens_extents
        extents: dict[int, dict[str, list[float]] | None] = {}
        for resident in self._residents:
            if not isinstance(resident, models.Lens):
                continue
            names = [axis.name for axis in resident.coordinate_system.axes.all()]
            if isinstance(resident, models.ArrayLens):
                dataset_shape = self.shapes().get(resident.dataset_id) or []
                if not dataset_shape or len(names) != len(dataset_shape):
                    # No array, or axes that do not describe it: nothing to bound, as in `anchors_in`.
                    extents[resident.pk] = None
                    continue
                mins, maxs = coords_logic.lens_voxel_box(
                    dataset_shape, names, resident.slices_list
                )
            else:
                # A windowed lens is bounded on the axes it windows and on no other; a whole
                # one on none, which reads as "nothing bounded", like an array lens with no shape.
                mins, maxs = coords_logic.window_box(names, resident.windows_list)
            extent = self.extent_of(resident.coordinate_system, mins, maxs)
            extents[resident.pk] = extent or None
        self._lens_extents = extents
        return extents

    def in_view(
        self,
        region: dict[str, list[float]],
        *,
        with_anchors: bool,
        at: dict[str, int] | None = None,
    ) -> list[Hit]:
        """Every source whose extent meets the region, each with its in-view anchors.

        ``at`` is where the caller is standing, and it does for this query what it does for a
        layer's: fix a coordinate and a per-index registration resolves to a real box; leave it
        out and the source is still returned, badged CONDITIONAL, because it is in the space
        whether or not this question said which channel.
        """
        hits: list[Hit] = []
        for source in self.sources():
            hit = self.placement(source, region, at=at)
            if hit is None:
                continue
            if with_anchors:
                hit = Hit(
                    source=hit.source,
                    extent=hit.extent,
                    extent_state=hit.extent_state,
                    path=hit.path,
                    anchors=self.anchors_in(source, region, at=at),
                )
            hits.append(hit)
        return hits


def region_from_bounds(
    space: "models.CoordinateSystem", mins: list[float], maxs: list[float]
) -> dict[str, list[float]]:
    """A positional region keyed against the space's axes, as a leading prefix.

    A region shorter than the system constrains only its leading axes and says nothing about
    the rest. Deliberately *not* the zero-fill Postgres ``cube`` gives
    ``AnnotationFilter.intersects``: zero-filling a viewport's missing axes pins them to
    ``[0, 0]`` and culls away everything off the first plane.
    """
    if len(mins) != len(maxs):
        raise ValueError(
            f"A region's `min` and `max` must have the same number of entries, got {len(mins)} and {len(maxs)}"
        )

    axis_names = [axis.name for axis in space.axes.all()]
    if len(mins) > len(axis_names):
        raise ValueError(
            f"A region of {len(mins)} axes was asked of '{space.name}', whose axes are {axis_names}. A region names a leading prefix of the system's axes; it cannot name more than it has."
        )

    return {
        name: [float(low), float(high)]
        for name, low, high in zip(axis_names, mins, maxs, strict=False)
    }


def _meeting_spaces(
    system: "models.CoordinateSystem", organization: Organization
) -> list[tuple["models.CoordinateSystem", int]]:
    """Every space a system composes forward into, nearest first, each with its hop count.

    The spaces an annotation and a lens can be compared in: both sides push *with* the edges,
    so they meet wherever both arrive. One query per hop, and the same three gates the
    composing walks apply -- unscoped, traversable, closed-form.
    """
    spaces = [(system, 0)]
    seen = {system.pk}
    frontier = [system.pk]
    depth = 0
    while frontier:
        depth += 1
        edges = (
            models.Transformation.objects.filter(
                input_id__in=frontier, output__isnull=False, organization=organization
            )
            .select_related("output")
            .prefetch_related("output__axes")
        )
        frontier = []
        for edge in edges:
            if edge.output_id in seen:
                continue
            if (
                not graph_logic.selector_admits(edge, None)
                or not graph_logic.is_traversable(edge)
                or not graph_logic.is_condensable(edge)
            ):
                continue
            seen.add(edge.output_id)
            spaces.append((edge.output, depth))
            frontier.append(edge.output_id)
    return spaces


Tags = set[tuple[str, int]]


def _per_system(
    info: "Info",
    kind: str,
    system: "models.CoordinateSystem",
    compute: "Callable[[], tuple[T, Tags]]",
) -> "tuple[T, Tags]":
    """`compute()` once per request, kept across requests until a write touches its tags."""
    loaders = getattr(info.context, "_loaders", None)
    memo = loaders.setdefault(kind, {}) if loaders is not None else {}
    if system.pk not in memo:
        memo[system.pk] = graph_cache.shared(
            info, (kind, system.pk), compute, lambda pair: pair[1]
        )
    return memo[system.pk]


def _meeting(
    info: "Info", system: "models.CoordinateSystem"
) -> "tuple[list[tuple[models.CoordinateSystem, int]], Tags]":
    """The populated meeting spaces of a drawing space, tagged with every space the walk visited."""

    def compute() -> "tuple[list[tuple[models.CoordinateSystem, int]], Tags]":
        visited = _meeting_spaces(
            system, organization_row(info.context.request.organization)
        )
        populated = []
        for space, depth in visited:
            # A drawing space nothing is registered into holds no lens but the collection's
            # own, and that is nearly every one of them; asking first saves the whole graph.
            # A window over the collection itself lives there, and is the one lens that makes
            # it worth it.
            if (
                depth == 0
                and not models.Transformation.objects.filter(output=space).exists()
                and not models.AnnotationLens.objects.filter(coordinate_system=space)
                .exclude(windows=[])
                .exists()
            ):
                continue
            populated.append((space, depth))
        return populated, {("cs", space.pk) for space, _ in visited}

    return _per_system(info, _MEETING_KEY, system, compute)


def _populated_meeting_spaces(
    info: "Info", system: "models.CoordinateSystem"
) -> "Iterator[tuple[models.CoordinateSystem, int, SpaceGraph]]":
    """The spaces a drawing space composes forward into that can hold a lens, nearest first, each with its hop count and its graph.

    What every annotation-lens relation is walked over, so they cannot come to disagree about
    where a shape and a lens meet.
    """
    for space, depth in _meeting(info, system)[0]:
        yield space, depth, for_request(info, space)


def _reachable_lens_ids(info: "Info", system: "models.CoordinateSystem") -> set[int]:
    """Every lens living in a space this drawing space reaches."""

    def compute() -> "tuple[set[int], Tags]":
        # Asked directly: the walk below skips a drawing space nothing is registered into.
        reachable: set[int] = set(
            models.Lens.objects.filter(coordinate_system_id=system.pk).values_list(
                "pk", flat=True
            )
        )
        tags = set(_meeting(info, system)[1]) | {("cs", system.pk)}
        for _space, _depth, graph in _populated_meeting_spaces(info, system):
            reachable |= graph.lens_ids()
            tags |= graph.tags()
        return reachable, tags

    return _per_system(info, _REACHABLE_KEY, system, compute)[0]


def _overlapping(
    info: "Info", annotation: "models.Annotation", only: int | None = None
) -> dict[int, bool]:
    """``{lens: inside}`` for the lenses whose extent meets this annotation's; with `only`, just that one.

    ``inside`` is whether the shape's box lies within the lens' extent there (INSIDE, else
    CROSSES_EDGE).

    **Each lens is decided once, in the nearest space it lives in.** An axis-aligned box only
    grows under a rotation, so a world two registrations away would call an overlap that the
    dataset's own grid, where the comparison is exact, has already refused.

    A lens the server cannot bound there -- reached against an edge, across a warp, or only per
    index -- is left out: a filter has to answer yes or no. The box comes from the shape's own
    vectors, never the stale ``Annotation.bbox_cube``.
    """
    system = annotation.collection.coordinate_system_or_none
    if system is None or not annotation.vectors:
        return {}

    names = [axis.name for axis in system.axes.all()]
    pins = {
        name: float(value) for name, value in (annotation.coordinates or {}).items()
    }
    # Vertices half a voxel padded on the axes they span, pins as centres, an axis the shape
    # says nothing about left open.
    drawn = coords_logic.annotation_box(names, annotation.vectors, pins, padded=True)
    if drawn is None:
        return {}
    mins = [drawn[name][0] if name in drawn else -math.inf for name in names]
    maxs = [drawn[name][1] if name in drawn else math.inf for name in names]
    # INSIDE asks about the vertices themselves: the half-unit pad is a voxel's in a voxel
    # drawing space, but a micrometer one would push a shape on the last slice past the edge.
    bare = (
        coords_logic.annotation_box(names, annotation.vectors, pins, padded=False) or {}
    )
    bare_mins = [bare[name][0] if name in bare else -math.inf for name in names]
    bare_maxs = [bare[name][1] if name in bare else math.inf for name in names]

    overlapping: dict[int, bool] = {}
    decided: set[int] = set()
    for space, depth, graph in _populated_meeting_spaces(info, system):
        if only is not None and only not in graph.lens_ids():
            continue
        box = graph.extent_of(system, mins, maxs)
        if box is None:
            continue
        vertices = graph.extent_of(system, bare_mins, bare_maxs) or box

        if depth <= 1:
            # A pin may name an axis the drawing space lacks -- "on channel 0" of the image
            # under a (y, x) tracing. That is an index of the frame the shape was drawn
            # against, so it is read there and no further out.
            space_axes = {axis.name for axis in space.axes.all()}
            for name, value in pins.items():
                if name in space_axes and name not in names:
                    box[name] = vertices[name] = [value, value]

        for lens_id, extent in graph.lens_extents().items():
            if lens_id in decided or (only is not None and lens_id != only):
                continue
            decided.add(lens_id)
            # Half-open: both boxes are voxel-aligned, so a crop beginning on the row after the
            # shape ends shares a face and no voxel. And only on an axis both bound: a vacuous
            # conjunction is not an overlap shown.
            if (
                extent is not None
                and coords_logic.shares_a_bounded_axis(extent, box)
                and coords_logic.boxes_overlap(extent, box, closed=False)
            ):
                overlapping[lens_id] = coords_logic.box_within(vertices, extent)
        if only is not None and only in decided:
            break
    return overlapping


def _drawn_on_keys(system: "models.CoordinateSystem") -> set[tuple]:
    """The containers a collection's edges land in: the data it was drawn on."""
    outputs = models.Transformation.objects.filter(
        input=system, output__isnull=False
    ).values_list("output_id", flat=True)
    return {
        key
        for key in graph_logic.container_map(set(outputs)).values()
        if key[0] != "system"
    }


def lenses_related_to(
    info: "Info",
    annotation: "models.Annotation",
    relation: enums.AnnotationLensRelation,
) -> Q:
    """A `Q` over lenses: those related to this annotation by `relation`."""
    if relation == enums.AnnotationLensRelation.TRACED_ON:
        return (
            Q(pk=annotation.traced_on_id) if annotation.traced_on_id else Q(pk__in=[])
        )

    system = annotation.collection.coordinate_system_or_none
    if system is None:
        return Q(pk__in=[])
    if relation == enums.AnnotationLensRelation.DRAWN_ON:
        keys = _drawn_on_keys(system)
        if not keys:
            return Q(pk__in=[])
        return graph_logic.container_q(keys, field="coordinate_system")
    if relation == enums.AnnotationLensRelation.REACHABLE:
        return Q(pk__in=_reachable_lens_ids(info, system))
    found = _overlapping(info, annotation)
    return Q(
        pk__in=[lens for lens, inside in found.items() if _keeps(relation, inside)]
    )


def _keeps(relation: enums.AnnotationLensRelation, inside: bool) -> bool:
    """Whether an overlap of this kind answers `relation` (OVERLAPS, INSIDE or CROSSES_EDGE)."""
    if relation == enums.AnnotationLensRelation.INSIDE:
        return inside
    if relation == enums.AnnotationLensRelation.CROSSES_EDGE:
        return not inside
    return True


def _connected_systems(
    system: "models.CoordinateSystem", organization: Organization
) -> set[int]:
    """Every system joined to this one by edges, either way: a superset of whatever can meet it."""
    component = {system.pk}
    frontier = {system.pk}
    while frontier:
        pairs = models.Transformation.objects.filter(
            Q(input_id__in=frontier) | Q(output_id__in=frontier),
            output__isnull=False,
            organization=organization,
        ).values_list("input_id", "output_id")
        frontier = {pk for pair in pairs for pk in pair} - component
        component |= frontier
    return component


def annotations_related_to(
    info: "Info", lens: "models.Lens", relation: enums.AnnotationLensRelation
) -> Q:
    """A `Q` over annotations: those related to this lens by `relation`.

    The mirror of :func:`lenses_related_to`, and decided by the same functions, so the two
    directions cannot disagree. Candidates are the collections joined to the lens by edges;
    each is then asked the forward question.
    """
    if relation == enums.AnnotationLensRelation.TRACED_ON:
        return Q(traced_on_id=lens.pk)

    lens_system = lens.coordinate_system
    if lens_system is None:
        return Q(pk__in=[])
    if relation == enums.AnnotationLensRelation.DRAWN_ON:
        key = graph_logic.container_map([lens_system.pk]).get(lens_system.pk)
        if key is None or key[0] == "system":
            return Q(pk__in=[])
        drawn = models.Transformation.objects.filter(
            graph_logic.container_q([key], field="output"),
            input__annotation_collections__isnull=False,
        ).values("input_id")
        return Q(collection__coordinate_system__in=drawn)

    organization = organization_row(info.context.request.organization)
    systems = models.CoordinateSystem.objects.filter(
        pk__in=_connected_systems(lens_system, organization),
        annotation_collections__isnull=False,
    ).prefetch_related("axes")
    reaching = [
        system.pk for system in systems if lens.pk in _reachable_lens_ids(info, system)
    ]
    if relation == enums.AnnotationLensRelation.REACHABLE:
        return Q(collection__coordinate_system__in=reaching)

    # Overlap implies reach, so only the reaching collections' shapes are composed.
    candidates = (
        models.Annotation.objects.filter(
            collection__coordinate_system__in=reaching,
            collection__organization=organization,
        )
        .select_related("collection__coordinate_system")
        .prefetch_related("collection__coordinate_system__axes")
    )
    keep = []
    for annotation in candidates:
        inside = _overlapping(info, annotation, only=lens.pk).get(lens.pk)
        if inside is not None and _keeps(relation, inside):
            keep.append(annotation.pk)
    return Q(pk__in=keep)


@dataclass(frozen=True)
class Placement:
    """The route from a source space to a lens' space; `columns` are the source axes a point carries."""

    columns: list[str]
    source_axes: list[str]
    path: list[tuple["models.Transformation", bool]]
    destination_axes: list[str]


def placement_onto(
    info: "Info",
    system: "models.CoordinateSystem",
    lens: "models.Lens",
    columns: list[str] | None = None,
) -> Placement | None:
    """Where points of `system` land on a lens: forward into the nearest space both reach, back out to the lens.

    The meeting space is the nearest one both reach, as in :func:`_overlapping`. The legs' shared
    tail cancels out. None when they never meet.
    """
    lens_system = lens.coordinate_system
    if lens_system is None:
        return None
    names = [axis.name for axis in system.axes.all()]
    destination = [axis.name for axis in lens_system.axes.all()]
    columns = names if columns is None else columns
    if lens_system.pk == system.pk:
        return Placement(columns, names, [], destination)

    for _space, _depth, graph in _populated_meeting_spaces(info, system):
        if lens.pk not in graph.lens_ids():
            continue
        out = graph.path_into(system)
        back = graph.path_into(lens_system)
        if out is None or back is None:
            continue
        while out and back and out[-1][0].pk == back[-1][0].pk:
            out, back = out[:-1], back[:-1]
        route = out + [(edge, True) for edge, _ in reversed(back)]
        return Placement(columns, names, route, destination)
    return None


def annotation_placement(
    info: "Info", annotation: "models.Annotation", lens: "models.Lens"
) -> Placement | None:
    """Where an annotation's vertices land on a lens; `columns` are the axes its vertices span."""
    system = annotation.collection.coordinate_system_or_none
    if system is None or not annotation.vectors:
        return None
    names = [axis.name for axis in system.axes.all()]
    columns = coords_logic.spanned_axes(
        names, len(annotation.vectors[0]), annotation.coordinates or {}
    )
    if columns is None:
        return None
    return placement_onto(info, system, lens, columns)


def for_request(info: "Info", space: "models.CoordinateSystem") -> SpaceGraph:
    """This space's graph, built once per request and memoized on the context's loader store."""
    context = info.context
    organization = organization_row(context.request.organization)
    loaders = getattr(context, "_loaders", None)
    if loaders is None:
        return SpaceGraph(space, organization=organization)

    graphs = loaders.setdefault(_LOADER_KEY, {})
    if space.pk not in graphs:
        # Its own loaders: a graph shared across requests must not hold on to this one's.
        graphs[space.pk] = graph_cache.shared(
            info,
            ("space", space.pk),
            lambda: SpaceGraph(space, organization=organization, loaders={}),
            SpaceGraph.tags,
        )
    return graphs[space.pk]
