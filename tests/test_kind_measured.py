"""Kinds by measurement: measured or never, when last, and by how many entities."""

import datetime

import pytest
from kante.context import HttpContext

from core import models as core_models
from entity import models
from mikro_server.schema import schema
from tests import seed

ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
MENTION = """mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) { measurement { id } }
}"""
KINDS = """query K($f: EntityKindFilter, $o: [EntityKindOrder!]) {
  entityKinds(filters: $f, ordering: $o) { key lastMeasured entityCount }
}"""


async def _run(ctx: HttpContext, query: str, **variables: object) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def _entity(ctx: HttpContext, kind: str, name: str) -> str:
    made = await _run(
        ctx, ENTITY, input={"kindKey": kind, "kindCategory": "SPECIMEN", "name": name}
    )
    return made["createEntity"]["id"]


async def _measure(ctx: HttpContext, entity: str, year: int) -> None:
    stack = await seed.create_array_dataset(ctx, f"scan {entity}", axes=seed.ZYX_AXES)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=ctx.request.organization, coordinates={}
    )
    made = await _run(
        ctx,
        MENTION,
        input={
            "verb": "MEASURES",
            "entity": entity,
            "source": {"anchor": str(anchor.pk)},
        },
    )
    start = datetime.datetime(year, 1, 1, tzinfo=datetime.UTC)
    await models.Event.objects.filter(
        pk=made["createInstanceMention"]["measurement"]["id"]
    ).aupdate(start=start)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_kinds_by_when_they_were_measured(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    await _measure(ctx, await _entity(ctx, "Mouse", "m1"), 2025)
    await _entity(ctx, "Mouse", "m2")
    await _measure(ctx, await _entity(ctx, "Human", "sub-001"), 2026)
    for name in ("r1", "r2", "r3"):
        await _entity(ctx, "Rat", name)

    latest = [{"lastMeasured": "DESC"}]
    measured = (await _run(ctx, KINDS, f={"measured": True}, o=latest))["entityKinds"]
    assert [(k["key"].lower(), k["lastMeasured"][:4]) for k in measured] == [
        ("human", "2026"),
        ("mouse", "2025"),
    ]
    never = (await _run(ctx, KINDS, f={"measured": False}))["entityKinds"]
    assert [(k["key"].lower(), k["lastMeasured"]) for k in never] == [("rat", None)]

    everyone = (await _run(ctx, KINDS, o=latest))["entityKinds"]
    assert everyone[-1]["key"].lower() == "rat", "never measured sorts last"
    most = (await _run(ctx, KINDS, o=[{"entityCount": "DESC"}]))["entityKinds"]
    assert [(k["key"].lower(), k["entityCount"]) for k in most] == [
        ("rat", 3),
        ("mouse", 2),
        ("human", 1),
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_undated_data_is_dated_while_it_is_linked(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = await _entity(ctx, "Mouse", "Mouse 1")
    stack = await seed.create_array_dataset(ctx, "undated", axes=seed.ZYX_AXES)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=ctx.request.organization, coordinates={}
    )
    link = {
        "verb": "MEASURES",
        "entity": mouse,
        "source": {"anchor": str(anchor.pk)},
        "start": "2026-03-01T09:00:00Z",
    }

    made = await _run(ctx, MENTION, input=link)

    event = await models.Event.objects.aget(
        pk=made["createInstanceMention"]["measurement"]["id"]
    )
    assert event.start == datetime.datetime(2026, 3, 1, 9, tzinfo=datetime.UTC)
    again = await schema.execute(
        MENTION, context_value=ctx, variable_values={"input": link}
    )
    assert again.errors and f"measurement {event.pk} already" in str(again.errors[0]), (
        "a measurement has it: its time is changed there"
    )
