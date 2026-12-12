"""Entities and protocols (RFC-13): what is inherited down `part_of`, what may be measured and from what, what data reads of its measurement, and which protocol version an event followed."""

import datetime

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


async def kind_id(ctx: HttpContext, key: str, category: str) -> str:
    """A kind's id: a protocol or a design names kinds by id."""
    query = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
    given = {"key": key, "category": category}
    return (await run(ctx, query, {"input": given}))["ensureEntityKind"]["id"]


ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
ANIMAL = {"kindKey": "Animal", "kindCategory": "SPECIMEN"}
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
UPDATE_EVENT = (
    "mutation V($input: UpdateEventInput!) { updateEvent(input: $input) { id } }"
)
DELETE_EVENT = "mutation D($id: ID!) { deleteEvent(input: {id: $id}) }"
UNDERWENT = """
query U($p: ID!, $inherited: Boolean!) {
  entities(filters: {underwent: {protocol: $p, inherited: $inherited}}) { name }
}
"""
MENTION = """
mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id verb } }
"""


async def test_a_protocol_is_inherited_down_part_of_until_its_event_is_deleted(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context

    async def entity(kind: str, name: str, part_of: str | None = None) -> str:
        made = {"kindKey": kind, "kindCategory": categories[kind], "name": name}
        data = await run(ctx, ENTITY, {"input": {**made, "partOf": part_of}})
        return data["createEntity"]["id"]

    categories = {"Animal": "SPECIMEN", "Slice": "SPECIMEN", "Cell": "STRUCTURE"}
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
                        {
                            "key": "subject",
                            "kinds": [await kind_id(ctx, "Animal", "SPECIMEN")],
                            "min": 1,
                            "max": 1,
                        }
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
    )["recordEvent"]["id"]

    names = lambda data: sorted(e["name"] for e in data["entities"])  # noqa: E731
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": True})) == [
        "Cell 12",
        "Mouse 7",
        "Slice 3",
    ]
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": False})) == [
        "Mouse 7"
    ]

    # Moved in time: the edit keeps its participants.
    moved = {"id": event, "start": "2026-10-02T09:00:00Z"}
    await run(ctx, UPDATE_EVENT, {"input": moved})
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": False})) == [
        "Mouse 7"
    ]

    await run(ctx, DELETE_EVENT, {"id": event})
    assert names(await run(ctx, UNDERWENT, {"p": inject, "inherited": True})) == []


TIMED = (
    "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id start } }"
)
EDIT = """
mutation V($input: UpdateEventInput!) {
  updateEvent(input: $input) { id start note revision versions { change start note } }
}
"""


async def test_an_event_is_edited_in_place_and_its_history_keeps_it(
    authenticated_context: HttpContext,
) -> None:
    """Left out, a start is unknown; an edit keeps what it leaves out, null clears, a stale revision is refused."""
    ctx = authenticated_context
    mouse = (await run(ctx, ENTITY, {"input": {**ANIMAL, "name": "Mouse 9"}}))[
        "createEntity"
    ]["id"]
    stain = (
        await run(
            ctx,
            PROTOCOL,
            {"input": {"name": "Immunostaining", "roles": [{"key": "specimen"}]}},
        )
    )["createProtocol"]["id"]
    edit = lambda given: run(ctx, EDIT, {"input": given})  # noqa: E731

    undated = (
        await run(
            ctx,
            TIMED,
            {
                "input": {
                    "protocol": stain,
                    "participants": [{"role": "specimen", "entity": mouse}],
                }
            },
        )
    )["recordEvent"]
    assert undated["start"] is None
    event = undated["id"]
    dated = (await edit({"id": event, "revision": 1, "start": "2024-12-24T09:00:00Z"}))[
        "updateEvent"
    ]
    assert dated["id"] == event and dated["revision"] == 2
    assert "changed since you read it" in await refusal(
        ctx, EDIT, {"input": {"id": event, "revision": 1, "note": "faint"}}
    )
    kept = (await edit({"id": event, "note": "faint"}))["updateEvent"]
    assert kept["start"] == dated["start"]
    cleared = (await edit({"id": event, "start": None}))["updateEvent"]
    assert cleared["start"] is None
    assert [(v["change"], v["note"]) for v in cleared["versions"]] == [
        ("CREATED", None),
        ("CHANGED", None),
        ("CHANGED", "faint"),
        ("CHANGED", "faint"),
    ]


MEASURED = """
mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) { verb measurement { start } }
}
"""
SCALAR = (
    "mutation S($input: ScalarInput!) { createScalarDataset(input: $input) { id } }"
)


async def refusal(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors
    return result.errors[0].message


async def test_only_acquired_data_measures_and_only_a_specimen(
    authenticated_context: HttpContext,
) -> None:
    """Measured data is filed under a measurement over its acquisition window; a structure is only marked, and analysis output measures nothing."""
    ctx = authenticated_context
    org = ctx.request.organization
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=raw, organization=org, coordinates={}
    )
    taken = datetime.datetime(2026, 11, 4, 10, tzinfo=datetime.UTC)
    await core_models.AcquisitionWindow.objects.acreate(
        anchor=anchor, start=taken, end=taken
    )
    mouse = (await run(ctx, ENTITY, {"input": {**ANIMAL, "name": "Mouse 7"}}))[
        "createEntity"
    ]["id"]

    source = {"anchor": str(anchor.pk)}
    measured = await run(
        ctx,
        MEASURED,
        {"input": {"verb": "MEASURES", "entity": mouse, "source": source}},
    )
    assert measured["createInstanceMention"]["measurement"]["start"].startswith(
        "2026-11-04T10"
    )
    marks = {"verb": "MARKS", "entity": mouse, "source": source}
    assert "MARKS is said from" in await refusal(ctx, MENTION, {"input": marks})

    await kind_id(ctx, "Cell", "STRUCTURE")
    cell = (
        await run(
            ctx,
            ENTITY,
            {"input": {"kindKey": "Cell", "name": "Cell 1", "partOf": mouse}},
        )
    )["createEntity"]["id"]
    other = await core_models.CoordinateAnchor.objects.acreate(
        dataset=raw, organization=org, coordinates={"c": 0}
    )
    of_cell = {"verb": "MEASURES", "entity": cell, "source": {"anchor": str(other.pk)}}
    assert "only a SPECIMEN is measured" in await refusal(
        ctx, MENTION, {"input": of_cell}
    )

    length = {
        "key": "suite/length",
        "magnitude": 3,
        "unit": "µm",
        "derivedFrom": [{"kind": "DATASET", "dataset": str(raw.pk)}],
    }
    scalar = (await run(ctx, SCALAR, {"input": length}))["createScalarDataset"]["id"]
    of_scalar = {"verb": "MEASURES", "entity": mouse, "source": {"scalar": scalar}}
    assert "computed from other data" in await refusal(
        ctx, MENTION, {"input": of_scalar}
    )


MEASURE = """
mutation R($input: RecordEventInput!) {
  recordEvent(input: $input) { id }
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
    mouse = (await run(ctx, ENTITY, {"input": {**ANIMAL, "name": "Mouse 7"}}))[
        "createEntity"
    ]["id"]
    await kind_id(ctx, "Slice", "SPECIMEN")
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
                    "category": "MEASUREMENT",
                    "name": "Confocal",
                    "start": "2026-11-04T10:00:00Z",
                    "measured": [
                        {
                            "source": {"anchor": str(anchor.pk)},
                            "entity": slice_,
                        }
                    ],
                }
            },
        )
    )["recordEvent"]
    await run(
        ctx,
        "mutation U($input: UpdateEventInput!) { updateEvent(input: $input) { id } }",
        {"input": {"id": recorded["id"], "start": "2026-11-05T10:00:00Z"}},
    )

    seen = await run(ctx, MEASUREMENTS, {"e": mouse})
    assert [m["id"] for m in seen["entity"]["measurements"]] == [recorded["id"]]
    (mention,) = seen["instanceMentions"]
    assert mention["measurement"] == {"id": recorded["id"]}
    assert mention["acquiredAt"].startswith("2026-11-05")


async def test_an_event_reads_the_protocol_version_it_followed(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = (await run(ctx, ENTITY, {"input": {**ANIMAL, "name": "Mouse 7"}}))[
        "createEntity"
    ]["id"]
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
        {
            "key": "subject",
            "kinds": [await kind_id(ctx, "Animal", "SPECIMEN")],
            "min": 1,
            "max": 1,
        },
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
    )["recordEvent"]["id"]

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
            UPDATE_EVENT,
            {"input": {"id": event, "parameters": {"volume": 2.0}}},
        )
    )["updateEvent"]["id"]

    seen = await run(
        ctx,
        """query Q($p: ID!, $e: ID!) {
          protocol(id: $p) { versions { number change } }
          event(id: $e) { protocolVersion { number parameters { key } } }
        }""",
        {"p": inject, "e": correction},
    )
    assert seen["protocol"]["versions"] == [
        {"number": 2, "change": "volume is dose"},
        {"number": 1, "change": None},
    ]
    assert seen["event"]["protocolVersion"] == {
        "number": 1,
        "parameters": [{"key": "volume"}],
    }


async def errors(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
MOUSE = {
    "key": "Mouse",
    "category": "SPECIMEN",
    "attributes": [
        {
            "key": "genotype",
            "type": "CHOICE",
            "choices": [{"value": "WT", "label": "Wild type"}, {"value": "KO"}],
        },
        {"key": "dob", "type": "DATE"},
        {"key": "weight", "type": "FLOAT", "unit": "g", "min": 5, "max": 60},
    ],
}


async def test_attributes_and_role_parameters_follow_their_declarations(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    await run(ctx, KIND, {"input": MOUSE})
    mouse = {"kindKey": "Mouse", "name": "M1", "attributes": {"genotype": "KO"}}
    mouse_id = (await run(ctx, ENTITY, {"input": mouse}))["createEntity"]["id"]
    bad = {**mouse, "attributes": {"genotype": "HET"}}
    assert "one of" in await errors(ctx, ENTITY, {"input": bad})
    heavy = {**mouse, "attributes": {"weight": 600}}
    assert "lies in" in await errors(ctx, ENTITY, {"input": heavy})

    protocol = {
        "name": "Anesthesia",
        "roles": [
            {
                "key": "subject",
                "kinds": [await kind_id(ctx, "Mouse", "SPECIMEN")],
                "parameters": [{"key": "dose", "type": "FLOAT", "unit": "mg/kg"}],
            }
        ],
    }
    proto = (await run(ctx, PROTOCOL, {"input": protocol}))["createProtocol"]["id"]
    event = {
        "protocol": proto,
        "start": "2026-12-01T09:00:00Z",
        "participants": [
            {"role": "subject", "entity": mouse_id, "parameters": {"dose": 80}}
        ],
    }
    await run(ctx, EVENT, {"input": event})
    # The dose is the subject's; the implicit applied role declares none.
    await run(ctx, KIND, {"input": {"key": "Ketamine", "category": "REAGENT"}})
    lot = {"kindKey": "Ketamine", "name": "Lot 1"}
    lot_id = (await run(ctx, ENTITY, {"input": lot}))["createEntity"]["id"]
    reagent = {"role": "applied", "entity": lot_id, "parameters": {"dose": 1}}
    event["participants"].append(reagent)
    assert "declares no parameter dose" in await errors(ctx, EVENT, {"input": event})


async def test_a_blinded_attribute_is_left_out(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    owner = authenticated_context
    await run(owner, KIND, {"input": MOUSE})
    mouse = {
        "kindKey": "Mouse",
        "name": "M1",
        "attributes": {"genotype": "KO", "dob": "2026-01-05"},
    }
    mouse_id = (await run(owner, ENTITY, {"input": mouse}))["createEntity"]["id"]
    design = {
        "name": "Study",
        "entities": [mouse_id],
        "blindAttributes": [
            {
                "kind": await kind_id(owner, "Mouse", "SPECIMEN"),
                "attributes": ["genotype"],
            }
        ],
        "blind": ["2"],
    }
    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": design},
    )
    read = "query R($id: ID!) { entity(id: $id) { attributes withheldAttributes } }"
    seen = (await run(bot_context, read, {"id": mouse_id}))["entity"]
    assert seen == {
        "attributes": {"dob": "2026-01-05"},
        "withheldAttributes": ["genotype"],
    }
    assert (await run(owner, read, {"id": mouse_id}))["entity"]["attributes"][
        "genotype"
    ] == "KO"


ROLES = "query R($id: ID!) { protocol(id: $id) { roles { key direction implicit } } }"


async def _injection(ctx: HttpContext) -> tuple[str, str, str]:
    """An injection protocol, a mouse and a virus lot: the mouse ACTED_ON, the virus APPLIED (inferred)."""
    await run(ctx, KIND, {"input": MOUSE})
    await run(ctx, KIND, {"input": {"key": "AAV", "category": "REAGENT"}})
    protocol = {
        "name": "Injection",
        "roles": [
            {
                "key": "subject",
                "kinds": [await kind_id(ctx, "Mouse", "SPECIMEN")],
                "min": 1,
            },
            {"key": "virus", "kinds": [await kind_id(ctx, "AAV", "REAGENT")]},
            {"key": "slices", "direction": "OUT", "categories": ["SPECIMEN"]},
        ],
    }
    proto = (await run(ctx, PROTOCOL, {"input": protocol}))["createProtocol"]["id"]
    mouse = {"kindKey": "Mouse", "name": "M1"}
    mouse_id = (await run(ctx, ENTITY, {"input": mouse}))["createEntity"]["id"]
    lot = {"kindKey": "AAV", "name": "Lot 2291"}
    lot_id = (await run(ctx, ENTITY, {"input": lot}))["createEntity"]["id"]
    return proto, mouse_id, lot_id


async def test_a_role_without_a_direction_is_applied_when_it_admits_only_reagents(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    proto, _, _ = await _injection(ctx)
    roles = (await run(ctx, ROLES, {"id": proto}))["protocol"]["roles"]
    assert roles == [
        {"key": "subject", "direction": "ACTED_ON", "implicit": False},
        {"key": "virus", "direction": "APPLIED", "implicit": False},
        {"key": "slices", "direction": "OUT", "implicit": False},
        {"key": "applied", "direction": "APPLIED", "implicit": True},
    ]
    # Said explicitly, a direction is kept: a cell line can be applied (a transplant).
    update = """
    mutation U($input: UpdateProtocolInput!) { updateProtocol(input: $input) { id } }
    """
    turned = {
        "key": "subject",
        "kinds": [await kind_id(ctx, "Mouse", "SPECIMEN")],
        "direction": "APPLIED",
    }
    await run(ctx, update, {"input": {"id": proto, "roles": [turned]}})
    roles = (await run(ctx, ROLES, {"id": proto}))["protocol"]["roles"]
    assert roles[0] == {"key": "subject", "direction": "APPLIED", "implicit": False}


async def test_only_an_out_role_makes_a_new_entity(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    proto, mouse_id, _ = await _injection(ctx)
    event = {
        "protocol": proto,
        "start": "2026-12-01T09:00:00Z",
        "participants": [
            {"role": "subject", "entity": mouse_id},
            {"role": "virus", "kindKey": "AAV", "name": "Lot 9"},
        ],
    }
    assert "`virus` is APPLIED" in await errors(ctx, EVENT, {"input": event})


async def test_blind_to_used_withholds_every_applied_role(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    owner = authenticated_context
    proto, mouse_id, lot_id = await _injection(owner)
    event = {
        "protocol": proto,
        "start": "2026-12-01T09:00:00Z",
        "participants": [
            {"role": "subject", "entity": mouse_id},
            {"role": "virus", "entity": lot_id},
        ],
    }
    event_id = (await run(owner, EVENT, {"input": event}))["recordEvent"]["id"]
    design = {
        "name": "Study",
        "entities": [mouse_id],
        "blind": ["2"],
        "blindTo": [{"protocol": proto, "hide": "USED"}],
    }
    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": design},
    )
    read = "query R($id: ID!) { event(id: $id) { withheld participants { role } } }"
    seen = (await run(bot_context, read, {"id": event_id}))["event"]
    assert seen == {"withheld": True, "participants": [{"role": "subject"}]}
    unblind = (await run(owner, read, {"id": event_id}))["event"]
    assert sorted(p["role"] for p in unblind["participants"]) == ["subject", "virus"]


async def test_the_migration_splits_in_by_what_a_role_admits() -> None:
    import importlib

    split = importlib.import_module(
        "entity.migrations.0015_acted_on_and_applied"
    )._split
    kinds = {"Mouse": "SUBJECT", "AAV": "REAGENT", "Sample": "OTHER"}
    cases = [
        ({"key": "subject", "kinds": ["Mouse"]}, "ACTED_ON"),
        ({"key": "virus", "kinds": ["AAV"]}, "APPLIED"),
        ({"key": "mix", "kinds": ["AAV", "Sample"]}, "ACTED_ON"),
        ({"key": "reagent", "categories": ["REAGENT"]}, "APPLIED"),
        ({"key": "anything"}, "ACTED_ON"),
    ]
    for role, direction in cases:
        assert split({**role, "direction": "IN"}, kinds)["direction"] == direction
    assert split({"key": "out", "direction": "OUT"}, kinds)["direction"] == "OUT"


async def test_kinds_are_named_by_id_and_read_back_as_kinds(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse, aav = (
        await kind_id(ctx, "Mouse", "SPECIMEN"),
        await kind_id(ctx, "AAV", "REAGENT"),
    )
    assert "there is no kind 999999" in await errors(
        ctx,
        PROTOCOL,
        {"input": {"name": "X", "roles": [{"key": "subject", "kinds": ["999999"]}]}},
    )
    protocol = {
        "name": "Injection",
        "roles": [
            {"key": "subject", "kinds": [mouse], "min": 1},
            {"key": "virus", "kinds": [aav]},
            {"key": "pup", "direction": "OUT", "kinds": [mouse]},
        ],
    }
    proto = (await run(ctx, PROTOCOL, {"input": protocol}))["createProtocol"]["id"]
    read = "query R($id: ID!) { protocol(id: $id) { roles { key kinds { key } } } }"
    roles = (await run(ctx, read, {"id": proto}))["protocol"]["roles"]
    assert [(r["key"], [k["key"] for k in r["kinds"]]) for r in roles] == [
        ("subject", ["Mouse"]),
        ("virus", ["AAV"]),
        ("pup", ["Mouse"]),
        ("applied", []),
    ]

    # A new OUT participant is named by its kind's id; a kind the role does not admit is refused.
    dam = (await run(ctx, ENTITY, {"input": {"kind": mouse, "name": "Dam"}}))[
        "createEntity"
    ]["id"]
    event = {
        "protocol": proto,
        "start": "2026-12-01T09:00:00Z",
        "participants": [
            {"role": "subject", "entity": dam},
            {"role": "pup", "kind": mouse, "name": "Pup 1"},
        ],
    }
    await run(ctx, EVENT, {"input": event})
    event["participants"][1] = {"role": "pup", "kind": aav, "name": "Odd"}
    assert "takes Mouse, not the AAV" in await errors(ctx, EVENT, {"input": event})

    design = {
        "name": "Study",
        "layout": [
            {
                "key": "mice",
                "kinds": [mouse],
                "include": {"protocol": proto, "role": "subject", "withKind": aav},
            }
        ],
    }
    query = """
    mutation D($input: DesignProjectInput!) {
      designProject(input: $input) {
        layout { key kinds { key } include { withKind { key } } members { name } }
      }
    }
    """
    await run(
        ctx,
        EVENT,
        {
            "input": {
                **event,
                "participants": [
                    {"role": "subject", "entity": dam},
                    {
                        "role": "virus",
                        "entity": (
                            await run(
                                ctx, ENTITY, {"input": {"kind": aav, "name": "Lot"}}
                            )
                        )["createEntity"]["id"],
                    },
                ],
            }
        },
    )
    layout = (await run(ctx, query, {"input": design}))["designProject"]["layout"]
    assert layout == [
        {
            "key": "mice",
            "kinds": [{"key": "Mouse"}],
            "include": {"withKind": {"key": "AAV"}},
            "members": [{"name": "Dam"}],
        }
    ]


async def test_the_migration_names_stored_kinds_by_id(
    authenticated_context: HttpContext,
) -> None:
    import importlib

    from asgiref.sync import sync_to_async
    from django.apps import apps

    from entity import models

    ctx = authenticated_context
    mouse = await kind_id(ctx, "Mouse", "SPECIMEN")
    migration = importlib.import_module("entity.migrations.0020_kind_refs_by_id")

    def stored_by_key() -> tuple[int, int]:
        """A protocol and a project as stored before: kinds by key."""
        org = ctx.request.organization
        protocol = models.Protocol.objects.create(
            organization=org,
            name="Old",
            roles=[{"key": "subject", "direction": "ACTED_ON", "kinds": ["Mouse"]}],
        )
        rule = {"protocol": str(protocol.pk), "with": {"kind": "Mouse"}}
        project = models.Project.objects.create(
            organization=org,
            name="Old",
            layout=[{"key": "mice", "kinds": ["Mouse"], "include": rule}],
            groups=[{"key": "a", "rule": rule}],
            blind_attributes=[{"kind": "Mouse", "attributes": ["genotype"]}],
        )
        return protocol.pk, project.pk

    protocol, project = await sync_to_async(stored_by_key)()
    await sync_to_async(migration.to_ids)(apps, None)

    def stored() -> tuple[list, list, list, list]:
        p = models.Project.objects.get(pk=project)
        return (
            models.Protocol.objects.get(pk=protocol).roles[0]["kinds"],
            p.layout[0]["kinds"] + [p.layout[0]["include"]["with"]["kind"]],
            [p.groups[0]["rule"]["with"]["kind"]],
            [p.blind_attributes[0]["kind"]],
        )

    assert await sync_to_async(stored)() == ([mouse], [mouse, mouse], [mouse], [mouse])
    await sync_to_async(migration.to_keys)(apps, None)
    assert await sync_to_async(stored)() == (
        ["Mouse"],
        ["Mouse", "Mouse"],
        ["Mouse"],
        ["Mouse"],
    )


async def _picture(ctx: HttpContext, key: str, **kwargs: object) -> str:
    """A finished image upload of `ctx`'s organization, as `finishMediaUpload` leaves it."""
    from arkitekt_datalayer.models import MediaStore

    fields: dict = {
        "path": f"s3://media/{key}",
        "key": key,
        "bucket": "media",
        "content_type": "image/png",
        "populated": True,
        **kwargs,
    }
    store = await MediaStore.objects.acreate(
        organization=ctx.request.organization, **fields
    )
    return str(store.pk)


def _steps(*blocks: dict) -> list[dict]:
    return list(blocks)


def _p(text: str) -> dict:
    return {"type": "p", "children": [{"text": text}]}


def _img(media: str | None, caption: str = "", **extra: object) -> dict:
    node: dict = {
        "type": "img",
        "caption": caption,
        "children": [{"text": ""}],
        **extra,
    }
    if media is not None:
        node["media"] = media
    return node


UPDATE = (
    "mutation U($input: UpdateProtocolInput!) { updateProtocol(input: $input) { id } }"
)


async def test_a_picture_stays_with_every_version_that_showed_it(
    authenticated_context: HttpContext,
) -> None:
    from entity import models as entity_models

    ctx = authenticated_context
    gel = await _picture(ctx, "gel.png")
    setup = await _picture(ctx, "setup.png")
    made = await run(
        ctx,
        PROTOCOL,
        {
            "input": {
                "name": "Western blot",
                "roles": [],
                "parameters": [],
                "document": _steps(_p("Load the gel"), _img(gel, "Lanes 1–10")),
            }
        },
    )
    protocol = made["createProtocol"]["id"]
    await run(
        ctx,
        UPDATE,
        {
            "input": {
                "id": protocol,
                "document": _steps(_p("Load the gel"), _img(setup, "The tank")),
            }
        },
    )

    seen = (
        await run(
            ctx,
            """query Q($p: ID!) {
              protocol(id: $p) { description media { id } versions { number media { id key } } }
            }""",
            {"p": protocol},
        )
    )["protocol"]
    assert seen["description"] == "Load the gel\nThe tank"
    assert [m["id"] for m in seen["media"]] == [gel, setup]
    assert seen["versions"] == [
        {"number": 2, "media": [{"id": setup, "key": "setup.png"}]},
        {"number": 1, "media": [{"id": gel, "key": "gel.png"}]},
    ]
    assert (
        await entity_models.ProtocolMedia.objects.filter(protocol_id=protocol).acount()
        == 2
    )


async def test_a_picture_must_be_a_finished_upload_of_the_organization(
    authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    ctx = authenticated_context

    async def refusal(*blocks: dict) -> str:
        return await errors(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Blot",
                    "roles": [],
                    "parameters": [],
                    "document": list(blocks),
                }
            },
        )

    theirs = await _picture(other_org_context, "theirs.png")
    unfinished = await _picture(ctx, "half.png", populated=False)
    pdf = await _picture(ctx, "sheet.pdf", content_type="application/pdf")

    assert "not an upload of this organization's" in await refusal(_img(theirs))
    assert "not an upload of this organization's" in await refusal(_img(unfinished))
    assert "is not a picture" in await refusal(_img(pdf))
    assert "not finished uploading" in await refusal(_img(None))
    assert "links to somewhere else" in await refusal(
        _img(None, url="data:image/png;base64,AAAA")
    )


async def test_the_description_reads_blocks_inside_columns_line_by_line(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    columns = {
        "type": "column_group",
        "children": [
            {"type": "column", "children": [_p("Left")]},
            {"type": "column", "children": [_p("Right"), _p("")]},
        ],
    }
    link = {
        "type": "p",
        "children": [
            {"text": "See "},
            {"type": "a", "url": "https://x", "children": [{"text": "here"}]},
            {"text": "."},
        ],
    }
    made = await run(
        ctx,
        """mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { description } }""",
        {
            "input": {
                "name": "Cols",
                "roles": [],
                "parameters": [],
                "document": [columns, link],
            }
        },
    )
    assert made["createProtocol"]["description"] == "Left\nRight\nSee here."


async def test_deleting_a_protocol_lets_its_pictures_go(
    authenticated_context: HttpContext,
) -> None:
    from arkitekt_datalayer.models import MediaStore

    ctx = authenticated_context
    gel = await _picture(ctx, "gone.png")
    protocol = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Gone",
                    "roles": [],
                    "parameters": [],
                    "document": [_img(gel)],
                }
            },
        )
    )["createProtocol"]["id"]
    await run(
        ctx,
        "mutation D($input: DeleteProtocolInput!) { deleteProtocol(input: $input) }",
        {"input": {"id": protocol}},
    )
    store = await MediaStore.objects.aget(pk=gel)
    assert store.orphaned_at is not None


async def test_a_role_admits_every_kind_carrying_its_tag(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    ensure = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id tags } }"
    neun = (
        await run(
            ctx,
            ensure,
            {
                "input": {
                    "key": "AntiNeuN",
                    "category": "REAGENT",
                    "tags": ["Antibody ", "monoclonal"],
                }
            },
        )
    )["ensureEntityKind"]
    assert neun["tags"] == ["antibody", "monoclonal"]
    gfp = (
        await run(
            ctx,
            ensure,
            {"input": {"key": "AntiGFP", "category": "REAGENT", "tags": ["antibody"]}},
        )
    )["ensureEntityKind"]["id"]
    pfa = (
        await run(
            ctx,
            ensure,
            {"input": {"key": "PFA", "category": "REAGENT", "tags": ["fixative"]}},
        )
    )["ensureEntityKind"]["id"]

    seen = await run(
        ctx,
        """query T { kindTags(search: "anti") { tag kinds }
                    entityKinds(filters: {tags: ["ANTIBODY"]}) { key } }""",
        {},
    )
    assert seen["kindTags"] == [{"tag": "antibody", "kinds": 2}]
    assert sorted(k["key"] for k in seen["entityKinds"]) == ["AntiGFP", "AntiNeuN"]

    stain = (
        await run(
            ctx,
            "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id roles { key tags } } }",
            {
                "input": {
                    "name": "Stain",
                    "roles": [
                        {
                            "key": "antibody",
                            "direction": "APPLIED",
                            "tags": ["Antibody"],
                            "min": 1,
                        }
                    ],
                    "parameters": [],
                    "document": [
                        {
                            "type": "p",
                            "children": [
                                {"text": "Add "},
                                {
                                    "type": "role",
                                    "role": "antibody",
                                    "children": [{"text": ""}],
                                },
                                {"text": "."},
                            ],
                        }
                    ],
                }
            },
        )
    )["createProtocol"]
    assert stain["roles"][0] == {"key": "antibody", "tags": ["antibody"]}

    lot = (await run(ctx, ENTITY, {"input": {"kind": gfp, "name": "anti-GFP lot 2"}}))[
        "createEntity"
    ]["id"]
    fixative = (await run(ctx, ENTITY, {"input": {"kind": pfa, "name": "PFA 4%"}}))[
        "createEntity"
    ]["id"]
    event = {"protocol": stain["id"], "start": "2026-12-09T10:00:00Z", "parameters": {}}
    await run(
        ctx,
        EVENT,
        {"input": {**event, "participants": [{"role": "antibody", "entity": lot}]}},
    )
    refused = await errors(
        ctx,
        EVENT,
        {
            "input": {
                **event,
                "participants": [{"role": "antibody", "entity": fixative}],
            }
        },
    )
    assert "anything tagged antibody" in refused


async def test_the_steps_name_only_declared_participants(
    authenticated_context: HttpContext,
) -> None:
    mention = {
        "type": "p",
        "children": [
            {"text": "Take "},
            {"type": "role", "role": "mouse", "children": [{"text": ""}]},
        ],
    }
    refused = await errors(
        authenticated_context,
        PROTOCOL,
        {
            "input": {
                "name": "Take",
                "roles": [],
                "parameters": [],
                "document": [mention],
            }
        },
    )
    assert "name @mouse, which is not one of its participants" in refused


async def test_an_entity_search_offers_what_a_role_admits(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    ensure = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
    gfp = (
        await run(
            ctx,
            ensure,
            {"input": {"key": "AntiGFP", "category": "REAGENT", "tags": ["antibody"]}},
        )
    )["ensureEntityKind"]["id"]
    pfa = (await run(ctx, ensure, {"input": {"key": "PFA", "category": "REAGENT"}}))[
        "ensureEntityKind"
    ]["id"]
    mouse = (
        await run(ctx, ensure, {"input": {"key": "Mouse", "category": "SPECIMEN"}})
    )["ensureEntityKind"]["id"]
    for kind, name in [(gfp, "anti-GFP lot 2"), (pfa, "PFA 4%"), (mouse, "Mouse 7")]:
        await run(ctx, ENTITY, {"input": {"kind": kind, "name": name}})

    async def names(admits: dict) -> list[str]:
        query = "query E($a: AdmittedByInput!) { entities(filters: {admittedBy: $a}) { name } }"
        return sorted(
            e["name"] for e in (await run(ctx, query, {"a": admits}))["entities"]
        )

    assert await names({"tags": ["Antibody"]}) == ["anti-GFP lot 2"]
    assert await names({"tags": ["antibody"], "kinds": [mouse]}) == [
        "Mouse 7",
        "anti-GFP lot 2",
    ]
    assert await names({"categories": ["REAGENT"]}) == ["PFA 4%", "anti-GFP lot 2"]
    assert len(await names({})) == 3


async def test_an_occurrence_brings_out_entities_and_a_measurement_takes_no_participants(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mother = (await run(ctx, ENTITY, {"input": {**ANIMAL, "name": "Dam 1"}}))[
        "createEntity"
    ]["id"]
    animal = await kind_id(ctx, "Animal", "SPECIMEN")
    birth = {
        "category": "OCCURRENCE",
        "name": "Birth",
        "participants": [
            {"role": "mother", "entity": mother},
            {"role": "pup", "kind": animal, "name": "Pup 1"},
        ],
    }
    await run(ctx, EVENT, {"input": birth})
    seen = await run(
        ctx,
        "query { events(filters: {category: [OCCURRENCE]}) { name participants { role direction entity { name } } } }",
        {},
    )
    (event,) = seen["events"]
    assert event["name"] == "Birth"
    assert sorted(
        (p["role"], p["direction"], p["entity"]["name"]) for p in event["participants"]
    ) == [("mother", "ACTED_ON", "Dam 1"), ("pup", "OUT", "Pup 1")]

    observed = {
        "category": "MEASUREMENT",
        "participants": [{"role": "subject", "entity": mother}],
    }
    assert "only observes" in await refusal(ctx, EVENT, {"input": observed})
    # A protocol's roles ask nothing of a measurement following it.
    imaging = {
        "name": "MRI",
        "roles": [{"key": "subject", "kinds": [animal], "min": 1}],
    }
    recipe = (await run(ctx, PROTOCOL, {"input": imaging}))["createProtocol"]["id"]
    await run(ctx, EVENT, {"input": {"category": "MEASUREMENT", "protocol": recipe}})
