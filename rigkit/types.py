"""GraphQL output types for a recorded rig state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import (
    Basis,
    ComponentGroup,
    ComponentState,
    Connection,
    DeviceState,
    Setting,
)
from kanne_server import scalars as kanne_scalars
from rigkit import hardware, models, recorded
from rigkit.hardware import ElectrodeType, HardwareKind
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


# ---- What a dataset was recorded with ----


@strawberry.interface(
    name="RigComponent", description="One part of an electrophysiology rig"
)
class HardwarePart:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    kind: HardwareKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(description="A display label")
    manufacturer: str | None = strawberry.field(description="Its maker")
    model: str | None = strawberry.field(description="The maker's model name")
    serial_number: str | None = strawberry.field(description="Its serial number")
    basis: list[Basis] | None = strawberry.field(
        description="How some of what it is, is known. What it does not name, the part or its maker says"
    )


@pydantic.type(
    hardware.ElectrodeModel,
    name="RigElectrode",
    description="What touches the cell, or lies beside it",
)
class Electrode(HardwarePart):
    id: strawberry.ID
    electrode_type: ElectrodeType | None = strawberry.field(
        default=None, description="What sort it is"
    )
    resistance: kanne_scalars.ElectricalResistance | None = strawberry.field(
        default=None, description="Its own resistance, before it touched a cell"
    )
    contacts: int | None = strawberry.field(
        default=None, description="How many contacts it has"
    )
    filling: str | None = strawberry.field(
        default=None, description="The solution a pipette was filled with"
    )


@pydantic.type(
    hardware.HeadstageModel,
    name="RigHeadstage",
    description="The first amplification, right at the electrode",
)
class Headstage(HardwarePart):
    id: strawberry.ID


@pydantic.type(hardware.AmplifierModel, name="RigAmplifier", description="An amplifier")
class Amplifier(HardwarePart):
    id: strawberry.ID


@pydantic.type(
    hardware.StimulatorModel,
    name="RigStimulator",
    description="What sends current through an electrode that does not record",
)
class Stimulator(HardwarePart):
    id: strawberry.ID


@pydantic.type(
    hardware.DigitizerModel,
    name="RigDigitizer",
    description="What turns the signal into numbers",
)
class Digitizer(HardwarePart):
    id: strawberry.ID
    bits: int | None = strawberry.field(
        default=None, description="How many bits a sample has"
    )


@pydantic.type(hardware.BathModel, name="RigBath", description="What the cells lie in")
class Bath(HardwarePart):
    id: strawberry.ID


@pydantic.type(
    hardware.CustomHardwareModel,
    name="RigCustomComponent",
    description="A part no other kind fits",
)
class CustomComponent(HardwarePart):
    id: strawberry.ID
    custom_kind: str = strawberry.field(description="What it is, e.g. 'puffer'")
    description: str | None = strawberry.field(
        default=None, description="A free-form description"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Its named settings, one value slot each"
    )


#: Selected through the interface, so the schema must be told of them.
hardware_types = [
    Electrode,
    Headstage,
    Amplifier,
    Stimulator,
    Digitizer,
    Bath,
    CustomComponent,
]


@pydantic.type(
    hardware.RigHardwareModel,
    description="An electrophysiology rig in typed parts and their wiring",
)
class RigHardware:
    components: list[HardwarePart] = strawberry.field(description="Every part")
    connections: list[Connection] = strawberry.field(description="The wires")
    groups: list[ComponentGroup] = strawberry.field(
        description="Groups of which at most one part is engaged"
    )


@strawberry.type(description="The electrophysiology rig")
class RigRecording:
    hardware: RigHardware = strawberry.field(description="The rig's parts")


def rig_recording(model: recorded.RigRecordingModel) -> RigRecording:
    """A recorded rig, as GraphQL reads it."""
    return RigRecording(
        hardware=RigHardware.from_pydantic(model.hardware)  # pyright: ignore[reportAttributeAccessIssue]
    )
