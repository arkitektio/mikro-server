"""Asking for data by what it is about, in one statement: "the volumes of what was stained with
Alexa 488 before Friday the 16th and is in the basement now".

Each hop is a subquery of the next (dataset → what it measures → what that underwent, with
what applied → where it is), so Postgres plans the sentence whole.
"""

import dataclasses

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
PROTOCOL = (
    "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
)
EVENT = "mutation V($input: RecordProtocolEventInput!) { recordProtocolEvent(input: $input) { id } }"
INSTANCE = "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }"
STORAGE = (
    "mutation S($input: CreateStorageInput!) { createStorage(input: $input) { id } }"
)
PLACE = "mutation P($input: PlaceEntityInput!) { placeEntity(input: $input) { id } }"
FIND = "query F($filters: MeasuredArrayDatasetFilter) { measuredArrayDatasets(filters: $filters) { name } }"
FRIDAY = "2026-10-16T00:00:00Z"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


@dataclasses.dataclass
class Lab:
    staining: str
    af488: str
    secondary_488: str
    basement: str
    lot_488: str
    lot_594: str
    slice_kind: str
    punch_kind: str
    mouse_kind: str
    fridge: str


async def _kind(ctx: HttpContext, key: str, **facts: object) -> str:
    return (await run(ctx, KIND, {"input": {"key": key, **facts}}))["ensureEntityKind"][
        "id"
    ]


async def _entity(ctx: HttpContext, kind: str, name: str, of: str | None = None) -> str:
    given = {"kind": kind, "name": name, **({"partOf": of} if of else {})}
    return (await run(ctx, ENTITY, {"input": given}))["createEntity"]["id"]


async def lab(ctx: HttpContext) -> Lab:
    af488 = await _kind(
        ctx,
        "AF488",
        category="REAGENT",
        behaviours=[{"fluoresces": {"excitation": "495 nm", "emission": "519 nm"}}],
    )
    af594 = await _kind(
        ctx,
        "AF594",
        category="REAGENT",
        behaviours=[{"fluoresces": {"excitation": "590 nm", "emission": "617 nm"}}],
    )
    secondary_488 = await _kind(
        ctx, "GoatAntiChicken488", category="REAGENT", behaviours=[{"bears": af488}]
    )
    secondary_594 = await _kind(
        ctx, "GoatAntiMouse594", category="REAGENT", behaviours=[{"bears": af594}]
    )
    slice_kind = await _kind(ctx, "Slice", category="SPECIMEN")
    staining = (
        await run(
            ctx,
            PROTOCOL,
            {
                "input": {
                    "name": "Immunostaining",
                    "roles": [
                        {"key": "subject", "kinds": [slice_kind], "min": 1, "max": 1},
                        {
                            "key": "reagent",
                            "categories": ["REAGENT"],
                            "min": 1,
                            "max": 4,
                        },
                    ],
                }
            },
        )
    )["createProtocol"]["id"]
    basement = (await run(ctx, STORAGE, {"input": {"name": "Basement"}}))[
        "createStorage"
    ]["id"]
    fridge = (await run(ctx, STORAGE, {"input": {"name": "Lab fridge"}}))[
        "createStorage"
    ]["id"]
    return Lab(
        staining=staining,
        af488=af488,
        secondary_488=secondary_488,
        basement=basement,
        lot_488=await _entity(ctx, secondary_488, "Lot 488"),
        lot_594=await _entity(ctx, secondary_594, "Lot 594"),
        slice_kind=slice_kind,
        punch_kind=await _kind(ctx, "Punch", category="SPECIMEN"),
        mouse_kind=await _kind(ctx, "Mouse", category="SPECIMEN"),
        fridge=fridge,
    )


async def stain(ctx: HttpContext, lab: Lab, slice_: str, lot: str, start: str) -> None:
    await run(
        ctx,
        EVENT,
        {
            "input": {
                "protocol": lab.staining,
                "start": start,
                "participants": [
                    {"role": "subject", "entity": slice_},
                    {"role": "reagent", "entity": lot},
                ],
            }
        },
    )


async def image(ctx: HttpContext, name: str, of: str, *, volume: bool = True) -> None:
    dataset = await seed.create_array_dataset(
        ctx,
        name,
        axes=seed.ZYX_AXES if volume else seed.YX_AXES,
        shapes=[[4, 8, 8]] if volume else [[8, 8]],
    )
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=dataset, organization=ctx.request.organization, coordinates={}
    )
    await run(
        ctx,
        INSTANCE,
        {
            "input": {
                "verb": "MEASURES",
                "entity": of,
                "source": {"anchor": str(anchor.pk)},
            }
        },
    )


async def put(ctx: HttpContext, entity: str, storage: str) -> None:
    await run(ctx, PLACE, {"input": {"entity": entity, "storage": storage}})


async def find(ctx: HttpContext, filters: dict) -> list[str]:
    rows = (await run(ctx, FIND, {"filters": filters}))["measuredArrayDatasets"]
    return sorted(r["name"] for r in rows)


async def seeded(ctx: HttpContext) -> Lab:
    """Eight images; only `V1 punch` is a volume of something stained with 488 before Friday and in the basement now."""
    at = await lab(ctx)
    freezer = (
        await run(
            ctx, STORAGE, {"input": {"name": "Freezer B2", "parent": at.basement}}
        )
    )["createStorage"]["id"]
    early, late = "2026-10-10T09:00:00Z", "2026-10-20T09:00:00Z"

    async def slice_(
        name: str, lot: str, when: str, where: str | None, of: str | None = None
    ) -> str:
        made = await _entity(ctx, at.slice_kind, name, of)
        await stain(ctx, at, made, lot, when)
        if where:
            await put(ctx, made, where)
        return made

    s1 = await slice_("S1", at.lot_488, early, freezer)
    await image(ctx, "V1 punch", await _entity(ctx, at.punch_kind, "P1", s1))
    await image(ctx, "V2 late", await slice_("S2", at.lot_488, late, freezer))
    await image(ctx, "V3 other dye", await slice_("S3", at.lot_594, early, freezer))
    await image(
        ctx, "V4 in the fridge", await slice_("S4", at.lot_488, early, at.fridge)
    )
    await image(
        ctx, "I5 flat", await slice_("S5", at.lot_488, early, freezer), volume=False
    )
    # A nearer placement wins: the mouse is in the basement, its slice in the fridge.
    mouse = await _entity(ctx, at.mouse_kind, "M2")
    await put(ctx, mouse, freezer)
    await image(
        ctx,
        "V6 slice moved out",
        await slice_("S6", at.lot_488, early, at.fridge, mouse),
    )
    # Placed nowhere itself: where its mouse is.
    await image(
        ctx, "V7 with its mouse", await slice_("S7", at.lot_488, early, None, mouse)
    )
    # Friday itself is not before Friday.
    await image(ctx, "V8 on friday", await slice_("S8", at.lot_488, FRIDAY, freezer))
    return at


def sentence(at: Lab, applied: dict) -> dict:
    return {
        "spec": ["VOLUME"],
        "about": {
            "underwent": {
                "protocol": at.staining,
                "before": FRIDAY,
                "applied": applied,
            },
            "storedIn": {"storage": at.basement, "deep": True},
        },
    }


async def test_the_volumes_of_what_was_stained_before_friday_and_is_in_the_basement(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    at = await seeded(ctx)

    found = await find(ctx, sentence(at, {"kinds": [at.secondary_488]}))
    assert found == ["V1 punch", "V7 with its mouse"]

    # Each clause on its own.
    assert await find(ctx, {"spec": ["VOLUME"]}) == [
        "V1 punch",
        "V2 late",
        "V3 other dye",
        "V4 in the fridge",
        "V6 slice moved out",
        "V7 with its mouse",
        "V8 on friday",
    ]
    stored = {"about": {"storedIn": {"storage": at.basement, "deep": True}}}
    assert await find(ctx, stored) == [
        "I5 flat",
        "V1 punch",
        "V2 late",
        "V3 other dye",
        "V7 with its mouse",
        "V8 on friday",
    ]
    own_only = {
        "about": {
            "storedIn": {"storage": at.basement, "deep": True, "inherited": False}
        }
    }
    assert "V1 punch" not in await find(ctx, own_only), "a punch is not placed itself"
    anything_before = {"about": {"underwent": {"before": FRIDAY}}}
    assert "V2 late" not in await find(ctx, anything_before)
    assert "V8 on friday" not in await find(ctx, anything_before)
    # The protocol is optional, and OR composes branches.
    either = {
        "OR": {"about": {"underwent": {"applied": {"kinds": [at.secondary_488]}}}},
        "about": {"underwent": {"applied": {"name": {"exact": "Lot 594"}}}},
    }
    assert "V3 other dye" in await find(ctx, either)
    assert "V2 late" in await find(ctx, either)


async def test_what_sample_it_is_counts_what_it_is_part_of(
    authenticated_context: HttpContext,
) -> None:
    """A punch of a slice is the slice's; a slice of a mouse is the mouse's, by kind or by the one mouse. `kinds` is the own kind only."""
    ctx = authenticated_context
    at = await seeded(ctx)

    def within(kind: str) -> dict:
        return {"about": {"withinKinds": [kind]}}

    assert await find(ctx, within(at.punch_kind)) == ["V1 punch"]
    assert await find(ctx, within(at.mouse_kind)) == [
        "V6 slice moved out",
        "V7 with its mouse",
    ]
    slices = await find(ctx, within(at.slice_kind))
    assert "V1 punch" in slices and len(slices) == 8
    assert await find(ctx, {"about": {"kinds": [at.mouse_kind]}}) == []
    # One sample of the kind, and what is part of it.
    mouse = (
        await run(
            ctx,
            "query M($f: EntityFilter) { entities(filters: $f) { id } }",
            {"f": {"name": {"exact": "M2"}}},
        )
    )["entities"][0]["id"]
    assert await find(ctx, {"about": {"withinEntities": [mouse]}}) == [
        "V6 slice moved out",
        "V7 with its mouse",
    ]
    # Beside the rest of the sentence: the stained mouse slices in the basement.
    assert await find(
        ctx,
        {
            "about": {
                **sentence(at, {"carries": at.af488})["about"],
                "withinKinds": [at.mouse_kind],
            }
        },
    ) == ["V7 with its mouse"]


async def test_a_participant_written_without_its_direction_gets_it_from_the_repair_job(
    authenticated_context: HttpContext,
) -> None:
    from asgiref.sync import sync_to_async
    from django.core.management import call_command

    from entity import models

    ctx = authenticated_context
    at = await seeded(ctx)
    # What a build before `direction` writes.
    await models.Participant.objects.all().aupdate(direction=None)
    assert await find(ctx, sentence(at, {"kinds": [at.secondary_488]})) == []

    await sync_to_async(call_command)("repair_entity_tables")
    assert await find(ctx, sentence(at, {"kinds": [at.secondary_488]})) == [
        "V1 punch",
        "V7 with its mouse",
    ]
    assert not await models.Participant.objects.filter(direction__isnull=True).aexists()


CARRIERS = "query K($k: ID!) { entityKinds(filters: {carries: $k}) { key } }"
CARRYING = "query E($k: ID!) { entities(filters: {carries: $k}) { name } }"
DESIGN = (
    "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }"
)


async def _carrying(ctx: HttpContext, k: str) -> list[str]:
    return sorted(e["name"] for e in (await run(ctx, CARRYING, {"k": k}))["entities"])


async def test_what_carries_a_dye_through_any_chain_of_bears(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    ctx = authenticated_context
    at = await seeded(ctx)
    # A kit whose kind bears the 488 secondary; a conjugate lot whose own column does.
    kit = await _kind(
        ctx, "StainingKit", category="REAGENT", behaviours=[{"bears": at.secondary_488}]
    )
    conjugate = await _kind(
        ctx, "Conjugate", category="REAGENT", behaviours=[{"each": {"type": "BEARS"}}]
    )
    await _entity(ctx, kit, "Kit 1")
    await run(
        ctx,
        ENTITY,
        {
            "input": {
                "kind": conjugate,
                "name": "Conj 9",
                "attributes": {"bears": [at.secondary_488]},
            }
        },
    )
    await _entity(ctx, at.af488, "Dye vial")

    kinds = sorted(
        k["key"] for k in (await run(ctx, CARRIERS, {"k": at.af488}))["entityKinds"]
    )
    assert kinds == ["AF488", "GoatAntiChicken488", "StainingKit"]
    assert await _carrying(ctx, at.af488) == ["Conj 9", "Dye vial", "Kit 1", "Lot 488"]

    # "Stained with Alexa 488", said by the dye instead of by the secondary's kind.
    assert await find(ctx, sentence(at, {"carries": at.af488})) == [
        "V1 punch",
        "V7 with its mouse",
    ]

    # Blind to the conjugate's column, its lot carries nothing for you -- and nothing is refused.
    conj_id = (
        await run(ctx, 'query { entities(filters: {search: "Conj 9"}) { id } }', {})
    )["entities"][0]["id"]
    design = {
        "name": "Blind study",
        "entities": [conj_id],
        "blindAttributes": [{"kind": conjugate, "attributes": ["bears"]}],
        "blind": ["2"],
    }
    await run(ctx, DESIGN, {"input": design})
    assert await _carrying(bot_context, at.af488) == ["Dye vial", "Kit 1", "Lot 488"]
    bearers = "query B($k: ID!) { entities(filters: {bears: $k}) { name } }"
    assert (await run(bot_context, bearers, {"k": at.secondary_488}))["entities"] == [
        {"name": "Kit 1"}
    ]
    assert "Conj 9" in await _carrying(ctx, at.af488)


async def _measured(ctx: HttpContext, filters: dict) -> tuple[list[str], list[int]]:
    """The names found, and each statement's placeholder count: one fresh request, warmed first."""
    from tests.test_placement_queries import QueryCounter, _fresh_request

    variables = {"filters": filters}
    await schema.execute(
        FIND, context_value=_fresh_request(ctx), variable_values=variables
    )
    with QueryCounter() as counter:
        result = await schema.execute(
            FIND, context_value=_fresh_request(ctx), variable_values=variables
        )
    assert not result.errors, result.errors
    assert result.data is not None
    names = sorted(r["name"] for r in result.data["measuredArrayDatasets"])
    return names, [q.count("%s") for q in counter.queries]


async def test_the_sentence_costs_the_same_statements_whatever_it_finds(
    authenticated_context: HttpContext,
) -> None:
    """No hop hands Postgres a list: 2 matches or 6, the same statements with the same parameters."""
    ctx = authenticated_context
    at = await seeded(ctx)
    asked = [
        sentence(at, {"kinds": [at.secondary_488]}),
        sentence(at, {"carries": at.af488}),
    ]
    before = [await _measured(ctx, filters) for filters in asked]
    assert [names for names, _ in before] == [["V1 punch", "V7 with its mouse"]] * 2

    freezer = (
        await run(
            ctx, STORAGE, {"input": {"name": "Freezer B3", "parent": at.basement}}
        )
    )["createStorage"]["id"]
    for n in range(4):
        made = await _entity(ctx, at.slice_kind, f"Extra {n}")
        await stain(ctx, at, made, at.lot_488, "2026-10-01T09:00:00Z")
        await put(ctx, made, freezer)
        await image(
            ctx, f"V extra {n}", await _entity(ctx, at.punch_kind, f"Punch {n}", made)
        )

    after = [await _measured(ctx, filters) for filters in asked]
    assert [len(names) for names, _ in after] == [6, 6]
    assert [shape for _, shape in after] == [shape for _, shape in before]
