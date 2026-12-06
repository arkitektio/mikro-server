"""``previewScene``: the scene a bootstrap would make, resolved and never written.

What it promises, and what these check: over a coordinate system that is in no scene, every
layer the policy would materialize resolves as the saved one would -- the same kind, look,
lens and placement into that system -- under ids that name no row; no scene and no layer is
written; two previews in one request each place into their own world; and it is refused for
the create's own reasons.
"""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext, UniversalRequest
from strawberry.http.temporal_response import TemporalResponse

from core import enums, models
from mikro_server.schema import schema
from tests import seed

_CYX = [
    seed.axis("c", enums.AxisType.CHANNEL),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

_SCENE = """
    id
    name
    descriptors
    worldCoordinateSystem { id }
    layers {
        __typename
        id
        kind
        name
        order
        blending
        placement
        placementValidity
        asAffine { matrix inputAxes outputAxes }
        pathToWorld { inverted transformation { id } }
        scene { id }
        ... on IntensityLayer { colormap climMin climMax lens { id } }
    }
"""

PREVIEW = f"""
    query Preview($input: CreateSceneFromCoordinateSystemInput!) {{
        previewScene(input: $input) {{ {_SCENE} }}
    }}
"""

CREATE = f"""
    mutation Create($input: CreateSceneFromCoordinateSystemInput!) {{
        createSceneFromCoordinateSystem(input: $input) {{ {_SCENE} }}
    }}
"""

CREATE_CS = """
    mutation CreateCS($input: CreateCoordinateSystemInput!) {
        createCoordinateSystem(input: $input) { id }
    }
"""

#: What a previewed layer must share with the saved one: everything but the two ids.
_SAME = (
    "__typename",
    "kind",
    "name",
    "order",
    "blending",
    "placement",
    "placementValidity",
    "asAffine",
    "pathToWorld",
    "colormap",
    "climMin",
    "climMax",
    "lens",
)


def _fresh_request(ctx: HttpContext) -> HttpContext:
    """A new request for the same identity, so nothing memoized by one call answers the next."""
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


async def _intrinsic_id(dataset: models.ArrayDataset) -> str:
    system = await sync_to_async(lambda: dataset.intrinsic_coordinate_system)()
    assert system is not None
    return str(system.pk)


async def _shared_space(ctx: HttpContext, name: str, dataset_ids: list[str]) -> str:
    """A shared y/x space with each dataset registered into it by an identity on y and x."""
    result = await schema.execute(
        CREATE_CS,
        context_value=ctx,
        variable_values={
            "input": {
                "name": name,
                "axes": [
                    {"name": "y", "type": "SPACE", "unit": "micrometer"},
                    {"name": "x", "type": "SPACE", "unit": "micrometer"},
                ],
                "registrations": [
                    {
                        "dataset": dataset_id,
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
                        "validity": "VALIDATED",
                    }
                    for dataset_id in dataset_ids
                ],
            }
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["createCoordinateSystem"]["id"]


async def _preview(ctx: HttpContext, system_id: str, **policy: object) -> dict:
    result = await schema.execute(
        PREVIEW,
        context_value=_fresh_request(ctx),
        variable_values={"input": {"coordinateSystem": system_id, "policy": policy}},
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["previewScene"]


async def _create(ctx: HttpContext, system_id: str, **policy: object) -> dict:
    result = await schema.execute(
        CREATE,
        context_value=_fresh_request(ctx),
        variable_values={"input": {"coordinateSystem": system_id, "policy": policy}},
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["createSceneFromCoordinateSystem"]


def _assert_same_layers(previewed: dict, saved: dict) -> None:
    assert len(previewed["layers"]) == len(saved["layers"])
    for mine, theirs in zip(previewed["layers"], saved["layers"], strict=True):
        for field in _SAME:
            assert mine[field] == theirs[field], field


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_preview_over_a_datasets_grid_is_the_scene_the_create_makes(
    db: None, authenticated_context: HttpContext
) -> None:
    dataset = await seed.create_array_dataset(
        authenticated_context, "Staged", axes=_CYX, shapes=[[3, 32, 32]]
    )
    system_id = await _intrinsic_id(dataset)

    scenes = await models.Scene.objects.acount()
    layers = await models.Layer.objects.acount()
    previewed = await _preview(authenticated_context, system_id)
    assert await models.Scene.objects.acount() == scenes, "a preview writes no scene"
    assert await models.Layer.objects.acount() == layers, "a preview writes no layer"

    assert int(previewed["id"]) < 0, "a previewed scene's id names no row"
    assert previewed["worldCoordinateSystem"]["id"] == system_id
    assert previewed["descriptors"]["@mikro/blending"]

    ids = [int(layer["id"]) for layer in previewed["layers"]]
    assert len(ids) == 3, "one layer per channel, as the create makes"
    assert all(pk < 0 for pk in ids), "a previewed layer's id names no row"
    assert len(set(ids)) == 3, "and tells it from its siblings"
    for layer in previewed["layers"]:
        assert layer["scene"]["id"] == previewed["id"]
        assert layer["placement"] == "PLACED"
        assert layer["asAffine"] is not None, "placed into the coordinate system"

    saved = await _create(authenticated_context, system_id)
    assert saved["name"] == previewed["name"]
    assert saved["descriptors"] == previewed["descriptors"]
    _assert_same_layers(previewed, saved)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_preview_over_a_shared_space_places_what_is_registered_into_it(
    db: None, authenticated_context: HttpContext
) -> None:
    a = await seed.create_array_dataset(
        authenticated_context, "A", axes=_CYX, shapes=[[2, 32, 32]]
    )
    b = await seed.create_array_dataset(
        authenticated_context, "B", axes=_CYX, shapes=[[2, 32, 32]]
    )
    space = await _shared_space(authenticated_context, "Atlas", [str(a.pk), str(b.pk)])

    edges = await models.Transformation.objects.acount()
    previewed = await _preview(authenticated_context, space)
    assert await models.Scene.objects.acount() == 0
    assert await models.Layer.objects.acount() == 0
    assert len(previewed["layers"]) == 4, "two channels of each registered dataset"
    for layer in previewed["layers"]:
        assert layer["asAffine"]["outputAxes"] == ["y", "x"]
        assert layer["placementValidity"] == "VALIDATED"
        assert len(layer["pathToWorld"]) == 2, (
            "the channel crop into the grid, then the registration"
        )

    # The cap counts sources, in a preview as in the create.
    capped = await _preview(authenticated_context, space, nchildren=1)
    assert len(capped["layers"]) == 2

    # The channel lenses were made by the first preview, with the edge into their grid;
    # the create finds them and adds no edge of its own.
    assert await models.Transformation.objects.acount() > edges
    edges = await models.Transformation.objects.acount()
    saved = await _create(authenticated_context, space)
    assert await models.Transformation.objects.acount() == edges
    _assert_same_layers(previewed, saved)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_two_previews_in_one_request_each_place_into_their_own_world(
    db: None, authenticated_context: HttpContext
) -> None:
    """Both sides of a registration, asked for at once: the two scenes share an id and nothing else."""
    held = await seed.create_array_dataset(
        authenticated_context, "Held", axes=_CYX, shapes=[[1, 32, 32]]
    )
    moved = await seed.create_array_dataset(
        authenticated_context, "Moved", axes=_CYX, shapes=[[2, 16, 16]]
    )
    space = await _shared_space(authenticated_context, "Stage", [str(held.pk)])
    grid = await _intrinsic_id(moved)

    result = await schema.execute(
        """
        query Both($a: CreateSceneFromCoordinateSystemInput!, $b: CreateSceneFromCoordinateSystemInput!) {
            a: previewScene(input: $a) { worldCoordinateSystem { id } layers { id placement asAffine { outputAxes } } }
            b: previewScene(input: $b) { worldCoordinateSystem { id } layers { id placement asAffine { outputAxes } } }
        }
        """,
        context_value=_fresh_request(authenticated_context),
        variable_values={
            "a": {"coordinateSystem": space},
            "b": {"coordinateSystem": grid},
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    a, b = result.data["a"], result.data["b"]
    assert a["worldCoordinateSystem"]["id"] == space
    assert b["worldCoordinateSystem"]["id"] == grid
    assert len(a["layers"]) == 1
    assert len(b["layers"]) == 2
    for layer in [*a["layers"], *b["layers"]]:
        assert layer["placement"] == "PLACED"
    assert a["layers"][0]["asAffine"]["outputAxes"] == ["y", "x"]
    assert await models.Scene.objects.acount() == 0
    assert await models.Layer.objects.acount() == 0


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_preview_nominates_nothing(
    db: None, authenticated_context: HttpContext
) -> None:
    dataset = await seed.create_array_dataset(
        authenticated_context, "Nominee", axes=_CYX, shapes=[[1, 32, 32]]
    )
    whole = await seed.whole_lens_id(models.ArrayDataset, dataset.pk)
    result = await schema.execute(
        PREVIEW,
        context_value=_fresh_request(authenticated_context),
        variable_values={
            "input": {
                "coordinateSystem": await _intrinsic_id(dataset),
                "defaultFor": [whole],
            }
        },
    )
    assert not result.errors, result.errors
    assert not await models.Lens.objects.filter(
        pk=whole, default_scene__isnull=False
    ).aexists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_preview_is_refused_for_the_creates_reasons(
    db: None, authenticated_context: HttpContext
) -> None:
    dataset = await seed.create_array_dataset(
        authenticated_context, "Refused", axes=_CYX, shapes=[[1, 32, 32]]
    )
    result = await schema.execute(
        PREVIEW,
        context_value=_fresh_request(authenticated_context),
        variable_values={
            "input": {
                "coordinateSystem": await _intrinsic_id(dataset),
                "policy": {"nchildren": 0},
            }
        },
    )
    assert result.errors
    assert "nchildren" in str(result.errors[0])
