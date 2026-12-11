"""Storage: where things are kept. A tree of storages, slots labelled in each one's labelling,
placements with their history, the server keeping a slot to one thing, and STORABLE and ORDERABLE kinds."""

from io import StringIO

import pytest
from arkitekt_service.server import prune
from asgiref.sync import sync_to_async
from authentikate.models import Organization
from django.core.management import call_command
from kante.context import HttpContext

from entity import models
from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
BEHAVIOURS = """
mutation B($input: UpdateEntityKindInput!) {
  updateEntityKind(input: $input) {
    behaviours { type perEntity storageConditions { temperature note } }
  }
}
"""
TYPE = """
mutation T($input: CreateStorageTypeInput!) {
  createStorageType(input: $input) { id name layout { rows columns levels labelling capacity } conditions { temperature note } }
}
"""
STORAGE_FIELDS = """
  id name
  parent { id name }
  parentSlot { row column level label }
  layout { rows columns levels labelling capacity }
  conditions { temperature note }
  type { name }
  occupied capacity
  path { name }
"""
CREATE = f"mutation C($input: CreateStorageInput!) {{ createStorage(input: $input) {{ {STORAGE_FIELDS} }} }}"
UPDATE = "mutation U($input: UpdateStorageInput!) { updateStorage(input: $input) { layout { rows columns } } }"
DELETE = "mutation D($input: DeleteStorageInput!) { deleteStorage(input: $input) }"
MOVE = f"mutation M($input: MoveStorageInput!) {{ moveStorage(input: $input) {{ {STORAGE_FIELDS} }} }}"
PLACEMENT_FIELDS = "id current note slot { row column level label } storage { name } entity { name } removedAt removalNote placedBy { sub }"
PLACE = f"mutation P($input: PlaceEntityInput!) {{ placeEntity(input: $input) {{ {PLACEMENT_FIELDS} }} }}"
REMOVE = f"mutation R($input: RemoveFromStorageInput!) {{ removeFromStorage(input: $input) {{ {PLACEMENT_FIELDS} }} }}"
SWAP = f"mutation S($input: SwapPlacementsInput!) {{ swapPlacements(input: $input) {{ {PLACEMENT_FIELDS} }} }}"
WHERE = f"""
query W($id: ID!) {{
  entity(id: $id) {{
    placement {{ {PLACEMENT_FIELDS} }}
    placements {{ current slot {{ label }} storage {{ name }} }}
  }}
}}
"""
STORAGE = f"""
query Q($id: ID!, $deep: Boolean!) {{
  storage(id: $id) {{
    {STORAGE_FIELDS}
    children {{ name }}
    contents(deep: $deep) {{ entity {{ name }} slot {{ label }} }}
  }}
}}
"""
SLOTS = """
query Q($id: ID!) {
  storage(id: $id) { slots { slot { row column label } placement { entity { name } } storage { name } } }
}
"""
ENTITIES = "query Q($filters: EntityFilter) { entities(filters: $filters) { name } }"
STORAGES = (
    "query Q($filters: StorageFilter) { storages(filters: $filters) { name occupied } }"
)
PLACEMENTS = "query Q($filters: PlacementFilter) { placements(filters: $filters) { current entity { name } } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def kind(ctx: HttpContext, key: str, category: str) -> str:
    given = {"key": key, "category": category}
    return (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]


async def entity(ctx: HttpContext, kind_id: str, name: str) -> str:
    return (await run(ctx, ENTITY, {"input": {"kind": kind_id, "name": name}}))[
        "createEntity"
    ]["id"]


async def storage(ctx: HttpContext, **given: object) -> dict:
    return (await run(ctx, CREATE, {"input": given}))["createStorage"]


async def place(ctx: HttpContext, **given: object) -> dict:
    return (await run(ctx, PLACE, {"input": given}))["placeEntity"]


async def where(ctx: HttpContext, entity_id: str) -> dict:
    return (await run(ctx, WHERE, {"id": entity_id}))["entity"]


async def names(ctx: HttpContext, filters: dict) -> list[str]:
    rows = (await run(ctx, ENTITIES, {"filters": filters}))["entities"]
    return sorted(r["name"] for r in rows)


async def freezer_rack_box(ctx: HttpContext) -> tuple[dict, dict, dict]:
    cryobox = (
        await run(
            ctx,
            TYPE,
            {
                "input": {
                    "name": "9×9 cryobox",
                    "layout": {"rows": 9, "columns": 9},
                    "conditions": {"temperature": -80, "note": "upright"},
                }
            },
        )
    )["createStorageType"]
    assert cryobox["layout"] == {
        "rows": 9,
        "columns": 9,
        "levels": None,
        "labelling": "ALPHANUMERIC",
        "capacity": 81,
    }
    freezer = await storage(ctx, name="Freezer −80 #2", conditions={"temperature": -80})
    rack = await storage(
        ctx,
        name="Rack 3",
        parent=freezer["id"],
        layout={"rows": 5, "columns": 1, "labelling": "NUMERIC"},
    )
    box = await storage(
        ctx,
        name="Box 12",
        parent=rack["id"],
        parentSlot={"label": "3"},
        type=cryobox["id"],
    )
    return freezer, rack, box


async def test_a_box_in_a_rack_in_a_freezer_copies_its_type_and_knows_its_path(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    freezer, rack, box = await freezer_rack_box(ctx)

    assert freezer["layout"] is None and freezer["capacity"] is None
    assert freezer["conditions"] == {"temperature": -80.0, "note": None}
    assert box["type"] == {"name": "9×9 cryobox"}
    assert box["layout"]["capacity"] == 81 and box["capacity"] == 81
    assert box["conditions"] == {"temperature": -80.0, "note": "upright"}
    assert box["parentSlot"] == {"row": 2, "column": 0, "level": None, "label": "3"}
    assert [p["name"] for p in box["path"]] == ["Freezer −80 #2", "Rack 3", "Box 12"]

    rack_now = (await run(ctx, STORAGE, {"id": rack["id"], "deep": False}))["storage"]
    assert rack_now["occupied"] == 1 and rack_now["capacity"] == 5
    assert rack_now["children"] == [{"name": "Box 12"}]

    # A rack with slots needs one named; a freezer without refuses one.
    assert "say which (1 to 5)" in await refused(
        ctx, CREATE, {"input": {"name": "Box 13", "parent": rack["id"]}}
    )
    assert "has no slots" in await refused(
        ctx,
        CREATE,
        {
            "input": {
                "name": "Rack 4",
                "parent": freezer["id"],
                "parentSlot": {"label": "1"},
            }
        },
    )
    assert "3 in Rack 3 holds Box 12" in await refused(
        ctx,
        CREATE,
        {
            "input": {
                "name": "Box 13",
                "parent": rack["id"],
                "parentSlot": {"row": 2, "column": 0},
            }
        },
    )
    # A type's layout is a default: null takes it away, its conditions still copied.
    types = (await run(ctx, "query { storageTypes { id } }", {}))["storageTypes"]
    shelf = await storage(ctx, name="Shelf", type=types[0]["id"], layout=None)
    assert shelf["layout"] is None and shelf["conditions"]["note"] == "upright"


async def test_an_entity_is_placed_moved_and_taken_out_and_its_history_kept(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, _, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    l2291, l2292 = (
        await entity(ctx, lot, "Lot 2291"),
        await entity(ctx, lot, "Lot 2292"),
    )

    placed = await place(
        ctx, entity=l2291, storage=box["id"], slot={"label": "c4"}, note="new"
    )
    assert placed["slot"] == {"row": 2, "column": 3, "level": None, "label": "C4"}
    assert placed["current"] is True and placed["placedBy"] == {"sub": "1"}

    assert "C4 in Box 12 holds Lot 2291" in await refused(
        ctx,
        PLACE,
        {
            "input": {
                "entity": l2292,
                "storage": box["id"],
                "slot": {"row": 2, "column": 3},
            }
        },
    )
    assert "Box 12 has no slot J1; its slots run A1 to I9" in await refused(
        ctx,
        PLACE,
        {"input": {"entity": l2292, "storage": box["id"], "slot": {"label": "J1"}}},
    )
    assert "has no row 9" in await refused(
        ctx,
        PLACE,
        {
            "input": {
                "entity": l2292,
                "storage": box["id"],
                "slot": {"row": 9, "column": 0},
            }
        },
    )

    moved = await place(ctx, entity=l2291, storage=box["id"], slot={"label": "D5"})
    again = await place(ctx, entity=l2291, storage=box["id"], slot={"label": "D5"})
    assert again["id"] == moved["id"], "where it already is, nothing changes"

    now = await where(ctx, l2291)
    assert now["placement"]["slot"]["label"] == "D5"
    assert now["placements"] == [
        {"current": True, "slot": {"label": "D5"}, "storage": {"name": "Box 12"}},
        {"current": False, "slot": {"label": "C4"}, "storage": {"name": "Box 12"}},
    ]
    # C4 is free again.
    await place(ctx, entity=l2292, storage=box["id"], slot={"label": "C4"})

    out = (await run(ctx, REMOVE, {"input": {"entity": l2291, "note": "used up"}}))[
        "removeFromStorage"
    ]
    assert out["current"] is False and out["removalNote"] == "used up"
    assert (await where(ctx, l2291))["placement"] is None
    assert "Lot 2291 is not stored anywhere" in await refused(
        ctx, REMOVE, {"input": {"entity": l2291}}
    )

    assert await names(ctx, {"stored": True}) == ["Lot 2292"]
    assert await names(ctx, {"stored": False}) == ["Lot 2291"]
    history = (
        await run(ctx, PLACEMENTS, {"filters": {"entity": l2291, "current": False}})
    )["placements"]
    assert len(history) == 2


async def test_stored_in_reaches_down_the_tree_only_when_deep(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    freezer, rack, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    inside = await entity(ctx, lot, "Lot in box")
    loose = await entity(ctx, lot, "Lot on freezer floor")
    await entity(ctx, lot, "Lot nowhere")
    await place(ctx, entity=inside, storage=box["id"], slot={"label": "A1"})
    await place(ctx, entity=loose, storage=freezer["id"])

    deep = {"storedIn": {"storage": freezer["id"], "deep": True}}
    assert await names(ctx, deep) == ["Lot in box", "Lot on freezer floor"]
    assert await names(ctx, {"storedIn": {"storage": freezer["id"]}}) == [
        "Lot on freezer floor"
    ]
    contents = (await run(ctx, STORAGE, {"id": freezer["id"], "deep": True}))[
        "storage"
    ]["contents"]
    assert sorted(c["entity"]["name"] for c in contents) == [
        "Lot in box",
        "Lot on freezer floor",
    ]

    assert (await run(ctx, STORAGES, {"filters": {"root": True}}))["storages"] == [
        {"name": "Freezer −80 #2", "occupied": 2}
    ]
    boxes = (
        await run(ctx, STORAGES, {"filters": {"hasLayout": True, "hasSpace": True}})
    )["storages"]
    assert sorted(b["name"] for b in boxes) == ["Box 12", "Rack 3"]
    within = (await run(ctx, STORAGES, {"filters": {"within": freezer["id"]}}))[
        "storages"
    ]
    assert sorted(s["name"] for s in within) == ["Box 12", "Rack 3"]


async def test_a_full_box_has_no_space_and_its_slots_say_what_holds_each(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    tube = await kind(ctx, "Tube", "SPECIMEN")
    box = await storage(
        ctx, name="Mini", layout={"rows": 1, "columns": 2, "labelling": "COORDINATES"}
    )
    a, b = await entity(ctx, tube, "Tube A"), await entity(ctx, tube, "Tube B")
    await place(ctx, entity=a, storage=box["id"], slot={"label": "1,1"})
    slots = (await run(ctx, SLOTS, {"id": box["id"]}))["storage"]["slots"]
    assert slots == [
        {
            "slot": {"row": 0, "column": 0, "label": "1,1"},
            "placement": {"entity": {"name": "Tube A"}},
            "storage": None,
        },
        {
            "slot": {"row": 0, "column": 1, "label": "2,1"},
            "placement": None,
            "storage": None,
        },
    ]
    await place(ctx, entity=b, storage=box["id"], slot={"label": "2,1"})
    full = (await run(ctx, STORAGES, {"filters": {"hasSpace": True}}))["storages"]
    assert full == []


async def test_two_lots_swap_slots_in_one_call(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, _, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    a, b = await entity(ctx, lot, "A"), await entity(ctx, lot, "B")
    await place(ctx, entity=a, storage=box["id"], slot={"label": "A1"})
    await place(ctx, entity=b, storage=box["id"], slot={"label": "B2"})

    swapped = (await run(ctx, SWAP, {"input": {"a": a, "b": b}}))["swapPlacements"]
    assert {(p["entity"]["name"], p["slot"]["label"]) for p in swapped} == {
        ("A", "B2"),
        ("B", "A1"),
    }
    assert (await where(ctx, a))["placement"]["slot"]["label"] == "B2"
    assert "Swap two different things" in await refused(
        ctx, SWAP, {"input": {"a": a, "b": a}}
    )


async def test_a_slot_holds_a_box_or_a_lot_never_both(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, rack, _ = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    l1 = await entity(ctx, lot, "Lot 1")
    assert "3 in Rack 3 holds Box 12" in await refused(
        ctx,
        PLACE,
        {"input": {"entity": l1, "storage": rack["id"], "slot": {"label": "3"}}},
    )
    await place(ctx, entity=l1, storage=rack["id"], slot={"label": "4"})
    spare = await storage(ctx, name="Box 99", layout={"rows": 2, "columns": 2})
    assert "4 in Rack 3 holds Lot 1" in await refused(
        ctx,
        MOVE,
        {"input": {"id": spare["id"], "parent": rack["id"], "slot": {"label": "4"}}},
    )


async def test_a_layout_changes_only_while_what_sits_in_it_still_fits(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, _, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    l1 = await entity(ctx, lot, "Lot 1")
    await place(ctx, entity=l1, storage=box["id"], slot={"label": "I9"})

    smaller = {"id": box["id"], "layout": {"rows": 5, "columns": 5}}
    assert "Lot 1 sits in I9 of Box 12" in await refused(
        ctx, UPDATE, {"input": smaller}
    )
    assert "sits in I9" in await refused(
        ctx, UPDATE, {"input": {"id": box["id"], "layout": None}}
    )
    bigger = {"id": box["id"], "layout": {"rows": 10, "columns": 10}}
    assert (await run(ctx, UPDATE, {"input": bigger}))["updateStorage"]["layout"] == {
        "rows": 10,
        "columns": 10,
    }
    assert "no room for a level" in await refused(
        ctx,
        UPDATE,
        {
            "input": {
                "id": box["id"],
                "layout": {"rows": 10, "columns": 10, "levels": 2},
            }
        },
    )


async def test_a_storage_is_deleted_only_empty_and_never_moved_into_itself(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    freezer, rack, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    l1 = await entity(ctx, lot, "Lot 1")
    await place(ctx, entity=l1, storage=box["id"], slot={"label": "A1"})

    assert "Box 12 still holds 1 thing" in await refused(
        ctx, DELETE, {"input": {"id": box["id"]}}
    )
    assert "Freezer −80 #2 still holds 1 storage" in await refused(
        ctx, DELETE, {"input": {"id": freezer["id"]}}
    )
    assert "Box 12 is inside Freezer −80 #2; it cannot hold it" in await refused(
        ctx,
        MOVE,
        {"input": {"id": freezer["id"], "parent": box["id"], "slot": {"label": "B1"}}},
    )
    top = (await run(ctx, MOVE, {"input": {"id": box["id"]}}))["moveStorage"]
    assert top["parent"] is None and top["parentSlot"] is None
    assert [p["name"] for p in top["path"]] == ["Box 12"]

    await run(ctx, REMOVE, {"input": {"entity": l1}})
    assert (await run(ctx, DELETE, {"input": {"id": box["id"]}}))["deleteStorage"]
    # The history of what it held goes with it; the lot stays.
    assert (await where(ctx, l1))["placements"] == []


async def test_a_storable_kind_says_how_its_entities_are_kept(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    antibody = await kind(ctx, "Antibody", "REAGENT")
    kept = (
        await run(
            ctx,
            BEHAVIOURS,
            {
                "input": {
                    "id": antibody,
                    "behaviours": [
                        {
                            "storable": {
                                "temperature": -20,
                                "note": "protected from light",
                            }
                        }
                    ],
                }
            },
        )
    )["updateEntityKind"]["behaviours"]
    assert kept == [
        {
            "type": "STORABLE",
            "perEntity": False,
            "storageConditions": {"temperature": -20.0, "note": "protected from light"},
        }
    ]
    colder = (
        await run(
            ctx,
            BEHAVIOURS,
            {
                "input": {
                    "id": antibody,
                    "behaviours": [{"storable": {"temperature": -80}}],
                }
            },
        )
    )["updateEntityKind"]["behaviours"]
    assert colder[0]["storageConditions"] == {"temperature": -80.0, "note": None}
    assert "Where each Antibody is, is its placement" in await refused(
        ctx,
        BEHAVIOURS,
        {"input": {"id": antibody, "behaviours": [{"each": {"type": "STORABLE"}}]}},
    )
    # Placing does not need the kind to be storable.
    plain = await entity(ctx, await kind(ctx, "Sample", "SPECIMEN"), "S1")
    shelf = await storage(ctx, name="Shelf")
    assert (await place(ctx, entity=plain, storage=shelf["id"]))["slot"] is None


OFFERED = """
mutation K($input: EnsureEntityKindInput!) {
  ensureEntityKind(input: $input) { behaviours { type offer { vendor catalogNumber packSize } } }
}
"""


async def test_an_offer_ensured_twice_is_one_offer_and_another_vendor_a_second(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context

    async def ensure(*offers: dict) -> list:
        given = {
            "key": "AF488",
            "category": "REAGENT",
            "behaviours": [{"orderable": o} for o in offers],
        }
        found = await run(ctx, OFFERED, {"input": given})
        return [b["offer"] for b in found["ensureEntityKind"]["behaviours"]]

    abcam = {"vendor": "Abcam", "catalogNumber": "ab150169", "packSize": "500 µg"}
    await ensure(abcam)
    # Typed again with stray spaces: the same offer, not a second row.
    assert await ensure({**abcam, "vendor": " Abcam "}) == [abcam]
    thermo = {"vendor": "Thermo Fisher", "catalogNumber": "A-11039", "packSize": None}
    assert await ensure(thermo) == [abcam, thermo]


async def test_another_organization_sees_none_of_it_and_cannot_place_into_it(
    authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    ctx, other = authenticated_context, other_org_context
    _, _, box = await freezer_rack_box(ctx)
    theirs = await entity(other, await kind(other, "Lot", "REAGENT"), "Their lot")

    assert (await run(other, STORAGES, {}))["storages"] == []
    assert await refused(
        other,
        PLACE,
        {"input": {"entity": theirs, "storage": box["id"], "slot": {"label": "A1"}}},
    )


def _prune(*args: str) -> str:
    out = StringIO()
    call_command("prune_organizations", *args, stdout=out, stderr=out)
    return out.getvalue()


async def test_an_organization_with_a_storage_tree_is_pruned(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    _, _, box = await freezer_rack_box(ctx)
    lot = await kind(ctx, "Lot", "REAGENT")
    l1 = await entity(ctx, lot, "Lot 1")
    await place(ctx, entity=l1, storage=box["id"], slot={"label": "A1"})
    await place(ctx, entity=l1, storage=box["id"], slot={"label": "A2"})

    ours = "static_issuer#static_org"
    out = await sync_to_async(_prune)("--only", ours, "--yes")
    assert "Pruned 1 organization(s)" in out, out
    owned = await sync_to_async(prune.in_scope)(
        [await Organization.objects.aget(identifier=ours)]
    )
    assert owned[ours] == {}
    assert not await models.Storage.objects.filter(
        organization=ctx.request.organization
    ).aexists()


# Without `name`: a blind view is worked out per entity until the request can hold it (UniversalRequest has slots).
ENTITY_LOCATIONS = """
query { entities { id placement { slot { label } storage { name } } } }
"""
BOX_CARDS = "query { storages { name occupied capacity layout { capacity } } }"
BOX_GRID = """
query Q($id: ID!) {
  storage(id: $id) { slots { slot { label } placement { slot { label } entity { id } } } }
}
"""
NESTED = "query { placements { entity { placement { slot { label } } } } }"


async def _seed_lots(ctx: HttpContext, box: dict, count: int) -> None:
    lot = await kind(ctx, "Lot", "REAGENT")
    for i in range(count):
        made = await entity(ctx, lot, f"Lot {i}")
        await place(ctx, entity=made, storage=box["id"], slot={"row": 0, "column": i})
        await storage(ctx, name=f"Spare {i}", layout={"rows": 1, "columns": 1})


async def test_a_location_column_box_cards_and_a_box_grid_cost_the_same_for_more_lots(
    authenticated_context: HttpContext,
) -> None:
    from tests.test_placement_queries import _execute

    ctx = authenticated_context
    box = await storage(ctx, name="Box", layout={"rows": 1, "columns": 9})
    await _seed_lots(ctx, box, 2)
    small = [(await _execute(ctx, q))[1] for q in (ENTITY_LOCATIONS, BOX_CARDS, NESTED)]
    grid_small = await _execute_with(ctx, BOX_GRID, box["id"])

    await models.Placement.objects.all().adelete()
    await models.Entity.objects.all().adelete()
    await models.Storage.objects.exclude(pk=box["id"]).adelete()
    await _seed_lots(ctx, box, 5)
    data, entity_queries = await _execute(ctx, ENTITY_LOCATIONS)
    assert len(data["entities"]) == 5 and data["entities"][0]["placement"]["slot"]
    large = [
        entity_queries,
        (await _execute(ctx, BOX_CARDS))[1],
        (await _execute(ctx, NESTED))[1],
    ]
    assert large == small, f"queries grow with the lots: {small} for 2, {large} for 5"
    assert await _execute_with(ctx, BOX_GRID, box["id"]) == grid_small


async def _execute_with(ctx: HttpContext, query: str, storage_id: str) -> int:
    from tests.test_placement_queries import QueryCounter, _fresh_request

    await schema.execute(
        query, context_value=_fresh_request(ctx), variable_values={"id": storage_id}
    )
    with QueryCounter() as counter:
        result = await schema.execute(
            query, context_value=_fresh_request(ctx), variable_values={"id": storage_id}
        )
    assert not result.errors, result.errors
    return len(counter)


async def test_a_refusal_names_a_lot_by_its_code_to_whoever_is_blind_to_it(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    owner, blind = authenticated_context, bot_context
    box = await storage(owner, name="Box 12", layout={"rows": 9, "columns": 9})
    lot = await kind(owner, "Lot", "REAGENT")
    secret = await entity(owner, lot, "Lot 2291")
    other = await entity(owner, lot, "Lot 2292")
    project = (
        await run(
            owner,
            "mutation C($input: CreateProjectInput!) { createProject(input: $input) { id } }",
            {"input": {"name": "Blind study", "entities": [secret]}},
        )
    )["createProject"]["id"]
    await run(
        owner,
        "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }",
        {"input": {"id": project, "blind": ["2"]}},
    )
    await place(owner, entity=secret, storage=box["id"], slot={"label": "C4"})

    asked = {"entity": other, "storage": box["id"], "slot": {"label": "C4"}}
    seen = await refused(blind, PLACE, {"input": asked})
    assert "C4 in Box 12 holds" in seen and "Lot 2291" not in seen, seen
    assert "Lot 2291" in await refused(owner, PLACE, {"input": asked})
