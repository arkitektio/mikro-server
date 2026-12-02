"""What ``autoVisualize`` would make of a lens, asked before anything is made."""

from enum import Enum

import strawberry

from core import types


@strawberry.enum(
    description="The composition a space is shown as: a CHART along its one metric, unit-carrying axis, a GRID of two enumerating axes, a SCENE of any other space with a time or space axis"
)
class VisualizationKind(str, Enum):
    CHART = "CHART"
    GRID = "GRID"
    SCENE = "SCENE"


@strawberry.type(
    description=(
        "One space a lens could be shown in, and what it would be shown as there: its own space or one it is registered into. The same rule `autoVisualize` follows, "
        "read without making anything"
    )
)
class VisualizationOption:
    world: types.CoordinateSystem = strawberry.field(
        description="The space: the lens' own, or one it is registered into"
    )
    kind: VisualizationKind | None = strawberry.field(
        description="What the lens would be shown as in this space; null when nothing can be shown there, and `reason` says why"
    )
    reason: str | None = strawberry.field(
        description="Why nothing can be shown in this space, in prose; null when something can"
    )
    own: bool = strawberry.field(description="Whether this is the lens' own space")
    chosen: bool = strawberry.field(
        description="Whether `autoVisualize` takes this space when it is given the lens and no `world`. At most one option is chosen"
    )
