"""The `part_of` tree as a table: written as entities are made, gone with them, rebuilt by its job."""

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from kante.context import HttpContext

from entity import ancestry, models
from tests.test_storage import entity, kind, names

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

PART = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"


async def part(ctx: HttpContext, kind_id: str, name: str, of: str) -> str:
    from tests.test_storage import run

    made = await run(
        ctx, PART, {"input": {"kind": kind_id, "name": name, "partOf": of}}
    )
    return made["createEntity"]["id"]


def _rows() -> set[tuple[str, str, int]]:
    return {
        (r.ancestor.name, r.descendant.name, r.depth)
        for r in models.EntityAncestry.objects.select_related("ancestor", "descendant")
    }


async def test_an_entity_is_made_with_a_row_for_itself_and_each_thing_it_is_part_of(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    k = await kind(ctx, "Thing", "SPECIMEN")
    mouse = await entity(ctx, k, "Mouse 7")
    slice_ = await part(ctx, k, "Slice 3", mouse)
    await part(ctx, k, "Cell 12", slice_)

    assert await sync_to_async(_rows)() == {
        ("Mouse 7", "Mouse 7", 0),
        ("Slice 3", "Slice 3", 0),
        ("Mouse 7", "Slice 3", 1),
        ("Cell 12", "Cell 12", 0),
        ("Slice 3", "Cell 12", 1),
        ("Mouse 7", "Cell 12", 2),
    }
    assert await names(ctx, {"partOf": {"entity": mouse}}) == ["Cell 12", "Slice 3"]
    assert await names(ctx, {"partOf": {"entity": mouse, "depth": 1}}) == ["Slice 3"]


async def test_the_repair_job_rebuilds_the_table_and_changes_nothing_the_second_time(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    k = await kind(ctx, "Thing", "SPECIMEN")
    mouse = await entity(ctx, k, "Mouse 7")
    await part(ctx, k, "Slice 3", mouse)
    before = await sync_to_async(_rows)()

    # What a build without the table leaves behind, and a row nothing implies.
    await models.EntityAncestry.objects.filter(depth=1).adelete()
    stray = await models.Entity.objects.aget(name="Slice 3")
    await models.EntityAncestry.objects.filter(descendant=stray, depth=0).aupdate(
        depth=3
    )

    assert await sync_to_async(ancestry.rebuild)() == (2, 1)
    assert await sync_to_async(_rows)() == before
    assert await sync_to_async(ancestry.rebuild)() == (0, 0)
    await sync_to_async(call_command)("repair_entity_tables")
