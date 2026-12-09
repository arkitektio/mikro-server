"""Queries over the coordinate graph itself, rather than over one of its nodes."""

from typing import cast

import strawberry
from django.db.models import Prefetch, prefetch_related_objects
from kante.types import Info

from core import enums, models, types
from core.logic import attribute_plans as attribute_plans_logic
from core.logic import graph as graph_logic
from core.logic import join_walk
from core.logic.organization import organization_row
from core.scoping import get_for_org
from core.types.array_dataset import _FULL_LENSES_ATTR


def coordinate_graph(
    info: Info,
    coordinate_system: strawberry.ID,
    max_depth: int | None = None,
    direction: enums.GraphDirection = enums.GraphDirection.BOTH,
) -> types.CoordinateGraph:
    """Walk the coordinate graph out from one system and return the subgraph it reaches.

    The list queries answer "which edges are there"; this answers "which edges relate to
    *this*", which no filter can, because relatedness is transitive and a filter is not. It
    is the one traversal that is not scene-scoped: `Layer.pathToWorld` answers where a layer
    sits in the scene it belongs to, whereas this hands back the neighbourhood -- a dataset's
    pixel grid, its pyramid levels, its lenses, its physical spaces, the worlds it is registered
    into, and anything else registered into those.

    It still composes nothing. The subgraph comes back as nodes and directed edges, and
    turning that into a matrix is the client's job, for the same reason it always is: two
    scenes can place the same dataset two different ways.
    """
    root = get_for_org(models.CoordinateSystem, info, id=coordinate_system)

    systems, transformations = graph_logic.traverse(
        root,
        organization=organization_row(info.context.request.organization),
        max_depth=max_depth,
        direction=direction,
    )

    _prefetch_residents(systems, fetched=True)

    return types.CoordinateGraph(
        root=root, systems=systems, transformations=transformations
    )


def lineage_graph(
    info: Info,
    coordinate_system: strawberry.ID,
    max_depth: int | None = None,
) -> types.LineageGraph:
    """Walk the derivation edges out from one container and return the provenance component.

    `coordinateGraph` answers "which edges relate to this space"; this answers "where did
    this data come from, and what came out of it" -- and the difference is which edges are
    crossed. That one walks everything touching a space, so a registration drags in every
    other dataset registered into the same world, which is a neighbourhood and not a
    lineage. This walks derivation edges only, in both directions, and hands back
    *containers* rather than spaces: a dataset's grid, its levels and its lenses are one
    node in a provenance story rather than three.

    Rooted at a coordinate system for the same reason `coordinateGraph` and
    `attributePlans` are: every container has one and it is the one identifier that means
    the same thing for a dataset, a table, a mesh and an annotation collection. Pass
    `dataset.intrinsicSystem.id`, `tableDataset.coordinateSystem.id`, and so on.

    It composes nothing, and it is not scene-scoped. Provenance is a fact about the data,
    and two scenes cannot disagree about what a thing was computed from.
    """
    root = get_for_org(models.CoordinateSystem, info, id=coordinate_system)

    nodes, edges = graph_logic.lineage_graph(
        root,
        organization=organization_row(info.context.request.organization),
        max_depth=max_depth,
    )
    _prefetch_residents(
        [end for edge in edges for end in (edge.input, edge.output) if end is not None]
    )
    _prefetch_datasets(
        [node for node in nodes if isinstance(node, models.ArrayDataset)]
    )

    return types.LineageGraph(root=root, nodes=nodes, edges=edges)


def _prefetch_residents(
    systems: list["models.CoordinateSystem"], *, fetched: bool = False
) -> None:
    """What clients read off these spaces' residents, batched.

    A list of spaces a resolver builds by hand is invisible to the optimizer, so each
    `residents` (eight reverse relations), each array lens' dataset and each dataset's
    `derivedFrom` / `fullLens` / `sourceFiles` would otherwise be a query per object.
    `fetched` when the residents themselves are already prefetched (`traverse` does it).
    """
    if not fetched:
        prefetch_related_objects(systems, *graph_logic.RESIDENT_RELATIONS)
    residents = [
        resident
        for system in systems
        for relation in graph_logic.RESIDENT_RELATIONS
        for resident in getattr(system, relation).all()
    ]
    lenses = [
        resident for resident in residents if isinstance(resident, models.ArrayLens)
    ]
    prefetch_related_objects(lenses, "dataset")
    _prefetch_datasets(
        [
            resident
            for resident in residents
            if isinstance(resident, models.ArrayDataset)
        ]
        + [lens.dataset for lens in lenses]
    )


def _prefetch_datasets(datasets: list["models.ArrayDataset"]) -> None:
    """A dataset's `intrinsicSystem`, `sourceFiles`, `fullLens` and `derivedFrom`, for many at once."""
    prefetch_related_objects(
        datasets,
        "coordinate_system",
        "file_links__file",
        Prefetch(
            "lenses",
            queryset=models.ArrayLens.objects.filter(slices=[])
            .select_related("coordinate_system")
            .order_by("pk"),
            to_attr=_FULL_LENSES_ATTR,
        ),
    )
    for dataset in datasets:
        # The whole lens' `dataset` is this one: point it back rather than load it again.
        for lens in getattr(dataset, _FULL_LENSES_ATTR, ()):
            lens.dataset = dataset
    graph_logic.prefetch_derivation_edges(datasets)


def _sample_step(sample: "attribute_plans_logic.SampleSpec") -> types.SampleStep:
    """The concrete sample step for a plan, chosen by the store the builder resolved.

    The store *is* the discriminator -- a zarr means an array a worker samples at a
    coordinate, a fabriks means a collection whose geometry already carries the id -- so
    there is no second field saying which, free to disagree with it.
    """
    shared = {
        "system": sample.system,
        "consumes": sample.consumes,
        "produces": sample.produces,
        "passthrough": sample.passthrough,
    }
    if isinstance(sample.store, models.FabriksStore):
        return types.MeshSample(store=sample.store, **shared)
    if isinstance(sample.store, models.KonnektionStore):
        return types.NetworkSample(store=sample.store, **shared)
    if isinstance(sample.store, models.AnnotationCollection):
        return types.AnnotationSample(
            collection=cast(types.AnnotationCollection, sample.store), **shared
        )
    return types.ArraySample(store=sample.store, **shared)


def _lookup_step(lookup: "attribute_plans_logic.LookupSpec") -> types.LookupStep:
    """One lookup as the wire carries it -- the landing's and every hop's alike."""
    return types.LookupStep(
        kind=lookup.kind,
        store=lookup.store,
        key_columns=[
            types.PlanKeyColumn(axis=key.axis, column=key.column)
            for key in lookup.key_columns
        ],
        attributes=lookup.attributes,
        sparse_array=lookup.sparse_array,
        key_axis=lookup.key_axis,
        key_held=lookup.key_held,
        value_axes=lookup.value_axes,
        key_map=None
        if lookup.key_map is None
        else types.KeyMap(scale=lookup.key_map.scale, offset=lookup.key_map.offset),
    )


def _hop(hop: "attribute_plans_logic.HopSpec") -> types.Hop:
    """One hop as the wire carries it. `via` is null on the landing, whose crossing is the edge."""
    return types.Hop(
        index=hop.index,
        parent=hop.parent,
        cardinality=hop.cardinality,
        via=None
        if hop.parent is None
        else types.HopVia(
            column=hop.via_column,
            axis=hop.via_axis,
            direction=enums.HopDirection(hop.direction),
        ),
        table=hop.table,
        sparse_dataset=hop.sparse_dataset,
        array_dataset=hop.array_dataset,
        lookup=_lookup_step(hop.lookup),
        join_path=[
            types.ColumnOptionJoinStep(table=table, column=column)
            for table, column in hop.join_path
        ],
    )


def attribute_plans(
    info: Info,
    system: strawberry.ID,
    max_depth: int | None = None,
    max_join_depth: int = 1,
    tables: list[strawberry.ID] | None = None,
) -> list[types.AttributePlan]:
    """Every attribute plan reachable from one system: one per FIELD edge landing on a table or a matrix.

    The server returns a plan; a worker executes it. The plan names the array to sample,
    the axes to sample it on, the parquet to query and the columns to select -- and takes
    no coordinate, so a client fetches it once and executes it per hover, locally, against
    the mask chunks it is already rendering. Plans are discovered across the fact
    component -- probe a source image and the derived instance mask's plans come back,
    each carrying the `path` of steps to its root -- but never through a registration.
    Scene-independent by construction, like `coordinateGraph`: a table's space is not
    scene-owned, so no `scene:` argument exists to be wrong about.

    `max_join_depth` bounds the chain each plan carries past its landing, clamped to
    :data:`core.logic.join_walk.MAX_JOIN_DEPTH`; zero returns the landing alone.
    """
    root = get_for_org(models.CoordinateSystem, info, id=system)
    specs = attribute_plans_logic.build_attribute_plans(
        root,
        organization=organization_row(info.context.request.organization),
        max_depth=max_depth,
        max_join_depth=max(0, min(max_join_depth, join_walk.MAX_JOIN_DEPTH)),
        tables=tables,
    )

    return [
        types.AttributePlan(
            edge=spec.edge,
            path=[
                types.PlacementStep(transformation=step.edge, inverted=step.inverted)
                for step in spec.path
            ],
            sample=_sample_step(spec.sample),
            hops=[_hop(hop) for hop in spec.hops],
        )
        for spec in specs
    ]


def row_plan(
    info: Info, table: strawberry.ID, max_join_depth: int = 1
) -> types.RowPlan:
    """What a picked row of a table reaches: its own row, then every hop the schema allows from it.

    A chart of values draws rows, and a picked point holds its row's id -- so the plan has no
    sample and starts at the table. Beside the facts a FIELD-rooted plan crosses it takes REVERSE
    references and SAME_ROWS crossings (:func:`core.logic.attribute_plans.build_row_plan`).
    `max_join_depth` is clamped as for `attributePlans`.
    """
    root = get_for_org(models.TableDataset, info, id=table)
    spec = attribute_plans_logic.build_row_plan(
        root,
        organization=organization_row(info.context.request.organization),
        max_join_depth=max(0, min(max_join_depth, join_walk.MAX_JOIN_DEPTH)),
    )
    return types.RowPlan(
        table=spec.table,
        key=types.PlanKeyColumn(axis=spec.key.axis, column=spec.key.column),
        hops=[_hop(hop) for hop in spec.hops],
    )
