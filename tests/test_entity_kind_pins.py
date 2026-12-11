"""A kind pinned to your home: `pinEntityKind`, read back as `pinned` and `entityKinds(filters: {pinned})`."""

import pytest
from kante.context import HttpContext

from tests.test_entity_search import _kind, run

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

PIN = "mutation P($id: ID!, $pin: Boolean!) { pinEntityKind(input: {id: $id, pin: $pin}) { id pinned } }"
PINNED = "query K($pinned: Boolean) { entityKinds(filters: {pinned: $pinned}) { label pinned } }"


async def test_a_kind_is_pinned_and_unpinned(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = await _kind(ctx, "Mouse", category="SPECIMEN")
    await _kind(ctx, "Slice", category="SPECIMEN")

    pinned = (await run(ctx, PIN, {"id": mouse, "pin": True}))["pinEntityKind"]
    assert pinned == {"id": mouse, "pinned": True}
    assert (await run(ctx, PINNED, {"pinned": True}))["entityKinds"] == [
        {"label": "Mouse", "pinned": True}
    ]
    others = (await run(ctx, PINNED, {"pinned": False}))["entityKinds"]
    assert [kind["label"] for kind in others] == ["Slice"]

    await run(ctx, PIN, {"id": mouse, "pin": False})
    assert (await run(ctx, PINNED, {"pinned": True}))["entityKinds"] == []
