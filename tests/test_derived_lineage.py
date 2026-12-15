"""`derivedLineage`: what was made from one root along a path of steps.

The walk is held to a brute force: every way down a small graph, every way of meeting the
steps along it, enumerated in Python from what `lineage` itself says about each node.
"""

import itertools

import pytest
from asgiref.sync import sync_to_async
from authentikate.models import Organization
from django.db import connection
from django.test.utils import CaptureQueriesContext
from kante.context import HttpContext

from core import enums, models
from core.logic import lineage as lineage_logic
from mikro_server.schema import schema
from tests import seed
from tests.test_cross_container_derivation import _derived
from tests.test_task_provenance import (
    attach_provenance,
    clear_provenance,
    make_provenance,
)

ORG = "static_issuer#static_org"

DERIVED = """
query D($start: LineageRootInput!, $steps: [LineageStepInput!]) {
  derivedLineage(start: $start, steps: $steps) {
    root
    truncated
    nodes { key steps }
    edges { source target }
  }
}
"""


async def _made(
    ctx: HttpContext, name: str, parent: str | int, action: str | None
) -> str:
    """A dataset derived from ``parent``'s whole data, under a task running ``action`` (none: by hand)."""
    dataset = await sync_to_async(models.ArrayDataset.objects.get)(pk=parent)
    lens = await seed.create_lens(ctx, dataset)
    if action is not None:
        token = make_provenance(task_id=f"task-{name}").model_copy(
            update={"aid": action, "ach": f"sha-{action}", "anm": action}
        )
        attach_provenance(ctx, token)
    try:
        return await _derived(ctx, name, lens=lens)
    finally:
        clear_provenance(ctx)


async def _graph(ctx: HttpContext) -> dict[str, str]:
    """raw.czi -ingest-> Acquired, then by action::

    Acquired -a-> A1 -a-> A2 -b-> B1
                  A1 -b-> B2 -a-> A3
                  A1 -(by hand)-> H -b-> B3
    Acquired -b-> B4

    Two `a`s in a row, a `b` straight after an `a` and one only past a step by hand.
    """
    raw = await seed.create_file(ctx, "raw.czi", await seed.create_folder(ctx, "D"))
    acquired = await seed.create_array_dataset(
        ctx, "Acquired", axes=seed.YX_AXES, shapes=[[64, 64]]
    )
    await sync_to_async(models.FileLink.objects.create)(
        file=raw,
        dataset=acquired,
        direction=enums.FileLinkDirectionChoices.SOURCE.value,
        organization=ctx.request.organization,
    )
    ids = {"raw": str(raw.pk), "acquired": str(acquired.pk)}
    ids["A1"] = await _made(ctx, "A1", ids["acquired"], "a")
    ids["A2"] = await _made(ctx, "A2", ids["A1"], "a")
    ids["B1"] = await _made(ctx, "B1", ids["A2"], "b")
    ids["B2"] = await _made(ctx, "B2", ids["A1"], "b")
    ids["A3"] = await _made(ctx, "A3", ids["B2"], "a")
    ids["H"] = await _made(ctx, "H", ids["A1"], None)
    ids["B3"] = await _made(ctx, "B3", ids["H"], "b")
    ids["B4"] = await _made(ctx, "B4", ids["acquired"], "b")
    return ids


def _expected(
    root: tuple[str, int], steps: list[lineage_logic.PathStep], org: Organization
) -> tuple[set[str], dict[str, set[int]]]:
    """By brute force: every way down from ``root`` and every way of meeting ``steps`` on it."""
    full = lineage_logic.lineage(root, organization=org, up=0, down=10)
    nodes = {node.key: node for node in full.nodes}
    children: dict[str, list[str]] = {}
    action: dict[str, str | None] = {}
    for edge in full.edges:
        parent = f"{edge.parent[0]}:{edge.parent[1]}"
        child = f"{edge.child[0]}:{edge.child[1]}"
        children.setdefault(parent, []).append(child)
        action[child] = edge.action_hash

    def meets(key: str, step: lineage_logic.PathStep) -> bool:
        node = nodes[key]
        return (
            (step.app is None or node.app == step.app)
            and (step.action is None or action.get(key) == step.action)
            and (step.kinds is None or node.kind in step.kinds)
        )

    path = steps or [lineage_logic.PathStep()]
    start = f"{root[0]}:{root[1]}"
    shown: set[str] = {start}
    matched: dict[str, set[int]] = {}
    # A file is not the root of its lineage: its series are, so the steps start below them.
    begin = 1 if root[0] == "file" else 0
    ways = (
        [[start, series] for series in children.get(start, [])] if begin else [[start]]
    )
    while ways:
        way = ways.pop()
        ways.extend([*way, child] for child in children.get(way[-1], []))
        # The way ends in the last step's match: choose where every step met it.
        for at in itertools.combinations(range(begin + 1, len(way)), len(path)):
            if at[-1] != len(way) - 1:
                continue
            previous = (begin, *at[:-1])
            if all(
                meets(way[i], step) and (not step.direct or i == before + 1)
                for i, before, step in zip(at, previous, path, strict=True)
            ):
                shown.update(way)
                for number, i in enumerate(at, start=1):
                    matched.setdefault(way[i], set()).add(number)
    return shown, matched


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_walk_answers_what_every_way_down_answers(
    authenticated_context: HttpContext,
) -> None:
    """Under ``[a, direct b]`` the way is A1 → A2 → B1: matched through the second ``a``, which a
    walk that advanced at the first match would have lost."""
    ids = await _graph(authenticated_context)
    a = lineage_logic.PathStep(action="sha-a")
    b = lineage_logic.PathStep(action="sha-b")
    direct_b = lineage_logic.PathStep(action="sha-b", direct=True)
    paths = [
        [],
        [a],
        [b],
        [a, b],
        [a, direct_b],
        [direct_b],
        [a, a],
        [b, a],
        [lineage_logic.PathStep(app="static_app"), direct_b],
        [lineage_logic.PathStep(kinds=("dataset",), direct=True), a],
        [lineage_logic.PathStep(action="sha-a", direct=True)],
        [a, lineage_logic.PathStep(app="nobody")],
    ]

    def check() -> None:
        org = Organization.objects.get(identifier=ORG)
        for root in (("file", int(ids["raw"])), ("dataset", int(ids["acquired"]))):
            for steps in paths:
                got = lineage_logic.derived(root, steps, organization=org)
                shown, matched = _expected(root, steps, org)
                assert {node.key for node in got.nodes} == shown, (root, steps)
                assert {
                    node.key: set(node.steps) for node in got.nodes if node.steps
                } == matched, (root, steps)

        # From the file, the next hop is the one below its series: the file is not the root.
        got = lineage_logic.derived(
            ("file", int(ids["raw"])),
            [lineage_logic.PathStep(action="sha-a", direct=True)],
            organization=org,
        )
        assert {node.key: node.steps for node in got.nodes} == {
            f"file:{ids['raw']}": [],
            f"dataset:{ids['acquired']}": [],
            f"dataset:{ids['A1']}": [1],
        }
        assert {node.key: node.depth for node in got.nodes}[f"dataset:{ids['A1']}"] == 2

        # The one it is about, spelled out.
        got = lineage_logic.derived(
            ("dataset", int(ids["acquired"])), [a, direct_b], organization=org
        )
        assert {node.key: node.steps for node in got.nodes} == {
            f"dataset:{ids['acquired']}": [],
            f"dataset:{ids['A1']}": [1],
            f"dataset:{ids['A2']}": [1],
            f"dataset:{ids['B1']}": [2],
            f"dataset:{ids['B2']}": [2],
        }

    await sync_to_async(check)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_api_draws_the_ways_with_their_edges(
    authenticated_context: HttpContext,
) -> None:
    """From the file: the ingest in between needs no step. Every edge among the nodes, none beyond."""
    ids = await _graph(authenticated_context)
    result = await schema.execute(
        DERIVED,
        context_value=authenticated_context,
        variable_values={
            "start": {"kind": "FILE", "id": ids["raw"]},
            "steps": [{"action": "sha-a"}, {"action": "sha-b", "direct": True}],
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    answer = result.data["derivedLineage"]
    assert answer["root"] == f"file:{ids['raw']}"
    assert {node["key"]: node["steps"] for node in answer["nodes"]} == {
        f"file:{ids['raw']}": [],
        f"dataset:{ids['acquired']}": [],
        f"dataset:{ids['A1']}": [1],
        f"dataset:{ids['A2']}": [1],
        f"dataset:{ids['B1']}": [2],
        f"dataset:{ids['B2']}": [2],
    }
    assert {(edge["source"], edge["target"]) for edge in answer["edges"]} == {
        (f"file:{ids['raw']}", f"dataset:{ids['acquired']}"),
        (f"dataset:{ids['acquired']}", f"dataset:{ids['A1']}"),
        (f"dataset:{ids['A1']}", f"dataset:{ids['A2']}"),
        (f"dataset:{ids['A2']}", f"dataset:{ids['B1']}"),
        (f"dataset:{ids['A1']}", f"dataset:{ids['B2']}"),
    }
    assert answer["truncated"] is False


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_path_is_one_walk_whatever_it_finds(
    authenticated_context: HttpContext,
) -> None:
    """One statement walks, and the steps ride as parameters: no list of what it found."""
    ids = await _graph(authenticated_context)

    def walks(steps: list[lineage_logic.PathStep]) -> list[str]:
        org = Organization.objects.get(identifier=ORG)
        with CaptureQueriesContext(connection) as captured:
            lineage_logic.derived(
                ("dataset", int(ids["acquired"])), steps, organization=org
            )
        return [
            q["sql"] for q in captured.captured_queries if "parent_step" in q["sql"]
        ]

    few = await sync_to_async(walks)([lineage_logic.PathStep(action="sha-a")])
    many = await sync_to_async(walks)([lineage_logic.PathStep()])
    assert len(few) == len(many) == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_path_matches_are_what_derived_marks_with_a_way_down_to_each(
    authenticated_context: HttpContext,
) -> None:
    """The matcher readouts use finds what `derived` marks as meeting every step, each with a way down to it."""
    ids = await _graph(authenticated_context)
    names = {f"dataset:{pk}": name for name, pk in ids.items() if name != "raw"}
    steps = [
        lineage_logic.PathStep(action="sha-a"),
        lineage_logic.PathStep(action="sha-b", direct=True),
    ]

    def both() -> tuple[set[str], lineage_logic.PathMatches]:
        org = Organization.objects.get(identifier=ORG)
        root = ("dataset", int(ids["acquired"]))
        drawn = lineage_logic.derived(root, steps, organization=org)
        return (
            {node.key for node in drawn.nodes if len(steps) in node.steps},
            lineage_logic.path_matches(root, steps, organization=org),
        )

    marked, matched = await sync_to_async(both)()
    assert {f"{k}:{pk}" for k, pk in matched.trails} == marked
    assert {names[f"{k}:{pk}"] for k, pk in matched.trails} == {"B1", "B2"}
    b1 = matched.trails[("dataset", int(ids["B1"]))]
    assert [names[f"{k}:{pk}"] for k, pk in b1] == ["acquired", "A1", "A2", "B1"]
    assert not matched.truncated


ROOTS = """
query R($acquired: ID!, $derived: ID!) {
  acquired: arrayDataset(id: $acquired) { isLineageRoot }
  derived: arrayDataset(id: $derived) { isLineageRoot }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_page_knows_whether_it_is_a_root(
    authenticated_context: HttpContext,
) -> None:
    """The series converted out of the file is the root, not the file; what was made from it is not."""
    ids = await _graph(authenticated_context)
    result = await schema.execute(
        ROOTS,
        context_value=authenticated_context,
        variable_values={"acquired": ids["acquired"], "derived": ids["A1"]},
    )
    assert not result.errors, result.errors
    assert result.data == {
        "acquired": {"isLineageRoot": True},
        "derived": {"isLineageRoot": False},
    }


HOME = """
query H($steps: [LineageStepInput!]) {
  roots(filters: {derived: $steps}, pagination: {limit: 50}) { key }
  measuredRoots(filters: {derived: $steps}, pagination: {limit: 50}) { key }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_home_page_keeps_the_roots_a_path_finds_something_from(
    authenticated_context: HttpContext,
) -> None:
    """The file finds ``[a, direct b]`` through its series; a lone acquisition with only a ``b``
    below it does not, and both find ``[b]``. One statement however many roots match."""
    ctx = authenticated_context
    ids = await _graph(ctx)
    lonely = await seed.create_array_dataset(
        ctx, "Lonely", axes=seed.YX_AXES, shapes=[[64, 64]]
    )
    await _made(ctx, "LB", str(lonely.pk), "b")

    async def home(steps: list[dict] | None) -> tuple[set[str], set[str]]:
        result = await schema.execute(
            HOME, context_value=ctx, variable_values={"steps": steps}
        )
        assert not result.errors, result.errors
        assert result.data is not None
        return (
            {root["key"] for root in result.data["roots"]},
            {root["key"] for root in result.data["measuredRoots"]},
        )

    file, alone = f"file:{ids['raw']}", f"dataset:{lonely.pk}"
    everything, _ = await home(None)
    assert {file, alone} <= everything
    assert await home([{"action": "sha-a"}, {"action": "sha-b", "direct": True}]) == (
        {file},
        {file},
    )
    assert await home([{"action": "sha-b"}]) == ({file, alone}, {file, alone})
    assert await home([{"action": "sha-b"}, {"action": "sha-b"}]) == (set(), set())
    # The file is judged by its series: the next hop is the one below the series.
    assert await home([{"action": "sha-a", "direct": True}]) == ({file}, {file})

    def statements(steps: list[lineage_logic.PathStep]) -> list[str]:
        org = Organization.objects.get(identifier=ORG)
        with CaptureQueriesContext(connection) as captured:
            lineage_logic.roots(
                organization=org,
                filters=lineage_logic.RootFilter(derived=tuple(steps)),
            )
        return [
            q["sql"] for q in captured.captured_queries if "parent_step" in q["sql"]
        ]

    one = await sync_to_async(statements)([lineage_logic.PathStep(action="sha-a")])
    two = await sync_to_async(statements)([lineage_logic.PathStep(action="sha-b")])
    assert len(one) == len(two) == 1


OPTIONS = (
    "{ lineageStepOptions { apps { identifier count } actions { hash name count } } }"
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_step_offers_the_apps_and_actions_of_the_organization(
    authenticated_context: HttpContext,
) -> None:
    """Every kind's apps, derived data included; each action once, by its tasks."""
    await _graph(authenticated_context)
    result = await schema.execute(OPTIONS, context_value=authenticated_context)
    assert not result.errors, result.errors
    assert result.data is not None
    options = result.data["lineageStepOptions"]
    # The eight datasets made through the API (the file and acquisition are ORM-seeded).
    assert options["apps"] == [{"identifier": "static_app", "count": 8}]
    assert options["actions"] == [
        {"hash": "sha-b", "name": "b", "count": 4},
        {"hash": "sha-a", "name": "a", "count": 3},
    ]


PAIRS = """
query P($sources: ArrayDatasetFilter!, $steps: [ArrayDatasetFilter!]!, $pick: DerivedPick!) {
  derivedPairs(sources: $sources, steps: $steps, pick: $pick) {
    source { id }
    derived { id }
    sourceLens { id }
  }
}
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_derived_pairs_take_one_direct_hop_per_step(
    authenticated_context: HttpContext,
) -> None:
    """Two steps are exactly two hops (A1's children, not B4 or A1); `pick` keeps one per source
    or refuses; the source lens is the crop a pair was computed from."""
    ctx = authenticated_context
    ids = await _graph(ctx)
    acquired = await sync_to_async(models.ArrayDataset.objects.get)(pk=ids["acquired"])
    crop = await seed.create_lens(
        ctx, acquired, [{"axis": "y", "start": 0, "stop": 32}]
    )
    ids["M"] = await _derived(ctx, "M", lens=crop)

    async def pairs(
        steps: list[dict], pick: str = "ALL"
    ) -> list[tuple[str, str, str | None]]:
        result = await schema.execute(
            PAIRS,
            context_value=ctx,
            variable_values={
                "sources": {"ids": [ids["acquired"]]},
                "steps": steps,
                "pick": pick,
            },
        )
        assert not result.errors, result.errors
        assert result.data is not None
        return [
            (p["source"]["id"], p["derived"]["id"], (p["sourceLens"] or {}).get("id"))
            for p in result.data["derivedPairs"]
        ]

    two = await pairs([{}, {}])
    assert {derived for _, derived, _ in two} == {ids["A2"], ids["B2"], ids["H"]}
    assert all(lens is not None for *_, lens in two)
    assert await pairs([{}, {}], "LATEST") == [t for t in two if t[1] == ids["H"]]
    assert await pairs([{"ids": [ids["M"]]}]) == [
        (ids["acquired"], ids["M"], str(crop.pk))
    ]

    result = await schema.execute(
        PAIRS,
        context_value=ctx,
        variable_values={
            "sources": {"ids": [ids["acquired"]]},
            "steps": [{}, {}],
            "pick": "ONLY",
        },
    )
    assert result.errors and ids["acquired"] in result.errors[0].message
