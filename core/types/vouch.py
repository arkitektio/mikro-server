"""The lineage manifest and its signed exports (RFC-16), as GraphQL."""

import datetime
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
