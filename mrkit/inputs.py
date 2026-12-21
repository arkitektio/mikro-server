"""GraphQL input types for a recorded MRI scanner state."""

from collections.abc import Callable

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_memberships
from devicekit.inputs import (
    ComponentStateInput,
    DeviceGraphInput,
    DeviceStateInput,
)
from kanne_server import scalars as kanne_scalars
from mrkit import models, train
from mrkit.models import AcquisitionKind, Nucleus, ScanningSequence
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
        description="The instrument inline: stored once by its content, as `ensureDeviceInstrument` would",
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
