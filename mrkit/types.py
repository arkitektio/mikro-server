"""GraphQL output types for a recorded MRI scanner state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import (
    ComponentGroup,
    ComponentState,
    Connection,
    DeviceState,
    Setting,
)
from kanne_server import scalars as kanne_scalars
from mrkit import hardware, models, recorded, train
from mrkit.hardware import CoilType, HardwareKind
from mrkit.models import AcquisitionKind, ScanningSequence
from mrkit.nucleus import Nucleus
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


@strawberry.interface(name="MrComponent", description="One part of an MR scanner")
class HardwarePart:
    id: strawberry.ID = strawberry.field(description="Its id in the instrument")
    kind: HardwareKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(description="A display label")
    manufacturer: str | None = strawberry.field(description="Its maker")
    model: str | None = strawberry.field(description="The maker's model name")
    serial_number: str | None = strawberry.field(description="Its serial number")


@pydantic.type(
    hardware.ScannerModel,
    name="MrScanner",
    description="The system as its maker sells it: where the maker, model and serial number of a header belong",
)
class Scanner(HardwarePart):
    id: strawberry.ID
    pass


@pydantic.type(hardware.MagnetModel, name="MrMagnet", description="The static field")
class Magnet(HardwarePart):
    id: strawberry.ID
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None,
        description="Its field, e.g. '3 T'. A state's `fieldStrength` must be this one's",
    )
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The bore's diameter, e.g. '60 cm'"
    )


@pydantic.type(
    hardware.GradientModel, name="MrGradient", description="The gradient system"
)
class Gradient(HardwarePart):
    id: strawberry.ID
    max_amplitude: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The strongest gradient per axis, e.g. '45 mT/m'"
    )
    max_slew_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The fastest change per axis, e.g. '200 T/m/s'"
    )


@pydantic.type(
    hardware.CoilModel,
    name="MrCoil",
    description="A coil that transmits, receives or both",
)
class Coil(HardwarePart):
    id: strawberry.ID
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


@pydantic.type(
    hardware.CustomHardwareModel,
    name="MrCustomComponent",
    description="A part no other kind fits. It may have done any step",
)
class CustomComponent(HardwarePart):
    id: strawberry.ID
    custom_kind: str = strawberry.field(
        description="What it is, e.g. 'shim insert' or 'field camera'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Its named settings, one value slot each"
    )


#: Selected through the interface, so the schema must be told of them.
hardware_types = [Scanner, Magnet, Gradient, Coil, CustomComponent]


@pydantic.type(
    hardware.MrHardwareModel,
    description="An MR scanner in typed parts, their wiring and groups",
)
class MrHardware:
    components: list[HardwarePart] = strawberry.field(description="Every part")
    connections: list[Connection] = strawberry.field(description="The wires")
    groups: list[ComponentGroup] = strawberry.field(
        description="Groups of which at most one part is engaged"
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


# ---- What a dataset was recorded with ----


@strawberry.type(
    name="MrPlayedStep",
    description="One step of the sequence: what was done to the spins. When and how strongly is a fact's",
)
class PlayedStep:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    kind: StepKind = strawberry.field(description="What it does")
    component: str | None = strawberry.field(
        description="The part of the hardware that did it, by id"
    )
    inferred: bool = strawberry.field(
        description="True when no header states it and it follows from what one does"
    )
    preparation: Preparation | None = strawberry.field(
        description="Which preparation. Null for any other kind"
    )
    trajectory: Trajectory | None = strawberry.field(
        description="A readout's path through k-space"
    )
    partial_fourier: bool | None = strawberry.field(
        description="Whether a readout read only part of k-space. Null: not stated"
    )
    spoiling: Spoiling | None = strawberry.field(description="How a spoiler spoiled")


@strawberry.type(
    name="MrSequence",
    description="What was played, once per repetition, and how the image was encoded",
)
class Sequence:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    name: str | None = strawberry.field(description="As the scanner named it")
    families: list[ScanningSequence] = strawberry.field(
        description="The sequence families that apply"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        description="Slice-by-slice or volume encoding"
    )
    phase_encoding: EncodingAxis | None = strawberry.field(
        description="The axis phase encoding ran along"
    )
    slice_encoding: EncodingAxis | None = strawberry.field(
        description="The axis slices were stacked along"
    )
    nucleus: Nucleus | None = strawberry.field(description="The nucleus imaged")
    steady_state: SteadyState | None = strawberry.field(
        description="Which magnetization was held in a steady state"
    )
    without: list[Preparation] = strawberry.field(
        description="The preparations stated NOT to have been used"
    )
    steps: list[PlayedStep] = strawberry.field(
        description="The steps, in the order they were played"
    )


@strawberry.type(description="The MR scanner, and the sequence it played")
class MrRecording:
    hardware: MrHardware | None = strawberry.field(
        description="The scanner's parts. Null: not known"
    )
    sequence: Sequence | None = strawberry.field(
        description="What it played. Null: not known"
    )


def _encoding(model: models.EncodingAxisModel | None) -> EncodingAxis | None:
    return model and EncodingAxis(axis=model.axis, reversed=model.reversed)


def mr_recording(model: recorded.MrRecordingModel) -> MrRecording:
    """A recorded scanner and sequence, as GraphQL reads them."""
    played = model.sequence
    return MrRecording(
        hardware=model.hardware and MrHardware.from_pydantic(model.hardware),  # pyright: ignore[reportAttributeAccessIssue]
        sequence=played
        and Sequence(
            id=strawberry.ID(played.id),
            name=played.name,
            families=played.families,
            acquisition=played.acquisition,
            phase_encoding=_encoding(played.phase_encoding),
            slice_encoding=_encoding(played.slice_encoding),
            nucleus=played.nucleus,
            steady_state=played.steady_state,
            without=played.without,
            steps=[
                PlayedStep(
                    id=strawberry.ID(step.id),
                    kind=step.kind,
                    component=step.component,
                    inferred=step.inferred,
                    preparation=getattr(step, "preparation", None),
                    trajectory=getattr(step, "trajectory", None),
                    partial_fourier=getattr(step, "partial_fourier", None),
                    spoiling=getattr(step, "spoiling", None),
                )
                for step in played.steps
            ],
        ),
    )
