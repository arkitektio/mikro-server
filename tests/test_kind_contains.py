"""What a kind's things may hold: one kind added or taken out by a curator, or proposed by anyone and decided."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema
from tests.test_entity_search import _kind, run

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

ADD = "mutation A($input: KindContainsInput!) { addKindContains(input: $input) { contains { key } } }"
REMOVE = "mutation R($input: KindContainsInput!) { removeKindContains(input: $input) { contains { key } } }"
SET = "mutation S($input: SetKindContainsInput!) { setKindContains(input: $input) { id } }"
PROPOSE = "mutation P($input: ProposeKindContainsInput!) { proposeKindContains(input: $input) { id status } }"
ACCEPT = "mutation A($input: DecideKindContainsInput!) { acceptKindContainsProposal(input: $input) { status kind { contains { key } proposedContains { id } } } }"
OPEN = "query O { kindContainsProposals { id contains { key } } }"


async def test_one_kind_is_added_and_a_rule_keeps_its_last(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_ = await _kind(ctx, "Slice", category="SPECIMEN")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    dot = await _kind(ctx, "LuminousDot", category="STRUCTURE")

    await run(ctx, ADD, {"input": {"kind": slice_, "contains": neuron}})
    # Again is no change.
    added = await run(ctx, ADD, {"input": {"kind": slice_, "contains": neuron}})
    assert added["addKindContains"]["contains"] == [{"key": "Neuron"}]
    await run(ctx, ADD, {"input": {"kind": slice_, "contains": dot}})
    await run(ctx, REMOVE, {"input": {"kind": slice_, "contains": dot}})

    await run(
        ctx, SET, {"input": {"kind": slice_, "contains": [neuron], "mode": "RULE"}}
    )
    refused = await schema.execute(
        REMOVE,
        context_value=ctx,
        variable_values={"input": {"kind": slice_, "contains": neuron}},
    )
    assert refused.errors and "A rule needs kinds" in refused.errors[0].message


async def test_a_proposal_waits_for_a_curator_and_then_holds(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_ = await _kind(ctx, "Slice", category="SPECIMEN")
    dot = await _kind(ctx, "LuminousDot", category="STRUCTURE")

    first = (await run(ctx, PROPOSE, {"input": {"kind": slice_, "contains": dot}}))[
        "proposeKindContains"
    ]
    again = (await run(ctx, PROPOSE, {"input": {"kind": slice_, "contains": dot}}))[
        "proposeKindContains"
    ]
    assert first == again == {"id": first["id"], "status": "OPEN"}
    assert (await run(ctx, OPEN, {}))["kindContainsProposals"] == [
        {"id": first["id"], "contains": {"key": "LuminousDot"}}
    ]

    accepted = (await run(ctx, ACCEPT, {"input": {"id": first["id"]}}))[
        "acceptKindContainsProposal"
    ]
    assert accepted["status"] == "ACCEPTED"
    assert accepted["kind"] == {
        "contains": [{"key": "LuminousDot"}],
        "proposedContains": [],
    }
    assert (await run(ctx, OPEN, {}))["kindContainsProposals"] == []
