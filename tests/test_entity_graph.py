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


UNFOLD = """
query U($keys: [ID!]!, $exclude: [ID!], $fanout: Int, $include: [EntityGraphEdgeKind!],
        $lineage: EntityGraphLineage, $partners: EntityGraphPartnerFilter) {
  entityGraphUnfold(keys: $keys, exclude: $exclude, fanout: $fanout, include: $include,
                    lineage: $lineage, partners: $partners) {
    nodes { key name hasMore more { kind count } protocol { name } }
    edges { kind source target entity }
  }
}
"""


async def test_a_brains_life_its_partners_and_its_slices_a_batch_at_a_time(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    brain, _ = await entity(ctx, "Brain", "B1")
    given = {"kindKey": "Antibody", "kindCategory": "REAGENT", "name": "anti-GFP"}
    query = (
        "mutation E($input: CreateEntityInput!) { createEntity(input: $input) { id } }"
    )
    antibody = (await run(ctx, query, {"input": given}))["createEntity"]["id"]
    protocol = "mutation P($input: CreateProtocolInput!) { createProtocol(input: $input) { id } }"
    sectioning = {
        "name": "Sectioning",
        "roles": [
            {"key": "brain", "direction": "THROUGH"},
            {
                "key": "slice",
                "direction": "OUT",
                "categories": ["SPECIMEN"],
                "madeFrom": ["brain"],
            },
        ],
    }
    staining = {
        "name": "Staining",
        "roles": [
            {"key": "section", "direction": "THROUGH", "madeFrom": ["primary"]},
            {"key": "primary", "direction": "IN"},
        ],
    }
    cut = (await run(ctx, protocol, {"input": sectioning}))["createProtocol"]["id"]
    stain = (await run(ctx, protocol, {"input": staining}))["createProtocol"]["id"]
    record = "mutation V($input: RecordEventInput!) { recordEvent(input: $input) { id participants { role entity { id } } } }"
    slices = [{"role": "slice", "kindKey": "Slice", "name": f"S{n}"} for n in range(3)]
    sectioned = (
        await run(
            ctx,
            record,
            {
                "input": {
                    "protocol": cut,
                    "start": "2027-01-01T00:00:00Z",
                    "participants": [{"role": "brain", "entity": brain}, *slices],
                }
            },
        )
    )["recordEvent"]
    made = [
        p["entity"]["id"] for p in sectioned["participants"] if p["role"] == "slice"
    ]
    stained = (
        await run(
            ctx,
            record,
            {
                "input": {
                    "protocol": stain,
                    "start": "2027-01-02T00:00:00Z",
                    "participants": [
                        {"role": "section", "entity": made[0]},
                        {"role": "primary", "entity": antibody},
                    ],
                }
            },
        )
    )["recordEvent"]["id"]
    later = {
        "category": "OCCURRENCE",
        "name": "Weighed",
        "start": "2027-01-03T00:00:00Z",
        "participants": [{"role": "brain", "entity": brain}],
    }
    weighed = (await run(ctx, record, {"input": later}))["recordEvent"]["id"]

    # Its life: CONTINUES, asked for, chains the brain's events in time.
    life = await run(
        ctx, UNFOLD, {"keys": [f"entity:{brain}"], "include": ["CONTINUES"]}
    )
    assert life["entityGraphUnfold"]["edges"] == [
        {
            "kind": "CONTINUES",
            "source": f"event:{sectioned['id']}",
            "target": f"event:{weighed}",
            "entity": f"entity:{brain}",
        }
    ]

    # Partners by role: the staining's section, not the reagent put in.
    stained_graph = await run(
        ctx,
        UNFOLD,
        {"keys": [f"event:{stained}"], "partners": {"directions": ["THROUGH", "OUT"]}},
    )
    keys = {n["key"] for n in stained_graph["entityGraphUnfold"]["nodes"]}
    event = next(
        n
        for n in stained_graph["entityGraphUnfold"]["nodes"]
        if n["key"] == f"event:{stained}"
    )
    assert event["protocol"] == {"name": "Staining"}
    assert f"entity:{made[0]}" in keys and f"entity:{antibody}" not in keys

    # Up from a slice: its brain and its antibody; only specimens, its brain.
    up = {"keys": [f"entity:{made[0]}"], "include": ["MADE_FROM"], "lineage": "UP"}
    sources = {
        n["name"] for n in (await run(ctx, UNFOLD, up))["entityGraphUnfold"]["nodes"]
    }
    assert sources == {"S0", "B1", "anti-GFP"}
    specimens = {**up, "partners": {"categories": ["SPECIMEN"]}}
    sources = {
        n["name"]
        for n in (await run(ctx, UNFOLD, specimens))["entityGraphUnfold"]["nodes"]
    }
    assert sources == {"S0", "B1"}

    # Down from the brain, two slices a time: then the third, past those drawn.
    down = {
        "keys": [f"entity:{brain}"],
        "include": ["MADE_FROM"],
        "lineage": "DOWN",
        "fanout": 2,
    }
    first = (await run(ctx, UNFOLD, down))["entityGraphUnfold"]
    root = next(n for n in first["nodes"] if n["key"] == f"entity:{brain}")
    assert root["hasMore"] and root["more"] == [{"kind": "MADE_FROM", "count": 1}]
    drawn = [n["key"] for n in first["nodes"] if n["key"] != f"entity:{brain}"]
    assert len(drawn) == 2
    second = (await run(ctx, UNFOLD, {**down, "exclude": drawn}))["entityGraphUnfold"]
    new = {n["key"] for n in second["nodes"]} - {f"entity:{brain}"}
    assert len(new) == 1 and not new & set(drawn)
    assert len(second["edges"]) == 3, "edges to the slices already drawn come too"
