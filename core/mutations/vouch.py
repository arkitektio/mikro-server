from typing import cast

import strawberry
from kante.types import Info

from core.logic import lineage as walks
from core.logic import vouch
from core.logic.organization import organization_row
from core.queries.vouch import roots_of
from core.types.lineage import LineageRootInput
from core.types.vouch import LineageExport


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
