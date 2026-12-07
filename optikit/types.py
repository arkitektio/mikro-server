"""GraphQL output types for a recorded microscope state, mirrored off the same pydantic models."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import DeviceState
from kanne_server import scalars as kanne_scalars
from optikit import models


@pydantic.type(
    models.StageStateModel,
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
        default=None, description="The stage z (focus) position"
    )


@pydantic.type(
    models.OptikitStateModel,
    description="The recorded microscope (Optikit) state: the hardware truth at the moment of acquisition",
)
class OptikitStateGraph:
    stage: StageState | None = strawberry.field(
        default=None, description="Where the stage was"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The environment temperature"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
