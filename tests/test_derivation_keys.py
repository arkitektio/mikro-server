"""A derived container is made only with a key, named by its source and key, and found by it."""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from kante.context import HttpContext

from mikro_server.schema import schema
from tests import seed

DERIVE = """
mutation D($input: CreateDerivedArrayDatasetInput!) {
  createDerivedArrayDataset(input: $input) { id name key folder { id } }
}
"""

FOUND = """
query F($key: DerivationKey!, $start: LineageRootInput!) {
  arrayDatasets(filters: { key: $key }) { id }
  derivationKeys { key kinds count }
  derivedLineage(start: $start, steps: [{ key: $key }]) { nodes { key steps } }
}
"""

ROOT_WITH_SOURCE = """
mutation R($input: CreateArrayDatasetInput!) { createArrayDataset(input: $input) { id } }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_derived_dataset_is_named_and_found_by_its_key(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    source = await seed.create_array_dataset(ctx, "Source")
    lens = await seed.create_lens(ctx, source, slices=[])
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key="derived-mask",
        bucket="zarr",
        shape=[3, 64, 64],
        chunks=[3, 64, 64],
        version="3",
        dtype="uint8",
        populated=True,
    )
    source_entry = {
        "kind": "LENS",
        "lens": str(lens.pk),
        "transform": {"kind": "IDENTITY"},
    }
    axes = [{"name": a.name, "type": a.type.value} for a in seed.SIMPLE_AXES]

    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        made = await schema.execute(
            DERIVE,
            context_value=ctx,
            variable_values={
                "input": {
                    "key": "mask",
                    "data": str(store.id),
                    "axes": axes,
                    "derivedFrom": [source_entry],
                }
            },
        )
        reserved = await schema.execute(
            DERIVE,
            context_value=ctx,
            variable_values={
                "input": {
                    "key": "root",
                    "data": str(store.id),
                    "axes": axes,
                    "derivedFrom": [source_entry],
                }
            },
        )
        root = await schema.execute(
            ROOT_WITH_SOURCE,
            context_value=ctx,
            variable_values={
                "input": {
                    "name": "Sneaky",
                    "data": str(store.id),
                    "axes": axes,
                    "derivedFrom": [source_entry],
                }
            },
        )
    assert not made.errors, made.errors
    derived = made.data["createDerivedArrayDataset"]
    assert derived["name"] == "Source › mask"
    assert derived["key"] == "mask"
    assert reserved.errors and "root" in reserved.errors[0].message
    assert source.key == "root"
    # A root cannot state a source: derived data has one way in.
    assert root.errors and "derivedFrom" in root.errors[0].message

    found = await schema.execute(
        FOUND,
        context_value=ctx,
        variable_values={
            "key": "mask",
            "start": {"kind": "DATASET", "id": str(source.pk)},
        },
    )
    assert not found.errors, found.errors
    assert [row["id"] for row in found.data["arrayDatasets"]] == [derived["id"]]
    assert {"key": "mask", "kinds": ["ArrayDataset"], "count": 1} in found.data[
        "derivationKeys"
    ]
    assert all(use["key"] != "root" for use in found.data["derivationKeys"])
    steps = {n["key"]: n["steps"] for n in found.data["derivedLineage"]["nodes"]}
    assert steps[f"dataset:{derived['id']}"] == [1]
