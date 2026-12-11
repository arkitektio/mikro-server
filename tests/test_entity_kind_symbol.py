"""A kind's symbol: `updateEntityKind(symbol:)` keeps a LOGO blok, refuses a panel or an off-palette paint, null clears."""

import pytest
from kante.context import HttpContext

from tests.test_entity_search import _kind, run

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

SET = "mutation S($id: ID!, $symbol: String) { updateEntityKind(input: {id: $id, symbol: $symbol}) { symbol { hash componentTree } } }"
LOGO = '<Blok kind="agent" context="logo"><Logo viewBox="0 0 24 24"><Circle cx="12" cy="12" r="8" fill="{}" /></Logo></Blok>'


async def test_a_kind_is_drawn_by_its_symbol(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = await _kind(ctx, "Mouse", category="SPECIMEN")

    drawn = await run(ctx, SET, {"id": mouse, "symbol": LOGO.format("brand-soft")})
    symbol = drawn["updateEntityKind"]["symbol"]
    assert symbol["hash"].startswith("sha256:")
    assert symbol["componentTree"][0]["component"] == "Blok"

    for refused in (
        LOGO.format("#ff0000"),
        '<Blok kind="agent" context="panel"><Logo /></Blok>',
    ):
        with pytest.raises(AssertionError):  # `run` asserts no errors
            await run(ctx, SET, {"id": mouse, "symbol": refused})

    cleared = await run(ctx, SET, {"id": mouse, "symbol": None})
    assert cleared["updateEntityKind"]["symbol"] is None
