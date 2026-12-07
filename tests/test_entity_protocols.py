"""Entities and protocols (RFC-13): what is inherited down `part_of`, which verb takes which source, what data reads of its measurement, and which protocol version an event followed."""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordProtocolEventInput!) { recordProtocolEvent(input: $input) { id } }"
UNDERWENT = """
query U($p: ID!, $inherited: Boolean!) {
  entities(filters: {underwent: {protocol: $p, inherited: $inherited}}) { name }
}
"""
MENTION = """
mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id verb } }
"""


async def test_a_protocol_is_inherited_down_part_of_until_it_is_retracted(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context

    async def entity(kind: str, name: str, part_of: str | None = None) -> str:
        data = await run(
            ctx, ENTITY, {"input": {"kindKey": kind, "name": name, "partOf": part_of}}
        )
        return data["createEntity"]["id"]

    mouse = await entity("Animal", "Mouse 7")
    slice_ = await entity("Slice", "Slice 3", mouse)
    await entity("Cell", "Cell 12", slice_)

    inject = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Injection",
                    "roles": [
                        {"key": "subject", "kinds": ["Animal"], "min": 1, "max": 1}
                    ],
                }
            },
        )
    )["createProtocol"]["id"]
    event = (
        await run(
            ctx,
            EVENT,
            {
                "input": {
                    "protocol": inject,
                    "start": "2026-10-01T09:00:00Z",
                    "participants": [{"role": "subject", "entity": mouse}],
                }
            },
        )
    )["recordProtocolEvent"]["id"]

    names = lambda data: sorted(e["name"] for e in data["entities"])  # noqa: E731
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": True})) == [
        "Cell 12",
        "Mouse 7",
        "Slice 3",
    ]
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": False})) == [
        "Mouse 7"
    ]

    await run(
        ctx,
        EVENT,
        {
            "input": {
                "protocol": inject,
                "start": "2026-10-01T09:00:00Z",
                "supersedes": event,
                "retracts": True,
            }
        },
    )
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": True})) == []


async def test_a_verb_takes_only_its_sources(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=raw, organization=ctx.request.organization, coordinates={}
    )
    mouse = (
        await run(ctx, ENTITY, {"input": {"kindKey": "Animal", "name": "Mouse 7"}})
    )["createEntity"]["id"]

    source = {"anchor": str(anchor.pk)}
    measured = await run(
        ctx, MENTION, {"input": {"verb": "MEASURES", "entity": mouse, "source": source}}
    )
    assert measured["createInstanceMention"]["verb"] == "MEASURES"

    result = await schema.execute(
        MENTION,
        context_value=ctx,
        variable_values={"input": {"verb": "MARKS", "entity": mouse, "source": source}},
    )
    assert result.errors and "MARKS is said from" in result.errors[0].message


PROJECT = """
mutation C($input: CreateProjectInput!) { createProject(input: $input) { id } }
"""
IN_PROJECT = """
query Q($p: ID!, $inherited: Boolean!, $e: ID!) {
  entities(filters: {project: {project: $p, inherited: $inherited}}) { name }
  projects(filters: {entity: $e}) { id }
}
"""


async def test_a_project_holds_its_members_parts(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context

    async def entity(kind: str, name: str, part_of: str | None = None) -> str:
        data = await run(
            ctx, ENTITY, {"input": {"kindKey": kind, "name": name, "partOf": part_of}}
        )
        return data["createEntity"]["id"]

    mouse = await entity("Animal", "Mouse 7")
    slice_ = await entity("Slice", "Slice 3", mouse)
    await entity("Animal", "Mouse 8")
    project = (
        await run(ctx, PROJECT, {"input": {"name": "AIS", "entities": [mouse]}})
    )["createProject"]["id"]

    names = lambda data: sorted(e["name"] for e in data["entities"])  # noqa: E731
    inherited = await run(
        ctx, IN_PROJECT, {"p": project, "inherited": True, "e": slice_}
    )
    assert names(inherited) == ["Mouse 7", "Slice 3"]
    assert inherited["projects"] == [{"id": project}]
    direct = await run(ctx, IN_PROJECT, {"p": project, "inherited": False, "e": slice_})
    assert names(direct) == ["Mouse 7"]


MEASURE = """
mutation R($input: RecordMeasurementInput!) {
  recordMeasurement(input: $input) { id measured { region { key category } } }
}
"""
MEASUREMENTS = """
query M($e: ID!) {
  entity(id: $e) { measurements(parts: true) { id start } }
  instanceMentions(filters: {within: $e}) { acquiredAt measurement { id } }
}
"""


async def test_data_reads_its_measurement_as_last_corrected(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=raw, organization=ctx.request.organization, coordinates={}
    )
    mouse = (
        await run(ctx, ENTITY, {"input": {"kindKey": "Animal", "name": "Mouse 7"}})
    )["createEntity"]["id"]
    slice_ = (
        await run(
            ctx,
            ENTITY,
            {"input": {"kindKey": "Slice", "name": "Slice 3", "partOf": mouse}},
        )
    )["createEntity"]["id"]

    recorded = (
        await run(
            ctx,
            MEASURE,
            {
                "input": {
                    "name": "Confocal",
                    "start": "2026-11-04T10:00:00Z",
                    "measured": [
                        {
                            "source": {"anchor": str(anchor.pk)},
                            "entity": slice_,
                            "regionKey": "Hippocampus",
                        }
                    ],
                }
            },
        )
    )["recordMeasurement"]
    assert recorded["measured"] == [
        {"region": {"key": "Hippocampus", "category": "REGION"}}
    ]
    corrected = (
        await run(
            ctx,
            MEASURE,
            {"input": {"start": "2026-11-05T10:00:00Z", "supersedes": recorded["id"]}},
        )
    )["recordMeasurement"]["id"]

    seen = await run(ctx, MEASUREMENTS, {"e": mouse})
    assert [m["id"] for m in seen["entity"]["measurements"]] == [corrected]
    (mention,) = seen["instanceMentions"]
    assert mention["measurement"] == {"id": corrected}
    assert mention["acquiredAt"].startswith("2026-11-05")


async def test_an_event_reads_the_protocol_version_it_followed(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = (
        await run(ctx, ENTITY, {"input": {"kindKey": "Animal", "name": "Mouse 7"}})
    )["createEntity"]["id"]
    virus = (
        await run(
            ctx,
            "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }",
            {"input": {"key": "AAV", "category": "REAGENT"}},
        )
    )["ensureEntityKind"]["id"]
    lot = (await run(ctx, ENTITY, {"input": {"kind": virus, "name": "AAV lot 7"}}))[
        "createEntity"
    ]["id"]
    roles = [
        {"key": "subject", "kinds": ["Animal"], "min": 1, "max": 1},
        {"key": "virus", "categories": ["REAGENT"], "min": 1, "max": 1},
    ]
    inject = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Injection",
                    "roles": roles,
                    "parameters": [{"key": "volume", "type": "FLOAT", "unit": "µl"}],
                }
            },
        )
    )["createProtocol"]["id"]
    participants = [
        {"role": "subject", "entity": mouse},
        {"role": "virus", "entity": lot},
    ]
    event = (
        await run(
            ctx,
            EVENT,
            {
                "input": {
                    "protocol": inject,
                    "start": "2026-11-03T10:00:00Z",
                    "parameters": {"volume": 1.0},
                    "participants": participants,
                }
            },
        )
    )["recordProtocolEvent"]["id"]

    await run(
        ctx,
        "mutation U($input: UpdateProtocolInput!) { updateProtocol(input: $input) { id } }",
        {
            "input": {
                "id": inject,
                "parameters": [{"key": "dose", "type": "FLOAT", "unit": "µl"}],
                "change": "volume is dose",
            }
        },
    )
    correction = (
        await run(
            ctx,
            EVENT,
            {
                "input": {
                    "protocol": inject,
                    "start": "2026-11-04T10:00:00Z",
                    "parameters": {"volume": 2.0},
                    "participants": participants,
                    "supersedes": event,
                }
            },
        )
    )["recordProtocolEvent"]["id"]

    seen = await run(
        ctx,
        """query Q($p: ID!, $e: ID!) {
          protocol(id: $p) { versions { number change } }
          protocolEvent(id: $e) { protocolVersion { number parameters { key } } }
        }""",
        {"p": inject, "e": correction},
    )
    assert seen["protocol"]["versions"] == [
        {"number": 2, "change": "volume is dose"},
        {"number": 1, "change": None},
    ]
    assert seen["protocolEvent"]["protocolVersion"] == {
        "number": 1,
        "parameters": [{"key": "volume"}],
    }
