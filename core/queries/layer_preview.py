"""``previewLayer`` and ``previewScene``: what a create mutation would make, made and not written.

A viewer stages a layer for a moment -- a crop it has not decided to keep, a result it is
still tuning -- and draws it from exactly what a saved layer would carry. The input is one
of the create mutations' own inputs, so keeping the layer is that same input sent to the
create; there is no preview recipe to drift from the real one. See
:mod:`core.logic.layer_preview` for how the row is built without being saved.

``previewScene`` is the same promise one level up: the scene
``createSceneFromCoordinateSystem`` would make over a coordinate system, with the layers its
policy would materialize, each placed into that system. It is how a space that is in no
scene yet is drawn -- the side of a registration that is still being moved.
"""

from typing import cast

import strawberry
from kante.types import Info

from core import descriptors, models, types
from core.creation import CreationContext
from core.logic import scene as scene_logic
from core.logic import scene_graph
from core.logic.layer_preview import attach_layers, previewing
from core.mutations.layer import (
    CreateIntensityLayerInput,
    CreateLabelLayerInput,
    CreateLayerInput,
    CreatePhasorLayerInput,
    CreateRgbLayerInput,
    CreateVolumeLayerInput,
    create_intensity_layer,
    create_label_layer,
    create_layer,
    create_phasor_layer,
    create_rgb_layer,
    create_volume_layer,
)
from core.mutations.mesh_layer import CreateMeshLayerInput, create_mesh_layer
from core.mutations.scene import CreateSceneFromCoordinateSystemInput
from core.mutations.vector_layer import CreateVectorLayerInput, create_vector_layer
from core.scoping import get_for_org

__all__ = ["PreviewLayerInput", "preview_layer", "preview_scene"]


@strawberry.input(
    one_of=True,
    description=(
        "Which layer to preview, as the input of the create mutation that would make it: exactly one member. Keeping the preview is that same input sent to "
        "that mutation (`intensity` to `createIntensityLayer`, `mesh` to `createMeshLayer`, ...), which makes the identical layer"
    ),
)
class PreviewLayerInput:
    image: CreateLayerInput | None = strawberry.UNSET
    intensity: CreateIntensityLayerInput | None = strawberry.UNSET
    volume: CreateVolumeLayerInput | None = strawberry.UNSET
    rgb: CreateRgbLayerInput | None = strawberry.UNSET
    label: CreateLabelLayerInput | None = strawberry.UNSET
    phasor: CreatePhasorLayerInput | None = strawberry.UNSET
    vector: CreateVectorLayerInput | None = strawberry.UNSET
    mesh: CreateMeshLayerInput | None = strawberry.UNSET


_CREATES = {
    "image": create_layer,
    "intensity": create_intensity_layer,
    "volume": create_volume_layer,
    "rgb": create_rgb_layer,
    "label": create_label_layer,
    "phasor": create_phasor_layer,
    "vector": create_vector_layer,
    "mesh": create_mesh_layer,
}


def preview_layer(info: Info, input: PreviewLayerInput) -> types.Layer:
    """Run the create the input names in preview mode, and answer with the unsaved row."""
    chosen = [
        (name, value)
        for name, value in vars(input).items()
        if value not in (None, strawberry.UNSET)
    ]
    if len(chosen) != 1:
        raise ValueError(
            f"Name exactly one layer to preview; got {len(chosen)}: {', '.join(name for name, _ in chosen) or 'none'}."
        )
    name, value = chosen[0]
    with previewing():
        layer = _CREATES[name](info, value)
    # Its source space must be in the universe its placement is searched over.
    scene_graph.admit_previews(info, layer.scene, [layer])
    return layer


def preview_scene(
    info: Info, input: CreateSceneFromCoordinateSystemInput
) -> types.Scene:
    """Run the scene bootstrap in preview mode, and answer with the unsaved scene and its unsaved layers.

    The bootstrap is `createSceneFromCoordinateSystem`'s own, so the layers, their order and
    their render columns are the ones the create would write, and it refuses for the create's
    reasons. `defaultFor` is a write about lenses, not a part of the scene, and is left for
    the create. The lenses the channels are drawn through are found or made: see
    :mod:`core.logic.layer_preview`.
    """
    model = input.to_pydantic()
    system = get_for_org(models.CoordinateSystem, info, id=model.coordinate_system)
    ctx = CreationContext.from_info(info)

    with previewing() as preview:
        scene = scene_logic.bootstrap_scene_from_system(
            system, model.policy, ctx, name=model.name
        )
    attach_layers(scene, preview.layers)
    # No save described them, so they are described here, as a bulk write would be.
    descriptors.stamp([scene])
    return cast(types.Scene, scene)
