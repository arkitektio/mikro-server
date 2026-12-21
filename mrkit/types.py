"""GraphQL output types for a recorded MRI scanner state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import ComponentState, DeviceState
from kanne_server import scalars as kanne_scalars
from mrkit import models, train
from mrkit.models import AcquisitionKind, Nucleus, ScanningSequence
from mrkit.train import Preparation, Spoiling, SteadyState, StepKind, Trajectory


@pydantic.type(
    models.EncodingAxisModel,
    name="MrEncodingAxis",
    description="A dataset axis an encoding ran along, and the sense it was traversed in",
)
class EncodingAxis:
    axis: str = strawberry.field(description="The dataset axis, by name")
    reversed: bool = strawberry.field(
        default=False,
        description="True when the axis was traversed against its index order",
    )


@pydantic.type(
    models.DiffusionModel,
    name="MrDiffusion",
    description="The diffusion weighting of one volume",
)
class Diffusion:
    b_value: kanne_scalars.GenericQuantity = strawberry.field(description="The b-value")
    direction: list[float] | None = strawberry.field(
        default=None,
        description="The unit gradient direction (x, y, z) in scanner space; null for a b=0 volume",
    )


@strawberry.interface(
    name="MrStep",
    description="One step of a pulse train: something done to the spins",
)
class Step:
    kind: StepKind = strawberry.field(description="What it does")
    at: kanne_scalars.Duration | None = strawberry.field(
        description="When its centre was, from the centre of the first excitation. A readout's is its echo"
    )
    duration: kanne_scalars.Duration | None = strawberry.field(
        description="How long it took"
    )
    component: str | None = strawberry.field(
        description="The part of the instrument that did it, by id"
    )
    inferred: bool = strawberry.field(
        description="True when no header states it and it follows from what one does"
    )


@pydantic.type(
    train.PrepareStepModel,
    name="MrPrepareStep",
    description="Prepares the magnetization before the excitation",
)
class PrepareStep(Step):
    preparation: Preparation = strawberry.field(description="Which preparation")
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )


@pydantic.type(
    train.ExciteStepModel,
    name="MrExciteStep",
    description="Tips the magnetization: the start of the signal",
)
class ExciteStep(Step):
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )
    variable_flip_angle: bool | None = strawberry.field(
        default=None, description="True when it changed between excitations"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The thickness excited: a slice, or a slab"
    )


@pydantic.type(
    train.RefocusStepModel,
    name="MrRefocusStep",
    description="Turns the spins back into phase: what makes a spin echo",
)
class RefocusStep(Step):
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The pulse's flip angle"
    )


@pydantic.type(
    train.DiffuseStepModel,
    name="MrDiffuseStep",
    description="The diffusion gradients' timing. How strong and which way is the state's `diffusion`, per volume",
)
class DiffuseStep(Step):
    gradient_duration: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long each gradient lobe lasted (delta)"
    )
    gradient_separation: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="The time between the lobes' leading edges (big delta)",
    )


@pydantic.type(
    train.ReadStepModel, name="MrReadStep", description="Reads the signal: one echo"
)
class ReadStep(Step):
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


@pydantic.type(
    train.SpoilStepModel,
    name="MrSpoilStep",
    description="Destroys what transverse magnetization is left",
)
class SpoilStep(Step):
    spoiling: Spoiling | None = strawberry.field(
        default=None, description="How it was done"
    )


#: Selected through the interface, so the schema must be told of them.
step_types = [PrepareStep, ExciteStep, RefocusStep, DiffuseStep, ReadStep, SpoilStep]


@pydantic.type(
    train.PulseTrainModel,
    name="MrPulseTrain",
    description="What was done to the spins, in order: one repetition, repeated every `repetitionTime`",
)
class PulseTrain:
    steps: list[Step] = strawberry.field(description="The steps, in order")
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


@pydantic.type(
    models.MrStateModel,
    description="The recorded MRI scanner state: the hardware truth at the moment of acquisition",
)
class MrStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The ref of the instrument it was taken on"
    )
    components: list[ComponentState] = strawberry.field(
        default_factory=list, description="How the instrument's components were set"
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None, description="The static field B0"
    )
    imaging_frequency: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="The resonance frequency imaged at"
    )
    sequence: list[ScanningSequence] = strawberry.field(
        default_factory=list, description="The sequence families that apply"
    )
    sequence_name: str | None = strawberry.field(
        default=None, description="The sequence as the scanner named it"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="Slice-by-slice or volume encoding"
    )
    repetition_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TR"
    )
    echo_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TE"
    )
    inversion_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="TI"
    )
    flip_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The excitation flip angle"
    )
    phase_encoding: EncodingAxis | None = strawberry.field(
        default=None, description="The axis phase encoding ran along"
    )
    slice_encoding: EncodingAxis | None = strawberry.field(
        default=None, description="The axis slices were stacked along"
    )
    total_readout_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="The readout duration along the phase-encoding axis"
    )
    in_plane_acceleration: float | None = strawberry.field(
        default=None, description="The in-plane parallel imaging factor"
    )
    multiband_factor: int | None = strawberry.field(
        default=None, description="How many slices were excited at once"
    )
    diffusion: Diffusion | None = strawberry.field(
        default=None, description="The diffusion weighting"
    )
    nucleus: Nucleus | None = strawberry.field(
        default=None, description="The nucleus imaged"
    )
    pulse_train: PulseTrain | None = strawberry.field(
        default=None, description="What was done to the spins, in order"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
