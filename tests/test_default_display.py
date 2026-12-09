"""A channel's default display is what an intensity layer over it, or over data derived from it, takes for what it leaves unset."""

import pytest
from kante.context import HttpContext

from core import models
from mikro_server.schema import schema
from tests import seed
from tests.test_derived_datasets import _derive

SET = """
mutation S($input: SetDefaultDisplayInput!) {
  setDefaultDisplay(input: $input) { color climMin climMax gamma }
}
"""

DRAW = """
mutation D($input: CreateIntensityLayerInput!) {
  createIntensityLayer(input: $input) { colormap color climMin climMax gamma }
}
"""


async def _draw(ctx: HttpContext, scene: models.Scene, lens: models.Lens) -> dict:
    """An intensity layer over ``lens`` that names no colour, contrast or gamma."""
    result = await schema.execute(
        DRAW,
        context_value=ctx,
        variable_values={"input": {"scene": str(scene.pk), "lens": str(lens.pk)}},
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["createIntensityLayer"]


async def _derived_channel(
    ctx: HttpContext, name: str, whole: models.Lens, relation: str
) -> models.Lens:
    """Channel 1 of a dataset computed from ``whole`` in place, with this value relation."""
    result = await _derive(
        ctx,
        name,
        axes=seed.SIMPLE_AXES,
        shape=[3, 64, 64],
        lens=whole,
        valueRelation=relation,
    )
    assert not result.errors, result.errors
    assert result.data is not None
    dataset = await models.ArrayDataset.objects.aget(
        pk=result.data["createArrayDataset"]["id"]
    )
    return await seed.channel_lens(ctx, await seed.create_lens(ctx, dataset), 1)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_channels_default_display_reaches_its_crops_and_what_is_derived_from_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "Stack")
    whole = await seed.create_lens(ctx, dataset)
    set_ = await schema.execute(
        SET,
        context_value=ctx,
        variable_values={
            "input": {
                "lens": str((await seed.channel_lens(ctx, whole, 1)).pk),
                "color": [255, 0, 0, 255],
                "climMin": 10.0,
                "climMax": 90.0,
                "gamma": 1.5,
            }
        },
    )
    assert not set_.errors, set_.errors
    refreshed = await models.ArrayLens.objects.aget(pk=whole.pk)
    assert refreshed.display_colors == [None, [255, 0, 0, 255], None], (
        "the cached colours of the dataset's lenses follow the default"
    )
    scene = await seed.create_scene(ctx)
    await seed.register_into_scene(ctx, scene, dataset)

    crop = await seed.create_lens(ctx, dataset, [{"axis": "y", "start": 8, "stop": 40}])
    drawn = await _draw(ctx, scene, await seed.channel_lens(ctx, crop, 1))
    assert drawn == {
        "colormap": "INTENSITY",
        "color": [255, 0, 0, 255],
        "climMin": 10.0,
        "climMax": 90.0,
        "gamma": 1.5,
    }, "a crop of the channel is drawn as the channel"

    other = await _draw(ctx, scene, await seed.channel_lens(ctx, crop, 0))
    assert (other["colormap"], other["color"]) == ("GREY", None), (
        "only channel 1 has one"
    )

    blurred = await _draw(
        ctx, scene, await _derived_channel(ctx, "Blurred", whole, "TRANSFORMED")
    )
    assert (blurred["color"], blurred["climMin"], blurred["gamma"]) == (
        [255, 0, 0, 255],
        None,
        1.0,
    ), "the colour crosses a TRANSFORMED derivation, the window does not"

    labels = await _draw(
        ctx, scene, await _derived_channel(ctx, "Labels", whole, "CATEGORIZED")
    )
    assert (labels["colormap"], labels["color"]) == ("GREY", None), (
        "ids are not intensities"
    )
