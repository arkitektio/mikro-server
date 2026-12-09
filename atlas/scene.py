"""An entity in its atlas (RFC-14): the atlas's volumes, its tree's data placed in the frame,
and the regions that data claims lit on the annotation. Built, never stored, unless saved."""

import dataclasses

from django.db import transaction

from atlas import enums, logic, models
from core import enums as core_enums
from core import models as core_models
from core.creation import CreationContext
from core.inputs.coords import ScenePolicyInputModel
from core.logic import scene as scene_logic
from core.logic.layer_preview import is_previewing
from core.render.layer import label as label_models
from entity import logic as entity_logic
from entity import models as entity_models

#: Claimed regions are drawn in this; the rest of the annotation stays, hashed.
SELECTION_COLOR = [255, 196, 0, 255]


@dataclasses.dataclass
class AtlasData:
    dataset: core_models.ArrayDataset
    structures: list[models.AtlasStructure]
    placed: bool


@dataclasses.dataclass
class EntityAtlasView:
    atlas: models.Atlas
    scene: core_models.Scene
    data: list[AtlasData]


def _finest(volumes: list[models.AtlasVolume]) -> models.AtlasVolume | None:
    return min(
        volumes, key=lambda v: (v.resolution is None, v.resolution or 0), default=None
    )


def _layers(
    source: core_models.CoordinateSystem,
    scene: core_models.Scene,
    ctx: CreationContext,
    kind: core_enums.BootstrapLayerKind | None,
    order: int,
) -> list[core_models.Layer]:
    policy = ScenePolicyInputModel(
        kind=kind, skip_unplaceable=True, transform_tables=False
    )
    return scene_logic.materialize_source(source, scene, ctx, policy, order=order)


def lit_indices(claimed: set[int]) -> list[int]:
    """The annotation values of the claimed structures and all below them: voxels hold leaves."""
    return sorted(
        models.AtlasStructure.objects.filter(
            pk__in=logic.structure_tree(claimed, down=True)
        ).values_list("index", flat=True)
    )


def resolve_atlas(entity: entity_models.Entity, atlas_id: str | None) -> models.Atlas:
    if atlas_id is not None:
        return models.Atlas.objects.get(
            pk=atlas_id, organization_id=entity.organization_id
        )
    found = logic.atlases_for_entities(entity.organization_id, [entity.pk])
    if not found:
        raise ValueError(
            f"No atlas maps the species of {entity.name} or what it is part of: set an atlas's species"
        )
    return found[0]


def entity_atlas_view(
    entity: entity_models.Entity, atlas: models.Atlas, ctx: CreationContext
) -> EntityAtlasView:
    """The scene, and per dataset of the entity's tree what it claims and whether it is placed."""
    family = entity_logic.descendant_ids([entity.pk])
    datasets = list(
        core_models.ArrayDataset.objects.filter(
            pk__in=entity_models.InstanceMention.objects.filter(
                verb="MEASURES", entity_id__in=family, anchor__dataset__isnull=False
            ).values("anchor__dataset_id")
        ).order_by("pk")
    )
    volumes = list(atlas.volumes.select_related("dataset__coordinate_system"))
    own = {v.dataset_id for v in volumes}
    datasets = [d for d in datasets if d.pk not in own]
    placed_edges = {
        edge.input_id: edge
        for edge in core_models.Transformation.objects.filter(
            output_id=atlas.frame_id,
            input_id__in=[d.coordinate_system_id for d in datasets],
        ).select_related("input")
    }
    data = [
        AtlasData(
            dataset=d,
            structures=logic.claimed_structures(
                [] if d.coordinate_system_id is None else [d.coordinate_system_id],
                atlas,
            ),
            placed=d.coordinate_system_id in placed_edges,
        )
        for d in datasets
    ]

    lit = lit_indices({s.pk for row in data for s in row.structures})

    annotation = _finest([v for v in volumes if v.role == enums.VolumeRole.ANNOTATION])
    templates = [v for v in volumes if v.role == enums.VolumeRole.TEMPLATE]
    template = next(
        (v for v in templates if annotation and v.resolution == annotation.resolution),
        _finest(templates),
    )

    with transaction.atomic():
        scene = scene_logic.create_scene(
            name=f"{entity.name} in {atlas}", world=atlas.frame, ctx=ctx
        )
        order = 0
        if template is not None:
            # Planar, so it slices with the labels drawn over it.
            order += len(
                _layers(
                    template.dataset.coordinate_system,
                    scene,
                    ctx,
                    core_enums.BootstrapLayerKind.INTENSITY,
                    order,
                )
            )
        if annotation is not None:
            labels = _layers(
                annotation.dataset.coordinate_system,
                scene,
                ctx,
                core_enums.BootstrapLayerKind.LABEL,
                order,
            )
            for layer in labels:
                render = label_models.LabelRenderModel(**(layer.label_render or {}))
                layer.label_render = render.model_copy(
                    update={
                        "selected": lit,
                        "selection_color": SELECTION_COLOR,
                        "show_unselected": True,
                        "opacity": 0.5,
                    }
                ).model_dump(mode="json")
                if not is_previewing():
                    layer.save(update_fields=["label_render"])
            order += len(labels)
        for edge in placed_edges.values():
            order += len(_layers(edge.input, scene, ctx, None, order))
    return EntityAtlasView(atlas=atlas, scene=scene, data=data)
