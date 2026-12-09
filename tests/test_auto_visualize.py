"""autoVisualize: a space is shown as whichever composition its axes call for.

A scene and a chart are both visualizations of a space. These tests pin the choice between
them -- one metric, unit-carrying axis is a chart, any other navigable space is a scene, and
a space that is neither is refused -- and that the two are read through one interface, and
listed together by the space they are laid out over.
"""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext, UniversalRequest
from strawberry.http.temporal_response import TemporalResponse
from strawberry.types import ExecutionResult

from chart import models as chart_models
from core import enums, models
from mikro_server.schema import schema
from tests import seed

AUTO = """
mutation Auto($input: AutoVisualizeInput!) {
  autoVisualize(input: $input) {
    __typename
    id
    name
    descriptors
    worldCoordinateSystem { id }
    ... on Chart { axis { name } layers { __typename name ... on SeriesChartLayer { lens { id } } } }
    ... on Scene { layers { __typename ... on IntensityLayer { lens { id shape } } ... on PointLayer { lens { id } } } }
  }
}
"""

CREATE_SYSTEM = "mutation M($input: CreateCoordinateSystemInput!) { createCoordinateSystem(input: $input) { id } }"
REGISTER = "mutation R($input: CreateTransformationInput!) { createTransformation(input: $input) { id } }"
CREATE_SCENE = (
    "mutation S($input: CreateSceneInput!) { createScene(input: $input) { id } }"
)

VISUALIZATIONS = """
query Space($id: ID!) {
  coordinateSystem(id: $id) { visualizations { __typename id name worldCoordinateSystem { id } } }
}
"""

AS_VISUALIZATION = """
query Both($scene: ID!, $chart: ID!) {
  scene(id: $scene) { ...Shown }
  chart(id: $chart) { ...Shown }
}
fragment Shown on Visualization { __typename id name descriptors worldCoordinateSystem { id } }
"""

_MICROMETRES = {"name": "d", "type": "SPACE", "unit": "micrometer"}


def _fresh(ctx: HttpContext) -> HttpContext:
    """A new request for the same identity: the graph memos live on the context."""
    request = UniversalRequest(
        _extensions={"token": "test"},
        _client=ctx.request._client,
        _user=ctx.request._user,
        _organization=ctx.request._organization,
    )
    request.set_membership(ctx.request._membership)  # type: ignore[arg-type]
    return HttpContext(
        request=request, response=TemporalResponse(), headers=ctx.headers, type="http"
    )


async def _run(
    ctx: HttpContext, document: str, input: dict | None = None, **variables: object
) -> ExecutionResult:
    if input is not None:
        variables["input"] = input
    return await schema.execute(
        document, context_value=_fresh(ctx), variable_values=variables or None
    )


async def _ok(
    ctx: HttpContext, document: str, input: dict | None = None, **variables: object
) -> dict:
    result = await _run(ctx, document, input, **variables)
    assert not result.errors, result.errors
    return result.data


async def _space(ctx: HttpContext, name: str, axes: list[dict]) -> str:
    return (await _ok(ctx, CREATE_SYSTEM, {"name": name, "axes": axes}))[
        "createCoordinateSystem"
    ]["id"]


async def _auto(ctx: HttpContext, system: object, name: str | None = None) -> dict:
    return (await _ok(ctx, AUTO, {"coordinateSystem": str(system), "name": name}))[
        "autoVisualize"
    ]


async def _compositions() -> tuple[int, int]:
    return await sync_to_async(models.Scene.objects.count)(), await sync_to_async(
        chart_models.Chart.objects.count
    )()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_space_with_one_metric_axis_is_charted_from_what_is_laid_along_it(
    authenticated_context: HttpContext,
) -> None:
    """One micrometre axis and a profile registered onto it: a chart, with the profile as its trace."""
    ctx = authenticated_context
    world = await _space(ctx, "distance", [_MICROMETRES])
    profile = await seed.create_array_dataset(
        ctx, "Profile", axes=[seed.axis("d", enums.AxisType.SPACE)], shapes=[[64]]
    )
    await _ok(
        ctx,
        REGISTER,
        {
            "input": str(profile.coordinate_system_id),
            "output": world,
            "transform": {
                "kind": "BY_DIMENSION",
                "parts": [
                    {
                        "kind": "AFFINE",
                        "inputAxes": ["d"],
                        "outputAxes": ["d"],
                        "affine": [[0.25, 0.0]],
                    }
                ],
            },
        },
    )
    edges = await sync_to_async(models.Transformation.objects.count)()

    shown = await _auto(ctx, world)

    assert shown["__typename"] == "Chart"
    assert shown["name"] == "distance", "unnamed, it takes the space's name"
    assert shown["worldCoordinateSystem"]["id"] == world
    assert shown["axis"] == {"name": "d"}
    assert [(layer["__typename"], layer["name"]) for layer in shown["layers"]] == [
        ("TraceChartLayer", "Profile")
    ]
    assert await sync_to_async(models.Transformation.objects.count)() == edges, (
        "showing a space authors no edges"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "axis",
    [
        {"name": "t", "type": "TIME", "unit": "second"},
        {"name": "arrival", "type": "MICROTIME", "unit": "nanosecond"},
        {"name": "wavelength", "type": "SPECTRUM", "unit": "nanometer"},
    ],
    ids=["time", "microtime", "spectrum"],
)
async def test_any_single_metric_axis_is_a_chart_even_one_a_scene_would_accept(
    authenticated_context: HttpContext, axis: dict
) -> None:
    """A lone time axis could carry a scene too; it is read as an axis before it is read as a place."""
    shown = await _auto(
        authenticated_context, await _space(authenticated_context, "axis", [axis])
    )
    assert shown["__typename"] == "Chart"
    assert shown["layers"] == [], (
        "nothing resides here, and an empty chart is still the answer"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_dataset_s_own_pixel_grid_is_staged_as_a_scene_of_its_data(
    authenticated_context: HttpContext,
) -> None:
    """A unitless grid is no axis to read values off. The image living in it becomes the layers."""
    ctx = authenticated_context
    image = await seed.create_array_dataset(ctx, "Cells")  # (c, y, x)

    shown = await _auto(ctx, image.coordinate_system_id, name="Cells, staged")

    assert shown["__typename"] == "Scene"
    assert shown["name"] == "Cells, staged"
    assert shown["worldCoordinateSystem"]["id"] == str(image.coordinate_system_id)
    assert shown["layers"], "the resident image is what the scene shows"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_shared_space_with_several_axes_is_a_scene_of_what_is_registered_into_it(
    authenticated_context: HttpContext,
) -> None:
    """Two micrometre axes are a place: the image registered into it is drawn there."""
    ctx = authenticated_context
    atlas = await _space(
        ctx,
        "atlas",
        [
            {"name": "y", "type": "SPACE", "unit": "micrometer"},
            {"name": "x", "type": "SPACE", "unit": "micrometer"},
        ],
    )
    image = await seed.create_array_dataset(
        ctx, "Section", axes=seed.YX_AXES, shapes=[[64, 64]]
    )
    await _ok(
        ctx,
        REGISTER,
        {
            "input": str(image.coordinate_system_id),
            "output": atlas,
            "transform": {
                "kind": "BY_DIMENSION",
                "parts": [
                    {
                        "kind": "IDENTITY",
                        "inputAxes": ["y", "x"],
                        "outputAxes": ["y", "x"],
                    }
                ],
            },
        },
    )

    shown = await _auto(ctx, atlas)

    assert shown["__typename"] == "Scene"
    assert len(shown["layers"]) == 1

    # And with nothing registered, the scene is empty rather than refused.
    empty = await _auto(
        ctx,
        await _space(
            ctx,
            "bare",
            [
                {"name": "y", "type": "SPACE", "unit": "micrometer"},
                {"name": "x", "type": "SPACE", "unit": "micrometer"},
            ],
        ),
    )
    assert (empty["__typename"], empty["layers"]) == ("Scene", [])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_space_no_composition_can_show_is_refused_and_nothing_is_made(
    authenticated_context: HttpContext,
) -> None:
    """Three enumerating axes: more than a chart's one and a grid's two, and no time or space to navigate."""
    ctx = authenticated_context
    system = await _space(
        ctx,
        "labels",
        [
            {"name": "c", "type": "CHANNEL", "unit": "a.u."},
            {"name": "object", "type": "INDEX", "unit": "a.u."},
            {"name": "gene", "type": "INDEX", "unit": "a.u."},
        ],
    )
    before = await _compositions()

    refused = await _run(ctx, AUTO, {"coordinateSystem": system})

    assert refused.errors and "neither a chart, a grid nor a scene" in str(
        refused.errors[0]
    ), refused.errors
    assert await _compositions() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_two_enumerating_axes_are_shown_as_a_grid(
    authenticated_context: HttpContext,
) -> None:
    """Channels against objects: members against members, which a grid lays out. It was refused before grids."""
    ctx = authenticated_context
    system = await _space(
        ctx,
        "labels",
        [
            {"name": "c", "type": "CHANNEL", "unit": "a.u."},
            {"name": "object", "type": "INDEX", "unit": "a.u."},
        ],
    )
    shown = await _run(ctx, AUTO, {"coordinateSystem": system})
    assert not shown.errors, shown.errors
    assert shown.data["autoVisualize"]["__typename"] == "Grid"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_space_lists_its_scenes_and_charts_together_as_visualizations(
    authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    """One space, a scene made by hand and a chart made automatically: both are over it, and it says so."""
    ctx = authenticated_context
    world = await _space(ctx, "distance", [_MICROMETRES])
    scene_id = (
        await _ok(ctx, CREATE_SCENE, {"name": "By hand", "coordinateSystem": world})
    )["createScene"]["id"]
    chart = await _auto(ctx, world, name="Automatic")

    listed = (await _ok(ctx, VISUALIZATIONS, id=world))["coordinateSystem"][
        "visualizations"
    ]
    assert [(shown["__typename"], shown["id"], shown["name"]) for shown in listed] == [
        ("Scene", scene_id, "By hand"),
        ("Chart", chart["id"], "Automatic"),
    ]
    assert {shown["worldCoordinateSystem"]["id"] for shown in listed} == {world}

    # Either is read through the one interface, by a fragment that names neither.
    both = await _ok(ctx, AS_VISUALIZATION, scene=scene_id, chart=chart["id"])
    assert (
        both["scene"]["__typename"] == "Scene"
        and both["chart"]["__typename"] == "Chart"
    )
    assert both["chart"]["descriptors"] == {
        "@mikro/axis_type": "SPACE",
        "@mikro/axis_unit": "micrometer",
    }
    assert "@mikro/blending" in both["scene"]["descriptors"]

    # Another organization cannot show a space it cannot see.
    before = await _compositions()
    foreign = await _run(other_org_context, AUTO, {"coordinateSystem": world})
    assert foreign.errors, "the space belongs to another organization"
    assert await _compositions() == before


# --- a lens --------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_crop_is_staged_as_a_scene_of_the_cut_and_becomes_what_the_lens_opens_on(
    authenticated_context: HttpContext,
) -> None:
    """Showing a crop's *space* draws its whole dataset; naming the lens draws the crop."""
    ctx = authenticated_context
    image = await seed.create_array_dataset(ctx, "Cells")  # (c, y, x)
    crop = await seed.create_lens(
        ctx, image, slices=[{"axis": "y", "start": 4, "stop": 20, "step": None}]
    )

    shown = (await _ok(ctx, AUTO, {"lens": str(crop.pk)}))["autoVisualize"]

    assert shown["__typename"] == "Scene"
    assert shown["worldCoordinateSystem"]["id"] == str(image.coordinate_system_id), (
        "composed in the dataset's grid, where the crop was cut from"
    )
    assert shown["layers"], "a layer per channel"
    assert all(layer["lens"]["shape"][-2] == 16 for layer in shown["layers"]), (
        "every layer reads the cut, not the whole array"
    )
    assert (
        str((await sync_to_async(models.Lens.objects.get)(pk=crop.pk)).default_scene_id)
        == shown["id"]
    ), "nominated, as createSceneFromLens does"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_window_over_a_table_along_one_metric_column_is_charted_as_that_window(
    authenticated_context: HttpContext,
) -> None:
    """The table's own space is one unit-carrying axis: a chart, whose one layer reads the window."""
    from tests.test_charts import _MEASUREMENTS, _table

    ctx = authenticated_context
    made = await _table(ctx, "measurements", _MEASUREMENTS)
    table = await sync_to_async(models.TableDataset.objects.get)(pk=made["id"])
    window = await seed.create_windowed_lens(
        ctx, table, [{"axis": "x", "min": 0.0, "max": 10.0}]
    )

    shown = (await _ok(ctx, AUTO, {"lens": str(window.pk)}))["autoVisualize"]

    assert shown["__typename"] == "Chart"
    assert shown["name"] == "measurements"
    assert shown["worldCoordinateSystem"]["id"] == made["coordinateSystem"]["id"]
    assert [
        (layer["__typename"], layer["lens"]["id"]) for layer in shown["layers"]
    ] == [("SeriesChartLayer", str(window.pk))]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
@pytest.mark.parametrize("both", [True, False], ids=["both", "neither"])
async def test_a_space_and_a_lens_together_or_neither_is_refused_and_nothing_is_made(
    authenticated_context: HttpContext, both: bool
) -> None:
    """The two inputs are two questions: what resides in a space, or what one lens selects."""
    ctx = authenticated_context
    image = await seed.create_array_dataset(ctx, "Cells")
    lens = await seed.create_lens(ctx, image)
    before = await _compositions()

    refused = await _run(
        ctx,
        AUTO,
        {"coordinateSystem": str(image.coordinate_system_id), "lens": str(lens.pk)}
        if both
        else {},
    )

    assert refused.errors and "exactly one of `coordinateSystem`" in str(
        refused.errors[0]
    ), refused.errors
    assert await _compositions() == before


OPTIONS = """
query Options($lens: ID!) {
  visualizationOptions(lens: $lens) { world { id } kind reason own chosen }
}
"""

DATASET_VISUALIZATIONS = """
query Dataset($id: ID!) {
  arrayDataset(id: $id) { visualizations { __typename id worldCoordinateSystem { id } } }
}
"""


async def _spectrum_in_nanometres(
    ctx: HttpContext,
) -> tuple[models.ArrayDataset, str, str]:
    """A spectrum in pixels -- one SPECTRUM axis, no unit -- registered into a nanometre space."""
    spectrum = await seed.create_array_dataset(
        ctx,
        "Spectrum",
        axes=[seed.axis("wavelength", enums.AxisType.SPECTRUM)],
        shapes=[[512]],
    )
    nanometres = await _space(
        ctx,
        "wavelength",
        [{"name": "wavelength", "type": "SPECTRUM", "unit": "nanometer"}],
    )
    await _ok(
        ctx,
        REGISTER,
        {
            "input": str(spectrum.coordinate_system_id),
            "output": nanometres,
            "transform": {
                "kind": "BY_DIMENSION",
                "parts": [
                    {
                        "kind": "AFFINE",
                        "inputAxes": ["wavelength"],
                        "outputAxes": ["wavelength"],
                        "affine": [[0.78, 400.0]],
                    }
                ],
            },
        },
    )
    lens = await seed.whole_lens_id(models.ArrayDataset, spectrum.pk)
    return spectrum, lens, nanometres


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_spectrum_in_pixels_is_charted_in_the_space_it_is_registered_into(
    authenticated_context: HttpContext,
) -> None:
    """Its own space has no unit, so nothing can be shown there; the nanometre space is a chart."""
    ctx = authenticated_context
    spectrum, lens, nanometres = await _spectrum_in_nanometres(ctx)

    shown = (await _ok(ctx, AUTO, {"lens": lens}))["autoVisualize"]

    assert shown["__typename"] == "Chart"
    assert shown["worldCoordinateSystem"]["id"] == nanometres
    assert shown["name"] == "Spectrum"
    assert [layer["__typename"] for layer in shown["layers"]] == ["TraceChartLayer"]

    listed = (await _ok(ctx, DATASET_VISUALIZATIONS, id=str(spectrum.pk)))[
        "arrayDataset"
    ]
    assert [(row["__typename"], row["id"]) for row in listed["visualizations"]] == [
        ("Chart", shown["id"])
    ], (
        "the dataset lists the chart drawing it, so a page can open it instead of making another"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_options_say_what_each_space_would_show_and_which_one_is_taken(
    authenticated_context: HttpContext,
) -> None:
    """Asked before anything is made: its own space refused with the reason, nanometres a chart, chosen."""
    ctx = authenticated_context
    spectrum, lens, nanometres = await _spectrum_in_nanometres(ctx)
    before = await _compositions()

    options = (await _ok(ctx, OPTIONS, lens=lens))["visualizationOptions"]

    own, registered = options
    assert own["own"] and own["world"]["id"] == str(spectrum.coordinate_system_id)
    assert own["kind"] is None and "carries no unit" in own["reason"]
    assert not own["chosen"]
    assert registered == {
        "world": {"id": nanometres},
        "kind": "CHART",
        "reason": None,
        "own": False,
        "chosen": True,
    }
    assert await _compositions() == before, "asking makes nothing"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_one_axis_space_gives_way_to_a_chart_in_reach(
    authenticated_context: HttpContext,
) -> None:
    """A unitless time line, registered into seconds: a line is read as a chart wherever one is in reach."""
    ctx = authenticated_context
    trace = await seed.create_array_dataset(
        ctx, "Trace", axes=[seed.axis("t", enums.AxisType.TIME)], shapes=[[100]]
    )
    seconds = await _space(
        ctx, "time", [{"name": "t", "type": "TIME", "unit": "second"}]
    )
    await _ok(
        ctx,
        REGISTER,
        {
            "input": str(trace.coordinate_system_id),
            "output": seconds,
            "transform": {
                "kind": "BY_DIMENSION",
                "parts": [
                    {
                        "kind": "AFFINE",
                        "inputAxes": ["t"],
                        "outputAxes": ["t"],
                        "affine": [[0.01, 0.0]],
                    }
                ],
            },
        },
    )
    lens = await seed.whole_lens_id(models.ArrayDataset, trace.pk)

    shown = (await _ok(ctx, AUTO, {"lens": lens}))["autoVisualize"]
    assert shown["__typename"] == "Chart"
    assert shown["worldCoordinateSystem"]["id"] == seconds


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_named_world_nothing_can_be_shown_in_is_refused_and_nothing_is_made(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    spectrum, lens, _nanometres = await _spectrum_in_nanometres(ctx)
    before = await _compositions()

    refused = await _run(
        ctx, AUTO, {"lens": lens, "world": str(spectrum.coordinate_system_id)}
    )

    assert refused.errors and "carries no unit" in str(refused.errors[0]), (
        refused.errors
    )
    assert await _compositions() == before


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_world_without_a_lens_is_refused(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    image = await seed.create_array_dataset(ctx, "Cells")

    refused = await _run(
        ctx,
        AUTO,
        {
            "coordinateSystem": str(image.coordinate_system_id),
            "world": str(image.coordinate_system_id),
        },
    )

    assert refused.errors and "`world` says where to show a `lens`" in str(
        refused.errors[0]
    ), refused.errors


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_line_with_no_chart_in_reach_offers_no_scene_the_build_would_refuse(
    authenticated_context: HttpContext,
) -> None:
    """A unitless time trace, registered nowhere: its space is navigable, but a scene draws on x and y."""
    ctx = authenticated_context
    trace = await seed.create_array_dataset(
        ctx, "Trace", axes=[seed.axis("t", enums.AxisType.TIME)], shapes=[[100]]
    )
    lens = await seed.whole_lens_id(models.ArrayDataset, trace.pk)

    (own,) = (await _ok(ctx, OPTIONS, lens=lens))["visualizationOptions"]

    assert own["kind"] is None and not own["chosen"]
    assert "x and a y axis" in own["reason"]
    refused = await _run(ctx, AUTO, {"lens": lens})
    assert refused.errors and "x and a y axis" in str(refused.errors[0]), refused.errors
