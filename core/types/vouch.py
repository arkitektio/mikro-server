"""The lineage manifest and its signed exports (RFC-16), as GraphQL."""

import datetime
from enum import Enum
from typing import cast

import kante
import strawberry
from strawberry import auto
from strawberry.scalars import JSON

from core import models
from core.types._shared import OrgScoped
from core.types.lineage import LineageNodeKind


@kante.type(
    description="One node of a lineage manifest: what would be vouched for, and its digest"
)
class LineageManifestNode:
    key: strawberry.ID = strawberry.field(description="Its node key, `<kind>:<id>`")
    kind: LineageNodeKind = strawberry.field(description="What it is")
    name: str = strawberry.field(
        description="Its name: signed with an export, never part of the digest"
    )
    depth: int = strawberry.field(
        description="Hops from the nearest root: negative above it"
    )
    digest: str | None = strawberry.field(
        description="Its digest, over its statement. Null while a digest it rests on is owed, or its kind has no statement yet"
    )
    statement: JSON | None = strawberry.field(
        description="What is hashed: its kind, fields, byte digests, parents by digest and task"
    )
    parents: list[strawberry.ID] = strawberry.field(
        description="The node keys it was made from"
    )
    problems: list[str] = strawberry.field(
        description="Why it cannot be exported as it stands. Empty when it can"
    )


@kante.type(
    description="Every node an export of some roots would list, parents first. Nothing is signed or stored"
)
class LineageManifest:
    roots: list[strawberry.ID] = strawberry.field(description="The node keys asked for")
    nodes: list[LineageManifestNode] = strawberry.field(
        description="The roots, everything above them and what was asked for below"
    )
    exportable: bool = strawberry.field(
        description="Whether every node has a digest and no problem"
    )


@kante.django_type(
    models.LineageExport,
    pagination=True,
    description="One signed export of lineage. Each names the export before it, so the organization's exports form a chain",
)
class LineageExport(OrgScoped):
    id: auto
    sequence: int = kante.django_field(
        description="Its place in the organization's exports, from 1"
    )
    digest: str = kante.django_field(description="The signed manifest's digest")
    previous: str | None = kante.django_field(
        description="The digest of the export before it"
    )
    roots: list[strawberry.ID] = kante.django_field(
        description="The node keys it was asked for"
    )
    node_count: int = kante.django_field(
        description="How many nodes it lists, stubs included"
    )
    keyid: str = kante.django_field(
        description="The instance key that signed it, by RFC 7638 thumbprint"
    )
    envelope: JSON = kante.django_field(
        description="The DSSE envelope: the manifest as signed, and the signature"
    )
    created_at: datetime.datetime = kante.django_field(description="When it was signed")

    @kante.django_field(
        description="This instance's public key as a JWKS. A check against these proves the bundle is intact, not who made it: for that, compare `keyid` with the hub's published keys"
    )
    def keys(self) -> JSON:
        from core.logic import vouch

        return cast("JSON", vouch.keys())


@kante.django_type(
    models.TrustedHub,
    description="A hub whose instances this organization believes, with the keys an admin pinned for it",
)
class TrustedHub(OrgScoped):
    id: auto
    hub: str = kante.django_field(description="The hub's id, as its exports name it")
    name: str = kante.django_field(description="What the organization calls it")
    keys: JSON = kante.django_field(description="Its keys, as a JWKS")
    created_at: datetime.datetime = kante.django_field(description="When it was pinned")


@strawberry.enum(description="What an import would do with one node of a bundle")
class ImportState(str, Enum):
    HELD = "HELD"
    NEW = "NEW"
    STUB = "STUB"


@kante.type(description="One node of a bundle, against what is held here")
class ImportPlanEntry:
    digest: str = strawberry.field(description="Its digest")
    state: ImportState = strawberry.field(
        description="HELD: a local node has exactly its bytes. NEW: none does. STUB: the bundle names it without disclosing it"
    )
    kind: LineageNodeKind | None = strawberry.field(
        description="What it is, unless a stub or a kind unknown here"
    )
    name: str | None = strawberry.field(description="The name its exporter gave it")
    held: list[strawberry.ID] = strawberry.field(
        description="(HELD) The local node keys holding its bytes: where what was made from it would attach"
    )


@kante.type(
    description="A bundle checked against the organization's trusted hubs. Nothing is imported"
)
class ImportPlan:
    hub: TrustedHub = strawberry.field(
        description="The trusted hub whose key signed it"
    )
    service: str = strawberry.field(description="The service instance that signed it")
    organization: str | None = strawberry.field(
        description="The organization it was exported for"
    )
    signer: str = strawberry.field(description="The signing key, by thumbprint")
    created_at: str = strawberry.field(description="When it says it was signed")
    digest: str = strawberry.field(description="The manifest's digest")
    entries: list[ImportPlanEntry] = strawberry.field(
        description="Every node it lists, parents first"
    )


@kante.django_type(
    models.LineageImport,
    description="One signed bundle taken in: the envelope as it came, and whose key signed it",
)
class LineageImport(OrgScoped):
    id: auto
    digest: str = kante.django_field(description="The signed manifest's digest")
    hub: TrustedHub | None = kante.django_field(
        description="The trusted hub whose key signed it. Null once it is no longer trusted"
    )
    keyid: str = kante.django_field(description="The signing key, by thumbprint")
    envelope: JSON = kante.django_field(description="The DSSE envelope, as it came")
    created_at: datetime.datetime = kante.django_field(
        description="When it was taken in"
    )


@strawberry.enum(description="What an import did with one node of a bundle")
class ImportOutcome(str, Enum):
    CREATED = "CREATED"
    HELD = "HELD"
    STUB = "STUB"
    SKIPPED = "SKIPPED"


@kante.type(description="One node of a bundle, after an import")
class ImportedEntry:
    digest: str = strawberry.field(description="Its digest, as signed")
    outcome: ImportOutcome = strawberry.field(
        description="CREATED: made here from the bytes supplied. HELD: a local node already had its bytes. STUB: named, not disclosed. SKIPPED: not made, `reason` says why"
    )
    node: strawberry.ID | None = strawberry.field(
        description="(CREATED, HELD) The local node key"
    )
    name: str | None = strawberry.field(description="The name its exporter gave it")
    reason: str | None = strawberry.field(description="(SKIPPED) Why it was not made")


@kante.type(description="What an import made of a bundle, node by node")
class ImportReport:
    bundle: LineageImport = strawberry.field(description="The bundle, as recorded")
    entries: list[ImportedEntry] = strawberry.field(
        description="Every node it lists, in the bundle's order"
    )
