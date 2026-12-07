"""Atlases (RFC-14): a region claim is a CONSTANT key, never lineage."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema
from tests import seed
from tests.test_attribute_plans import _table

SETUP = """
mutation Setup($frame: CreateCoordinateSystemInput!) {
  createCoordinateSystem(input: $frame) { id }
}
"""

CREATE_ATLAS = """
mutation Atlas($input: CreateAtlasInput!) {
  createAtlas(input: $input) { id structures { id index acronym } }
}
"""

CLAIM = """
mutation Claim($input: ClaimAtlasStructureInput!) {
  claimAtlasStructure(input: $input) {
    id
    ... on ByDimensionTransformation { parts { kind constant } }
  }
}
"""

READ = """
query Read($dataset: ID!, $root: ID!) {
  arrayDataset(id: $dataset) { derivedFrom { id } }
  atlasStructure(id: $root) { claimedDatasets { id } }
  atlasStructures(filters: {claimedBy: $dataset}) { acronym }
}
"""


async def _run(ctx: HttpContext, query: str, **variables: object) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    return result.data


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_region_claim_keys_the_structure_space_and_is_no_derivation(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    table = await _table(
        ctx,
        "structures",
        [
            {"name": "i", "dtype": "BIGINT", "role": "COORDINATE", "axisType": "INDEX"},
            {"name": "acronym", "dtype": "VARCHAR", "role": "ATTRIBUTE"},
        ],
    )
    frame = await _run(
        ctx,
        SETUP,
        frame={
            "name": "CCF",
            "axes": [{"name": a, "type": "SPACE", "unit": "micrometer"} for a in "zyx"],
        },
    )
    atlas = await _run(
        ctx,
        CREATE_ATLAS,
        input={
            "name": "Allen",
            "frame": frame["createCoordinateSystem"]["id"],
            "structureTable": table["id"],
            "structures": [
                {"index": 1089, "acronym": "HPF", "name": "Hippocampal formation"},
                {"index": 382, "acronym": "CA1", "name": "Field CA1", "parent": 1089},
            ],
        },
    )
    by_acronym = {s["acronym"]: s["id"] for s in atlas["createAtlas"]["structures"]}
    stack = await seed.create_array_dataset(ctx, "confocal", axes=seed.ZYX_AXES)

    claim = await _run(
        ctx, CLAIM, input={"dataset": str(stack.pk), "structure": by_acronym["CA1"]}
    )
    assert claim["claimAtlasStructure"]["parts"] == [
        {"kind": "CONSTANT", "constant": [382]}
    ]

    read = await _run(ctx, READ, dataset=str(stack.pk), root=by_acronym["HPF"])
    assert read["arrayDataset"]["derivedFrom"] == [], "a claim is a key, not lineage"
    assert read["atlasStructure"]["claimedDatasets"] == [{"id": str(stack.pk)}]
    assert read["atlasStructures"] == [{"acronym": "CA1"}]
