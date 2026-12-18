"""Tests for annotations and their collections.

The scene path of ``createAnnotation`` is the load-bearing sugar: the first
shape drawn on a scene mints the scene's collection -- its own coordinate
system copying the world's axes, a VALIDATED identity registration into the
world, and one annotation layer -- and every later shape appends to all of it.
The collection path stays inert: appending never touches layers or edges.
"""

from collections.abc import AsyncIterator, Sequence

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import enums, models
from mikro_server.schema import schema
from tests import seed

CREATE = """
mutation Create($input: CreateAnnotationInput!) {
  createAnnotation(input: $input) {
    id
    name
    kind
    vectors
    strokeWidth
    filled
    createdWithTransforms
    intrinsicBbox { min max }
    collection { id name scene { id } coordinateSystem { id residents { __typename } } }
  }
}
"""


def _counts(scene: "models.Scene") -> dict:
    return {
        "collections": models.AnnotationCollection.objects.count(),
        "systems": models.CoordinateSystem.objects.filter(
            annotation_collections__isnull=False
        ).count(),
        "layers": models.Layer.objects.filter(
            scene=scene, kind=enums.LayerKindChoices.ANNOTATION.value
        ).count(),
        "registrations": models.Transformation.objects.filter(
            output=scene.world
        ).count(),
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_drawing_on_a_scene_mints_its_collection(
    db: None, authenticated_context: HttpContext
) -> None:
    """The first annotation mints collection + system + registration + layer; the second reuses them all."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Canvas")

    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    first = result.data["createAnnotation"]
    assert first["collection"]["scene"]["id"] == str(scene.id)
    assert [
        r["__typename"] for r in first["collection"]["coordinateSystem"]["residents"]
    ] == ["AnnotationCollection"], "the shapes live in the collection's own space"
    assert first["strokeWidth"] == 1.0

    counts = await sync_to_async(_counts)(scene)
    assert counts == {"collections": 1, "systems": 1, "layers": 1, "registrations": 1}

    def registration() -> tuple[models.Transformation, list[str], list[str]]:
        edge = models.Transformation.objects.get(output=scene.world)
        system = models.CoordinateSystem.objects.get(
            annotation_collections__isnull=False
        )
        world_axes = [axis.name for axis in scene.world.axes.all().order_by("order")]
        drawing_axes = [axis.name for axis in system.axes.all().order_by("order")]
        return edge, world_axes, drawing_axes

    edge, world_axes, drawing_axes = await sync_to_async(registration)()
    assert drawing_axes == world_axes, "the drawing space mirrors the world's axes"
    assert edge.kind == enums.TransformKindChoices.BY_DIMENSION.value
    assert edge.validity == enums.PlacementValidityChoices.VALIDATED.value, (
        "an identity between two spaces with the same axes is exact by construction"
    )

    # The second shape appends: nothing new is minted.
    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[4.0, 5.0, 6.0]],
            }
        },
    )
    assert not result.errors, result.errors
    second = result.data["createAnnotation"]
    assert second["collection"]["id"] == first["collection"]["id"]

    counts = await sync_to_async(_counts)(scene)
    assert counts == {"collections": 1, "systems": 1, "layers": 1, "registrations": 1}
    assert await models.Annotation.objects.acount() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_drawing_after_the_layer_was_removed_brings_it_back(
    db: None, authenticated_context: HttpContext
) -> None:
    """Removing the layer leaves the collection; the next draw must not land where nothing draws it."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Canvas")

    async def draw(vector: list[float]) -> dict:
        result = await schema.execute(
            CREATE,
            context_value=ctx,
            variable_values={
                "input": {"scene": str(scene.id), "kind": "POINT", "vectors": [vector]}
            },
        )
        assert not result.errors, result.errors
        return result.data["createAnnotation"]

    first = await draw([1.0, 2.0, 3.0])
    await models.Layer.objects.filter(scene=scene).adelete()

    second = await draw([4.0, 5.0, 6.0])
    assert second["collection"]["id"] == first["collection"]["id"], (
        "the shapes drawn before still belong to it"
    )

    counts = await sync_to_async(_counts)(scene)
    assert counts == {"collections": 1, "systems": 1, "layers": 1, "registrations": 1}

    def drawn_collection() -> int:
        return models.Layer.objects.get(scene=scene).lens.annotation_collection_id

    assert str(await sync_to_async(drawn_collection)()) == first["collection"]["id"]

    # Once it is back, drawing appends again.
    await draw([7.0, 8.0, 9.0])
    assert (await sync_to_async(_counts)(scene))["layers"] == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_long_scene_name_does_not_refuse_the_first_draw(
    db: None, authenticated_context: HttpContext
) -> None:
    """The minted names derive from the scene's, and are therefore longer than it.

    The registration's name carries the scene's twice, so a scene name well inside a
    `varchar(255)` used to derive one outside it -- and Postgres refused the draw with "value
    too long for type character varying(255)". The names are text now, and arrive whole.
    """
    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "s" * 200)

    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    drawn = result.data["createAnnotation"]
    assert drawn["collection"]["name"] == f"{scene.name}/annotations"
    assert drawn["name"] == f"Annotation in {scene.name}/annotations"

    counts = await sync_to_async(_counts)(scene)
    assert counts == {"collections": 1, "systems": 1, "layers": 1, "registrations": 1}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_chain_version_is_readable_so_staleness_is_detectable(
    db: None, authenticated_context: HttpContext
) -> None:
    """`createdWithTransforms` finally has something to be compared with.

    The stored number always recorded the chain an annotation was drawn against, and
    `updateTransformation` always wrote a history row -- but the *current* chain version
    was exposed nowhere, so no client could tell a fresh shape from one whose chain has moved
    underneath it. `CoordinateSystem.transformVersion` is the missing read half, and it counts
    those history rows rather than a column any writer has to remember to bump.

    Both halves are provenance: neither takes part in resolving a coordinate, and a
    refinement does not move the shape's stored vectors.

    **The edge refined here is the derivation, and that is the point.** This used to refine a
    scene registration and expect the number to move, which the field's own description
    forbids -- it is the chain "down to its dataset's intrinsic pixel space", and a
    registration points the other way. The old walk counted it anyway while the box was
    composed along a different (empty) chain, so the number reported drift in a map the
    stored geometry never depended on. What a registration moving changes is where the
    collection sits in a world, which is a fact about its placement and is read off the
    registration's own provenance.
    """
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "Drift")

    collection = await schema.execute(
        "mutation M($input: CreateDerivedAnnotationCollectionInput!) { createDerivedAnnotationCollection(input: $input) { id coordinateSystem { id } } }",
        context_value=ctx,
        variable_values={
            "input": {
                "key": "traced",
                "axes": [
                    {"name": "c", "type": "CHANNEL"},
                    {"name": "y", "type": "SPACE"},
                    {"name": "x", "type": "SPACE"},
                ],
                "derivedFrom": [
                    {
                        "kind": "DATASET",
                        "dataset": str(dataset.pk),
                        "transform": {"kind": "SCALE", "scale": [1.0, 2.0, 2.0]},
                    }
                ],
            }
        },
    )
    assert not collection.errors, collection.errors
    collection_id = collection.data["createDerivedAnnotationCollection"]["id"]
    system_id = collection.data["createDerivedAnnotationCollection"][
        "coordinateSystem"
    ]["id"]

    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "collection": collection_id,
                "kind": "POINT",
                "vectors": [[0.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    drawn_against = result.data["createAnnotation"]["createdWithTransforms"]
    assert drawn_against, (
        "the box was pushed down a real chain, so there is a version to record"
    )

    current = """query V($id: ID!) { coordinateSystem(id: $id) { transformVersion } }"""
    before = await schema.execute(
        current, context_value=ctx, variable_values={"id": system_id}
    )
    assert not before.errors, before.errors
    assert before.data["coordinateSystem"]["transformVersion"] == drawn_against, (
        "nothing has moved, so the shape is not stale"
    )

    edge = await sync_to_async(models.Transformation.objects.get)(
        input_id=int(system_id)
    )
    refined = await schema.execute(
        "mutation R($input: UpdateTransformationInput!) { updateTransformation(input: $input) { id version } }",
        context_value=ctx,
        variable_values={"input": {"id": str(edge.pk), "validity": "VALIDATED"}},
    )
    assert not refined.errors, refined.errors

    after = await schema.execute(
        current, context_value=ctx, variable_values={"id": system_id}
    )
    assert not after.errors, after.errors
    assert after.data["coordinateSystem"]["transformVersion"] != drawn_against, (
        "a refined derivation leaves the shape detectably stale"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_scene_drawing_space_has_no_chain_to_be_stale_against(
    db: None, authenticated_context: HttpContext
) -> None:
    """The scene-minted collection answers 0, because its boxes are in its own coordinates.

    Its only edge is the registration into the world, and a registration is not on the path
    to pixels. So there is nothing to sum and nothing to go stale: the stored box does not
    depend on that edge, and the two zeros agreeing is the truth rather than a coincidence.
    """
    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Canvas")

    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    assert result.data["createAnnotation"]["createdWithTransforms"] == 0
    system_id = result.data["createAnnotation"]["collection"]["coordinateSystem"]["id"]

    edge = await sync_to_async(models.Transformation.objects.get)(output=scene.world)
    refined = await schema.execute(
        "mutation R($input: UpdateTransformationInput!) { updateTransformation(input: $input) { id version } }",
        context_value=ctx,
        variable_values={"input": {"id": str(edge.pk), "validity": "VALIDATED"}},
    )
    assert not refined.errors, refined.errors
    assert refined.data["updateTransformation"]["version"] > 1, (
        "the placement moved, and the edge's own version says so"
    )

    after = await schema.execute(
        "query V($id: ID!) { coordinateSystem(id: $id) { transformVersion } }",
        context_value=ctx,
        variable_values={"id": system_id},
    )
    assert not after.errors, after.errors
    assert after.data["coordinateSystem"]["transformVersion"] == 0, (
        "the shape's own geometry never crossed that edge"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_chain_version_of_a_space_with_no_pixels_is_zero(
    db: None, authenticated_context: HttpContext
) -> None:
    """A shared world has no path down to a pixel grid, and answers 0 rather than failing.

    The field sits on every coordinate system, so a client will ask a world for it. A
    calibrated or shared space's edges point *away* from intrinsic (see
    `graph_logic.intrinsic_chain`), so there is no chain to sum -- and no staleness to
    detect either, because nothing is denominated in its pixels.
    """
    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Worldly")
    world_id = await sync_to_async(lambda: str(scene.world.pk))()

    result = await schema.execute(
        "query V($id: ID!) { coordinateSystem(id: $id) { residents { __typename } transformVersion } }",
        context_value=ctx,
        variable_values={"id": world_id},
    )
    assert not result.errors, result.errors
    assert result.data["coordinateSystem"]["residents"] == [], "a world holds nothing"
    assert result.data["coordinateSystem"]["transformVersion"] == 0, (
        "no chain to sum, and the field must say so rather than raise"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_collection_xor_scene(
    db: None, authenticated_context: HttpContext
) -> None:
    """Exactly one of collection/scene: both or neither is an authoring error."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    neither = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={"input": {"kind": "POINT", "vectors": [[0.0, 0.0, 0.0]]}},
    )
    assert neither.errors, "neither collection nor scene must be refused"

    first = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not first.errors, first.errors
    collection_id = first.data["createAnnotation"]["collection"]["id"]

    both = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "collection": collection_id,
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert both.errors, "collection and scene together must be refused"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_annotation_names_who_drew_it(
    db: None, authenticated_context: HttpContext
) -> None:
    """`creator` is the user that drew the shape, readable straight off the annotation."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    created = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not created.errors, created.errors

    result = await schema.execute(
        "query ($id: ID!) { annotation(id: $id) { id creator { sub } } }",
        context_value=ctx,
        variable_values={"id": created.data["createAnnotation"]["id"]},
    )
    assert not result.errors, result.errors
    assert result.data["annotation"]["creator"] == {"sub": ctx.request.user.sub}

    # SET_NULL: the shape outlives its author, and then names nobody.
    await sync_to_async(models.Annotation.objects.update)(creator=None)
    orphaned = await schema.execute(
        "query ($id: ID!) { annotation(id: $id) { id creator { sub } } }",
        context_value=ctx,
        variable_values={"id": created.data["createAnnotation"]["id"]},
    )
    assert not orphaned.errors, orphaned.errors
    assert orphaned.data["annotation"]["creator"] is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_annotation_has_an_integer_id_and_its_old_uuid_still_finds_it(
    db: None, authenticated_context: HttpContext
) -> None:
    """The id is an integer pk; the UUID ids handed out before 0017 still resolve."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)
    made = await _draw(ctx, {"scene": str(scene.pk)}, vectors=[[0.0, 0.0, 0.0]])
    assert made["id"].isdigit(), made["id"]

    shape = await models.Annotation.objects.aget(pk=int(made["id"]))
    query = "query ($id: ID!) { annotation(id: $id) { id } }"
    by_uuid = await schema.execute(
        query, context_value=ctx, variable_values={"id": str(shape.uuid)}
    )
    assert not by_uuid.errors, by_uuid.errors
    assert by_uuid.data is not None
    assert by_uuid.data["annotation"]["id"] == made["id"]

    # Neither an integer nor a UUID: no shape, and an error rather than a crash.
    garbage = await schema.execute(
        query, context_value=ctx, variable_values={"id": "not-an-id"}
    )
    assert garbage.errors


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_drawing_into_a_collection_appends_only(
    db: None, authenticated_context: HttpContext
) -> None:
    """The collection path never touches layers or edges."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    first = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not first.errors, first.errors
    collection_id = first.data["createAnnotation"]["collection"]["id"]
    counts_before = await sync_to_async(_counts)(scene)

    appended = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "collection": collection_id,
                "kind": "PATH",
                "vectors": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
            }
        },
    )
    assert not appended.errors, appended.errors
    assert appended.data["createAnnotation"]["collection"]["id"] == collection_id
    assert await sync_to_async(_counts)(scene) == counts_before


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_annotation_layer_in_a_second_scene_needs_a_registration(
    db: None, authenticated_context: HttpContext
) -> None:
    """A foreign scene refuses the layer as UNREGISTERED until the registration is authored."""
    ctx = authenticated_context
    scene_a = await seed.create_scene(ctx, "Home")
    scene_b = await seed.create_scene(ctx, "Away")

    first = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene_a.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not first.errors, first.errors
    collection_id = first.data["createAnnotation"]["collection"]["id"]

    layer_mutation = "mutation M($i: CreateAnnotationLayerInput!) { createAnnotationLayer(input: $i) { id } }"
    refused = await schema.execute(
        layer_mutation,
        context_value=ctx,
        variable_values={
            "i": {
                "scene": str(scene_b.id),
                "lens": await seed.whole_lens_id(
                    models.AnnotationCollection, collection_id
                ),
            }
        },
    )
    assert refused.errors, (
        "an unregistered collection must be refused in a foreign scene"
    )
    assert "createTransformation" in str(refused.errors[0])

    def collection_system() -> models.CoordinateSystem:
        return models.AnnotationCollection.objects.get(
            pk=collection_id
        ).coordinate_system

    system = await sync_to_async(collection_system)()
    await seed.register_into_scene(ctx, scene_b, system=system)

    allowed = await schema.execute(
        layer_mutation,
        context_value=ctx,
        variable_values={
            "i": {
                "scene": str(scene_b.id),
                "lens": await seed.whole_lens_id(
                    models.AnnotationCollection, collection_id
                ),
            }
        },
    )
    assert not allowed.errors, allowed.errors


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_update_annotation_recomputes_derived_fields(
    db: None, authenticated_context: HttpContext
) -> None:
    """New vectors re-derive the bounding box; the rest edits in place."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    made = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not made.errors, made.errors
    annotation = made.data["createAnnotation"]
    bbox_before = annotation["intrinsicBbox"]

    update = """
    mutation Update($input: UpdateAnnotationInput!) {
      updateAnnotation(input: $input) {
        id
        name
        filled
        vectors
        intrinsicBbox { min max }
      }
    }
    """
    result = await schema.execute(
        update,
        context_value=ctx,
        variable_values={
            "input": {
                "id": annotation["id"],
                "name": "Renamed",
                "filled": True,
                "vectors": [[10.0, 20.0, 30.0]],
            }
        },
    )
    assert not result.errors, result.errors
    updated = result.data["updateAnnotation"]
    assert updated["name"] == "Renamed"
    assert updated["filled"] is True
    assert updated["vectors"] == [[10.0, 20.0, 30.0]]
    assert updated["intrinsicBbox"] != bbox_before, (
        "moved vectors must move the derived box"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_delete_guards(
    db: None, authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    """Only the creator (or an admin) deletes; a same-org bot without ownership is denied."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    made = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not made.errors, made.errors
    annotation = made.data["createAnnotation"]
    collection_id = annotation["collection"]["id"]

    delete_annotation = (
        "mutation D($input: DeleteAnnotationInput!) { deleteAnnotation(input: $input) }"
    )
    denied = await schema.execute(
        delete_annotation,
        context_value=bot_context,
        variable_values={"input": {"id": annotation["id"]}},
    )
    assert denied.errors, "a non-owner non-admin must not delete an annotation"
    assert await models.Annotation.objects.filter(pk=annotation["id"]).aexists()

    delete_collection = "mutation D($input: DeleteAnnotationCollectionInput!) { deleteAnnotationCollection(input: $input) }"
    denied = await schema.execute(
        delete_collection,
        context_value=bot_context,
        variable_values={"input": {"id": collection_id}},
    )
    assert denied.errors, "a non-owner non-admin must not delete a collection"

    allowed = await schema.execute(
        delete_annotation,
        context_value=ctx,
        variable_values={"input": {"id": annotation["id"]}},
    )
    assert not allowed.errors, allowed.errors
    assert not await models.Annotation.objects.filter(pk=annotation["id"]).aexists()

    allowed = await schema.execute(
        delete_collection,
        context_value=ctx,
        variable_values={"input": {"id": collection_id}},
    )
    assert not allowed.errors, allowed.errors
    assert not await models.AnnotationCollection.objects.filter(
        pk=collection_id
    ).aexists()
    assert not await models.CoordinateSystem.objects.filter(
        annotation_collections__isnull=False
    ).aexists(), "the drawing system cascades with its collection"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_coordinates_surface(
    db: None, authenticated_context: HttpContext
) -> None:
    """Pins go in and come back as named coordinates; an update replaces the whole set."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    made = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
                "coordinates": [{"name": "t", "value": 0}, {"name": "c", "value": 2}],
            }
        },
    )
    assert not made.errors, made.errors
    annotation_id = made.data["createAnnotation"]["id"]

    query = "query Get($id: ID!) { annotation(id: $id) { coordinates { name value } } }"
    result = await schema.execute(
        query, context_value=ctx, variable_values={"id": annotation_id}
    )
    assert not result.errors, result.errors
    pins = {c["name"]: c["value"] for c in result.data["annotation"]["coordinates"]}
    assert pins == {"t": 0, "c": 2}

    update = "mutation U($input: UpdateAnnotationInput!) { updateAnnotation(input: $input) { coordinates { name value } } }"
    result = await schema.execute(
        update,
        context_value=ctx,
        variable_values={
            "input": {"id": annotation_id, "coordinates": [{"name": "t", "value": 5}]}
        },
    )
    assert not result.errors, result.errors
    pins = {
        c["name"]: c["value"] for c in result.data["updateAnnotation"]["coordinates"]
    }
    assert pins == {"t": 5}, "the whole pin set is replaced, not merged"


async def _draw(ctx: HttpContext, target: dict, **fields: object) -> dict:
    """One shape via createAnnotation; returns the payload."""
    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={"input": {**target, "kind": "POINT", **fields}},
    )
    assert not result.errors, result.errors
    return result.data["createAnnotation"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_pinned_to_filter(db: None, authenticated_context: HttpContext) -> None:
    """Containment on the pinned dict: spanning a coordinate never matches a pin on it."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    first = await _draw(
        ctx,
        {"scene": str(scene.id)},
        name="both",
        vectors=[[0.0, 0.0, 0.0]],
        coordinates=[{"name": "t", "value": 0}, {"name": "c", "value": 0}],
    )
    collection_id = first["collection"]["id"]
    target = {"collection": collection_id}
    await _draw(
        ctx,
        target,
        name="t3",
        vectors=[[1.0, 1.0, 1.0]],
        coordinates=[{"name": "t", "value": 3}],
    )
    await _draw(ctx, target, name="spanning", vectors=[[2.0, 2.0, 2.0]])

    query = "query L($filters: AnnotationFilter) { annotations(filters: $filters) { name } }"

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={"filters": {"pinnedTo": [{"name": "t", "value": 3}]}},
    )
    assert not result.errors, result.errors
    assert {a["name"] for a in result.data["annotations"]} == {"t3"}

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "filters": {
                "pinnedTo": [{"name": "t", "value": 0}, {"name": "c", "value": 0}]
            }
        },
    )
    assert not result.errors, result.errors
    assert {a["name"] for a in result.data["annotations"]} == {"both"}

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={"filters": {"pinnedTo": [{"name": "z", "value": 0}]}},
    )
    assert not result.errors, result.errors
    assert result.data["annotations"] == [], "a spanning annotation never matches a pin"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_spatial_filters(db: None, authenticated_context: HttpContext) -> None:
    """Overlap and point containment against the cube column, scoped to one frame."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    first = await _draw(
        ctx,
        {"scene": str(scene.id)},
        name="near",
        vectors=[[0.0, 0.0, 0.0], [10.0, 10.0, 10.0]],
    )
    collection_id = first["collection"]["id"]
    await _draw(
        ctx,
        {"collection": collection_id},
        name="far",
        vectors=[[100.0, 100.0, 100.0], [200.0, 200.0, 200.0]],
    )

    query = "query L($filters: AnnotationFilter) { annotations(filters: $filters) { name } }"

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "filters": {
                "collection": collection_id,
                "intersects": {"min": [5.0, 5.0, 5.0], "max": [20.0, 20.0, 20.0]},
            }
        },
    )
    assert not result.errors, result.errors
    assert {a["name"] for a in result.data["annotations"]} == {"near"}

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "filters": {
                "collection": collection_id,
                "containsPoint": [150.0, 150.0, 150.0],
            }
        },
    )
    assert not result.errors, result.errors
    assert {a["name"] for a in result.data["annotations"]} == {"far"}

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "filters": {"intersects": {"min": [0.0, 0.0, 0.0], "max": [1.0, 1.0, 1.0]}}
        },
    )
    assert result.errors, "a spatial predicate without a frame must be refused"
    assert "frame" in str(result.errors[0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_nearest_annotations(
    db: None, authenticated_context: HttpContext
) -> None:
    """Cube-distance ordering, limit, and exclusion of shapes with no box."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    first = await _draw(
        ctx, {"scene": str(scene.id)}, name="a", vectors=[[0.0, 0.0, 0.0]]
    )
    collection_id = first["collection"]["id"]
    await _draw(
        ctx, {"collection": collection_id}, name="b", vectors=[[50.0, 50.0, 50.0]]
    )
    await _draw(
        ctx, {"collection": collection_id}, name="c", vectors=[[200.0, 200.0, 200.0]]
    )
    await _draw(ctx, {"collection": collection_id}, name="boxless", vectors=[])

    query = "query N($collection: ID!, $point: [Float!]!, $limit: Int!) { nearestAnnotations(collection: $collection, point: $point, limit: $limit) { name } }"

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "collection": collection_id,
            "point": [1.0, 1.0, 1.0],
            "limit": 10,
        },
    )
    assert not result.errors, result.errors
    assert [a["name"] for a in result.data["nearestAnnotations"]] == ["a", "b", "c"], (
        "ordered by cube distance; the boxless shape is nowhere, not near"
    )

    result = await schema.execute(
        query,
        context_value=ctx,
        variable_values={
            "collection": collection_id,
            "point": [199.0, 199.0, 199.0],
            "limit": 2,
        },
    )
    assert not result.errors, result.errors
    assert [a["name"] for a in result.data["nearestAnnotations"]] == ["c", "b"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_bulk_create(db: None, authenticated_context: HttpContext) -> None:
    """Many shapes, one call: one minted bundle, per-shape boxes, uniform version, history intact."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    mutation = """
    mutation Bulk($input: CreateAnnotationsInput!) {
      createAnnotations(input: $input) {
        id
        name
        createdWithTransforms
        intrinsicBbox { min max }
        collection { id }
      }
    }
    """
    specs = [
        {
            "kind": "POINT",
            "name": "one",
            "vectors": [[0.0, 0.0, 0.0]],
            "coordinates": [{"name": "t", "value": 0}],
        },
        {"kind": "POINT", "name": "two", "vectors": [[5.0, 5.0, 5.0]]},
        {
            "kind": "PATH",
            "name": "three",
            "vectors": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
        },
    ]
    result = await schema.execute(
        mutation,
        context_value=ctx,
        variable_values={"input": {"scene": str(scene.id), "annotations": specs}},
    )
    assert not result.errors, result.errors
    created = result.data["createAnnotations"]
    assert [a["name"] for a in created] == ["one", "two", "three"]
    assert len({a["collection"]["id"] for a in created}) == 1
    assert all(a["intrinsicBbox"] is not None for a in created), (
        "every shape gets its box"
    )
    assert len({a["createdWithTransforms"] for a in created}) == 1, (
        "one version read for the whole batch"
    )

    counts = await sync_to_async(_counts)(scene)
    assert counts == {
        "collections": 1,
        "systems": 1,
        "layers": 1,
        "registrations": 1,
    }, "the batch mints the scene bundle exactly once"
    assert await models.Annotation.objects.acount() == 3

    def history_rows() -> int:
        return models.Annotation.provenance.model.objects.count()

    assert await sync_to_async(history_rows)() == 3, (
        "bulk-created rows still write their history"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_judged_on_is_metadata_and_org_scoped(
    db: None, authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    """`judgedFrom` lenses read back as `judgedOn` in their concrete kind, pin nothing, make the shape JUDGED, and a lens of another organization is refused."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)
    dataset = await seed.create_array_dataset(ctx)
    channel = await seed.channel_lens(
        ctx, await seed.create_lens(ctx, dataset), index=1
    )
    foreign = await seed.create_lens(
        other_org_context, await seed.create_array_dataset(other_org_context)
    )

    bulk = """
    mutation Bulk($input: CreateAnnotationsInput!) {
      createAnnotations(input: $input) { name origin coordinates { name } judgedOn { __typename id } }
    }
    """
    specs = [
        {
            "kind": "PATH",
            "name": "traced",
            "vectors": [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0]],
            "judgedFrom": [{"lens": str(channel.id)}],
        },
        {"kind": "POINT", "name": "untraced", "vectors": [[0.0, 0.0, 0.0]]},
    ]
    result = await schema.execute(
        bulk,
        context_value=ctx,
        variable_values={"input": {"scene": str(scene.id), "annotations": specs}},
    )
    assert not result.errors, result.errors
    traced, untraced = result.data["createAnnotations"]
    assert traced["judgedOn"] == [{"__typename": "ArrayLens", "id": str(channel.id)}]
    assert traced["origin"] == "JUDGED"
    assert traced["coordinates"] == [], (
        "traced on a channel lens is not pinned to that channel"
    )
    assert untraced["judgedOn"] == []
    assert untraced["origin"] == "COMPUTED"

    refused = await schema.execute(
        bulk,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "annotations": [
                    {**specs[0], "judgedFrom": [{"lens": str(foreign.id)}]}
                ],
            }
        },
    )
    assert (
        refused.errors
        and "does not exist in this organization" in refused.errors[0].message
    )
    assert await models.Annotation.objects.acount() == 2, (
        "a refused judgedFrom draws nothing"
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_judged_lens_keeps_its_role_and_who_said_it(
    db: None, authenticated_context: HttpContext
) -> None:
    """A role rides with its lens and client, is found by `judgedAs`, and is replaced, never merged."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)
    whole = await seed.create_lens(ctx, await seed.create_array_dataset(ctx))
    traced, seen = [
        str((await seed.channel_lens(ctx, whole, index=index)).pk) for index in (0, 1)
    ]

    async def run(query: str, **variables: object) -> ExecutionResult:
        return await schema.execute(query, context_value=ctx, variable_values=variables)

    sources = "id judgedSources { role lens { id } creatorClient { clientId } }"
    made = await run(
        "mutation C($input: CreateAnnotationInput!) { createAnnotation(input: $input) { "
        + sources
        + " } }",
        input={
            "scene": str(scene.pk),
            "kind": "POINT",
            "vectors": [[0.0, 0.0, 0.0]],
            "judgedFrom": [
                {"lens": traced, "role": "traced_on"},
                {"lens": seen, "role": "visible"},
            ],
        },
    )
    assert not made.errors, made.errors
    assert made.data is not None
    shape = made.data["createAnnotation"]
    who = {"clientId": "static"}
    assert shape["judgedSources"] == [
        {"role": "traced_on", "lens": {"id": traced}, "creatorClient": who},
        {"role": "visible", "lens": {"id": seen}, "creatorClient": who},
    ]

    async def found(**judged_as: str) -> int:
        result = await run(
            "query Q($as: JudgedAsInput!) { annotations(filters: { judgedAs: $as }) { id } }",
            **{"as": judged_as},
        )
        assert not result.errors, result.errors
        assert result.data is not None
        return len(result.data["annotations"])

    assert await found(role="traced_on", lens=traced, app="static_app") == 1
    assert await found(role="traced_on", lens=seen) == 0, "role and lens are one row's"
    assert await found(role="traced_on", app="another.app") == 0

    update = (
        "mutation U($input: UpdateAnnotationInput!) { updateAnnotation(input: $input) { "
        + sources
        + " } }"
    )
    swapped = await run(
        update,
        input={"id": shape["id"], "judgedFrom": [{"lens": seen, "role": "traced_on"}]},
    )
    assert not swapped.errors, swapped.errors
    assert swapped.data is not None
    assert swapped.data["updateAnnotation"]["judgedSources"] == [
        {"role": "traced_on", "lens": {"id": seen}, "creatorClient": who}
    ]
    refused = await run(
        update,
        input={"id": shape["id"], "judgedFrom": [{"lens": seen, "role": "Channel 1"}]},
    )
    assert refused.errors and "a role is a short lowercase word" in str(refused.errors)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_annotation_lists_are_org_scoped(
    db: None, authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    """The root lists never leak across organizations -- the hole the old dataRois field had."""
    ctx = authenticated_context
    scene = await seed.create_scene(ctx)

    made = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[0.0, 0.0, 0.0]],
            }
        },
    )
    assert not made.errors, made.errors

    query = "query { annotations { id } annotationCollections { id } }"
    ours = await schema.execute(query, context_value=ctx)
    assert not ours.errors, ours.errors
    assert len(ours.data["annotations"]) == 1
    assert len(ours.data["annotationCollections"]) == 1

    theirs = await schema.execute(query, context_value=other_org_context)
    assert not theirs.errors, theirs.errors
    assert theirs.data["annotations"] == []
    assert theirs.data["annotationCollections"] == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_every_change_is_announced_to_the_collections_room(
    db: None, authenticated_context: HttpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Draw, edit, bulk-draw and delete each tell the collection's subscribers -- the bulk as one message."""
    from core import channels

    heard: list[tuple[dict, list[str]]] = []
    monkeypatch.setattr(
        channels.annotation_channel,
        "broadcast",
        lambda message, groups=None: heard.append(
            (message.model_dump(exclude_none=True), list(groups or []))
        ),
    )

    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Canvas")

    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    drawn = result.data["createAnnotation"]
    collection_id = int(drawn["collection"]["id"])
    room = [channels.collection_annotations_room(collection_id)]
    assert heard == [({"create": drawn["id"]}, room)]

    heard.clear()
    update = "mutation U($input: UpdateAnnotationInput!) { updateAnnotation(input: $input) { id } }"
    result = await schema.execute(
        update,
        context_value=ctx,
        variable_values={"input": {"id": drawn["id"], "name": "Renamed"}},
    )
    assert not result.errors, result.errors
    assert heard == [({"update": drawn["id"]}, room)]

    heard.clear()
    bulk = "mutation B($input: CreateAnnotationsInput!) { createAnnotations(input: $input) { id } }"
    specs = [{"kind": "POINT", "vectors": [[float(i), 0.0, 0.0]]} for i in range(3)]
    result = await schema.execute(
        bulk,
        context_value=ctx,
        variable_values={
            "input": {"collection": str(collection_id), "annotations": specs}
        },
    )
    assert not result.errors, result.errors
    assert heard == [
        ({"create_many": [row["id"] for row in result.data["createAnnotations"]]}, room)
    ], "bulk_create fires no post_save: one explicit message for the batch"

    heard.clear()
    delete = (
        "mutation D($input: DeleteAnnotationInput!) { deleteAnnotation(input: $input) }"
    )
    result = await schema.execute(
        delete, context_value=ctx, variable_values={"input": {"id": drawn["id"]}}
    )
    assert not result.errors, result.errors
    assert heard == [({"delete": drawn["id"]}, room)]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_collections_subscription_relays_its_changes_and_is_org_scoped(
    db: None,
    authenticated_context: HttpContext,
    other_org_context: HttpContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each relayed id comes back as the event it stands for; another organization cannot listen in."""
    from types import SimpleNamespace

    from django.core.exceptions import PermissionDenied

    from core import channels, subscriptions

    ctx = authenticated_context
    scene = await seed.create_scene(ctx, "Canvas")
    result = await schema.execute(
        CREATE,
        context_value=ctx,
        variable_values={
            "input": {
                "scene": str(scene.id),
                "kind": "POINT",
                "vectors": [[1.0, 2.0, 3.0]],
            }
        },
    )
    assert not result.errors, result.errors
    drawn = result.data["createAnnotation"]
    collection_id = drawn["collection"]["id"]

    gone = "999999999"  # an id no shape has
    relayed = [
        channels.AnnotationSignal(create=drawn["id"]),
        channels.AnnotationSignal(
            create=gone
        ),  # drawn and deleted in one breath: skipped
        channels.AnnotationSignal(create_many=[drawn["id"], gone]),
        channels.AnnotationSignal(update=drawn["id"]),
        channels.AnnotationSignal(delete=gone),
    ]
    listened: list[list[str]] = []

    async def listen(
        info: object, rooms: Sequence[str]
    ) -> AsyncIterator[channels.AnnotationSignal]:
        listened.append(list(rooms))
        for signal in relayed:
            yield signal

    monkeypatch.setattr(channels.annotation_channel, "listen", listen)

    events = [
        event
        async for event in subscriptions.annotations(
            None, SimpleNamespace(context=ctx), collection=collection_id
        )
    ]
    assert listened == [[channels.collection_annotations_room(collection_id)]]
    assert [
        (
            str(e.create.id) if e.create else None,
            str(e.update.id) if e.update else None,
            e.delete,
        )
        for e in events
    ] == [
        (drawn["id"], None, None),
        (drawn["id"], None, None),
        (None, drawn["id"], None),
        (None, None, gone),
    ]

    with pytest.raises(PermissionDenied):
        async for _ in subscriptions.annotations(
            None, SimpleNamespace(context=other_org_context), collection=collection_id
        ):
            pass

    # Through the schema, with the client's own selection: the fields of a relayed row
    # must resolve inside the subscription's async context, not only its id.
    watch = """
    subscription Watch($collection: ID!) {
      annotations(collection: $collection) {
        create { id name kind vectors strokeColor fillColor strokeWidth filled coordinates { name value } }
        update { id name }
        delete
      }
    }
    """
    stream = await schema.subscribe(
        watch, variable_values={"collection": collection_id}, context_value=ctx
    )
    payloads = [payload async for payload in stream]
    assert not any(payload.errors for payload in payloads), [
        payload.errors for payload in payloads
    ]
    first = payloads[0].data["annotations"]
    assert first["create"]["id"] == drawn["id"] and first["create"]["vectors"] == [
        [1.0, 2.0, 3.0]
    ]
    assert (
        first["create"]["strokeColor"] == [255, 255, 255, 255]
        and first["create"]["coordinates"] == []
    )
    assert payloads[-1].data["annotations"] == {
        "create": None,
        "update": None,
        "delete": gone,
    }
