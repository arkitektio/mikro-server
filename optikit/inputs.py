"""GraphQL input types for a recorded microscope state, mirrored off the pydantic models."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.inputs import DeviceStateInput
from kanne_server import scalars as kanne_scalars
from optikit import models


@pydantic.input(
    models.StageStateModel,
    description="Where the stage was, per axis, as physical lengths (e.g. '100.5 um')",
)
class StageStateInput:
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage x position, e.g. '100.5 um'"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage y position"
    )
    z: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage z (focus) position"
    )


@pydantic.input(
    models.OptikitStateModel,
    description="The recorded microscope (Optikit) state: the hardware truth at the moment of acquisition. The common facts (stage, environment) are first-class and quantity-typed; everything else is per-device named settings",
)
class OptikitStateInput:
    stage: StageStateInput | None = strawberry.field(
        default=None, description="Where the stage was"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The environment temperature, e.g. '37 degC'"
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
