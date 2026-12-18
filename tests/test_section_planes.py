"""A 2D section placed on a plane of a 3D atlas: one rectangular AFFINE part (RFC-14)."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from pytest import approx

from core import enums, models
from core.logic import graph as graph_logic
from mikro_server.schema import schema
from tests import seed
from tests.test_per_index_transforms import _fresh_request, _layer_at, _register

SECTION_AXES = [
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

#: A coronal plane at z = 120, tilted: x walks along x, y walks down y and a little along z.
#: Rows are the atlas's (z, y, x); columns the section's (y, x) and the offset.
PLANE = [[0.1, 0.0, 120.0], [1.0, 0.0, 10.0], [0.0, 1.0, 20.0]]


async def _section_scene(
    ctx: HttpContext,
) -> tuple[models.Scene, models.CoordinateSystem]:
    scene = await seed.create_scene(ctx, "Atlas")
    dataset = await seed.create_array_dataset(
        ctx, "Section", axes=SECTION_AXES, shapes=[[64, 64]]
    )
    lens = await seed.create_lens(ctx, dataset, slices=[])
    await sync_to_async(models.Layer.objects.create)(
        kind=enums.LayerKindChoices.IMAGE.value, scene=scene, lens=lens
    )
    return scene, await sync_to_async(lambda: dataset.coordinate_system)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_section_lands_on_its_plane_in_the_atlas(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    scene, section = await _section_scene(ctx)
    world = await sync_to_async(lambda: scene.world)()

    await _register(
        ctx,
        section.pk,
        world.pk,
        {
            "kind": "BY_DIMENSION",
            "parts": [
                {
                    "kind": "AFFINE",
                    "inputAxes": ["y", "x"],
                    "outputAxes": ["z", "y", "x"],
                    "affine": PLANE,
                }
            ],
        },
    )

    layer = await _layer_at(ctx, str(scene.id), None)
    affine = layer["asAffine"]
    assert affine["inputAxes"] == ["y", "x"]
    assert affine["outputAxes"] == ["z", "y", "x"]
    assert affine["matrix"] == [approx(row) for row in PLANE]


#: A second section further back, on its own plane.
PLANE_B = [[0.0, 0.0, 200.0], [1.0, 0.0, 10.0], [0.0, 1.0, 20.0]]

WITHIN = """
query Within($id: ID!, $within: [RegionInput!]) {
  scene(id: $id) {
    layers {
      placement(within: $within)
      asAffine(within: $within) { matrix }
      pathToWorld(within: $within) { transformation { region { annotation } } }
      regionPlacements { region { annotation } asAffine { matrix } boxMin boxMax }
    }
  }
}
"""

CREATE = """
mutation Create($input: CreateTransformationInput!) {
  createTransformation(input: $input) { id region { annotation mask label } }
}
"""


def _plane(affine: list[list[float]]) -> dict:
    parts = [
        {
            "kind": "AFFINE",
            "inputAxes": ["y", "x"],
            "outputAxes": ["z", "y", "x"],
            "affine": affine,
        }
    ]
    return {"kind": "BY_DIMENSION", "parts": parts}


def _drawn_sync(
    ctx: HttpContext,
    slide: models.CoordinateSystem | None,
    shapes: list[tuple[str, list]],
) -> list[int]:
    """Shapes in a collection, joined to the slide by an identity edge when one is given."""
    collection = models.AnnotationCollection.objects.create(
        name="Sections", organization=ctx.request.organization, creator=ctx.request.user
    )
    system = graph_logic.create_collection_system(
        name="Sections/drawing",
        axes=SECTION_AXES,
        owner=collection,
        ctx=seed._creation(ctx),
    )
    if slide is not None:
        graph_logic.build_registration_edge(
            input_system=system,
            output_system=slide,
            kind=enums.TransformKindChoices.BY_DIMENSION.value,
            parts=[
                {
                    "kind": "IDENTITY",
                    "input_axes": ["y", "x"],
                    "output_axes": ["y", "x"],
                }
            ],
            ctx=seed._creation(ctx),
        )
    return [
        models.Annotation.objects.create(
            collection=collection,
            name=kind,
            kind=kind,
            vectors=vectors,
            intrinsic_bbox={
                "min": [min(v[i] for v in vectors) for i in range(2)],
                "max": [max(v[i] for v in vectors) for i in range(2)],
            },
        ).pk
        for kind, vectors in shapes
    ]


async def _bound(
    ctx: HttpContext, slide: int, world: int, affine: list, region: dict
) -> list:
    result = await schema.execute(
        CREATE,
        context_value=_fresh_request(ctx),
        variable_values={
            "input": {
                "input": str(slide),
                "output": str(world),
                "transform": _plane(affine),
                "region": region,
            }
        },
    )
    return [str(e) for e in result.errors or []]


async def _within(ctx: HttpContext, scene: models.Scene, within: list | None) -> dict:
    result = await schema.execute(
        WITHIN,
        context_value=_fresh_request(ctx),
        variable_values={"id": str(scene.id), "within": within},
    )
    assert not result.errors, result.errors
    assert result.data is not None
    (layer,) = result.data["scene"]["layers"]
    return layer


RECT = enums.AnnotationKindChoices.RECTANGLE.value


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_each_section_on_a_slide_lands_on_its_own_plane(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    scene, slide = await _section_scene(ctx)
    world = await sync_to_async(lambda: scene.world)()
    a, b = await sync_to_async(_drawn_sync)(
        ctx,
        slide,
        [(RECT, [[0.0, 0.0], [30.0, 30.0]]), (RECT, [[34.0, 34.0], [60.0, 60.0]])],
    )
    assert await _bound(ctx, slide.pk, world.pk, PLANE, {"annotation": str(a)}) == []
    assert await _bound(ctx, slide.pk, world.pk, PLANE_B, {"annotation": str(b)}) == []

    anywhere = await _within(ctx, scene, None)
    assert anywhere["placement"] == "CONDITIONAL"
    assert anywhere["asAffine"] is None

    first = await _within(ctx, scene, [{"annotation": str(a)}])
    second = await _within(ctx, scene, [{"annotation": str(b)}])
    assert first["asAffine"]["matrix"] == [approx(row) for row in PLANE]
    assert second["asAffine"]["matrix"] == [approx(row) for row in PLANE_B]
    assert second["pathToWorld"][-1]["transformation"]["region"] == {
        "annotation": str(b)
    }

    # One query draws the whole slide: each region, its map and its box.
    pieces = anywhere["regionPlacements"]
    assert [p["region"]["annotation"] for p in pieces] == [str(a), str(b)]
    assert pieces[1]["asAffine"]["matrix"] == [approx(row) for row in PLANE_B]
    assert (pieces[0]["boxMin"], pieces[0]["boxMax"]) == ([0.0, 0.0], [30.0, 30.0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_boundary_is_an_area_on_the_frame_it_bounds_and_overlaps_nothing(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    scene, slide = await _section_scene(ctx)
    world = await sync_to_async(lambda: scene.world)()
    a, overlapping, point = await sync_to_async(_drawn_sync)(
        ctx,
        slide,
        [
            (RECT, [[0.0, 0.0], [30.0, 30.0]]),
            (
                enums.AnnotationKindChoices.POLYGON.value,
                [[20.0, 20.0], [20.0, 50.0], [50.0, 50.0]],
            ),
            (enums.AnnotationKindChoices.POINT.value, [[40.0, 40.0]]),
        ],
    )
    (elsewhere,) = await sync_to_async(_drawn_sync)(
        ctx, None, [(RECT, [[40.0, 40.0], [60.0, 60.0]])]
    )

    assert await _bound(ctx, slide.pk, world.pk, PLANE, {"annotation": str(a)}) == []
    (error,) = await _bound(
        ctx, slide.pk, world.pk, PLANE_B, {"annotation": str(overlapping)}
    )
    assert "overlaps" in error
    (error,) = await _bound(
        ctx, slide.pk, world.pk, PLANE_B, {"annotation": str(point)}
    )
    assert "encloses no area" in error
    (error,) = await _bound(
        ctx, slide.pk, world.pk, PLANE_B, {"annotation": str(elsewhere)}
    )
    assert "WITHIN" in error

    with pytest.raises(ValueError, match="region-bounded"):
        await sync_to_async(graph_logic.build_registration_edge)(
            input_system=slide,
            output_system=world,
            kind=enums.TransformKindChoices.BY_DIMENSION.value,
            parts=[
                {
                    "kind": "AFFINE",
                    "input_axes": ["y", "x"],
                    "output_axes": ["z", "y", "x"],
                    "affine": PLANE,
                }
            ],
            ctx=seed._creation(ctx),
        )


UPDATE = """
mutation Update($input: UpdateTransformationInput!) {
  updateTransformation(input: $input) { id }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_plane_at_fixed_depth_is_refined_in_place(
    db: None, authenticated_context: HttpContext
) -> None:
    """A coronal plane (constant z row) is written and dragged without a rival edge."""
    ctx = authenticated_context
    scene, section = await _section_scene(ctx)
    world = await sync_to_async(lambda: scene.world)()
    edge = await _register(ctx, section.pk, world.pk, _plane(PLANE_B))

    moved = [[0.0, 0.0, 240.0], [1.0, 0.0, 10.0], [0.0, 1.0, 20.0]]
    result = await schema.execute(
        UPDATE,
        context_value=_fresh_request(ctx),
        variable_values={"input": {"id": edge["id"], "part": 0, "affine": moved}},
    )
    assert not result.errors, result.errors
    layer = await _layer_at(ctx, str(scene.id), None)
    assert layer["asAffine"]["matrix"] == [approx(row) for row in moved]
