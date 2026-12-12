"""Relations between entities: curated relation types, taken up by kinds as RELATES behaviours,
the same for every one (a kind to a kind) or each its own (entity to entity, at features);
taken away, archived (hidden, kept) until an admin deletes them."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KIND = "mutation K($input: EnsureEntityKindInput!) { ensureEntityKind(input: $input) { id } }"
ENTITY = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
TYPE = """
mutation T($input: CreateRelationTypeInput!) {
  createRelationType(input: $input) { id label inverseLabel symmetric targets { label } }
}
"""
UPDATE_TYPE = "mutation U($input: UpdateRelationTypeInput!) { updateRelationType(input: $input) { targets { label } } }"
DELETE_TYPE = (
    "mutation D($input: DeleteRelationTypeInput!) { deleteRelationType(input: $input) }"
)
BEHAVIOURS = """
mutation B($input: UpdateEntityKindInput!) {
  updateEntityKind(input: $input) {
    behaviours { type perEntity target { label } relation { label } }
    archivedRelations { type { label } count }
  }
}
"""
RELATE = """
mutation R($input: CreateRelationInput!) {
  createRelation(input: $input) { id sourceFeature targetFeature source { name } target { name } type { label } }
}
"""
RELATIONS = """
query Q($id: ID!) {
  entity(id: $id) { relations { type { label inverseLabel } source { name } target { name } sourceFeature } }
}
"""
FEATURE = (
    "mutation A($input: AddKindFeatureInput!) { addKindFeature(input: $input) { id } }"
)
DELETE_ARCHIVED = "mutation X($input: DeleteKindRelationsInput!) { deleteKindRelations(input: $input) { archivedRelations { count } } }"
DELETE_ENTITY = "mutation Y($id: ID!, $cascade: Boolean!) { deleteEntity(input: {id: $id, cascade: $cascade}) }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def refused(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, "expected a refusal"
    return str(result.errors[0].message)


async def kind(ctx: HttpContext, key: str, category: str) -> str:
    given = {"key": key, "category": category}
    return (await run(ctx, KIND, {"input": given}))["ensureEntityKind"]["id"]


async def entity(ctx: HttpContext, kind_id: str, name: str) -> str:
    return (await run(ctx, ENTITY, {"input": {"kind": kind_id, "name": name}}))[
        "createEntity"
    ]["id"]


async def behaviours(ctx: HttpContext, kind_id: str, *specs: dict) -> dict:
    return (
        await run(
            ctx, BEHAVIOURS, {"input": {"id": kind_id, "behaviours": list(specs)}}
        )
    )["updateEntityKind"]


async def test_each_cell_synapses_onto_cells_of_its_own_at_its_features(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    cell, mouse = (
        await kind(ctx, "Cell", "STRUCTURE"),
        await kind(ctx, "Mouse", "SPECIMEN"),
    )
    synapses = (
        await run(
            ctx,
            TYPE,
            {
                "input": {
                    "label": "Synapses onto",
                    "inverseLabel": "Receives synapses from",
                    "targets": [cell],
                }
            },
        )
    )["createRelationType"]
    assert synapses["symmetric"] is False
    assert synapses["targets"] == [{"label": "Cell"}]

    c12, c40, m7 = (
        await entity(ctx, cell, "Cell 12"),
        await entity(ctx, cell, "Cell 40"),
        await entity(ctx, mouse, "M7"),
    )
    asked = {"type": synapses["id"], "source": c12, "target": c40}
    assert "add that behaviour to the kind first" in await refused(
        ctx, RELATE, {"input": asked}
    )

    kinds = await behaviours(
        ctx, cell, {"each": {"type": "RELATES", "relation": synapses["id"]}}
    )
    assert kinds["behaviours"] == [
        {
            "type": "RELATES",
            "perEntity": True,
            "target": None,
            "relation": {"label": "Synapses onto"},
        }
    ]
    await run(ctx, FEATURE, {"input": {"kind": cell, "feature": {"key": "ais"}}})
    made = (await run(ctx, RELATE, {"input": {**asked, "sourceFeature": "ais"}}))[
        "createRelation"
    ]
    assert made["source"] == {"name": "Cell 12"} and made["sourceFeature"] == "ais"

    assert "points to Cell, not Mouse" in await refused(
        ctx, RELATE, {"input": {**asked, "target": m7}}
    )
    assert "has no feature `dendrite`" in await refused(
        ctx, RELATE, {"input": {**asked, "targetFeature": "dendrite"}}
    )
    assert "already synapses onto" in await refused(
        ctx, RELATE, {"input": {**asked, "sourceFeature": "ais"}}
    )
    assert "cannot relate to itself" in await refused(
        ctx, RELATE, {"input": {**asked, "target": c12}}
    )

    # The target reads it too, by the inverse.
    incoming = (await run(ctx, RELATIONS, {"id": c40}))["entity"]["relations"]
    assert incoming == [
        {
            "type": {
                "label": "Synapses onto",
                "inverseLabel": "Receives synapses from",
            },
            "source": {"name": "Cell 12"},
            "target": {"name": "Cell 40"},
            "sourceFeature": "ais",
        }
    ]
    assert "already point to other kinds" in await refused(
        ctx, UPDATE_TYPE, {"input": {"id": synapses["id"], "targets": [mouse]}}
    )
    assert "Kinds or relations still use" in await refused(
        ctx, DELETE_TYPE, {"input": {"id": synapses["id"]}}
    )
    # A cell still related is not trashed unless asked to take its relations too.
    assert "relations" in await refused(
        ctx, DELETE_ENTITY, {"id": c40, "cascade": False}
    )
    await run(ctx, DELETE_ENTITY, {"id": c40, "cascade": True})
    assert (await run(ctx, RELATIONS, {"id": c12}))["entity"]["relations"] == []


async def test_every_one_of_a_kind_relates_to_a_kind_and_the_same_both_ways_is_one(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    purkinje, dcn, mouse = (
        await kind(ctx, "Purkinje", "STRUCTURE"),
        await kind(ctx, "DCN", "STRUCTURE"),
        await kind(ctx, "Mouse", "SPECIMEN"),
    )
    projects = (await run(ctx, TYPE, {"input": {"label": "Projects to"}}))[
        "createRelationType"
    ]
    kinds = await behaviours(
        ctx, purkinje, {"relates": {"relation": projects["id"], "target": dcn}}
    )
    assert kinds["behaviours"] == [
        {
            "type": "RELATES",
            "perEntity": False,
            "target": {"label": "DCN"},
            "relation": {"label": "Projects to"},
        }
    ]
    assert "Say which kind" not in str(kinds)

    litter = (await run(ctx, TYPE, {"input": {"label": "Littermate of"}}))[
        "createRelationType"
    ]
    assert litter["symmetric"] is True
    await behaviours(
        ctx, mouse, {"each": {"type": "RELATES", "relation": litter["id"]}}
    )
    m7, m8 = await entity(ctx, mouse, "M7"), await entity(ctx, mouse, "M8")
    await run(
        ctx, RELATE, {"input": {"type": litter["id"], "source": m7, "target": m8}}
    )
    assert "already littermate of" in await refused(
        ctx, RELATE, {"input": {"type": litter["id"], "source": m8, "target": m7}}
    ), "the same both ways: the pair either way round is one relation"
    assert "There is a relation type" in await refused(
        ctx, TYPE, {"input": {"label": "littermate of"}}
    )


async def test_a_relation_taken_away_is_archived_until_an_admin_deletes_it(
    authenticated_context: HttpContext, editor_context: HttpContext
) -> None:
    ctx = authenticated_context
    mouse = await kind(ctx, "Mouse", "SPECIMEN")
    litter = (await run(ctx, TYPE, {"input": {"label": "Littermate of"}}))[
        "createRelationType"
    ]
    each = {"each": {"type": "RELATES", "relation": litter["id"]}}
    await behaviours(ctx, mouse, each)
    m7, m8 = await entity(ctx, mouse, "M7"), await entity(ctx, mouse, "M8")
    await run(
        ctx, RELATE, {"input": {"type": litter["id"], "source": m7, "target": m8}}
    )

    gone = await behaviours(ctx, mouse)
    assert gone["archivedRelations"] == [
        {"type": {"label": "Littermate of"}, "count": 1}
    ]
    assert (await run(ctx, RELATIONS, {"id": m7}))["entity"]["relations"] == []

    back = await behaviours(ctx, mouse, each)
    assert back["archivedRelations"] == []
    assert len((await run(ctx, RELATIONS, {"id": m7}))["entity"]["relations"]) == 1

    await behaviours(ctx, mouse)
    asked = {"input": {"kind": mouse, "type": litter["id"]}}
    await refused(editor_context, DELETE_ARCHIVED, asked)
    await refused(editor_context, TYPE, {"input": {"label": "Sibling of"}})
    assert (await run(ctx, DELETE_ARCHIVED, asked))["deleteKindRelations"][
        "archivedRelations"
    ] == []
    await behaviours(ctx, mouse, each)
    assert (await run(ctx, RELATIONS, {"id": m7}))["entity"]["relations"] == []
