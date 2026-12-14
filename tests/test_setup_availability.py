"""A protocol names the setup it runs on; a setup has hours and blocks; its schedule says what is free."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

SETUP = "mutation S($input: CreateSetupInput!) { createSetup(input: $input) { id } }"
PROTOCOL = """
mutation P($input: CreateProtocolInput!) {
  createProtocol(input: $input) { id durationMinutes suitableSetups { id } }
}
"""
UPDATE = """
mutation U($input: UpdateProtocolInput!) {
  updateProtocol(input: $input) { setupNeed { categories } versions { number } }
}
"""
PLAN = """
mutation C($input: CreatePlannedEventInput!) {
  createPlannedEvent(input: $input) {
    id end needsSetup outsideHours conflicts { id } blockedBy { reason }
  }
}
"""
HOURS = "mutation H($input: SetSetupHoursInput!) { setSetupHours(input: $input) { hours { timezone } } }"
BLOCK = "mutation B($input: CreateSetupBlockInput!) { createSetupBlock(input: $input) { id } }"
SCHEDULE = """
query Q($setup: ID!, $start: DateTime!, $end: DateTime!, $minimum: Float) {
  setupSchedule(setup: $setup, start: $start, end: $end, minimumMinutes: $minimum) {
    open { start end }
    busy { start end kind plan { id } block { reason } }
    free { start end }
  }
}
"""
PLANS = """query L($f: PlannedEventFilter) {
  plannedEvents(filters: $f, ordering: [{start: ASC}]) { id }
}"""
PROTOCOLS = "query R($f: ProtocolFilter) { protocols(filters: $f) { name } }"
MONDAY = "2027-01-04"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


def at(time: str) -> str:
    return f"{MONDAY}T{time}:00Z"


async def plan(ctx: HttpContext, **given: object) -> dict:
    (made,) = (await run(ctx, PLAN, {"input": given}))["createPlannedEvent"]
    return made


async def test_a_protocol_books_a_setup_it_runs_on_against_its_hours_and_blocks(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    prisma = (await run(ctx, SETUP, {"input": {"name": "Prisma", "category": "MRI"}}))[
        "createSetup"
    ]["id"]
    slicer = (
        await run(ctx, SETUP, {"input": {"name": "VT1200", "category": "vibratome"}})
    )["createSetup"]["id"]
    scan = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Glioma MRI",
                    "setupNeed": {"categories": ["mri"]},
                    "durationMinutes": 45,
                }
            },
        )
    )["createProtocol"]
    assert scan["durationMinutes"] == 45
    assert scan["suitableSetups"] == [{"id": prisma}]

    measure = {"category": "MEASUREMENT", "protocol": scan["id"]}
    assert "runs on a mri setup; 'VT1200' is a vibratome setup" in await refused(
        ctx, PLAN, {"input": {**measure, "start": at("09:00"), "setup": slicer}}
    )
    unbooked = await plan(ctx, **measure, start=at("09:00"))
    assert unbooked["needsSetup"]

    # Mon-Fri 8 to 18 in Berlin: 7 to 17 UTC in January.
    weekdays = [{"weekday": d, "opens": "08:00", "closes": "18:00"} for d in range(5)]
    await run(
        ctx,
        HOURS,
        {"input": {"setup": prisma, "timezone": "Europe/Berlin", "weekly": weekdays}},
    )
    block = {
        "setup": prisma,
        "start": at("12:00"),
        "end": at("13:00"),
        "reason": "Helium",
    }
    await run(ctx, BLOCK, {"input": block})

    first = await plan(ctx, **measure, start=at("09:00"), setup=prisma)
    assert first["end"].startswith(f"{MONDAY}T09:45"), (
        "booked for its protocol's 45 min"
    )
    assert not first["needsSetup"] and not first["outsideHours"]
    overlapping = await plan(ctx, **measure, start=at("09:30"), setup=prisma)
    assert overlapping["conflicts"] == [{"id": first["id"]}]
    blocked = await plan(ctx, **measure, start=at("12:30"), setup=prisma)
    assert blocked["blockedBy"] == [{"reason": "Helium"}]
    late = await plan(ctx, **measure, start=at("16:30"), setup=prisma)
    assert late["outsideHours"], "17:15 is after it closes at 17 UTC"

    day = {"setup": prisma, "start": at("00:00"), "end": f"{MONDAY}T23:59:00Z"}
    schedule = (await run(ctx, SCHEDULE, {**day, "minimum": 110}))["setupSchedule"]
    assert [(w["start"][11:16], w["end"][11:16]) for w in schedule["open"]] == [
        ("07:00", "17:00")
    ]
    assert [b["kind"] for b in schedule["busy"]] == [
        "PLAN",
        "PLAN",
        "BLOCK",
        "PLAN",
        "PLAN",
    ]
    # Taken 9:00-10:15, 12:00-13:15, 16:30-17:00: free 7-9 and 13:15-16:30, 10:15-12 too short.
    assert [(w["start"][11:16], w["end"][11:16]) for w in schedule["free"]] == [
        ("07:00", "09:00"),
        ("13:15", "16:30"),
    ]

    to_book = (await run(ctx, PLANS, {"f": {"needsSetup": True}}))["plannedEvents"]
    assert to_book == [{"id": unbooked["id"]}]
    booked = (await run(ctx, PLANS, {"f": {"needsSetup": False}}))["plannedEvents"]
    assert unbooked["id"] not in {p["id"] for p in booked} and len(booked) == 4

    await run(ctx, PROTOCOL, {"input": {"name": "Any setup", "setupNeed": {}}})
    await run(ctx, PROTOCOL, {"input": {"name": "No setup"}})
    on = {}
    for name, setup in (("prisma", prisma), ("slicer", slicer)):
        found = (await run(ctx, PROTOCOLS, {"f": {"runsOn": setup}}))["protocols"]
        on[name] = sorted(p["name"] for p in found)
    assert on == {"prisma": ["Any setup", "Glioma MRI"], "slicer": ["Any setup"]}

    edited = (
        await run(ctx, UPDATE, {"input": {"id": scan["id"], "needsNoSetup": True}})
    )["updateProtocol"]
    assert edited["setupNeed"] is None
    assert len(edited["versions"]) == 2, "dropping the need is a new version"
