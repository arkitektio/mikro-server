"""Building and querying the coordinate graph.

The ORM-touching half of the coordinate work; the pure arithmetic lives in
:mod:`core.logic.coords`. Every write path that creates a coordinate system, an
axis or an edge goes through here, so that the derivations happen exactly once
and their results are what get stored.

Nothing here *stores* a composed path to world, and that is the rule: the same dataset
can sit in two scenes under two different registrations, so any single stored answer
would be wrong in one of them. Composing on read is fine and happens here --
:func:`condense_path` is what backs ``Layer.asAffine`` -- because a value derived per
request cannot go stale. See :mod:`core.models.coords`.
"""

import dataclasses
import heapq
import math
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Protocol

from django.db.models import F, Model, Q

from core import enums, models
from core.creation import CreationContext
from core.inputs.coords import (
    assert_no_collapsed_factors,
    assert_no_collapsed_rows,
    assert_nonsingular_matrix,
)
from core.logic import coords as coords_logic
from core.logic import regions as regions_logic
from kanne_server import scalars as kanne_scalars

if TYPE_CHECKING:
    from authentikate.models import Organization


@dataclasses.dataclass(frozen=True)
class Container:
    """One kind of thing that can live in a coordinate system.

    Six of them, and the list was hand-written in six places with six different shapes --
    the ``residents`` field and its prefetch, ``placedSystems``' prefetch,
    ``residents_exist``, ``_assert_shared`` and ``SpaceGraph``. Every one of them had to be
    found and edited together, and nothing said so; this is that list, once.
    """

    #: The container model.
    model: type
    #: The reverse accessor on ``CoordinateSystem`` -- also the ``prefetch_related`` name.
    related_name: str
    #: The field on the *container* holding the id of whatever tree it belongs to. For a
    #: dataset's own parts that is the dataset; a collection is its own root, so ``pk``.
    root_field: str
    #: The first half of a container key, and **not** derivable from the model: a dataset,
    #: its levels and its lenses are three models sharing one key, because they are one node
    #: of the fact tree. Written here once so the map that builds a key and the lookups that
    #: turn one back into rows cannot disagree -- reading it off ``model.__name__`` instead
    #: made ``ArrayDataset`` key as ``"dataset"`` going in and be looked up as ``"array_dataset"``
    #: coming out, which dropped every dataset from the answer without an error.
    key: str
    #: Whether this container is a collection -- a thing that owns its space outright,
    #: rather than a part of a dataset that shares the dataset's tree.
    is_collection: bool = False


#: **Presentation order**: the outermost thing first, so a dataset's own space lists the
#: dataset before its level and its lens. This is the order `CoordinateSystem.residents`
#: returns and `test_scene_over_owned_system` asserts, which is why it is stated here rather
#: than left to whatever order a resolver happened to concatenate in.
CONTAINERS: tuple[Container, ...] = (
    Container(
        model=models.ArrayDataset,
        related_name="datasets",
        root_field="pk",
        key="dataset",
    ),
    Container(
        model=models.DataArray,
        related_name="data_arrays",
        root_field="dataset_id",
        key="dataset",
    ),
    Container(
        model=models.MeshCollection,
        related_name="mesh_collections",
        root_field="pk",
        key="meshcollection",
        is_collection=True,
    ),
    Container(
        model=models.NetworkCollection,
        related_name="network_collections",
        root_field="pk",
        key="networkcollection",
        is_collection=True,
    ),
    Container(
        model=models.TableDataset,
        related_name="table_datasets",
        root_field="pk",
        key="tabledataset",
        is_collection=True,
    ),
    Container(
        model=models.AnnotationCollection,
        related_name="annotation_collections",
        root_field="pk",
        key="annotationcollection",
        is_collection=True,
    ),
    Container(
        model=models.Fixture,
        related_name="fixtures",
        root_field="pk",
        key="fixture",
        is_collection=True,
    ),
    # The seventh, and it was missing rather than excluded. `SparseDataset.coordinate_system`
    # has always existed and is read by `identified_axes` and by the attribute-plan walk -- but
    # the model was in none of the six hand-written lists this class replaced, so its space was
    # simultaneously "somewhere data lives" to those readers and, because `_UNINHABITED` did not
    # know to ask about it, an *uninhabited reference frame* to the walk. A sparse-only space
    # therefore keyed as a world and was excluded from the `fact_paths` frontier on both sides.
    # Those two readings cannot both be right; this is the one that matches the FK.
    Container(
        model=models.SparseDataset,
        related_name="sparse_datasets",
        root_field="pk",
        key="sparsedataset",
        is_collection=True,
    ),
    # One value in a space of no axes (RFC-13): a derivation child only, never drawn, no lens.
    Container(
        model=models.ScalarDataset,
        related_name="scalar_datasets",
        root_field="pk",
        key="scalardataset",
        is_collection=True,
    ),
    # A windowed lens lives in its container's own system and keys to that container: it is
    # a part of the container's node, exactly as an array lens is a part of its dataset's.
    # `related_name` is the base model's reverse accessor, shared by every lens kind.
    # One row per lens kind, derived from the registry: a lens lives in its container's fact
    # tree, keyed as the container is.
    *(
        Container(
            model=lens_model,
            related_name="lenses",
            root_field=f"{lens_model.CONTAINER_FIELD}_id",
            key="dataset"
            if container_model is models.ArrayDataset
            else container_model.__name__.lower(),
        )
        for container_model, lens_model in models.Lens.KIND_BY_CONTAINER.items()
    ),
)

#: The model a container key resolves back to. A key names one *node*, so the three models
#: sharing the ``dataset`` key resolve to the one that is the node: the dataset itself.
MODEL_BY_KEY: dict[str, type] = {
    container.key: container.model for container in reversed(CONTAINERS)
}

#: **Keying order**, which is the reverse question and deliberately not the same tuple: a
#: space several containers live in must key to the *dataset* when the dataset itself lives
#: there, so the dataset is written last and overwrites its own parts. Two orders, both
#: load-bearing, neither derivable from the other.
_KEYING_ORDER: tuple[Container, ...] = tuple(
    sorted(CONTAINERS, key=lambda container: container.model is models.ArrayDataset)
)

#: The reverse accessors, for ``prefetch_related`` and for the "does anything live here"
#: fan-out. Derived, so a seventh container is one line above and nothing else. Every lens
#: kind shares one accessor, so it appears once.
RESIDENT_RELATIONS: tuple[str, ...] = (
    *dict.fromkeys(
        container.related_name
        for container in CONTAINERS
        if not issubclass(container.model, models.Lens)
    ),
    "lenses",
)

#: The collections alone -- the containers that own their space rather than sharing a
#: dataset's. :func:`collection_in` and the seeding paths ask for exactly these.
COLLECTION_CONTAINERS: tuple[Container, ...] = tuple(
    container for container in CONTAINERS if container.is_collection
)


def _assert_no_value_axis(system: "models.CoordinateSystem", specs: list) -> None:
    """Refuse a VALUE axis anywhere but a drawing space."""
    value_axes = [
        spec.name for spec in specs if spec.type == enums.AxisTypeChoices.VALUE.value
    ]
    if value_axes:
        raise ValueError(
            f"Coordinate system '{system.name}' declares a VALUE axis ({', '.join(value_axes)}). A VALUE axis is the direction values are drawn along and exists only in "
            "an annotation collection's space; data and unit-carrying spaces have none."
        )


class AxisLike(Protocol):
    """What an axis writer reads off what it is handed: an ingest input model, or an ``Axis`` row being copied."""

    name: str
    type: "enums.AxisType | str"
    metric_group: str | None
    long_name: str | None
    description: str | None


def _type_of(axis: AxisLike) -> str:
    """An axis' type as its stored string, whether it arrived as the strawberry enum or the string."""
    return axis.type.value if isinstance(axis.type, enums.AxisType) else str(axis.type)


def _axis_spec(axis: AxisLike) -> coords_logic.AxisSpec:
    """The derivation's view of one axis as a writer is handed it."""
    return coords_logic.AxisSpec(
        name=axis.name, type=_type_of(axis), metric_group=axis.metric_group
    )


def reader_selected_axes(system: "models.CoordinateSystem") -> set[str]:
    """A table's CHANNEL coordinate axes: the ones a long-form row repeats along, which no key has to supply.

    A `(cell, c, mean)` table is keyed by the cell; which channel a reader wants is theirs to
    pick (a lens pins it), and a source that has a `c` of its own -- the image the means were
    measured in -- may pass it through by name instead. Empty for every other space.
    """
    if not system.table_datasets.exists():
        return set()
    return {
        axis.name
        for axis in system.axes.all()
        if axis.type == enums.AxisTypeChoices.CHANNEL.value
    }


def _assert_no_record_axis(system: "models.CoordinateSystem", specs: list) -> None:
    """Refuse a CATEGORY axis on a grid: an array's pixels, a collection's vertex space are indexed by position, not by value."""
    record_axes = [
        spec.name for spec in specs if spec.type in coords_logic.RECORD_AXIS_TYPES
    ]
    if record_axes:
        raise ValueError(
            f"Coordinate system '{system.name}' declares a CATEGORY axis ({', '.join(record_axes)}), whose positions are the values it enumerates. A grid of pixels or vertices is "
            "indexed by position; enumerate it with an INDEX or CHANNEL axis."
        )


def _assert_metric_groups(
    axes: "Sequence[AxisLike]", units: "Sequence[str | None]"
) -> None:
    """Hold the declared metric groups of a set of axes to :func:`coords_logic.assert_metric_groups`."""
    coords_logic.assert_metric_groups(
        [
            (axis.name, _type_of(axis), unit, axis.metric_group)
            for axis, unit in zip(axes, units, strict=True)
        ]
    )


def create_pixel_axes(
    system: "models.CoordinateSystem",
    axes: list,
    *,
    shape: "Sequence[int] | None" = None,
    drawing: bool = False,
) -> list["models.Axis"]:
    """Write a pixel-space system's axes, enumerating them so `order` is the array index.

    ``Axis.order`` being the array-dimension index is load-bearing: it is what ties
    ``scale[i]`` to ``shape[i]``, and what makes "the last spatial axis is x" a
    well-defined statement. It is always written by enumeration, never supplied by
    a caller.

    Pixel axes (INTRINSIC and ARRAY systems) keep their names and semantic types
    -- a z axis is spatial whether it holds indices or micrometres, and the render
    axes are derived from the types -- but they never carry a unit. Units belong
    to unit-carrying systems -- physical spaces and worlds -- only.

    ``drawing`` is what admits a VALUE axis, and only an annotation collection's space is
    one: a VALUE axis is where a mark's height is drawn, and nothing that *holds* data has
    such a direction -- an array's values are its contents, not one of its dimensions.
    """
    axis_specs = [_axis_spec(axis) for axis in axes]
    if not drawing:
        # A drawing space is drawn *in*, so it takes whatever axes the space it registers into
        # has -- a VALUE axis for a mark's height, a CATEGORY when its world enumerates by value.
        _assert_no_value_axis(system, axis_specs)
        _assert_no_record_axis(system, axis_specs)
    coords_logic.assert_axis_names_unique(axis_specs)
    coords_logic.assert_at_most_one_time_axis(axis_specs)
    _assert_metric_groups(axes, [None] * len(axes))

    rows = []
    for index, axis in enumerate(axes):
        axis_type = axis.type.value if hasattr(axis.type, "value") else axis.type
        rows.append(
            models.Axis(
                coordinate_system=system,
                order=index,
                name=axis.name,
                type=axis_type,
                unit=None,
                metric_group=axis.metric_group or None,
                long_name=axis.long_name,
                description=axis.description,
            )
        )
    created = models.Axis.objects.bulk_create(rows)

    # Materialize the dataset's structural spec at the one moment its immutable axes are
    # written. `system.datasets` is non-empty only for a dataset's own pixel grid (a pyramid
    # level's ARRAY system writes the same axes but describes no dataset), so this fires
    # exactly once per dataset and never for a level. The column is the read
    # path for `ArrayDataset.spec`; `specs_for_axes` stays its single source of truth.
    #
    # From the axes *and* the level-0 shape: an axis of one position does not count, so the
    # spec cannot be read off the axes alone. The dataset's creator has the shape in hand
    # and passes it; a dataset's grid written without one is refused rather than given the
    # answer its axes would suggest.
    #
    # Written without a historical record: this is part of creating the dataset, not an edit
    # to it. Only `name` and `description` are audited edits, and a provenance row here would
    # read as a post-creation change to something that is fixed at creation.
    dataset = next(iter(system.datasets.all()[:1]), None)
    if dataset is not None:
        if shape is None:
            raise ValueError(
                f"The axes of dataset {dataset.pk}'s own grid were written without its shape, so what it is cannot be said: a spec counts only the axes with more than one position."
            )
        dataset.stored_spec = [
            spec.value for spec in coords_logic.specs_for_axes(axis_specs, shape)
        ]
        dataset.save_without_historical_record(update_fields=["stored_spec"])

    _restore_space(system)
    return created


def create_physical_axes(
    system: "models.CoordinateSystem", axes: list
) -> list["models.Axis"]:
    """Write a unit-carrying system's axes -- a dataset's physical space, a shared world -- with their units.

    Every axis must carry a unit: a unit-carrying space without units is a pixel
    space wearing a costume. A unit pint cannot parse is worthless -- it will fail
    at the moment someone tries to convert with it, long after the write and far
    from whoever made it -- so it is rejected here, holding a direct ORM write to
    the same standard as the GraphQL boundary. 'a.u.' is the escape hatch for
    genuinely arbitrary units.

    The unit must also *measure the right thing*: a TIME axis in micrometres is
    rejected here rather than left to compose silently into a matrix. And a system
    carries at most one time axis -- a space with two clocks has no meaning, it just
    renders one of them.

    The axes must obey the RFC-5 type ordering, like every other axis writer's do: the
    render-axis derivation reads x/y/z off the *position* of the spatial axes, so a
    scrambled declaration does not fail, it renders wrong.
    """
    if not axes:
        # A space with no axes is not a space. It composes into nothing, renders nothing,
        # and every edge into it fails the rank check -- so it is rejected at the door
        # rather than left to be discovered by whatever tries to use it.
        raise ValueError(
            f"Coordinate system '{system.name}' was given no axes. A coordinate space needs at least one axis."
        )

    specs = [_axis_spec(axis) for axis in axes]
    coords_logic.assert_axis_names_unique(specs)
    coords_logic.assert_at_most_one_time_axis(specs)
    _assert_no_value_axis(system, specs)

    rows = []
    units: list[str | None] = []
    for index, axis in enumerate(axes):
        axis_type = _type_of(axis)
        unit: str | None
        if axis_type == enums.AxisTypeChoices.CATEGORY.value:
            # A category is counted, not measured: there is no unit for it to be wrong in.
            if axis.unit is not None:
                raise ValueError(
                    f"Axis '{axis.name}' is a CATEGORY axis, whose positions are the values a column holds; it has no unit, but was given '{axis.unit}'."
                )
            unit = None
        elif axis.unit is None:
            raise ValueError(
                f"Axis '{axis.name}' of unit-carrying system '{system.name}' has no unit. Use 'a.u.' for arbitrary units; a unitless axis belongs to a pixel system."
            )
        else:
            # Parseable first, then dimensionally right: a unit pint cannot read has no
            # dimension to check, and "furlongs_per_fortnight is not a valid unit" is the
            # more useful of the two errors to hand back.
            unit = kanne_scalars.parse_unit(axis.unit)
            coords_logic.assert_unit_matches_type(axis.name, axis_type, unit)
        units.append(unit)

        rows.append(
            models.Axis(
                coordinate_system=system,
                order=index,
                name=axis.name,
                type=axis_type,
                unit=unit,
                metric_group=axis.metric_group or None,
                long_name=axis.long_name,
                description=axis.description,
            )
        )
    _assert_metric_groups(axes, units)
    created = models.Axis.objects.bulk_create(rows)
    _restore_space(system)
    return created


def _restore_space(system: "models.CoordinateSystem") -> None:
    """Store a space's descriptors again: its axes are written after its row, in one bulk write no save sees."""
    from core import descriptors as descriptors_logic  # it imports this module

    descriptors_logic.restore(system)


@dataclasses.dataclass(frozen=True)
class _TableAxisSpec:
    """An axis-typed `ColumnInput`, read under the names the axis writer below uses."""

    name: str
    axis_type: object
    unit: object
    long_name: object
    description: object


def create_table_axes(
    system: "models.CoordinateSystem", axes: list
) -> list["models.Axis"]:
    """Write a table dataset's system axes from its declared axes, in the order given.

    Neither pixel nor calibrated: a table's coordinate columns carry a unit exactly
    when the client declared one -- pixel-index centroids do not, an SMLM
    localization in nanometres does -- so this is the one axis writer that treats the
    unit as optional-but-validated. It is all-or-nothing across the spatial axes: a
    half-calibrated space (one axis in nm, its sibling unitless) composes wrongly
    into a single matrix, so it is rejected rather than stored.

    **A table's axes are held to no type ordering** -- and neither is anything else any
    more. A parquet column's position is whatever the frame happened to have, and holding
    a table to an ordering meant refusing ``centroid_x, centroid_y, object_id`` -- a
    natural column order -- for nothing.

    For nothing quite literally, measured against this module's own logic: ``x, y, t`` was
    refused and ``t, x, y`` accepted, and *both* derive ``x=y, y=x`` -- identically,
    because :func:`resolve_render_axes` finds the time axis by a type scan and the spatial
    ones through ``spatial_axes()``, so where a TIME or INDEX axis sits among them changes
    nothing it computes. The rule refused what rendered no worse than what it accepted,
    which is why it is now gone for arrays too: the orderings it turned away there --
    ``(z, c, y, x)``, ``(c, z, y, x)`` -- are how acquisitions are ordinarily written.

    What the derivation *does* read is the relative order of the **spatial** axes --
    the last is x, the one before it y, the one before that z -- and that survives
    untouched here, because the columns are stored in the order they were given. It
    is also still unguarded: ``x, y, z`` derives ``x=z, z=x``, fully transposed, with
    no error. That is a real hole and a separate fix; see item 14 of the proposals
    doc. It was never caught by the ordering rule either.

    ``order`` is written by enumeration -- for a table it is the axis' position among the
    axis-typed columns, there being no array shape to index. Since the flat declaration,
    that IS the file's column order restricted to the axes: there is no separate list to
    reorder them with, because nothing strides a table by position -- consumers address
    axes by name, and an edge states its own axis lists where order matters.
    """
    # A `ColumnInput` with a non-null `axisType` names the column and the axis in one entry,
    # so the two vocabularies meet here and nowhere else. The caller passes the axis-typed
    # columns in declaration (= file) order, which IS the axis order: a table has no byte
    # order, its axes are named columns, and an edge wanting a different order states its own
    # axis lists.
    coordinate_columns = [
        _TableAxisSpec(
            name=column.name,
            axis_type=column.axis_type,
            unit=column.unit,
            long_name=column.long_name,
            description=column.description,
        )
        for column in axes
    ]
    specs = [
        coords_logic.AxisSpec(
            name=col.name,
            type=col.axis_type.value
            if hasattr(col.axis_type, "value")
            else col.axis_type,
        )
        for col in coordinate_columns
    ]
    coords_logic.assert_axis_names_unique(specs)
    coords_logic.assert_at_most_one_time_axis(specs)

    spatial_units = [
        col.unit
        for col in coordinate_columns
        if (col.axis_type.value if hasattr(col.axis_type, "value") else col.axis_type)
        == enums.AxisTypeChoices.SPACE.value
    ]
    if (
        spatial_units
        and any(u is None for u in spatial_units)
        and any(u is not None for u in spatial_units)
    ):
        raise ValueError(
            "A table's spatial coordinate columns must be all calibrated (each with a unit) or all pixel-index (none with a unit). A half-calibrated space composes wrongly into one matrix."
        )

    rows = []
    for index, col in enumerate(coordinate_columns):
        axis_type = (
            col.axis_type.value if hasattr(col.axis_type, "value") else col.axis_type
        )
        unit = None
        if col.unit is not None:
            unit = kanne_scalars.parse_unit(col.unit)
            coords_logic.assert_unit_matches_type(col.name, axis_type, unit)
        rows.append(
            models.Axis(
                coordinate_system=system,
                order=index,
                name=col.name,
                type=axis_type,
                unit=unit,
                long_name=col.long_name,
                description=col.description,
            )
        )
    created = models.Axis.objects.bulk_create(rows)
    _restore_space(system)
    return created


def _sequence(
    *,
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    scale: list[float],
    translation: list[float],
    ctx: CreationContext,
    validity: str | None = None,
) -> "models.Transformation":
    """A SEQUENCE edge of a scale then a translation, carried as the edge's two steps."""
    return models.Transformation.objects.create(
        kind=enums.TransformKindChoices.SEQUENCE.value,
        input=input_system,
        output=output_system,
        params={},
        steps=[
            {
                "kind": enums.TransformKindChoices.SCALE.value,
                "params": {"scale": scale},
            },
            {
                "kind": enums.TransformKindChoices.TRANSLATION.value,
                "params": {"translation": translation},
            },
        ],
        validity=validity or enums.PlacementValidityChoices.VALIDATED.value,
        creator=ctx.user,
        organization=ctx.organization,
    )


def create_level_edge(
    *,
    array_system: "models.CoordinateSystem",
    intrinsic: "models.CoordinateSystem",
    shape_0: list[int],
    shape_level: list[int],
    axis_specs: list[coords_logic.AxisSpec],
    ctx: CreationContext,
    stated: tuple[list[float], list[float]] | None = None,
) -> "models.Transformation":
    """Store the edge placing one pyramid level in its dataset's intrinsic pixel space.

    The scale is **absolute** and dimensionless. ``stated`` is the writer's own
    ``(scale, translation)``, checked against the shapes
    (:func:`coords_logic.stated_level_transform`): only whoever downsampled knows whether
    36 -> 4 was a resize (9) or trimmed halvings (8), and whether a voxel is a block's centre
    (a half-voxel offset) or a strided sample (none). Without it the level is read as a
    resize (:func:`coords_logic.pyramid_transform`).

    Stored once, here, at write time. If it were re-derived at read, every reader
    would have to agree on how -- and one of them would not.
    """
    if stated is not None:
        scale, translation = coords_logic.stated_level_transform(
            shape_0, shape_level, axis_specs, *stated
        )
    else:
        scale, translation = coords_logic.pyramid_transform(
            shape_0, shape_level, axis_specs
        )

    if all(offset == 0 for offset in translation):
        # A level that is not offset -- not downsampled, or strided: a scale suffices.
        return models.Transformation.objects.create(
            kind=enums.TransformKindChoices.SCALE.value,
            input=array_system,
            output=intrinsic,
            params={"scale": scale},
            creator=ctx.user,
            organization=ctx.organization,
        )

    return _sequence(
        input_system=array_system,
        output_system=intrinsic,
        scale=scale,
        translation=translation,
        ctx=ctx,
    )


def create_lens_edge(
    *,
    lens_system: "models.CoordinateSystem",
    parent_system: "models.CoordinateSystem",
    dataset_axis_names: list[str],
    slices: list,
    ctx: CreationContext,
) -> "models.Transformation":
    """Store the edge placing a sliced lens back in its dataset's intrinsic pixel space.

    A pure crop is a translation of the slice starts. A *stepped* lens also
    rescales, so it is a sequence -- a translation-only edge would mis-place every
    subsampled lens, and would do it without complaining. An unsliced lens never
    gets here: it owns no system, because its space is the intrinsic space itself.
    """
    kind, params = coords_logic.lens_to_parent(dataset_axis_names, slices)

    if kind == enums.TransformKindChoices.TRANSLATION.value:
        return models.Transformation.objects.create(
            kind=kind,
            input=lens_system,
            output=parent_system,
            params=params,
            creator=ctx.user,
            organization=ctx.organization,
        )

    return _sequence(
        input_system=lens_system,
        output_system=parent_system,
        scale=params["scale"],
        translation=params["translation"],
        ctx=ctx,
    )


def edge_axis_names(edge: "models.Transformation", side: str) -> list[str]:
    """The axis names an edge's parameters are ordered by, on one side.

    ``scale``, ``translation`` and the columns of ``affine`` are written in the axis
    order of the edge's *input system* -- not in the order of whatever layer happens to
    be reading them. When the two differ (a [z,y,x] physical system under a [t,c,z,y,x]
    layer), a client that indexes the arrays against its own axis names puts the numbers on
    the wrong axes, and the result is plausible rather than obviously broken.

    So every edge states its own order, and a client never needs a side index of the
    scene's coordinate systems to recover it. A BY_DIMENSION edge names a *subset* --
    the axes it acts on, the ones it leaves alone being exactly those it does not name
    -- and that stored list is authoritative. Every other kind acts on all of them, in
    order.

    """
    stored = edge.input_axes if side == "input" else edge.output_axes
    if stored:
        return list(stored)

    system = edge.input if side == "input" else edge.output

    return [axis.name for axis in system.axes.all()] if system else []


#: Kinds whose inverse a client can actually compute. A FIELD has no closed-form inverse, so
#: rank alone would wave it through. That refusal is not merely a limit: a FIELD is
#: many-to-one on purpose -- an object is a set of pixels, a track is a set of observations --
#: so walking one backwards would ask for a point where there is a set. UNMAPPABLE is not
#: walked in any direction.
#:
#: There used to be a BIJECTION here, invertible by construction because it *carried* its
#: inverse. It was removed with the kind (proposals item 15, D2): nothing wrote one, and an
#: inverse that cannot be derived is still expressible -- as a FIELD, whose values are the
#: map, in whichever direction the author needs it.
_INVERTIBLE_KINDS = frozenset(
    {
        enums.TransformKindChoices.IDENTITY.value,
        enums.TransformKindChoices.SCALE.value,
        enums.TransformKindChoices.TRANSLATION.value,
        enums.TransformKindChoices.MAP_AXIS.value,
        enums.TransformKindChoices.AFFINE.value,
        enums.TransformKindChoices.ROTATION.value,
    }
)

#: Kinds that are invertible exactly when every one of their steps is.
_WRAPPER_KINDS = frozenset({enums.TransformKindChoices.SEQUENCE.value})

#: The part kinds a BY_DIMENSION can be undone through, part by part. Not FIELD: its inverse
#: is a search through an array's values.
_INVERTIBLE_PART_KINDS = frozenset(
    {
        enums.PartKind.IDENTITY.value,
        enums.PartKind.SCALE.value,
        enums.PartKind.TRANSLATION.value,
        enums.PartKind.AFFINE.value,
        enums.PartKind.ROTATION.value,
    }
)


def is_traversable(edge: "models.Transformation") -> bool:
    """Whether a placement search may use this edge **at all**, in either direction.

    Exactly one kind says no. An UNMAPPABLE edge declares that no point of its input
    corresponds to a point of its output, so a path that crossed it would be composing a
    map across a stated non-correspondence -- and would come back looking like every
    other path, plausible and wrong. The edge is a real fact and stays in the graph:
    discovery still returns it (that is how a client learns *why* the data cannot be
    placed), and the lineage still reads it. It is only the walk that refuses it.
    """
    return edge.kind != enums.TransformKindChoices.UNMAPPABLE.value


def is_invertible(edge: "models.Transformation") -> bool:
    """Whether this edge's map can be undone.

    Kind, not rank. A displacement field maps N axes to N axes and has no closed-form
    inverse at all; rank alone would happily offer it for inversion and hand the client
    an `inverted: true` step it cannot honour.

    A SEQUENCE is invertible exactly when every one of its steps is, and a BY_DIMENSION exactly
    when every one of its parts is -- one with a FIELD part beside a scale is not invertible
    because the scale is. That is the reason this is a function and not a set membership test.

    Not caught here, and worth knowing: a **singular** square AFFINE (a projection written
    as a matrix) passes both the kind gate and the rank gate and still has no inverse. This
    stays a kind-only predicate -- numerics do not belong in a metadata answer -- so the
    number is read at the one other moment it can be: at *write* time, by
    :func:`~core.inputs.coords.assert_nonsingular_matrix`, which refuses such a matrix
    before any walk can be offered it. The gap is closed one altitude down, not here.
    """
    if edge.kind == enums.TransformKindChoices.BY_DIMENSION.value:
        # A FIELD part is walked forwards only: its inverse is a search through values this
        # server never reads.
        return all(
            part.get("kind") in _INVERTIBLE_PART_KINDS for part in edge.parts or []
        )
    if edge.kind in _WRAPPER_KINDS:
        return all(kind in _INVERTIBLE_KINDS for kind, _ in edge.step_pairs)
    return edge.kind in _INVERTIBLE_KINDS


#: The invariance classes ordered strongest to weakest. Ranked here rather than inside each
#: caller because the wrapper recursion and the per-path aggregate must agree about what
#: "weaker" means.
_INVARIANCE_RANK: dict[str, int] = {
    enums.TransformInvariance.NONE.value: 0,
    enums.TransformInvariance.DIFFEOMORPHIC.value: 1,
    enums.TransformInvariance.AFFINE.value: 2,
    enums.TransformInvariance.SIMILARITY.value: 3,
    enums.TransformInvariance.ISOMETRY.value: 4,
}

#: The kinds whose invariance the kind alone settles. SCALE is absent: it is the one kind
#: needing a parameter read. The composites are absent because they recurse.
_INVARIANCE_BY_KIND: dict[str, str] = {
    enums.TransformKindChoices.IDENTITY.value: enums.TransformInvariance.ISOMETRY.value,
    enums.TransformKindChoices.TRANSLATION.value: enums.TransformInvariance.ISOMETRY.value,
    enums.TransformKindChoices.ROTATION.value: enums.TransformInvariance.ISOMETRY.value,
    enums.TransformKindChoices.MAP_AXIS.value: enums.TransformInvariance.ISOMETRY.value,
    enums.TransformKindChoices.AFFINE.value: enums.TransformInvariance.AFFINE.value,
    enums.TransformKindChoices.UNMAPPABLE.value: enums.TransformInvariance.NONE.value,
}


#: How known each claim is, ordered weakest to strongest. Beside `_INVARIANCE_RANK` and for
#: the same reason: two copies of an order are two chances to rank it differently.
_VALIDITY_RANK: dict[str, int] = {
    enums.PlacementValidityChoices.UNKNOWN.value: 0,
    enums.PlacementValidityChoices.INFERRED.value: 1,
    enums.PlacementValidityChoices.MANUAL.value: 2,
    enums.PlacementValidityChoices.VALIDATED.value: 3,
}


def weakest_invariance(invariances: Iterable[str]) -> str:
    """The class of a composition: the weakest of the classes composed.

    Exact as a *membership* statement, not tight. The groups nest, so composing an element of
    a weaker group with one of a stronger lands in the weaker group at every level -- there is
    no composition this understates. It may overstate: a scale by 2 then a scale by 1/2 is the
    identity and still reads SIMILARITY, which is the same conservatism as an AFFINE reading
    AFFINE without an SVD, and errs in the same safe direction.

    Empty is ISOMETRY: the identity element of the order, and the honest answer for a
    placement path with no steps -- a space is isometric to itself.
    """
    return min(
        invariances,
        key=lambda value: _INVARIANCE_RANK.get(value, 0),
        default=enums.TransformInvariance.ISOMETRY.value,
    )


def weakest_validity(validities: Iterable[str]) -> str:
    """How known a composition is: the weakest of the claims composed.

    Empty is VALIDATED, the top of the order and the honest answer for a path with no steps --
    a space's placement in itself is exact by construction. "No path at all" is a different
    statement and not this function's to make: a caller that found no path says UNKNOWN
    itself, because the absence of a path is a fact about the caller's search.
    """
    return min(
        validities,
        key=lambda value: _VALIDITY_RANK.get(value, 0),
        default=enums.PlacementValidityChoices.VALIDATED.value,
    )


def _scale_invariance(scale: list[float]) -> str:
    """SIMILARITY when one factor stretches every axis, AFFINE when the factors differ.

    The only number this module reads, and it reads it only for equality: an isotropic scale
    keeps angles and length ratios (a circle stays a circle), an anisotropic one -- a z step
    that is not the xy pixel size, which is the ordinary microscopy case -- keeps neither, and
    reporting SIMILARITY there would tell a client an angle transfers when it does not.
    """
    return (
        enums.TransformInvariance.SIMILARITY.value
        if len(set(scale)) <= 1
        else enums.TransformInvariance.AFFINE.value
    )


def _affine_invariance(affine: list[list[float]]) -> str:
    """AFFINE, unless the matrix is a per-axis scale plus an offset -- then what that scale is.

    The one more number this module reads, and for the same equality `_scale_invariance` reads
    a SCALE's vector for: a square linear block with nothing off its diagonal is a scale, and a
    scale with an offset beside it (a pixel size and a stage position, written as one AFFINE
    part) keeps whatever the scale keeps. Anything else reads AFFINE without an SVD.
    """
    rows = len(affine)
    linear = [list(row[:-1]) for row in affine]
    if not rows or any(len(row) != rows for row in linear):
        return enums.TransformInvariance.AFFINE.value
    if any(
        value != 0.0
        for i, row in enumerate(linear)
        for j, value in enumerate(row)
        if i != j
    ):
        return enums.TransformInvariance.AFFINE.value
    return _scale_invariance([abs(float(linear[i][i])) for i in range(rows)])


def _part_invariance(part: dict) -> str:
    """The class of one BY_DIMENSION part's map.

    A FIELD part along time or an index leaves the geometry of space untouched; one along a
    SPACE axis bends straight lines, and a key (pixels to object ids) keeps no geometry at
    all -- both DIFFEOMORPHIC, which no matrix states.
    """
    kind, params = part.get("kind"), part.get("params") or {}
    if kind == enums.PartKind.CONSTANT.value:
        return enums.TransformInvariance.DIFFEOMORPHIC.value
    if kind == enums.PartKind.FIELD.value:
        if params.get("spatial") or params.get("dereference"):
            return enums.TransformInvariance.DIFFEOMORPHIC.value
        return enums.TransformInvariance.ISOMETRY.value
    return _kind_invariance(str(kind), params)


def field_parts_of(edge: "models.Transformation") -> list[dict]:
    """An edge's FIELD parts: the axes it reads off arrays' values. Empty off a BY_DIMENSION."""
    return [
        part
        for part in edge.parts or []
        if part.get("kind") == enums.PartKind.FIELD.value
    ]


def is_dereference(edge: "models.Transformation") -> bool:
    """Whether this edge is a key: a FIELD part whose values are ids, so it places nothing.

    Materialized on the part when the edge is written (`assert_field_part`), from where its
    values land: a field producing an INDEX axis gives ids, which have no metric, so it is a
    key -- a label mask keying its object table -- and no walk places anything through it.
    Every other field part places: a times array, a warp, a coordinate grid.
    """
    return any(
        part.get("kind") == enums.PartKind.CONSTANT.value
        or (part.get("params") or {}).get("dereference")
        for part in field_parts_of(edge) + constant_parts_of(edge)
    )


def constant_parts_of(edge: "models.Transformation") -> list[dict]:
    """An edge's CONSTANT parts: coarse keys (a stack within one atlas structure)."""
    return [
        part
        for part in edge.parts or []
        if part.get("kind") == enums.PartKind.CONSTANT.value
    ]


def field_part_q(prefix: str = "") -> Q:
    """Edges with any FIELD part, as a filter: containment, false and never NULL on an edge without one."""
    return Q(**{f"{prefix}parts__contains": [{"kind": enums.PartKind.FIELD.value}]})


def dereference_q(prefix: str = "") -> Q:
    """:func:`is_dereference` as a filter over transformation rows, ``prefix`` naming the relation to them.

    Containment rather than a key path: a key path is NULL on an edge with no such part, and
    under ``exclude`` a NULL makes the whole negation NULL, which Postgres reads as false --
    every ordinary edge would vanish from the walk. Containment is false, never NULL.
    """
    return Q(
        **{
            f"{prefix}parts__contains": [
                {"kind": enums.PartKind.FIELD.value, "params": {"dereference": True}}
            ]
        }
    ) | Q(**{f"{prefix}parts__contains": [{"kind": enums.PartKind.CONSTANT.value}]})


def invariance_of(edge: "models.Transformation") -> str:
    """Which geometric properties survive this edge's map.

    Kind, not numerics -- the discipline :func:`is_invertible` keeps, for the same reason. The
    one number it reads is a SCALE's vector, and only to ask whether its entries are equal,
    which is the whole difference between a shape at another size and a shape sheared.

    An AFFINE reads AFFINE even when its matrix is rigid: separating a rotation from a shear
    needs an SVD, and that is exactly where :func:`is_invertible` stops too, declining to
    catch a singular affine.

    A SEQUENCE is the weakest of its steps, a BY_DIMENSION the weakest of its parts.

    An unrecognised kind is NONE -- the bottom -- so a future kind fails safe rather than
    claiming rigidity.
    """
    if edge.kind == enums.TransformKindChoices.BY_DIMENSION.value:
        parts = edge.parts or []
        weakest = weakest_invariance(_part_invariance(part) for part in parts)
        if (
            len(parts) > 1
            and _INVARIANCE_RANK[weakest]
            >= _INVARIANCE_RANK[enums.TransformInvariance.SIMILARITY.value]
            and not _parts_scale_alike(edge, parts)
        ):
            return enums.TransformInvariance.AFFINE.value
        return weakest
    return _kind_invariance(edge.kind, edge.params or {}, edge.step_pairs)


def _part_factors(part: dict) -> dict[str, float]:
    """The stretch a similarity-or-better part applies to each output axis it produces.

    Read only of parts already classed SIMILARITY or ISOMETRY, so a SCALE's vector or a diagonal
    AFFINE's diagonal; an IDENTITY, TRANSLATION or ROTATION stretches nothing. A FIELD along time
    or an index (the one non-matrix part that classes ISOMETRY) states no stretch to compare.
    """
    kind, params, outputs = (
        part.get("kind"),
        part.get("params") or {},
        list(part.get("output_axes") or []),
    )
    if kind == enums.TransformKindChoices.SCALE.value:
        return {
            axis: abs(float(factor))
            for axis, factor in zip(outputs, params.get("scale") or [], strict=False)
        }
    if kind == enums.TransformKindChoices.AFFINE.value and params.get("affine"):
        return {
            axis: abs(float(row[index]))
            for index, (axis, row) in enumerate(
                zip(outputs, params["affine"], strict=False)
            )
        }
    if kind in (enums.PartKind.FIELD.value, enums.PartKind.CONSTANT.value):
        return {}
    return dict.fromkeys(outputs, 1.0)


def _parts_scale_alike(edge: "models.Transformation", parts: list[dict]) -> bool:
    """Whether parts that each keep shape also keep it *together*: one stretch per shared distance.

    Each part is classed on its own, so a SCALE z by 2 beside a SCALE (y, x) by 0.1 is two
    similarities side by side -- and together an anisotropic scale of (z, y, x), which keeps no
    angle. Axes are compared only within a metric group (`coords.effective_metric_group`): a
    step in t and a step in x share no distance, so stretching one and not the other changes no
    angle anyone can measure.
    """
    factors: dict[str, float] = {}
    for part in parts:
        factors.update(_part_factors(part))
    if len(set(factors.values())) <= 1:
        return True
    groups: dict[str, set[float]] = {}
    for axis in edge.output.axes.all():
        group = coords_logic.effective_metric_group(
            axis.type.value if hasattr(axis.type, "value") else axis.type,
            axis.metric_group,
        )
        if group is not None and axis.name in factors:
            groups.setdefault(group, set()).add(factors[axis.name])
    return all(len(values) <= 1 for values in groups.values())


def _kind_invariance(
    kind: str, params: dict, steps: tuple[tuple[str, dict], ...] = ()
) -> str:
    """The invariance of one ``(kind, params)`` -- an edge, a step or a part -- a SEQUENCE's read off its steps."""
    if kind in _WRAPPER_KINDS:
        return weakest_invariance(
            _kind_invariance(step_kind, step_params) for step_kind, step_params in steps
        )
    if kind == enums.TransformKindChoices.SCALE.value:
        return _scale_invariance(params.get("scale") or [])
    if kind == enums.TransformKindChoices.AFFINE.value and params.get("affine"):
        return _affine_invariance(params["affine"])
    return _INVARIANCE_BY_KIND.get(kind, enums.TransformInvariance.NONE.value)


def is_reverse_traversable(edge: "models.Transformation") -> bool:
    """Whether a path may walk this edge against its stored direction.

    The BFS is happy to traverse an edge backwards and hand the client an
    ``inverted: true`` step to undo. That is only honest for a map that *has* an
    inverse, and there are two ways not to have one.

    It may collapse dimensions: an edge whose two sides do not have the same number of
    axes states nothing about where the missing ones came from -- placing a (c,y,x)
    dataset into a (t,z,y,x) world says nothing about `t` and `z` -- so inverting it
    would mean inverting a non-square matrix.

    Or its *kind* may have no inverse to give, at any rank: a FIELD, a declared
    non-correspondence. Rank alone was a sufficient rule only for as long as every
    writable kind happened to be invertible, which stopped being true the moment a
    field became writable.
    """
    if edge.kind == enums.TransformKindChoices.BY_DIMENSION.value:
        # Part by part: each part undoes on its own, so each must be square -- an AFFINE part
        # changing rank has no inverse even where the edge's two lists happen to be as long.
        return (
            is_traversable(edge)
            and is_invertible(edge)
            and all(
                len(part.get("input_axes") or ()) == len(part.get("output_axes") or ())
                for part in edge.parts or []
            )
        )
    return (
        is_traversable(edge)
        and is_invertible(edge)
        and len(edge_axis_names(edge, "input")) == len(edge_axis_names(edge, "output"))
    )


#: The kinds whose form is square by construction, so a rank change is not something they can
#: express -- one number per input axis (`_PER_AXIS_KINDS`, spelled out below rather than
#: referenced because that tuple is written for a different check further down), or a
#: pass-through. `assert_edge_rank` refuses to write one across a rank boundary, and
#: `coords.step_forms` raises for one that got written anyway ("only BY_DIMENSION states a rank
#: change"), which is the case `is_condensable` catches. Everything absent here -- the
#: composites, and the whole-matrix kinds -- states its own output rank in its parameters.
_SQUARE_FORM_KINDS = frozenset(
    {
        enums.TransformKindChoices.IDENTITY.value,
        enums.TransformKindChoices.SCALE.value,
        enums.TransformKindChoices.TRANSLATION.value,
    }
)


def is_condensable(edge: "models.Transformation") -> bool:
    """Whether this edge, walked forwards, composes: into affine rows, plus the axes its field map gives.

    The write-time twin of what :func:`condense_path` discovers at read time. Reachability is
    not placement: :func:`is_traversable` refuses only UNMAPPABLE, so a walk happily crosses a
    key and hands back a path that `asAffine` then cannot compose -- a layer accepted at
    creation that no renderer can place. This is the predicate that closes that gap, and it
    mirrors the places `coords.step_forms` and `condense_path` raise.

    **A field map composes; a key does not.** The axes a placing field map gives (a times
    array, a warp) are carried beside the affine rows as `FieldForm`s, so what has to be
    affine is the *rest* of the edge -- its parameters, or a FIELD's pass-through. A key
    (:func:`is_dereference`) places nothing at all.

    **Kind, through the wrapper recursion -- read off the invariance.** Beside a key, `step_forms`
    has one kind with no form at all, an UNMAPPABLE, and a FIELD inside a SEQUENCE has no
    matrix. In the lattice RFC-8 writes down those read DIFFEOMORPHIC and NONE, so
    AFFINE-and-stronger *is* the composable set once the field map is set aside, and
    :func:`invariance_of` already does every hard part -- it recurses into a SEQUENCE's steps,
    reads a BY_DIMENSION's params as its map, and falls back to NONE for a kind it does not
    know, which fails safe in this direction too. **The line to revisit when a kind is added**
    is therefore this one: a new kind is composable exactly when `_INVARIANCE_BY_KIND` puts it
    at AFFINE or above.

    Note the question is about `step_forms`/`compose_forms`, **not** about `coords.has_matrix`,
    whose `MATRIX_KINDS` excludes BY_DIMENSION -- the shape of every ordinary registration
    crossing a rank boundary. Asking the fixed-rank composer here would refuse the common case.

    **Rank, for the one edge the kind gate cannot see.** `assert_edge_rank` checks a SCALE or a
    TRANSLATION against the *input* rank only, so an edge carrying one number per input axis
    between systems of different rank is writable -- and `step_forms` raises for it ("only
    BY_DIMENSION states a rank change") though its invariance reads ISOMETRY. Only
    BY_DIMENSION and the whole-matrix kinds state their own output rank.

    Backwards needs no twin: :func:`is_reverse_traversable` already requires
    :func:`is_invertible`, which excludes FIELD and UNMAPPABLE, and equal rank on the two
    sides -- so every step a walk offers inverted is square and closed-form already.
    """
    if is_dereference(edge):
        return False
    if edge.kind == enums.TransformKindChoices.BY_DIMENSION.value:
        # A placing FIELD part composes as a `FieldForm` beside the affine rows; every other
        # part kind is affine by construction.
        return True
    if (
        _INVARIANCE_RANK.get(invariance_of(edge), 0)
        < _INVARIANCE_RANK[enums.TransformInvariance.AFFINE.value]
    ):
        return False

    if edge.kind not in _SQUARE_FORM_KINDS:
        return True
    return len(edge_axis_names(edge, "input")) == len(edge_axis_names(edge, "output"))


def assert_field_is_dereferenceable(field: "models.CoordinateSystem") -> None:
    """Refuse a FIELD whose map is not something standing in it could dereference.

    A FIELD's map is the *contents* of what lives in the system it names, and what earns it
    a place as an edge is that **standing somewhere in that space yields an id**. Two
    substrates satisfy that, and they differ only in where the answer was materialised:

    - an **array**, whose pixels are the map -- a label mask painted with nucleus ids;
    - a **mesh collection**, whose ids ride on the geometry rows, so a client that picked a
      surface is already holding one and samples nothing;
    - a **network collection**, the same sentence over a wireframe: its object ids ride on
      the geometry rows and the object catalog, so picking a filament is already a
      dereference;
    - an **annotation collection**, whose shapes carry their ``index``: a point inside a
      shape with an area yields it. Only when the collection is alone in its space, or the
      map would be every collection's shapes at once.

    This is the geometry/record-land boundary, and it is checked where the edge is written
    rather than left until someone probes it: **a map out of a table is not a FIELD**, it is
    a foreign key, and it belongs on ``Column.references``. That one needs a *row*
    before it can answer, which is exactly the line this function draws. RFC-7 argues the
    why ("References, not joins"); `docs/field-vs-references.md` works the cases; this is
    where it is enforced.

    Concretely, in a nuclei experiment: the mask painted with nucleus ids *is* a map from
    pixels to nuclei, so it is a FIELD. "This nucleus belongs to track 17" is not -- nothing
    in any space holds it, it is a value in a row -- so it is a reference. Paint a second
    mask whose pixels are track ids and it becomes a FIELD again; what decides is whether
    the answer was materialised where you can stand, never how the relation reads in English.

    Deliberately **not** a store check. A zarr store is attached after its array row exists, so
    "no store yet" is a read-time concern (:func:`core.logic.attribute_plans.resolve_field_store`);
    refusing it here would make the order of two unrelated writes load-bearing.
    """
    if next(iter(field.data_arrays.all()[:1]), None) is not None:
        return
    if next(iter(field.datasets.all()[:1]), None) is not None:
        return
    if next(iter(field.mesh_collections.all()[:1]), None) is not None:
        return
    if next(iter(field.network_collections.all()[:1]), None) is not None:
        return
    collections = list(field.annotation_collections.all()[:2])
    if len(collections) > 1:
        raise ValueError(
            f"Two annotation collections draw in coordinate system '{field.name}', so a point in it does not say whose shape it is in. Key by a collection that owns its space alone."
        )
    if collections:
        return
    if models.ArrayLens.objects.filter(coordinate_system=field).exists():
        raise ValueError(
            f"Only a lens lives in coordinate system '{field.name}': a lens is a selection over a dataset and owns no array, so there is nothing to sample. Name the dataset's own system as the field."
        )
    raise ValueError(
        f"Nothing carrying ids lives in coordinate system '{field.name}', so standing in it dereferences nothing and it cannot be a FIELD's map. A FIELD's map is the contents of an array, the geometry of a mesh or network collection, or the shapes of an annotation collection. "
        "A map out of a *table* is not a FIELD edge -- it does no coordinate work, so no walk can use it: declare it as a column reference (Column.references) instead."
    )


def product_space_tables(tables: "Iterable[models.TableDataset]") -> set[int]:
    """Which of ``tables`` identify an axis themselves -- the product spaces -- in one query.

    The batched form of :func:`identified_axes`, and the one every *loop* must use. Whether a
    table is a product space is a fact about its columns, so asking it per table is an N+1 that
    grows with the graph rather than with the join depth -- the shape
    ``tests/test_column_options.py::test_the_walk_costs_the_same_however_many_columns_there_are``
    exists to catch, and did.

    Returns primary keys rather than names, because the callers hold tables and want a
    membership test, and because a name is not unique.
    """
    identifiers = [table.pk for table in tables]
    if not identifiers:
        return set()
    # Either no-edge identification makes a product space: a `references` pair (the contact-map
    # case) and a `node_references` pair (a network's node or edge table) both mean a row is
    # addressed by more ids than the one the FIELD edge supplies -- exactly what the callers
    # drop such tables for. Still one query.
    return set(
        models.Column.objects.filter(
            table_id__in=identifiers,
            role=enums.ColumnRoleChoices.COORDINATE.value,
            axis_type=enums.AxisTypeChoices.INDEX.value,
        )
        .filter(Q(references__isnull=False) | Q(node_references__isnull=False))
        .values_list("table_id", flat=True)
    )


def identified_axes(system: "models.CoordinateSystem") -> set[str]:
    """The axes of ``system`` that something other than the edge landing on it identifies.

    **Every axis of a FIELD's target must be accounted for** -- by the edge (consumed, passed
    through, or produced) or by its own identification. Until product spaces, the second half
    was empty and the rule reduced to "the edge accounts for all of them", which is what
    :func:`assert_edge_rank` used to say outright.

    Today two things identify a table's axis, both on INDEX coordinate columns only (an INDEX
    axis's values are already ids, so naming what it enumerates is what the enumeration is
    *of*, not a second map competing with the first): a ``references`` naming the table its
    positions enumerate, and a ``node_references`` naming the network collection whose node
    ids they are -- scoped by the sibling axis that collection's objects key, which is what
    keeps a node table's edge producing exactly the one object axis.

    One definition, used by both the rank check and the ``keyedBy`` axis split, because two
    copies of this would be a table the split accepts and the rank check then refuses.

    **Two substrates, one relation**, exactly as a FIELD edge has two: a table says it with a
    COORDINATE column's ``references``, a sparse dataset with a :class:`SparseAxisReference`,
    because a matrix has no columns to hang it on. The sentence is the same either way -- *the
    values along this axis identify rows of that table* -- so it is answered here once rather
    than branched on at every call site.

    Returns an empty set for a system that owns neither, which is every array-backed one: a
    pixel grid's axes are identified by being a grid.
    """
    table = next(iter(system.table_datasets.all()[:1]), None)
    if table is not None:
        return {
            column.name
            for column in table.columns.all()
            if column.role == enums.ColumnRoleChoices.COORDINATE.value
            and column.axis_type == enums.AxisTypeChoices.INDEX.value
            and (
                column.references_id is not None
                or column.node_references_id is not None
            )
        }

    sparse = next(iter(system.sparse_datasets.all()[:1]), None)
    if sparse is not None:
        return {reference.axis for reference in sparse.axis_references.all()}

    return set()


#: The axis types a per-index selector may name: the ones you index rather than measure. A
#: SPACE axis is refused because "at x = 3.7" is not a question a piecewise-constant map
#: answers -- an array whose values are the map (FIELD) answers it exactly, and already exists.
_SELECTABLE_AXIS_TYPES: frozenset[str] = frozenset(
    {
        enums.AxisTypeChoices.CHANNEL.value,
        enums.AxisTypeChoices.TIME.value,
        enums.AxisTypeChoices.INDEX.value,
        enums.AxisTypeChoices.MICROTIME.value,
        enums.AxisTypeChoices.SPECTRUM.value,
    }
)


def selector_admits(
    edge: "models.Transformation",
    at: dict[str, int] | None,
    *,
    admit_scoped: bool = False,
) -> bool:
    """Whether a query standing at ``at`` may cross this edge.

    The one reader of the selector convention, so every walk and the validator agree about what
    a scoped edge means. Four cases, and the middle two are the load-bearing ones:

    * **No selector** -- the edge holds everywhere and is always admitted. Every edge written
      before this column existed is this case, which is why adding selectors changed no answer.
    * **A selector, and the query fixed no coordinate** (``at`` is None or silent about the axis)
      -- **refused**. This is the honest answer rather than the convenient one: where the data
      sits genuinely depends on the channel, so a query that has not said which channel has no
      single answer to be given. Admitting it "just for now" would pick one arbitrarily, which is
      the same class of bug as the pk-ordered tie-break `_bfs_tree` exists to have fixed.
    * **A selector and a matching coordinate** -- admitted.
    * **``admit_scoped``** -- admitted whatever ``at`` says, because the caller is asking a
      different question. "Where is this?" needs a coordinate. "Is this placed *at all*?" does
      not, and must not: a dataset registered per channel is registered, and a caller deciding
      whether to refuse a layer, or which of two reasons an unplaced layer has, would otherwise
      be told a piecewise placement is no placement. Never use it to compose a map -- the edge
      it lets through holds only where its selector says, and a path built through one without
      fixing that coordinate would be asserting the correction everywhere.
    """
    selector = edge.selector
    if not selector:
        return True
    if admit_scoped:
        return True
    if not at:
        return False
    if "region" in selector:
        return regions_logic.admits(selector["region"], at)
    axis = selector.get("axis")
    return axis in at and at[axis] == selector.get("index")


def assert_selector(
    selector: dict | None, input_system: "models.CoordinateSystem"
) -> None:
    """Reject a selector that names no axis of the input system, or one it cannot index.

    Scoped to the **input** side deliberately: the selector says where in the *source* the map
    applies, which is the coordinate a caller is standing at when it asks. The output side has no
    say -- a per-channel correction into a world with no channel axis is exactly the ordinary
    case, and requiring the axis on both sides would refuse it.
    """
    if selector is None or (isinstance(selector, dict) and set(selector) == {"region"}):
        return  # a region is checked by `regions_logic.assert_region`
    if not isinstance(selector, dict) or set(selector) != {"axis", "index"}:
        raise ValueError(
            "A selector is {'axis': <name>, 'index': <int>} and takes no other keys: it names one discrete position along one axis of the input system."
        )

    axis_name, index = selector.get("axis"), selector.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValueError(
            f"A selector's `index` is a non-negative whole number -- a position along an axis -- but got {index!r}."
        )

    axes = {axis.name: axis for axis in input_system.axes.all()}
    if axis_name not in axes:
        raise ValueError(
            f"A selector names axis '{axis_name}', which coordinate system '{input_system.name}' does not have (its axes are {sorted(axes)})."
        )

    axis_type = axes[axis_name].type
    if axis_type not in _SELECTABLE_AXIS_TYPES:
        raise ValueError(
            f"A selector names '{axis_name}', a {axis_type} axis, which is measured rather than indexed -- 'at x = 3.7' is not a position a piecewise map has a value at. "
            "Use FIELD, whose values are the map, for a correction that varies continuously along a spatial axis."
        )


def _axis_pairs(
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    input_names: list[str],
    output_names: list[str],
) -> list[tuple["models.Axis", "models.Axis"]]:
    """The axis rows an edge puts in correspondence, paired positionally by the two name lists.

    Positional, not by name, because that is what every correspondence in this module already
    means: a BY_DIMENSION's ``inputAxes[i]`` maps to its ``outputAxes[i]``, and an IDENTITY's
    lists are equal so the two readings coincide. Rows the systems do not have are skipped
    rather than raising -- the existence check is a separate, earlier rule with its own message.
    """
    by_name_in = {axis.name: axis for axis in input_system.axes.all()}
    by_name_out = {axis.name: axis for axis in output_system.axes.all()}
    pairs = []
    # Not strict: a rank-changing AFFINE part pairs fewer axes than it names on one side.
    for source, target in zip(input_names, output_names, strict=False):
        a, b = by_name_in.get(source), by_name_out.get(target)
        if a is not None and b is not None:
            pairs.append((a, b))
    return pairs


def _assert_units_interchangeable(
    *,
    kind: str,
    pairs: list[tuple["models.Axis", "models.Axis"]],
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
) -> None:
    """Refuse a number-free map between axes whose units are not the same unit.

    **Only for the kinds that carry no magnitudes of their own.** A SCALE, TRANSLATION, AFFINE or
    ROTATION states its own numbers, and whether the author already folded the 1000 in is not
    knowable from the row -- `core.logic.coords._pass_through_factor` declines to guess there for
    exactly this reason, and so does this. An IDENTITY has no such escape: it asserts the two
    spaces *are* the same, so a micrometre axis facing a nanometre one is the claim that one
    nanometre is one micrometre.

    That claim is not merely wrong, it is wrong *twice, differently*. The axis-keyed composer
    (`step_forms` -> `compose_forms`, behind `Layer.asAffine`) applies the 1000; the fixed-rank
    one (`to_matrix` -> `compose`, behind the annotation bounding-box walk) has no units in its
    signature at all and applies 1. One edge, two stored answers, three orders of magnitude
    apart. Refusing the edge closes the divergence at its source rather than teaching a second
    composer about units.

    The repair is to say what was meant: a SCALE of 1000, which is a map that carries numbers and
    is therefore allowed to relate the two.
    """
    mismatched = [
        f"'{a.name}' ({a.unit}) -> '{b.name}' ({b.unit})"
        for a, b in pairs
        if not coords_logic.units_are_interchangeable(a.unit, b.unit)
    ]
    if mismatched:
        raise ValueError(
            f"An {kind} transformation carries no numbers, so it claims the two spaces measure in the same units -- but '{input_system.name}' and '{output_system.name}' disagree on {', '.join(mismatched)}. "
            "Use SCALE, stating the conversion factor, for a map between two different units; 'a.u.' on either side declines the claim and is always accepted."
        )


def _assert_axis_types_correspond(
    *,
    kind: str,
    pairs: list[tuple["models.Axis", "models.Axis"]],
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
) -> None:
    """Refuse a correspondence that maps one kind of axis onto a different kind.

    The named-subset checks above establish that the axes *exist* and pair one for one; none of
    them looks at what the axes are. So ``inputAxes: ["c"], outputAxes: ["z"]`` was accepted, and
    it silently maps a channel index onto a spatial position -- a statement no downstream reader
    can catch, because by then it is only two names and a matrix.

    Type is the honest invariant here rather than name: ``zyx`` versus ``ZYX`` versus ``row/col``
    are all legitimate namings of the same spatial axes, so requiring equal names would refuse
    real registrations. Requiring equal *types* refuses only the maps that change what the
    coordinate means.

    **INDEX is the deliberate exception, on either side.** An enumeration has no metric and no
    place -- that is its definition -- so where its objects sit is not a property it carries but
    exactly the thing a registration establishes. Mapping an object-id axis onto a spatial one is
    the ordinary product-space placement (a table of objects laid into a physical space), and it
    is the same case `_METRIC_KINDS`' INDEX guard above is careful *not* to refuse. Requiring
    equal types here without this exemption would refuse it, which is how the first version of
    this check broke `test_a_field_step_errors_and_names_the_edge`.
    """
    index = enums.AxisTypeChoices.INDEX.value
    crossed = [
        f"'{a.name}' ({a.type}) -> '{b.name}' ({b.type})"
        for a, b in pairs
        if a.type != b.type and index not in (a.type, b.type)
    ]
    if crossed:
        raise ValueError(
            f"A {kind} transformation puts axes in correspondence, but {', '.join(crossed)} relates two different kinds of axis on '{input_system.name}' and '{output_system.name}'. "
            "A channel index is not a position and a time is not a length; a map between them is not a coordinate transformation. Use FIELD (its values are the map) or UNMAPPABLE (nothing corresponds)."
        )


def _assert_epochs_agree(
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    *,
    kind: str | None = None,
    params: dict | None = None,
) -> None:
    """Refuse to relate two clocks that start at different instants *without saying how*.

    ``CoordinateSystem.epoch`` states that ``wall_clock = epoch + t * unit``. Nothing in either
    composer or either walk reads it -- so composing a path across two spaces whose epochs differ
    through an edge that states no offset silently treats their ``t = 0`` as the same instant, and a
    09:00 acquisition aligned against an 11:00 one is two hours wrong with no error anywhere.

    Refused rather than composed, deliberately. Composing the offset would mean an edge whose
    effective parameters depend on a column *neither endpoint's parameters mention*, which is the
    same "a fact stored somewhere no query can find it" this model exists to avoid. So the edge
    has to state it: a TRANSLATION, an AFFINE (which is also how clock *drift* is written -- a
    factor a few ppm off one), or a BY_DIMENSION carrying either. Those are accepted whatever the
    epochs say, because synchronising two clocks is exactly the claim that their nominal offset
    was not quite right. What stays refused is an edge with no constant term on the time axis --
    IDENTITY, SCALE, MAP_AXIS, a scale-only BY_DIMENSION -- which asserts the two zeros coincide
    when the epochs say they do not. (This used to refuse *every* kind, the recommended
    TRANSLATION included; fixed in mikro and elektro together.) Two spaces that share an epoch,
    or where either declines to name one, are unaffected.
    """
    left, right = input_system.epoch, output_system.epoch
    if left is None or right is None or left == right:
        return
    output_clock = next(
        (
            axis.name
            for axis in output_system.axes.all()
            if axis.type == enums.AxisTypeChoices.TIME.value
        ),
        None,
    )
    has_clock = output_clock is not None and any(
        axis.type == enums.AxisTypeChoices.TIME.value
        for axis in input_system.axes.all()
    )
    if not has_clock:
        return
    if _states_an_offset(kind, params or {}, clock=output_clock):
        return
    raise ValueError(
        f"'{input_system.name}' and '{output_system.name}' both carry a time axis but anchor it to different instants ({left.isoformat()} and {right.isoformat()}), and a {kind or 'relation'} "
        "states no offset between them -- it would assert that those two instants are the same moment. State the offset: a TRANSLATION on the time axis, or an AFFINE "
        "(a factor and an offset, which is also how drift is written), or give the two spaces the same epoch."
    )


#: The kinds whose parameters can state a constant term on an axis. Everything else -- IDENTITY,
#: SCALE, MAP_AXIS -- maps zero onto zero by construction.
_OFFSET_KINDS = frozenset(
    {"TRANSLATION", "AFFINE", "ROTATION", "BY_DIMENSION", "SEQUENCE"}
)

#: The part kinds that can state a constant term: a FIELD part's values are the positions themselves.
_OFFSET_PART_KINDS = frozenset({"TRANSLATION", "AFFINE", "ROTATION", "FIELD"})


def _states_an_offset(kind: str | None, params: dict, *, clock: str) -> bool:
    """Whether an edge of this kind, with these parameters, says where one zero sits on the other.

    A SEQUENCE (whose steps are checked as they are written) counts. A BY_DIMENSION is judged
    by the part that produces the output's time axis ``clock`` (its parts handed in as
    ``params["parts"]``): that part must be able to state an offset -- a translation, a matrix,
    or a FIELD, whose values are the instants. Another part's offset says nothing about time: an
    IDENTITY on ``t`` beside a TRANSLATION on ``x`` still equates the two zeros. A BY_DIMENSION
    no part of which produces ``clock`` says nothing about time at all, so it equates nothing.
    """
    kind = getattr(kind, "value", kind)
    if kind not in _OFFSET_KINDS:
        return False
    if kind == "BY_DIMENSION":
        timed = [
            part
            for part in params.get("parts") or []
            if clock in (part.get("output_axes") or [])
        ]
        return not timed or all(
            part.get("kind") in _OFFSET_PART_KINDS for part in timed
        )
    return True


def assert_edge_rank(
    *,
    kind: str,
    params: dict,
    input_axes: list[str] | None,
    output_axes: list[str] | None,
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    parts: list[dict] | None = None,
) -> None:
    """Enforce that an edge's parameters have the rank its endpoints imply.

    None of this was checked before: a three-entry scale into a four-axis world was
    written without complaint, and `to_matrix` then wrote its last entry into the
    homogeneous corner of the matrix -- which does not raise, it just quietly scales
    everything. The endpoints already say what the rank must be, so an edge that
    disagrees with them is not a judgement call.

    UNMAPPABLE is the one kind with no rank to disagree with. It maps nothing, so there
    is nothing for a rank to be the rank *of*, and relating a (c,y,x) image to a
    one-axis table of objects is not an error to be caught but the entire point.

    """
    if kind == enums.TransformKindChoices.UNMAPPABLE.value:
        return

    input_names = [axis.name for axis in input_system.axes.all()]
    output_names = [axis.name for axis in output_system.axes.all()]

    # Two clocks anchored to different instants cannot be related by an edge that says nothing
    # about the offset. Checked for every kind, before the per-kind branches: it is a fact about
    # the two *spaces*, not about the map, so no kind is exempt from it.
    _assert_epochs_agree(
        input_system,
        output_system,
        kind=kind,
        params={"parts": parts or []}
        if kind == enums.TransformKindChoices.BY_DIMENSION.value
        else params,
    )

    if kind == enums.TransformKindChoices.BY_DIMENSION.value:
        # A BY_DIMENSION's rank is its parts': each is checked against its own axes by
        # `assert_parts`, which is the only thing that can say what a part's numbers mean.
        return

    # An INDEX axis has no metric -- that is its definition, not an omission -- so the kinds
    # that do arithmetic on a coordinate mean nothing over it. Checked here rather than left
    # to the rank check below, which would happily accept `scale: [2.0]` on a space of object
    # ids and write "object 3 x 2 = object 6" without complaint.
    if kind in _METRIC_KINDS:
        # Not BY_DIMENSION, whose map over a named INDEX axis is a relabelling the product
        # writes on purpose: a derivation keying a table by `cell_id = cell + 1` is a
        # BY_DIMENSION translating one index axis onto another (`tests/test_plan_array_hops.py`).
        indexed = [
            f"'{axis.name}' on '{system.name}'"
            for system, names in (
                (input_system, input_names),
                (output_system, output_names),
            )
            for axis in system.axes.all()
            if axis.type == enums.AxisTypeChoices.INDEX.value and axis.name in names
        ]
        if indexed:
            raise ValueError(
                f"A {kind} transformation does arithmetic on a coordinate, but {', '.join(indexed)} is an INDEX axis, which has no metric: the distance between object 3 and object 4 means nothing, so scaling or offsetting it does too. Relate an index space with FIELD (its values are the map) or UNMAPPABLE (nothing corresponds)."
            )
        # A CATEGORY has even less: its positions are the values a column holds -- 'control',
        # 'treated' -- so there is no number to scale. A whole edge cannot leave it out (it acts
        # on every axis), which is why a space with a CATEGORY axis takes its arithmetic as
        # BY_DIMENSION parts naming the axes they act on, and an IDENTITY part for the category.
        categorical = [
            f"'{axis.name}' on '{system.name}'"
            for system in (input_system, output_system)
            for axis in system.axes.all()
            if axis.type == enums.AxisTypeChoices.CATEGORY.value
        ]
        if categorical:
            raise ValueError(
                f"A {kind} transformation does arithmetic on every axis of its spaces, but {', '.join(categorical)} is a CATEGORY axis, whose positions are a column's values and have no metric. "
                "Use BY_DIMENSION: name the measured axes in the parts that act on them, and pass the category through with an IDENTITY part."
            )

    if kind == enums.TransformKindChoices.IDENTITY.value:
        # IDENTITY carries no parameters, so nothing below would check it -- and it is the
        # default for a derivation, where it means "the new pixels ARE the old pixels".
        # Between systems whose axes differ that is not an identity at all, it is a
        # rank-changing claim wearing an identity's clothes. A derivation that drops or
        # adds an axis (a projection) is a BY_DIMENSION naming the axes it keeps.
        if input_names != output_names:
            raise ValueError(
                f"An IDENTITY transformation says the two spaces are the same, but '{input_system.name}' has axes {input_names} and '{output_system.name}' has {output_names}. Use BY_DIMENSION, naming the axes it acts on, for a map that drops or reorders axes."
            )
        _assert_units_interchangeable(
            kind=kind,
            pairs=_axis_pairs(input_system, output_system, input_names, output_names),
            input_system=input_system,
            output_system=output_system,
        )
        return

    if kind == enums.TransformKindChoices.MAP_AXIS.value:
        input_axes, output_axes = input_axes or [], output_axes or []
        if not input_axes or not output_axes:
            raise ValueError(
                f"A {kind} transformation must name the axes it acts on, in `inputAxes` and `outputAxes`. That naming IS the map: the axes it does not name are the ones it leaves untouched."
            )
        if len(input_axes) != len(output_axes):
            raise ValueError(
                f"A {kind} transformation maps its input axes onto its output axes one for one, but was given {len(input_axes)} ({input_axes}) and {len(output_axes)} ({output_axes})"
            )
        for names, axes, side, system in (
            (input_names, input_axes, "input", input_system),
            (output_names, output_axes, "output", output_system),
        ):
            if len(set(axes)) != len(axes):
                raise ValueError(
                    f"A {kind} transformation names the {side} axis {axes} more than once"
                )
            unknown = [axis for axis in axes if axis not in names]
            if unknown:
                raise ValueError(
                    f"A {kind} transformation names {side} axes {unknown} that do not exist on coordinate system '{system.name}' (its axes are {names})"
                )
        if kind == enums.TransformKindChoices.MAP_AXIS.value and sorted(
            input_names
        ) != sorted(output_names):
            # A permutation relabels; it does not reshape. `permutation_matrix` synthesizes
            # the matrix over the *input* system's axis order and sends each axis to
            # `mapping.get(axis, axis)` -- so an axis name the input system does not have is
            # not a permutation of anything, and it raises NonAffineTransformError deep in
            # the composer, at read, in a message about a matrix rather than about the edge
            # somebody authored. The condition that makes that function total is exactly
            # this one, so it is checked here, where the author can still fix it. A map
            # between genuinely different axis sets is a BY_DIMENSION.
            raise ValueError(
                f"A MAP_AXIS transformation permutes the axes of one coordinate vector, so both systems carry the same axis names -- but '{input_system.name}' has {sorted(input_names)} and '{output_system.name}' has {sorted(output_names)}. "
                "Use BY_DIMENSION, naming the axes it acts on, to relate two different sets of axes."
            )
        if set(input_axes) != set(output_axes):
            # The named axes are the cycle the permutation runs; an axis it does not name stays
            # where it is. So the two lists must name the same axes: `[y] -> [x]` sends y to x
            # while x also stays x, which sums two axes into one and leaves y empty -- a
            # collapse, not a relabelling, and `invert_step` would "undo" it by swapping lists.
            raise ValueError(
                f"A MAP_AXIS transformation permutes the axes it names among themselves, so `inputAxes` and `outputAxes` must name the same axes in some order -- but {input_axes} and {output_axes} do not. "
                "Name every axis the permutation moves on both sides, e.g. inputAxes ['y', 'x'] and outputAxes ['x', 'y']."
            )

        # The named pairs must relate the same *kind* of coordinate. Checked after the
        # existence and one-for-one rules above, so the pairing this reads is already known
        # to be well formed. Units are deliberately not checked here: a BY_DIMENSION's named
        # axes carry its parameters, so it is one of the kinds that states its own magnitudes
        # (see `_assert_units_interchangeable`), and its *unnamed* pass-through axes are
        # already converted correctly by `_by_dimension_forms` rather than being a divergence
        # to close.
        _assert_axis_types_correspond(
            kind=kind,
            pairs=_axis_pairs(input_system, output_system, input_axes, output_axes),
            input_system=input_system,
            output_system=output_system,
        )

        # A BY_DIMENSION's optional parameters act on the *named* axes -- that is the
        # whole point of naming them -- so the rank they are checked against is the
        # subset's, not the system's. A MAP_AXIS never carries parameters at all: it is a
        # pure permutation whose matrix is synthesized from the axis lists at read time.
        rank_in, rank_out = len(input_axes), len(output_axes)
    else:
        rank_in, rank_out = len(input_names), len(output_names)
        # A *per-axis* kind carries one number per input axis, so the matrix it lowers to is
        # square at the input's rank and cannot reach a different output rank -- and only
        # the input rank is checked below, so `scale: [2, 2]` from a (y,x) grid into a
        # (t,z,y,x) world used to be written without complaint. It surfaced far away:
        # `to_matrix` raises NonAffineTransformError, which the extent walk swallows into
        # ExtentState.NON_AFFINE, leaving the source permanently unboundable in every
        # spatial query over that space, with no error ever reaching its author.
        #
        # Deliberately not AFFINE or ROTATION, which carry a whole matrix: theirs is
        # M x (N+1) and rectangular *by design*, so a rank-changing one is well-defined and
        # is exactly what the rank check below already holds them to.
        if kind in _PER_AXIS_KINDS and rank_in != rank_out:
            raise ValueError(
                f"A {kind} transformation carries one number per input axis, so the map it describes is square and relates spaces of equal rank -- but '{input_system.name}' has {rank_in} axes {input_names} and '{output_system.name}' has {rank_out} {output_names}. Use BY_DIMENSION, naming the axes it acts on, to place data into a space of a different rank."
            )

        # A ROTATION carries a whole matrix, so it escapes the per-axis rule above and lands
        # in the rectangular M x (N+1) check below -- which happily accepts a "rotation"
        # between a 2-axis grid and a 3-axis world. A rotation is square by *definition*: it
        # is an element of the orthogonal group of one space, and there is no such thing
        # between two spaces of different rank. Its own guard rather than an entry in
        # `_PER_AXIS_KINDS`, whose message is about one-number-per-axis and would read
        # wrongly here.
        if kind == enums.TransformKindChoices.ROTATION.value and rank_in != rank_out:
            raise ValueError(
                f"A ROTATION is a rotation *of* a space, so it relates a space to itself and its matrix is square -- but '{input_system.name}' has {rank_in} axes {input_names} and '{output_system.name}' has {rank_out} {output_names}. "
                "Use AFFINE for a rank-changing matrix, or BY_DIMENSION to rotate the axes the two spaces share."
            )

    # A per-axis kind binds its i-th number to the i-th axis of the *input* system, and
    # `_forms_from_matrix` then labels row i with output axis i. So the two systems' axis
    # orders are not incidental to it: they are the whole of what the numbers mean. A SCALE
    # from a (z,y,x) grid into a space declared (x,y,z) was accepted, and the factor meant for
    # z landed on x -- no error at write, none at read, and `compose_forms` carried the
    # transposition into every AxisExtent, asAffine and inView answer downstream.
    #
    # IDENTITY already holds itself to exactly this (ordered equality, above) and MAP_AXIS to
    # the weaker set equality, because a permutation is what MAP_AXIS is *for*. This closes the
    # gap between them.
    #
    # Deliberately NOT applied to AFFINE. `_forms_from_matrix` labels an affine's rows by the
    # output axes and its columns by the input axes -- both orders are the author's explicit
    # statement, and a rank- and name-changing AFFINE is legal by design (see
    # `test_a_rank_changing_edge_is_not_walked_backwards`). There is no rule to check there,
    # only a guess.
    if kind in _NAME_ORDERED_KINDS and input_names != output_names:
        raise ValueError(
            f"A {kind} transformation carries one number per axis, in the input system's order, so the two systems must name their axes the same way -- but '{input_system.name}' has {input_names} and '{output_system.name}' has {output_names}. "
            "Its numbers would be read against the wrong axes with nothing to say so. Use BY_DIMENSION, which names the axes it acts on and can state a reorder honestly, or MAP_AXIS for a pure permutation."
        )

    for field in ("scale", "translation"):
        vector = params.get(field)
        if vector is not None and len(vector) != rank_in:
            raise ValueError(
                f"A {kind} transformation's `{field}` has one entry per input axis: expected {rank_in}, got {len(vector)}"
            )

    affine = params.get("affine")
    if affine is not None:
        if len(affine) != rank_out:
            raise ValueError(
                f"A {kind} transformation's `affine` has one row per output axis: expected {rank_out} rows, got {len(affine)}"
            )
        if any(len(row) != rank_in + 1 for row in affine):
            raise ValueError(
                f"A {kind} transformation's `affine` rows have one column per input axis plus the translation: expected {rank_in + 1} entries per row, got {[len(row) for row in affine]}"
            )
        if kind == enums.TransformKindChoices.ROTATION.value:
            assert_mixed_axes_share_metric(
                affine,
                list(input_system.axes.all()),
                list(output_system.axes.all()),
                noun=f"This ROTATION from '{input_system.name}' to '{output_system.name}'",
            )


def _mixes(vector: "Sequence[float]") -> bool:
    """Whether one row or column of a linear part draws on more than one axis."""
    return sum(1 for value in vector if abs(value) > 1e-12) > 1


def assert_mixed_axes_share_metric(
    affine: "Sequence[Sequence[float]]",
    input_axes: "Sequence[models.Axis]",
    output_axes: "Sequence[models.Axis]",
    *,
    noun: str,
) -> None:
    """Refuse a rotation that mixes axes which share no distance.

    A rotation is a claim about lengths and angles -- `invariance_of` reports it as an
    ISOMETRY -- and both need one distance across the axes it turns into each other. Physical
    space has one (a SPACE axis is in ``"space"`` by default); area beside volume does not,
    and neither does a time axis beside x, so a "rotation" between them is an affine map
    claiming a guarantee nobody can keep. It is refused, and AFFINE says the same map honestly.

    Only the axes the matrix **mixes** need the distance: an axis whose column (or row) is a
    unit vector is passed through, so a full-grid rotation of ``(t, z, y, x)`` that turns only
    y and x needs nothing of t. A signed permutation mixes nothing and passes too.
    """
    rank_in = len(input_axes)
    linear = [list(row[:rank_in]) for row in affine]
    mixed_inputs = [
        input_axes[column]
        for column in range(rank_in)
        if _mixes([row[column] for row in linear])
    ]
    mixed_outputs = [
        output_axes[index]
        for index, row in enumerate(linear)
        if index < len(output_axes) and _mixes(row)
    ]
    for side, axes in (("input", mixed_inputs), ("output", mixed_outputs)):
        if not axes:
            continue
        groups = {
            axis.name: coords_logic.effective_metric_group(axis.type, axis.metric_group)
            for axis in axes
        }
        distinct = set(groups.values())
        if None in distinct or len(distinct) > 1:
            described = ", ".join(
                f"'{name}' ({group or 'no metric group'})"
                for name, group in groups.items()
            )
            raise coords_logic.MetricGroupError(
                f"{noun} turns the {side} axes {described} into one another, and a rotation needs one distance across the axes it mixes -- they must share a metric group. "
                "Declare `metricGroup` on axes that genuinely share one (two spectral axes of one detector), or use AFFINE, which maps without claiming lengths and angles survive."
            )


def write_relation_edge(
    *,
    name: str,
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    kind: str,
    scale: list[float] | None = None,
    translation: list[float] | None = None,
    affine: list[list[float]] | None = None,
    input_axes: list[str] | None = None,
    output_axes: list[str] | None = None,
    parts: list[dict] | None = None,
    reason: str | None = None,
    value_relation: "enums.ValueRelation | str | None" = None,
    origin: str = enums.OriginChoices.COMPUTED.value,
    role: str | None = None,
    shapes: "Sequence[tuple[models.Annotation, int | None]]" = (),
    mesh_collection: "models.MeshCollection | None" = None,
    mesh_object: int | None = None,
    ctx: CreationContext,
) -> "models.Transformation":
    """The one place a client-authored "this came from that" edge is written.

    A derived dataset, a mesh collection and a feature table all say the same kind of
    thing -- *my space, and how it relates to the space I was computed from* -- so they say
    it the same way, and the rank check that catches a projection wearing an identity's
    clothes catches it once for all three.

    A derivation may state any kind a registration may: same union, same guards, one
    delegation. What stays derivation-specific is the validity -- always MANUAL,
    deliberately not a parameter, because a derivation is an authored claim about where
    data came from, never something the server derived or anyone validated.

    ``value_relation`` is the derivation's second, orthogonal statement: what happened
    to the *numbers* (a threshold is spatially IDENTITY with CATEGORIZED values). It
    rides the same row because it is a fact about the same event -- a parallel lineage
    table for it was tried once and deleted (RFC-6).

    ``shapes`` are the shapes an ANNOTATION or labelled ANNOTATION_COLLECTION source names,
    each with the label value it became (None when the data was computed along or within
    it): the output is then their collection's drawing space, and member rows say which. Derivation-only, like the validity: a registration places
    data and is about no shape. ``mesh_collection`` and ``mesh_object`` are the same
    sentence for one object of a mesh collection (a MESH_OBJECT source).
    """
    return build_registration_edge(
        input_system=input_system,
        output_system=output_system,
        kind=kind,
        name=name,
        scale=scale,
        translation=translation,
        affine=affine,
        input_axes=input_axes,
        output_axes=output_axes,
        parts=parts,
        reason=reason,
        validity=None,  # defaults to MANUAL inside: an authored claim, never VALIDATED
        value_relation=value_relation,
        origin=origin,
        role=role,
        shapes=shapes,
        mesh_collection=mesh_collection,
        mesh_object=mesh_object,
        ctx=ctx,
    )


def create_collection_system(
    *,
    name: str,
    axes: list,
    owner: "models.MeshCollection | models.NetworkCollection | models.TableDataset | models.AnnotationCollection | models.ScalarDataset | None" = None,
    drawing: bool = False,
    ctx: CreationContext,
) -> "models.CoordinateSystem":
    """The coordinate system a collection owns, with its axes.

    Pixel axes, not calibrated ones: a mesh collection's vertices are in the voxel grid
    they were extracted from, a feature table's rows are enumerated, and an annotation
    collection's shapes are drawn in the grid of whatever it registers into. None carries
    a unit, and a unit is the only thing `create_physical_axes` would add.

    A collection is the one caller whose axes arrive straight from the client, and the
    order it gives is the order they are written in. No axis *type* ordering is required of
    it: `resolve_render_axes` finds the time, channel and phasor axes by type rather than by
    position, so where they sit among the spatial ones changes nothing. What it does read is
    the relative order of the spatial axes, and that is a convention it falls back to rather
    than a rule anything can check -- a collection declaring `x, y, z` gets `x=z`, which is
    item 14 of the proposals doc and is not fixed by ordering by type.
    """
    system = models.CoordinateSystem.objects.create(
        name=name,
        creator=ctx.user,
        organization=ctx.organization,
    )
    create_pixel_axes(system, axes, drawing=drawing)
    if owner is not None:
        # The collection moves *into* the space. Two writes here rather than one only
        # because the caller already saved the collection to name the space after it.
        owner.coordinate_system = system
        owner.save(update_fields=["coordinate_system"])
    return system


#: The parameters each directly-creatable edge kind requires. BY_DIMENSION requires none:
#: it is the axis *naming* that carries the map, and any parameters it carries act on the
#: axes it names. UNMAPPABLE requires none because it *has* none, and rejects them below.
_PARAMS_BY_KIND: dict[str, tuple[str, ...]] = {
    enums.TransformKind.IDENTITY.value: (),
    enums.TransformKind.SCALE.value: ("scale",),
    enums.TransformKind.TRANSLATION.value: ("translation",),
    enums.TransformKind.AFFINE.value: ("affine",),
    enums.TransformKind.ROTATION.value: ("affine",),
    enums.TransformKind.MAP_AXIS.value: (),
    enums.TransformKind.BY_DIMENSION.value: (),
    enums.TransformKind.UNMAPPABLE.value: (),
}

#: The kinds whose map is the axis naming itself, so `input_axes`/`output_axes` belong on
#: the row. Every other kind acts on every axis in the systems' own order: stored axis
#: names there would not be ignored, they would silently override what `edge_axis_names`
#: reports as the parameter ordering -- so they are rejected, and never persisted.
_AXIS_KINDS = (
    enums.TransformKind.MAP_AXIS.value,
    enums.TransformKind.BY_DIMENSION.value,
)


def _assemble_edge_params(
    *,
    kind: str,
    noun: str,
    scale: list[float] | None,
    translation: list[float] | None,
    affine: list[list[float]] | None,
    input_axes: list[str] | None,
    output_axes: list[str] | None,
    reason: str | None,
    embeds: bool = False,
) -> dict:
    """The params dict an edge of ``kind`` stores -- exactly what the kind reads, or an error.

    The GraphQL surface already rejects a parameter that contradicts the kind (the
    transform input is a discriminated union whose members forbid what is not theirs),
    so through the API these raises are unreachable. They are the same contract for the
    callers below it: an internal writer that slips a translation onto a SCALE edge gets
    an error here, not a row whose extra key nothing ever reads.
    """
    supplied = {"scale": scale, "translation": translation, "affine": affine}
    allowed = set(_PARAMS_BY_KIND[kind])

    stray = sorted(
        param
        for param, value in supplied.items()
        if value is not None and param not in allowed
    )
    if stray:
        raise ValueError(
            f"A {kind} {noun} does not read `{stray[0]}`: drop it, or use the kind whose map it is."
        )

    if (input_axes or output_axes) and kind not in _AXIS_KINDS:
        raise ValueError(
            f"A {kind} {noun} acts on every axis, in the input system's own order, so it takes no `inputAxes`/`outputAxes`. Use BY_DIMENSION or MAP_AXIS to act on named axes."
        )

    if reason and kind != enums.TransformKind.UNMAPPABLE.value:
        raise ValueError(
            f"`reason` belongs to an UNMAPPABLE edge; a {kind} {noun}'s story is its parameters."
        )

    params: dict = {}
    for param in _PARAMS_BY_KIND[kind]:
        value = supplied[param]
        if value is None:
            raise ValueError(f"A {kind} {noun} requires `{param}`")
        params[param] = value

    if reason:
        params["reason"] = reason

    assert_edge_values(params, noun=noun, embeds=embeds)
    return params


def assert_edge_values(
    params: dict, *, noun: str = "transformation", embeds: bool = False
) -> None:
    """Reject parameters that describe a map collapsing an axis.

    The same two rules the transform union's members enforce above the API
    (:func:`~core.inputs.coords.assert_no_collapsed_factors` and
    :func:`~core.inputs.coords.assert_no_collapsed_rows`), held here for the callers below
    it -- the same two-altitude contract ``_assemble_edge_params`` already holds for stray
    parameters, and for the same reason: the union makes a bad value unrepresentable
    through GraphQL, and nothing makes it unrepresentable to an internal writer.

    A ``translation`` has no collapsing value -- every offset, zero included, is a real
    offset -- so it is not checked.

    Three rules, not two, since the singularity check joined them: a matrix may collapse an
    axis without any row of it being zero (``[[1, 1, 0], [1, 1, 0]]``), and that is the case
    :func:`is_invertible` documents itself as unable to catch. It reads the *shape* rather
    than the kind -- this function is handed a params dict and has no kind to branch on --
    which is exactly right: what decides whether the question applies is whether the linear
    part is square, and a rank-changing AFFINE's is not.
    """
    scale = params.get("scale")
    if scale is not None:
        assert_no_collapsed_factors(scale, noun=noun)

    affine = params.get("affine")
    if affine is not None:
        assert_no_collapsed_rows(affine, noun=noun, embeds=embeds)
        assert_nonsingular_matrix(affine, noun=noun)


def updatable_params(kind: str) -> tuple[str, ...]:
    """The parameter fields a refinement of a ``kind`` edge may touch.

    Derived from the same tables creation reads, so the two gates cannot drift. A kind
    that is not directly creatable (a SEQUENCE wrapper) refines nothing
    here: its parameters live on its steps.
    """
    return tuple(
        param
        for param in _PARAMS_BY_KIND.get(kind, ())
        if param in ("scale", "translation", "affine")
    )


#: The axis types that make an array readable as a FIELD's map: its *value* axis, whose
#: positions enumerate the components of each value. The type is the whole statement --
#: COORDINATE for absolute positions, DISPLACEMENT for offsets -- and it lives here, on the
#: array, rather than on the edge, because it is a property of the data. Two edges reading
#: one field cannot disagree about what its numbers mean.
_VALUE_AXIS_TYPES = (
    enums.AxisTypeChoices.COORDINATE.value,
    enums.AxisTypeChoices.DISPLACEMENT.value,
)

#: The metric kinds: the ones whose parameters do arithmetic on a coordinate. None of them
#: may touch an INDEX axis. An INDEX coordinate is an id -- object 3, row 7 -- and it has no
#: metric by definition, so object 3 x 2 = object 6 is not a wrong number but a meaningless
#: one. `assert_edge_rank` cannot catch it: it checks that a scale vector has one entry per
#: axis, never whether scaling *that* axis means anything.
_METRIC_KINDS = (
    enums.TransformKind.SCALE.value,
    enums.TransformKind.TRANSLATION.value,
    enums.TransformKind.AFFINE.value,
    enums.TransformKind.ROTATION.value,
)

#: The metric kinds carrying one number *per input axis*, as opposed to a whole matrix. The
#: distinction is a rank one: a vector of length N lowers to a square N x N matrix, so such
#: an edge cannot relate spaces of different rank -- while an AFFINE's M x (N+1) is
#: rectangular by design and relates them perfectly well (a (t,z,y,x) world into a (c,y,x)
#: grid is an ordinary authored edge, `test_a_rank_changing_edge_is_not_walked_backwards`).
#: The kinds whose parameters are read against the axis order of both systems, so the two must
#: agree on their axis names *in order*. SCALE and TRANSLATION carry one number per axis;
#: ROTATION is square by definition and its matrix is indexed the same way. AFFINE is
#: deliberately absent -- see the check in `assert_edge_rank` for why.
_NAME_ORDERED_KINDS = (
    enums.TransformKind.SCALE.value,
    enums.TransformKind.TRANSLATION.value,
    enums.TransformKind.ROTATION.value,
)

_PER_AXIS_KINDS = (
    enums.TransformKind.SCALE.value,
    enums.TransformKind.TRANSLATION.value,
)


def assert_field_part(
    *,
    field: "models.CoordinateSystem",
    part: dict,
    consumed: list[str],
    produced: list[str],
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
) -> dict:
    """Validate a FIELD part and return the params it stores.

    ``consumed`` are the axes the array is read along, ``produced`` the axes its values give;
    that they exist and no other part names them is `assert_parts`'.

    **What is checked is what the rows can say.** The field is something standing in yields a
    value (`assert_field_is_dereferenceable`). Its value axis is elidable: absent means scalar,
    and scalar produces exactly one axis -- a label mask, a times array; a COORDINATE value
    axis means the values are positions, a DISPLACEMENT one offsets. An array field is indexed
    by one axis per consumed axis, one value per position where the input has data. The
    values' *range* is **declared** (``min``/``max``) because the server never reads array
    contents; a field read along one axis -- a lookup -- must declare it. A ``unit`` must
    reach every produced axis' unit, because a field map states its values' unit and can
    therefore convert.

    Materialized once, so no walk reads axis rows to decide: ``values`` (SCALAR, COORDINATE or
    DISPLACEMENT), ``spatial`` (a produced axis is SPACE: the map bends straight lines) and
    ``dereference`` (it produces an INDEX axis -- object ids, which have no metric: a key, which
    no walk places anything through -- see :func:`is_dereference`).
    """
    outputs = {row.name: row for row in output_system.axes.all()}

    assert_field_is_dereferenceable(field)

    value_axes = [axis for axis in field.axes.all() if axis.type in _VALUE_AXIS_TYPES]
    if len(value_axes) > 1:
        raise ValueError(
            f"A field's values are one thing, so its system carries at most one value axis, but '{field.name}' has {[axis.name for axis in value_axes]}. Two value axes would be two answers to 'what are these numbers'."
        )
    if not value_axes and len(produced) != 1:
        raise ValueError(
            f"Field '{field.name}' carries no value axis, so its values are scalar and produce exactly one axis, but this edge says they produce {list(produced)}. Give the field a COORDINATE (positions) or DISPLACEMENT (offsets) value axis to produce more than one."
        )

    datasets = list(field.datasets.all()[:2])
    if len(datasets) > 1:
        raise ValueError(
            f"A field's array is the one dataset living in its own system, but '{field.name}' holds {len(datasets)}. Upload the values as a dataset of their own"
        )
    if datasets and field.pk != input_system.pk:
        # A self-field (a mask) is its input's own grid, so it is indexed by it by construction.
        dataset = datasets[0]
        names, shape = list(dataset.axis_names), list(dataset.shape_list or [])
        value_names = {axis.name for axis in value_axes}
        index_axes = [name for name in names if name not in value_names]
        if len(index_axes) != len(consumed):
            raise ValueError(
                f"A field read along {list(consumed)} is indexed by one axis per consumed axis, but '{dataset.name}' is indexed by {index_axes}"
            )
        if len(shape) == len(names):
            for axis, index_axis in zip(consumed, index_axes, strict=True):
                extent = _axis_extent(input_system, axis)
                if extent is not None and extent != int(shape[names.index(index_axis)]):
                    raise ValueError(
                        f"A field holds one value per position of '{axis}', which has {extent}, but '{dataset.name}' holds {shape[names.index(index_axis)]} along '{index_axis}'"
                    )

    unit = part.get("unit")
    if unit:
        for axis in produced:
            if coords_logic.unit_factor(unit, outputs[axis].unit) is None:
                raise ValueError(
                    f"A field's values are in '{unit}', which has no conversion to '{axis}' in '{outputs[axis].unit}'"
                )

    low, high = part.get("min"), part.get("max")
    if (low is None) != (high is None):
        raise ValueError(
            "A field's range is declared as `min` and `max` together, or not at all"
        )
    if low is not None and not float(high) > float(low):
        raise ValueError(
            f"A field's values strictly increase, so its last value ({high}) must be greater than its first ({low})"
        )

    # An INDEX axis has no metric, so a value landing on one is an id, never a position:
    # whatever holds that axis -- a table, a matrix, an array of objects -- the field is a key.
    dereference = any(
        outputs[axis].type == enums.AxisTypeChoices.INDEX.value for axis in produced
    )
    if not value_axes and len(consumed) == 1 and not dereference and low is None:
        raise ValueError(
            "A field read along one axis is a lookup, and its values strictly increase from `min` to `max`: declare both. The server never reads array contents, so the writer vouches for them the way a table's writer vouches for its dtypes."
        )

    return {
        "unit": unit or None,
        "min": float(low) if low is not None else None,
        "max": float(high) if high is not None else None,
        "values": value_axes[0].type if value_axes else "SCALAR",
        "spatial": any(
            outputs[axis].type == enums.AxisTypeChoices.SPACE.value for axis in produced
        ),
        "dereference": dereference,
    }


def resolve_part_fields(
    parts: list[dict] | None, resolve: "Callable[[str], models.CoordinateSystem]"
) -> list[dict] | None:
    """Lowered parts with each FIELD part's system ID resolved, by ``resolve`` (the request-scoped, org-checked fetch)."""
    if parts is None:
        return None
    return [
        {**part, "field": resolve(part["field"])}
        if part.get("field") is not None
        else part
        for part in parts
    ]


_PART_KINDS = frozenset(kind.value for kind in enums.PartKind)
_SQUARE_PART_KINDS = frozenset(
    {
        enums.PartKind.IDENTITY.value,
        enums.PartKind.SCALE.value,
        enums.PartKind.TRANSLATION.value,
        enums.PartKind.ROTATION.value,
    }
)
_MATRIX_PART_KINDS = frozenset(
    {enums.PartKind.AFFINE.value, enums.PartKind.ROTATION.value}
)


def _constant_part(
    part: dict,
    produced: list[str],
    outputs: dict,
    output_system: "models.CoordinateSystem",
) -> dict:
    """A CONSTANT part as stored: ids onto INDEX axes only, so it is always a key."""
    stray = [
        name
        for name in ("scale", "translation", "affine", "field", "unit", "min", "max")
        if part.get(name) is not None
    ]
    if stray:
        raise ValueError(
            f"A CONSTANT part's map is its `constant`, so it takes no `{stray[0]}`"
        )
    constant = part.get("constant")
    if constant is None or len(constant) != len(produced):
        raise ValueError(
            f"A CONSTANT part takes one id per output axis in `constant`: expected {len(produced)}, got {constant}"
        )
    unindexed = [
        name
        for name in produced
        if outputs[name].type != enums.AxisTypeChoices.INDEX.value
    ]
    if unindexed:
        raise ValueError(
            f"A CONSTANT part keys ids, so its output axes are INDEX axes; {unindexed} of '{output_system.name}' are not"
        )
    if any(int(value) != value or value < 0 for value in constant):
        raise ValueError(
            f"A CONSTANT part's ids are non-negative integers, got {constant}"
        )
    return {
        "kind": enums.PartKind.CONSTANT.value,
        "input_axes": [],
        "output_axes": produced,
        "params": {"constant": [int(value) for value in constant], "dereference": True},
    }


def assert_parts(
    parts: list[dict],
    *,
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
) -> tuple[list[dict], list[tuple[int, "models.CoordinateSystem"]]]:
    """Validate a BY_DIMENSION's parts; return them as stored, and the arrays to link.

    Each part maps its own input axes onto its own output axes by one kind, and the parts sit
    side by side: disjoint on both sides, so every axis has one map. Each is held to what its
    kind means over its own axes -- one number per axis for a SCALE or TRANSLATION, one row per
    output axis for an AFFINE, square for a ROTATION or an IDENTITY, the array's own checks for
    a FIELD (`assert_field_part`) -- and to the same correspondence rules a whole edge is: a
    paired axis relates the same kind of coordinate, and an IDENTITY claims the same units.

    **Nothing passes through implicitly.** An axis no part names is one the edge says nothing
    about; a pass-through is stated, as an IDENTITY part. And a key -- a FIELD part whose values
    are ids -- must account for every axis of what it keys: named by a part, or identified by
    the target itself (`identified_axes`), never both.

    ``parts`` arrive lowered: ``{"kind", "input_axes", "output_axes"}`` plus the kind's own
    ``scale``/``translation``/``affine``, or a FIELD part's resolved ``field`` system and its
    values' ``unit``/``min``/``max``.
    """
    if not parts:
        raise ValueError(
            "A BY_DIMENSION maps its axes by its parts, but names none. Name each axis it relates in a part -- an IDENTITY part for one that passes through -- or use UNMAPPABLE between spaces where nothing corresponds."
        )
    inputs = {row.name: row for row in input_system.axes.all()}
    outputs = {row.name: row for row in output_system.axes.all()}
    seen_in: set[str] = set()
    seen_out: set[str] = set()
    stored: list[dict] = []
    links: list[tuple[int, models.CoordinateSystem]] = []

    for index, part in enumerate(parts):
        kind = getattr(part.get("kind"), "value", part.get("kind"))
        noun = f"part {index} ({kind})"
        if kind not in _PART_KINDS:
            raise ValueError(
                f"A BY_DIMENSION part is one of {sorted(_PART_KINDS)}, not {kind}"
            )
        consumed, produced = (
            list(part.get("input_axes") or []),
            list(part.get("output_axes") or []),
        )
        if kind == enums.PartKind.CONSTANT.value and consumed:
            raise ValueError(
                f"A CONSTANT part maps every input point to one id, so it reads no input axis: drop {consumed} from its `inputAxes`"
            )
        if not produced or (not consumed and kind != enums.PartKind.CONSTANT.value):
            raise ValueError(
                f"A BY_DIMENSION's {noun} names the axes it maps in `inputAxes` and `outputAxes`: that naming IS the part"
            )
        for axes, names, side, system in (
            (consumed, inputs, "input", input_system),
            (produced, outputs, "output", output_system),
        ):
            if len(set(axes)) != len(axes):
                raise ValueError(
                    f"A BY_DIMENSION's {noun} names the {side} axis {axes} more than once"
                )
            unknown = [axis for axis in axes if axis not in names]
            if unknown:
                raise ValueError(
                    f"A BY_DIMENSION's {noun} names {side} axes {unknown} that do not exist on coordinate system '{system.name}' (its axes are {sorted(names)})"
                )
        twice = sorted((set(consumed) & seen_in) | (set(produced) & seen_out))
        if twice:
            raise ValueError(
                f"{twice} is named by more than one part of this BY_DIMENSION: an axis has one map"
            )
        seen_in |= set(consumed)
        seen_out |= set(produced)

        if kind == enums.PartKind.CONSTANT.value:
            stored.append(_constant_part(part, produced, outputs, output_system))
            continue

        if kind == enums.PartKind.FIELD.value:
            stray = [
                name
                for name in ("scale", "translation", "affine")
                if part.get(name) is not None
            ]
            if stray:
                raise ValueError(
                    f"A FIELD part's map is its array's values, so it takes no `{stray[0]}`"
                )
            field = part.get("field")
            if field is None:
                raise ValueError(
                    "A FIELD part's map is the values of an array, so it requires `field`: the coordinate system of that array. Name the input's own system when its pixels are themselves the map, as for a label mask."
                )
            params = assert_field_part(
                field=field,
                part=part,
                consumed=consumed,
                produced=produced,
                input_system=input_system,
                output_system=output_system,
            )
            reference: int | str = "self" if field.pk == input_system.pk else field.pk
            if reference != "self":
                links.append((index, field))
            stored.append(
                {
                    "kind": kind,
                    "input_axes": consumed,
                    "output_axes": produced,
                    "params": params,
                    "field": reference,
                }
            )
            continue

        stray = [
            name
            for name in ("field", "unit", "min", "max")
            if part.get(name) is not None
        ]
        if stray:
            raise ValueError(
                f"A {kind} part's map is in its parameters, not in an array, so it takes no `{stray[0]}`"
            )
        params = _assemble_edge_params(
            kind=kind,
            noun="part",
            scale=part.get("scale"),
            translation=part.get("translation"),
            affine=part.get("affine"),
            input_axes=None,
            output_axes=None,
            reason=None,
            embeds=True,
        )
        if kind in _SQUARE_PART_KINDS and len(consumed) != len(produced):
            raise ValueError(
                f"A BY_DIMENSION's {noun} maps its axes one for one, but names {len(consumed)} ({consumed}) onto {len(produced)} ({produced}). Use an AFFINE part for a map that changes rank"
            )
        for name in ("scale", "translation"):
            vector = params.get(name)
            if vector is not None and len(vector) != len(consumed):
                raise ValueError(
                    f"A BY_DIMENSION's {noun} `{name}` has one entry per input axis of the part: expected {len(consumed)}, got {len(vector)}"
                )
        if kind in _MATRIX_PART_KINDS:
            affine = params["affine"]
            if len(affine) != len(produced) or any(
                len(row) != len(consumed) + 1 for row in affine
            ):
                raise ValueError(
                    f"A BY_DIMENSION's {noun} `affine` has one row per output axis of the part and one column per input axis plus the offset: expected {len(produced)} x {len(consumed) + 1}, got {len(affine)} x {[len(row) for row in affine]}"
                )
        pairs = _axis_pairs(input_system, output_system, consumed, produced)
        if len(consumed) == len(produced):
            _assert_axis_types_correspond(
                kind=f"{kind} part",
                pairs=pairs,
                input_system=input_system,
                output_system=output_system,
            )
        if kind != enums.PartKind.IDENTITY.value:
            categorical = [
                name
                for name in consumed
                if inputs[name].type == enums.AxisTypeChoices.CATEGORY.value
            ]
            categorical += [
                name
                for name in produced
                if outputs[name].type == enums.AxisTypeChoices.CATEGORY.value
            ]
            if categorical:
                raise ValueError(
                    f"A BY_DIMENSION's {noun} does arithmetic on {sorted(set(categorical))}, but a CATEGORY axis' positions are a column's values ('control', 'treated') and have no number to compute with. Pass a category through with an IDENTITY part."
                )
        if kind == enums.PartKind.ROTATION.value:
            assert_mixed_axes_share_metric(
                params["affine"],
                [inputs[name] for name in consumed],
                [outputs[name] for name in produced],
                noun=f"The BY_DIMENSION's {noun}",
            )
        if kind == enums.PartKind.IDENTITY.value:
            # The same positions said twice, *converted*: `_by_dimension_forms` applies the factor
            # between the two units, so a nanometre axis onto a micrometre one is a pass-through
            # by 1/1000 -- and only a pair with no conversion at all is no pass-through.
            unconvertible = [
                f"'{a.name}' ({a.unit}) -> '{b.name}' ({b.unit})"
                for a, b in pairs
                if coords_logic.unit_factor(a.unit, b.unit) is None
            ]
            if unconvertible:
                raise ValueError(
                    f"An IDENTITY part says its axes are the same positions in two units, but {', '.join(unconvertible)} have no conversion between them. "
                    "Use an AFFINE part, stating what one unit is in the other, or relate the spaces some other way."
                )
        stored.append(
            {
                "kind": kind,
                "input_axes": consumed,
                "output_axes": produced,
                "params": params,
            }
        )

    if any(
        (part["params"] or {}).get("dereference")
        for part in stored
        if part["kind"] in (enums.PartKind.FIELD.value, enums.PartKind.CONSTANT.value)
    ):
        # Every axis of a key's target has to be accounted for -- by a part, or by the target's
        # own identification. An axis the target identifies itself (an INDEX coordinate naming
        # the table its positions enumerate) is one the *reader* selects a position along.
        identified = identified_axes(output_system)
        overlap = sorted(seen_out & identified)
        if overlap:
            raise ValueError(
                f"A key into '{output_system.name}' names {overlap}, which that space already identifies by `references`. An axis is accounted for once: either a part supplies it or its own declaration does, and two answers to 'what are these positions' is the ambiguity `references` on a coordinate exists to avoid."
            )
        # A CHANNEL of a long-form table is selected by the reader unless the source passes it
        # through (an image's `c`), so it is accounted for either way.
        optional = reader_selected_axes(output_system) - seen_out
        accountable = sorted(set(outputs) - identified - optional)
        if sorted(seen_out) != accountable:
            unaccounted = (
                ""
                if not identified
                else f" ('{output_system.name}' identifies {sorted(identified)} by `references`, which the parts are not expected to supply)"
            )
            raise ValueError(
                f"A key into '{output_system.name}' gives {sorted(seen_out)}, but that space has {accountable} to account for{unaccounted}. Name every axis it keys by in a part -- an IDENTITY part for one that passes through, like a timelapse's t."
            )

    return stored, links


def _axis_extent(system: "models.CoordinateSystem", axis: str) -> int | None:
    """How many positions a data-backed system has along one axis, or None for a frame with no data."""
    owner = (
        next(iter(system.datasets.all()[:1]), None)
        or models.ArrayLens.objects.filter(coordinate_system=system)
        .select_related("dataset")
        .first()
    )
    if owner is None:
        # A frame, or a table: a table's extent along an axis is its row count, which the
        # server does not read either.
        return None
    names, shape = list(owner.axis_names), list(owner.shape_list or [])
    return (
        int(shape[names.index(axis)])
        if axis in names and len(shape) == len(names)
        else None
    )


#: The parameter fields an UNMAPPABLE edge must not carry: it declares that no point of one
#: space corresponds to a point of the other, so a scale on it would assert a correspondence
#: and deny one in the same breath, and nothing downstream would ever read the number.
_FORBIDDEN_ON_UNMAPPABLE = (
    "scale",
    "translation",
    "affine",
    "input_axes",
    "output_axes",
)


def build_registration_edge(
    *,
    input_system: "models.CoordinateSystem",
    output_system: "models.CoordinateSystem",
    kind: "enums.TransformKind | str",
    name: str | None = None,
    scale: list[float] | None = None,
    translation: list[float] | None = None,
    affine: list[list[float]] | None = None,
    input_axes: list[str] | None = None,
    output_axes: list[str] | None = None,
    parts: list[dict] | None = None,
    reason: str | None = None,
    validity: "enums.PlacementValidity | str | None" = None,
    value_relation: "enums.ValueRelation | str | None" = None,
    origin: str = enums.OriginChoices.COMPUTED.value,
    role: str | None = None,
    selector: dict | None = None,
    shapes: "Sequence[tuple[models.Annotation, int | None]]" = (),
    mesh_collection: "models.MeshCollection | None" = None,
    mesh_object: int | None = None,
    ctx: CreationContext,
) -> "models.Transformation":
    """Validate and write one edge of the coordinate graph, input -> output.

    The shared core of ``createTransformation`` and ``createCoordinateSystem``: it checks
    the parameters against the kind, forbids a map on an UNMAPPABLE edge, enforces the rank
    the endpoints imply, and writes the row. The systems and the field node are already
    resolved by the caller, so this stays an ORM write rather than a request-scoped one.

    BY_DIMENSION is how a registration crosses a rank boundary: a (c,y,x) dataset placed
    into a (t,z,y,x) world names the axes it acts on (``input_axes=["y","x"]``) and says
    nothing about the world's `t` and `z`. Direction is always forward: input to output.

    Validity defaults to MANUAL, not VALIDATED: an edge that arrived through the API was
    *authored*, which is a different claim from "checked against the data", and the caller
    says VALIDATED only when it was.
    """
    kind = kind.value if hasattr(kind, "value") else kind

    if kind not in _PARAMS_BY_KIND:
        raise ValueError(
            f"{kind} cannot be created directly. A SEQUENCE is written by the ingest, with its steps"
        )

    supplied = {
        "scale": scale,
        "translation": translation,
        "affine": affine,
        "input_axes": input_axes,
        "output_axes": output_axes,
    }

    if kind == enums.TransformKind.UNMAPPABLE.value:
        offending = [
            param for param in _FORBIDDEN_ON_UNMAPPABLE if supplied[param] is not None
        ]
        if offending:
            raise ValueError(
                f"An UNMAPPABLE transformation declares that no point of one space corresponds to a point of the other, so it carries no map: drop {', '.join(offending)}, or use a kind that does map."
            )

    params = _assemble_edge_params(
        kind=kind,
        noun="transformation",
        scale=scale,
        translation=translation,
        affine=affine,
        input_axes=input_axes,
        output_axes=output_axes,
        reason=reason,
    )

    # A BY_DIMENSION's map is its parts, and nothing else: no top-level axes or parameters, and
    # a FIELD part's array linked below. Every other kind has no parts.
    stored_parts: list[dict] = []
    links: list[tuple[int, models.CoordinateSystem]] = []
    if kind == enums.TransformKind.BY_DIMENSION.value:
        if input_axes or output_axes:
            raise ValueError(
                "A BY_DIMENSION names its axes in its parts, each part the axes it maps; it takes no `inputAxes`/`outputAxes` of its own."
            )
        stored_parts, links = assert_parts(
            parts or [], input_system=input_system, output_system=output_system
        )
        input_axes = [axis for part in stored_parts for axis in part["input_axes"]]
        output_axes = [axis for part in stored_parts for axis in part["output_axes"]]
    elif parts:
        raise ValueError(
            f"A {kind} transformation does not read `parts`: only a BY_DIMENSION maps its axes part by part."
        )

    assert_edge_rank(
        kind=kind,
        params=params,
        input_axes=input_axes,
        output_axes=output_axes,
        input_system=input_system,
        output_system=output_system,
        parts=stored_parts,
    )
    # Orthogonal to kind and to rank -- *where* the map applies rather than what it is -- so it
    # is checked beside them rather than inside the per-kind branches.
    assert_selector(selector, input_system)
    region = regions_logic.region_of(selector)
    if region is not None:
        regions_logic.assert_region(region, input_system, output_system)
    elif selector is None:
        regions_logic.assert_unbounded(input_system, output_system)

    # No collision guard, and no registration/derivation split (RFC-9). A space may hold
    # rival edges about one dataset and every one of them is exposed; which route a placement
    # takes is settled by the widest-path search in :func:`_bfs_tree`, not by refusing the
    # second edge at write time. `value_relation` likewise rides whichever edge its author
    # thinks it describes -- there is no longer a class of edge across which values are known
    # not to travel, because there is no longer a class of edge.
    validity = validity.value if hasattr(validity, "value") else validity
    value_relation = (
        value_relation.value if hasattr(value_relation, "value") else value_relation
    )
    keeps_axes = kind in _AXIS_KINDS
    edge = models.Transformation(
        kind=kind,
        name=name,
        input=input_system,
        output=output_system,
        input_axes=input_axes if keeps_axes else None,
        output_axes=output_axes if keeps_axes else None,
        params=params,
        parts=stored_parts,
        validity=validity or enums.PlacementValidityChoices.MANUAL.value,
        value_relation=value_relation,
        origin=origin,
        role=role,
        selector=selector,
        mesh_collection=mesh_collection,
        mesh_object=mesh_object,
        creator=ctx.user,
        organization=ctx.organization,
    )
    # Checked unsaved, so a refused calibration leaves no row behind.
    assert_calibration_edge(edge)
    edge.save(force_insert=True)
    # Each separate array a FIELD part reads, PROTECTed: deleting a times array or a warp
    # field would take a placement nobody named. A self field (a mask) has no link.
    models.TransformationField.objects.bulk_create(
        [
            models.TransformationField(transformation=edge, field=field, part=index)
            for index, field in links
        ]
    )
    models.DerivationShape.objects.bulk_create(
        [
            models.DerivationShape(transformation=edge, annotation=shape, label=label)
            for shape, label in shapes
        ]
    )
    return edge


def derivation_edges(dataset: "models.ArrayDataset") -> list["models.Transformation"]:
    """The edges placing a derived dataset's pixels in the spaces they were derived from.

    A derived dataset -- a deconvolution, a segmentation, a projection, a resample -- is not
    spatially free-floating: its pixels stand in a definite relation to the lenses they were
    computed from, and each such relation is an edge like any other (IDENTITY for an in-place
    op, TRANSLATION for a crop, SCALE for a resample, BY_DIMENSION for a projection that
    drops an axis). Recording them as attributes instead would be a second copy of spatial
    facts that no spatial query could walk.

    They are the edges out of the dataset's intrinsic system that land in *another
    container*. An edge into a scene's world is a registration, not a derivation: a
    registration says where the data was put, a derivation says where it came from.

    **Another container, not another dataset.** The keep-rule used to resolve the output to
    an ``ArrayDataset``, which meant a parent that was a table or a mesh collection resolved to
    ``None`` -- or, worse, to the *table's own* source image one hop further on -- and the
    edge was dropped. A derivation from a table then read back as no parent at all. The rule
    is container identity now (:func:`is_derivation_edge`), which is the same question asked
    of a kind of thing that can actually answer it.

    **The order is the priority, and the first edge is the primary parent.** A fusion of
    two acquisitions has two real parents, but lineage needs a rule for which one is
    primary -- and that rule is the creator's declared order, written at ingest as pk
    order, not an accident of a `.first()`. The primary is the fact tree's one parent
    edge: it alone places (RFC-6); the rest are recorded facts that ``derivedFrom``
    reports and no placement walk crosses.

    **Kind-blind, and it must stay that way.** An UNMAPPABLE derivation is still a
    derivation -- "this came from that, and the geometry did not survive" is the fact it
    exists to record, and it is the only machine-readable answer to "why can this not be
    placed". The *walks* refuse that edge (see :func:`is_traversable`); this, which merely
    reports it, does not. Filter it here and ``derivedFrom`` omits it, which is the
    silence the kind was invented to break. (Creation refuses an UNMAPPABLE entry ahead of
    a mappable one, so a kind-blind first element is still the placing parent.)
    """
    batched = dataset._derivation_edges
    if batched is not None:
        return batched
    intrinsic = dataset.intrinsic_coordinate_system
    if intrinsic is None:
        return []

    candidates = list(
        models.Transformation.objects.filter(input=intrinsic)
        .select_related("input", "output")
        .order_by("pk")
    )
    # One batched key lookup for every candidate's output, rather than a `system_dataset`
    # per edge -- which was a handful of queries each and grew with the dataset's fan-out.
    keys = container_map({edge.output_id for edge in candidates if edge.output_id})
    return [
        edge
        for edge in candidates
        if is_derivation_edge(edge, of_container=("dataset", dataset.pk), keys=keys)
    ]


def prefetch_derivation_edges(datasets: "Iterable[models.ArrayDataset]") -> None:
    """:func:`derivation_edges` for many datasets at once: two queries, not a few per dataset.

    Each answer is stored on its dataset, where :func:`derivation_edges` reads it back -- so a
    list of datasets a resolver hands out (a lineage's nodes) resolves `derivedFrom` without
    a query each.
    """
    datasets = [dataset for dataset in datasets if dataset.coordinate_system_id]
    if not datasets:
        return
    candidates = list(
        models.Transformation.objects.filter(
            input_id__in={dataset.coordinate_system_id for dataset in datasets}
        )
        .select_related("input", "output")
        .order_by("pk")
    )
    keys = container_map({edge.output_id for edge in candidates if edge.output_id})
    by_input: dict[int, list[models.Transformation]] = {}
    for edge in candidates:
        by_input.setdefault(edge.input_id, []).append(edge)
    for dataset in datasets:
        dataset._derivation_edges = [
            edge
            for edge in (
                []
                if dataset.coordinate_system_id is None
                else by_input.get(dataset.coordinate_system_id, [])
            )
            if is_derivation_edge(edge, of_container=("dataset", dataset.pk), keys=keys)
        ]


def _datasets_derived_into(
    output_filter: "Q", exclude_pk: int
) -> list["models.ArrayDataset"]:
    """The datasets whose derivation edges land in the systems `output_filter` selects.

    The other end of :func:`derivation_edges`, read from the source's side: a derivation
    edge's input is the derived dataset's intrinsic system, so an edge landing here names
    a child. Requiring the input to *be* an intrinsic system is what keeps this to datasets:
    a mesh collection or a table dataset derives from data the same way, but its edge starts
    at the collection's own system and it is not an ArrayDataset.

    Kind-blind and priority-blind, exactly as the forward is. An UNMAPPABLE child still came
    from here, and so did a fusion that named this source second -- both are facts this
    reports; neither is a path any placement walk crosses.
    """
    edges = (
        models.Transformation.objects.filter(
            output_filter, input__datasets__isnull=False
        )
        .prefetch_related("input__datasets")
        .order_by("pk")
    )

    seen: set[int] = {exclude_pk}
    derived: list[models.ArrayDataset] = []
    for edge in edges:
        # A child fused from two lenses of one source has two edges into it, and is one child.
        child = next(iter(edge.input.datasets.all()[:1]), None)
        if child is None or child.pk in seen:
            continue
        seen.add(child.pk)
        derived.append(child)
    return derived


def derived_datasets(dataset: "models.ArrayDataset") -> list["models.ArrayDataset"]:
    """The datasets computed from this one: every dataset whose `derivedFrom` names a space of ours."""
    return _datasets_derived_into(
        Q(output__datasets=dataset)
        | Q(output__lenses__arraylens__dataset=dataset)
        | Q(output__data_arrays__dataset=dataset),
        exclude_pk=dataset.pk,
    )


def derived_containers(dataset: "models.ArrayDataset") -> list:
    """Everything computed from this dataset, whatever kind of container it is.

    The wider sibling of :func:`derived_datasets`, which stays honestly narrow: its walk
    requires the edge's input to *be* an intrinsic system, which is exactly what confines it
    to array datasets. That was the whole answer while only a dataset could be derived from
    anything; now a measurement table, a mesh collection or an annotation collection can
    name this dataset too, and a field called `derivedDatasets` returning a table would be a
    field whose name lies. So this is a second field rather than a widening of that one.

    Kind-blind and priority-blind, as the narrow one is: an UNMAPPABLE child still came from
    here, and a fusion that named this source second is still a child.
    """
    spaces = (
        Q(output__datasets=dataset)
        | Q(output__lenses__arraylens__dataset=dataset)
        | Q(output__data_arrays__dataset=dataset)
    )
    edges = list(
        models.Transformation.objects.filter(spaces)
        .select_related("input", "output")
        .order_by("pk")
    )
    return _containers_derived_through(edges, own=("dataset", dataset.pk))


def annotation_derived_containers(annotation: "models.Annotation") -> list:
    """Everything computed from one shape: the containers whose derivation edges name it.

    The other end of an ANNOTATION source, read off the same edges
    :func:`derived_containers` reads -- narrowed by the edge's ``shapes`` instead
    of by where the edge lands, because every shape of a collection lands in one space.
    Kind-blind as that one is: the shape is usually named with no transform at all.
    """
    edges = list(
        models.Transformation.objects.filter(shapes__annotation=annotation)
        .select_related("input", "output")
        .order_by("pk")
    )
    return _containers_derived_through(
        edges, own=("annotationcollection", annotation.collection_id)
    )


def mesh_object_derived_containers(
    collection: "models.MeshCollection", object_id: int
) -> list:
    """Everything computed from one object of a mesh collection: the containers whose derivation edges name it.

    The MESH_OBJECT twin of :func:`annotation_derived_containers`, narrowed by the edge's
    ``mesh_collection`` and ``mesh_object`` -- every object of a collection lands in its one
    vertex space, so where the edge lands cannot tell them apart.
    """
    edges = list(
        models.Transformation.objects.filter(
            mesh_collection=collection, mesh_object=object_id
        )
        .select_related("input", "output")
        .order_by("pk")
    )
    return _containers_derived_through(edges, own=("meshcollection", collection.pk))


def table_keys(
    table: "models.TableDataset",
) -> list[tuple[object, list[str], list[str]]]:
    """What keys a table: the containers whose contents ARE its row ids, with the axes they supply.

    The read side of ``write_key_edges``: every key edge (a dereferencing FIELD part,
    :func:`dereference_q`) landing on the table's space, by the container it leaves from --
    a label mask whose pixel values are the ids, a mesh collection whose objects are. Each
    comes with the table axes it PRODUCES (the id axis, its FIELD part's outputs) and the
    axes that PASS THROUGH by name (``t`` of a per-frame mask, its IDENTITY parts' outputs),
    read off the edge's own parts -- the split the write side derived and stored. Creator
    order; a container keying the table twice is listed once.
    """
    system = table.coordinate_system
    if system is None:
        return []
    edges = list(
        models.Transformation.objects.filter(
            dereference_q(), field_part_q(), output=system
        )
        .select_related("input")
        .order_by("pk")
    )
    if not edges:
        return []
    keys = _keys_for(edges)

    first_edge: dict[tuple, models.Transformation] = {}
    for edge in edges:
        key = keys.get(edge.input_id)
        if key is not None and key not in first_edge:
            first_edge[key] = edge

    by_kind: dict[str, list[int]] = {}
    for kind, pk in first_edge:
        by_kind.setdefault(kind, []).append(pk)
    found: dict[tuple, object] = {}
    for label, pks in by_kind.items():
        found.update(
            {
                (label, row.pk): row
                for row in MODEL_BY_KEY[label].objects.filter(pk__in=pks)
            }
        )

    answer = []
    for key, edge in first_edge.items():
        container = found.get(key)
        if container is None:
            continue
        parts = edge.parts or []
        produces = [
            axis
            for part in parts
            if part.get("kind") == enums.PartKind.FIELD.value
            for axis in part.get("output_axes") or []
        ]
        passes = [
            axis
            for part in parts
            if part.get("kind") == enums.PartKind.IDENTITY.value
            for axis in part.get("output_axes") or []
        ]
        answer.append((container, produces, passes))
    return answer


def _containers_derived_through(
    edges: "list[models.Transformation]", *, own: tuple
) -> list:
    """The containers these edges leave from, once each, in the creators' order; ``own`` is the source and never its own child."""
    if not edges:
        return []

    keys = _keys_for(edges)
    drawn = drawing_surfaces(
        {keys[edge.input_id] for edge in edges if edge.input_id in keys}
    )

    # One container may have several edges into this dataset -- a fusion of two of its
    # lenses -- and is still one child; pk order makes the answer the creators' order.
    seen: set[tuple] = {own}
    wanted: list[tuple] = []
    for edge in edges:
        key = keys.get(edge.input_id)
        if (
            key is None
            or key in seen
            or not is_lineage_edge(edge, of_container=key, keys=keys, drawn=drawn)
        ):
            continue
        seen.add(key)
        wanted.append(key)

    by_kind: dict[str, list[int]] = {}
    for kind, pk in wanted:
        by_kind.setdefault(kind, []).append(pk)

    found: dict[tuple, object] = {}
    for label, pks in by_kind.items():
        found.update(
            {
                (label, row.pk): row
                for row in MODEL_BY_KEY[label].objects.filter(pk__in=pks)
            }
        )
    return [found[key] for key in wanted if key in found]


def lens_derived_datasets(lens: "models.ArrayLens") -> list["models.ArrayDataset"]:
    """The datasets computed from this lens' selection.

    An unsliced lens lives in the dataset's intrinsic system, so it reports what was derived
    from the whole grid. That is not a leak: the model has one space there, and saying
    otherwise would invent a distinction nothing stored can support.
    """
    space = lens.coordinate_system
    return _datasets_derived_into(Q(output=space), exclude_pk=lens.dataset_id)


def primary_derivation_edge(
    dataset: "models.ArrayDataset",
) -> "models.Transformation | None":
    """The derivation edge that places a derived dataset: the first, by its creator's declared order."""
    edges = derivation_edges(dataset)
    return edges[0] if edges else None


def lineage_ancestors(dataset: "models.ArrayDataset") -> list["models.ArrayDataset"]:
    """The primary-parent chain above a dataset, nearest first. Empty for a root dataset.

    The primary parent only, at every hop: placement walks the fact *tree* (RFC-6), and
    the tree's one parent edge for a derived dataset is its primary derivation. A fusion
    owes its other parents historically -- ``derivation_edges`` reports every one -- but
    it sits where its primary sits, full stop; wanting it placed some other way is a
    re-anchoring (reorder ``derivedFrom`` at ingest, or register the fusion's own system),
    never a path the walk finds on its own.

    This is the *spatial* lineage -- who places whom -- so it stops at an UNMAPPABLE
    primary. Data whose geometry did not survive inherits nothing from that source: it
    has its own pixel grid and nothing relates the two, however much it owes the source
    historically. (``derivation_edges`` still reports that edge; the historical lineage is
    intact. It is only placement that ends there.)
    """
    ancestors: list[models.ArrayDataset] = []
    seen: set[int] = {dataset.pk}
    current = dataset

    while True:
        edge = primary_derivation_edge(current)
        if edge is None or not is_traversable(edge):
            return ancestors
        source = system_dataset(edge.output)
        if source is None or source.pk in seen:
            return ancestors  # A cycle is nonsense, but it must not hang the request.
        seen.add(source.pk)
        ancestors.append(source)
        current = source


def primary_lineage_root(dataset: "models.ArrayDataset") -> "models.ArrayDataset":
    """The dataset at the top of the primary-parent chain -- the one whose placement carries the rest.

    A fusion has several parents, but "where does this data ultimately come from" must
    name exactly one dataset, and the creator's declared order says which: the first
    entry, at every hop. Registering the root places everything derived from it, which
    is why a client aligning a lineage authors its edge against the root rather than
    against each descendant.
    """
    seen: set[int] = {dataset.pk}
    current = dataset

    while True:
        edge = primary_derivation_edge(current)
        if edge is None or not is_traversable(edge):
            return current
        source = system_dataset(edge.output)
        if source is None or source.pk in seen:
            return current  # A cycle is nonsense, but it must not hang the request.
        seen.add(source.pk)
        current = source


def _placement_universe(
    space: "models.CoordinateSystem | None", source_system: "models.CoordinateSystem"
) -> tuple["models.CoordinateSystem", list[int], list["models.Transformation"]]:
    """The flat edge universe a single-source placement question searches.

    Fetched in one query: the source system's own edges, every edge owned by a dataset in
    its lineage, and the destination space's edges -- which include its registrations,
    because those are a property of the *space*, not of any scene's say-so. Takes a space
    rather than a scene for exactly that reason: nothing here reads a composition, so
    asking for one would be asking the caller to prove more than the question needs.
    Shared verbatim by :func:`is_placeable_in` (which walks it) and
    :func:`assert_placeable_in` (which classifies a failure), so the two never disagree
    about which edges the walk was allowed to see. Returns ``(space, lineage_ids, edges)``.
    """
    world = space

    dataset = system_dataset(source_system)
    lineage_ids = (
        [dataset.pk] + [ancestor.pk for ancestor in lineage_ancestors(dataset)]
        if dataset
        else []
    )

    edges = list(
        models.Transformation.objects.filter(
            # The source system itself: a collection-owned (mesh collection / table
            # dataset) system belongs to no dataset, so its derivation edge would not
            # enter through the lineage terms below.
            Q(input=source_system)
            | Q(input__datasets__in=lineage_ids)
            | Q(input__lenses__arraylens__dataset__in=lineage_ids)
            | Q(input__data_arrays__dataset__in=lineage_ids)
            | Q(input=world)
            | Q(output=world)
        )
        .distinct()
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
    )
    return world, lineage_ids, edges


def _container_key(system: "models.CoordinateSystem | None") -> tuple | None:
    """The container a system belongs to, off preloaded FKs: the node of the fact tree it lives under."""
    if system is None:
        return None
    return container_map([system.pk]).get(system.pk)


def container_map(system_ids: "Iterable[int]") -> dict[int, tuple]:
    """``{coordinate_system_id: container key}`` for a set of spaces, one query per container.

    The batched form of :func:`_container_key`, and the successor to
    :func:`residence_map` for every question of the form *"whose fact tree is this space
    in?"*. Three differences from the dataset-keyed map it replaces, all of them the point:

    **A collection keys to itself.** ``residence_map`` knew only about datasets, so a mesh
    or table system was simply absent from it and every caller had to special-case the
    hole. Here it is ``("tabledataset", pk)`` -- a node of the fact tree in its own right,
    which is what makes a table nameable as a parent at all.

    **No edge is followed.** ``system_dataset`` resolves a collection's space by walking its
    derivation edge one more hop, which answers *"which dataset's bucket does this search
    belong to"* -- a different and still-useful question. Asked for *identity*, that hop is
    exactly the bug: a table parent resolves to the table's own source image, so a child
    derived from the table looks derived from the grandparent.

    **A resident-less space keys to itself**, ``("system", pk)``. A world belongs to no
    container, and that is what :func:`is_derivation_edge` reads to tell a registration from
    a lineage.

    Iterated in ``_KEYING_ORDER`` so a space its dataset itself lives in keys to the
    dataset rather than to the dataset's level or lens that also sit there.
    """
    ids = list(system_ids)
    if not ids:
        return {}

    mapping: dict[int, tuple] = {}
    for container in _KEYING_ORDER:
        # Descending pk so the lowest wins each slot, matching `residence_map`'s rule: this
        # exists to scope a search, and any resident anchors the same scope.
        for system_id, root_id in (
            container.model.objects.filter(coordinate_system_id__in=ids)
            .order_by("-pk")
            .values_list("coordinate_system_id", container.root_field)
        ):
            mapping[system_id] = (container.key, root_id)

    return {
        system_id: mapping.get(system_id, ("system", system_id)) for system_id in ids
    }


def container_q(keys: "Iterable[tuple]", *, field: str) -> Q:
    """A ``Q`` matching edges whose ``field`` system belongs to one of these containers.

    The database-side mirror of :func:`container_map`, and the reason a container key is a
    ``(kind, pk)`` pair rather than an opaque token: the set has to be turned back into a
    join. A dataset key matches its own grid *and* its lenses' and levels', because those
    are the dataset's own systems; a collection key matches the one system it owns.

    A ``("system", ...)`` key matches nothing. A resident-less space is not a container, so
    there is no tree hanging under it to fetch -- the world's own edges come in through the
    explicit ``Q(input=world) | Q(output=world)`` at the call site.
    """
    by_kind: dict[str, set[int]] = {}
    for kind, pk in keys:
        by_kind.setdefault(kind, set()).add(pk)

    query = Q(pk__in=())
    for container in CONTAINERS:
        pks = by_kind.get(container.key)
        if not pks:
            continue
        # A dataset key matches its own grid *and* its levels' and lenses': three containers
        # share that key, so this loop contributes three joins for it. A lens kind is reached
        # through the base relation and then its own child table.
        if container.root_field == "pk":
            lookup = f"{field}__{container.related_name}__in"
        elif issubclass(container.model, models.Lens):
            lookup = f"{field}__{container.related_name}__{container.model.__name__.lower()}__{container.root_field.removesuffix('_id')}__in"
        else:
            lookup = f"{field}__{container.related_name}__dataset__in"
        query |= Q(**{lookup: pks})
    return query


def is_derivation_edge(
    edge: "models.Transformation", *, of_container: tuple | None, keys: dict[int, tuple]
) -> bool:
    """Whether this edge records *where its input came from*, rather than where it was put.

    **Both halves are load-bearing.** An edge is a derivation when its output lands in a
    container at all, *and* when that container is a different one:

    - **Lands in a container.** A registration points into a shared space -- a world, an
      atlas -- and a world has no residents, so its key is ``("system", ...)``. Dropping
      this half reports every registration as a parent, which is precisely the confusion
      ``_derivation_target`` warns about: *"an edge into a shared space leaves the dataset
      too, but it lands nowhere."*
    - **A different container.** A lens edge, a level edge and a physical-space edge all
      leave their system and stay inside their own dataset; none of them is a derivation.

    This replaces the older test of "does the output resolve to a different *ArrayDataset*",
    which silently dropped an edge whose parent was a table or a mesh collection -- the
    parent vanished from ``derivedFrom`` rather than erroring.

    **A key is never a derivation** (:func:`is_dereference`), and it is the one edge that is
    excluded. It records that a label mask's pixels *are* the map into a table of objects -- a
    dereference, not a statement about where either side came from. RFC-7 already draws that line for the
    attribute-plan walk ("FIELD edges are payload, never connectivity"), and it has to be
    drawn here too: a FIELD points mask -> table, so left in, a mask with a dereference
    would report the table as the thing it was *derived from*. The table's real provenance
    is its own ``derivedFrom``, which is a separate edge saying a separate thing.

    Under the dataset-keyed predicate this was hidden by accident rather than by rule: the
    output resolved through the table's own derivation edge back to the mask, compared equal
    and was dropped. Container keys removed the accident, which is what surfaced the rule.
    """
    if is_dereference(edge):
        return False
    target = keys.get(edge.output_id)
    if target is None or target[0] == "system":
        return False
    return target != of_container


def drawing_surfaces(keys: "Iterable[tuple]") -> set[tuple]:
    """The scene drawing collections among these container keys, in one query (none when no key is a collection).

    A scene's annotation collection is minted on the first shape drawn in it, with an identity
    registration into the scene's world (``_mint_scene_collection``). When the scene was staged
    on a dataset's own grid, that world IS the dataset's space, and the registration lands in a
    container -- which :func:`is_derivation_edge` cannot tell from a derivation.
    """
    pks = [pk for kind, pk in keys if kind == "annotationcollection"]
    if not pks:
        return set()
    return {
        ("annotationcollection", pk)
        for pk in models.AnnotationCollection.objects.filter(
            pk__in=pks, scene__isnull=False
        ).values_list("pk", flat=True)
    }


def is_lineage_edge(
    edge: "models.Transformation",
    *,
    of_container: tuple | None,
    keys: dict[int, tuple],
    drawn: set[tuple],
) -> bool:
    """Whether this edge says ``of_container`` was *computed* from where it lands: what lineage reports.

    :func:`is_derivation_edge` plus two refusals, and only for the readers that report lineage
    (``derivedResidents``, ``lineageGraph``, ``lineage``). Placement, filing and the bbox frame
    keep the wider predicate on purpose: shapes drawn over a dataset's grid are placed wherever
    that dataset is, which is exactly what inheriting through the edge buys them.

    - **A drawing surface is drawn, not computed** (``drawn``, from :func:`drawing_surfaces`), so
      it is never a lineage *child*. It can still be a parent: a crop cut along a shape names
      the shape's collection, and that is lineage.
    - **A world is never a child.** An edge out of a resident-less space into a container is a
      registration read backwards; asked for the child's model it has none.
    """
    if of_container is None or of_container[0] == "system" or of_container in drawn:
        return False
    return is_derivation_edge(edge, of_container=of_container, keys=keys)


def reachable_in(
    adjacency: dict[int, list[tuple["models.Transformation", bool, int]]], start: int
) -> set[int]:
    """Every node the walk reaches from ``start``, including ``start`` itself.

    The bare traversal, shared by the two questions that ask it of different universes:
    :func:`_fact_reachable` over a flat edge list, and
    :meth:`core.logic.scene_graph.SceneGraph.placement_state` over the request-scoped
    universe. They must agree about what "reaches nothing" means -- it is what separates a
    missing registration from a stated impossibility -- and two copies of a BFS are two
    chances to disagree.
    """
    reached = {start}
    frontier = [start]
    while frontier:
        next_frontier: list[int] = []
        for node in frontier:
            for _edge, _inverted, neighbor in adjacency.get(node, ()):
                if neighbor not in reached:
                    reached.add(neighbor)
                    next_frontier.append(neighbor)
        frontier = next_frontier
    return reached


def _fact_reachable(
    source_system: "models.CoordinateSystem",
    edges: list["models.Transformation"],
    *,
    require_affine: bool = False,
) -> set[int]:
    """Every system the source reaches, across every traversable edge.

    No fact/claim filter any more (RFC-9): an edge is an edge, and how far to trust one is
    read off its own ``validity``.

    **Selector-scoped edges count.** This walk answers existence -- can this data be placed --
    and a dataset registered per channel is registered. Gating them on a coordinate nobody
    supplied made a per-channel registration invisible here, so `createLayer` refused the very
    layer the feature exists to allow, and an unplaced layer was told nothing was registered
    when several things were. Nothing composes this walk's result into a map; the callers that
    do compose (`placement_path`, `condensed_placement`) take their own `at` and cross a scoped
    edge only when it is fixed.

    ``require_affine`` asks the narrower question the layer gate needs: not "does this data
    reach the space" but "does it reach it across steps that compose into a matrix". Threaded
    rather than always-on because the two callers that classify a *failure* -- the UNREGISTERED
    / UNMAPPABLE split -- want the wide answer, and a narrow one would make them call an
    unregistered thing unmappable.
    """
    return reachable_in(
        adjacency_of(edges, admit_scoped=True, require_affine=require_affine),
        source_system.pk,
    )


def is_placeable_in(
    space: "models.CoordinateSystem | None",
    source_system: "models.CoordinateSystem | None",
    *,
    require_affine: bool = False,
) -> bool:
    """Whether a registration into this space that places this source exists.

    True when one of the space's registrations anchors a space the source fact-reaches, or
    when the source fact-reaches the space outright (it *is* that space). An existence
    check, not a choice: this asks whether the graph already holds the claim, and says
    nothing about which of several routes a walk would take if there are rivals (RFC-9).
    The boolean core of :func:`assert_placeable_in`, and the single source of truth the
    ``placeableIn`` filter shares with creation-time refusal. A sourceless layer is never
    placeable.

    **A per-index registration is a registration.** Both halves below count selector-scoped
    edges: the walk through :func:`_fact_reachable`, and the direct-edge check, which never
    consulted the selector at all. That agreement used to be an accident of the second branch
    reading only ``is_traversable``, and it made the answer depend on the shape of the route --
    a dataset whose per-channel correction reached world in one hop was placeable, the same
    dataset reaching it in two was not. Existence does not depend on where the asker stands;
    only the map does, and that is `placement_path`'s question, with its own ``at``.

    **``require_affine`` narrows it to a placement that can actually be drawn**: every forward
    step must have a closed affine form, so the route the graph holds is one `condense_path`
    will compose rather than refuse. Both halves below take it, and they must -- reading it in
    the walk and not in the direct-edge check would make the answer depend on the shape of the
    route, a FIELD registration reaching world in one hop passing where the same registration
    two hops out did not. The same reasoning the scoped-edge paragraph above records, for the
    same reason: existence does not depend on where the asker stands.
    """
    if source_system is None:
        return False
    world, _lineage_ids, edges = _placement_universe(space, source_system)
    reachable = _fact_reachable(source_system, edges, require_affine=require_affine)
    if world.pk in reachable:
        return True
    return any(
        edge.output_id == world.pk
        and is_traversable(edge)
        and (not require_affine or is_condensable(edge))
        and edge.input_id in reachable
        for edge in edges
    )


def assert_placeable_in(
    space: "models.CoordinateSystem | None",
    source_system: "models.CoordinateSystem | None",
    *,
    destination: str | None = None,
) -> None:
    """Reject a source nothing places in this space.

    Creating a layer in a scene *is* a claim that the data belongs in that scene's world,
    and the graph must already hold that claim: a registration is authored exactly once,
    explicitly (``createTransformation`` into the space), never fabricated as a side effect
    of a layer mutation. The check itself knows nothing about scenes -- it is a question
    about a space and a source -- so ``destination`` is how a caller that *does* have a
    composition in hand names it in the error ("the world of scene 'Foo'"); it defaults to
    the space's own name.

    **What is claimed is stronger than reachability.** The route the graph holds must be one
    that composes -- ``require_affine`` -- into affine rows plus the axes a field map gives,
    which is what `asAffine` hands a renderer. A field map that places (a times array, a warp)
    composes; a key from pixels to a table's rows (a dereference) places nothing, and neither
    does an UNMAPPABLE, so a path across either is a path `condense_path` refuses: accepting
    such a layer meant `asAffine` raised for a layer creation had promised was placed.
    Reachability is not placement. Whether a client can *draw* what composes is its own
    question: a warp composes here and is "placed, not drawable yet" in a viewer that has no
    warp shader.

    A source is placed or it is not, and when it is not the error says which of the three very
    different gaps it is:

    **Unregistered** -- placeable, but nobody has authored the registration yet. The
    error points at the mutation that closes the gap.

    **Unmappable** -- the source's data reaches other spaces only across an UNMAPPABLE
    relation, which declares that no point correspondence exists. There is no missing
    registration to author, and the error says so instead of sending someone to look
    for one.

    **Not composably placed** -- registered, reachable, and still not composable: every route
    runs through a step with no form (a key, a field inside a SEQUENCE, a rank change that is
    not a BY_DIMENSION). Its own message because both others are actively *wrong* here --
    "author the registration" sends someone after an edge that already exists, and
    "unmappable" denies a correspondence the edge asserts.

    The first two mirror :meth:`core.logic.scene_graph.SceneGraph.placement_state` so that
    creation-time refusal and query-time state never disagree. The third has no twin there on
    purpose: `placement_state` answers *is this placed*, and such a layer is -- `pathToWorld`
    returns its route and `placementInvariance` reads DIFFEOMORPHIC. Whether that placement
    condenses is `asAffine`'s question, and it is already answered there.

    Flat cost, deliberately: one edge query over the source's lineage universe plus the
    space's edges -- never a scene's layers, which is the other half of why this takes a
    space -- so creating a layer does not get slower with every layer already in the scene.
    Flat in the *layers*, which is the growth that matters; the refusal path re-fetches that
    universe to classify which gap it is, and pays for a verdict nobody reads twice.
    """
    if source_system is None:
        raise ValueError(
            "The layer's data has no coordinate system, so it has no space to be placed by. Nothing sourceless can be composed into a scene."
        )

    if is_placeable_in(space, source_system, require_affine=True):
        return

    where = destination or (
        f"space '{space.name}'" if space is not None else "the destination space"
    )
    _space, lineage_ids, edges = _placement_universe(space, source_system)

    # Asked before either gap, because it is not a gap: the wide question passing while the
    # narrow one failed says the registration is *there* and simply has no matrix in it. Both
    # messages below would send the reader somewhere there is nothing to do.
    if is_placeable_in(space, source_system):
        # Named from the *affine* reachable set, not from the whole universe: an edge the
        # source cannot even get to is not what stopped it, and listing one sends the reader
        # to fix a registration that was never on the route.
        reached = _fact_reachable(source_system, edges, require_affine=True)
        blocking = sorted(
            {
                f"{edge.pk} ({edge.kind})"
                for edge in edges
                if edge.input_id in reached
                and is_traversable(edge)
                and not is_condensable(edge)
            }
        )
        raise ValueError(
            f"'{source_system.name}' is registered into {where}, but nothing places it there composably: "
            f"every route runs through a step with no form{' -- ' + ', '.join(blocking) if blocking else ''}. "
            "A key from pixels to the rows of a table says which object a pixel is, not where it is, and a step "
            "that changes rank without being a BY_DIMENSION states no square map, so neither composes into the "
            f"placement a layer is drawn with. Author a registration into {where} that does -- then create the layer."
        )

    if _blocked_by_unmappable(source_system, set(lineage_ids), edges):
        raise ValueError(
            f"'{source_system.name}' can not be placed in {where}: "
            "its data reaches other spaces only across an UNMAPPABLE relation, which declares that "
            "no point correspondence exists. There is no missing registration to author here."
        )
    raise ValueError(
        f"Nothing places '{source_system.name}' in {where}. "
        "Author the registration -- createTransformation from the data's system (or any system it "
        f"reaches through its own facts) into {where} -- then create the layer."
    )


def _blocked_by_unmappable(
    source_system: "models.CoordinateSystem",
    lineage_ids: set[int],
    edges: list["models.Transformation"],
) -> bool:
    """Whether an unplaced source is unplaced because of a stated non-correspondence.

    Mirrors :meth:`~core.logic.scene_graph.SceneGraph.placement_state` against the flat
    universe already fetched, and asks its two halves in order:

    **Does the source reach anywhere at all?** If a traversable edge takes it to any other
    space, then a registration authored from *there* would place it, and the honest answer
    is that one is missing. This half is what makes the verdict a statement rather than a
    guess. Asking only the second half -- is any lineage edge UNMAPPABLE -- called a fusion
    with one unmappable parent impossible, though registering its other parent places it,
    and told whoever hit it not to bother looking. A collection was read even more coarsely,
    off its *earliest* edge alone, so a later traversable derivation was never consulted.

    **Then: is there a stated non-correspondence to blame?** Reaching nowhere is ordinary
    for freshly ingested data, and that is UNREGISTERED. It is UNMAPPABLE only when
    something on the source's own lineage says why -- an edge recording that the operation
    which produced this data left no point correspondence behind.

    What the verdict claims is therefore exact: the graph holds no route and holds a reason.
    It does not claim nobody could ever author an edge out of this system by hand -- anyone
    can write a number -- only that the data's own history says such a number would not mean
    anything, which is the thing worth putting in front of a person.
    """
    # The reachability half. `_fact_reachable` starts at the source, so reaching only
    # itself is reaching nowhere.
    # "Anywhere at all" means another dataset's space or a shared one. A lens' own edge into
    # its container's grid keeps the walk inside one dataset -- that is how a crop is
    # constructed, not a space a registration could be authored from that the data does not
    # already stand in -- so a single-channel lens is judged as its grid would be.
    reached = _fact_reachable(source_system, edges)
    homes = residence_map(reached)
    home = homes.get(source_system.pk)
    if any(
        system_id != source_system.pk and (home is None or homes.get(system_id) != home)
        for system_id in reached
    ):
        return False

    def owner_dataset_id(system: "models.CoordinateSystem | None") -> int | None:
        if system is None:
            return None
        return residence_map([system.pk]).get(system.pk) if system is not None else None

    # The reason half. A collection owns its system outright, so an edge leaving that system
    # is its own; a dataset's are found through its lineage.
    return any(
        not is_traversable(edge)
        and (
            edge.input_id == source_system.pk
            or owner_dataset_id(edge.input) in lineage_ids
        )
        for edge in edges
        if edge.input_id
    )


def residents_exist(system: "models.CoordinateSystem") -> bool:
    """Whether any data lives in this space.

    The residence-model successor to ``kind != SHARED``: a space nothing lives in is a pure
    reference frame, and that is the only distinction the old four-value label was carrying.
    """
    return any(getattr(system, relation).exists() for relation in RESIDENT_RELATIONS)


def collection_in(system: "models.CoordinateSystem") -> Model | None:
    """The mesh / table / annotation collection living in this space, if one does.

    Only the seeding and keying paths ask, and they ask once per space rather than once per
    edge, so three bounded reads are the right shape here. A caller with a *set* of spaces
    wants :func:`container_map` instead.
    """
    for container in COLLECTION_CONTAINERS:
        found = next(iter(getattr(system, container.related_name).all()[:1]), None)
        if found is not None:
            return found
    return None


def residence_map(system_ids: "Iterable[int]") -> dict[int, int]:
    """``{coordinate_system_id: dataset_id}`` for a set of spaces, in three batched queries.

    **The direction is the whole point.** Ownership asked *space -> data*, which was a local
    column and became a reverse lookup the moment the key moved. Residence asks *data ->
    space*, and that is a local column on the data row -- so this reads `coordinate_system_id`
    off the datasets, levels and lenses and never traverses back from a space. Three ``IN``
    queries for any number of spaces, flat in the spaces *and* in the residents.

    A space several datasets live in (a hundred tiles on one stage) maps to the lowest pk,
    deterministically: this exists to *scope a search*, and any resident anchors the same
    scope. Where the whole set matters, ask the space for its residents.
    """
    ids = list(system_ids)
    if not ids:
        return {}

    mapping: dict[int, int] = {}
    # Descending pk so the lowest wins each slot, and datasets last: a space a dataset itself
    # lives in is that dataset's, even when another's lens or level also sits there.
    for source, dataset_field in (
        (models.ArrayLens, "dataset_id"),
        (models.DataArray, "dataset_id"),
        (models.ArrayDataset, "pk"),
    ):
        for system_id, dataset_id in (
            source.objects.filter(coordinate_system_id__in=ids)
            .order_by("-pk")
            .values_list("coordinate_system_id", dataset_field)
        ):
            mapping[system_id] = dataset_id
    return mapping


def _keys_for(edges: "Iterable[models.Transformation]") -> dict[int, tuple]:
    """The container key of every endpoint of these edges, in one batch."""
    endpoints = {edge.input_id for edge in edges if edge.input_id} | {
        edge.output_id for edge in edges if edge.output_id
    }
    return container_map(endpoints)


def _derivation_descendants(container_keys: set[tuple]) -> set[tuple]:
    """Every container the fact tree hangs below one of these -- primary derivations only.

    The dual of :func:`lineage_ancestors`, which walks the primary chain *up* from a
    candidate; this walks it *down* from a registered source to everything it places. A
    child descends from its **primary** parent only: a fusion whose primary is elsewhere
    is not placed by its secondary, however real that edge is as history. And it stops at
    an UNMAPPABLE primary for the same reason lineage does: a derivation whose geometry
    did not survive places nothing downstream.

    **Containers, not datasets.** Keyed on dataset ids this walk could not see a collection
    at either end -- the FK-only residency lookup was None for one -- so a table-parented dataset was
    never discovered as a descendant and was placed by nothing. A table registered into a
    world now carries its reconstruction along, which is the whole point of a localization
    table having a metric space.

    Two bounded queries per generation: one finds the candidate children (any derivation
    edge landing in the frontier), one fetches the candidates' own derivation edges so the
    primary -- the first cross-container edge by the creator's declared (pk) order, exactly
    :func:`primary_derivation_edge`'s rule -- is decided in memory, never per child.
    """
    descendants: set[tuple] = set()
    frontier = set(container_keys)
    seen = set(container_keys)

    while frontier:
        edges = list(
            models.Transformation.objects.filter(
                container_q(frontier, field="output")
            ).select_related("input", "output")
        )
        keys = _keys_for(edges)

        candidates: set[tuple] = set()
        for edge in edges:
            child = keys.get(edge.input_id)
            # A same-container edge (a lens, level or physical-space edge) is not a
            # derivation; only a cross-container one carries placement downstream.
            if child is None or child[0] == "system" or child in seen:
                continue
            if not is_derivation_edge(edge, of_container=child, keys=keys):
                continue
            candidates.add(child)

        next_frontier: set[tuple] = set()
        if candidates:
            out_edges = list(
                models.Transformation.objects.filter(
                    container_q(candidates, field="input")
                )
                .select_related("input", "output")
                .order_by("pk")
            )
            out_keys = _keys_for(out_edges)
            primary: dict[tuple, models.Transformation] = {}
            for edge in out_edges:
                child = out_keys.get(edge.input_id)
                if child is None or not is_derivation_edge(
                    edge, of_container=child, keys=out_keys
                ):
                    continue
                primary.setdefault(child, edge)
            for child, edge in primary.items():
                if child in seen or not is_traversable(edge):
                    continue
                if out_keys.get(edge.output_id) in seen:
                    seen.add(child)
                    descendants.add(child)
                    next_frontier.add(child)
        frontier = next_frontier

    return descendants


def _placement_seeds(space: "models.CoordinateSystem") -> set[tuple]:
    """The containers this space places *directly* -- with no lineage in between.

    The registrations' traversable inputs, plus an owned world's own container (and, for a
    collection world, the container it was derived from). Split out of
    :func:`placeable_system_ids_in` because ``derived_only`` needs the two groups told
    apart: everything else placeable in the space hangs below one of these on the
    primary-derivation chain, and a seed is by definition a container that needs no
    lineage tree to be placeable.
    """
    world = space

    registrations = list(
        models.Transformation.objects.filter(output=world)
        # Both endpoints, because `system_dataset` reads each side's residence to bucket the
        # edge; unselected, that reverse walk is a query per registration, which made this grow
        # one query per source in the space.
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
    )

    # The containers the space's registrations anchor. One batched container map rather than
    # `system_dataset` per registration, which was a query each and made this grow one query
    # per source in the space.
    # Deliberately `is_traversable` and not `is_condensable`, though the walk below narrows to
    # the latter: seeding decides which containers' *edges are fetched*, and dropping a FIELD
    # registration here would hide the fetch of everything affinely upstream of it. The
    # narrowing belongs at the walk, where it is one line and cannot lose a route -- the
    # agreement `tests/test_placeable_in_filter.py` pins is between the walks, not the fetches.
    walkable_inputs = {
        edge.input_id
        for edge in registrations
        if edge.input_id and is_traversable(edge)
    }
    seeds = {
        key for key in container_map(walkable_inputs).values() if key[0] != "system"
    }

    # An owned world (a scene rooted at a dataset's intrinsic pixels, its physical space, or
    # a collection's own space) anchors its own container with no registration at all: the
    # data is in its own space by construction, so the container seeds the set directly.
    world_key = container_map([world.pk]).get(world.pk)
    if world_key is not None and world_key[0] != "system":
        seeds.add(world_key)
        # A collection world *also* seeds what it was derived from, and only across a
        # traversable derivation -- an UNMAPPABLE one places nothing, and seeding through it
        # would make this set disagree with `is_placeable_in`. Kept rather than dropped when
        # the seeding became container-keyed: `_derivation_descendants` closes *downward*,
        # and reaching a collection's source is the one hop that goes the other way.
        if world_key[0] != "dataset":
            derivation = collection_derivation_edge(world)
            if derivation is not None and is_traversable(derivation):
                source_key = container_map([derivation.output_id]).get(
                    derivation.output_id
                )
                if source_key is not None and source_key[0] != "system":
                    seeds.add(source_key)

    return seeds


def placeable_system_ids_in(
    space: "models.CoordinateSystem", *, derived_only: bool = False
) -> set[int]:
    """The ids of every coordinate system with an affinely composable path into this space.

    The batched dual of :func:`is_placeable_in`: rather than ask "can *this* source
    reach the space", it computes the whole set that can, in a bounded fetch and one walk, so a
    filter over thousands of candidates costs a constant number of queries instead of one BFS
    each. It shares the fact-tree rule and the traversal predicates with the single-source
    path, so the two never disagree -- a candidate is in this set exactly when
    ``is_placeable_in(..., require_affine=True)`` says yes (pinned by
    ``tests/test_placeable_in_filter.py``).

    **Strict, with no flag to loosen it.** Every caller of this is a picker -- the
    ``placeableIn`` filters, ``CoordinateSystem.placedSystems`` -- offering candidates a layer
    mutation will then be asked to accept, and a picker that offers what the gate refuses is
    worse than one that offers nothing. The loose question exists on `is_placeable_in` because
    `assert_placeable_in` needs it to *classify a failure*; nothing batched needs to.

    The universe is the space's registrations -- a property of the *space*, shared by every
    scene over it -- closed over the datasets they anchor and those datasets'
    primary-derivation *descendants* (a derived dataset is placed through its primary
    parent's registration), plus the collection edges landing in any anchored dataset (a
    mesh or table reaches world through the image it was extracted from). Reachability is
    then a single reverse walk from world over that universe: every node from which world
    is reachable.

    ``derived_only`` keeps just the systems of the containers that *needed* a lineage tree
    to get here -- the segmentations, deconvolutions and projections riding an ancestor's
    registration -- and drops everything the space registers directly. It narrows, and only
    narrows: the result stays a subset of the full set, so every member is still placeable
    and :func:`assert_placeable_in` needs no twin of it. It is a picker's preference about
    what to offer, never a gate on what may be created.
    """
    world = space

    seeds = _placement_seeds(space)
    # `_derivation_descendants` starts from `seen = set(seeds)` and skips any candidate
    # already in it, so a container the space registers directly can never come back as a
    # descendant of another -- which is exactly what makes a dataset that is *both*
    # registered here and derived from something else here come out of `derived_only`
    # excluded. There is deliberately no `descendants - seeds` below: the subtraction would
    # be a no-op dressed up as the rule.
    descendants = _derivation_descendants(seeds)
    container_keys = seeds | descendants

    # Edges *into* an anchored container as well as *out of* one: the out-edges carry a
    # container's own facts (a dataset's lenses, levels, physical spaces) and its
    # descendants'; the in-edges carry a collection's derivation (a mesh or table system ->
    # the image's intrinsic), the one edge a registered image's own bucket would otherwise miss.
    edges = list(
        models.Transformation.objects.filter(
            container_q(container_keys, field="input")
            | container_q(container_keys, field="output")
            | Q(input=world)
            | Q(output=world)
        )
        .distinct()
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
    )

    # The walkable universe: the fact tree, plus this world's own claims. A claim into
    # Every edge is walkable (RFC-9). There is no fact/claim split to filter on, and chains
    # through several spaces are legal -- how far to trust a hop is that edge's `validity`,
    # and which of several routes wins is :func:`_bfs_tree`'s to say, not this fetch's.
    #
    # Selector-scoped edges are walkable here too, and for the same reason `is_placeable_in`
    # counts them: this answers *what can be placed here*, and a dataset corrected per channel
    # can. Excluding them hid such a dataset from the `placeableIn` filter and from the scene
    # builder, so a space that held it offered a scene with the layer missing. No map is
    # composed from this walk -- it yields a set of system ids, not a path.
    adjacency = adjacency_of(edges, admit_scoped=True, require_affine=True)

    # Reverse the adjacency and walk out from world: a node is placeable exactly when world
    # is reachable *from* it, which is world reaching it in the reversed graph.
    reverse: dict[int, list[int]] = {}
    for node, steps in adjacency.items():
        for _edge, _inverted, neighbor in steps:
            reverse.setdefault(neighbor, []).append(node)

    reachable = {world.pk}
    frontier = [world.pk]
    while frontier:
        next_frontier: list[int] = []
        for node in frontier:
            for previous in reverse.get(node, ()):
                if previous not in reachable:
                    reachable.add(previous)
                    next_frontier.append(previous)
        frontier = next_frontier

    if not derived_only:
        return reachable

    # One batched container map over what the walk found, rather than a second walk: which
    # group a system belongs to is a property of its container, and both groups were
    # computed above.
    keys = container_map(reachable)
    return {system_id for system_id in reachable if keys.get(system_id) in descendants}


def placeable_lens_dataset_ids(
    space: "models.CoordinateSystem", *, derived_only: bool = False
) -> set[int]:
    """The datasets every one of whose lenses is placeable in this space.

    Placeability is a property of the *dataset*, not the individual lens: an unsliced lens'
    space is the intrinsic system, a sliced lens' system reaches it across a crop/scale, and
    a dataset anchored in its physical space reaches the destination through that space -- so
    if any of a dataset's systems reaches it, every lens of it does. One walk
    (:func:`placeable_system_ids_in`) and one residency lookup (:func:`residence_map`).
    """
    return set(
        residence_map(
            placeable_system_ids_in(space, derived_only=derived_only)
        ).values()
    )


def placeable_container_ids(
    space: "models.CoordinateSystem",
    *,
    derived_only: bool = False,
    placeable: set[int] | None = None,
) -> dict[type, set[int]]:
    """Every container placeable in this space, by model: the datasets whose lenses reach it, and the collections whose own system does.

    One walk of the placeable systems, one residency lookup for the datasets, then one query
    per collection model. A collection -- a table, a sparse dataset, a mesh, a network, an
    annotation collection -- owns its system one-to-one, so it is placeable exactly when that
    system is in the set; a dataset is placeable when any of its systems is. ``placeable``
    is that walk's answer when the caller already has it (:func:`placeable_system_ids_memo`).
    """
    if placeable is None:
        placeable = placeable_system_ids_in(space, derived_only=derived_only)
    by_model: dict[type, set[int]] = {
        models.ArrayDataset: set(residence_map(placeable).values())
    }
    for container in COLLECTION_CONTAINERS:
        by_model[container.model] = (
            set(
                container.model.objects.filter(
                    coordinate_system_id__in=placeable
                ).values_list("pk", flat=True)
            )
            if placeable
            else set()
        )
    return by_model


#: Keys for the per-request memos on the context's loader store (``kante`` ``_loaders``).
_PLACEABLE_SYSTEMS_KEY = "placeable_system_ids"
_PLACEABLE_CONTAINERS_KEY = "placeable_container_ids"


def placeable_system_ids_memo(
    loaders: "dict[str, object] | None",
    space: "models.CoordinateSystem",
    *,
    derived_only: bool = False,
) -> set[int]:
    """:func:`placeable_system_ids_in`, computed once per space per request.

    The walk is not cheap -- a registrations fetch, a residence map (three queries), a
    descendant closure, a lineage-closed edge fetch and a reverse BFS -- and a picker asks it
    of one space many times in one request: `placedSystems`, and every aliased `placeableIn`
    list (the Add Layer form asks ten). The same space cannot have two answers in one
    request. Uncached when there is no request store (``loaders`` is None).
    """
    if loaders is None:
        return placeable_system_ids_in(space, derived_only=derived_only)
    memo = loaders.setdefault(_PLACEABLE_SYSTEMS_KEY, {})
    assert isinstance(memo, dict)
    key = space.pk if not derived_only else (space.pk, True)
    if key not in memo:
        memo[key] = placeable_system_ids_in(space, derived_only=derived_only)
    return memo[key]


def placeable_container_ids_memo(
    loaders: "dict[str, object] | None",
    space: "models.CoordinateSystem",
    *,
    derived_only: bool = False,
) -> dict[type, set[int]]:
    """:func:`placeable_container_ids`, computed once per space per request (see :func:`placeable_system_ids_memo`)."""
    if loaders is None:
        return placeable_container_ids(space, derived_only=derived_only)
    memo = loaders.setdefault(_PLACEABLE_CONTAINERS_KEY, {})
    assert isinstance(memo, dict)
    key = (space.pk, derived_only)
    if key not in memo:
        memo[key] = placeable_container_ids(
            space,
            derived_only=derived_only,
            placeable=placeable_system_ids_memo(
                loaders, space, derived_only=derived_only
            ),
        )
    return memo[key]


def placeable_table_dataset_ids(space: "models.CoordinateSystem") -> set[int]:
    """The table datasets whose own coordinate system is placeable in this space (see :func:`placeable_container_ids`)."""
    return placeable_container_ids(space)[models.TableDataset]


def categorized_dataset_ids(dataset_ids: "Iterable[int]") -> set[int]:
    """Of these datasets, the ones whose *primary* derivation declares CATEGORIZED.

    The batched twin of :func:`primary_derivation_edge` composed with a ``value_relation``
    test -- the very signal :func:`core.logic.scene._infer_kind` reads to bootstrap a label
    layer, asked of a whole candidate list at once so a picker can offer exactly the masks.
    The reuse is the point: a lens the filter calls a label and a scene builder would draw
    as an image is a disagreement about the data, not about presentation.

    Scoped to ``input__datasets``, matching :func:`derivation_edges`' ``input=dataset.
    intrinsic_coordinate_system`` and deliberately *not* ``container_q(..., field="input")``.
    A dataset's container key also matches its lenses' and levels' systems, so the container
    form would admit an edge authored off one of those -- and since the primary is the first
    by pk over whatever was admitted, the wider set could pick a different primary than
    ``derivation_edges`` does and answer a different question. (``_derivation_descendants``
    keeps the container scope: it asks about placement, which is pinned separately.)

    Two queries: the candidates' out-edges in pk order, then one batched container map over
    their outputs so the cross-container test is decided in memory.
    """
    dataset_ids = set(dataset_ids)
    if not dataset_ids:
        return set()

    edges = list(
        models.Transformation.objects.filter(input__datasets__in=dataset_ids)
        .annotate(_source_dataset=F("input__datasets__id"))
        .select_related("input", "output")
        .order_by("pk")
    )
    keys = container_map({edge.output_id for edge in edges if edge.output_id})

    primary: dict[int, models.Transformation] = {}
    for edge in edges:
        dataset_id = edge._source_dataset
        if dataset_id not in dataset_ids or not is_derivation_edge(
            edge, of_container=("dataset", dataset_id), keys=keys
        ):
            continue
        # First by pk wins, kind-blind: the creator's declared order is the primary parent,
        # exactly `derivation_edges`' rule, and an UNMAPPABLE primary is still the primary.
        primary.setdefault(dataset_id, edge)

    return {
        dataset_id
        for dataset_id, edge in primary.items()
        if edge.value_relation == enums.ValueRelationChoices.CATEGORIZED.value
    }


def adjacency_of(
    edges: "Iterable[models.Transformation]",
    *,
    at: dict[str, int] | None = None,
    admit_scoped: bool = False,
    require_affine: bool = False,
) -> dict[int, list[tuple["models.Transformation", bool, int]]]:
    """Build the BFS adjacency of an edge collection.

    Forwards, unless the edge says there is nothing to walk: an UNMAPPABLE edge relates
    two systems while declaring that no point of one corresponds to a point of the other,
    so a path across it would be composing a map out of a stated non-correspondence.
    Backwards only if the edge has an inverse to offer -- a rank-changing edge does not,
    and neither does a warp field at any rank.

    ``at`` is where the caller is standing -- ``{"c": 2}`` -- and it gates the per-index edges
    through :func:`selector_admits`. Omitted, selector-scoped edges are simply not in the
    adjacency, so every walk that does not care about them behaves exactly as it did before they
    could be written. This is the *only* place the selector is consulted during a search: the
    universe fetch does not depend on ``at`` at all, which is what lets one fetched universe
    answer for several coordinates without rebuilding, and keeps the per-request memo intact.

    ``require_affine`` narrows the *forward* edges to those with a closed affine form
    (:func:`is_condensable`), so a walk over the result cannot return a route `condense_path`
    would refuse. The reverse edges need no narrowing: :func:`is_reverse_traversable` already
    demands an invertible kind and equal rank, which is closed-form by construction. Passed by
    the placement gate, which must not accept a layer no renderer can draw, and by the first
    pass of `SceneGraph.placement_path`, which prefers such a route where one exists.

    ``admit_scoped`` builds the adjacency of *existence* instead: scoped edges are in it
    whatever ``at`` says. Only the callers asking whether a thing is placed at all may pass it
    -- :func:`is_placeable_in` and the two reasons an unplaced layer is given -- because the
    resulting path is not a map. Composing one without fixing the coordinate would state a
    per-channel correction as though it held on every channel.
    """
    adjacency: dict[int, list[tuple[models.Transformation, bool, int]]] = {}
    seen: set[int] = set()
    for edge in edges:
        if edge.pk in seen or not edge.input_id or not edge.output_id:
            continue
        seen.add(edge.pk)
        if not selector_admits(edge, at, admit_scoped=admit_scoped):
            continue
        if is_traversable(edge) and (not require_affine or is_condensable(edge)):
            adjacency.setdefault(edge.input_id, []).append(
                (edge, False, edge.output_id)
            )
        if is_reverse_traversable(edge):
            adjacency.setdefault(edge.output_id, []).append((edge, True, edge.input_id))
    return adjacency


def create_identity_registration(
    *,
    input_system: "models.CoordinateSystem",
    world: "models.CoordinateSystem",
    shared: list[str],
    name: str,
    validity: str,
    ctx: CreationContext,
) -> "models.Transformation":
    """One identity placement edge on the named shared axes.

    A BY_DIMENSION with one IDENTITY part over the shared axes, because that is the only shape
    that can say "these axes correspond one-to-one, and I claim nothing about the rest" -- a
    square edge between systems of different rank cannot.

    Its one caller in the product is the minting of a scene's annotation collection, which
    gives the collection a space copying the world's axes and then states, with this edge,
    that the two correspond -- exact by construction, so VALIDATED. Nothing else here
    fabricates a placement: a registration over data that already exists is authored
    explicitly, through ``createTransformation``.

    ``validity`` is required, and used to default to UNKNOWN for the deleted scene bootstrap,
    which was assuming units. `PlacementValidity.UNKNOWN`'s description now promises the
    server writes it nowhere -- a default here is how that promise gets broken by someone
    who simply did not pass the argument.
    """
    edge = models.Transformation.objects.create(
        kind=enums.TransformKindChoices.BY_DIMENSION.value,
        name=name,
        input=input_system,
        output=world,
        input_axes=shared,
        output_axes=shared,
        params={},
        parts=[
            {
                "kind": enums.PartKind.IDENTITY.value,
                "input_axes": list(shared),
                "output_axes": list(shared),
                "params": {},
            }
        ],
        validity=validity,
        creator=ctx.user,
        organization=ctx.organization,
    )
    return edge


def lineage_graph(
    root: "models.CoordinateSystem",
    *,
    organization: "Organization",
    max_depth: int | None = None,
) -> tuple[list, list["models.Transformation"]]:
    """Every container related to this one by derivation, and the edges between them.

    The lineage counterpart of :func:`traverse`, and the difference is which edges are
    *walked*: that one crosses every edge touching a space, so a registration pulls in
    everything else registered into the same world -- which is the neighbourhood, not the
    provenance. This crosses **derivation edges only** (:func:`is_derivation_edge`), so what
    comes back is exactly "what was this computed from, and what was computed from it",
    transitively, in both directions.

    Both directions on purpose. Asking a source what came out of it and asking a product
    what went into it are the same graph read from two ends, and a client standing on a
    mask wants the image above it *and* the measurement table below it.

    **Kind-blind, like `derivation_edges` and unlike `lineage_ancestors`.** The latter walks
    the *spatial* lineage -- who places whom -- and stops at an UNMAPPABLE primary, because
    data whose geometry did not survive inherits no placement. This is the *historical*
    lineage, where an UNMAPPABLE edge is the whole point: "this came from that, and the
    geometry did not survive" is the fact the kind exists to record, and dropping it here
    would break the chain exactly where a measurement table hangs off its instance mask.
    Each edge carries its own `kind`, so a client wanting only the placing chain filters on it.

    One query per generation, and the nodes come back as *containers* rather than spaces --
    a lineage is a story about data, and a dataset's grid, its levels and its lenses are one
    node in it rather than three.
    """
    start = container_map([root.pk]).get(root.pk)
    if start is None or start[0] == "system":
        # A world belongs to no container, so nothing was derived from it and nothing
        # derives from it. An empty graph, not an error: asking is reasonable.
        return [], []

    reached: set[tuple] = {start}
    frontier: set[tuple] = {start}
    edges: dict[int, models.Transformation] = {}
    depth = 0

    while frontier and (max_depth is None or depth < max_depth):
        touching = list(
            models.Transformation.objects.filter(organization=organization)
            .filter(
                container_q(frontier, field="input")
                | container_q(frontier, field="output")
            )
            .distinct()
            .select_related("input", "output")
        )
        keys = _keys_for(touching)
        drawn = drawing_surfaces(
            {keys[edge.input_id] for edge in touching if edge.input_id in keys}
        )

        discovered: set[tuple] = set()
        for edge in touching:
            child = keys.get(edge.input_id)
            if child is None or not is_lineage_edge(
                edge, of_container=child, keys=keys, drawn=drawn
            ):
                continue
            parent = keys.get(edge.output_id)
            if parent is None:
                continue
            edges[edge.pk] = edge
            # A cycle is a graph the walk must survive rather than an error: `reached` is
            # what makes it terminate.
            for endpoint in (child, parent):
                if endpoint not in reached:
                    reached.add(endpoint)
                    discovered.add(endpoint)

        frontier = discovered
        depth += 1

    # Both endpoints inside the component, so no edge dangles off a node that is not in
    # `nodes` -- at a `maxDepth` cutoff the boundary edges are precisely the ones that would.
    keys = _keys_for(edges.values())
    kept = [
        edge
        for edge in edges.values()
        if keys.get(edge.input_id) in reached and keys.get(edge.output_id) in reached
    ]

    by_kind: dict[str, list[int]] = {}
    for kind, pk in reached:
        by_kind.setdefault(kind, []).append(pk)

    nodes: list = []
    # Presentation order, deduplicated: the three models sharing the `dataset` key are one
    # node kind, so this walks the keys in `CONTAINERS` order rather than the models.
    for key in dict.fromkeys(container.key for container in CONTAINERS):
        pks = by_kind.get(key)
        if not pks:
            continue
        model = MODEL_BY_KEY[key]
        query = model.objects.filter(pk__in=pks)
        # The containers escape to a client whole, so a co-tenant's must not: the same
        # reason `SpaceGraph` scopes and `SceneGraph`, which returns edges, does not.
        if hasattr(model, "organization"):
            query = query.filter(organization=organization)
        nodes.extend(query.select_related("coordinate_system").order_by("pk"))

    return nodes, sorted(kept, key=lambda edge: edge.pk)


def traverse(
    root: "models.CoordinateSystem",
    *,
    organization: "Organization",
    max_depth: int | None = None,
    direction: "enums.GraphDirection" = enums.GraphDirection.BOTH,
) -> tuple[list["models.CoordinateSystem"], list["models.Transformation"]]:
    """The connected component around a coordinate system: every system it reaches, and every edge between them.

    ``direction`` narrows the walk: OUTGOING follows edges from input to output only (where
    this space maps to), INCOMING from output to input only (what maps into it). Either keeps
    a walk from crossing a shared world into everything else registered there.

    Reachability here is **undirected**, and deliberately so. Direction is a fact about how an
    edge composes, not about what it touches: standing on a physical space and asking what
    transforms relate to it, the answer plainly includes the pixel-to-physical edge that points
    *into* it. Walking only forward would return the empty set for exactly the systems a user
    is most likely to start from. The edges come back with their true stored direction and
    their axis names, so a client can still tell what is invertible (`is_reverse_traversable`)
    and what is not -- which is the placement question, and a different one.

    This does not compose anything, and it is not scene-scoped. It hands back the subgraph;
    what to do with it is the client's, in keeping with the rest of this module.

    The walk is batched -- one query per level of the search rather than one per node -- so a
    graph of any width costs O(depth) queries, and the two closing queries fetch the systems
    with their axes and the edges with everything a `Transformation` selection can ask for.
    Without those the discovery query would be a per-edge N+1 the moment a client selected
    `inputAxes`: this returns a list, and a plain list is invisible
    to the optimizer.
    """
    reached: set[int] = {root.pk}
    frontier: set[int] = {root.pk}
    depth = 0

    while frontier and (max_depth is None or depth < max_depth):
        # Only the endpoints matter for the walk, so do not drag whole rows through it.
        if direction is enums.GraphDirection.OUTGOING:
            touching = Q(input_id__in=frontier)
        elif direction is enums.GraphDirection.INCOMING:
            touching = Q(output_id__in=frontier)
        else:
            touching = Q(input_id__in=frontier) | Q(output_id__in=frontier)
        endpoints = (
            models.Transformation.objects.filter(organization=organization)
            .filter(touching)
            .values_list("input_id", "output_id")
        )

        discovered: set[int] = set()
        for input_id, output_id in endpoints:
            if direction is enums.GraphDirection.OUTGOING:
                ends: tuple[int | None, ...] = (output_id,)
            elif direction is enums.GraphDirection.INCOMING:
                ends = (input_id,)
            else:
                ends = (input_id, output_id)
            for endpoint_id in ends:
                # A cycle (any loop in the graph) is one the walk must survive, not an
                # error: `reached` is what makes the search terminate.
                if endpoint_id is not None and endpoint_id not in reached:
                    reached.add(endpoint_id)
                    discovered.add(endpoint_id)

        frontier = discovered
        depth += 1

    # The residents come along too. This returns a plain list, which is invisible to the
    # optimizer, so a client selecting `residents` would otherwise pay six reverse queries
    # per node -- the same reason `axes` is prefetched here rather than left to the field.
    systems = list(
        models.CoordinateSystem.objects.filter(pk__in=reached)
        .prefetch_related("axes", *RESIDENT_RELATIONS)
        .order_by("pk")
    )

    # Both endpoints inside the component, so no edge dangles off a node that is not in
    # `systems` -- at a `maxDepth` cutoff the boundary edges are precisely the ones that
    # would.
    edges = list(
        models.Transformation.objects.filter(
            organization=organization,
            input_id__in=reached,
            output_id__in=reached,
        )
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
        .order_by("pk")
    )

    return systems, edges


#: A space **nothing lives in**: a pure reference frame, a world. The residence-model
#: successor to "every owner FK is null" -- the same shape, read through the reverse
#: relations -- and it survives the loss of the fact/claim split because it is a better rule
#: than the one it replaces: it names what a world *is* rather than how its edges were made.
#:
#: Used to keep a walk from ever *standing on* such a space. Excluding only the edges that
#: point into one is not enough: a single stray edge back out would put it in the frontier,
#: and the next level would pull in every dataset registered there.
#:
#: **Derived from `RESIDENT_RELATIONS`, not written out.** It used to be a hand-written list of
#: six ``__isnull`` keys beside a `CONTAINERS` tuple whose whole purpose was to be the single
#: copy of that list -- and the two drifted exactly as that arrangement invites: `SparseDataset`
#: was added to the model layer and never to this dict, so a space holding only a sparse dataset
#: answered "nothing lives here" and was refused as a world. Deriving it means a container is
#: still one line in `CONTAINERS` and nothing else, which is what that tuple promises.
_UNINHABITED: dict[str, bool] = {
    f"{related_name}__isnull": True for related_name in RESIDENT_RELATIONS
}


def fact_paths(
    root: "models.CoordinateSystem",
    *,
    organization: "Organization",
    max_depth: int | None = None,
) -> dict[int, list[tuple["models.Transformation", bool]]]:
    """Every system fact-reachable from ``root``, each with its ``(edge, inverted)`` path.

    The scene-independent sibling of :func:`traverse`: the same batched frontier walk, but
    over the **fact component** only -- derivations, pyramid levels, lenses, physical spaces --
    so a probe on a source image can find the instance mask derived from it. Three refusals
    define the component. Registrations are never crossed and a SHARED system is never even
    stood on (either side, see ``_UNINHABITED``): which claims compose is a scene's
    say-so, and this walk has no scene. UNMAPPABLE never walks, in either direction. And an
    edge with a FIELD part is payload, not connectivity: a key is what a caller collects *at*
    the reached systems, and crossing it would put a table's index space in the frontier; a
    placing field (a warp) has no form a plan's `path` can be composed with without reading
    the array, which a plan's executor does not do.

    Two phases. The frontier walk over-reaches on purpose (it knows endpoints, not
    primaries or invertibility); the second fetch pulls every edge *touching* the reached
    set -- one endpoint, deliberately, because an UNMAPPABLE primary's far side is
    unreached. Connectivity then keeps only the edges with *both* endpoints inside the
    reached set -- the frontier walk already refused to enter an uninhabited space, so an
    edge leading into one is an edge out of this probe's world -- :func:`adjacency_of`
    refuses the untraversable directions, and a single BFS tree yields one deterministic
    shortest path per reached system. Nothing is composed: the
    steps come back in stored direction with the inversions flagged, exactly like
    ``pathToWorld``, and composing them is the client's job for the reason it always is.
    """
    reached: set[int] = {root.pk}
    frontier: set[int] = {root.pk}
    depth = 0

    while frontier and (max_depth is None or depth < max_depth):
        endpoints = (
            models.Transformation.objects.filter(organization=organization)
            .filter(Q(input_id__in=frontier) | Q(output_id__in=frontier))
            .exclude(kind=enums.TransformKindChoices.UNMAPPABLE.value)
            .exclude(field_part_q())
            .exclude(dereference_q())
            .exclude(
                **{f"input__{lookup}": value for lookup, value in _UNINHABITED.items()}
            )
            .exclude(
                **{f"output__{lookup}": value for lookup, value in _UNINHABITED.items()}
            )
            .values_list("input_id", "output_id")
        )

        discovered: set[int] = set()
        for input_id, output_id in endpoints:
            for endpoint_id in (input_id, output_id):
                if endpoint_id is not None and endpoint_id not in reached:
                    reached.add(endpoint_id)
                    discovered.add(endpoint_id)

        frontier = discovered
        depth += 1

    edges = list(
        models.Transformation.objects.filter(organization=organization)
        .filter(Q(input_id__in=reached) | Q(output_id__in=reached))
        .select_related("input", "output")
        .prefetch_related("input__axes", "output__axes")
        .order_by("pk")
    )

    connectivity = [
        edge
        for edge in edges
        if not field_parts_of(edge)
        and edge.input_id in reached
        and edge.output_id in reached
    ]
    parents = _bfs_tree(adjacency_of(connectivity), root.pk, max_depth=max_depth)

    return {pk: _steps_from_parents(parents, root.pk, pk) for pk in parents}


def walk_towards_intrinsic(
    system: "models.CoordinateSystem",
) -> tuple[list["models.Transformation"], "models.CoordinateSystem"]:
    """The composable edges from a system down towards intrinsic pixels, and where they end.

    **One definition, not one traversal.** A bounding box, the frame it is denominated in and
    the chain version recorded beside it are three halves of one fact, and three *different*
    walks could disagree and let a box be labelled with a frame it is not in. So this returns
    both the edges and the endpoint, and :func:`path_to_intrinsic`, :func:`intrinsic_frame` and
    :func:`transform_version` are three readings of one answer. They each call this afresh
    rather than sharing a result, so writing an annotation walks the chain more than once --
    correct, but not free, and worth memoizing per request if it ever shows up in a profile.

    Intrinsic pixel space is scene-independent, unit-independent and always defined, which is
    exactly why the ROI bounding box is expressed against it rather than against a scene's
    world or a physical space: world is scene-owned, and a physical space's edge can be
    refined -- pixel space never moves.

    **The walk stops rather than fails**, and there are three ways to stop short of pixels:

    - *Nowhere left to go.* A world or a physical space's edges point away from intrinsic, and
      a freestanding collection has no derivation at all. Its own space is the honest frame
      for its boxes.
    - *A cycle.* Refusing to go round again is the whole requirement; where it stops is a
      frame like any other.
    - *An edge with no fixed-rank matrix* (:func:`coords.has_matrix`) -- a BY_DIMENSION
      registration or a rank-changing derivation. Crossing it would mean inventing an extent
      along an axis the edge deliberately says nothing about.

    Stopping short used to be a ``ValueError`` that :func:`intrinsic_chain` swallowed into "no
    chain", which threw away the hops that *were* composable while :func:`intrinsic_frame`
    kept walking -- so the box sat in the frame it was drawn in and the frame column named a
    system one or more hops downstream. The BY_DIMENSION case did not even get that far: it
    raised out of the composer, and every draw into the collection behind such an edge 500'd.
    """
    dataset = system_dataset(system)

    edges: list[models.Transformation] = []
    current = system
    seen: set[int] = set()

    # `datasets` is the reverse FK, and it is the whole test: a mesh collection's or a table's
    # native space is a pixel grid too, but only an *array dataset* living in a space marks the
    # grid this walk terminates at -- a collection's space still has a derivation edge to cross.
    while current is not None and not current.datasets.exists():
        if current.pk in seen:
            break
        seen.add(current.pk)

        edge = _edge_towards_intrinsic(current, dataset)
        if edge is None or not coords_logic.has_matrix(edge.kind):
            break

        edges.append(edge)
        current = edge.output

    return edges, current


def path_to_intrinsic(system: "models.CoordinateSystem") -> list[tuple[str, dict]]:
    """The chain :func:`walk_towards_intrinsic` composes, as (kind, params) for `to_matrix`.

    Empty when the system is already an intrinsic one, and empty when the first edge out of it
    is one the walk will not cross.
    """
    return [_edge_params(edge) for edge in walk_towards_intrinsic(system)[0]]


def intrinsic_frame(system: "models.CoordinateSystem") -> "models.CoordinateSystem":
    """The system a box drawn in this one is *stored* against: where the walk ends.

    The system itself when the walk crosses nothing, which is the common case for a
    collection: a drawing space registered into a world, or derived across a rank change,
    keeps its boxes in its own coordinates.
    """
    return walk_towards_intrinsic(system)[1]


def record_bbox_frame(
    collection: "models.AnnotationCollection", system: "models.CoordinateSystem"
) -> None:
    """Name the frame this collection's stored boxes will be in, once, at creation.

    Named now, while the answer is unambiguous, because every box the collection stores is a
    set of numbers against it. Recovering it later means re-walking the chain, and a second
    copy of that walk is a second chance to name the wrong frame.

    Stored only when the frame is a system *other* than the collection's own -- see the
    field, where a self-reference under PROTECT would make the collection undeletable.

    One writer for both creation paths. The explicit path did not write it at all, so a
    collection with a composable derivation stored its boxes in the dataset's pixel grid
    while ``effective_bbox_system`` answered "my own space" -- and the spatial queries that
    only compare within one frame compared two frames.
    """
    frame = intrinsic_frame(system)
    if frame is None or frame.pk == system.pk:
        return
    collection.bbox_system = frame
    collection.save_without_historical_record(update_fields=["bbox_system"])


def _edge_towards_intrinsic(
    system: "models.CoordinateSystem", dataset: "models.ArrayDataset | None"
) -> "models.Transformation | None":
    """The edge leading out of a system and *towards the data*, never out into a scene.

    Ordered by pk so the choice between two candidates is deterministic rather than
    whatever the database happens to return first. An edge nothing can be walked across
    is not a candidate: an UNMAPPABLE edge out of this system leads nowhere a coordinate
    can follow, and taking it would compose an ROI's box through a map that does not
    exist.

    **Two populations of system, and the second used to have no rule at all.** A system that
    belongs to a dataset must stay inside it: a registration points *out* of the dataset --
    from a lens, an array or the intrinsic system into some scene's world -- and it is not
    ordered behind the edge that goes up towards intrinsic, so an unfiltered "first edge out
    of this system" can pick it. A system that belongs to *no* dataset -- a collection's
    drawing space -- read ``dataset is None`` as "then any edge will do", which is the same
    hole with the guard switched off: the scene-minted annotation collection's only edge is
    its registration into the world, so the walk took it every time. It got away with it only
    because the world dead-ended one hop later and the whole chain was discarded.

    :func:`collection_derivation_edges` is the rule for that second population, and it is the
    same predicate ``derivedFrom`` reports: an edge into a shared space lands in no container,
    so it is a placement, not a lineage, and this walk has no business crossing it.
    """
    if dataset is None:
        return next(
            (
                edge
                for edge in collection_derivation_edges(system)
                if is_traversable(edge)
            ),
            None,
        )

    candidates = (
        models.Transformation.objects.filter(input=system)
        .select_related("output")
        .order_by("pk")
    )

    for edge in candidates:
        if not is_traversable(edge):
            continue
        if system_dataset(edge.output) == dataset:
            return edge
    return None


def _edge_params(edge: "models.Transformation") -> tuple[str, dict]:
    """An edge as (kind, params), in the shape :func:`coords.to_matrix` expects.

    A SEQUENCE's steps are flattened into one params dict. A MAP_AXIS's permutation is
    written out as an `affine`: it lives in the `input_axes` / `output_axes` *columns*,
    which `to_matrix` never sees, so composing it any other way would mean threading two
    more arguments through every caller for the one kind that needs them.
    """
    if edge.kind == enums.TransformKindChoices.MAP_AXIS.value:
        axis_order = [axis.name for axis in edge.input.axes.all()]
        return edge.kind, {
            "affine": coords_logic.permutation_matrix(
                edge.input_axes or [], edge.output_axes or [], axis_order
            )
        }

    if edge.kind != enums.TransformKindChoices.SEQUENCE.value:
        return edge.kind, edge.params

    params: dict = {}
    for _, step_params in edge.step_pairs:
        params.update(step_params)
    return edge.kind, params


def _edge_step(
    edge: "models.Transformation", *, inverted: bool = False
) -> "coords_logic.AxedStep":
    """An edge as an `AxedStep`: its map, plus both endpoints' full axis orders.

    Deliberately not built on :func:`edge_axis_names`, which returns the *stored subset* for a
    BY_DIMENSION edge. A rank-changing push needs both -- the subset, to know which axes the
    parameters act on, and the systems' full orders, to know which of the rest pass through
    and which the edge never mentions -- and one list cannot be both.

    ``inverted`` is the flag a placement path carries beside each edge, and it is undone here
    rather than by each composer: :func:`~core.logic.coords.invert_step` is the one place a
    backwards step becomes a forward one, so no two callers can disagree about what walking
    an edge the other way means. It raises for a step with no inverse -- which the walk never
    flags, `adjacency_of` offering an edge backwards only where `is_reverse_traversable`
    holds, so this is a guard rather than a branch.
    """

    # Each endpoint's axes read once. `axes.all()` builds a fresh queryset per call unless a
    # prefetch upstream has filled the cache, and this runs once per edge per placement per
    # scene -- four queries where two will do is not a rounding error on the extent walk.
    input_axes_rows = list(edge.input.axes.all())
    output_axes_rows = list(edge.output.axes.all())

    step = coords_logic.AxedStep(
        kind=edge.kind,
        params=edge.params or {},
        input_axes=tuple(axis.name for axis in input_axes_rows),
        output_axes=tuple(axis.name for axis in output_axes_rows),
        # Both endpoints' units, positionally parallel to their names. Read here rather than
        # left to the composer because this is the one place that has the ORM rows: a step is
        # the last thing that knows which two *systems* it came from, and a unit pair is a
        # property of that pair. `coords_logic.step_forms` uses them for pass-through axes
        # only -- see `_pass_through_factor` for why that is the only defensible scope.
        input_units=tuple(axis.unit for axis in input_axes_rows),
        output_units=tuple(axis.unit for axis in output_axes_rows),
        acts_on_input=tuple(edge.input_axes)
        if edge.kind == enums.TransformKindChoices.MAP_AXIS.value and edge.input_axes
        else None,
        acts_on_output=tuple(edge.output_axes)
        if edge.kind == enums.TransformKindChoices.MAP_AXIS.value and edge.output_axes
        else None,
        steps=edge.step_pairs,
        parts=_step_parts(edge, output_axes_rows),
    )
    return coords_logic.invert_step(step) if inverted else step


def _step_parts(
    edge: "models.Transformation", output_axes_rows: list
) -> tuple["coords_logic.StepPart", ...]:
    """An edge's parts as the step reads them, each FIELD part's values' unit already turned into a factor.

    A FIELD part's array is its stored pk -- or, for a self field, the edge's own input -- read
    without a query: the id is on the row.
    """
    units = {row.name: row.unit for row in output_axes_rows}
    parts = []
    for part in edge.parts or []:
        params = part.get("params") or {}
        field = None
        if part.get("kind") == enums.PartKind.FIELD.value:
            produced = tuple(part.get("output_axes") or ())
            factor = coords_logic.unit_factor(
                params.get("unit"), units.get(produced[0]) if produced else None
            )
            field = coords_logic.StepField(
                input_axes=tuple(part.get("input_axes") or ()),
                output_axes=produced,
                field=edge.input_id
                if part.get("field") == "self"
                else int(part["field"]),
                factor=1.0 if factor is None else factor,
                vector=params.get("values") in _VALUE_AXIS_TYPES,
                displacement=params.get("values")
                == enums.AxisTypeChoices.DISPLACEMENT.value,
            )
        parts.append(
            coords_logic.StepPart(
                kind=str(part.get("kind")),
                input_axes=tuple(part.get("input_axes") or ()),
                output_axes=tuple(part.get("output_axes") or ()),
                params=params,
                field=field,
            )
        )
    return tuple(parts)


@dataclasses.dataclass(frozen=True)
class CondensedPlacement:
    """A whole placement path composed into one affine map, and the axes it is written over.

    ``matrix`` is M x (N+1), rows outermost, the layout an ``AFFINE`` edge's ``affine``
    already uses: columns in ``input_axes`` order, the last column the translation.
    ``output_axes`` names the rows, and names **only the destination axes the path actually
    constrains** -- an axis it says nothing about has no row, never a zero one. ``total`` is
    whether that covers the destination's axes.
    """

    matrix: list[list[float]]
    input_axes: list[str]
    output_axes: list[str]
    total: bool
    #: The destination axes given by a field rather than by a row of `matrix`, keyed by axis.
    fields: dict[str, "coords_logic.FieldForm"] = dataclasses.field(
        default_factory=dict
    )


def condense_path(
    steps: list[tuple["models.Transformation", bool]],
    *,
    source_axes: list[str],
    destination_axes: list[str],
) -> CondensedPlacement:
    """Compose a placement path into one affine map and its field terms, or raise saying which edge stopped it.

    The server does not *store* a composed placement and this does not change that: the same
    data under two registrations still has two answers, and this is only ever called with a
    path that already has one destination (a layer's, which belongs to one scene). What it
    removes is every client reimplementing the arithmetic this module already owns -- and
    getting it wrong in the same two places, by zero-filling the axes a BY_DIMENSION says
    nothing about, and by being unable to invert a step at all.

    Composed with :func:`~core.logic.coords.compose_forms`, not `compose`: `to_matrix` raises
    for a BY_DIMENSION, which is the shape of every ordinary registration, so a fixed-rank
    composition would fail on the common case. The axis-keyed form has no such gap and is
    what makes a partial answer expressible at all.

    Each step is built separately so a failure can name the edge that caused it. Left to the
    bare `NonAffineTransformError`, the message would be about a matrix; a client wants to
    know which registration to go and fix.

    The two endpoints arrive as **axis name lists, not systems**, and deliberately: reading
    `system.axes.all()` here would be one query per call, which is one query per layer, which
    is exactly the shape `test_scene_placements_are_flat_in_layer_count` forbids. The caller
    is the one that knows how to get them without paying that -- `SceneGraph` prefetches the
    layers' source systems and memoizes the world's, because the world is one object for the
    whole scene.
    """
    axed: list[coords_logic.AxedStep] = []
    for edge, inverted in steps:
        if is_dereference(edge):
            # A key is no placement: it says which object a pixel belongs to, not where it is.
            raise coords_logic.NonAffineTransformError(
                f"This placement does not compose: transformation {edge.pk} ({edge.kind}) is a key from pixels to the rows of a table, which places nothing"
            )
        try:
            step = _edge_step(edge, inverted=inverted)
            # Asked here, and thrown away, purely so the failure carries an edge id: a step
            # with no closed form (an UNMAPPABLE, a FIELD inside a SEQUENCE) raises from inside
            # `compose_forms`, which sees a list of steps and no rows, and the resulting
            # message is about a matrix when what a client needs is which registration to go
            # and fix. Recomposed below rather than threaded through -- these are matrices of
            # rank four at most, and one honest error is worth more than one saved multiply.
            coords_logic.step_forms(step)
        except coords_logic.NonAffineTransformError as error:
            raise coords_logic.NonAffineTransformError(
                f"This placement does not condense into one affine map: transformation {edge.pk} ({edge.kind}{', walked backwards' if inverted else ''}) {error}"
            ) from error
        axed.append(step)

    forms, fields = coords_logic.compose_placement(axed, source_axes)
    matrix, rows = coords_logic.forms_to_matrix(forms, destination_axes)
    fields = {axis: fields[axis] for axis in destination_axes if axis in fields}
    return CondensedPlacement(
        matrix=matrix,
        input_axes=source_axes,
        output_axes=rows,
        total=len(rows) + len(fields) == len(destination_axes),
        fields=fields,
    )


def dataset_behind(system: "models.CoordinateSystem") -> "models.ArrayDataset | None":
    """The dataset whose pixels this space shows, following one edge back if nothing lives here.

    A physical space has **no residents** (RFC-9): it is a frame, and the edge from the
    dataset's own grid is the only thing relating the two. So "which dataset is this a view
    of" cannot be answered by looking at the space alone -- it is the inverse of
    :func:`physical_neighbours`, one hop upstream.

    Residents first, so a dataset's own grid answers immediately and without a query on the
    edge table. Only a frame nothing lives in pays for the hop.
    """
    resident = system_dataset(system)
    if resident is not None:
        return resident

    incoming = (
        models.Transformation.objects.filter(output=system)
        .exclude(kind=enums.TransformKindChoices.UNMAPPABLE.value)
        .select_related("input")
        .order_by("pk")
    )
    for edge in incoming:
        if (dataset := system_dataset(edge.input)) is not None:
            return dataset
    return None


def physical_neighbours(
    system: "models.CoordinateSystem",
) -> list["models.CoordinateSystem"]:
    """The spaces one edge out of this one whose axes carry units: its physical frames.

    What replaced `dataset.calibrations` (RFC-9). A physical space is not a thing a dataset
    owns -- it is an ordinary space with an edge into it -- so "does this dataset have a
    physical interpretation, and in what space" is a question about the graph, answered by
    looking one hop out and asking whether the axes over there carry units.

    Ordered by edge pk, so a caller that must pick one picks the first authored, and a caller
    that finds several knows the choice is real rather than arbitrary.
    """
    edges = (
        models.Transformation.objects.filter(input=system)
        .exclude(kind=enums.TransformKindChoices.UNMAPPABLE.value)
        .select_related("output")
        .prefetch_related("output__axes")
        .order_by("pk")
    )
    found: list[models.CoordinateSystem] = []
    for edge in edges:
        target = edge.output
        if target is None or target.pk == system.pk:
            continue
        axes = list(target.axes.all())
        if axes and all(axis.unit for axis in axes):
            found.append(target)
    return found


@dataclasses.dataclass(frozen=True)
class AxisVoxelSize:
    """How far one step along a lens axis reaches in a physical space."""

    axis: str  # the lens axis
    size: float
    unit: str
    type: str  # the physical axis' AxisTypeChoices value
    physical_axis: str


@dataclasses.dataclass
class Calibration:
    """One physical space a lens reaches, by its best route there, and the voxel size that route gives."""

    system: "models.CoordinateSystem"
    route: list["models.Transformation"]
    validity: str  # the weakest on the route
    sizes: list[AxisVoxelSize]
    #: Why this route cannot be a calibration, or None when it can.
    problem: str | None
    canonical: bool = False

    @property
    def hops(self) -> int:
        return len(self.route)


def lens_calibrations(lens: "models.ArrayLens") -> list[Calibration]:
    """Every physical space a lens reaches with the edges, best first; the first sane one is canonical.

    **Derived, nothing stored.** The edges are the one source of truth and their `validity`
    is the priority: a converter reading a `.lif` writes its pixel size INFERRED, a person who
    calibrates afterwards writes MANUAL and outranks it, a checked calibration is VALIDATED and
    outranks both. So there is no "calibration space" pointer to keep in step with the edges.

    The walk goes forward from the lens' own space (its crop edge, the dataset's grid, any
    registered pixel space after it) and stops at the **first** spaces whose axes all carry
    units: that is where a voxel's size is defined, and nothing is walked past it. Each such
    space is reached by its best route under the ranking every placement uses
    (:func:`_bfs_tree`: the weakest validity on the route, highest first, then fewest hops),
    composed by :func:`condense_path`. The spaces are then ordered by that same key, ties by
    the route's edge pks (the oldest first), so a scene placement and a voxel size never rank
    the same routes differently.

    A route that relates a SPACE axis to an axis of another kind, or measures one in arbitrary
    units, carries a ``problem`` and is never canonical (:func:`_route_problem`).
    """
    # A whole lens is minted in its dataset's grid; the fallback only guards an older row.
    source = lens.coordinate_system or lens.dataset.intrinsic_coordinate_system
    if source is None:
        return []
    return system_calibrations(source)


def system_calibrations(source: "models.CoordinateSystem") -> list[Calibration]:
    """Every physical space ``source`` reaches with the edges, best first, ranked as :func:`lens_calibrations` ranks them.

    The voxel size of a space rather than of a lens: what one pixel of a grid measures, for a
    space read on its own (a coordinate system's page) rather than through a dataset. A space
    whose axes all carry units is itself physical, reaches nothing and answers empty.
    """
    source_axes = list(source.axes.all())
    names = [axis.name for axis in source_axes]
    adjacency, physical = _calibration_adjacency(source)
    if not physical:
        return []
    parents = _bfs_tree(adjacency, source.pk)
    found: list[Calibration] = []
    for pk, system in physical.items():
        if pk not in parents:
            continue
        steps = _steps_from_parents(parents, source.pk, pk)
        route = [edge for edge, _ in steps]
        validity = weakest_validity(edge.validity for edge in route)
        axes = list(system.axes.all())
        try:
            condensed = condense_path(
                steps, source_axes=names, destination_axes=[axis.name for axis in axes]
            )
        except coords_logic.NonAffineTransformError as error:
            found.append(
                Calibration(
                    system, route, validity, [], f"the route does not compose: {error}"
                )
            )
            continue
        found.append(
            Calibration(
                system,
                route,
                validity,
                _axis_voxel_sizes(condensed, names, axes),
                _route_problem(condensed, source_axes, axes),
            )
        )
    found.sort(
        key=lambda calibration: (
            -_VALIDITY_RANK.get(calibration.validity, 0),
            calibration.hops,
            [edge.pk for edge in calibration.route],
        )
    )
    for calibration in found:
        if calibration.problem is None:
            calibration.canonical = True
            break
    return found


def _calibration_adjacency(
    source: "models.CoordinateSystem",
) -> tuple[
    dict[int, list[tuple["models.Transformation", bool, int]]],
    dict[int, "models.CoordinateSystem"],
]:
    """The forward edges out of `source`, up to and into the first spaces whose axes all carry units.

    The gates are the composing walks' (:func:`~core.logic.space_graph._meeting_spaces`):
    unscoped, traversable, closed-form, and no key. One query per hop. Every admitted edge is
    in the adjacency, also one into a space already seen, so rival routes are there for the
    search to rank; a physical space is never expanded.
    """
    adjacency: dict[int, list[tuple[models.Transformation, bool, int]]] = {}
    physical: dict[int, models.CoordinateSystem] = {}
    seen = {source.pk}
    frontier = [source.pk]
    while frontier:
        edges = (
            models.Transformation.objects.filter(
                input_id__in=frontier,
                output__isnull=False,
                organization_id=source.organization_id,
            )
            .select_related("input", "output")
            .prefetch_related("input__axes", "output__axes")
            .order_by("pk")
        )
        frontier = []
        for edge in edges:
            if edge.output_id == edge.input_id:
                continue
            if (
                not selector_admits(edge, None)
                or not is_traversable(edge)
                or not is_condensable(edge)
                or is_dereference(edge)
            ):
                continue
            adjacency.setdefault(edge.input_id, []).append(
                (edge, False, edge.output_id)
            )
            if edge.output_id in seen:
                continue
            seen.add(edge.output_id)
            axes = list(edge.output.axes.all())
            if axes and all(axis.unit for axis in axes):
                physical[edge.output_id] = edge.output
            else:
                frontier.append(edge.output_id)
    return adjacency, physical


def _axis_kind(axis: "models.Axis") -> str:
    return axis.type.value if hasattr(axis.type, "value") else str(axis.type)


def _mixed_kinds(
    rows: "Iterable[tuple[models.Axis, Sequence[float]]]",
    inputs: "Sequence[models.Axis]",
) -> tuple["models.Axis", "models.Axis"] | None:
    """The first (input, output) pair a map relates although one is SPACE and the other is not."""
    space = enums.AxisTypeChoices.SPACE.value
    for target, coefficients in rows:
        for source, coefficient in zip(inputs, coefficients, strict=False):
            if coefficient != 0.0 and (_axis_kind(source) == space) != (
                _axis_kind(target) == space
            ):
                return source, target
    return None


def _route_problem(
    condensed: "CondensedPlacement",
    source_axes: list["models.Axis"],
    physical: list["models.Axis"],
) -> str | None:
    """Why a composed route cannot be a calibration, or None.

    A calibration says how far a step along each SPACE axis reaches in length units. So a
    route that lets a SPACE axis feed a TIME or CHANNEL axis (or the reverse) is not one, and
    neither is one that measures a SPACE axis in ``a.u.``. An axis the route says nothing
    about is allowed: a (y, x) calibration of a z-stack is partial, not wrong.
    """
    by_name = {axis.name: axis for axis in physical}
    rows = [
        (by_name[name], row[: len(source_axes)])
        for row, name in zip(condensed.matrix, condensed.output_axes, strict=False)
        if name in by_name
    ]
    mixed = _mixed_kinds(rows, source_axes)
    if mixed is not None:
        source, target = mixed
        return f"it relates '{source.name}' ({_axis_kind(source)}) to '{target.name}' ({_axis_kind(target)})"
    space = enums.AxisTypeChoices.SPACE.value
    for target, coefficients in rows:
        if (
            _axis_kind(target) == space
            and any(coefficients)
            and kanne_scalars.is_arbitrary_unit(target.unit)
        ):
            return f"it measures space on '{target.name}' in arbitrary units ({target.unit})"
    return None


def assert_calibration_edge(edge: "models.Transformation") -> None:
    """Refuse an edge into a physical space that relates a SPACE axis to an axis of another kind.

    The per-edge half of :func:`_route_problem`, checked where an edge is written or refined
    (`build_registration_edge`, `updateTransformation`): a calibration route can only be as
    sane as its last edge, and that edge is cheap to check alone. Rival edges stay allowed
    (RFC-9); a nonsensical one does not. Works on an unsaved edge.
    """
    if edge.output is None or edge.input is None:
        return
    output_axes = list(edge.output.axes.all())
    if not output_axes or not all(axis.unit for axis in output_axes):
        return
    if not is_condensable(edge) or is_dereference(edge):
        return
    try:
        step = _edge_step(edge)
        forms = coords_logic.step_forms(step)
    except coords_logic.NonAffineTransformError:
        return
    by_name = {axis.name: axis for axis in output_axes}
    input_axes = list(edge.input.axes.all())
    mixed = _mixed_kinds(
        (
            (by_name[name], form.coefficients)
            for name, form in forms.items()
            if name in by_name
        ),
        input_axes,
    )
    if mixed is not None:
        source, target = mixed
        raise ValueError(
            f"This transformation maps '{source.name}' ({_axis_kind(source)}) of '{edge.input.name}' onto '{target.name}' ({_axis_kind(target)}) of the "
            f"physical space '{edge.output.name}'. A calibration relates SPACE axes to SPACE axes only, and other kinds to their own; map each axis onto its counterpart."
        )


def _axis_voxel_sizes(
    condensed: "CondensedPlacement", lens_axes: list[str], physical: list["models.Axis"]
) -> list[AxisVoxelSize]:
    by_name = {axis.name: axis for axis in physical}
    sizes: list[AxisVoxelSize] = []
    for column, name in enumerate(lens_axes):
        terms = []
        for row, output in zip(condensed.matrix, condensed.output_axes, strict=False):
            axis = by_name.get(output)
            if (
                row[column] == 0.0
                or axis is None
                or not axis.unit
                or kanne_scalars.is_arbitrary_unit(axis.unit)
            ):
                continue
            terms.append((abs(row[column]), axis))
        if not terms:
            continue
        base = terms[0][1].unit
        factors = [coords_logic.unit_factor(axis.unit, base) for _, axis in terms]
        if any(factor is None for factor in factors):
            continue
        converted = [
            (magnitude * factor, axis)
            for (magnitude, axis), factor in zip(terms, factors, strict=True)
        ]
        _, dominant = max(converted, key=lambda term: term[0])
        to_dominant = coords_logic.unit_factor(base, dominant.unit) or 1.0
        size = math.sqrt(sum(value * value for value, _ in converted)) * to_dominant
        axis_type = (
            dominant.type.value
            if hasattr(dominant.type, "value")
            else str(dominant.type)
        )
        sizes.append(
            AxisVoxelSize(
                axis=name,
                size=size,
                unit=dominant.unit,
                type=axis_type,
                physical_axis=dominant.name,
            )
        )
    return sizes


def transform_version(system: "models.CoordinateSystem") -> int:
    """How many times the chain between a system and its intrinsic space has been written.

    Recorded on an ROI as provenance -- what the geometry was authored against. It
    is never used to resolve a coordinate; it only tells you whether the chain has
    moved under the ROI since. Only equality is meaningful: two readings agreeing means
    nothing on the chain was written between them. The number itself counts nothing a
    client should interpret.

    **Read from the history, not from a counter.** Every edge carries `provenance`, so a
    save already writes a history row; a `version` column beside it was a second record of
    the same fact that every writer had to remember to keep, and only `updateTransformation`
    did. Counting the rows cannot be forgotten, and it cannot disagree with the audit trail
    the same edge publishes as `provenanceEntries`.

    **A rename counts.** Any save writes a history row, so renaming an edge now reads as
    the chain having moved. That is the safe direction to be wrong in: a spurious "stale"
    costs a bounding-box recompute, while a missed one leaves a shape silently sitting
    where the registration no longer puts it.

    The edges of :func:`walk_towards_intrinsic` and no others, because the number has to
    describe the chain the box was actually pushed along: counting an edge the box never
    crossed reports drift in a map that had no part in the numbers, and missing one hides
    the drift that did move them. Zero for a system whose walk crosses nothing, which is not
    an error -- there is nothing denominated in its pixels to go stale.

    One query for the whole chain rather than one per edge: summing each edge's row count is
    the same number as counting the rows of all of them at once.
    """
    edge_ids = [edge.pk for edge in walk_towards_intrinsic(system)[0]]
    if not edge_ids:
        return 0
    # Through the reverse relation `provenance` installs rather than through the descriptor
    # itself: `Transformation.provenance` is a HistoricalRecords on the class and a manager on
    # an instance, so reading `.model` off the class is a runtime-only truth. The relation is
    # an ordinary field either way, and it is the same one `provenanceEntries` reads.
    historical = models.Transformation._meta.get_field(
        "provenance_entries"
    ).related_model
    return historical.objects.filter(id__in=edge_ids).count()


def intrinsic_chain(system: "models.CoordinateSystem") -> list:
    """The resolved edge chain from a system down to intrinsic space, or [] when none exists.

    Resolving the chain is the per-*system* half of a bbox computation; a bulk write
    of many shapes into one system resolves it once and applies it per shape.

    A unit-carrying system (a physical space, a world) has no path down to a pixel space --
    those edges point away from intrinsic -- and answers []. A box is still meaningful in
    the system's own coordinates, which is what :func:`intrinsic_frame` then names.
    """
    return path_to_intrinsic(system)


def bbox_along_chain(chain: list, vectors: list[list[float]]) -> dict | None:
    """The bounding box of one shape's geometry, pushed along an already-resolved chain.

    Pushes **every corner** of the box, not just the two extremes. An
    affine-transformed AABB is not an AABB: under any rotation or shear, taking
    only min and max through the matrix yields a box that is strictly too small, so
    geometry that really is inside it tests as outside.
    """
    if not vectors:
        return None
    low, high = coords_logic.vectors_bbox(vectors)
    return coords_logic.transformed_bbox(low, high, chain)


def compute_intrinsic_bbox(
    system: "models.CoordinateSystem", vectors: list[list[float]]
) -> dict | None:
    """The bounding box of a shape's geometry, pushed into the nearest intrinsic space."""
    return bbox_along_chain(intrinsic_chain(system), vectors)


def layer_source_system(layer: "models.Layer") -> "models.CoordinateSystem":
    """The coordinate system a layer's data is expressed in: its lens' system.

    Every layer draws through a lens, whatever its kind, and every lens has a system -- its
    own crop space for a sliced array lens, its container's otherwise -- so the one question
    has one answer for all of them, read off the lens.
    """
    return layer.lens.coordinate_system


def system_dataset(system: "models.CoordinateSystem") -> "models.ArrayDataset | None":
    """The dataset a coordinate system belongs to, whichever owner it hangs off.

    A collection or table dataset's system belongs to no dataset *directly* -- a mesh
    collection, a feature table and a table dataset own their spaces -- so the dataset is
    the one its derivation edge lands in. That indirection is the price of owning the
    system, and it is what keeps a mesh or point layer bucketed with the dataset its data
    was extracted from, which is what lets the placement search find its way to world.

    Following the derivation edge regardless of kind is deliberate: for a measurement table
    the edge is UNMAPPABLE, so this still answers "that image", and the *walk* is what
    refuses to cross it. Bucketing is the scope of a search, not a claim about geometry;
    keeping the edge inside the scope is what lets the gate be the thing that says no.
    """
    dataset = next(iter(system.datasets.all()[:1]), None)
    if dataset is not None:
        return dataset
    lens = (
        models.ArrayLens.objects.filter(coordinate_system=system)
        .select_related("dataset")
        .first()
    )
    if lens is not None:
        return lens.dataset
    array = next(iter(system.data_arrays.all()[:1]), None)
    if array is not None:
        return array.dataset
    if collection_in(system) is not None:
        return collection_source_dataset(system)
    return None


def collection_derivation_edge(
    system: "models.CoordinateSystem",
) -> "models.Transformation | None":
    """The edge relating a collection's own system to the data it was derived from.

    Optional by design: a mesh in some absolute space, belonging to no dataset, has none,
    and that is a freestanding collection rather than an error.

    The earliest *derivation* edge by pk, not simply the earliest edge. It used to be the
    latter, which was both kind-blind and order-blind: a freestanding collection later
    registered into a world with ``createTransformation`` reported that **registration** as
    its ``derivedFrom``, under a description promising the edge back into the data it was
    computed from. Same predicate as :func:`derivation_edges`, so the two cannot disagree
    about what a derivation is.
    """
    return next(iter(collection_derivation_edges(system)), None)


def collection_derivation_edges(
    system: "models.CoordinateSystem",
) -> list["models.Transformation"]:
    """Every edge relating a collection's own system to data it was computed from, in order.

    A list, because a collection may name several sources exactly as a fused dataset does --
    the first by pk is the primary parent, which is the one that places it, and the rest are
    recorded facts that ``derivedFrom`` reports and no placement walk crosses.

    Screened by :func:`is_derivation_edge`, so a registration into a world -- which also
    leaves this system -- is not reported as something the collection came from.
    """
    candidates = list(
        models.Transformation.objects.filter(input=system)
        .select_related("output")
        .order_by("pk")
    )
    if not candidates:
        return []

    keys = container_map(
        {edge.output_id for edge in candidates if edge.output_id} | {system.pk}
    )
    own = keys.get(system.pk)
    return [
        edge
        for edge in candidates
        if is_derivation_edge(edge, of_container=own, keys=keys)
    ]


def collection_source_dataset(
    system: "models.CoordinateSystem",
) -> "models.ArrayDataset | None":
    """The dataset a collection's system was derived from, or None if it is freestanding."""
    edge = collection_derivation_edge(system)
    if edge is None:
        return None
    return system_dataset(edge.output)


def _bfs_tree(
    adjacency: dict[int, list[tuple["models.Transformation", bool, int]]],
    source_pk: int,
    *,
    max_depth: int | None = None,
    target_pk: int | None = None,
) -> dict[int, tuple[int, "models.Transformation", bool] | None]:
    """The best-path parents map from a source: node -> (previous node, edge, inverted).

    **Best, not shortest.** This was an unweighted BFS -- fewest hops, ties broken by edge pk --
    and `validity` was not consulted by the search at all, only reported afterwards by
    `weakest_validity` as the weakest link on whatever path the walk happened to find. The
    consequence was the sharpest bug in the coordinate model: a one-hop UNKNOWN registration beat
    a two-hop chain of VALIDATED ones, and the layer then *reported* UNKNOWN. The system picked
    the worse answer and told you it was bad. Rival edges were deliberately permitted at write
    (see `build_registration_edge`) on the stated grounds that a best-path rule would rank them,
    and that rule was never written -- `docs/rfc9-residence.md` listed it under "Not done".

    **A widest path, not a shortest one.** How known a path is, is the *weakest* edge on it, so
    the quantity to optimise is a bottleneck rather than a sum, and the search maximises the
    minimum `_VALIDITY_RANK` along the path before it minimises hops. That key is monotone along
    any path -- a bottleneck only falls, a hop count only rises -- which is exactly the condition
    that makes greedy expansion correct, so this is a Dijkstra in shape even though its cost does
    not add.

    **Invariance is deliberately not in the cost.** `_INVARIANCE_RANK` sits right beside
    `_VALIDITY_RANK` and it is tempting to fold in, but the two answer different questions: how
    *known* a map is, versus what it *preserves*. A path through an AFFINE is not less
    trustworthy than one through an ISOMETRY, merely less constrained, and ranking by it would
    quietly prefer a rigid guess to a measured shear. It stays a reported property.

    Ties beyond that resolve on ``(edge pk, node pk)``, so the answer is stable across processes
    rather than dependent on dict iteration order. Stops early when the optional target is
    reached, or when the optional depth cap is hit.
    """
    best = enums.PlacementValidityChoices.VALIDATED.value
    source_key = (-_VALIDITY_RANK.get(best, 0), 0)

    parents: dict[int, tuple[int, models.Transformation, bool] | None] = {
        source_pk: None
    }
    #: node -> (-bottleneck validity rank, hops) of the best path found to it so far.
    keys: dict[int, tuple[int, int]] = {source_pk: source_key}

    # (-bottleneck, hops, edge pk, node pk) -- the last two are pure tiebreak, so that two runs
    # over the same graph return the same path.
    heap: list[tuple[int, int, int, int]] = [(*source_key, 0, source_pk)]
    settled: set[int] = set()

    while heap:
        neg_bottleneck, hops, _, node = heapq.heappop(heap)
        if node in settled:
            continue
        settled.add(node)
        if target_pk is not None and node == target_pk:
            break
        if max_depth is not None and hops >= max_depth:
            continue

        for edge, inverted, neighbor in sorted(
            adjacency.get(node, []), key=lambda step: step[0].pk
        ):
            if neighbor in settled:
                continue
            # The bottleneck of the extended path: this edge's validity, or the path's, whichever
            # is weaker. `.get(..., 0)` reads an unknown label as the weakest, which is the safe
            # direction -- an unrecognised validity must not win a path.
            rank = min(-neg_bottleneck, _VALIDITY_RANK.get(edge.validity, 0))
            candidate = (-rank, hops + 1)
            if neighbor in keys and keys[neighbor] <= candidate:
                continue
            keys[neighbor] = candidate
            parents[neighbor] = (node, edge, inverted)
            heapq.heappush(heap, (*candidate, edge.pk, neighbor))

    return parents


def _steps_from_parents(
    parents: dict[int, tuple[int, "models.Transformation", bool] | None],
    source_pk: int,
    node: int,
) -> list[tuple["models.Transformation", bool]]:
    """Read the (edge, inverted) steps source -> node back out of a BFS parents map."""
    steps: list[tuple[models.Transformation, bool]] = []
    while node != source_pk:
        previous, edge, inverted = parents[node]
        steps.append((edge, inverted))
        node = previous
    return list(reversed(steps))


def _bfs_path(
    adjacency: dict[int, list[tuple["models.Transformation", bool, int]]],
    source_pk: int,
    target_pk: int,
) -> list[tuple["models.Transformation", bool]] | None:
    """The best path of (edge, inverted) steps from source to target, or None.

    *Best*, not shortest: :func:`_bfs_tree` maximises the weakest validity on the path and only
    then minimises hops. The name predates that rule.
    """
    if source_pk == target_pk:
        return []

    parents = _bfs_tree(adjacency, source_pk, target_pk=target_pk)
    if target_pk not in parents:
        return None
    return _steps_from_parents(parents, source_pk, target_pk)


# The placement questions -- where a layer sits in its scene, where each pyramid level sits,
# which systems a space reaches -- are searches over an edge universe built and searched by
# :class:`core.logic.scene_graph.SceneGraph` (per scene) and
# :class:`core.logic.space_graph.SpaceGraph` (per space). There are deliberately no
# module-level shims delegating to them from here: a shim constructs the graph directly and
# so bypasses the per-request memo those classes exist for, which is the per-layer rebuild
# `test_scene_placements_are_flat_in_layer_count` forbids. Reach a graph through its
# `for_request`.
