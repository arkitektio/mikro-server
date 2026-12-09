"""Behaviours that give each of a kind's entities a field: EXPIRES (an expiry date) and CARRIES
(kinds of its own, which channel labelling counts as part of the sample); and the implicit
`applied` role, which takes any kind."""

import importlib

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
UPDATE_KIND = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { behaviours { type perEntity } } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id expiresOn carries { key } } }"
UPDATE = "mutation U($input: UpdateEntityInput!) { updateEntity(input: $input) { expiresOn carries { key } } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordProtocolEventInput!) { recordProtocolEvent(input: $input) { id } }"
INSTANCE = "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }"
LABELLING = """
query R($d: ID!) {
  channelLabelling(dataset: $d) {
    channels { fluorophores { kind { key } } shows { kind { key } path { key } } }
  }
}
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def kind(ctx: HttpContext, key: str, **facts: object) -> str:
    return (await run(ctx, KIND, {"input": {"key": key, **facts}}))["ensureEntityKind"][
        "id"
    ]


async def test_an_expiring_kind_gives_its_lots_a_date_to_list_them_by(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    aav = await kind(ctx, "AAV", category="REAGENT", behaviours=[{"expires": True}])
    await kind(ctx, "Mouse")
    early = {"kindKey": "AAV", "name": "Lot 1", "expiresOn": "2027-01-15"}
    late = {"kindKey": "AAV", "name": "Lot 2", "expiresOn": "2027-06-01"}
    for lot in (late, early):
        made = (await run(ctx, ENTITY, {"input": lot}))["createEntity"]
        assert made["expiresOn"] == lot["expiresOn"]
    never = {"kindKey": "AAV", "name": "Lot 3"}
    await run(ctx, ENTITY, {"input": never})

    mouse = {"kindKey": "Mouse", "name": "M1", "expiresOn": "2027-01-01"}
    assert "Mouse does not expire" in await refused(ctx, ENTITY, {"input": mouse})

    soon = """
    query S($before: Date!) {
      entities(filters: {expiresBefore: $before}, ordering: [{expiresOn: ASC}]) { name expiresOn }
    }
    """
    listed = (await run(ctx, soon, {"before": "2027-03-01"}))["entities"]
    assert listed == [{"name": "Lot 1", "expiresOn": "2027-01-15"}]

    assert "clear them before it stops expiring" in await refused(
        ctx, UPDATE_KIND, {"input": {"id": aav, "behaviours": []}}
    )


async def test_an_expiry_is_changed_and_cleared(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    await kind(ctx, "AAV", behaviours=[{"expires": True}])
    lot = {"kindKey": "AAV", "name": "Lot 1", "expiresOn": "2027-01-15"}
    lot_id = (await run(ctx, ENTITY, {"input": lot}))["createEntity"]["id"]
    renamed = {"id": lot_id, "name": "Lot 1b"}
    kept = (await run(ctx, UPDATE, {"input": renamed}))["updateEntity"]
    assert kept["expiresOn"] == "2027-01-15", "an update leaving it out keeps it"
    cleared = await run(ctx, UPDATE, {"input": {"id": lot_id, "expiresOn": None}})
    assert cleared["updateEntity"]["expiresOn"] is None


async def test_a_carried_reporter_shows_in_its_slices_channels(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    yfp = await kind(
        ctx,
        "YFP",
        behaviours=[{"fluoresces": {"excitation": "514 nm", "emission": "527 nm"}}],
    )
    mouse_kind = await kind(ctx, "Mouse", behaviours=[{"carries": True}])
    behaviours = (
        await run(
            ctx,
            "query Q($id: ID!) { entityKind(id: $id) { behaviours { type perEntity } } }",
            {"id": mouse_kind},
        )
    )["entityKind"]["behaviours"]
    assert behaviours == [{"type": "CARRIES", "perEntity": True}]

    mouse = {"kindKey": "Mouse", "name": "Mouse 7", "carries": [yfp]}
    made = (await run(ctx, ENTITY, {"input": mouse}))["createEntity"]
    assert made["carries"] == [{"key": "YFP"}]
    slice_ = {"kindKey": "Slice", "name": "Slice 3", "partOf": made["id"]}
    slice_id = (await run(ctx, ENTITY, {"input": slice_}))["createEntity"]["id"]
    sliced = {"kindKey": "Slice", "name": "Slice 4", "carries": [yfp]}
    assert "Slice carries nothing of its own" in await refused(
        ctx, ENTITY, {"input": sliced}
    )

    carriers = "query C($k: ID!) { entities(filters: {carries: $k}) { name } }"
    assert (await run(ctx, carriers, {"k": yfp}))["entities"] == [{"name": "Mouse 7"}]

    stack = await seed.create_array_dataset(ctx, "reporter", shapes=[[1, 8, 8]])
    org = ctx.request.organization
    whole = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=org, coordinates={}
    )
    c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=org, coordinates={"c": 0}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=c0, state={"channel": {"excitation": 514_000, "emission": 527_000}}
    )
    measured = {
        "verb": "MEASURES",
        "entity": slice_id,
        "source": {"anchor": str(whole.pk)},
    }
    await run(ctx, INSTANCE, {"input": measured})

    channel = (await run(ctx, LABELLING, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ][0]
    assert channel["fluorophores"] == [{"kind": {"key": "YFP"}}]
    assert channel["shows"] == [{"kind": {"key": "Mouse"}, "path": [{"key": "YFP"}]}], (
        "the slice is part of a mouse carrying YFP: the mouse shows itself"
    )

    cleared = await run(ctx, UPDATE, {"input": {"id": made["id"], "carries": []}})
    assert cleared["updateEntity"]["carries"] == []
    channel = (await run(ctx, LABELLING, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ][0]
    assert channel["fluorophores"] == []


async def test_the_implicit_role_applies_any_kind(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse_kind = await kind(ctx, "Mouse")
    await kind(ctx, "HEK293", category="SUBJECT")
    await kind(ctx, "Ketamine", category="REAGENT")
    transplant = {
        "name": "Transplant",
        "roles": [{"key": "host", "kinds": [mouse_kind], "min": 1}],
    }
    proto = (await run(ctx, PROTOCOL, {"input": transplant}))["createProtocol"]["id"]

    async def entity(kind_key: str, name: str) -> str:
        data = await run(ctx, ENTITY, {"input": {"kindKey": kind_key, "name": name}})
        return data["createEntity"]["id"]

    host, cells, drug = (
        await entity("Mouse", "M1"),
        await entity("HEK293", "P12"),
        await entity("Ketamine", "Lot 1"),
    )
    event = {
        "protocol": proto,
        "start": "2026-12-01T09:00:00Z",
        "participants": [
            {"role": "host", "entity": host},
            {"role": "applied", "entity": cells},
        ],
    }
    await run(ctx, EVENT, {"input": event})

    playable = "query P($e: ID!) { protocols(filters: {playableBy: $e}) { name } }"
    assert (await run(ctx, playable, {"e": drug}))["protocols"] == [
        {"name": "Transplant"}
    ], "a REAGENT kind is offered the implicit role"
    assert (await run(ctx, playable, {"e": cells}))["protocols"] == [], (
        "anything can be applied, but only reagents are offered it"
    )


async def test_the_migration_renames_only_the_implicit_role(
    authenticated_context: HttpContext,
) -> None:
    from asgiref.sync import sync_to_async
    from django.apps import apps

    from entity import models

    ctx = authenticated_context
    mouse_kind = await kind(ctx, "Mouse")
    mouse = (await run(ctx, ENTITY, {"input": {"kindKey": "Mouse", "name": "M1"}}))[
        "createEntity"
    ]["id"]
    bare = {"name": "Injection", "roles": [{"key": "subject", "kinds": [mouse_kind]}]}
    own = {"name": "Staining", "roles": [{"key": "reagent", "kinds": [mouse_kind]}]}
    bare_id = (await run(ctx, PROTOCOL, {"input": bare}))["createProtocol"]["id"]
    own_id = (await run(ctx, PROTOCOL, {"input": own}))["createProtocol"]["id"]

    def recorded_before() -> tuple[int, int]:
        """Two participations keyed `reagent`, as before the rename: one implicit, one declared."""
        out = []
        for protocol in (bare_id, own_id):
            event = models.ProtocolEvent.objects.create(
                organization=ctx.request.organization,
                protocol_id=protocol,
                start="2026-12-01T09:00:00Z",
            )
            out.append(
                models.Participant.objects.create(
                    organization=ctx.request.organization,
                    event=event,
                    entity_id=mouse,
                    role="reagent",
                ).pk
            )
        return out[0], out[1]

    implicit, declared = await sync_to_async(recorded_before)()
    migration = importlib.import_module("entity.migrations.0018_implicit_role_applied")
    await sync_to_async(migration.to_applied)(apps, None)

    def roles() -> list[str]:
        return [
            models.Participant.objects.get(pk=pk).role for pk in (implicit, declared)
        ]

    assert await sync_to_async(roles)() == ["applied", "reagent"]
