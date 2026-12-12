"""``entityGraph``: what a thing is part of and its parts, its relations and its events, a hop at a time."""

import pytest
from kante.context import HttpContext

from mikro_server.schema import schema

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

GRAPH = """
query G($start: EntityGraphRootInput!, $depth: Int, $fanout: Int, $include: [EntityGraphEdgeKind!]) {
  entityGraph(start: $start, depth: $depth, fanout: $fanout, include: $include) {
    roots truncated
    nodes { key kind name depth hasMore entityKind { key } }
    edges { kind source target label role }
  }
}
"""


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def entity(
    ctx: HttpContext, kind_key: str, name: str, part_of: str | None = None
) -> tuple[str, str]:
    given = {
        "kindKey": kind_key,
        "kindCategory": "SPECIMEN",
        "name": name,
        "partOf": part_of,
    }
    query = "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id kind { id } } }"
    made = (await run(ctx, query, {"input": given}))["createEntity"]
    return made["id"], made["kind"]["id"]


async def test_a_mouse_its_slices_its_littermate_and_its_birth(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    dam, mouse_kind = await entity(ctx, "Mouse", "Dam 1")
    m7, _ = await entity(ctx, "Mouse", "M7")
    m8, _ = await entity(ctx, "Mouse", "M8")
    for n in range(3):
        await entity(ctx, "Slice", f"Slice {n}", part_of=m7)

    littermate = (
        await run(
            ctx,
            "mutation T($input: CreateRelationTypeInput!) { createRelationType(input: $input) { id } }",
            {"input": {"label": "Littermate of"}},
        )
    )["createRelationType"]["id"]
    await run(
        ctx,
        "mutation B($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { id } }",
        {
            "input": {
                "id": mouse_kind,
                "behaviours": [{"each": {"type": "RELATES", "relation": littermate}}],
            }
        },
    )
    await run(
        ctx,
        "mutation R($input: CreateRelationInput!) { createRelation(input: $input) { id } }",
        {"input": {"type": littermate, "source": m7, "target": m8}},
    )
    birth = {
        "category": "OCCURRENCE",
        "name": "Birth",
        "participants": [
            {"role": "mother", "entity": dam},
            {"role": "pup", "entity": m7},
        ],
    }
    await run(
        ctx,
        "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id } }",
        {"input": birth},
    )

    start = {"kind": "ENTITY", "id": m7}
    graph = (await run(ctx, GRAPH, {"start": start, "depth": 2}))["entityGraph"]
    names = {n["name"]: (n["kind"], n["depth"]) for n in graph["nodes"]}
    assert graph["roots"] == [f"entity:{m7}"] and not graph["truncated"]
    assert names == {
        "M7": ("ENTITY", 0),
        "Slice 0": ("ENTITY", 1),
        "Slice 1": ("ENTITY", 1),
        "Slice 2": ("ENTITY", 1),
        "M8": ("ENTITY", 1),
        "Birth": ("EVENT", 1),
        "Dam 1": ("ENTITY", 2),
    }
    edges = {(e["kind"], e["source"], e["target"]) for e in graph["edges"]}
    assert ("RELATION", f"entity:{m7}", f"entity:{m8}") in edges
    assert ("PART_OF", f"entity:{m7}", f"entity:{m7}") not in edges
    assert sum(kind == "PART_OF" for kind, _, _ in edges) == 3
    assert {e["role"] for e in graph["edges"] if e["kind"] == "PARTICIPATES"} == {
        "mother",
        "pup",
    }
    assert not any(n["hasMore"] for n in graph["nodes"])

    # Two slices of three: the mouse says more are there; depth 0 says its neighbours are.
    cut = (
        await run(ctx, GRAPH, {"start": start, "fanout": 2, "include": ["PART_OF"]})
    )["entityGraph"]
    assert [n["hasMore"] for n in cut["nodes"] if n["depth"] == 0] == [True]
    assert len(cut["nodes"]) == 3
    alone = (await run(ctx, GRAPH, {"start": start, "depth": 0}))["entityGraph"]
    assert [(n["name"], n["hasMore"]) for n in alone["nodes"]] == [("M7", True)]
    assert alone["edges"] == []

    # From the birth: the event, then its participants.
    event = next(n["key"] for n in graph["nodes"] if n["kind"] == "EVENT").split(":")[1]
    born = (
        await run(ctx, GRAPH, {"start": {"kind": "EVENT", "id": event}, "depth": 1})
    )["entityGraph"]
    assert {n["name"] for n in born["nodes"]} == {"Birth", "Dam 1", "M7"}
