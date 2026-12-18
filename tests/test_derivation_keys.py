"""A derived container is made only with a key, named by its source and key, and found by it."""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core.logic import graph as graph_logic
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
                    "data": str(store.pk),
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
                    "data": str(store.pk),
                    "axes": axes,
                    "derivedFrom": [source_entry],
                }
            },
        )
        sourceless = await schema.execute(
            DERIVE,
            context_value=ctx,
            variable_values={
                "input": {"key": "mask", "data": str(store.pk), "axes": axes}
            },
        )
        root = await schema.execute(
            ROOT_WITH_SOURCE,
            context_value=ctx,
            variable_values={
                "input": {
                    "name": "Sneaky",
                    "data": str(store.pk),
                    "axes": axes,
                    "derivedFrom": [source_entry],
                }
            },
        )
    assert not made.errors, made.errors
    assert made.data is not None
    derived = made.data["createDerivedArrayDataset"]
    assert derived["name"] == "Source › mask"
    assert derived["key"] == "mask"
    assert reserved.errors and "root" in reserved.errors[0].message
    assert sourceless.errors and "derivedFrom" in sourceless.errors[0].message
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
    assert found.data is not None
    assert [row["id"] for row in found.data["arrayDatasets"]] == [derived["id"]]
    assert {"key": "mask", "kinds": ["ArrayDataset"], "count": 1} in found.data[
        "derivationKeys"
    ]
    assert all(use["key"] != "root" for use in found.data["derivationKeys"])
    steps = {n["key"]: n["steps"] for n in found.data["derivedLineage"]["nodes"]}
    assert steps[f"dataset:{derived['id']}"] == [1]


CORRECTED = """
query C($id: ID!, $whole: ID!, $start: LineageRootInput!) {
  arrayDataset(id: $id) {
    derivedFrom { role origin creatorClient { app } }
    placementOn(lens: $whole) { problem affine { matrix inputAxes outputAxes } }
  }
  lineage(start: $start, up: 2, down: 0) { edges { source target role primary sourceLens } }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_corrected_mask_says_what_each_source_was(
    authenticated_context: HttpContext,
) -> None:
    """Painted through a lens pinning an axis the mask drops; corrected from the first mask. Each edge has its role."""
    ctx = authenticated_context
    image = await seed.create_array_dataset(ctx, "Image")  # (c, y, x)
    whole = await seed.create_lens(ctx, image, slices=[])
    seen = await seed.channel_lens(ctx, whole, 1)
    yx = [{"name": name, "type": "SPACE"} for name in ("y", "x")]
    painted = {
        "kind": "LENS",
        "lens": str(seen.pk),
        "role": "traced_on",
        "valueRelation": "CATEGORIZED",
        "transform": {
            "kind": "BY_DIMENSION",
            "parts": [
                {"kind": "IDENTITY", "inputAxes": ["y", "x"], "outputAxes": ["y", "x"]}
            ],
        },
    }

    async def make(index: int, sources: list[dict]) -> ExecutionResult:
        store = await ZarrStore.objects.acreate(
            organization=ctx.request.organization,
            key=f"corrected-{index}",
            bucket="zarr",
            shape=[64, 64],
            chunks=[64, 64],
            version="3",
            dtype="uint32",
            populated=True,
        )
        with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
            return await schema.execute(
                DERIVE,
                context_value=ctx,
                variable_values={
                    "input": {
                        "key": "mask",
                        "data": str(store.pk),
                        "axes": yx,
                        "judgedFrom": sources,
                    }
                },
            )

    first = await make(0, [painted])
    assert not first.errors, first.errors
    assert first.data is not None
    old = first.data["createDerivedArrayDataset"]["id"]
    second = await make(
        1, [painted, {"kind": "DATASET", "dataset": old, "role": "corrected"}]
    )
    assert not second.errors, second.errors
    assert second.data is not None
    new = second.data["createDerivedArrayDataset"]["id"]

    result = await schema.execute(
        CORRECTED,
        context_value=ctx,
        variable_values={
            "id": new,
            "whole": str(whole.pk),
            "start": {"kind": "DATASET", "id": new},
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    edges = result.data["arrayDataset"]["derivedFrom"]
    assert [(edge["role"], edge["origin"]) for edge in edges] == [
        ("traced_on", "JUDGED"),
        ("corrected", "JUDGED"),
    ]
    assert all(edge["creatorClient"]["app"] == "static_app" for edge in edges)
    # On the image as painted, through the lens' own space.
    placement = result.data["arrayDataset"]["placementOn"]
    assert placement["problem"] is None
    rows = dict(
        zip(
            placement["affine"]["outputAxes"],
            placement["affine"]["matrix"],
            strict=True,
        )
    )
    y = placement["affine"]["inputAxes"].index("y")
    assert rows["y"][y] == 1.0 and rows["y"][-1] == 0.0
    walked = {
        (edge["source"], edge["target"]): edge
        for edge in result.data["lineage"]["edges"]
    }
    direct = walked[(f"dataset:{image.pk}", f"dataset:{new}")]
    assert (direct["role"], direct["primary"]) == ("traced_on", True)
    assert direct["sourceLens"] == str(seen.pk)
    assert walked[(f"dataset:{old}", f"dataset:{new}")]["role"] == "corrected"
    assert await sync_to_async(graph_logic.categorized_dataset_ids)(
        [int(old), int(new)]
    ) == {int(old), int(new)}, "both draw as labels"

    # The lens stays while a mask rests on it.
    kept = await schema.execute(
        "mutation D($id: ID!) { deleteLens(input: {id: $id}) }",
        context_value=ctx,
        variable_values={"id": str(seen.pk)},
    )
    assert kept.errors and "derived from its selection" in kept.errors[0].message

    named = await make(2, [{**painted, "role": "MAP2 channel"}])
    assert named.errors and "role" in named.errors[0].message
