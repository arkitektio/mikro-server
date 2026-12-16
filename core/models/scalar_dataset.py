"""One value about one thing: a dataset in a space with no axes (RFC-13).

What a metric was, made data: it lives in its own zero-axis space and names what it was
computed from with ordinary `derivedFrom` edges (always UNMAPPABLE -- no axis to map), so
lineage, deletes and provenance are the containers'. One value per object is a table, not this.
"""

from arkitekt_service.service.described import Described
from authentikate.models import Organization
from django.contrib.auth import get_user_model
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q
from koherent.fields import ProvenanceField

from core.made import Assigned, MadeWith


class ScalarDataset(Described, MadeWith, Assigned):
    """A quantity (magnitude + unit) or a code, never both. Immutable: a correction supersedes."""

    name = models.TextField(help_text="What to call it; its key when none is given")
    key = models.CharField(
        max_length=500,
        help_text="What was measured, namespaced by who measured it: an app's (`ais_suite/ais_length`), or `org/` for what people enter",
    )
    magnitude = models.FloatField(
        null=True, blank=True, help_text="(quantity) The number, in `unit`"
    )
    unit = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="(quantity) The unit of `magnitude`, as pint reads it; `dimensionless` for a count",
    )
    code = models.CharField(
        max_length=500,
        null=True,
        blank=True,
        help_text="(code) An opaque category a process emitted: `segmenter_v2/class_3`",
    )
    supersedes = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="superseded_by",
        help_text="The scalar this one corrects",
    )
    coordinate_system = models.ForeignKey(
        "CoordinateSystem",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="scalar_datasets",
        help_text="Its own space, with no axes: what its derivation edges set out from",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        help_text="The organization this scalar belongs to",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        help_text="The user that recorded it",
    )
    created_at = models.DateTimeField(
        auto_now_add=True, help_text="When it was recorded"
    )

    provenance = ProvenanceField()

    class Meta(Described.Meta, MadeWith.Meta, Assigned.Meta):
        ordering = ["-created_at"]
        indexes = [
            GinIndex(
                fields=["stored_descriptors"],
                name="scalar_desc_gin",
                opclasses=["jsonb_path_ops"],
            ),
            models.Index(fields=["organization", "key"], name="scalar_org_key_idx"),
            models.Index(
                fields=["organization", "-created_at"], name="scalar_org_newest_idx"
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(magnitude__isnull=False, unit__isnull=False, code__isnull=True)
                    | Q(magnitude__isnull=True, unit__isnull=True, code__isnull=False)
                ),
                name="scalar_is_a_quantity_or_a_code",
            )
        ]

    def __str__(self) -> str:
        return f"ScalarDataset {self.key}"
