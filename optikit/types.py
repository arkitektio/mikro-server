"""Where a stage was, as GraphQL gives it: mirrored off its pydantic model."""

import strawberry
from strawberry.experimental import pydantic

from kanne_server import scalars as kanne_scalars
from optikit.path import StageStateModel


@pydantic.type(
    StageStateModel,
    description="Where the stage was, per axis, as physical lengths",
)
class StageState:
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage x position"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage y position"
    )
    z: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage z position"
    )
