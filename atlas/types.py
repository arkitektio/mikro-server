import datetime
from typing import cast

import kante
import strawberry
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON

from atlas import enums, filters, logic, models
from core import models as core_models
from core import types as core_types
from core.scoping import get_for_org
from core.types._shared import DESCRIPTORS_DESCRIPTION, OrgScoped, resolve_descriptors
from core.types.auth import Client, Task, User
from entity.types import EntityKind


@kante.django_type(
    models.AtlasVolume,
    description="A dataset of an atlas: a template, or an annotation volume keying its structure table",
)
class AtlasVolume(OrgScoped):
    id: auto
    role: enums.VolumeRole
    resolution: float | None
    atlas: "Atlas"
    dataset: core_types.ArrayDataset


@kante.django_type(
    models.Atlas,
    filters=filters.AtlasFilter,
    pagination=True,
    description="An atlas: a shared frame, the volumes registered into it, and the structure table its annotation volumes key",
)
class Atlas(OrgScoped):
    id: auto
    name: str
    key: str | None = kante.django_field(
        description="Which atlas it is, the same in every deployment (`allen_mouse`): `@mikro/atlas`"
    )
    version: str | None
    description: str | None
    source: str | None
    reference: str | None
    created_at: datetime.datetime
    frame: core_types.CoordinateSystem = kante.django_field(
        description="The shared space samples align to"
    )
    structure_table: core_types.TableDataset | None = kante.django_field(
        description="One row per structure; its INDEX axis is the structure space, its PARENT column the tree"
    )
    volumes: list[AtlasVolume]
    species: EntityKind | None = kante.django_field(
        description="The kind of specimen it maps (Mouse)"
    )
    creator: User | None
    creator_client: Client | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Datasets claimed within any of these structure indices. For one structure or below, pass its subtree"
    )
    def claimed_datasets(
        self, info: Info, indices: list[int]
    ) -> list[core_types.ArrayDataset]:
        ids = logic.claimed_dataset_ids(cast(models.Atlas, self), indices)
        return cast(
            list[core_types.ArrayDataset],
            list(core_models.ArrayDataset.objects.filter(pk__in=ids)),
        )

    @kante.django_field(description="The structure indices a dataset is claimed within")
    def claims(self, info: Info, dataset: strawberry.ID) -> list[int]:
        data = get_for_org(core_models.ArrayDataset, info, pk=dataset)
        if data.coordinate_system_id is None:
            return []
        return logic.claimed_indices(
            [data.coordinate_system_id], cast(models.Atlas, self)
        )


@strawberry.type(description="A dataset of an entity's tree, as an atlas sees it")
class EntityAtlasData:
    dataset: core_types.ArrayDataset
    indices: list[int] = strawberry.field(
        description="The structure indices it claims in this atlas (lit in the scene, with everything below them)"
    )
    placed: bool = strawberry.field(
        description="It has an edge into the atlas frame, so it is drawn in place; else only its regions are lit"
    )


@strawberry.type(
    description="An entity in its atlas: the scene, and what each of its datasets says there"
)
class EntityAtlasView:
    atlas: Atlas
    scene: core_types.Scene = strawberry.field(
        description="Unsaved: the template, the annotation with claimed regions lit, and placed data"
    )
    data: list[EntityAtlasData]
