"""Graphs shared across queries are retired by the writes that touch them, and only those."""

import pytest
from kante.context import HttpContext
from pytest_django.fixtures import SettingsWrapper

from core.logic import graph_cache
from mikro_server.schema import schema
from tests import seed
from tests.test_lens_overlap import (
    REACHABLE,
    SQUARE,
    _collection_over,
    _draw,
)
from tests.test_placement_queries import _fresh_request


async def _reachable(ctx: HttpContext, annotation: str) -> set[str]:
    result = await schema.execute(
        REACHABLE,
        context_value=_fresh_request(ctx),
        variable_values={
            "filters": {
                "relatedTo": {"annotation": annotation, "relation": "REACHABLE"}
            }
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return {lens["id"] for lens in result.data["lenses"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_committed_lens_retires_the_shared_graph(
    authenticated_context: HttpContext, settings: SettingsWrapper
) -> None:
    settings.MIKRO_GRAPH_CACHE = True
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "Image")
    whole = await seed.create_lens(ctx, dataset)
    annotation = await _draw(
        ctx, SQUARE, collection=await _collection_over(ctx, dataset)
    )

    assert str(whole.pk) in await _reachable(ctx, annotation)
    kept = set(graph_cache._entries)
    assert kept, "a query keeps its graph"

    await seed.create_array_dataset(ctx, "Elsewhere")
    await _reachable(ctx, annotation)
    assert kept <= set(graph_cache._entries), (
        "a dataset in no space the graphs walked retires none of them"
    )

    crop = await seed.create_lens(
        ctx, dataset, slices=[{"axis": "y", "start": 0, "stop": 4}]
    )

    assert str(crop.pk) in await _reachable(ctx, annotation), (
        "a lens committed after the graph was kept is in the next answer"
    )
