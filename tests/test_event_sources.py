"""What an event made, made from what: roles' `madeFrom`, a participant's own, and an occurrence's default."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

PROTOCOL = "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id roles { key direction madeFrom } } }"
EVENT = """
mutation V($input: RecordEventInput!) {
  recordEvent(input: $input) { id participants { role entity { id name } madeFrom { entity { name } } } }
}
"""
MADE = "query M($id: ID!) { entity(id: $id) { madeFrom { name } madeInto { name } } }"
DESCENDED = (
    "query D($ids: [ID!]!) { entities(filters: {descendedFrom: $ids}) { name } }"
)


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def entity(ctx: HttpContext, kind_key: str, name: str) -> str:
    query = (
        "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
    )
    given = {"kindKey": kind_key, "kindCategory": "SPECIMEN", "name": name}
    return (await run(ctx, query, {"input": given}))["createEntity"]["id"]


async def test_slices_are_made_from_their_brain_and_pups_from_their_parents(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    a, b = await entity(ctx, "Brain", "Brain A"), await entity(ctx, "Brain", "Brain B")
    sectioning = {
        "name": "Sectioning",
        "roles": [
            {"key": "brain", "direction": "THROUGH", "min": 1},
            {
                "key": "slice",
                "direction": "OUT",
                "categories": ["SPECIMEN"],
                "madeFrom": ["brain"],
            },
        ],
    }
    assert "no other role" in await refused(
        ctx,
        PROTOCOL,
        {
            "input": {
                **sectioning,
                "name": "Bad",
                "roles": [{"key": "slice", "direction": "OUT", "madeFrom": ["tissue"]}],
            }
        },
    )
    assert "only an OUT or THROUGH role" in await refused(
        ctx,
        PROTOCOL,
        {
            "input": {
                **sectioning,
                "name": "Bad",
                "roles": [{"key": "x", "direction": "IN", "madeFrom": ["applied"]}],
            }
        },
    )
    protocol = (await run(ctx, PROTOCOL, {"input": sectioning}))["createProtocol"]
    assert {"key": "slice", "direction": "OUT", "madeFrom": ["brain"]} in protocol[
        "roles"
    ]

    # One brain: the role says it. Two brains cut at once: each slice says its own.
    one = {
        "protocol": protocol["id"],
        "participants": [
            {"role": "brain", "entity": a},
            {"role": "slice", "kindKey": "Slice", "name": "A1"},
        ],
    }
    made = (await run(ctx, EVENT, {"input": one}))["recordEvent"]["participants"]
    assert [p["madeFrom"] for p in made if p["role"] == "slice"] == [
        [{"entity": {"name": "Brain A"}}]
    ]
    two = {
        "protocol": protocol["id"],
        "participants": [
            {"role": "brain", "entity": a},
            {"role": "brain", "entity": b},
            {"role": "slice", "kindKey": "Slice", "name": "A2", "madeFrom": [a]},
            {"role": "slice", "kindKey": "Slice", "name": "B1", "madeFrom": [b]},
        ],
    }
    made = (await run(ctx, EVENT, {"input": two}))["recordEvent"]["participants"]
    assert {
        p["entity"]["name"]: [m["entity"]["name"] for m in p["madeFrom"]]
        for p in made
        if p["role"] == "slice"
    } == {
        "A2": ["Brain A"],
        "B1": ["Brain B"],
    }
    assert "names no participant" in await refused(
        ctx,
        EVENT,
        {
            "input": {
                **two,
                "participants": [
                    *two["participants"][:2],
                    {
                        "role": "slice",
                        "kindKey": "Slice",
                        "name": "X",
                        "madeFrom": ["nope"],
                    },
                ],
            }
        },
    )
    brain_a = (await run(ctx, MADE, {"id": a}))["entity"]
    assert sorted(e["name"] for e in brain_a["madeInto"]) == ["A1", "A2"]

    # An occurrence: the pups are made from what went through it, the parents.
    dam, sire = await entity(ctx, "Mouse", "Dam"), await entity(ctx, "Mouse", "Sire")
    birth = {
        "category": "OCCURRENCE",
        "name": "Birth",
        "participants": [
            {"role": "mother", "entity": dam},
            {"role": "father", "entity": sire},
            {"role": "pup", "kindKey": "Mouse", "name": "Pup 1"},
        ],
    }
    made = (await run(ctx, EVENT, {"input": birth}))["recordEvent"]["participants"]
    pup = next(p for p in made if p["role"] == "pup")
    assert sorted(m["entity"]["name"] for m in pup["madeFrom"]) == ["Dam", "Sire"]
    assert sorted(
        e["name"]
        for e in (await run(ctx, MADE, {"id": pup["entity"]["id"]}))["entity"][
            "madeFrom"
        ]
    ) == ["Dam", "Sire"]
    assert [
        e["name"] for e in (await run(ctx, DESCENDED, {"ids": [dam]}))["entities"]
    ] == ["Pup 1"]


UPDATE = """
mutation U($input: UpdateEventInput!) {
  updateEvent(input: $input) { participants { id role entity { id } kind { key } parameters } }
}
"""
ALLOW = (
    "mutation A($input: UpdateProtocolInput!) { updateProtocol(input: $input) { id } }"
)
UNUSED = "query N { entities(filters: {used: false}) { id } }"


async def test_a_lot_no_one_wrote_down_is_only_a_kind_until_it_is_found(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    brain, lot = await entity(ctx, "Brain", "A"), await entity(ctx, "Serum", "Lot 7")
    spare = await entity(ctx, "Brain", "Spare")
    kind = (
        await run(
            ctx, "query K($id: ID!) { entity(id: $id) { kind { id } } }", {"id": lot}
        )
    )["entity"]["kind"]["id"]
    dilution = {"key": "dilution", "type": "FLOAT"}
    roles: list[dict] = [
        {"key": "sample", "direction": "THROUGH", "min": 1, "madeFrom": ["serum"]},
        {"key": "serum", "direction": "IN", "min": 1, "parameters": [dilution]},
    ]
    protocol = (
        await run(ctx, PROTOCOL, {"input": {"name": "Staining", "roles": roles}})
    )["createProtocol"]["id"]
    sample = {"role": "sample", "entity": brain}
    unknown = {"role": "serum", "kind": kind, "parameters": {"dilution": 500.0}}
    known = {"role": "serum", "entity": lot, "parameters": {"dilution": 500.0}}
    given = {"protocol": protocol, "participants": [sample, unknown]}
    assert "allowUnknown" in await refused(ctx, EVENT, {"input": given})

    event = (
        await run(
            ctx,
            EVENT,
            {"input": {"protocol": protocol, "participants": [sample, known]}},
        )
    )["recordEvent"]["id"]
    roles[1]["allowUnknown"] = True
    await run(ctx, ALLOW, {"input": {"id": protocol, "roles": roles}})

    async def edited(*participants: dict) -> dict:
        given = {"id": event, "participants": list(participants)}
        rows = (await run(ctx, UPDATE, {"input": given}))["updateEvent"]["participants"]
        return next(row for row in rows if row["role"] == "serum")

    # In retrospect, on an event that followed the version before the setting.
    row = await edited(sample, known)
    lost = await edited(sample, {**unknown, "id": row["id"]})
    assert (lost["id"], lost["entity"], lost["kind"]) == (
        row["id"],
        None,
        {"key": "Serum"},
    )
    unused = (await run(ctx, UNUSED, {}))["entities"]
    assert {e["id"] for e in unused} == {spare, lot}
    found = await edited(sample, {**known, "id": row["id"]})
    assert (found["id"], found["entity"]) == (row["id"], {"id": lot})
