"""GraphQL input types for a recorded rig state."""

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_member_input
from devicekit.inputs import (
    BasisInput,
    ComponentGroupInput,
    ComponentStateInput,
    ConnectionInput,
    DeviceGraphInput,
    DeviceStateInput,
    SettingInput,
)
from kanne_server import scalars as kanne_scalars
from rigkit import hardware, models, recorded
from rigkit.hardware import ElectrodeType, HardwareKind
from rigkit.models import ClampMode


@pydantic.input(
    models.RigStateInputModel,
    description="The recorded electrophysiology rig state: the hardware truth at the moment of acquisition. The common facts (clamp mode, holding level, access and membrane measurements, temperature) are first-class and quantity-typed; everything else is per-device named settings",
)
class RigStateInput:
    instrument: str | None = strawberry.field(
        default=None,
        description="The instrument -- the rig and its parts -- by its ref (`sha256:<hex>`, from `ensureDeviceInstrument`)",
    )
    instrument_graph: DeviceGraphInput | None = strawberry.field(
        default=None,
        description="The instrument inline: stored once by its content, as `ensureDeviceInstrument` would",
    )
    components: list[ComponentStateInput] = strawberry.field(
        default_factory=list,
        description="How the instrument's components were set: which were in use, and their settings",
    )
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


# ---- What a dataset was recorded with ----


@prose_errors
@strawberry.input(
    name="RigComponentInput",
    description=(
        "One part of an electrophysiology rig, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. CUSTOM takes a part no kind fits, with free settings. "
        'The member inputs annotated `@unionElementOf(union: "RigComponentInput")` say which fields each kind reads'
    ),
)
class HardwareInput:
    """One part, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: HardwareKind = strawberry.field(
        description="What the part is. It fixes which of the fields below are read"
    )
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'headstage-1'"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name, e.g. 'MultiClamp 700B'"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    basis: list[BasisInput] | None = strawberry.field(
        default=None,
        description="How some of what it is, is known. What it does not name, the part or its maker says",
    )
    electrode_type: ElectrodeType | None = strawberry.field(
        default=None, description="(ELECTRODE) What sort it is"
    )
    resistance: kanne_scalars.ElectricalResistance | None = strawberry.field(
        default=None,
        description="(ELECTRODE) Its own resistance, before it touched a cell, e.g. '5 Mohm'",
    )
    contacts: int | None = strawberry.field(
        default=None, description="(ELECTRODE) How many contacts it has"
    )
    filling: str | None = strawberry.field(
        default=None,
        description="(ELECTRODE) The solution a pipette was filled with, as the lab names it",
    )
    bits: int | None = strawberry.field(
        default=None, description="(DIGITIZER) How many bits a sample has"
    )
    custom_kind: str | None = strawberry.field(
        default=None, description="(CUSTOM) What it is, e.g. 'puffer'"
    )
    description: str | None = strawberry.field(
        default=None, description="(CUSTOM) A free-form description"
    )
    settings: list[SettingInput] | None = strawberry.field(
        default=None, description="(CUSTOM) Its named settings, one value slot each"
    )

    def to_pydantic(self) -> BaseModel:
        """The member `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _WIRE_FIELDS}
        data = {name: value for name, value in supplied.items() if value is not None}
        for name in data.keys() & {"settings", "basis"}:
            data[name] = [item.to_pydantic() for item in data[name]]
        return parse_union_member(
            dict(hardware.HARDWARE_MEMBERS), data, noun="rig component"
        )


#: Every member's fields: the flat input declares them all.
_WIRE_FIELDS = sorted(
    {
        name
        for member in hardware.HARDWARE_MEMBERS.values()
        for name in member.model_fields
    }
)

#: Referenced by no field, so the schema must be told of them.
hardware_union_types: list[type] = [
    union_member_input(
        "RigComponentInput",
        HardwareInput,
        member,
        f"Rig{member.__name__.removesuffix('Model').removesuffix('Hardware')}{'Component' if kind == HardwareKind.CUSTOM else ''}Input",
        kind,
        without=frozenset() if kind == HardwareKind.CUSTOM else frozenset({"settings"}),
    )
    for kind, member in hardware.HARDWARE_MEMBERS.items()
]


@prose_errors
@pydantic.input(
    hardware.RigHardwareModel,
    description="An electrophysiology rig in typed parts and their wiring",
)
class RigHardwareInput:
    components: list[HardwareInput] = strawberry.field(description="Every part")
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list,
        description="The wires: which electrode is in which headstage",
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list, description="Groups of which at most one part is engaged"
    )


@prose_errors
@pydantic.input(
    recorded.RigRecordingModel,
    name="RigRecordingInput",
    description="The electrophysiology rig a dataset was recorded with. How it was set -- clamp, holding level, bath temperature -- is in the `recording`",
)
class RigRecordingInput:
    hardware: RigHardwareInput = strawberry.field(description="The rig's parts")
