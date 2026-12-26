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
from mrkit import hardware, train
from mrkit.hardware import CoilType, HardwareKind
from mrkit.nucleus import Nucleus
from mrkit.train import Preparation, Spoiling, StepKind, Trajectory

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


# ---- The pulse train ----


@prose_errors
@strawberry.input(
    name="MrStepInput",
    description=(
        "One step of the pulse train, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. "
        'The member inputs annotated `@unionElementOf(union: "MrStepInput")` say which fields each kind reads'
    ),
)
class StepInput:
    """One step, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: StepKind = strawberry.field(
        description="What the step does. It fixes which of the fields below are read"
    )
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="When its centre was, from the centre of the first excitation, e.g. '-900 ms' for an inversion. A READ step's is its echo: TE",
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None,
        description="The part of the instrument that did it, by id: a transmit coil, a gradient, a receive coil",
    )
    inferred: bool = strawberry.field(
        default=False,
        description="True when no header states it and it follows from what one does, e.g. a spin echo's refocusing pulse",
    )
    preparation: Preparation | None = strawberry.field(
        default=None, description="(PREPARE) Which preparation"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="(PREPARE, EXCITE, REFOCUS) The pulse's flip angle"
    )
    variable_flip_angle: bool | None = strawberry.field(
        default=None,
        description="(EXCITE) True when the flip angle changed between excitations",
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(EXCITE) The thickness excited: a slice, or a slab"
    )
    gradient_duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="(DIFFUSE) How long each gradient lobe lasted (delta)"
    )
    gradient_separation: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="(DIFFUSE) The time between the lobes' leading edges (big delta)",
    )
    trajectory: Trajectory | None = strawberry.field(
        default=None, description="(READ) The path through k-space"
    )
    pixel_bandwidth: kanne_scalars.Frequency | None = strawberry.field(
        default=None,
        description="(READ) The readout bandwidth per pixel, e.g. '240 Hz'",
    )
    echo_train_length: int | None = strawberry.field(
        default=None,
        description="(READ) How many k-space lines were read per excitation",
    )
    partial_fourier: bool | None = strawberry.field(
        default=None,
        description="(READ) Whether only part of k-space was read and the rest completed by symmetry",
    )
    partial_fourier_fraction: float | None = strawberry.field(
        default=None,
        description="(READ) The part that was read, 0.5 to 1, e.g. 0.75 for 6/8",
    )
    spoiling: Spoiling | None = strawberry.field(
        default=None, description="(SPOIL) How it was done"
    )

    def to_pydantic(self) -> BaseModel:
        """The member `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _STEP_WIRE_FIELDS}
        return parse_union_member(
            dict(train.STEP_MEMBERS),
            {name: value for name, value in supplied.items() if value is not None},
            noun="step",
        )


#: Every member's fields: the flat input declares them all.
_STEP_WIRE_FIELDS = sorted(
    {name for member in train.STEP_MEMBERS.values() for name in member.model_fields}
)


def _member(kind: StepKind) -> Callable[..., type]:
    """Publish one member of MrStepInput for codegen. No field refers to it."""
    return pydantic.input(
        train.STEP_MEMBERS[kind.value],
        name=f"Mr{kind.value.title()}StepInput",
        directives=union_memberships("MrStepInput", key=kind.value),
        description=f"The fields a {kind.value} step reads. Published for codegen; the wire type is the flat MrStepInput",
    )


@_member(StepKind.PREPARE)
class PrepareStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its centre, from the first excitation: before zero"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    preparation: Preparation = strawberry.field(description="Which preparation")
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )


@_member(StepKind.EXCITE)
class ExciteStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its centre. The first excitation's is 0"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )
    variable_flip_angle: bool | None = strawberry.field(
        default=None, description="True when it changed between excitations"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The thickness excited: a slice, or a slab"
    )


@_member(StepKind.REFOCUS)
class RefocusStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its centre, from the first excitation"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )


@_member(StepKind.DIFFUSE)
class DiffuseStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its centre, from the first excitation"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    gradient_duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long each gradient lobe lasted (delta)"
    )
    gradient_separation: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="The time between the lobes' leading edges (big delta)",
    )


@_member(StepKind.READ)
class ReadStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its echo, from the first excitation: TE"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    trajectory: Trajectory | None = strawberry.field(
        default=None, description="The path through k-space"
    )
    pixel_bandwidth: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="The readout bandwidth per pixel"
    )
    echo_train_length: int | None = strawberry.field(
        default=None, description="How many k-space lines were read per excitation"
    )
    partial_fourier: bool | None = strawberry.field(
        default=None, description="Whether only part of k-space was read"
    )
    partial_fourier_fraction: float | None = strawberry.field(
        default=None, description="The part that was read, 0.5 to 1"
    )


@_member(StepKind.SPOIL)
class SpoilStepInput:
    kind: StepKind = strawberry.field(description="The discriminator")
    at: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Its centre, from the first excitation"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it took"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        default=False, description="True when it follows from the header, unstated"
    )
    spoiling: Spoiling | None = strawberry.field(
        default=None, description="How it was done"
    )


#: Referenced by no field, so the schema must be told of them.
step_union_types = [
    PrepareStepInput,
    ExciteStepInput,
    RefocusStepInput,
    DiffuseStepInput,
    ReadStepInput,
    SpoilStepInput,
]
