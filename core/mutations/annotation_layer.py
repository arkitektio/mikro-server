from typing import cast

import kante
import strawberry
from kante.types import Info
from pydantic import BaseModel

from core import enums, models, types
from core.input_unions import prose_errors
from core.inputs.validators import Alpha
from core.logic import attribute_plans as attribute_plans_logic
from core.logic import graph as graph_logic
from core.logic.organization import organization_row
from core.mutations import layer as layer_mutations
from core.mutations._sources import lens_of_kind
from core.render import color_by as color_by_models
from core.render.layer import inputs as layer_inputs
from core.scoping import get_for_org


class CreateAnnotationLayerInputModel(BaseModel):
    scene: str
    lens: str
    blending: enums.Blending | None = None
    opacity: Alpha | None = None
    visible: bool | None = None
    order: int | None = None
    color_bys: list[layer_inputs.LabelColorByInputModel] | None = None
    active_color_by: int | None = None


@prose_errors
@kante.pydantic_input(
    CreateAnnotationLayerInputModel,
    description="Create a layer that renders an annotation collection's drawn shapes in a scene. The collection's own coordinate system is the layer's space, so it must already have a path to the scene's world",
)
class CreateAnnotationLayerInput:
    scene: strawberry.ID = strawberry.field(
        description="The ID of the scene to place the layer in"
    )
    lens: strawberry.ID = strawberry.field(
        description="The annotation lens to draw through: which shapes, in the collection's own space. A collection's whole lens is its `fullLens`"
    )
    blending: enums.Blending | None = strawberry.field(
        default=None,
        description="Layer-level blend mode (default 'normal', i.e. alpha-over)",
    )
    opacity: float | None = strawberry.field(
        default=None,
        description="Layer alpha for alpha-over compositing, from 0 (transparent) to 1 (opaque). Default 1.0",
    )
    visible: bool | None = strawberry.field(
        default=None,
        description="Whether the layer participates in compositing (default true)",
    )
    order: int | None = strawberry.field(
        default=None,
        description="Explicit z-index for back-to-front compositing. Defaults to one above the scene's topmost layer",
    )
    color_bys: list[layer_inputs.LabelColorByInput] | None = strawberry.field(
        default=None,
        description="The colourings this layer offers: columns of tables keyed by this collection (`identifiedBy: {kind: ANNOTATION_COLLECTION}`), or slices of matrices it indexes. Only keys standing on the collection's own space count: a table keyed by a mask of the image the shapes were drawn on is reachable but not by a shape's index",
    )
    active_color_by: int | None = strawberry.field(
        default=None,
        description="Which entry of `colorBys` is drawn, as an index into it. Null draws each shape in its own stroke and fill",
    )


def build_annotation_color_bys(
    info: Info,
    system: "models.CoordinateSystem",
    color_bys: "list[layer_inputs.LabelColorByInputModel] | None",
) -> list[dict] | None:
    """The picker over the tables this collection keys; None when the caller named none.

    Depth zero, as for a network: a walk crossing the collection's derivation would offer
    tables keyed by the source image's masks, which a shape's index cannot look up.
    """
    if color_bys is None:
        return None
    organization = organization_row(info.context.request.organization)
    return layer_mutations.build_color_bys(
        info,
        system,
        color_bys,
        source="this annotation collection",
        entry_model=color_by_models.LabelColorByModel,
        reachable=attribute_plans_logic.field_reachable_tables(
            system, organization, max_depth=0
        ),
        reachable_sparse=attribute_plans_logic.field_reachable_sparse_datasets(
            system, organization, max_depth=0
        ),
    )


def create_annotation_layer(
    info: Info, input: CreateAnnotationLayerInput
) -> types.AnnotationLayer:
    """Place an existing annotation collection in a scene it is already placeable in.

    The explicit path: a scene-minted collection got its layer for free, and this is how
    that same collection is rendered in a *second* scene -- after its system has been
    registered into that scene's world with ``createTransformation``. Per-shape styling
    lives on the annotations; the layer adds compositing and, over keyed tables, colourings.
    """
    model = input.to_pydantic()

    scene = get_for_org(models.Scene, info, id=model.scene)
    lens = lens_of_kind(info, kind=models.AnnotationLens, lens=model.lens)
    collection = lens.annotation_collection

    system = collection.coordinate_system_or_none
    graph_logic.assert_placeable_in(
        scene.world, system, destination=f"the world of scene '{scene.name}'"
    )

    color_bys = build_annotation_color_bys(info, system, model.color_bys) or []
    layer_mutations.assert_active_color_by(
        color_bys, model.active_color_by, fallback="draw each shape in its own colours"
    )

    layer = models.Layer.objects.create(
        annotation_color_bys=color_bys,
        active_color_by=model.active_color_by,
        kind=enums.LayerKind.ANNOTATION,
        scene=scene,
        lens=lens,
        blending=model.blending or enums.Blending.NORMAL,
        opacity=model.opacity if model.opacity is not None else 1.0,
        visible=model.visible if model.visible is not None else True,
        order=models.Layer.order_or_top(scene, model.order),
    )
    return cast(types.AnnotationLayer, layer)


class UpdateAnnotationLayerInputModel(BaseModel):
    id: str
    color_bys: list[layer_inputs.LabelColorByInputModel] | None = None
    active_color_by: int | None = None
    blending: enums.Blending | None = None
    opacity: Alpha | None = None
    visible: bool | None = None
    order: int | None = None


@prose_errors
@strawberry.input(
    description="Retune how an annotation layer is drawn. A patch: an omitted field keeps its value, an explicit `null` on `activeColorBy` draws no colouring",
)
class UpdateAnnotationLayerInput:
    """Plain `@strawberry.input`, so `activeColorBy` can tell omitted from null (see `UpdateMeshLayerInput`)."""

    id: strawberry.ID = strawberry.field(
        description="The ID of the annotation layer to update"
    )
    color_bys: list[layer_inputs.LabelColorByInput] | None = strawberry.field(
        default=None,
        description="Replaces the published picker wholesale. Pass `[]` to remove every colouring",
    )
    active_color_by: int | None = strawberry.field(
        default=strawberry.UNSET,
        description="Which entry of `colorBys` is drawn. `null` draws none; omit to leave the choice alone. A new, shorter `colorBys` that loses the active entry draws none",
    )
    blending: enums.Blending | None = strawberry.field(
        default=None, description="Layer-level blend mode"
    )
    opacity: float | None = strawberry.field(
        default=None, description="Layer alpha, from 0 (transparent) to 1 (opaque)"
    )
    visible: bool | None = strawberry.field(
        default=None, description="Whether the layer participates in compositing"
    )
    order: int | None = strawberry.field(
        default=None, description="Explicit z-index for back-to-front compositing"
    )

    def to_pydantic(self) -> UpdateAnnotationLayerInputModel:
        """Drop what the caller did not name, so `model_fields_set` records what it did."""
        data = {
            name: getattr(self, name)
            for name in (
                "id",
                "color_bys",
                "active_color_by",
                "blending",
                "opacity",
                "visible",
                "order",
            )
            if getattr(self, name) is not strawberry.UNSET
        }
        if data.get("color_bys"):
            data["color_bys"] = [entry.to_pydantic() for entry in data["color_bys"]]
        return UpdateAnnotationLayerInputModel(**data)


def update_annotation_layer(
    info: Info, input: UpdateAnnotationLayerInput
) -> types.AnnotationLayer:
    """Patch an annotation layer's picker and compositing, leaving what is not named alone."""
    model = input.to_pydantic()
    layer = get_for_org(models.Layer, info, id=model.id)
    if layer.kind != enums.LayerKind.ANNOTATION.value:
        raise ValueError(
            f"Layer {layer.pk} is a {layer.kind} layer, not an annotation layer: use its own update mutation."
        )

    named = model.model_fields_set
    system = layer.lens.annotation_collection.coordinate_system_or_none
    color_bys = build_annotation_color_bys(info, system, model.color_bys)
    if color_bys is not None:
        layer.annotation_color_bys = color_bys
        if (
            "active_color_by" not in named
            and layer.active_color_by is not None
            and layer.active_color_by >= len(color_bys)
        ):
            layer.active_color_by = None
    if "active_color_by" in named:
        if model.active_color_by is not None:
            layer_mutations.assert_active_color_by(
                layer.annotation_color_bys or [],
                model.active_color_by,
                fallback="draw each shape in its own colours",
            )
        layer.active_color_by = model.active_color_by

    if model.blending is not None:
        layer.blending = enums.BlendingChoices(model.blending.value)
    if model.opacity is not None:
        layer.opacity = model.opacity
    if model.visible is not None:
        layer.visible = model.visible
    if model.order is not None:
        layer.order = model.order
    layer.save()
    return cast(types.AnnotationLayer, layer)
