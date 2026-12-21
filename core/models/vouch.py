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


class LineageImport(Made):
    """One signed bundle taken in (RFC-16): the envelope as it came, and whose key signed it."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    digest = models.CharField(
        max_length=100, help_text="The signed manifest's digest (`sha256:<hex>`)"
    )
    hub = models.ForeignKey(
        TrustedHub,
        on_delete=models.SET_NULL,
        null=True,
        related_name="imports",
        help_text="The trusted hub whose key signed it. Null once the hub is no longer trusted",
    )
    issuer = models.JSONField(
        help_text="Who it speaks as: hub, service and organization"
    )
    keyid = models.CharField(
        max_length=100, help_text="The key that signed it, by thumbprint"
    )
    envelope = models.JSONField(help_text="The DSSE envelope, as it came")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "digest"], name="lineage_import_once"
            )
        ]


class Attestation(Made):
    """What somebody signed about one local node: the statement, its digest and the bundle it came in."""

    INSTANCE_EXPORT = "INSTANCE_EXPORT"

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    kind = models.CharField(
        max_length=50,
        default=INSTANCE_EXPORT,
        help_text="Who vouches. INSTANCE_EXPORT: the instance that exported it",
    )
    node_kind = models.CharField(max_length=50, help_text="The local node's kind")
    node_pk = models.PositiveBigIntegerField(help_text="The local node's id")
    digest = models.CharField(max_length=100, help_text="The node's digest, as signed")
    statement = models.JSONField(help_text="The node's statement, as signed")
    lineage_import = models.ForeignKey(
        LineageImport, on_delete=models.CASCADE, related_name="attestations"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["created_at"]
        indexes = [models.Index(fields=["organization", "node_kind", "node_pk"])]
