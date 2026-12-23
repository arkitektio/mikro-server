"""GraphQL input types for a recorded MRI scanner state."""

from collections.abc import Callable

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import (
    parse_union_member,
    prose_errors,
    union_member_input,
    union_memberships,
)
from devicekit.inputs import (
    ComponentGroupInput,
    ComponentStateInput,
    ConnectionInput,
    DeviceGraphInput,
    DeviceStateInput,
    SettingInput,
)
from kanne_server import scalars as kanne_scalars
from mrkit import hardware, models, recorded, train
from mrkit.hardware import CoilType, HardwareKind
from mrkit.models import AcquisitionKind, ScanningSequence
from mrkit.nucleus import Nucleus
from mrkit.train import Preparation, Spoiling, SteadyState, StepKind, Trajectory


@pydantic.input(
    models.EncodingAxisModel,
    name="MrEncodingAxisInput",
    description="A dataset axis an encoding ran along, and the sense it was traversed in",
)
class EncodingAxisInput:
    axis: str = strawberry.field(
        description="The dataset axis, by name, e.g. 'y'. BIDS's i/j/k are array positions; name the axis instead"
    )
    reversed: bool = strawberry.field(
        default=False,
        description="True when the axis was traversed against its index order (BIDS's trailing '-')",
    )


@pydantic.input(
    models.DiffusionModel,
    name="MrDiffusionInput",
    description="The diffusion weighting of one volume",
)
class DiffusionInput:
    b_value: kanne_scalars.GenericQuantity = strawberry.field(
        description="The b-value, e.g. '1000 s/mm**2'"
    )
    direction: list[float] | None = strawberry.field(
        default=None,
        description="The unit gradient direction (x, y, z) in SCANNER space, not the image frame, so it survives resampling. Omit for a b=0 volume",
    )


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


@prose_errors
@pydantic.input(
    train.PulseTrainModel,
    name="MrPulseTrainInput",
    description="What was done to the spins, in the order it was played: one repetition, repeated every `repetitionTime`. Its times count from the centre of the first excitation. It may not contradict the state's `echoTime`, `inversionTime` or `flipAngle`",
)
class PulseTrainInput:
    steps: list[StepInput] = strawberry.field(description="The steps, in order")
    averages: float | None = strawberry.field(
        default=None, description="How many times the signal was averaged"
    )
    steady_state: SteadyState | None = strawberry.field(
        default=None, description="Which magnetization was held in a steady state"
    )
    without: list[Preparation] = strawberry.field(
        default_factory=list,
        description="The preparations stated NOT to have been used. One that is neither here nor a step is unknown",
    )


@prose_errors
@pydantic.input(
    models.MrStateInputModel,
    description="The recorded MRI scanner state: the hardware truth at the moment of acquisition. The common facts are first-class and quantity-typed, named after the BIDS sidecar; everything else (scanner, coils, gradients) is per-device named settings. Geometry is a transformation edge and slice timing an acquisition window: neither belongs here",
)
class MrStateInput:
    instrument: str | None = strawberry.field(
        default=None,
        description="The instrument -- the scanner and its parts -- by its ref (`sha256:<hex>`, from `ensureDeviceInstrument`)",
    )
    instrument_graph: DeviceGraphInput | None = strawberry.field(
        default=None,
        description="The instrument inline in free-form parts: stored once by its content, as `ensureDeviceInstrument` would. `hardware` is the typed way",
    )
    hardware: MrHardwareInput | None = strawberry.field(
        default=None,
        description="The scanner inline in typed parts: stored once by its content, as `ensureMrInstrument` would. What a step's part cannot do is refused: a coil that does not transmit cannot excite",
    )
    components: list[ComponentStateInput] = strawberry.field(
        default_factory=list,
        description="How the instrument's components were set: which were in use, and their settings",
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None, description="The static field B0, e.g. '3 T'"
    )
    imaging_frequency: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="The resonance frequency imaged at, e.g. '123.25 MHz'"
    )
    sequence: list[ScanningSequence] = strawberry.field(
        default_factory=list,
        description="The sequence families that apply; an EPI spin echo is [ECHO_PLANAR, SPIN_ECHO]",
    )
    sequence_name: str | None = strawberry.field(
        default=None,
        description="The sequence as the scanner named it, e.g. 'tfl3d1_16ns'",
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="Slice-by-slice or volume encoding"
    )
    repetition_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TR, e.g. '2 s'"
    )
    echo_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="TE, e.g. '30 ms'. For a multi-echo series, state it on each echo's anchor",
    )
    inversion_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TI, e.g. '900 ms'"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The excitation flip angle, e.g. '90 deg'"
    )
    phase_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The axis phase encoding ran along"
    )
    slice_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The axis slices were stacked along"
    )
    total_readout_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="The readout duration along the phase-encoding axis, e.g. '45 ms': what distortion correction needs",
    )
    in_plane_acceleration: float | None = strawberry.field(
        default=None,
        description="The in-plane parallel imaging factor (BIDS `ParallelReductionFactorInPlane`)",
    )
    multiband_factor: int | None = strawberry.field(
        default=None,
        description="How many slices were excited at once (BIDS `MultibandAccelerationFactor`)",
    )
    diffusion: DiffusionInput | None = strawberry.field(
        default=None,
        description="The diffusion weighting. Per volume, so state it on the anchor pinned to that volume",
    )
    nucleus: Nucleus | None = strawberry.field(
        default=None,
        description="The nucleus imaged. With the field strength it fixes the imaging frequency, which is checked against it",
    )
    pulse_train: PulseTrainInput | None = strawberry.field(
        default=None,
        description="What was done to the spins, in order: preparation, excitation, readout",
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list,
        description="The recorded per-device states: the scanner, its coils, the gradient system",
    )


# ---- What a dataset was recorded with ----


@prose_errors
@strawberry.input(
    name="MrPlayedStepInput",
    description=(
        "One step of the sequence a dataset was recorded with: what was done to the spins, not when or how strongly -- a fact about its `id` says that. `kind` selects a member, and only that member's fields are read. "
        'The member inputs annotated `@unionElementOf(union: "MrPlayedStepInput")` say which fields each kind reads'
    ),
)
class PlayedStepInput:
    """One step, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: StepKind = strawberry.field(description="What the step does")
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'echo-2'. A fact names it by this"
    )
    component: str | None = strawberry.field(
        default=None,
        description="The part of the `hardware` that did it, by id: a transmit coil, a gradient, a receive coil",
    )
    inferred: bool = strawberry.field(
        default=False,
        description="True when no header states it and it follows from what one does, e.g. a spin echo's refocusing pulse",
    )
    preparation: Preparation | None = strawberry.field(
        default=None, description="(PREPARE) Which preparation"
    )
    trajectory: Trajectory | None = strawberry.field(
        default=None, description="(READ) The path through k-space"
    )
    partial_fourier: bool | None = strawberry.field(
        default=None,
        description="(READ) Whether only part of k-space was read and the rest completed by symmetry. Null: not stated",
    )
    spoiling: Spoiling | None = strawberry.field(
        default=None, description="(SPOIL) How it was done"
    )

    def to_pydantic(self) -> BaseModel:
        """The member `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _PLAYED_WIRE_FIELDS}
        return parse_union_member(
            dict(recorded.PLAYED_MEMBERS),
            {name: value for name, value in supplied.items() if value is not None},
            noun="step",
        )


_PLAYED_WIRE_FIELDS = sorted(
    {
        name
        for member in recorded.PLAYED_MEMBERS.values()
        for name in member.model_fields
    }
)

#: Referenced by no field, so the schema must be told of them.
played_union_types: list[type] = [
    union_member_input(
        "MrPlayedStepInput",
        PlayedStepInput,
        member,
        f"Mr{kind.title()}PlayedInput",
        kind,
    )
    for kind, member in recorded.PLAYED_MEMBERS.items()
]


@prose_errors
@pydantic.input(
    recorded.MrSequenceModel,
    name="MrSequenceInput",
    description="What was played, once per repetition, and how the image was encoded. Repetition time, frequency and accelerations are an MR_SEQUENCE fact's",
)
class SequenceInput:
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'sequence'. An MR_SEQUENCE fact names it by this"
    )
    name: str | None = strawberry.field(
        default=None,
        description="The sequence as the scanner named it (DICOM `SequenceName`)",
    )
    families: list[ScanningSequence] = strawberry.field(
        default_factory=list, description="The sequence families that apply"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="Slice-by-slice or volume encoding"
    )
    phase_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The dataset axis phase encoding ran along"
    )
    slice_encoding: EncodingAxisInput | None = strawberry.field(
        default=None, description="The dataset axis slices were stacked along"
    )
    nucleus: Nucleus | None = strawberry.field(
        default=None, description="The nucleus imaged"
    )
    steady_state: SteadyState | None = strawberry.field(
        default=None, description="Which magnetization was held in a steady state"
    )
    without: list[Preparation] = strawberry.field(
        default_factory=list,
        description="The preparations stated NOT to have been used. One that is neither here nor a step is unknown",
    )
    steps: list[PlayedStepInput] = strawberry.field(
        default_factory=list,
        description="The steps, in the order they were played, each once. Several echoes are one READ, its `at` running along the axis that holds them",
    )


@prose_errors
@pydantic.input(
    recorded.MrRecordingModel,
    name="MrRecordingInput",
    description="The MR scanner a dataset was recorded with, and the sequence it played. How they were set is in the `recording`",
)
class MrRecordingInput:
    hardware: MrHardwareInput | None = strawberry.field(
        default=None, description="The scanner's parts. Left out: not known"
    )
    sequence: SequenceInput | None = strawberry.field(
        default=None, description="What it played. Left out: not known"
    )
