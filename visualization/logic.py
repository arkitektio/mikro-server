"""Which composition shows a space, and the bootstrap that makes it.

Nothing here decides what a scene, a chart or a grid *is*. The choice is read off the rules
that already gate them -- ``chart_axis``, ``grid_axes`` and the navigable-axes check of
``create_scene`` -- so a space is charted exactly when ``createChart`` would take it, gridded
exactly when ``createGrid`` would, and staged as a scene exactly when ``createScene`` would.
"""

from dataclasses import dataclass
from typing import Literal

from django.db import transaction

from chart import enums as chart_enums
from chart import models as chart_models
from chart.logic import chart as chart_logic
from core import enums as core_enums
from core import models
from core.creation import CreationContext
from core.inputs.coords import ScenePolicyInputModel
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import coords as coords_logic
from core.logic import graph as graph_logic
from core.logic import scene as scene_logic
from grid import enums as grid_enums
from grid import models as grid_models
from grid.logic import grid as grid_logic

Kind = Literal["CHART", "GRID", "SCENE"]


def kind_for(system: models.CoordinateSystem) -> Kind:
    """The composition that shows this space, or the refusal when neither can.

    A chart when the space is one a chart can be laid along: exactly one axis, metric, with a
    unit. That includes the one-axis space a scene would also accept -- a single line is an
    axis to read values off before it is a place to stand in. A grid when the space is two
    enumerating axes: members against members, genes against cells. Otherwise a scene, when
    there is a time or space axis to navigate. (One enumerating axis is a grid's too, a single
    column; it is not chosen here, because a table of enumerated objects is shown as a VALUES
    chart of its measurements first.)
    """
    try:
        chart_logic.chart_axis(system)
    except ValueError as not_a_chart:
        axes = list(system.axes.all())
        if len(axes) == 2 and all(
            axis.type in grid_logic.ENUMERATING_AXIS_TYPES for axis in axes
        ):
            return "GRID"
        if system.axes.filter(
            type__in=coordinate_system_logic.NAVIGABLE_TYPES
        ).exists():
            return "SCENE"
        raise ValueError(
            f"Coordinate system '{system.name}' can be shown as neither a chart, a grid nor a scene. {not_a_chart} "
            "It is not two enumerating axes a grid lays out, and it has no navigable (time/space) axes, so nothing could be placed in a scene over it."
        ) from not_a_chart
    return "CHART"


def auto_visualize(
    system: models.CoordinateSystem, *, name: str | None, ctx: CreationContext
) -> "models.Scene | chart_models.Chart | grid_models.Grid":
    """A scene or a chart over an existing space, drawn from what already resides in it.

    Each bootstrap keeps its own defaults and its own reading of what resides in a space. The
    one policy set here is that a scene skips a source its world does not place affinely:
    nobody named that source, so refusing the whole build over it would be answering a
    question that was not asked.
    """
    shown_as = kind_for(system)
    if shown_as == "CHART":
        return chart_logic.bootstrap_chart_from_system(
            system, name=name, policy=chart_logic.Policy(), ctx=ctx
        )
    if shown_as == "GRID":
        return grid_logic.bootstrap_grid_from_system(
            system, name=name, policy=grid_logic.Policy(), ctx=ctx
        )
    return scene_logic.bootstrap_scene_from_system(
        system, ScenePolicyInputModel(skip_unplaceable=True), ctx, name=name
    )


#: The chart layer a lens of each kind is drawn as. A kind that is not here has none.
_CHART_LAYER_KIND: dict[type, str] = {
    models.ArrayLens: chart_enums.ChartLayerKindChoices.TRACE.value,
    models.TableLens: chart_enums.ChartLayerKindChoices.SERIES.value,
    models.AnnotationLens: chart_enums.ChartLayerKindChoices.ANNOTATION.value,
}


def _measured_columns(lens: models.TableLens) -> list[str]:
    """A table lens' numeric attribute columns: what a chart of its values draws."""
    return [
        column.name
        for column in lens.table_dataset.columns.all()
        if column.role == core_enums.ColumnRoleChoices.ATTRIBUTE.value
        and chart_logic.is_numeric(column)
    ]


def _chart_of_values(
    lens: models.TableLens, *, name: str | None, ctx: CreationContext
) -> chart_models.Chart | None:
    """A chart of a table lens' values, over its table's space: a scatter of its first two numeric attribute columns, or a histogram of its only one. None when it has none."""
    table = lens.table_dataset
    measured = _measured_columns(lens)
    if not measured:
        return None
    label = table.name if not lens.name else f"{table.name} · {lens.name}"
    with transaction.atomic():
        chart = chart_logic.create_chart(
            name=name or label, world=table.coordinate_system, ctx=ctx
        )
        if len(measured) > 1:
            chart_logic.create_layer(
                chart,
                kind=chart_enums.ChartLayerKindChoices.POINTS.value,
                source=lens,
                x_column=measured[0],
                y_column=measured[1],
                name=lens.name or table.name,
            )
        else:
            chart_logic.create_layer(
                chart,
                kind=chart_enums.ChartLayerKindChoices.DISTRIBUTION.value,
                source=lens,
                value_column=measured[0],
                name=lens.name or table.name,
            )
    return chart


#: How many hops out of a lens' own space a world is looked for. Enough for a crop: its cut space,
#: the dataset's grid, and the physical space the grid is registered into.
REGISTRATION_DEPTH = 3


@dataclass(frozen=True)
class Option:
    """One space a lens could be shown in, and how: the kind, or why it cannot be."""

    world: models.CoordinateSystem
    kind: Kind | None
    reason: str | None
    #: The lens' own space, rather than one it is registered into.
    own: bool
    #: A chart of a table's values (its measurements against each other), not along an axis.
    values: bool = False


def _kind_or_reason(system: models.CoordinateSystem) -> tuple[Kind | None, str | None]:
    try:
        return kind_for(system), None
    except ValueError as refusal:
        return None, str(refusal)


def _registered_spaces(
    origin: models.CoordinateSystem,
) -> list[models.CoordinateSystem]:
    """The spaces ``origin`` is registered INTO, nearest first, then by edge.

    Only edges leaving a space: an edge INTO it is the space's own furniture (a pyramid
    level, a lens mapping up into its grid), never a place to show it in. The same direction
    the client reads a dataset's registrations off the coordinate graph.
    """
    seen = {origin.pk}
    frontier = [origin.pk]
    found: list[models.CoordinateSystem] = []
    for _ in range(REGISTRATION_DEPTH):
        edges = (
            models.Transformation.objects.filter(input_id__in=frontier)
            .exclude(output_id__in=seen)
            .select_related("output")
            .order_by("pk")
        )
        frontier = []
        for edge in edges:
            if edge.output_id in seen:
                continue
            seen.add(edge.output_id)
            frontier.append(edge.output_id)
            found.append(edge.output)
        if not frontier:
            break
    return found


def options_for_lens(lens: models.Lens) -> list[Option]:
    """Every space this lens could be shown in: its own first, then those it is registered into.

    A registered space is offered only when the lens reaches it affinely -- the line every
    layer is held to -- so a key edge to a table's rows is listed with the reason instead.
    """
    own = lens.coordinate_system
    unsceneable = _scene_refusal(lens)
    kind, reason = _kind_or_reason(own)
    values = False
    if kind is None and isinstance(lens, models.TableLens) and _measured_columns(lens):
        # A table whose rows have no place -- enumerated objects and their measurements -- is
        # still a table of values: a chart of them, in its own space.
        kind, reason, values = "CHART", None, True
    elif kind == "SCENE" and unsceneable:
        kind, reason = None, unsceneable
    options = [Option(world=own, kind=kind, reason=reason, own=True, values=values)]
    for space in _registered_spaces(own):
        kind, reason = _kind_or_reason(space)
        if kind == "SCENE" and unsceneable:
            kind, reason = None, unsceneable
        if kind is not None:
            try:
                graph_logic.assert_placeable_in(space, own)
            except ValueError as unplaced:
                kind, reason = None, str(unplaced)
        options.append(Option(world=space, kind=kind, reason=reason, own=False))
    return options


def _scene_refusal(lens: models.Lens) -> str | None:
    """Why a scene of this lens would be refused whatever its world, or None.

    The scene build draws an array on its x and y axes, so an array lens without two spatial
    axes of more than one pixel -- a spectrum, a trace -- is refused there however navigable
    the world. Asked here so an option is not offered that the build would refuse.
    """
    if not isinstance(lens, models.ArrayLens):
        return None
    dataset = lens.dataset
    if coords_logic.is_renderable(
        dataset.axis_specs, dataset.axis_names, lens.shape_list
    ):
        return None
    return (
        f"A scene draws an array on an x and a y axis of more than one pixel, and dataset '{dataset.name}' has no such pair "
        f"({', '.join(dataset.axis_names)}). It is a line or a single point, which a chart shows."
    )


def choose(options: list[Option]) -> Option | None:
    """The option ``autoVisualize`` takes for a lens when it is not told where.

    Its own space, when that can be shown. Except that a line is an axis to read values off
    before it is a place to stand in -- ``kind_for``'s own rule -- so a lens whose own space
    is one axis is charted wherever a chart is in reach: a spectrum in pixels, registered
    into nanometres, is a chart in nanometres, not a refusal and not a one-axis scene. When
    the own space cannot be shown at all, the nearest registered space that can.
    """
    own = options[0]
    if own.kind in ("CHART", "GRID"):
        return own
    shown = [option for option in options[1:] if option.kind is not None]
    if own.kind is None or own.world.axes.count() == 1:
        chart = next((option for option in shown if option.kind == "CHART"), None)
        if chart is not None:
            return chart
    if own.kind is not None:
        return own
    return shown[0] if shown else None


def _label(lens: models.Lens) -> str:
    container = lens.container
    return (
        getattr(container, "name", None)
        or getattr(container, "label", None)
        or f"{type(container).__name__} {container.pk}"
    )


def auto_visualize_lens(
    lens: models.Lens,
    *,
    name: str | None,
    ctx: CreationContext,
    world: models.CoordinateSystem | None = None,
) -> "models.Scene | chart_models.Chart | grid_models.Grid":
    """A scene or a chart of one lens: its selection, and nothing else of its container.

    The lens-first twin of :func:`auto_visualize`, for the reason ``bootstrap_scene_from_lens``
    gives: which lens a layer reads is not a fact of the space, so showing a crop's or a
    window's space draws its whole container again. The choice between the compositions is
    read off a space by the same rule. Without ``world`` the space is the one :func:`choose`
    takes among the lens' own and those it is registered into; with it, that space, refused in
    prose when nothing can be shown there. A scene is the one ``createSceneFromLens`` makes
    with its defaults; a chart is laid along the space with the lens as its one layer, and a
    lens no chart layer reads is refused in prose.
    """
    own = lens.coordinate_system
    if world is not None and world.pk != own.pk:
        kind, reason = _kind_or_reason(world)
        if kind == "SCENE":
            reason = _scene_refusal(lens)
            kind = None if reason else kind
        if kind is None:
            raise ValueError(reason)
        graph_logic.assert_placeable_in(world, own)
        option = Option(world=world, kind=kind, reason=None, own=False)
    else:
        options = options_for_lens(lens)
        option = options[0] if world is not None else choose(options)
        if option is None or option.kind is None:
            raise ValueError(options[0].reason)
        if option.values:
            # Its first two measurements against each other, or the distribution of its only one.
            chart = _chart_of_values(lens, name=name, ctx=ctx)  # type: ignore[arg-type]
            assert chart is not None, "an option of values has measured columns"
            return chart

    system = option.world
    label = _label(lens)
    default_name = f"{label} · {lens.name}" if lens.name else label
    if option.kind == "SCENE":
        # In its own space the scene keeps its default world (an array lens' dataset grid, so
        # a crop sits where it was cut from); elsewhere it is composed where it was named.
        return scene_logic.bootstrap_scene_from_lens(
            lens, ctx, name=name, world=None if option.own else system
        )
    if option.kind == "GRID":
        # Members against members: a sparse matrix or an array as a heatmap of its values, a
        # long-form table as cells coloured by its one numeric column.
        kind = (
            grid_enums.GridLayerKindChoices.CELLS.value
            if isinstance(lens, models.TableLens)
            else grid_enums.GridLayerKindChoices.HEATMAP.value
        )
        with transaction.atomic():
            grid = grid_logic.create_grid(
                name=name or default_name, world=system, ctx=ctx
            )
            grid_logic.create_layer(
                grid, kind=kind, source=lens, name=lens.name or label
            )
        return grid

    kind = next(
        (kind for model, kind in _CHART_LAYER_KIND.items() if isinstance(lens, model)),
        None,
    )
    if kind is None:
        raise ValueError(
            f"Lens {lens.pk} over {type(lens.container).__name__} {lens.container.pk} cannot be charted: no chart layer reads a {type(lens).__name__}."
        )
    with transaction.atomic():
        chart = chart_logic.create_chart(
            name=name or default_name, world=system, ctx=ctx
        )
        chart_logic.create_layer(chart, kind=kind, source=lens, name=lens.name or label)
    return chart
