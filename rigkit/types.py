"""GraphQL output types for a recorded rig state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import ComponentState, DeviceState
from kanne_server import scalars as kanne_scalars
from rigkit import models
from rigkit.models import ClampMode


@pydantic.type(
    models.RigStateModel,
    description="The recorded electrophysiology rig state: the hardware truth at the moment of acquisition",
)
class RigStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The ref of the instrument it was taken on"
    )
    components: list[ComponentState] = strawberry.field(
        default_factory=list, description="How the instrument's components were set"
    )
    mode: ClampMode | None = strawberry.field(
        default=None, description="Which quantity was clamped"
    )
    holding_potential: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None,
        description="The potential the cell was held at, under voltage clamp",
    )
    holding_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None,
        description="The current the cell was held at, under current clamp",
    )
    series_resistance: kanne_scalars.ElectricalResistance | None = strawberry.field(
        default=None,
        description="The series (access) resistance the amplifier measured",
    )
    membrane_capacitance: kanne_scalars.Capacitance | None = strawberry.field(
        default=None, description="The whole-cell membrane capacitance"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The bath temperature"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
