__all__ = ["lineage_manifest", "lineage_exports"]

from typing import cast

import strawberry
from kante.types import Info
from strawberry.scalars import JSON

from core import models
from core.logic import lineage as walks
from core.logic import vouch
from core.logic.organization import organization_row
from core.scoping import for_org, get_for_org
from core.types.lineage import LineageNodeKind, LineageRootInput
from core.types.vouch import LineageExport, LineageManifest, LineageManifestNode


def roots_of(info: Info, roots: list[LineageRootInput]) -> list[tuple[str, int]]:
    """The roots as the walk takes them, each read through the request's organization."""
    if not roots:
        raise ValueError("Name at least one root")
    found: list[tuple[str, int]] = []
    for root in roots:
        kind = LineageNodeKind(root.kind).value
        found.append((kind, get_for_org(walks.model_of(kind), info, id=root.id).pk))
    return found


def lineage_manifest(
    info: Info, roots: list[LineageRootInput], down: int = walks.MAX_DEPTH
) -> LineageManifest:
    built = vouch.manifest(
        roots_of(info, roots),
        organization=organization_row(info.context.request.organization),
        down=down,
    )
    return LineageManifest(
        roots=[strawberry.ID(root) for root in built.roots],
        exportable=built.exportable,
        nodes=[
            LineageManifestNode(
                key=strawberry.ID(node.key),
                kind=LineageNodeKind(node.kind),
                name=node.name,
                depth=node.depth,
                digest=node.digest,
                statement=cast("JSON | None", node.statement),
                parents=[strawberry.ID(f"{kind}:{pk}") for kind, pk in node.parents],
                problems=node.problems,
            )
            for node in built.nodes
        ],
    )


def lineage_exports(info: Info) -> list[LineageExport]:
    return cast("list[LineageExport]", list(for_org(models.LineageExport, info)[:200]))
