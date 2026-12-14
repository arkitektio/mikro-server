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
from core.types._shared import DESCRIPTORS_DESCRIPTION, OrgScoped, resolve_descriptors
from core.types.auth import Client, Task, User
from entity.types import EntityKind


@kante.django_type(
    models.AtlasStructure,
    filters=filters.AtlasStructureFilter,
    pagination=True,
    description="One structure of an atlas: an index of its annotation volumes, a node of its tree",
)
class AtlasStructure(OrgScoped):
    id: auto
    index: int
    acronym: str
    name: str
    color: str | None
    atlas: "Atlas"
    parent: "AtlasStructure | None" = kante.django_field(
        description="The structure this is part of"
    )
    children: list["AtlasStructure"] = kante.django_field(
        description="The structures directly part of this one"
    )

    @kante.django_field(
        description="Datasets claimed within it; `below` counts claims on its descendants, `coarser` claims on its ancestors"
    )
    def claimed_datasets(
        self, info: Info, below: bool = True, coarser: bool = False
    ) -> list[core_types.ArrayDataset]:
        ids = logic.claimed_dataset_ids(
            cast(models.AtlasStructure, self), below=below, coarser=coarser
        )
        return cast(
            list[core_types.ArrayDataset],
            list(core_models.ArrayDataset.objects.filter(pk__in=ids)),
        )

    @kante.django_field(description="Its ancestors, nearest first")
    def ancestors(self, info: Info) -> list["AtlasStructure"]:
        chain, current = [], self.parent
        while current is not None and len(chain) < logic.MAX_TREE_DEPTH:
            chain.append(current)
            current = current.parent
        return chain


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
    description="An atlas: a shared frame, the volumes registered into it, and the structures its annotation volumes index",
)
class Atlas(OrgScoped):
    id: auto
    name: str
    version: str | None
    description: str | None
    source: str | None
    reference: str | None
    created_at: datetime.datetime
    frame: core_types.CoordinateSystem = kante.django_field(
        description="The shared space samples align to"
    )
    structure_table: core_types.TableDataset | None = kante.django_field(
        description="One row per structure; its INDEX axis is the structure space"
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

    @kante.django_field(description="Its structures; `roots` for the top of the tree")
    def structures(
        self, info: Info, roots: bool = False, search: str | None = None
    ) -> list[AtlasStructure]:
        queryset = self.structures.all()
        if roots:
            queryset = queryset.filter(parent__isnull=True)
        if search:
            queryset = queryset.filter(acronym__icontains=search) | queryset.filter(
                name__icontains=search
            )
        return list(queryset)


@strawberry.type(description="A dataset of an entity's tree, as an atlas sees it")
class EntityAtlasData:
    dataset: core_types.ArrayDataset
    structures: list[AtlasStructure] = strawberry.field(
        description="The regions it claims in this atlas (lit in the scene, with everything below them)"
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
