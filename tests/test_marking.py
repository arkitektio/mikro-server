"""Marking structures while annotating.

A new structure and its first mark are one transaction, named and placed by the server: in the
sample the data under the shape measures, never a guess between several. `markingOptions`
lists what a shape about to be drawn may be; `setPartOf` says once what an unplaced thing is
in, and the ancestry table stays what `part_of` implies. The races run on real threads, as in
`test_storage_races`.
"""

from collections.abc import Callable

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums as core_enums
from core import models as core_models
from entity import ancestry, features, logic, marking, models
from mikro_server.schema import schema
from tests.test_annotation_lineage import CORNERS, _drawn_on
from tests.test_entity_search import INSTANCE, _entity, _kind, run
from tests.test_lens_geometry import _draw
from tests.test_placement_queries import QueryCounter, _fresh_request
from tests.test_storage_races import _info, _race

pytestmark = [pytest.mark.django_db(transaction=True)]

MARK = """
mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) {
    id feature
    entity { id name partOf { id } sample { id } subject { id } kind { key category } }
  }
}
"""
OPTIONS = """
query O($start: LineageRootInput!, $within: ID, $kind: AnnotationKind, $search: String) {
  markingOptions(start: $start, within: $within, annotationKind: $kind, search: $search) {
    value label entity feature taken marks description
  }
}
"""
FEATURES = "query F($filters: KindFeatureFilter) { kindFeatures(filters: $filters) { key kind { label } } }"
SET_PART_OF = "mutation S($input: SetPartOfInput!) { setPartOf(input: $input) { id partOf { id } } }"
ENTITIES = """
query E($filters: EntityFilter) {
  entities(filters: $filters) { id name sample { id name } subject { id name } }
}
"""


async def _errors(ctx: HttpContext, query: str, variables: dict) -> str:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert result.errors, result.data
    return " ".join(e.message for e in result.errors)


async def _measured_image(
    ctx: HttpContext, *samples: str
) -> tuple[core_models.ArrayDataset, dict]:
    """An image measuring these samples, and a collection drawn straight on it."""
    dataset, collection = await _drawn_on(ctx)
    for sample in samples:
        anchor = await core_models.CoordinateAnchor.objects.acreate(
            dataset=dataset, organization=ctx.request.organization, coordinates={}
        )
        measures = {"entity": sample, "source": {"anchor": str(anchor.pk)}}
        await run(ctx, INSTANCE, {"input": {"verb": "MEASURES", **measures}})
    return dataset, collection


async def _shape(ctx: HttpContext, collection: dict, kind: str = "RECTANGLE") -> str:
    return (await _draw(ctx, collection["id"], kind, CORNERS))["id"]


def _new(shape: str, **made: object) -> dict:
    return {"verb": "MARKS", "source": {"annotation": shape}, "newEntity": made}


async def _consistent() -> None:
    assert await sync_to_async(ancestry.rebuild)() == (0, 0)


@pytest.mark.asyncio
async def test_a_new_structure_is_named_and_placed_in_the_sample_with_its_first_mark(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse_kind = await _kind(ctx, "Mouse", category="SPECIMEN")
    slice_kind = await _kind(ctx, "Slice", category="SPECIMEN")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    mouse = await _entity(ctx, mouse_kind, "Mouse 7")
    slice_ = await _entity(ctx, slice_kind, "Slice 3", mouse)
    # The image measures the slice and the animal it was cut from: the slice is the sample.
    _, collection = await _measured_image(ctx, mouse, slice_)

    first = (
        await run(
            ctx, MARK, {"input": _new(await _shape(ctx, collection), kind=neuron)}
        )
    )["createInstanceMention"]["entity"]
    assert first["name"] == "Neuron 1"
    assert first["partOf"] == {"id": slice_}
    assert first["sample"] == {"id": slice_}
    assert first["subject"] == {"id": mouse}

    second = (
        await run(
            ctx, MARK, {"input": _new(await _shape(ctx, collection), kind=neuron)}
        )
    )["createInstanceMention"]["entity"]
    assert second["name"] == "Neuron 2"

    # Said, the name and the place are the caller's: the animal, for a neuron through serial sections.
    named = _new(
        await _shape(ctx, collection), kind=neuron, name="Long one", partOf=mouse
    )
    third = (await run(ctx, MARK, {"input": named}))["createInstanceMention"]["entity"]
    assert (third["name"], third["partOf"]) == ("Long one", {"id": mouse})
    await _consistent()


@pytest.mark.asyncio
async def test_a_kind_made_by_key_for_a_mark_is_a_structure(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_ = await _entity(ctx, await _kind(ctx, "Slice", category="SPECIMEN"), "S1")
    _, collection = await _measured_image(ctx, slice_)

    made = (
        await run(
            ctx, MARK, {"input": _new(await _shape(ctx, collection), kindKey="Nucleus")}
        )
    )["createInstanceMention"]["entity"]
    assert made["kind"] == {"key": "Nucleus", "category": "STRUCTURE"}
    assert (made["name"], made["partOf"]) == ("Nucleus 1", {"id": slice_})


@pytest.mark.asyncio
async def test_a_refused_mark_takes_its_new_thing_back(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_ = await _entity(ctx, await _kind(ctx, "Slice", category="SPECIMEN"), "S1")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    _, collection = await _measured_image(ctx, slice_)
    shape = await _shape(ctx, collection)
    await run(ctx, MARK, {"input": _new(shape, kind=neuron)})
    count = await models.Entity.objects.acount()

    said = await _errors(ctx, MARK, {"input": _new(shape, kind=neuron)})
    assert "a place is one thing" in said
    assert await models.Entity.objects.acount() == count

    both = {**_new(shape, kind=neuron), "entity": slice_}
    assert "exactly one" in await _errors(ctx, MARK, {"input": both})


@pytest.mark.asyncio
async def test_several_samples_under_a_shape_are_never_guessed_between(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_kind = await _kind(ctx, "Slice", category="SPECIMEN")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    left = await _entity(ctx, slice_kind, "Left slice")
    right = await _entity(ctx, slice_kind, "Right slice")
    _, collection = await _measured_image(ctx, left, right)
    shape = await _shape(ctx, collection)

    said = await _errors(ctx, MARK, {"input": _new(shape, kind=neuron)})
    assert "'Left slice'" in said and "'Right slice'" in said and "partOf" in said
    start = {"kind": "ANNOTATION_COLLECTION", "id": collection["id"]}
    said = await _errors(ctx, OPTIONS, {"start": start})
    assert "`within`" in said

    made = (await run(ctx, MARK, {"input": _new(shape, kind=neuron, partOf=right)}))[
        "createInstanceMention"
    ]["entity"]
    assert made["partOf"] == {"id": right}


@pytest.mark.asyncio
async def test_data_that_measures_nothing_leaves_a_new_structure_in_nothing(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    _, collection = await _measured_image(ctx)
    made = (
        await run(
            ctx, MARK, {"input": _new(await _shape(ctx, collection), kind=neuron)}
        )
    )["createInstanceMention"]["entity"]
    assert made["partOf"] is None
    start = {"kind": "ANNOTATION_COLLECTION", "id": collection["id"]}
    assert (await run(ctx, OPTIONS, {"start": start}))["markingOptions"] == []


@pytest.mark.asyncio
async def test_marking_options_are_the_samples_structures_a_shape_of_that_kind_may_be(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    slice_kind = await _kind(ctx, "Slice", category="SPECIMEN")
    region_kind = await _kind(ctx, "Layer", category="STRUCTURE")
    neuron_kind = await _kind(ctx, "Neuron", category="STRUCTURE")
    neuron = await models.EntityKind.objects.aget(pk=neuron_kind)
    await sync_to_async(features.set_kind_features)(
        neuron,
        [
            {
                "key": "soma",
                "cardinality": "ONE",
                "linkables": [
                    {
                        "identifier": "@mikro/annotation",
                        "requires": [
                            {
                                "key": "@mikro/annotation_kind",
                                "operator": "IN",
                                "value": ["POLYGON", "RECTANGLE"],
                            }
                        ],
                    }
                ],
            },
            {"key": "axon", "linkables": [{"identifier": "@mikro/masklabel"}]},
        ],
    )
    here = await _entity(ctx, slice_kind, "Slice 3")
    there = await _entity(ctx, slice_kind, "Slice 4")
    layer = await _entity(ctx, region_kind, "Layer 5", here)
    deep = await _entity(ctx, neuron_kind, "Neuron 7", layer)
    await _entity(ctx, neuron_kind, "Neuron 9", there)
    await _entity(ctx, slice_kind, "Punch", here)  # a specimen is never offered
    dataset, collection = await _measured_image(ctx, here)
    start = {"kind": "ANNOTATION_COLLECTION", "id": collection["id"]}

    async def options(**asked: object) -> list[dict]:
        found = await run(ctx, OPTIONS, {"start": start, **asked})
        return found["markingOptions"]

    async def markable(kind: str, **where: object) -> list[str]:
        asked = {"annotationKind": kind, "markableIn": where}
        found = await run(ctx, FEATURES, {"filters": asked})
        return [f"{f['kind']['label']}.{f['key']}" for f in found["kindFeatures"]]

    # Only what a kind declares for the shape: a whole that takes anything is not offered.
    rectangle = await options(kind="RECTANGLE")
    assert [o["label"] for o in rectangle] == ["soma of Neuron 7"]
    # A point is no soma; an axon is only ever a mask label.
    assert await options(kind="POINT") == []
    assert await markable("RECTANGLE", dataset=str(dataset.pk)) == ["Neuron.soma"]
    assert await markable("POINT", dataset=str(dataset.pk)) == []
    empty = {"markableIn": {"collection": collection["id"]}}
    assert "has no shapes yet" in await _errors(ctx, FEATURES, {"filters": empty})
    assert [o["label"] for o in await options(kind="RECTANGLE", search="soma")] == [
        "soma of Neuron 7"
    ]
    assert [o["label"] for o in await options(within=there, search="neuron")] == [
        "Neuron 9"
    ]

    # Marked, its soma is taken and goes last; the neuron itself is marked here and goes first.
    for feature in ("soma", "general"):
        marks = {
            "verb": "MARKS",
            "entity": deep,
            "feature": feature,
            "source": {"annotation": await _shape(ctx, collection)},
        }
        await run(ctx, INSTANCE, {"input": marks})
    after = await options(kind="RECTANGLE")
    assert [(o["label"], o["taken"], o["marks"]) for o in after] == [
        ("soma of Neuron 7", True, 1),
    ]
    assert "marked here" in after[0]["description"]
    # Now its shapes say which image the collection is on.
    assert await markable("RECTANGLE", collection=collection["id"]) == ["Neuron.soma"]


@pytest.mark.asyncio
async def test_setting_part_of_once_moves_nothing_and_keeps_the_tree(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse_kind = await _kind(ctx, "Mouse", category="SPECIMEN")
    slice_kind = await _kind(ctx, "Slice", category="SPECIMEN")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    mouse = await _entity(ctx, mouse_kind, "Mouse 7")
    other = await _entity(ctx, mouse_kind, "Mouse 8")
    slice_ = await _entity(ctx, slice_kind, "Slice 3")
    cell = await _entity(ctx, neuron, "Neuron 1", slice_)

    unplaced = {"inSample": False, "category": ["STRUCTURE"]}
    assert await run(ctx, ENTITIES, {"filters": unplaced}) == {"entities": []}
    loose = await _entity(ctx, neuron, "Loose neuron")
    found = (await run(ctx, ENTITIES, {"filters": unplaced}))["entities"]
    assert [e["name"] for e in found] == ["Loose neuron"]

    await run(ctx, SET_PART_OF, {"input": {"entity": slice_, "partOf": mouse}})
    await _consistent()
    # The cell below the slice is in the mouse too, at depth two.
    assert await models.EntityAncestry.objects.filter(
        descendant_id=cell, ancestor_id=mouse, depth=2
    ).aexists()

    # The same again is no change; another is a move, and a thing never holds what holds it.
    await run(ctx, SET_PART_OF, {"input": {"entity": slice_, "partOf": mouse}})
    said = await _errors(
        ctx, SET_PART_OF, {"input": {"entity": slice_, "partOf": other}}
    )
    assert "never moved" in said
    said = await _errors(ctx, SET_PART_OF, {"input": {"entity": mouse, "partOf": cell}})
    assert "cannot also hold it" in said

    await run(ctx, SET_PART_OF, {"input": {"entity": loose, "partOf": slice_}})
    assert await run(ctx, ENTITIES, {"filters": unplaced}) == {"entities": []}
    await _consistent()


@pytest.mark.asyncio
async def test_sample_and_subject_cost_the_same_statements_for_a_longer_page(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = await _entity(ctx, await _kind(ctx, "Mouse", category="SPECIMEN"), "M")
    slice_ = await _entity(
        ctx, await _kind(ctx, "Slice", category="SPECIMEN"), "S", mouse
    )
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")

    # Only ids: an entity's `name` is read through blinding, a statement of its own per row.
    sampled = """
    query E($filters: EntityFilter) {
      entities(filters: $filters) { id sample { id } subject { id } }
    }
    """

    async def page() -> tuple[list[dict], int]:
        variables = {"filters": {"category": ["STRUCTURE"]}}
        await schema.execute(
            sampled, context_value=_fresh_request(ctx), variable_values=variables
        )
        with QueryCounter() as counter:
            result = await schema.execute(
                sampled, context_value=_fresh_request(ctx), variable_values=variables
            )
        assert not result.errors, result.errors
        assert result.data is not None
        return result.data["entities"], len(counter.queries)

    for n in range(2):
        await _entity(ctx, neuron, f"N{n}", slice_)
    two, statements = await page()
    assert {(e["sample"]["id"], e["subject"]["id"]) for e in two} == {(slice_, mouse)}
    for n in range(2, 6):
        await _entity(ctx, neuron, f"N{n}", slice_)
    six, more = await page()
    assert len(six) == 6
    assert more == statements


_REQUIREMENTS: list[dict] = [
    {"key": "@mikro/annotation_kind", "operator": "EQUALS", "value": "POINT"},
    {"key": "@mikro/annotation_kind", "operator": "MATCHES", "value": "POLYGON"},
    {"key": "@mikro/annotation_kind", "operator": "NOT_EQUALS", "value": "POINT"},
    {"key": "@mikro/annotation_kind", "operator": "IN", "value": ["POINT", "LINE"]},
    {"key": "@mikro/annotation_kind", "operator": "NOT_IN", "value": ["POINT"]},
    {"key": "@mikro/annotation_kind", "operator": "EXISTS", "value": True},
    {"key": "@mikro/n_time_axes", "operator": "EXISTS", "value": False},
    {"key": "@mikro/n_space_axes", "operator": "GTE", "value": 2},
    {"key": "@mikro/n_space_axes", "operator": "GTE", "value": 3},
    {"key": "@mikro/n_space_axes", "operator": "LTE", "value": 2},
    {"key": "@mikro/n_time_axes", "operator": "EQUALS", "value": 0},
]


def _judged(
    shape: core_models.Annotation,
    kind: str,
    collection: core_models.AnnotationCollection,
) -> list[tuple[bool, bool]]:
    """Each requirement judged on the drawn shape in SQL, and on what it was to be, in hand."""
    stated = marking._would_be(  # pyright: ignore[reportPrivateUsage]
        core_enums.AnnotationKind[kind], collection
    )
    assert stated == shape.stored_descriptors
    drawn = features.Place("@mikro/annotation", shape, "drawn")
    to_be = features.Place("@mikro/annotation", None, "to be", descriptors=stated)
    out = []
    for requirement in _REQUIREMENTS:
        feature = {
            "key": "f",
            "linkables": [
                {"identifier": "@mikro/annotation", "requires": [requirement]}
            ],
        }
        out.append((features.fits(feature, drawn), features.fits(feature, to_be)))
    return out


@pytest.mark.asyncio
async def test_a_shape_to_be_drawn_is_judged_as_the_drawn_shape_is(
    authenticated_context: HttpContext,
) -> None:
    """The picker offers nothing `check_link` refuses: every operator, in hand as in SQL."""
    ctx = authenticated_context
    _, collection = await _drawn_on(ctx)
    row = await core_models.AnnotationCollection.objects.aget(pk=collection["id"])
    for kind, vectors in (("POINT", [[1.0, 1.0]]), ("POLYGON", CORNERS)):
        drawn = await _draw(ctx, collection["id"], kind, vectors)
        shape = await core_models.Annotation.objects.aget(pk=drawn["id"])
        judged = await sync_to_async(_judged)(shape, kind, row)
        assert all(sql == in_hand for sql, in_hand in judged), (kind, judged)
        assert any(sql for sql, _ in judged) and not all(sql for sql, _ in judged)


# --- races -------------------------------------------------------------------------------------


def _org(ctx: HttpContext) -> object:
    return ctx.request.organization


def _kind_row(ctx: HttpContext, key: str, category: str) -> models.EntityKind:
    return models.EntityKind.objects.create(
        organization=_org(ctx), key=key, label=key, category=category
    )


def _thing(
    ctx: HttpContext,
    kind: models.EntityKind,
    name: str,
    of: models.Entity | None = None,
) -> models.Entity:
    return logic.create_entity(
        _info(ctx),  # pyright: ignore[reportArgumentType]
        kind=kind,
        name=name,
        part_of=str(of.pk) if of else None,
    )


def test_two_new_structures_at_once_never_share_a_name(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    neuron = _kind_row(ctx, "Neuron", "STRUCTURE")
    slice_ = _thing(ctx, _kind_row(ctx, "Slice", "SPECIMEN"), "S1")
    info = _info(ctx)

    def hold() -> None:
        # A first maker, mid-transaction: the kind held, its neuron not yet committed.
        logic.lock_kind(neuron)
        _thing(ctx, neuron, logic.next_name(neuron))

    def make() -> Callable[[], object]:
        return lambda: (
            marking.new_entity(
                info,  # pyright: ignore[reportArgumentType]
                verb="MARKS",
                source=logic.SourceSpec(),
                kind=str(neuron.pk),
                kind_key=None,
                name=None,
                part_of=str(slice_.pk),
            ).name
        )

    results = _race(hold, make(), make())
    assert sorted(map(str, results)) == ["Neuron 2", "Neuron 3"], results


def test_a_part_made_while_its_parent_is_placed_lands_below_both(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mouse = _thing(ctx, _kind_row(ctx, "Mouse", "SPECIMEN"), "Mouse 7")
    slice_ = _thing(ctx, _kind_row(ctx, "Slice", "SPECIMEN"), "Slice 3")
    neuron = _kind_row(ctx, "Neuron", "STRUCTURE")
    info = _info(ctx)

    results = _race(
        lambda: logic.set_part_of(info, entity=str(slice_.pk), part_of=str(mouse.pk)),  # pyright: ignore[reportArgumentType]
        lambda: _thing(ctx, neuron, "Neuron 1", slice_).pk,
    )
    (cell,) = results
    assert models.EntityAncestry.objects.filter(
        descendant_id=cell, ancestor_id=mouse.pk, depth=2
    ).exists()
    assert ancestry.rebuild() == (0, 0)


def test_two_things_put_into_each_other_at_once_make_no_cycle(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    kind = _kind_row(ctx, "Region", "STRUCTURE")
    a, b = _thing(ctx, kind, "A"), _thing(ctx, kind, "B")
    info = _info(ctx)

    results = _race(
        lambda: logic.set_part_of(info, entity=str(a.pk), part_of=str(b.pk)),  # pyright: ignore[reportArgumentType]
        lambda: logic.set_part_of(info, entity=str(b.pk), part_of=str(a.pk)),  # pyright: ignore[reportArgumentType]
    )
    assert "cannot also hold it" in str(results[0])
    assert ancestry.rebuild() == (0, 0)
