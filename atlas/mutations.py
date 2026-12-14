from typing import cast

import strawberry
from django.db import transaction
from django.db.models import ProtectedError
from kante.types import Info

from atlas import enums, logic, models, scene, types
from core import descriptors
from core import models as core_models
from core import types as core_types
from core.creation import CreationContext
from core.logic.layer_preview import attach_layers, previewing
from core.mutations._generic import assert_app_may_delete
from core.scoping import get_for_org
from entity.models import Entity, EntityKind


@strawberry.input(
    description="An atlas over a shared frame; its structures are the rows of its structure table. With a `reference`, returns the atlas already holding it"
)
class CreateAtlasInput:
    name: str
    frame: strawberry.ID = strawberry.field(
        description="The shared coordinate system its volumes are registered into"
    )
    structure_table: strawberry.ID | None = strawberry.field(
        default=None,
        description="A table dataset whose one coordinate is an INDEX column: the structure index. A PARENT column makes it a tree. None: a template (MNI152), no structures",
    )
    version: str | None = None
    description: str | None = None
    source: str | None = None
    reference: str | None = None
    species: strawberry.ID | None = strawberry.field(
        default=None,
        description="The kind of specimen it maps (Mouse); an entity finds its atlas up its part_of chain",
    )
    key: str | None = strawberry.field(
        default=None,
        description="Which atlas it is, the same in every deployment (`allen_mouse`): `@mikro/atlas`. Default: the name a URI reference carries (`brainglobe:allen_mouse/v1.2`: `allen_mouse`)",
    )


def create_atlas(info: Info, input: CreateAtlasInput) -> types.Atlas:
    return cast(
        types.Atlas,
        logic.create_atlas(
            info,
            name=input.name,
            frame=input.frame,
            structure_table=input.structure_table,
            version=input.version,
            description=input.description,
            source=input.source,
            reference=input.reference,
            species=input.species,
            key=input.key,
        ),
    )


@strawberry.input(
    description="Rename or redescribe an atlas, or say which species it maps"
)
class UpdateAtlasInput:
    id: strawberry.ID
    name: str | None = None
    key: str | None = strawberry.field(
        default=None, description="Which atlas it is, the same in every deployment"
    )
    version: str | None = None
    description: str | None = None
    source: str | None = None
    species: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="The kind of specimen it maps; null clears it",
    )


def update_atlas(info: Info, input: UpdateAtlasInput) -> types.Atlas:
    atlas = get_for_org(models.Atlas, info, pk=input.id)
    for name in ("name", "key", "version", "description", "source"):
        value = getattr(input, name)
        if value is not None:
            setattr(atlas, name, value)
    if input.species is not strawberry.UNSET:
        atlas.species = (
            get_for_org(EntityKind, info, pk=input.species) if input.species else None
        )
    atlas.save()
    return cast(types.Atlas, atlas)


@strawberry.input(
    description="Add a dataset to an atlas. An ANNOTATION volume must already key the structure table"
)
class AddAtlasVolumeInput:
    atlas: strawberry.ID
    dataset: strawberry.ID
    role: enums.VolumeRole
    resolution: float | None = strawberry.field(
        default=None, description="Voxel size in the frame's length unit"
    )


def add_atlas_volume(info: Info, input: AddAtlasVolumeInput) -> types.AtlasVolume:
    return cast(
        types.AtlasVolume,
        logic.add_volume(
            info,
            atlas=input.atlas,
            dataset=input.dataset,
            role=input.role.value,
            resolution=input.resolution,
        ),
    )


@strawberry.input(description="Remove a volume from its atlas; the dataset stays")
class RemoveAtlasVolumeInput:
    id: strawberry.ID


def remove_atlas_volume(info: Info, input: RemoveAtlasVolumeInput) -> strawberry.ID:
    volume = get_for_org(models.AtlasVolume, info, pk=input.id)
    assert_app_may_delete(info, volume.atlas)
    volume.delete()
    descriptors.restore(volume.atlas)  # its resolutions
    return input.id


@strawberry.input(
    description="Delete an atlas. Its frame, structure table and datasets stay"
)
class DeleteAtlasInput:
    id: strawberry.ID


def delete_atlas(info: Info, input: DeleteAtlasInput) -> strawberry.ID:
    atlas = get_for_org(models.Atlas, info, pk=input.id)
    assert_app_may_delete(info, atlas)
    try:
        with transaction.atomic():
            atlas.delete()
    except ProtectedError as error:
        names = sorted({type(o).__name__ for o in error.protected_objects})
        raise ValueError(f"'{atlas}' is still used by {', '.join(names)}") from error
    return input.id


@strawberry.input(
    description="State that a dataset lies within a structure, before any pixel alignment. Re-claiming replaces the dataset's claim in that atlas"
)
class ClaimAtlasStructureInput:
    dataset: strawberry.ID
    atlas: strawberry.ID
    index: int = strawberry.field(
        description="The structure: a row of the atlas's structure table"
    )
    name: str | None = strawberry.field(
        default=None,
        description="What to call the claim edge (the acronym); default the index",
    )


def claim_atlas_structure(
    info: Info, input: ClaimAtlasStructureInput
) -> core_types.Transformation:
    return cast(
        core_types.Transformation,
        logic.claim_structure(
            info,
            dataset=input.dataset,
            atlas=input.atlas,
            index=input.index,
            name=input.name,
        ),
    )


def suggested_atlases(
    info: Info,
    dataset: strawberry.ID | None = None,
    entity: strawberry.ID | None = None,
) -> list[types.Atlas]:
    """Atlases of the species of what a dataset measures (or of an entity), up the part_of chain; the one its subject's other data is registered in first."""
    if dataset is not None:
        found = logic.atlases_for_dataset(
            get_for_org(core_models.ArrayDataset, info, pk=dataset)
        )
    elif entity is not None:
        kept = get_for_org(Entity, info, pk=entity)
        found = logic.atlases_for_entities(kept.organization_id, [kept.pk])
    else:
        raise ValueError("Give a dataset or an entity")
    return cast(list[types.Atlas], found)


def preview_entity_atlas(
    info: Info, entity: strawberry.ID, atlas: strawberry.ID | None = None
) -> types.EntityAtlasView:
    """An entity in its atlas, unsaved: the atlas (given, else its species' first), the scene, and what its datasets claim."""
    kept = get_for_org(Entity, info, pk=entity)
    chosen = scene.resolve_atlas(kept, atlas)
    with previewing() as preview:
        view = scene.entity_atlas_view(kept, chosen, CreationContext.from_info(info))
    attach_layers(view.scene, preview.layers)
    descriptors.stamp([view.scene])
    return cast(types.EntityAtlasView, view)


@strawberry.input(description="Save an entity's atlas view as a scene")
class CreateEntityAtlasSceneInput:
    entity: strawberry.ID
    atlas: strawberry.ID | None = strawberry.field(
        default=None, description="Default: the first atlas of its species"
    )


def create_entity_atlas_scene(
    info: Info, input: CreateEntityAtlasSceneInput
) -> core_types.Scene:
    kept = get_for_org(Entity, info, pk=input.entity)
    chosen = scene.resolve_atlas(kept, input.atlas)
    view = scene.entity_atlas_view(kept, chosen, CreationContext.from_info(info))
    return cast(core_types.Scene, view.scene)
