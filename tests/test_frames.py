"""Specimen frames: a specimen at one time, in 3D; structures have none; one owner per frame."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
SPACE = "mutation S($input: CreateCoordinateSystemInput!) { createCoordinateSystem(input: $input) { id } }"
EDGE = "mutation T($input: CreateTransformationInput!) { createTransformation(input: $input) { id frameRelation } }"
BIND = "mutation B($input: BindSpecimenFrameInput!) { bindSpecimenFrame(input: $input) { id } }"
FRAMES = "query F($id: ID!) { entity(id: $id) { frame { id } frames { frame { id } main aligned } } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def thing(ctx: HttpContext, key: str, category: str) -> str:
    await run(ctx, KIND, {"input": {"key": key, "category": category}})
    return (await run(ctx, ENTITY, {"input": {"kindKey": key}}))["createEntity"]["id"]


async def space(ctx: HttpContext, name: str) -> str:
    axes = [{"name": a, "type": "SPACE", "unit": "millimeter"} for a in "zyx"]
    made = await run(ctx, SPACE, {"input": {"name": name, "axes": axes}})
    return made["createCoordinateSystem"]["id"]


async def test_a_specimens_first_frame_is_its_main_and_a_registered_one_is_aligned(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    patient = await thing(ctx, "Patient", "SPECIMEN")
    first, second = await space(ctx, "ses-01"), await space(ctx, "ses-02")
    for frame in (first, second):
        await run(ctx, BIND, {"input": {"entity": patient, "frame": frame}})
    seen = (await run(ctx, FRAMES, {"id": patient}))["entity"]
    assert seen["frame"]["id"] == first
    assert {f["frame"]["id"]: f["aligned"] for f in seen["frames"]} == {
        first: True,
        second: False,
    }

    scale = {
        "kind": "SCALE",
        "inputAxes": ["z", "y", "x"],
        "outputAxes": ["z", "y", "x"],
    }
    edge = {"kind": "BY_DIMENSION", "parts": [{**scale, "scale": [1.0, 1.0, 1.0]}]}
    made = await run(
        ctx, EDGE, {"input": {"input": second, "output": first, "transform": edge}}
    )
    assert made["createTransformation"]["frameRelation"] == "WITHIN"
    seen = (await run(ctx, FRAMES, {"id": patient}))["entity"]
    assert all(f["aligned"] for f in seen["frames"])

    other = await thing(ctx, "Mouse", "SPECIMEN")
    taken = {"input": {"entity": other, "frame": second}}
    assert "already the frame of" in await refused(ctx, BIND, taken)
    mouse = await space(ctx, "mouse ses-01")
    await run(ctx, BIND, {"input": {"entity": other, "frame": mouse}})
    across = {"input": {"input": mouse, "output": first, "transform": edge}}
    made = await run(ctx, EDGE, across)
    assert made["createTransformation"]["frameRelation"] == "ACROSS"
    tumour = await thing(ctx, "Tumour", "STRUCTURE")
    own = {"input": {"entity": tumour, "frame": await space(ctx, "tumour")}}
    assert "not a specimen" in await refused(ctx, BIND, own)


ATLAS = "mutation A($input: CreateAtlasInput!) { createAtlas(input: $input) { id } }"
RELATION = "query R($id: ID!) { transformation(id: $id) { frameRelation } }"


async def test_an_unowned_frame_is_unknown_until_bound_and_a_template_normalizes(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    patient = await thing(ctx, "Patient", "SPECIMEN")
    baseline, follow_up = await space(ctx, "ses-01"), await space(ctx, "ses-02")
    await run(ctx, BIND, {"input": {"entity": patient, "frame": baseline}})
    axes = {
        "kind": "SCALE",
        "inputAxes": ["z", "y", "x"],
        "outputAxes": ["z", "y", "x"],
    }
    edge = {"kind": "BY_DIMENSION", "parts": [{**axes, "scale": [1.0, 1.0, 1.0]}]}

    async def register(source: str, target: str) -> dict:
        given = {"input": {"input": source, "output": target, "transform": edge}}
        return (await run(ctx, EDGE, given))["createTransformation"]

    unbound = await register(follow_up, baseline)
    assert unbound["frameRelation"] == "UNKNOWN"
    await run(ctx, BIND, {"input": {"entity": patient, "frame": follow_up}})
    bound = await run(ctx, RELATION, {"id": unbound["id"]})
    assert bound["transformation"]["frameRelation"] == "WITHIN"

    mni = await space(ctx, "MNI152")
    await run(ctx, ATLAS, {"input": {"name": "MNI152", "frame": mni}})
    assert (await register(baseline, mni))["frameRelation"] == "NORMALIZING"
