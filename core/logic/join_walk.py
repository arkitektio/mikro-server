"""The record-land walk: every hop a plan's landing can take through the schema, tables and matrices alike.

A FIELD edge is the single crossing from geometry into record-land, and the coordinate graph
stops there -- *"tables are leaves"* (:mod:`core.logic.attribute_plans`). What relates one record
container to another is a **schema fact**, and there are two:

* ``Column.references`` -- *this column's values identify rows of that table*;
* ``SparseAxisReference`` -- *positions along this matrix axis identify rows of that table*, which
  read backwards is *that table's row ids are positions along this axis*, and so a table can hop
  **into** a matrix wherever a layout indexes that axis (:meth:`SparseDataset.array_indexing`).

There is a third door, and it is not a schema fact but an edge, read in one narrow shape. A dense
array **derived from** a table by a BY_DIMENSION edge that maps exactly one of its enumerating
axes (INDEX or CHANNEL) onto the table's INDEX column says the same thing a matrix axis reference
does: *positions along this axis are rows of that table*. So a table can hop into that array --
one row of it per id -- and the edge's own numbers say which position an id is
(:func:`_derived_arrays`). Any other edge into a table's space is not walked here: a FIELD is a
plan's root, never a hop, and an UNMAPPABLE derivation states no correspondence to follow. An
array is a leaf of the walk; nothing hops out of it.

This module walks those facts breadth-first from a plan's landing and hands back one hop per
reachable container, each saying which fact it crossed, what the worker holds by then (one value
or a set of them), and where it lands. Nothing is executed and nothing is read: a hop is a recipe,
exactly as the landing it extends is, and the client runs them in order
(``docs/attribute-plans-api.md``). RFC-7's non-goal was *server-side* chaining; this is the server
*describing* the chain, which is what it already did for one step.

The walk is fenced the way the picker's is (:mod:`core.logic.column_options`, whose reference walk
this generalises): depth is bounded by :data:`MAX_JOIN_DEPTH`, and cycles are cut **per branch**
with the landing itself in the visited set -- without that, a matrix that hops to its feature table
would hop straight back into itself one level later. Batched per level, never per node, because a
schema can fan out and the cost must grow with the depth a caller asked for rather than with the
size of someone's warehouse.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from django.db.models import Prefetch, Q

from core import enums, models
from core.logic import coords as coords_logic
from core.logic import graph as graph_logic

if TYPE_CHECKING:
    from authentikate.models import Organization

#: How many hops a chain may take. A bound, not a judgement: the schema graph can cycle and can
#: fan out, and an unbounded walk over someone's warehouse is a denial of service with a friendly
#: name. Four is far past any chain anyone has asked for. Shared with the picker's `joinPath`
#: validation, which is the other place a chain is bounded.
MAX_JOIN_DEPTH = 4

Cardinality = Literal["ONE", "MANY"]

#: Which way a hop crosses its fact. FORWARD follows a reference as declared (a column's values,
#: a matrix axis' positions). REVERSE reads a ``Column.references`` backwards -- from a row to
#: every row of another table whose column names it, so a cluster reaches its members. SAME_ROWS
#: crosses an edge between two tables' frames that maps one INDEX onto the other -- a PCA derived
#: row for row from its measurements -- so the same row is read in the other table.
Direction = Literal["FORWARD", "REVERSE", "SAME_ROWS"]

#: A node of the walk: which kind of container, and which row. ``T`` and ``S`` because a table
#: and a matrix are hopped *from* differently (columns vs axes) and hopped *into* differently (a
#: row vs a slice); ``A`` is a dense array, hopped into (one row of it) and never from. The key
#: is what the per-branch cycle cut compares.
NodeKey = tuple[str, int]

#: The axis types whose positions enumerate things rather than measure them: the only axes of a
#: dense array a row id can be a position along.
_ENUMERATING_AXIS_TYPES = frozenset(
    {enums.AxisTypeChoices.INDEX.value, enums.AxisTypeChoices.CHANNEL.value}
)


@dataclass(frozen=True)
class JoinRoot:
    """Where one walk starts: a plan's landing, and for a matrix the axis it was landed on.

    ``arrived_axis`` matters for a matrix because the axis the id bound is not one to hop along
    -- its reference is the table the ids came *through*, and enumerating it would be a hop back
    to where the worker already stands.
    """

    table: "models.TableDataset | None" = None
    sparse_dataset: "models.SparseDataset | None" = None
    arrived_axis: str | None = None

    @property
    def key(self) -> NodeKey:
        """The node this root is."""
        return (
            ("T", self.table.pk)
            if self.table is not None
            else ("S", self.sparse_dataset.pk)
        )

    @property
    def cardinality(self) -> Cardinality:
        """What a hop out of this landing binds: one row's value, or every position of a slice."""
        return "ONE" if self.table is not None else "MANY"


@dataclass(frozen=True)
class JoinHop:
    """One hop of one root's chain, as the walk found it. The plan builder turns it into a lookup.

    ``parent`` is the hop index this binds from, ``0`` being the landing. ``via_column`` is set
    for a ``Column.references`` hop (the column whose values are bound) and for a table->matrix
    or table->array hop (the table's INDEX column, whose values are the positions); ``via_axis``
    is set for a matrix axis crossed in either direction, and for the array axis a hop enters on. The **held name** a lookup binds under is always
    the via's name -- the column's for a column, the axis' for an axis -- so a worker reads the
    value off the parent's result by exactly the name the hop states.
    """

    root: int
    index: int
    parent: int
    depth: int
    cardinality: Cardinality
    via_column: "models.Column | None" = None
    via_axis: str | None = None
    table: "models.TableDataset | None" = None
    sparse_dataset: "models.SparseDataset | None" = None
    # (matrix targets) the layout indexing the axis the held values bind, and the axes that come back.
    sparse_array: "models.SparseArray | None" = None
    key_axis: str | None = None
    value_axes: tuple[str, ...] = ()
    # (array targets) the dataset whose row is read, and the held id as a position along
    # `key_axis`: ``position = held * key_scale + key_offset``. `value_axes` is every other axis.
    array_dataset: "models.ArrayDataset | None" = None
    key_scale: float | None = None
    key_offset: float | None = None
    # (table targets) the INDEX column the held values bind, and what to select.
    key_column: "models.Column | None" = None
    attributes: tuple["models.Column", ...] = ()
    # The picker's identity for a pure table->table chain from the landing table; empty once a
    # matrix has been crossed, because no `joinPath` can name that.
    join_path: tuple[tuple["models.TableDataset", "models.Column"], ...] = ()
    # How the fact was crossed. A REVERSE hop's `key_column` is the child's referencing column and
    # its `via_column` the parent's INDEX; a SAME_ROWS hop's `key_scale`/`key_offset` map the held
    # id onto the target's INDEX (``target = held * scale + offset``).
    direction: Direction = "FORWARD"

    @property
    def held(self) -> str:
        """The name the worker holds the bound value(s) under: the via's own name."""
        return (
            self.via_column.name if self.via_column is not None else str(self.via_axis)
        )


@dataclass
class _Frontier:
    """One branch tip: where it stands, how it got there, and what it must not revisit."""

    root: int
    key: NodeKey
    parent: int
    cardinality: Cardinality
    visited: frozenset[NodeKey]
    join_path: tuple[tuple["models.TableDataset", "models.Column"], ...]
    crossed_matrix: bool
    # For a matrix node: the axis the branch arrived on, never hopped along again.
    arrived_axis: str | None = None
    # The position of this tip among its siblings, for the level's stable order.
    order: tuple = ()


def load_tables(
    ids: Iterable[int], organization: "Organization"
) -> dict[int, "models.TableDataset"]:
    """One query for a whole level of tables, columns and their reference targets attached.

    Scoped to the organization even for hop targets. A reference is authored through
    ``get_for_org`` so a cross-org target should not exist, but "should not exist" is not a
    guarantee a read path gets to lean on.
    """
    identifiers = list(ids)
    if not identifiers:
        return {}
    tables = (
        models.TableDataset.objects.filter(
            pk__in=identifiers, organization=organization
        )
        .select_related("store")
        .prefetch_related(
            Prefetch(
                "columns",
                queryset=models.Column.objects.select_related("references").order_by(
                    "order"
                ),
            )
        )
    )
    return {table.pk: table for table in tables}


def load_sparse_datasets(
    ids: Iterable[int], organization: "Organization"
) -> dict[int, "models.SparseDataset"]:
    """One query for a level of matrices: axes, layouts and axis references attached."""
    identifiers = list(ids)
    if not identifiers:
        return {}
    datasets = models.SparseDataset.objects.filter(
        pk__in=identifiers, organization=organization
    ).prefetch_related(
        "coordinate_system__axes",
        "arrays__store",
        Prefetch(
            "axis_references",
            queryset=models.SparseAxisReference.objects.select_related(
                "references"
            ).order_by("pk"),
        ),
    )
    return {dataset.pk: dataset for dataset in datasets}


def _reverse_references(
    table_ids: Iterable[int], organization: "Organization"
) -> dict[int, list["models.SparseAxisReference"]]:
    """The matrix axes whose positions are rows of each table -- the table->matrix door, one query."""
    identifiers = list(table_ids)
    if not identifiers:
        return {}
    by_table: dict[int, list] = {}
    references = (
        models.SparseAxisReference.objects.filter(
            references_id__in=identifiers, dataset__organization=organization
        )
        .select_related("dataset")
        .order_by("dataset_id", "pk")
    )
    for reference in references:
        by_table.setdefault(reference.references_id, []).append(reference)
    return by_table


def _referencing_columns(
    table_ids: Iterable[int], organization: "Organization"
) -> dict[int, list["models.Column"]]:
    """The columns of other tables whose values identify rows of each table -- a reference read backwards, one query."""
    identifiers = list(table_ids)
    if not identifiers:
        return {}
    by_table: dict[int, list[models.Column]] = {}
    columns = (
        models.Column.objects.filter(
            references_id__in=identifiers, table__organization=organization
        )
        .exclude(role=enums.ColumnRoleChoices.COORDINATE.value)
        .select_related("table")
        .order_by("table_id", "order", "pk")
    )
    for column in columns:
        if column.references_id is not None:  # always, by the filter above
            by_table.setdefault(column.references_id, []).append(column)
    return by_table


@dataclass(frozen=True)
class _SameRows:
    """Another table whose rows are this one's: its pk, and the held id as its INDEX value."""

    table_id: int
    key_scale: float
    key_offset: float


def _same_row_tables(
    tables: "Iterable[models.TableDataset]", organization: "Organization"
) -> dict[int, list[_SameRows]]:
    """The tables whose rows ARE each table's rows, through an edge between the two frames -- one query.

    An edge qualifies in either direction when both of its ends are the spaces of single-INDEX
    tables and it maps the one INDEX onto the other by exactly one coefficient: an IDENTITY (a
    PCA derived row for row) or an affine relabel (``cell_id = cell + 1``, a BY_DIMENSION part).
    A key (a dereferencing FIELD) is not one -- it says a mask's pixels name rows, not that two
    tables share them -- and an UNMAPPABLE states no correspondence at all.
    """
    index_by_system = {
        table.coordinate_system_id: (table, column)
        for table in tables
        if table.coordinate_system_id is not None
        and (column := _index_column(table)) is not None
    }
    if not index_by_system:
        return {}
    systems = list(index_by_system)
    edges = list(
        models.Transformation.objects.filter(
            Q(input_id__in=systems) | Q(output_id__in=systems),
            organization=organization,
        )
        .exclude(graph_logic.dereference_q())
        .exclude(kind=enums.TransformKindChoices.UNMAPPABLE.value)
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
        .order_by("pk")
    )
    # The far ends: the tables those edges lead to, each with its own INDEX column.
    far_systems = {edge.output_id for edge in edges} | {edge.input_id for edge in edges}
    far_tables = {
        table.coordinate_system_id: table
        for table in models.TableDataset.objects.filter(
            coordinate_system_id__in=far_systems, organization=organization
        ).prefetch_related("columns")
    }

    found: dict[int, list[_SameRows]] = {}
    seen: set[tuple[int, int]] = set()
    for edge in edges:
        input_table = index_by_system.get(
            edge.input_id, (far_tables.get(edge.input_id), None)
        )[0]
        output_table = index_by_system.get(
            edge.output_id, (far_tables.get(edge.output_id), None)
        )[0]
        if (
            input_table is None
            or output_table is None
            or input_table.pk == output_table.pk
        ):
            continue
        input_index = _index_column(input_table)
        output_index = _index_column(output_table)
        if input_index is None or output_index is None:
            continue
        try:
            step = graph_logic._edge_step(edge)
            form = coords_logic.step_forms(step).get(output_index.name)
        except coords_logic.NonAffineTransformError:
            continue
        if form is None:
            continue
        acting = [
            position
            for position, coefficient in enumerate(form.coefficients)
            if coefficient != 0
        ]
        if len(acting) != 1 or list(step.input_axes)[acting[0]] != input_index.name:
            continue
        factor = form.coefficients[acting[0]]
        # output = factor * input + constant, read from whichever end the walk stands on.
        if (
            edge.input_id in index_by_system
            and (input_table.pk, output_table.pk) not in seen
        ):
            seen.add((input_table.pk, output_table.pk))
            found.setdefault(input_table.pk, []).append(
                _SameRows(
                    table_id=output_table.pk, key_scale=factor, key_offset=form.constant
                )
            )
        if (
            edge.output_id in index_by_system
            and (output_table.pk, input_table.pk) not in seen
        ):
            seen.add((output_table.pk, input_table.pk))
            found.setdefault(output_table.pk, []).append(
                _SameRows(
                    table_id=input_table.pk,
                    key_scale=1.0 / factor,
                    key_offset=-form.constant / factor,
                )
            )
    return found


@dataclass(frozen=True)
class _ArrayDoor:
    """One dense array a table's row ids are positions in, and where along it an id sits."""

    dataset: "models.ArrayDataset"
    key_axis: str
    key_scale: float
    key_offset: float
    value_axes: tuple[str, ...]


def _derived_arrays(
    tables: "Iterable[models.TableDataset]", organization: "Organization"
) -> dict[int, list[_ArrayDoor]]:
    """The dense arrays each table's row ids are positions in -- the table->array door, one query.

    An array qualifies when a BY_DIMENSION edge runs from its own grid into the table's space,
    names the table's one INDEX column as its only output, and reads that column from exactly
    one input axis, which enumerates (INDEX or CHANNEL). The kind filter is the fence: the mask
    that *keys* the table reaches it by a FIELD, and a derivation that states no geometry is
    UNMAPPABLE, and neither is an array to read a row of.

    The edge says ``id = a * position + b``; what a worker needs is the other direction, so it
    is inverted here, once, through the same composer every placement uses
    (:func:`core.logic.coords.step_forms`) rather than by reading ``params``, which spells one
    map three ways. An array without a stored level 0 gets no door: there is nothing to read.

    Levels need no check of their own. An enumerating axis is never downsampled -- the write
    path refuses a pyramid that does -- so a position along it is the same at every level.
    """
    index_columns = {
        table.coordinate_system_id: column
        for table in tables
        if table.coordinate_system_id is not None
        and (column := _index_column(table)) is not None
    }
    if not index_columns:
        return {}
    tables_by_system = {table.coordinate_system_id: table.pk for table in tables}

    edges = (
        models.Transformation.objects.filter(
            output_id__in=index_columns.keys(),
            kind=enums.TransformKindChoices.BY_DIMENSION.value,
            organization=organization,
        )
        .select_related("input", "output")
        .prefetch_related(
            "input__axes", "output__axes", "input__datasets__data_arrays__store"
        )
        .order_by("pk")
    )

    doors: dict[int, list[_ArrayDoor]] = {}
    # The first edge wins where two relate one array to one table: a second reading of the
    # same row is not a second thing under the point.
    seen: set[tuple[int, int]] = set()
    for edge in edges:
        column = index_columns[edge.output_id]
        if list(edge.output_axes or []) != [column.name]:
            continue
        try:
            form = coords_logic.step_forms(graph_logic._edge_step(edge)).get(
                column.name
            )
        except coords_logic.NonAffineTransformError:
            continue
        if form is None:
            continue
        acting = [
            position
            for position, coefficient in enumerate(form.coefficients)
            if coefficient != 0
        ]
        if len(acting) != 1:
            continue
        axes = list(edge.input.axes.all())
        key_axis = axes[acting[0]]
        if key_axis.type not in _ENUMERATING_AXIS_TYPES:
            continue
        factor = form.coefficients[acting[0]]
        for dataset in sorted(
            edge.input.datasets.all(), key=lambda dataset: dataset.pk
        ):
            if dataset.organization_id != organization.pk:
                continue
            if not any(
                array.level == 0 and array.store_id is not None
                for array in dataset.data_arrays.all()
            ):
                continue
            if (edge.output_id, dataset.pk) in seen:
                continue
            seen.add((edge.output_id, dataset.pk))
            doors.setdefault(tables_by_system[edge.output_id], []).append(
                _ArrayDoor(
                    dataset=dataset,
                    key_axis=key_axis.name,
                    key_scale=1.0 / factor,
                    key_offset=-form.constant / factor,
                    value_axes=tuple(
                        axis.name for axis in axes if axis.name != key_axis.name
                    ),
                )
            )
    return doors


def _index_column(table: "models.TableDataset") -> "models.Column | None":
    """The one INDEX coordinate column a value is looked up in, or None if the table is not that shape.

    A hop target is single-INDEX-keyed by construction -- ``resolve_reference_target`` refuses a
    reference to anything else at write time -- so this is defensive rather than a rule of its
    own; a target that somehow is not that shape simply gets no hop.
    """
    coordinates = [
        column
        for column in table.columns.all()
        if column.role == enums.ColumnRoleChoices.COORDINATE.value
    ]
    if (
        len(coordinates) != 1
        or coordinates[0].axis_type != enums.AxisTypeChoices.INDEX.value
    ):
        return None
    return coordinates[0]


def _attributes(table: "models.TableDataset") -> tuple["models.Column", ...]:
    """Every non-coordinate column: what a lookup selects. See ``build_attribute_plans`` for why all of them."""
    return tuple(
        column
        for column in table.columns.all()
        if column.role != enums.ColumnRoleChoices.COORDINATE.value
    )


def walk_joins(
    roots: "list[JoinRoot]",
    organization: "Organization",
    *,
    max_join_depth: int,
    cross_matrices: bool = True,
    reverse_references: bool = False,
    same_rows: bool = False,
) -> dict[int, list[JoinHop]]:
    """Every hop reachable from each root, keyed by root position, in a stable breadth-first order.

    Depth is clamped to :data:`MAX_JOIN_DEPTH`; ``0`` runs no query at all. Within a root, hops
    are numbered from ``1`` (``0`` is the landing) in level order, and within a level by the
    parent hop, then the via's declared order (a column's ``order``, an axis' position), then the
    target -- so the list is the same on every call, which is what lets a client cache it.

    ``cross_matrices=False`` confines the walk to ``Column.references`` -- the picker's walk,
    which cannot store a position along an axis, of a matrix or of a dense array.

    ``reverse_references`` also reads ``Column.references`` backwards (a REVERSE hop, MANY: a
    cluster row reaches every member row naming it), and ``same_rows`` crosses edges between two
    tables' frames (a SAME_ROWS hop: the PCA row of a measurement row). Both are off for the
    picker and the scene's plans, whose chains a stored `joinPath` must be able to name, and on
    for a row's plan (:func:`core.logic.attribute_plans.build_row_plan`).
    """
    depth_limit = max(0, min(max_join_depth, MAX_JOIN_DEPTH))
    hops: dict[int, list[JoinHop]] = {position: [] for position in range(len(roots))}
    if depth_limit == 0 or not roots:
        return hops

    # The roots reloaded with everything the first expansion needs, rather than widening the
    # FIELD walk that found them: that walk is shared with every picker and must stay cheap.
    tables = load_tables(
        (root.table.pk for root in roots if root.table is not None), organization
    )
    matrices = load_sparse_datasets(
        (root.sparse_dataset.pk for root in roots if root.sparse_dataset is not None),
        organization,
    )

    frontier = [
        _Frontier(
            root=position,
            key=root.key,
            parent=0,
            cardinality=root.cardinality,
            visited=frozenset({root.key}),
            join_path=(),
            crossed_matrix=root.sparse_dataset is not None,
            arrived_axis=root.arrived_axis,
            order=(position,),
        )
        for position, root in enumerate(roots)
    ]
    counters = {position: 1 for position in range(len(roots))}

    for depth in range(1, depth_limit + 1):
        if not frontier:
            break

        reverse = (
            _reverse_references(
                (tip.key[1] for tip in frontier if tip.key[0] == "T"), organization
            )
            if cross_matrices
            else {}
        )
        derived = (
            _derived_arrays(
                [tables[tip.key[1]] for tip in frontier if tip.key[0] == "T"],
                organization,
            )
            if cross_matrices
            else {}
        )
        referencing = (
            _referencing_columns(
                (tip.key[1] for tip in frontier if tip.key[0] == "T"), organization
            )
            if reverse_references
            else {}
        )
        alike = (
            _same_row_tables(
                [tables[tip.key[1]] for tip in frontier if tip.key[0] == "T"],
                organization,
            )
            if same_rows
            else {}
        )
        doors: dict[tuple[int, int], _ArrayDoor] = {}

        # First pass: what each tip could hop to, before any target is loaded, so the targets of
        # a whole level are fetched in two queries rather than one per hop.
        candidates: list[
            tuple[tuple, _Frontier, models.Column | None, str | None, NodeKey, dict]
        ] = []
        for tip in frontier:
            kind, pk = tip.key
            if kind == "T":
                table = tables[pk]
                for column in table.columns.all():
                    if (
                        column.references_id is None
                        or column.role == enums.ColumnRoleChoices.COORDINATE.value
                    ):
                        continue  # a COORDINATE reference is the product-space enumeration, not a hop
                    candidates.append(
                        (
                            tip.order + (column.order, 0),
                            tip,
                            column,
                            None,
                            ("T", column.references_id),
                            {},
                        )
                    )
                for reference in reverse.get(pk, []):
                    index_column = _index_column(table)
                    if index_column is None:
                        continue
                    candidates.append(
                        (
                            tip.order + (index_column.order, 1, reference.dataset_id),
                            tip,
                            index_column,
                            reference.axis,
                            ("S", reference.dataset_id),
                            {},
                        )
                    )
                for door in derived.get(pk, []):
                    index_column = _index_column(table)
                    if index_column is None:
                        continue
                    # Per table, not per tip: every branch standing on this table gets the hop.
                    doors[(pk, door.dataset.pk)] = door
                    candidates.append(
                        (
                            tip.order + (index_column.order, 2, door.dataset.pk),
                            tip,
                            index_column,
                            door.key_axis,
                            ("A", door.dataset.pk),
                            {},
                        )
                    )
                index_column = _index_column(table)
                if index_column is not None:
                    # One reverse hop per referencing table: two columns of one table naming these
                    # rows are two readings of one relation, and the first declared is the one walked.
                    walked: set[int] = set()
                    for child_column in referencing.get(pk, []):
                        if child_column.table_id in walked:
                            continue
                        walked.add(child_column.table_id)
                        candidates.append(
                            (
                                tip.order
                                + (index_column.order, 3, child_column.table_id),
                                tip,
                                index_column,
                                None,
                                ("T", child_column.table_id),
                                {"direction": "REVERSE", "key_column": child_column},
                            )
                        )
                    for same in alike.get(pk, []):
                        candidates.append(
                            (
                                tip.order + (index_column.order, 4, same.table_id),
                                tip,
                                index_column,
                                None,
                                ("T", same.table_id),
                                {
                                    "direction": "SAME_ROWS",
                                    "key_scale": same.key_scale,
                                    "key_offset": same.key_offset,
                                },
                            )
                        )
            else:
                matrix = matrices[pk]
                names = matrix.axis_names
                for reference in matrix.axis_references.all():
                    if (
                        reference.axis == tip.arrived_axis
                        or reference.axis not in names
                    ):
                        continue  # the axis the branch came in on leads back where it came from
                    candidates.append(
                        (
                            tip.order + (names.index(reference.axis),),
                            tip,
                            None,
                            reference.axis,
                            ("T", reference.references_id),
                            {},
                        )
                    )

        candidates = [entry for entry in candidates if entry[4] not in entry[1].visited]
        candidates.sort(key=lambda entry: (entry[0], entry[4]))

        # Second pass: load every target of the level at once, then build the hops in order.
        tables.update(
            load_tables(
                {
                    entry[4][1]
                    for entry in candidates
                    if entry[4][0] == "T" and entry[4][1] not in tables
                },
                organization,
            )
        )
        matrices.update(
            load_sparse_datasets(
                {
                    entry[4][1]
                    for entry in candidates
                    if entry[4][0] == "S" and entry[4][1] not in matrices
                },
                organization,
            )
        )

        next_frontier: list[_Frontier] = []
        for order, tip, via_column, via_axis, key, extra in candidates:
            kind, pk = key
            if kind == "A":
                # A leaf: the hop is recorded and no frontier grows from it.
                door = doors[(tip.key[1], pk)]
                hops[tip.root].append(
                    JoinHop(
                        root=tip.root,
                        index=counters[tip.root],
                        parent=tip.parent,
                        depth=depth,
                        cardinality=tip.cardinality,
                        via_column=via_column,
                        via_axis=via_axis,
                        array_dataset=door.dataset,
                        key_axis=door.key_axis,
                        key_scale=door.key_scale,
                        key_offset=door.key_offset,
                        value_axes=door.value_axes,
                    )
                )
                counters[tip.root] += 1
                continue
            if kind == "T":
                target = tables.get(pk)
                direction: Direction = extra.get("direction", "FORWARD")
                key_column = extra.get("key_column") or (
                    _index_column(target) if target is not None else None
                )
                if (
                    target is None
                    or key_column is None
                    or (direction != "FORWARD" and _index_column(target) is None)
                ):
                    continue
                cardinality: Cardinality = (
                    "MANY"
                    if tip.key[0] == "S" or direction == "REVERSE"
                    else tip.cardinality
                )
                # A stored `joinPath` names forward references only: past a matrix, a reverse read
                # or a crossing between frames, no picker entry can say how it got here.
                crossed = (
                    tip.crossed_matrix or via_axis is not None or direction != "FORWARD"
                )
                join_path = (
                    ()
                    if crossed
                    else tip.join_path + ((tables[tip.key[1]], via_column),)
                )
                hop = JoinHop(
                    root=tip.root,
                    index=counters[tip.root],
                    parent=tip.parent,
                    depth=depth,
                    cardinality=cardinality,
                    via_column=via_column,
                    via_axis=via_axis,
                    table=target,
                    key_column=key_column,
                    attributes=_attributes(target),
                    join_path=join_path,
                    direction=direction,
                    key_scale=extra.get("key_scale"),
                    key_offset=extra.get("key_offset"),
                )
                arrived = None
            else:
                target = matrices.get(pk)
                if target is None:
                    continue
                layout = target.array_indexing(str(via_axis))
                if layout is None:
                    continue  # from the other layout the same read is a scan of every byte: no hop rather than a slow one
                names = target.axis_names
                hop = JoinHop(
                    root=tip.root,
                    index=counters[tip.root],
                    parent=tip.parent,
                    depth=depth,
                    cardinality=tip.cardinality,
                    via_column=via_column,
                    via_axis=via_axis,
                    sparse_dataset=target,
                    sparse_array=layout,
                    key_axis=via_axis,
                    value_axes=tuple(name for name in names if name != via_axis),
                )
                crossed = True
                arrived = via_axis
            counters[tip.root] += 1
            hops[tip.root].append(hop)
            next_frontier.append(
                _Frontier(
                    root=tip.root,
                    key=key,
                    parent=hop.index,
                    cardinality=hop.cardinality,
                    visited=tip.visited | {key},
                    join_path=hop.join_path,
                    crossed_matrix=crossed,
                    arrived_axis=arrived,
                    order=order,
                )
            )

        frontier = next_frontier

    return hops
