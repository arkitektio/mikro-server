"""GraphQL output types for the hardware of an MRI scanner."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import (
    ComponentGroup,
    Connection,
    Setting,
)
from kanne_server import scalars as kanne_scalars
from mrkit import hardware, train
from mrkit.hardware import CoilType, HardwareKind
from mrkit.nucleus import Nucleus
from mrkit.train import Preparation, Spoiling, StepKind, Trajectory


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
