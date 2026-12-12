"""A counted reagent: each lot starts with its amount, uses draw from it, a stock check resets it."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
EVENT = "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
CHECK = "mutation C($input: RecordStockCheckInput!) { recordStockCheck(input: $input) { amount } }"
RENAME_UNIT = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { id } }"
STOCK = "query S($id: ID!) { entity(id: $id) { stock { unit amount leftover uses uncountedUses sinceCheck probablyEmpty } } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def use(
    ctx: HttpContext, lot: str, slice_: str, at: str, amount: dict | None
) -> None:
    reagent = {
        "role": "antibody",
        "entity": lot,
        **({"amount": amount} if amount else {}),
    }
    record = {
        "category": "OCCURRENCE",
        "name": "Stain",
        "start": at,
        "participants": [reagent, {"role": "slice", "entity": slice_}],
    }
    await run(ctx, EVENT, {"input": record})


async def test_uses_draw_from_a_lot_until_a_stock_check_says_otherwise(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    counted = {"each": {"type": "QUANTIFIED", "unit": "ml"}}
    given = {"key": "AntiGFP", "category": "REAGENT", "behaviours": [counted]}
    kind = (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]
    lot = {"kindKey": "AntiGFP", "name": "Lot 1", "attributes": {"amount": 1.0}}
    lot_id = (await run(ctx, ENTITY, {"input": lot}))["createEntity"]["id"]
    slice_ = {"kindKey": "Slice", "kindCategory": "SPECIMEN", "name": "S1"}
    slice_id = (await run(ctx, ENTITY, {"input": slice_}))["createEntity"]["id"]

    await use(
        ctx, lot_id, slice_id, "2027-01-01T09:00:00Z", {"value": 200, "unit": "µl"}
    )
    await use(ctx, lot_id, slice_id, "2027-01-02T09:00:00Z", None)
    stock = (await run(ctx, STOCK, {"id": lot_id}))["entity"]["stock"]
    assert stock["unit"] == "ml" and stock["amount"] == 1.0
    assert stock["leftover"] == pytest.approx(0.8)
    assert (stock["uses"], stock["uncountedUses"]) == (2, 1)

    check = {
        "entity": lot_id,
        "amount": {"value": 300, "unit": "µl"},
        "at": "2027-01-03T09:00:00Z",
    }
    await run(ctx, CHECK, {"input": check})
    await use(
        ctx, lot_id, slice_id, "2027-01-04T09:00:00Z", {"value": 0.4, "unit": "ml"}
    )
    stock = (await run(ctx, STOCK, {"id": lot_id}))["entity"]["stock"]
    assert stock["sinceCheck"] and stock["leftover"] == pytest.approx(-0.1)
    assert stock["probablyEmpty"]

    wrong = {"entity": lot_id, "amount": {"value": 3, "unit": "mg"}}
    assert "is not an amount of it" in await refused(ctx, CHECK, {"input": wrong})
    uncounted = {"entity": slice_id, "amount": {"value": 1, "unit": "ml"}}
    assert "is not counted" in await refused(ctx, CHECK, {"input": uncounted})
    rescaled = {
        "id": kind,
        "attributes": [{"key": "amount", "type": "FLOAT", "unit": "ul"}],
    }
    assert "keeps it" in await refused(ctx, RENAME_UNIT, {"input": rescaled})
