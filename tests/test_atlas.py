"""Atlases (RFC-14): a region claim is a CONSTANT key, never lineage."""

import pytest
from kante.context import HttpContext

from core import models as core_models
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
    assert result.data is not None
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


SPECIES = """
mutation K($key: String!) { ensureEntityKind(input: {key: $key, category: SUBJECT}) { id } }
"""
SPECIMEN = """
mutation K($key: String!) { ensureEntityKind(input: {key: $key, category: SPECIMEN}) { id } }
"""
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
SUGGESTED = "query S($e: ID!) { suggestedAtlases(entity: $e) { name } }"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_entity_finds_its_atlas_up_part_of_the_used_one_first(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = (await _run(ctx, SPECIES, key="Mouse"))["ensureEntityKind"]["id"]

    async def atlas(name: str) -> dict:
        table = await _table(
            ctx,
            f"{name} structures",
            [
                {
                    "name": "i",
                    "dtype": "BIGINT",
                    "role": "COORDINATE",
                    "axisType": "INDEX",
                }
            ],
        )
        frame = await _run(
            ctx,
            SETUP,
            frame={
                "name": name,
                "axes": [
                    {"name": a, "type": "SPACE", "unit": "micrometer"} for a in "zyx"
                ],
            },
        )
        created = await _run(
            ctx,
            CREATE_ATLAS,
            input={
                "name": name,
                "frame": frame["createCoordinateSystem"]["id"],
                "structureTable": table["id"],
                "species": mouse,
                "structures": [{"index": 1, "acronym": "root", "name": "root"}],
            },
        )
        return created["createAtlas"]

    await atlas("A plain")
    lateral = await atlas("B lateralized")

    async def entity(kind_key: str, name: str, part_of: str | None = None) -> str:
        data = await _run(
            ctx, ENTITY, input={"kindKey": kind_key, "name": name, "partOf": part_of}
        )
        return data["createEntity"]["id"]

    animal = await entity("Mouse", "Mouse 7")
    await _run(ctx, SPECIMEN, key="Slice")
    first, second = (
        await entity("Slice", "Slice 1", animal),
        await entity("Slice", "Slice 2", animal),
    )
    names = lambda d: [a["name"] for a in d["suggestedAtlases"]]  # noqa: E731
    assert names(await _run(ctx, SUGGESTED, e=second)) == ["A plain", "B lateralized"]

    # Slice 1's data is registered in the lateralized atlas: Slice 2 is offered it first.
    stack = await seed.create_array_dataset(ctx, "slice 1", axes=seed.ZYX_AXES)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=ctx.request.organization, coordinates={}
    )
    await _run(
        ctx,
        "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }",
        input={
            "verb": "MEASURES",
            "entity": first,
            "source": {"anchor": str(anchor.pk)},
        },
    )
    await _run(
        ctx,
        CLAIM,
        input={"dataset": str(stack.pk), "structure": lateral["structures"][0]["id"]},
    )
    assert names(await _run(ctx, SUGGESTED, e=second)) == ["B lateralized", "A plain"]


VIEW = """
query V($e: ID!) {
  previewEntityAtlas(entity: $e) {
    atlas { name }
    scene { id layers { id } }
    data { dataset { id } structures { acronym } placed }
  }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_entity_in_its_atlas_lights_its_claims_and_everything_below(
    authenticated_context: HttpContext,
) -> None:
    from asgiref.sync import sync_to_async

    from atlas import models as atlas_models
    from atlas.scene import lit_indices

    ctx = authenticated_context
    mouse = (await _run(ctx, SPECIES, key="Mouse"))["ensureEntityKind"]["id"]
    table = await _table(
        ctx,
        "structures",
        [{"name": "i", "dtype": "BIGINT", "role": "COORDINATE", "axisType": "INDEX"}],
    )
    frame = await _run(
        ctx,
        SETUP,
        frame={
            "name": "CCF",
            "axes": [{"name": a, "type": "SPACE", "unit": "micrometer"} for a in "zyx"],
        },
    )
    atlas = (
        await _run(
            ctx,
            CREATE_ATLAS,
            input={
                "name": "Allen",
                "frame": frame["createCoordinateSystem"]["id"],
                "structureTable": table["id"],
                "species": mouse,
                "structures": [
                    {"index": 1089, "acronym": "HPF", "name": "Hippocampal formation"},
                    {
                        "index": 382,
                        "acronym": "CA1",
                        "name": "Field CA1",
                        "parent": 1089,
                    },
                    {
                        "index": 391,
                        "acronym": "CA1sp",
                        "name": "CA1 pyramidal",
                        "parent": 382,
                    },
                ],
            },
        )
    )["createAtlas"]
    by_acronym = {s["acronym"]: s["id"] for s in atlas["structures"]}

    animal = (await _run(ctx, ENTITY, input={"kindKey": "Mouse", "name": "Mouse 7"}))[
        "createEntity"
    ]["id"]
    await _run(ctx, SPECIMEN, key="Slice")
    slice_ = (
        await _run(
            ctx, ENTITY, input={"kindKey": "Slice", "name": "Slice 1", "partOf": animal}
        )
    )["createEntity"]["id"]
    stack = await seed.create_array_dataset(ctx, "slice 1", axes=seed.ZYX_AXES)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=stack, organization=ctx.request.organization, coordinates={}
    )
    await _run(
        ctx,
        "mutation M($input: CreateInstanceMentionInput!) { createInstanceMention(input: $input) { id } }",
        input={
            "verb": "MEASURES",
            "entity": slice_,
            "source": {"anchor": str(anchor.pk)},
        },
    )
    await _run(
        ctx, CLAIM, input={"dataset": str(stack.pk), "structure": by_acronym["CA1"]}
    )

    view = (await _run(ctx, VIEW, e=animal))["previewEntityAtlas"]
    assert view["atlas"] == {"name": "Allen"}, (
        "found up part_of from the animal's species"
    )
    assert view["data"] == [
        {
            "dataset": {"id": str(stack.pk)},
            "structures": [{"acronym": "CA1"}],
            "placed": False,
        }
    ]
    assert view["scene"]["layers"] == [], "no volume, nothing placed: an empty frame"

    ca1 = await sync_to_async(atlas_models.AtlasStructure.objects.get)(
        pk=by_acronym["CA1"]
    )
    assert await sync_to_async(lit_indices)({ca1.pk}) == [382, 391], (
        "voxels hold leaves"
    )
