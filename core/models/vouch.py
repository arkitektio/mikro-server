from authentikate.models import Organization
from django.db import models

from core.made import Made


class LineageExport(Made):
    """One signed export of lineage (RFC-16). Each names the one before it, so a backdated export shows."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    sequence = models.PositiveIntegerField(
        help_text="Its place in the organization's exports, counted from 1"
    )
    digest = models.CharField(
        max_length=100, help_text="The signed manifest's digest (`sha256:<hex>`)"
    )
    previous = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="The digest of the export before it. Null on the first",
    )
    roots = models.JSONField(help_text="The node keys the export was asked for")
    node_count = models.PositiveIntegerField(
        help_text="How many nodes it lists, stubs included"
    )
    keyid = models.CharField(
        max_length=100, help_text="The instance key that signed it, by thumbprint"
    )
    envelope = models.JSONField(help_text="The DSSE envelope, as signed")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["-sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "sequence"], name="lineage_export_sequence"
            )
        ]


class TrustedHub(Made):
    """A hub whose instances this organization believes: its keys, pinned by an admin. Nothing is trusted on first use."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    hub = models.CharField(
        max_length=200, help_text="The hub's id, as its exports name it"
    )
    name = models.CharField(max_length=1000, help_text="What the organization calls it")
    keys = models.JSONField(
        help_text="The hub's keys, as a JWKS: its instances sign with these"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "hub"], name="trusted_hub_once"
            )
        ]
