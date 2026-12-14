"""What data is about, through what it was made from: ``subjects``.

An image answers with its own MEASURES mention; data derived from it says nothing of its own
and answers with the image's, one hop up and naming the image; data about nothing answers
nothing. A shape answers with the images it OVERLAPS, one hop up, even on a scene, where its
collection has no edge to any image; a mark is dated by the measurement under it.
"""

import pytest
from kante.context import HttpContext

from core import models as core_models
from mikro_server.schema import schema
from tests import seed
from tests.test_annotation_lineage import CORNERS, _drawn_on
from tests.test_derived_lineage import _made
from tests.test_entity_search import INSTANCE, _entity, _kind, lab, run
from tests.test_lens_geometry import _draw
from tests.test_lens_overlap import SQUARE_ZYX
from tests.test_lens_overlap import _draw as _draw_on
from tests.test_measured_roots import _image
from tests.test_placement_queries import QueryCounter, _fresh_request

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

#: Orkestrator's ``DataSubjects`` with its fragments inlined: every field the knowledge
#: sidebar reads must resolve on the rows this hands back.
SUBJECTS = """
query S($start: LineageRootInput!) {
  subjects(start: $start, up: 4) {
    depth
    via { key kind id name }
    mention {
      id verb feature label createdAt acquiredAt
      entity { id name kind { id key label } }
      anchor { ...A }
      segmentation { ...A }
      annotation { id name kind collection { id name } }
      scalar { id name key }
      measurement { id name start }
    }
  }
}
fragment A on CoordinateAnchor {
  id coordinates dataset { id name } table { id name } sparse { id name }
}
"""


async def _subjects(ctx: HttpContext, of: object, kind: str = "DATASET") -> list[dict]:
    return (await run(ctx, SUBJECTS, {"start": {"kind": kind, "id": str(of)}}))[
        "subjects"
    ]


async def test_derived_data_answers_with_its_images_sample(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    at = await lab(ctx)
    sample = await _entity(ctx, at.slice_kind, "S1")
    image = await _image(ctx, "Raw", sample, volume=False)
    mask = await _made(ctx, "Mask", image.pk, None)
    alone = await _image(ctx, "Alone", None, volume=False)

    own = await _subjects(ctx, image.pk)
    assert [
        (row["depth"], row["via"], row["mention"]["entity"]["name"]) for row in own
    ] == [(0, None, "S1")]
    assert own[0]["mention"]["verb"] == "MEASURES"

    inherited = await _subjects(ctx, mask)
    assert [(row["depth"], row["mention"]["entity"]["id"]) for row in inherited] == [
        (1, sample)
    ]
    assert inherited[0]["via"] == {
        "key": f"dataset:{image.pk}",
        "kind": "DATASET",
        "id": str(image.pk),
        "name": "Raw",
    }

    assert await _subjects(ctx, alone.pk) == []


async def test_a_shape_answers_with_what_the_image_under_it_measures(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    at = await lab(ctx)
    sample = await _entity(ctx, at.slice_kind, "S2")
    dataset, collection = await _drawn_on(ctx)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=dataset, organization=ctx.request.organization, coordinates={}
    )
    await run(
        ctx,
        INSTANCE,
        {
            "input": {
                "verb": "MEASURES",
                "entity": sample,
                "source": {"anchor": str(anchor.pk)},
            }
        },
    )
    shape = await _draw(ctx, collection["id"], "RECTANGLE", CORNERS)

    rows = await _subjects(ctx, shape["id"], kind="ANNOTATION")
    # The image the shape lies on is one hop up (its collection's edge reaches it at two).
    assert [(row["depth"], row["mention"]["entity"]["id"]) for row in rows] == [
        (1, sample)
    ]
    assert rows[0]["via"]["kind"] == "DATASET"
    assert rows[0]["via"]["id"] == str(dataset.pk)
    assert rows[0]["mention"]["anchor"]["dataset"]["id"] == str(dataset.pk)


MARKED = """
mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) {
    verb acquiredAt
    measurement { id }
    over { id }
    entity { partOf { id } }
  }
}
"""
MEASURED = """
mutation M($input: CreateInstanceMentionInput!) {
  createInstanceMention(input: $input) { acquiredAt measurement { id } }
}
"""
RECORD = "mutation R($input: RecordEventInput!) { recordEvent(input: $input) { id } }"


async def test_a_shape_on_a_scene_answers_with_the_image_it_overlaps_and_is_dated_by_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    at = await lab(ctx)
    sample = await _entity(ctx, at.slice_kind, "S3")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    scene = await seed.create_scene(ctx, "Canvas")
    dataset = await seed.create_array_dataset(
        ctx, "Volume", axes=seed.ZYX_AXES, shapes=[[8, 64, 64]]
    )
    await seed.register_into_scene(ctx, scene, dataset)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=dataset, organization=ctx.request.organization, coordinates={}
    )
    imaging = (
        await run(
            ctx,
            RECORD,
            {
                "input": {
                    "category": "MEASUREMENT",
                    "name": "Confocal",
                    "start": "2026-12-01T10:00:00+00:00",
                }
            },
        )
    )["recordEvent"]["id"]
    measures = (
        await run(
            ctx,
            MEASURED,
            {
                "input": {
                    "verb": "MEASURES",
                    "entity": sample,
                    "source": {"anchor": str(anchor.pk)},
                    "measurement": imaging,
                }
            },
        )
    )["createInstanceMention"]
    assert measures["measurement"] == {"id": imaging}
    shape = await _draw_on(ctx, SQUARE_ZYX, scene=str(scene.id))

    rows = await _subjects(ctx, shape, kind="ANNOTATION")
    assert [(row["depth"], row["mention"]["entity"]["id"]) for row in rows] == [
        (1, sample)
    ], "the scene's collection reaches no image: the overlap does"
    assert rows[0]["via"]["id"] == str(dataset.pk)

    mark = (
        await run(
            ctx,
            MARKED,
            {
                "input": {
                    "verb": "MARKS",
                    "source": {"annotation": shape},
                    "newEntity": {"kind": neuron},
                }
            },
        )
    )["createInstanceMention"]
    assert mark["entity"]["partOf"] == {"id": sample}, "placed in the sample under it"
    assert mark["over"] == [{"id": str(dataset.pk)}]
    assert mark["measurement"] == {"id": imaging}, "the measurement under the shape"
    assert mark["acquiredAt"] is not None
    assert mark["acquiredAt"] == measures["acquiredAt"]


MARKS_PAGE = """
query P {
  instanceMentions(filters: { verb: MARKS }) { id acquiredAt measurement { id } over { id } }
}
"""


async def test_a_page_of_marks_walks_each_image_once(
    authenticated_context: HttpContext,
) -> None:
    """The marks a page resolves are one batch: a longer page walks no more lineage and reads MEASURES once."""
    ctx = authenticated_context
    at = await lab(ctx)
    sample = await _entity(ctx, at.slice_kind, "S4")
    neuron = await _kind(ctx, "Neuron", category="STRUCTURE")
    scene = await seed.create_scene(ctx, "Page")
    dataset = await seed.create_array_dataset(
        ctx, "Volume", axes=seed.ZYX_AXES, shapes=[[8, 64, 64]]
    )
    await seed.register_into_scene(ctx, scene, dataset)
    anchor = await core_models.CoordinateAnchor.objects.acreate(
        dataset=dataset, organization=ctx.request.organization, coordinates={}
    )
    measures = {"entity": sample, "source": {"anchor": str(anchor.pk)}}
    await run(ctx, INSTANCE, {"input": {"verb": "MEASURES", **measures}})

    async def mark(n: int) -> None:
        for _ in range(n):
            shape = await _draw_on(ctx, SQUARE_ZYX, scene=str(scene.id))
            made = {"source": {"annotation": shape}, "newEntity": {"kind": neuron}}
            await run(ctx, INSTANCE, {"input": {"verb": "MARKS", **made}})

    async def page() -> tuple[list[dict], list[str]]:
        with QueryCounter() as counter:
            result = await schema.execute(MARKS_PAGE, context_value=_fresh_request(ctx))
        assert not result.errors, result.errors
        assert result.data is not None
        return result.data["instanceMentions"], counter.queries

    def walks(queries: list[str]) -> int:
        return sum("WITH RECURSIVE walk" in sql for sql in queries)

    await mark(2)
    two, short = await page()
    assert {r["over"][0]["id"] for r in two} == {str(dataset.pk)}
    await mark(4)
    six, long = await page()
    assert len(six) == 6
    assert all(r["over"] == [{"id": str(dataset.pk)}] for r in six)
    # A shape walks on its own (shapes derive from shapes); its image and collection once a page.
    assert walks(long) - walks(short) == 4, "one walk per extra shape, none per image"
