"""Behaviours the same for every entity of a kind, or different for each (then a column holds each
one's own: an expiry day, the kinds it bears); columns taken away are archived, not lost; and the
implicit `applied` role, which takes any kind."""

import importlib

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
UPDATE_KIND = """
mutation U($input: UpdateEntityKindInput!) {
  updateEntityKind(input: $input) {
    attributes { key type } archivedAttributes { key type }
    behaviours { type perEntity attribute expiresOn }
  }
}
"""
DELETE_COLUMN = """
mutation D($input: DeleteKindAttributeInput!) {
  deleteKindAttribute(input: $input) { archivedAttributes { key } }
}
"""
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id expiresOn attributes } }"
UPDATE = "mutation U($input: UpdateEntityInput!) { updateEntity(input: $input) { expiresOn attributes } }"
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
SOON = """
query S($before: Date!) {
  entities(filters: {expiresBefore: $before}, ordering: [{expiresOn: ASC}]) { name expiresOn }
}
"""
EACH_EXPIRES = {"each": {"type": "EXPIRES"}}


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def kind(ctx: HttpContext, key: str, category: str, **facts: object) -> str:
    given = {"key": key, "category": category, **facts}
    return (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]


async def test_each_lot_expires_on_its_own_day_in_the_column_its_kind_marks(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    aav = await kind(ctx, "AAV", category="REAGENT", behaviours=[EACH_EXPIRES])
    columns = await run(ctx, UPDATE_KIND, {"input": {"id": aav}})
    assert columns["updateEntityKind"]["attributes"] == [
        {"key": "expires_on", "type": "DATE"}
    ], "an expiry different for each lot declares its column"
    assert columns["updateEntityKind"]["behaviours"] == [
        {
            "type": "EXPIRES",
            "perEntity": True,
            "attribute": "expires_on",
            "expiresOn": None,
        }
    ]
    for name, day in (("Lot 2", "2027-06-01"), ("Lot 1", "2027-01-15")):
        lot = {"kindKey": "AAV", "name": name, "attributes": {"expires_on": day}}
        assert (await run(ctx, ENTITY, {"input": lot}))["createEntity"][
            "expiresOn"
        ] == day
    await run(ctx, ENTITY, {"input": {"kindKey": "AAV", "name": "Lot 3"}})

    # A kind whose every one expires on one day: its entities list by that day.
    await kind(ctx, "Buffer", "REAGENT", behaviours=[{"expires": "2027-02-01"}])
    await run(ctx, ENTITY, {"input": {"kindKey": "Buffer", "name": "PBS"}})
    await kind(ctx, "Mouse", "SPECIMEN")
    await run(ctx, ENTITY, {"input": {"kindKey": "Mouse", "name": "M1"}})

    listed = (await run(ctx, SOON, {"before": "2027-03-01"}))["entities"]
    assert listed == [
        {"name": "Lot 1", "expiresOn": "2027-01-15"},
        {"name": "PBS", "expiresOn": "2027-02-01"},
    ]

    # Taking the behaviour away leaves the column and its values; archiving the column needs both.
    assert "take that behaviour away before archiving it" in await refused(
        ctx, UPDATE_KIND, {"input": {"id": aav, "attributes": []}}
    )
    dropped = await run(
        ctx, UPDATE_KIND, {"input": {"id": aav, "attributes": [], "behaviours": []}}
    )
    assert dropped["updateEntityKind"]["archivedAttributes"] == [
        {"key": "expires_on", "type": "DATE"}
    ]
    assert (await run(ctx, SOON, {"before": "2027-03-01"}))["entities"] == [
        {"name": "PBS", "expiresOn": "2027-02-01"}
    ]


async def test_an_existing_column_can_be_marked_and_a_wrong_one_is_refused(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    lot = await kind(
        ctx,
        "Antibody",
        "REAGENT",
        attributes=[
            {"key": "best_before", "type": "DATE"},
            {"key": "clone", "type": "STRING"},
        ],
    )
    assert "`clone` is a STRING" in await refused(
        ctx,
        UPDATE_KIND,
        {
            "input": {
                "id": lot,
                "behaviours": [{"each": {"type": "EXPIRES", "attribute": "clone"}}],
            }
        },
    )
    marked = await run(
        ctx,
        UPDATE_KIND,
        {
            "input": {
                "id": lot,
                "behaviours": [
                    {"each": {"type": "EXPIRES", "attribute": "best_before"}}
                ],
            }
        },
    )
    assert [a["key"] for a in marked["updateEntityKind"]["attributes"]] == [
        "best_before",
        "clone",
    ], "no new column when one is named"
    made = {
        "kindKey": "Antibody",
        "name": "Lot 7",
        "attributes": {"best_before": "2027-04-01"},
    }
    assert (await run(ctx, ENTITY, {"input": made}))["createEntity"][
        "expiresOn"
    ] == "2027-04-01"


async def test_an_archived_column_keeps_its_values_until_an_admin_deletes_it(
    authenticated_context: HttpContext, editor_context: HttpContext
) -> None:
    ctx = authenticated_context
    mouse = await kind(
        ctx, "Mouse", "SPECIMEN", attributes=[{"key": "genotype", "type": "STRING"}]
    )
    m1 = {"kindKey": "Mouse", "name": "M1", "attributes": {"genotype": "KO"}}
    m1_id = (await run(ctx, ENTITY, {"input": m1}))["createEntity"]["id"]

    archived = await run(ctx, UPDATE_KIND, {"input": {"id": mouse, "attributes": []}})
    assert archived["updateEntityKind"]["archivedAttributes"] == [
        {"key": "genotype", "type": "STRING"}
    ]
    read = "query R($id: ID!) { entity(id: $id) { attributes } }"
    assert (await run(ctx, read, {"id": m1_id}))["entity"]["attributes"] == {
        "genotype": "KO"
    }, "its values stay"
    assert "declares no attribute genotype" in await refused(
        ctx, UPDATE, {"input": {"id": m1_id, "attributes": {"genotype": "WT"}}}
    )
    assert "its type stays" in await refused(
        ctx,
        UPDATE_KIND,
        {"input": {"id": mouse, "attributes": [{"key": "genotype", "type": "INT"}]}},
    )
    restored = await run(
        ctx,
        UPDATE_KIND,
        {"input": {"id": mouse, "attributes": [{"key": "genotype", "type": "STRING"}]}},
    )
    assert restored["updateEntityKind"]["archivedAttributes"] == []

    await run(ctx, UPDATE_KIND, {"input": {"id": mouse, "attributes": []}})
    delete = {"input": {"kind": mouse, "key": "genotype"}}
    assert (
        await schema.execute(
            DELETE_COLUMN, context_value=editor_context, variable_values=delete
        )
    ).errors, "only an admin deletes a column"
    gone = await run(ctx, DELETE_COLUMN, delete)
    assert gone["deleteKindAttribute"]["archivedAttributes"] == []
    assert (await run(ctx, read, {"id": m1_id}))["entity"]["attributes"] == {}


async def test_a_reporter_each_mouse_bears_of_its_own_shows_in_its_slices_channels(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    yfp = await kind(
        ctx,
        "YFP",
        "STRUCTURE",
        behaviours=[{"fluoresces": {"excitation": "514 nm", "emission": "527 nm"}}],
    )
    mouse_kind = await kind(
        ctx, "Mouse", "SPECIMEN", behaviours=[{"each": {"type": "BEARS"}}]
    )
    mouse = {"kindKey": "Mouse", "name": "Mouse 7", "attributes": {"bears": [yfp]}}
    made = (await run(ctx, ENTITY, {"input": mouse}))["createEntity"]
    assert made["attributes"] == {"bears": [yfp]}
    assert "cannot name its own kind" in await refused(
        ctx,
        ENTITY,
        {
            "input": {
                "kindKey": "Mouse",
                "name": "M8",
                "attributes": {"bears": [mouse_kind]},
            }
        },
    )
    await kind(ctx, "Slice", category="SPECIMEN")
    slice_ = {"kindKey": "Slice", "name": "Slice 3", "partOf": made["id"]}
    slice_id = (await run(ctx, ENTITY, {"input": slice_}))["createEntity"]["id"]

    bearers = "query C($k: ID!) { entities(filters: {bears: $k}) { name } }"
    assert (await run(ctx, bearers, {"k": yfp}))["entities"] == [{"name": "Mouse 7"}]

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
        "the slice is part of a mouse bearing YFP: the mouse shows itself"
    )

    cleared = await run(
        ctx, UPDATE, {"input": {"id": made["id"], "attributes": {"bears": None}}}
    )
    assert cleared["updateEntity"]["attributes"] == {}
    channel = (await run(ctx, LABELLING, {"d": str(stack.pk)}))["channelLabelling"][
        "channels"
    ][0]
    assert channel["fluorophores"] == []


async def test_the_implicit_role_applies_any_kind(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse_kind = await kind(ctx, "Mouse", "SPECIMEN")
    await kind(ctx, "HEK293", category="SPECIMEN")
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
    mouse_kind = await kind(ctx, "Mouse", "SPECIMEN")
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
