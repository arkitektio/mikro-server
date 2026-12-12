"""The machine an event happened on: a measurement's is its data's, a procedure's is said."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

RECORD = "mutation R($input: RecordEventInput!) { recordEvent(input: $input) { id setup { name category } } }"
SETUP = "mutation S($input: CreateSetupInput!) { createSetup(input: $input) { id category } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def test_a_measurement_takes_its_datas_setup_and_refuses_another(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    org = ctx.request.organization
    confocal = (
        await run(ctx, SETUP, {"input": {"name": "LSM 980", "category": "confocal"}})
    )["createSetup"]
    vibratome = (
        await run(ctx, SETUP, {"input": {"name": "VT1200S", "category": "vibratome"}})
    )["createSetup"]
    await core_models.Instrument.objects.acreate(
        organization=org, ref="sha256:lsm", setup_id=confocal["id"], graph={}
    )

    query = (
        "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
    )
    slice_ = (
        await run(
            ctx,
            query,
            {"input": {"kindKey": "Slice", "kindCategory": "SPECIMEN", "name": "S1"}},
        )
    )["createEntity"]["id"]
    image = await seed.create_array_dataset(ctx, "image", shapes=[[1, 8, 8]])
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=image, organization=org, coordinates={}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=anchor, state={"instrument": "sha256:lsm"}
    )
    measured = [{"source": {"anchor": str(anchor.pk)}, "entity": slice_}]
    taken = {
        "category": "MEASUREMENT",
        "start": "2026-12-01T09:00:00Z",
        "measured": measured,
    }

    assert "acquired on another setup" in await refused(
        ctx, RECORD, {"input": {**taken, "setup": vibratome["id"]}}
    )
    made = (await run(ctx, RECORD, {"input": taken}))["recordEvent"]
    assert made["setup"] == {"name": "LSM 980", "category": "confocal"}

    cut = {
        "category": "OCCURRENCE",
        "name": "Cut",
        "setup": vibratome["id"],
        "participants": [{"role": "slice", "entity": slice_}],
    }
    assert (await run(ctx, RECORD, {"input": cut}))["recordEvent"]["setup"][
        "category"
    ] == "vibratome"
    found = await run(
        ctx, 'query { events(filters: {setupCategory: "VIBRATOME"}) { name } }', {}
    )
    assert found["events"] == [{"name": "Cut"}]
    on = "query S($s: [ID!]!) { events(filters: {setups: $s}) { name } }"
    assert (await run(ctx, on, {"s": [vibratome["id"]]}))["events"] == [{"name": "Cut"}]
