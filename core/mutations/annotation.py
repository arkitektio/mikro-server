"""Mutations for annotations: the human-drawn, editable shapes.

``createAnnotation`` takes either a collection or a scene, exactly one. The
scene path is the sugar that makes drawing feel direct: the first shape drawn
on a scene mints that scene's collection -- its own coordinate system copying
the world's axes, an identity registration into the world, and one annotation
layer -- and every later shape appends to it. The edge is authored here, at
collection creation: this is not a layer mutation fabricating placement, it is a
creation flow stating where a brand-new space sits, once.
"""

import kante
import strawberry
from arkitekt_service.collaborations.guests import require_in_collaboration
from django.db import IntegrityError, transaction
from kante.types import Info
from pydantic import (
    BaseModel,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)
from simple_history.utils import bulk_create_with_history

from core import channels, enums, made, models, scalars, types
from core import descriptors as descriptors_logic
from core.creation import CreationContext
from core.input_unions import camel_field, prose_errors
from core.inputs.coords import AxisInputModel, CoordinateInput, CoordinateInputModel
from core.inputs.validators import assert_rgba, assert_shape_vectors
from core.logic import annotation_index, annotation_lineage
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import deletion as deletion_logic
from core.logic import graph as graph_logic
from core.mutations._generic import assert_app_may_judge, make_delete, self_owner
from core.scoping import get_for_org, get_in_org_unshared
from mikro_server.contract import ANNOTATOR, EDITOR


class _ShapeInputModel(BaseModel):
    """The geometry and styling a drawn shape is authored with, and their rules.

    Shared by the three inputs that carry a shape -- one drawn, one of a batch, one
    edited -- so the rules cannot hold on one path and not the others. Every field is
    optional here and the subclasses restate the ones they require, which is the only
    difference between drawing a shape and editing one.
    """

    kind: enums.AnnotationKind | None = None
    vectors: list[list[float]] | None = None
    stroke_color: list[int] | None = None
    fill_color: list[int] | None = None

    @field_validator("stroke_color", "fill_color")
    @classmethod
    def _colors_are_rgba(
        cls, color: list[int] | None, info: ValidationInfo
    ) -> list[int] | None:
        if color is not None:
            assert_rgba(color, field=camel_field(info.field_name), maximum=255)
        return color

    @model_validator(mode="after")
    def _geometry_describes_the_kind(self) -> "_ShapeInputModel":
        # Checked together because the rule depends on both: how many vertices a shape
        # needs is a fact about its kind. On an edit either may be omitted, and then the
        # stored one still governs -- so the kind is read off the model only when given,
        # and the count check is skipped when it is not.
        if self.vectors is not None:
            assert_shape_vectors(
                self.vectors, kind=self.kind.value if self.kind else None
            )
        return self


_DERIVED_FROM_DESCRIPTION = (
    "The shapes this one was made from, and how: a path refined into a smoother one, a rectangle converted to a polygon, the pieces a shape was split into, a shape merged "
    "from several. In order; read back as `Annotation.derivedFrom`, and from the source as `derivedAnnotations`. A record of the act, never an edge: the shapes are already "
    "placed by their collections, and a source in another collection relates to this one through that collection's own `derivedFrom`. A shape edited in place keeps its "
    "history instead"
)


_JUDGED_FROM_DESCRIPTION = (
    "Instead of `derivedFrom`, for a shape a person drew: the lenses they judged it on (the channel a neurite was traced in) and any shapes they made it from. "
    "Given, even empty, the shape is JUDGED; omitted, COMPUTED. Metadata only: it neither pins the shape (`coordinates`) nor places it (the collection's edges)"
)


_INDEX_DESCRIPTION = (
    "The shape's index in its collection: positive, unique there, and what a table keyed by the collection reads. Omit it for the next one above every index the "
    "collection has handed out; give it to keep a number from where the shape came from (an ROI's id in Suite2p, plus one). Refused when a shape holds it"
)


@prose_errors
@kante.pydantic_input(
    annotation_lineage.AnnotationSourceInputModel,
    description="One thing a new shape was made from: a shape and how, or (`judgedFrom`) a lens it was judged on",
)
class AnnotationSourceInput:
    """One source of a new shape's `derivedFrom` or `judgedFrom`: a shape, or (judged) a lens."""

    annotation: strawberry.ID | None = strawberry.field(
        default=None,
        description="The shape it was made from. Any annotation you can see in this organization, in this collection or another. Exclusive with `lens`",
    )
    relation: enums.AnnotationRelation | None = strawberry.field(
        default=None,
        description="(with `annotation`) How it was made from it. REFINED holds the kind, CONVERTED changes it, MERGED names every source",
    )
    lens: strawberry.ID | None = strawberry.field(
        default=None,
        description="(`judgedFrom` only) A lens the person judged the shape on: the channel or layer they looked at. Any kind of lens",
    )
    role: str | None = strawberry.field(
        default=None,
        description="(with `lens`) The part it played, in your app's own words: `traced_on`, `visible`. A literal, never built from data. Kept with your app and handed back; the server does not act on it",
    )
    reason: str | None = strawberry.field(
        default=None,
        description="A free-form note on why or how, e.g. 'smoothed with a 3 px window'. The algorithm itself is the creating task's",
    )


class CreateAnnotationInputModel(_ShapeInputModel):
    collection: str | None = None
    scene: str | None = None
    kind: enums.AnnotationKind
    name: str | None = None
    description: str | None = None
    coordinates: list[CoordinateInputModel] | None = None
    stroke_width: float | None = None
    filled: bool | None = None
    derived_from: list[annotation_lineage.AnnotationSourceInputModel] | None = None
    judged_from: list[annotation_lineage.AnnotationSourceInputModel] | None = None
    index: int | None = None


@prose_errors
@kante.pydantic_input(
    CreateAnnotationInputModel,
    description="Input for drawing an annotation. Provide exactly one of `collection` (append to it) or `scene` (draw on the scene: its annotation collection is found, or minted on first use together with its coordinate system, its registration into the world, and its layer; a layer removed since is added back)",
)
class CreateAnnotationInput:
    """Input for drawing an annotation into a collection or onto a scene."""

    collection: strawberry.ID | None = strawberry.field(
        default=None,
        description="The annotation collection to draw into. Exclusive with `scene`",
    )
    scene: strawberry.ID | None = strawberry.field(
        default=None,
        description="The scene to draw on. Its annotation collection is reused when it exists; the first annotation mints it -- a coordinate system copying the world's axes, an identity registration into the world, and one annotation layer. A layer removed since is added back. Exclusive with `collection`",
    )
    kind: enums.AnnotationKind = strawberry.field(
        description="The kind of annotation to draw, e.g. 'polygon', 'path', 'point'. This determines how the vectors are interpreted and drawn"
    )
    name: str | None = strawberry.field(
        default=None,
        description="Optional name for the annotation. Defaults to a name derived from its collection",
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the annotation"
    )
    vectors: list[scalars.ThreeDVector] = strawberry.field(
        default=None,
        description="The annotation's vertices, in the collection's own coordinates",
    )
    coordinates: list[CoordinateInput] | None = strawberry.field(
        default=None,
        description="The discrete coordinates this annotation is pinned to, e.g. [{name: 't', value: 0}, {name: 'c', value: 0}]. A coordinate the annotation does not pin is one it spans",
    )
    stroke_color: list[int] | None = strawberry.field(
        default=None,
        description="Stroke (outline) color of the geometry, as RGBA: four components, each 0..255 (default white)",
    )
    fill_color: list[int] | None = strawberry.field(
        default=None,
        description="Fill color of the geometry, as RGBA: four components, each 0..255, or null for no fill",
    )
    stroke_width: float | None = strawberry.field(
        default=None,
        description="Stroke width, in the drawing space's units (default 1.0)",
    )
    filled: bool | None = strawberry.field(
        default=None,
        description="Whether the geometry is filled with fill_color (default false)",
    )
    derived_from: list[AnnotationSourceInput] | None = strawberry.field(
        default=None, description=_DERIVED_FROM_DESCRIPTION
    )
    judged_from: list[AnnotationSourceInput] | None = strawberry.field(
        default=None, description=_JUDGED_FROM_DESCRIPTION
    )
    index: int | None = strawberry.field(default=None, description=_INDEX_DESCRIPTION)


def _mint_scene_collection(
    scene: "models.Scene", ctx: CreationContext
) -> "models.AnnotationCollection":
    """The scene's default drawing surface: collection + system + registration + layer, atomically.

    The world's navigable axes -- time and space -- are copied onto the collection's own
    system, which is exactly the claim the identity registration then makes -- so the edge
    is exact by construction and wears VALIDATED -- an identity over the axes two spaces
    share is exact.

    Only the navigable ones, because a vertex has a component per axis of its drawing space
    and a shape is drawn at a place. A world may carry a channel axis (a physical space
    calibrated straight off a (c, y, x) image does), and copying it would make the first
    component of every vertex a channel: a rectangle at x = 4405 read as channel 4405. A
    shape says which channel it is on with a pin, which may name an axis its space lacks.

    That copying is also why ``create_identity_registration`` may write its edge without
    running ``assert_edge_rank``, as every other edge writer does: the axes the edge names
    are the same on both sides *by construction here*, so there is nothing for a rank check to
    disagree with. (This paragraph used to claim the RFC-6 collision guard ran inside that
    function. RFC-9 deleted the guard -- a space may hold rival edges, resolved by the
    stated tie-break rather than refused at write.)
    """
    world = scene.world
    if world is None:
        raise ValueError(f"Scene {scene.pk} has no world coordinate system to draw in.")
    world_axes = [
        axis
        for axis in world.axes.all()
        if axis.type in coordinate_system_logic.NAVIGABLE_TYPES
    ]
    if not world_axes:
        raise ValueError(
            f"World '{world.name}' of scene {scene.pk} has no time or space axis to draw along."
        )

    collection = models.AnnotationCollection.objects.create(
        name=f"{scene.name}/annotations",
        scene=scene,
        creator=ctx.user,
        organization=ctx.organization,
        **ctx.provenance_kwargs(),
    )
    system = graph_logic.create_collection_system(
        name=f"{collection.name}/drawing",
        axes=[
            AxisInputModel(
                name=axis.name,
                type=enums.AxisType(axis.type),
                long_name=axis.long_name,
                description=axis.description,
            )
            for axis in world_axes
        ],
        owner=collection,
        ctx=ctx,
    )
    graph_logic.create_identity_registration(
        input_system=system,
        world=world,
        shared=[axis.name for axis in world_axes],
        name=f"{collection.name} -> {scene.name} (drawn)",
        validity=enums.PlacementValidityChoices.VALIDATED.value,
        ctx=ctx,
    )
    # After the registration, not before. It used to run first and got the right answer for
    # the wrong reason -- there were no edges yet, so the walk had nothing to cross and
    # answered "my own space". The walk now refuses a registration on its own account, so
    # the order no longer decides the answer, and asking once everything is written is how
    # it stays that way.
    graph_logic.record_bbox_frame(collection, system)

    _add_scene_layer(scene, collection)
    return collection


def _add_scene_layer(
    scene: "models.Scene", collection: "models.AnnotationCollection"
) -> None:
    # Minted here like every collection: the whole lens is the collection's handle, and the
    # layer draws through it.
    models.Layer.objects.create(
        kind=enums.LayerKind.ANNOTATION,
        scene=scene,
        lens=coordinate_system_logic.whole_lens(collection),
        blending=enums.Blending.NORMAL,
        opacity=1.0,
        visible=True,
        order=0,
    )


def _restore_scene_layer(
    scene: "models.Scene", collection: "models.AnnotationCollection"
) -> None:
    """Give a scene's collection its layer back, if the layer was removed.

    Removing a layer leaves the collection and its shapes standing, so the next draw finds
    the collection and appends to it. With no layer over it, that shape is saved and never
    drawn, which reads to whoever drew it as a shape that was not saved at all. Drawing on a
    scene is asking to see the shape, so the layer returns, and the earlier shapes with it.

    The lock is the race the collection's OneToOne settles for a first draw: there is no such
    constraint on a layer, and two draws at once must not add two.
    """
    has_layer = models.Layer.objects.filter(
        scene=scene, lens__in=collection.lenses.all()
    )
    if has_layer.exists():
        return
    with transaction.atomic():
        models.Scene.objects.select_for_update().get(pk=scene.pk)
        if not has_layer.exists():
            _add_scene_layer(scene, collection)


def _find_or_mint_scene_collection(
    scene: "models.Scene", ctx: CreationContext
) -> "models.AnnotationCollection":
    """The scene's annotation collection, minting it on first use, and its layer back if removed.

    The OneToOne on ``AnnotationCollection.scene`` is what makes this race-safe: a
    concurrent first draw loses on the unique constraint, and the loser re-reads the
    winner's collection instead of forking the scene's annotations.
    """
    existing = getattr(scene, "annotation_collection", None)
    if existing is not None:
        _restore_scene_layer(scene, existing)
        return existing
    try:
        with transaction.atomic():
            return _mint_scene_collection(scene, ctx)
    except IntegrityError:
        scene.refresh_from_db()
        existing = getattr(scene, "annotation_collection", None)
        if existing is None:
            raise
        return existing


#: Who may draw: the roles of the mutations, held in the organization or, for a guest, in a
#: collaboration that holds what they draw on (``require_in_collaboration``).
ANNOTATING_ROLES = [EDITOR, ANNOTATOR]


# A shape's coordinate pins are deliberately *not* checked against the axes of the space
# it is drawn in, though the camera-pose check (`_assert_positions_are_on_the_world`) is the
# obvious precedent. The two are not the same question. A camera position is a point in the
# world, so its keys must be world axes. A pin is a slice selector over the *data* the shape
# was drawn against, and the documented example is `c` -- which a scene's world never
# carries, because a shared space holds only navigable axes (see `NAVIGABLE_TYPES`) and a
# channel is something a layer samples rather than a place. So a pin naming an axis the
# drawing space lacks is the ordinary case, and a typo is indistinguishable from it here.
def create_annotation(
    info: Info,
    input: CreateAnnotationInput,
) -> types.Annotation:
    """Draw an annotation into a collection or onto a scene, and derive its bounding box."""
    model = input.to_pydantic()

    if bool(model.collection) == bool(model.scene):
        raise ValueError(
            "Provide exactly one of `collection` or `scene`: an annotation is drawn into a collection, and a scene names the collection minted for it."
        )

    ctx = CreationContext.from_info(info)

    if model.collection:
        collection = get_in_org_unshared(
            models.AnnotationCollection, info, id=model.collection
        )
        require_in_collaboration(collection, any_role_of=ANNOTATING_ROLES, info=info)
    else:
        scene = get_in_org_unshared(models.Scene, info, id=model.scene)
        require_in_collaboration(scene, any_role_of=ANNOTATING_ROLES, info=info)
        # A collection minted here comes into the scene's collaborations with the annotation layer
        # it is drawn through (the scene's `depends`, refreshed when a layer is saved).
        collection = _find_or_mint_scene_collection(scene, ctx)

    system = collection.coordinate_system_or_none
    if system is None:
        raise ValueError(
            f"Annotation collection {collection.pk} has no coordinate system to draw in."
        )

    origin = annotation_lineage.origin_of(model.derived_from, model.judged_from)
    assert_app_may_judge(info, origin.origin)
    sources = annotation_lineage.resolve_sources(
        info,
        child_kind=model.kind.value,
        entries=origin.entries,
        position=origin.position,
        judged=origin.origin == enums.OriginChoices.JUDGED.value,
    )
    vectors = model.vectors or []

    # Pushed through every corner of the box, not just the two extremes: an
    # affine-transformed AABB is not an AABB, and min/max alone is strictly too
    # small under any rotation or shear. Intrinsic, not world -- see Annotation.
    intrinsic_bbox = graph_logic.compute_intrinsic_bbox(system, vectors)

    with transaction.atomic():
        (index,) = annotation_index.allocate(collection, [model.index])
        annotation = models.Annotation.objects.create(
            collection=collection,
            index=index,
            name=model.name or f"Annotation in {collection.name}",
            description=model.description,
            kind=model.kind.value,
            vectors=vectors,
            # Stored keyed by coordinate name -- the same shape as
            # CoordinateAnchor.coordinates, and GIN-queryable. The API keeps the
            # typed list shape.
            coordinates={
                coordinate.name: coordinate.value
                for coordinate in (model.coordinates or [])
            },
            intrinsic_bbox=intrinsic_bbox,
            # The same box again as a Postgres cube: the GiST-indexed search copy.
            bbox_cube=intrinsic_bbox,
            created_with_transforms=graph_logic.transform_version(system),
            stroke_color=model.stroke_color
            if model.stroke_color is not None
            else [255, 255, 255, 255],
            fill_color=model.fill_color,
            stroke_width=model.stroke_width if model.stroke_width is not None else 1.0,
            filled=model.filled if model.filled is not None else False,
            origin=origin.origin,
            creator=ctx.user,
            **ctx.provenance_kwargs(),
        )
        annotation_lineage.write_links(
            annotation_lineage.build_links(annotation, sources, ctx)
        )
    return annotation


class UpdateAnnotationInputModel(_ShapeInputModel):
    id: str
    name: str | None = None
    description: str | None = None
    coordinates: list[CoordinateInputModel] | None = None
    stroke_width: float | None = None
    filled: bool | None = None
    judged_on: list[str] | None = None
    judged_from: list[annotation_lineage.AnnotationSourceInputModel] | None = None


@prose_errors
@kante.pydantic_input(
    UpdateAnnotationInputModel,
    description="Input for editing an annotation. Only the supplied fields change; new vectors re-derive the bounding box against the current transform chain",
)
class UpdateAnnotationInput:
    """Input for editing an annotation."""

    id: strawberry.ID = strawberry.field(description="The ID of the annotation to edit")
    name: str | None = strawberry.field(
        default=None, description="A new name for the annotation"
    )
    description: str | None = strawberry.field(
        default=None, description="A new description for the annotation"
    )
    kind: enums.AnnotationKind | None = strawberry.field(
        default=None, description="A new kind, changing how the vectors are interpreted"
    )
    vectors: list[scalars.ThreeDVector] | None = strawberry.field(
        default=None,
        description="Replacement vertices, in the collection's own coordinates. The bounding box is re-derived",
    )
    coordinates: list[CoordinateInput] | None = strawberry.field(
        default=None,
        description="Replacement coordinate pins. The whole set is replaced, not merged",
    )
    stroke_color: list[int] | None = strawberry.field(
        default=None,
        description="A new stroke (outline) color, as RGBA: four components, each 0..255",
    )
    fill_color: list[int] | None = strawberry.field(
        default=None,
        description="A new fill color, as RGBA: four components, each 0..255",
    )
    stroke_width: float | None = strawberry.field(
        default=None, description="A new stroke width, in the drawing space's units"
    )
    filled: bool | None = strawberry.field(
        default=None, description="Whether the geometry is filled with fill_color"
    )
    judged_on: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="(a JUDGED shape) Replaces the lenses it was judged on; its source shapes stay, the roles go. To state roles, use `judgedFrom`",
    )
    judged_from: list[AnnotationSourceInput] | None = strawberry.field(
        default=None,
        description="(a JUDGED shape) As `judgedOn`, with each lens' role. Lenses only. Exclusive with `judgedOn`",
    )


def update_annotation(info: Info, input: UpdateAnnotationInput) -> types.Annotation:
    """Edit an annotation: the CRUD half of being human-drawn."""
    model = input.to_pydantic()

    annotation = get_for_org(models.Annotation, info, id=model.id)

    if model.name is not None:
        annotation.name = model.name
    if model.description is not None:
        annotation.description = model.description
    if model.kind is not None:
        annotation.kind = model.kind.value
    if model.coordinates is not None:
        annotation.coordinates = {
            coordinate.name: coordinate.value for coordinate in model.coordinates
        }
    if model.stroke_color is not None:
        annotation.stroke_color = model.stroke_color
    if model.fill_color is not None:
        annotation.fill_color = model.fill_color
    if model.stroke_width is not None:
        annotation.stroke_width = model.stroke_width
    if model.filled is not None:
        annotation.filled = model.filled
    if model.judged_on is not None and model.judged_from is not None:
        raise ValueError(
            "`judgedOn` and `judgedFrom` replace the same lenses: give one"
        )
    if model.judged_on is not None:
        _replace_judged_on(
            info,
            annotation,
            [
                annotation_lineage.AnnotationSourceInputModel(lens=lens)
                for lens in model.judged_on
            ],
            "judgedOn",
        )
    if model.judged_from is not None:
        if any(entry.lens is None for entry in model.judged_from):
            raise ValueError(
                "`judgedFrom` names a shape: what a shape was made from is said when it is drawn, only its lenses are replaced"
            )
        _replace_judged_on(info, annotation, model.judged_from, "judgedFrom")
    if model.vectors is not None:
        annotation.vectors = model.vectors
        system = annotation.collection.coordinate_system_or_none
        if system is None:
            raise ValueError(
                f"Annotation collection {annotation.collection.pk} has no coordinate system to derive a bounding box in."
            )
        annotation.intrinsic_bbox = graph_logic.compute_intrinsic_bbox(
            system, model.vectors
        )
        annotation.bbox_cube = annotation.intrinsic_bbox
        annotation.created_with_transforms = graph_logic.transform_version(system)

    annotation.save()
    return annotation


def _replace_judged_on(
    info: Info,
    annotation: "models.Annotation",
    entries: list[annotation_lineage.AnnotationSourceInputModel],
    position: str,
) -> None:
    if annotation.origin != enums.OriginChoices.JUDGED.value:
        raise ValueError(
            f"Annotation {annotation.pk} was computed, so it was judged on nothing: `{position}` is for a shape a person drew"
        )
    assert_app_may_judge(info, annotation.origin)
    resolved = annotation_lineage.resolve_sources(
        info,
        child_kind=annotation.kind,
        entries=entries,
        position=position,
        judged=True,
    )
    ctx = CreationContext.from_info(info)
    with transaction.atomic():
        annotation.source_links.filter(source_lens__isnull=False).delete()
        annotation_lineage.write_links(
            annotation_lineage.build_links(annotation, resolved, ctx)
        )


class AnnotationSpecInputModel(_ShapeInputModel):
    kind: enums.AnnotationKind
    name: str | None = None
    description: str | None = None
    coordinates: list[CoordinateInputModel] | None = None
    stroke_width: float | None = None
    filled: bool | None = None
    derived_from: list[annotation_lineage.AnnotationSourceInputModel] | None = None
    judged_from: list[annotation_lineage.AnnotationSourceInputModel] | None = None
    index: int | None = None


@prose_errors
@kante.pydantic_input(
    AnnotationSpecInputModel,
    description="One shape of a bulk draw: the per-annotation subset of CreateAnnotationInput, without the collection/scene target",
)
class AnnotationSpecInput:
    """Input for one shape within a bulk annotation draw."""

    kind: enums.AnnotationKind = strawberry.field(
        description="The kind of annotation to draw, e.g. 'polygon', 'path', 'point'. This determines how the vectors are interpreted and drawn"
    )
    name: str | None = strawberry.field(
        default=None,
        description="Optional name for the annotation. Defaults to a name derived from its collection",
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the annotation"
    )
    vectors: list[scalars.ThreeDVector] = strawberry.field(
        default=None,
        description="The annotation's vertices, in the collection's own coordinates",
    )
    coordinates: list[CoordinateInput] | None = strawberry.field(
        default=None,
        description="The discrete coordinates this annotation is pinned to. A coordinate the annotation does not pin is one it spans",
    )
    stroke_color: list[int] | None = strawberry.field(
        default=None,
        description="Stroke (outline) color of the geometry, as RGBA: four components, each 0..255 (default white)",
    )
    fill_color: list[int] | None = strawberry.field(
        default=None,
        description="Fill color of the geometry, as RGBA: four components, each 0..255, or null for no fill",
    )
    stroke_width: float | None = strawberry.field(
        default=None,
        description="Stroke width, in the drawing space's units (default 1.0)",
    )
    filled: bool | None = strawberry.field(
        default=None,
        description="Whether the geometry is filled with fill_color (default false)",
    )
    derived_from: list[AnnotationSourceInput] | None = strawberry.field(
        default=None, description=_DERIVED_FROM_DESCRIPTION
    )
    judged_from: list[AnnotationSourceInput] | None = strawberry.field(
        default=None, description=_JUDGED_FROM_DESCRIPTION
    )
    index: int | None = strawberry.field(default=None, description=_INDEX_DESCRIPTION)


class CreateAnnotationsInputModel(BaseModel):
    collection: str | None = None
    scene: str | None = None
    annotations: list[AnnotationSpecInputModel]


@kante.pydantic_input(
    CreateAnnotationsInputModel,
    description="Input for drawing many annotations in one call. Provide exactly one of `collection` or `scene` (same semantics as createAnnotation); the transform chain and version resolve once for the whole batch",
)
class CreateAnnotationsInput:
    """Input for drawing many annotations into one collection or onto one scene."""

    collection: strawberry.ID | None = strawberry.field(
        default=None,
        description="The annotation collection to draw into. Exclusive with `scene`",
    )
    scene: strawberry.ID | None = strawberry.field(
        default=None,
        description="The scene to draw on; its annotation collection is reused or minted exactly as createAnnotation does. Exclusive with `collection`",
    )
    annotations: list[AnnotationSpecInput] = strawberry.field(
        description="The shapes to draw, in order"
    )


def create_annotations(
    info: Info,
    input: CreateAnnotationsInput,
) -> list[types.Annotation]:
    """Draw many annotations in one call: one collection resolve, one chain resolve, one insert.

    The per-batch work (find-or-mint the collection, resolve the transform chain,
    read the transform version) happens once; the per-shape work is pure geometry.
    History rows are written through simple_history's bulk path, which fires the
    same pre-create hook single creates do, so provenance attribution is intact.
    """
    model = input.to_pydantic()

    if bool(model.collection) == bool(model.scene):
        raise ValueError(
            "Provide exactly one of `collection` or `scene`: an annotation is drawn into a collection, and a scene names the collection minted for it."
        )

    ctx = CreationContext.from_info(info)

    if model.collection:
        collection = get_in_org_unshared(
            models.AnnotationCollection, info, id=model.collection
        )
        require_in_collaboration(collection, any_role_of=ANNOTATING_ROLES, info=info)
    else:
        scene = get_in_org_unshared(models.Scene, info, id=model.scene)
        require_in_collaboration(scene, any_role_of=ANNOTATING_ROLES, info=info)
        # A collection minted here comes into the scene's collaborations with the annotation layer
        # it is drawn through (the scene's `depends`, refreshed when a layer is saved).
        collection = _find_or_mint_scene_collection(scene, ctx)

    system = collection.coordinate_system_or_none
    if system is None:
        raise ValueError(
            f"Annotation collection {collection.pk} has no coordinate system to draw in."
        )

    chain = graph_logic.intrinsic_chain(system)
    version = graph_logic.transform_version(system)

    # Every shape's sources first, so a refused one leaves nothing drawn.
    origins = [
        annotation_lineage.origin_of(
            spec.derived_from, spec.judged_from, f"annotations[{index}]."
        )
        for index, spec in enumerate(model.annotations)
    ]
    for origin in origins:
        assert_app_may_judge(info, origin.origin)
    sources = [
        annotation_lineage.resolve_sources(
            info,
            child_kind=spec.kind.value,
            entries=origin.entries,
            position=origin.position,
            judged=origin.origin == enums.OriginChoices.JUDGED.value,
        )
        for spec, origin in zip(model.annotations, origins, strict=True)
    ]

    rows = []
    for spec, origin in zip(model.annotations, origins, strict=True):
        vectors = spec.vectors or []
        bbox = graph_logic.bbox_along_chain(chain, vectors)
        rows.append(
            models.Annotation(
                collection=collection,
                name=spec.name or f"Annotation in {collection.name}",
                description=spec.description,
                kind=spec.kind.value,
                vectors=vectors,
                coordinates={
                    coordinate.name: coordinate.value
                    for coordinate in (spec.coordinates or [])
                },
                intrinsic_bbox=bbox,
                bbox_cube=bbox,
                created_with_transforms=version,
                stroke_color=spec.stroke_color
                if spec.stroke_color is not None
                else [255, 255, 255, 255],
                fill_color=spec.fill_color,
                stroke_width=spec.stroke_width
                if spec.stroke_width is not None
                else 1.0,
                filled=spec.filled if spec.filled is not None else False,
                origin=origin.origin,
                creator=ctx.user,
                **ctx.provenance_kwargs(),
            )
        )

    with transaction.atomic():
        indices = annotation_index.allocate(
            collection, [spec.index for spec in model.annotations]
        )
        for row, index in zip(rows, indices, strict=True):
            row.index = index
        # Described before the insert (a shape's descriptors are its kind and its collection's
        # axes, both in hand), since no save sees a bulk write.
        for row in rows:
            made.stamp(row)  # no save sees a bulk write
        created = bulk_create_with_history(
            descriptors_logic.stamp(rows), models.Annotation
        )
        # After the shapes exist: a link needs its child's row. `bulk_create` hands back the
        # database's ids (Postgres returns them), so `created` carries them and lines up with
        # `sources` by position.
        annotation_lineage.write_links(
            [
                link
                for child, child_sources in zip(created, sources, strict=True)
                for link in annotation_lineage.build_links(child, child_sources, ctx)
            ]
        )
        # bulk_create fires no post_save, so the collection's subscribers are told here:
        # one message for the whole batch (see AnnotationSignal.create_many) -- and the
        # collection and its lenses, which count the shapes, are restored once.
        channels.announce_annotations(
            channels.AnnotationSignal(
                create_many=[str(annotation.pk) for annotation in created]
            ),
            collection.pk,
        )
        descriptors_logic.restore_annotation_counts([collection.pk])
        return created


class DeleteAnnotationInputModel(BaseModel):
    id: str
    cascade: bool = Field(default=False, description=deletion_logic.CASCADE_DESCRIPTION)


@kante.pydantic_input(
    DeleteAnnotationInputModel, description="Input for deleting an annotation by ID"
)
class DeleteAnnotationInput:
    """Input for deleting an annotation by ID."""

    id: strawberry.ID = strawberry.field(
        description="The ID of the annotation to delete"
    )
    cascade: bool = strawberry.field(
        default=False, description=deletion_logic.CASCADE_DESCRIPTION
    )


delete_annotation = make_delete(
    models.Annotation,
    DeleteAnnotationInput,
    owner=self_owner,
    lineage_kind="annotation",
)
