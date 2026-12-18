"""A scene lists its layers back to front, and reorderLayers restacks them whole."""

import pytest
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import enums, models
from mikro_server.schema import schema
from tests import seed

_CREATE = """
    mutation Create($input: CreateIntensityLayerInput!) {
        createIntensityLayer(input: $input) { id order }
    }
"""
_REORDER = """
    mutation Reorder($input: ReorderLayersInput!) {
        reorderLayers(input: $input) { layers { id order } }
    }
"""
_LAYERS = "query Scene($id: ID!) { scene(id: $id) { layers { id } } }"


async def _run(ctx: HttpContext, query: str, **variables: object) -> ExecutionResult:
    return await schema.execute(query, context_value=ctx, variable_values=variables)


async def _add(ctx: HttpContext, scene: models.Scene, lens: models.Lens) -> str:
    result = await _run(
        ctx, _CREATE, input={"scene": str(scene.pk), "lens": str(lens.pk)}
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["createIntensityLayer"]["id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_layers_restack_whole_and_new_ones_land_on_top(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(
        ctx,
        "Stack",
        axes=[
            seed.axis("c", enums.AxisType.CHANNEL),
            seed.axis("y", enums.AxisType.SPACE),
            seed.axis("x", enums.AxisType.SPACE),
        ],
        shapes=[[3, 8, 8]],
    )
    lens = await seed.create_lens(ctx, dataset)
    scene = await seed.create_scene(ctx)
    await seed.register_into_scene(ctx, scene, dataset)
    channels = [await seed.channel_lens(ctx, lens, i) for i in range(3)]

    a, b, c = [await _add(ctx, scene, channel) for channel in channels]

    result = await _run(
        ctx, _REORDER, input={"scene": str(scene.pk), "layers": [c, a, b]}
    )
    assert not result.errors, result.errors
    assert result.data is not None
    assert result.data["reorderLayers"]["layers"] == [
        {"id": c, "order": 0},
        {"id": a, "order": 1},
        {"id": b, "order": 2},
    ]

    other = await seed.create_scene(ctx)
    await seed.register_into_scene(ctx, other, dataset)
    foreign = await _add(ctx, other, channels[0])
    for refused in ([c, a], [c, a, b, foreign], [c, a, a, b]):
        result = await _run(
            ctx, _REORDER, input={"scene": str(scene.pk), "layers": refused}
        )
        assert result.errors, refused

    d = await _add(ctx, scene, channels[1])
    result = await _run(ctx, _LAYERS, id=str(scene.pk))
    assert result.data is not None, result.errors
    assert [layer["id"] for layer in result.data["scene"]["layers"]] == [c, a, b, d]
