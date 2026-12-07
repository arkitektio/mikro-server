"""GraphQL input types for a recorded rig state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.inputs import DeviceStateInput
from kanne_server import scalars as kanne_scalars
from rigkit import models
from rigkit.models import ClampMode


@pydantic.input(
    models.RigStateModel,
    description="The recorded electrophysiology rig state: the hardware truth at the moment of acquisition. The common facts (clamp mode, holding level, access and membrane measurements, temperature) are first-class and quantity-typed; everything else is per-device named settings",
)
class RigStateInput:
    mode: ClampMode | None = strawberry.field(
        default=None,
        description="Which quantity was clamped. It decides which holding level may be stated",
    )
    holding_potential: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None,
        description="(VOLTAGE_CLAMP) The potential the cell was held at, e.g. '-70 mV'",
    )
    holding_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None,
        description="(CURRENT_CLAMP) The current the cell was held at, e.g. '-50 pA'",
    )
    series_resistance: kanne_scalars.ElectricalResistance | None = strawberry.field(
        default=None,
        description="The series (access) resistance the amplifier measured, e.g. '12 Mohm'",
    )
    membrane_capacitance: kanne_scalars.Capacitance | None = strawberry.field(
        default=None, description="The whole-cell membrane capacitance, e.g. '25 pF'"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The bath temperature, e.g. '32 degC'"
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
