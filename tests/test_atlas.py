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
  createAtlas(input: $input) { id }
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
query Read($dataset: ID!, $atlas: ID!, $subtree: [Int!]!) {
  arrayDataset(id: $dataset) { derivedFrom { id } }
  atlas(id: $atlas) { claimedDatasets(indices: $subtree) { id } claims(dataset: $dataset) }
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
            {"name": "acronym", "dtype": "VARCHAR", "role": "LABEL"},
            {"name": "parent", "dtype": "BIGINT", "role": "PARENT"},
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
        },
    )
    allen = atlas["createAtlas"]["id"]
    stack = await seed.create_array_dataset(ctx, "confocal", axes=seed.ZYX_AXES)

    claim = await _run(
        ctx,
        CLAIM,
        input={"dataset": str(stack.pk), "atlas": allen, "index": 382, "name": "CA1"},
    )
    assert claim["claimAtlasStructure"]["parts"] == [
        {"kind": "CONSTANT", "constant": [382]}
    ]

    # "HPF or below" is a subtree the caller read off the PARENT column.
    read = await _run(
        ctx, READ, dataset=str(stack.pk), atlas=allen, subtree=[1089, 382]
    )
    assert read["arrayDataset"]["derivedFrom"] == [], "a claim is a key, not lineage"
    assert read["atlas"]["claimedDatasets"] == [{"id": str(stack.pk)}]
    assert read["atlas"]["claims"] == [382]
    only_hpf = await _run(ctx, READ, dataset=str(stack.pk), atlas=allen, subtree=[1089])
    assert only_hpf["atlas"]["claimedDatasets"] == [], "a claim is not its parent's"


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
    mouse = (await _run(ctx, SPECIMEN, key="Mouse"))["ensureEntityKind"]["id"]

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
        input={"dataset": str(stack.pk), "atlas": lateral["id"], "index": 1},
    )
    assert names(await _run(ctx, SUGGESTED, e=second)) == ["B lateralized", "A plain"]


VIEW = """
query V($e: ID!) {
  previewEntityAtlas(entity: $e) {
    atlas { name }
    scene { id layers { id } }
    data { dataset { id } indices placed }
  }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_entity_in_its_atlas_lists_its_claims(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = (await _run(ctx, SPECIMEN, key="Mouse"))["ensureEntityKind"]["id"]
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
            },
        )
    )["createAtlas"]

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
        ctx, CLAIM, input={"dataset": str(stack.pk), "atlas": atlas["id"], "index": 382}
    )

    view = (await _run(ctx, VIEW, e=animal))["previewEntityAtlas"]
    assert view["atlas"] == {"name": "Allen"}, (
        "found up part_of from the animal's species"
    )
    assert view["data"] == [
        {
            "dataset": {"id": str(stack.pk)},
            "indices": [382],
            "placed": False,
        }
    ]
    assert view["scene"]["layers"] == [], "no volume, nothing placed: an empty frame"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_template_says_which_atlas_it_is_and_of_what(
    authenticated_context: HttpContext,
) -> None:
    """`@mikro/atlas` from the URI reference (no version), `@mikro/species` the kind's key, resolutions as volumes come."""
    ctx = authenticated_context
    frame = await _run(
        ctx,
        SETUP,
        frame={
            "name": "MNI",
            "axes": [{"name": a, "type": "SPACE", "unit": "millimeter"} for a in "zyx"],
        },
    )
    human = await _run(
        ctx,
        "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }",
        input={"key": "human", "label": "Human", "category": "SPECIMEN"},
    )
    made = await _run(
        ctx,
        "mutation A($input: CreateAtlasInput!) { createAtlas(input: $input) { id key descriptors } }",
        input={
            "name": "MNI152",
            "frame": frame["createCoordinateSystem"]["id"],
            "reference": "nifti:mni152/v2009c",
            "species": human["ensureEntityKind"]["id"],
        },
    )
    atlas = made["createAtlas"]
    assert atlas["key"] == "mni152"
    assert atlas["descriptors"]["@mikro/atlas"] == "mni152"
    assert atlas["descriptors"]["@mikro/species"] == "human"
    assert atlas["descriptors"]["@mikro/atlas_resolutions"] == []

    template = await seed.create_array_dataset(ctx, "template", axes=seed.ZYX_AXES)
    await _run(
        ctx,
        "mutation V($input: AddAtlasVolumeInput!) { addAtlasVolume(input: $input) { id } }",
        input={
            "atlas": atlas["id"],
            "dataset": str(template.pk),
            "role": "TEMPLATE",
            "resolution": 1.0,
        },
    )
    read = await _run(
        ctx, "query R($id: ID!) { atlas(id: $id) { descriptors } }", id=atlas["id"]
    )
    assert read["atlas"]["descriptors"]["@mikro/atlas_resolutions"] == ["1.0"]
