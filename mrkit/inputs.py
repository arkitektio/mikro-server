"""GraphQL input types for the hardware of an MRI scanner."""

from collections.abc import Callable

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_memberships
from devicekit.inputs import (
    ComponentGroupInput,
    ConnectionInput,
    SettingInput,
)
from kanne_server import scalars as kanne_scalars
from mrkit import hardware
from mrkit.hardware import CoilType, HardwareKind
from mrkit.nucleus import Nucleus

# ---- The hardware ----


@prose_errors
@strawberry.input(
    name="MrComponentInput",
    description=(
        "One part of an MR scanner, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. CUSTOM takes a part no kind fits, with free settings. "
        'The member inputs annotated `@unionElementOf(union: "MrComponentInput")` say which fields each kind reads'
    ),
)
class HardwareInput:
    """One part, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: HardwareKind = strawberry.field(
        description="What the part is. It fixes which of the fields below are read"
    )
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None,
        description="(MAGNET) Its field, e.g. '3 T'. A state's `fieldStrength` must be this one's",
    )
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(MAGNET) The bore's diameter, e.g. '60 cm'"
    )
    max_amplitude: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="(GRADIENT) The strongest gradient per axis, e.g. '45 mT/m'",
    )
    max_slew_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="(GRADIENT) The fastest change per axis, e.g. '200 T/m/s'",
    )
    coil_type: CoilType | None = strawberry.field(
        default=None, description="(COIL) How it is built"
    )
    transmits: bool | None = strawberry.field(
        default=None, description="(COIL) Whether it can transmit. Null: not stated"
    )
    receives: bool | None = strawberry.field(
        default=None, description="(COIL) Whether it can receive. Null: not stated"
    )
    channels: int | None = strawberry.field(
        default=None, description="(COIL) How many elements it has"
    )
    nuclei: list[Nucleus] | None = strawberry.field(
        default=None, description="(COIL) The nuclei it is tuned to. Empty: not stated"
    )
    custom_kind: str | None = strawberry.field(
        default=None,
        description="(CUSTOM) What it is, e.g. 'shim insert' or 'field camera'",
    )
    description: str | None = strawberry.field(
        default=None, description="(CUSTOM) A free-form description"
    )
    settings: list[SettingInput] | None = strawberry.field(
        default=None, description="(CUSTOM) Its named settings, one value slot each"
    )

    def to_pydantic(self) -> BaseModel:
        """The member `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _HARDWARE_WIRE_FIELDS}
        data = {name: value for name, value in supplied.items() if value is not None}
        if "settings" in data:
            data["settings"] = [item.to_pydantic() for item in data["settings"]]
        return parse_union_member(
            dict(hardware.HARDWARE_MEMBERS), data, noun="MR component"
        )


#: Every member's fields: the flat input declares them all.
_HARDWARE_WIRE_FIELDS = sorted(
    {
        name
        for member in hardware.HARDWARE_MEMBERS.values()
        for name in member.model_fields
    }
)


def _part(kind: HardwareKind, name: str) -> Callable[..., type]:
    """Publish one member of MrComponentInput for codegen. No field refers to it."""
    return pydantic.input(
        hardware.HARDWARE_MEMBERS[kind.value],
        name=name,
        directives=union_memberships("MrComponentInput", key=kind.value),
        description=f"The fields a {kind.value} part reads. Published for codegen; the wire type is the flat MrComponentInput",
    )


@_part(HardwareKind.SCANNER, "MrScannerInput")
class ScannerInput:
    kind: HardwareKind = strawberry.field(description="The discriminator")
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )


@_part(HardwareKind.MAGNET, "MrMagnetInput")
class MagnetInput:
    kind: HardwareKind = strawberry.field(description="The discriminator")
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None,
        description="Its field, e.g. '3 T'. A state's `fieldStrength` must be this one's",
    )
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The bore's diameter, e.g. '60 cm'"
    )


@_part(HardwareKind.GRADIENT, "MrGradientInput")
class GradientInput:
    kind: HardwareKind = strawberry.field(description="The discriminator")
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    max_amplitude: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The strongest gradient per axis, e.g. '45 mT/m'"
    )
    max_slew_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The fastest change per axis, e.g. '200 T/m/s'"
    )


@_part(HardwareKind.COIL, "MrCoilInput")
class CoilInput:
    kind: HardwareKind = strawberry.field(description="The discriminator")
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    coil_type: CoilType | None = strawberry.field(
        default=None, description="How it is built"
    )
    transmits: bool | None = strawberry.field(
        default=None, description="Whether it can transmit. Null: not stated"
    )
    receives: bool | None = strawberry.field(
        default=None, description="Whether it can receive. Null: not stated"
    )
    channels: int | None = strawberry.field(
        default=None, description="How many elements it has"
    )
    nuclei: list[Nucleus] = strawberry.field(
        default_factory=list, description="The nuclei it is tuned to. Empty: not stated"
    )


@_part(HardwareKind.CUSTOM, "MrCustomComponentInput")
class CustomComponentInput:
    kind: HardwareKind = strawberry.field(description="The discriminator")
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'head-coil'. A step names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    custom_kind: str = strawberry.field(
        description="What it is, e.g. 'shim insert' or 'field camera'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description"
    )
    settings: list[SettingInput] = strawberry.field(
        default_factory=list, description="Its named settings, one value slot each"
    )


#: Referenced by no field, so the schema must be told of them.
hardware_union_types = [
    ScannerInput,
    MagnetInput,
    GradientInput,
    CoilInput,
    CustomComponentInput,
]


@prose_errors
@pydantic.input(
    hardware.MrHardwareModel,
    description="An MR scanner in typed parts: what can act on the spins and what can hear them. Stored once by its content. Keep to the hardware's identity -- the coil used and the software version belong in the state, or every series makes a new instrument",
)
class MrHardwareInput:
    components: list[HardwareInput] = strawberry.field(
        description="Every part, alternatives included"
    )
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list, description="The wires between them"
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one part is engaged: receive coils of which one is plugged in",
    )
