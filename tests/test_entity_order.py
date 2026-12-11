"""`entities(ordering: [{attribute: {key, order}}])`: a CHOICE in its declared order, a number as a number."""

import pytest
from kante.context import HttpContext

from tests.test_entity_search import run

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
ORDERED = "query O($key: String!) { entities(ordering: [{attribute: {key: $key, order: ASC_NULLS_LAST}}]) { name } }"


async def test_entities_sort_by_what_they_record(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    status = [{"value": v} for v in ("present", "used", "missing")]
    attributes = [
        {"key": "status", "type": "CHOICE", "choices": status},
        {"key": "volume", "type": "FLOAT", "unit": "microliter"},
    ]
    tube = {"key": "Tube", "category": "SPECIMEN", "attributes": attributes}
    await run(ctx, KIND, {"input": tube})
    for name, values in (
        ("a", {"status": "missing", "volume": 100}),
        ("b", {"status": "present", "volume": 20}),
        ("c", {"status": "used"}),
        ("d", {}),
    ):
        await run(
            ctx,
            ENTITY,
            {"input": {"kindKey": "Tube", "name": name, "attributes": values}},
        )

    status_order = await run(ctx, ORDERED, {"key": "status"})
    assert [e["name"] for e in status_order["entities"]] == ["b", "c", "a", "d"]
    volume_order = await run(ctx, ORDERED, {"key": "volume"})
    assert [e["name"] for e in volume_order["entities"]][:2] == ["b", "a"]
