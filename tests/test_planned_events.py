"""The lab calendar: plans timed after a birth and each other, done by recording their event, booked on a setup."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
EVENT = "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
DELETE = "mutation D($input: DeleteEventInput!) { deleteEvent(input: $input) }"
SETUP = "mutation S($input: CreateSetupInput!) { createSetup(input: $input) { id } }"
PLAN = """
mutation C($input: CreatePlannedEventInput!) {
  createPlannedEvent(input: $input) { id start series conflicts { id } }
}
"""
STATUS = "mutation T($input: SetPlannedEventStatusInput!) { setPlannedEventStatus(input: $input) { status reason } }"
KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
READ = "query R($id: ID!) { plannedEvent(id: $id) { start status event { id } } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def plan(ctx: HttpContext, **given: object) -> list[dict]:
    return (await run(ctx, PLAN, {"input": given}))["createPlannedEvent"]


async def test_plans_follow_a_birth_and_move_when_one_is_done_late(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = {"kindKey": "Mouse", "kindCategory": "SPECIMEN", "name": "M1"}
    mouse_id = (await run(ctx, ENTITY, {"input": mouse}))["createEntity"]["id"]
    birth = {
        "category": "OCCURRENCE",
        "name": "Birth",
        "start": "2027-01-01T00:00:00Z",
        "participants": [{"role": "pup", "entity": mouse_id}],
    }
    birth_id = (await run(ctx, EVENT, {"input": birth}))["recordEvent"]["id"]
    roles = [{"key": "animal", "direction": "THROUGH", "min": 1}]
    protocol = {"name": "Perfusion", "roles": roles}
    perfusion = (await run(ctx, PROTOCOL, {"input": protocol}))["createProtocol"]["id"]

    target = [{"role": "animal", "entity": mouse_id}]
    (at_p60,) = await plan(
        ctx, protocol=perfusion, afterEvent=birth_id, offsetDays=60, participants=target
    )
    assert at_p60["start"].startswith("2027-03-02")
    (next_day,) = await plan(
        ctx, category="OCCURRENCE", name="Check", afterPlan=at_p60["id"], offsetDays=1
    )
    assert next_day["start"].startswith("2027-03-03")
    assert "no role `brain`" in await refused(
        ctx,
        PLAN,
        {
            "input": {
                "protocol": perfusion,
                "start": "2027-03-02T00:00:00Z",
                "participants": [{"role": "brain", "entity": mouse_id}],
            }
        },
    )

    # Done two days late: the plan is DONE and the one after it moves with it.
    done = {
        "protocol": perfusion,
        "start": "2027-03-04T09:00:00Z",
        "plan": at_p60["id"],
        "participants": target,
    }
    event_id = (await run(ctx, EVENT, {"input": done}))["recordEvent"]["id"]
    read = (await run(ctx, READ, {"id": at_p60["id"]}))["plannedEvent"]
    assert read["status"] == "DONE" and read["event"] == {"id": event_id}
    moved = (await run(ctx, READ, {"id": next_day["id"]}))["plannedEvent"]
    assert moved["start"].startswith("2027-03-05T09:00")
    assert "not still to do" in await refused(ctx, EVENT, {"input": done})

    # Its time corrected afterwards: the plan after it moves again.
    fix = "mutation U($input: UpdateEventInput!) { updateEvent(input: $input) { id } }"
    moved_back = {"id": event_id, "start": "2027-03-03T09:00:00Z"}
    await run(ctx, fix, {"input": moved_back})
    moved = (await run(ctx, READ, {"id": next_day["id"]}))["plannedEvent"]
    assert moved["start"].startswith("2027-03-04T09:00")

    # Its event deleted, the plan is still to do.
    await run(ctx, DELETE, {"input": {"id": event_id}})
    read = (await run(ctx, READ, {"id": at_p60["id"]}))["plannedEvent"]
    assert read["status"] == "PLANNED" and read["event"] is None

    skipped = {"id": next_day["id"], "status": "SKIPPED", "reason": "cage flooded"}
    assert (await run(ctx, STATUS, {"input": skipped}))["setPlannedEventStatus"] == {
        "status": "SKIPPED",
        "reason": "cage flooded",
    }


async def test_a_repeat_is_a_series_and_a_double_booking_a_warning(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    weekly = await plan(
        ctx,
        category="OCCURRENCE",
        name="Cage check",
        start="2027-01-04T09:00:00Z",
        everyDays=7,
        count=3,
    )
    assert [p["start"][:10] for p in weekly] == [
        "2027-01-04",
        "2027-01-11",
        "2027-01-18",
    ]
    assert len({p["series"] for p in weekly}) == 1

    confocal = (await run(ctx, SETUP, {"input": {"name": "LSM 980"}}))["createSetup"][
        "id"
    ]
    booked = {"category": "MEASUREMENT", "setup": confocal}
    (first,) = await plan(
        ctx, start="2027-02-01T09:00:00Z", end="2027-02-01T12:00:00Z", **booked
    )
    (second,) = await plan(ctx, start="2027-02-01T11:00:00Z", **booked)
    assert second["conflicts"] == [{"id": first["id"]}]

    late = await run(
        ctx, "query { plannedEvents(filters: {overdue: true}) { id } }", {}
    )
    assert late["plannedEvents"] == [], "nothing planned is past yet"
    past = {"category": "OCCURRENCE", "name": "Old", "start": "2020-01-01T00:00:00Z"}
    (old,) = await plan(ctx, **past)
    late = await run(
        ctx, "query { plannedEvents(filters: {overdue: true}) { id } }", {}
    )
    assert late["plannedEvents"] == [{"id": old["id"]}]


async def test_a_schedule_plans_each_mouses_experiment_from_its_birth(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse_kind = {"key": "Mouse", "category": "SPECIMEN"}
    await run(ctx, KIND, {"input": mouse_kind})
    birth = {
        "category": "OCCURRENCE",
        "name": "Birth",
        "start": "2027-01-01T00:00:00Z",
        "participants": [{"role": "pup", "kindKey": "Mouse", "name": "M2"}],
    }
    await run(ctx, EVENT, {"input": birth})
    find = 'query { entities(filters: {search: "M2"}) { id } }'
    (pup,) = (await run(ctx, find, {}))["entities"]
    mouse_id = pup["id"]
    roles = [{"key": "animal", "direction": "THROUGH", "min": 1}]
    protocol = {"name": "Perfusion", "roles": roles}
    perfusion = (await run(ctx, PROTOCOL, {"input": protocol}))["createProtocol"]["id"]
    slice_kind = (
        await run(ctx, KIND, {"input": {"key": "Slice", "category": "SPECIMEN"}})
    )["ensureEntityKind"]["id"]
    steps = [
        {
            "key": "perfuse",
            "protocol": perfusion,
            "offsetDays": 60,
            "participants": [{"role": "animal", "subject": True}],
        },
        {
            "key": "section",
            "category": "OCCURRENCE",
            "name": "Sectioning",
            "after": "perfuse",
            "offsetDays": 1,
            "participants": [{"role": "slice", "kind": slice_kind, "count": 4}],
        },
        {
            "key": "image",
            "category": "MEASUREMENT",
            "after": "section",
            "offsetDays": 2,
        },
    ]
    make = "mutation M($input: CreateScheduleTemplateInput!) { createScheduleTemplate(input: $input) { id } }"
    wrong = {"name": "AIS", "steps": [{**steps[1], "after": "nothing"}]}
    assert "no earlier step" in await refused(ctx, make, {"input": wrong})
    template = (await run(ctx, make, {"input": {"name": "AIS", "steps": steps}}))[
        "createScheduleTemplate"
    ]["id"]

    apply = "mutation A($input: ApplyScheduleInput!) { applySchedule(input: $input) { start participants { count entity { id } } } }"
    plans = (
        await run(ctx, apply, {"input": {"template": template, "entities": [mouse_id]}})
    )["applySchedule"]
    assert [p["start"][:10] for p in plans] == [
        "2027-03-02",
        "2027-03-03",
        "2027-03-05",
    ]
    assert plans[0]["participants"] == [{"count": 1, "entity": {"id": mouse_id}}]
    assert plans[1]["participants"] == [{"count": 4, "entity": None}]
