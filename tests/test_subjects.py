"""What data is about, through what it was made from: ``subjects``.

An image answers with its own MEASURES mention; data derived from it says nothing of its own
and answers with the image's, one hop up and naming the image; data about nothing answers
nothing.
"""

import pytest
from kante.context import HttpContext

from core import models as core_models
from tests.test_annotation_lineage import CORNERS, _drawn_on
from tests.test_derived_lineage import _made
from tests.test_entity_search import INSTANCE, _entity, lab, run
from tests.test_lens_geometry import _draw
from tests.test_measured_roots import _image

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
      region { id key label }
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
    # The shape, its collection, then the image the collection is drawn on.
    assert [(row["depth"], row["mention"]["entity"]["id"]) for row in rows] == [
        (2, sample)
    ]
    assert rows[0]["via"]["kind"] == "DATASET"
    assert rows[0]["via"]["id"] == str(dataset.pk)
    assert rows[0]["mention"]["anchor"]["dataset"]["id"] == str(dataset.pk)
