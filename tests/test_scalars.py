"""Scalars (RFC-13): one value in a space of no axes, found again through its derivation edge."""

import pytest
from kante.context import HttpContext

from core.models import ArrayDataset
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

CREATE = """
mutation Create($input: ScalarInput!) {
  createScalarDataset(input: $input) { id key magnitude unit code descriptors supersedes { id } derivedFrom { kind } }
}
"""
LIST = """
query List($filters: ScalarDatasetFilter) { scalarDatasets(filters: $filters) { id key } }
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


def quantity(
    dataset: ArrayDataset,
    key: str = "ais_suite/threshold_distance",
    magnitude: float = 31.2,
    unit: str = "µm",
    **extra: object,
) -> dict:
    return {
        "key": key,
        "magnitude": magnitude,
        "unit": unit,
        "derivedFrom": [{"kind": "DATASET", "dataset": str(dataset.pk)}],
        **extra,
    }


async def test_a_scalar_is_found_from_what_it_was_derived_from(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    other = await seed.create_array_dataset(
        ctx, "Other", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    first = (await run(ctx, CREATE, {"input": quantity(raw)}))["createScalarDataset"]
    assert first["derivedFrom"] == [{"kind": "UNMAPPABLE"}]
    assert first["descriptors"]["@mikro/scalar_key"] == "ais_suite/threshold_distance"
    fixed = (
        await run(
            ctx,
            CREATE,
            {"input": quantity(raw, magnitude=30.9, supersedes=first["id"])},
        )
    )["createScalarDataset"]
    await run(ctx, CREATE, {"input": quantity(other)})

    found = await run(
        ctx,
        LIST,
        {
            "filters": {
                "derivedFrom": {"kind": "dataset", "id": str(raw.pk)},
                "current": True,
            }
        },
    )
    assert [s["id"] for s in found["scalarDatasets"]] == [fixed["id"]]


async def test_a_scalar_states_no_transform(authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    raw = await seed.create_array_dataset(
        ctx, "Raw", axes=seed.YX_AXES, shapes=[[8, 8]]
    )
    entry = {
        "kind": "DATASET",
        "dataset": str(raw.pk),
        "transform": {"kind": "IDENTITY"},
    }
    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={"input": {**quantity(raw), "derivedFrom": [entry]}},
    )
    assert result.errors and "no axes" in result.errors[0].message
