from typing import Any, cast

import strawberry
from arkitekt_spec import vouch as spec
from kante.types import Info
from strawberry.scalars import JSON

from core import models
from core.logic import lineage as walks
from core.logic import vouch
from core.logic.organization import organization_row
from core.queries.vouch import roots_of
from core.scoping import get_for_org
from core.types.lineage import LineageRootInput
from core.types.vouch import LineageExport, TrustedHub


@strawberry.input(description="What to sign: the lineage of some roots")
class ExportLineageInput:
    roots: list[LineageRootInput] = strawberry.field(
        description="The nodes to export, with everything they were made from"
    )
    down: int = strawberry.field(
        default=walks.MAX_DEPTH,
        description="How many hops of what was made from them to include",
    )
    up: int | None = strawberry.field(
        default=None,
        description="Ancestors more than this many hops above a root go out as stubs: named by digest, not disclosed. Null discloses all",
    )


def export_lineage(info: Info, input: ExportLineageInput) -> LineageExport:
    exported = vouch.export(
        roots_of(info, input.roots),
        organization=organization_row(info.context.request.organization),
        down=input.down,
        up=input.up,
    )
    return cast("LineageExport", exported)


@strawberry.input(
    description="A hub to believe: its id and its keys, as its coord publishes them"
)
class TrustHubInput:
    hub: str = strawberry.field(description="The hub's id, as its exports name it")
    name: str = strawberry.field(description="What to call it")
    keys: JSON = strawberry.field(
        description="Its keys as a JWKS (`{keys: [...]}`), fetched from the hub itself, not from a bundle"
    )


def trust_hub(info: Info, input: TrustHubInput) -> TrustedHub:
    """Pin a hub's keys, replacing those pinned for it before."""
    keys = cast("dict[str, Any]", input.keys)
    if not spec.ed25519_verifiers(keys):
        raise ValueError("No Ed25519 key in these keys")
    hub, _ = models.TrustedHub.objects.update_or_create(
        organization=organization_row(info.context.request.organization),
        hub=input.hub,
        defaults={"name": input.name, "keys": keys},
    )
    return cast("TrustedHub", hub)


def untrust_hub(info: Info, id: strawberry.ID) -> strawberry.ID:
    get_for_org(models.TrustedHub, info, id=id).delete()
    return id
