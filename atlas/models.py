"""Atlases (RFC-14): a frame, the volumes registered into it, and its structure tree.

Points into core; core never imports this app. The atlas owns no space: its frame is a shared
coordinate system and its structure space is its structure table's.
"""

from typing import TYPE_CHECKING

from arkitekt_service.service.described import Described
from authentikate.models import Organization
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q
from django_choices_field import TextChoicesField

from atlas import enums
from core.made import Made

if TYPE_CHECKING:
    from django.db.models.fields.related_descriptors import RelatedManager


class Atlas(Described, Made):
    """One atlas version: a frame, its volumes, and the structures its annotation indexes."""

    if TYPE_CHECKING:
        volumes: "RelatedManager[AtlasVolume]"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    name = models.CharField(max_length=1000)
    version = models.CharField(max_length=200, null=True, blank=True)
    description = models.TextField(null=True, blank=True)
    source = models.TextField(
        null=True, blank=True, help_text="Where it comes from: a URL or a citation"
    )
    frame = models.ForeignKey(
        "core.CoordinateSystem",
        on_delete=models.PROTECT,
        related_name="atlases",
        help_text="The shared space its volumes are registered into and samples align to",
    )
    frame_id: int
    structure_table = models.ForeignKey(
        "core.TableDataset",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="atlases",
        help_text="One row per structure; its INDEX axis is the structure space annotation volumes key. None: a template (MNI152), no structures",
    )
    structure_table_id: int | None
    reference = models.TextField(
        null=True,
        blank=True,
        help_text="Get-or-create identity: a URI is global per organization, a plain key the calling app's",
    )
    reference_app = models.CharField(max_length=2000, null=True, blank=True)
    species = models.ForeignKey(
        "entity.EntityKind",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="atlases",
        help_text="The kind of subject it maps (Mouse): an entity's atlas is found up its part_of chain",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Described.Meta, Made.Meta):
        ordering = ["name", "version"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="atlas_desc_gin",
                opclasses=["jsonb_path_ops"],
            )
        ]
        constraints = [
            # Two, as on CoordinateSystem.reference: NULLs are distinct in a unique index.
            models.UniqueConstraint(
                fields=["organization", "reference"],
                condition=Q(reference__isnull=False, reference_app__isnull=True),
                name="one_atlas_per_global_reference",
            ),
            models.UniqueConstraint(
                fields=["organization", "reference_app", "reference"],
                condition=Q(reference__isnull=False, reference_app__isnull=False),
                name="one_atlas_per_app_reference",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} {self.version}" if self.version else self.name


class AtlasVolume(Made):
    """A dataset of an atlas: a template to register against, or an annotation volume."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    atlas = models.ForeignKey(Atlas, on_delete=models.CASCADE, related_name="volumes")
    atlas_id: int
    dataset = models.ForeignKey(
        "core.ArrayDataset", on_delete=models.PROTECT, related_name="atlas_volumes"
    )
    dataset_id: int
    role = TextChoicesField(choices_enum=enums.VolumeRoleChoices)  # pyright: ignore[reportCallIssue]
    resolution = models.FloatField(
        null=True, blank=True, help_text="Voxel size in the frame's length unit"
    )

    class Meta(Made.Meta):
        ordering = ["role", "resolution"]
        constraints = [
            models.UniqueConstraint(
                fields=["atlas", "dataset"], name="one_volume_per_atlas_dataset"
            )
        ]

    def __str__(self) -> str:
        return f"{self.atlas_id}: {self.role} {self.dataset_id}"


class AtlasStructure(models.Model):
    """One structure of an atlas: a row of its structure table, kept here for the tree."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    atlas = models.ForeignKey(
        Atlas, on_delete=models.CASCADE, related_name="structures"
    )
    index = models.BigIntegerField(
        help_text="Its value in annotation volumes, and its position on the structure table's INDEX axis"
    )
    acronym = models.CharField(max_length=200)
    name = models.CharField(max_length=1000)
    color = models.CharField(max_length=9, null=True, blank=True, help_text="#rrggbb")
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        help_text="The structure this is part of",
    )

    class Meta:
        ordering = ["atlas", "index"]
        indexes = [
            models.Index(fields=["atlas", "parent"], name="atlas_structure_tree_idx")
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["atlas", "index"], name="one_structure_per_atlas_index"
            ),
            models.UniqueConstraint(
                fields=["atlas", "acronym"], name="one_structure_per_atlas_acronym"
            ),
        ]

    def __str__(self) -> str:
        return self.acronym
