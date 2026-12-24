"""GraphQL output types for a recorded electron microscope state."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.models import DetectorMode
from devicekit.types import (
    ComponentGroup,
    ComponentState,
    Connection,
    DeviceState,
    Setting,
)
from emkit import hardware, models, recorded
from emkit.hardware import (
    Aberration,
    DetectorType,
    EmitterType,
    HardwareKind,
    LensRole,
)
from emkit.models import Mode, RemovalMethod, Signal
from kanne_server import scalars as kanne_scalars


@strawberry.interface(
    name="EmComponent", description="One part of an electron microscope"
)
class HardwarePart:
    id: strawberry.ID = strawberry.field(description="Its id in the instrument")
    kind: HardwareKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(description="A display label")
    manufacturer: str | None = strawberry.field(description="Its maker")
    model: str | None = strawberry.field(description="The maker's model name")
    serial_number: str | None = strawberry.field(description="Its serial number")


@pydantic.type(
    hardware.MicroscopeModel,
    name="EmMicroscope",
    description="The system as its maker sells it: where the maker, model and serial number of a header belong",
)
class Microscope(HardwarePart):
    id: strawberry.ID


@pydantic.type(
    hardware.SourceModel, name="EmSource", description="What frees the electrons"
)
class Source(HardwarePart):
    id: strawberry.ID
    emitter: EmitterType | None = strawberry.field(
        default=None, description="How it frees its electrons"
    )
    material: str | None = strawberry.field(
        default=None, description="What it is made of, e.g. 'LaB6'"
    )
    energy_spread: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The spread of the energies it lets out"
    )


@pydantic.type(hardware.LensModel, name="EmLens", description="A magnetic lens")
class Lens(HardwarePart):
    id: strawberry.ID
    role: LensRole | None = strawberry.field(
        default=None, description="Where in the column it acts"
    )
    spherical_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Its Cs"
    )
    chromatic_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Its Cc"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Its focal length"
    )


@pydantic.type(
    hardware.ApertureModel,
    name="EmAperture",
    description="One hole. The holes of a strip are a group, of which one is engaged",
)
class Aperture(HardwarePart):
    id: strawberry.ID
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The hole's diameter"
    )
    role: LensRole | None = strawberry.field(
        default=None, description="The lens it belongs to"
    )


@pydantic.type(
    hardware.CorrectorModel,
    name="EmCorrector",
    description="What takes a lens's aberrations away",
)
class Corrector(HardwarePart):
    id: strawberry.ID
    corrects: list[Aberration] = strawberry.field(
        default_factory=list, description="What it takes away. Empty: not stated"
    )
    role: LensRole | None = strawberry.field(
        default=None, description="CONDENSER corrects the probe, OBJECTIVE the image"
    )


@pydantic.type(
    hardware.MonochromatorModel,
    name="EmMonochromator",
    description="What narrows the beam's energies",
)
class Monochromator(HardwarePart):
    id: strawberry.ID
    energy_spread: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The spread of the energies it lets out"
    )


@pydantic.type(
    hardware.EnergyFilterModel,
    name="EmEnergyFilter",
    description="What sorts the electrons by the energy they lost",
)
class EnergyFilter(HardwarePart):
    id: strawberry.ID
    in_column: bool | None = strawberry.field(
        default=None,
        description="Whether it sits in the column or behind it. Null: not stated",
    )


@pydantic.type(
    hardware.PhasePlateModel,
    name="EmPhasePlate",
    description="What shifts the phase of the electrons that did not scatter",
)
class PhasePlate(HardwarePart):
    id: strawberry.ID


@pydantic.type(hardware.DetectorModel, name="EmDetector", description="A detector")
class Detector(HardwarePart):
    id: strawberry.ID
    detector_type: DetectorType | None = strawberry.field(
        default=None, description="How it turns a hit into a signal"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The physical pixel on the chip"
    )
    modes: list[DetectorMode] = strawberry.field(
        default_factory=list,
        description="The modes it can work in. One: it can only ever work in that. Empty: not stated",
    )


@pydantic.type(
    hardware.StageModel, name="EmStage", description="What holds the specimen"
)
class Stage(HardwarePart):
    id: strawberry.ID
    max_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="How far it tilts"
    )
    cryo: bool | None = strawberry.field(
        default=None, description="Whether it keeps the specimen cold. Null: not stated"
    )


@pydantic.type(
    hardware.IonColumnModel,
    name="EmIonColumn",
    description="The focused ion beam of a FIB-SEM",
)
class IonColumn(HardwarePart):
    id: strawberry.ID
    species: str | None = strawberry.field(
        default=None, description="The ions it shoots, e.g. 'Ga'"
    )


@pydantic.type(
    hardware.CustomHardwareModel,
    name="EmCustomComponent",
    description="A part no other kind fits",
)
class CustomComponent(HardwarePart):
    id: strawberry.ID
    custom_kind: str = strawberry.field(
        description="What it is, e.g. 'gas injector' or 'beam blanker'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Its named settings, one value slot each"
    )


#: Selected through the interface, so the schema must be told of them.
hardware_types = [
    Microscope,
    Source,
    Lens,
    Aperture,
    Corrector,
    Monochromator,
    EnergyFilter,
    PhasePlate,
    Detector,
    Stage,
    IonColumn,
    CustomComponent,
]


@pydantic.type(
    hardware.EmHardwareModel,
    description="An electron microscope in typed parts, their order in the beam and groups",
)
class EmHardware:
    components: list[HardwarePart] = strawberry.field(description="Every part")
    connections: list[Connection] = strawberry.field(
        description="What the beam goes through after what"
    )
    groups: list[ComponentGroup] = strawberry.field(
        description="Groups of which at most one part is engaged"
    )


@pydantic.type(
    models.StagePoseModel,
    name="EmStagePose",
    description="Where the stage held the specimen",
)
class StagePose:
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="As the stage read it"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="As the stage read it"
    )
    z: kanne_scalars.Length | None = strawberry.field(
        default=None, description="As the stage read it"
    )
    tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The tilt about the holder's axis (alpha)"
    )
    second_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The tilt about the axis across it (beta)"
    )
    rotation: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The turn in the stage's own plane"
    )


@pydantic.type(
    models.DetectionModel,
    name="EmDetection",
    description="What was detected, by which detector, between which angles",
)
class Detection:
    signal: Signal | None = strawberry.field(
        default=None, description="What the detector heard"
    )
    component: str | None = strawberry.field(
        default=None, description="The detector that heard it, by id"
    )
    inner_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The smallest scattering angle collected, half-angle"
    )
    outer_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The largest scattering angle collected, half-angle"
    )
    counting: bool | None = strawberry.field(
        default=None,
        description="Whether it counted single electrons. Null: not stated",
    )


@pydantic.type(
    models.EnergyWindowModel,
    name="EmEnergyWindow",
    description="The energy loss an energy filter let through",
)
class EnergyWindow:
    component: str | None = strawberry.field(
        default=None, description="The energy filter, by id"
    )
    loss: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The loss the window is centred on"
    )
    width: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The slit's width"
    )


@pydantic.type(
    models.RemovalModel,
    name="EmRemoval",
    description="What was taken off between one section of a volume and the next",
)
class Removal:
    method: RemovalMethod = strawberry.field(description="How it was taken off")
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The nominal thickness"
    )
    component: str | None = strawberry.field(
        default=None, description="The part of the instrument that did it, by id"
    )


@pydantic.type(
    models.EmStateModel,
    description="The recorded electron microscope state: the hardware truth at the moment of acquisition",
)
class EmStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The ref of the instrument it was taken on"
    )
    components: list[ComponentState] = strawberry.field(
        default_factory=list, description="How the instrument's components were set"
    )
    mode: Mode | None = strawberry.field(
        default=None, description="How the beam met the specimen"
    )
    acceleration_voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="What the source accelerated through"
    )
    stage_bias: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None,
        description="The specimen's own voltage, negative where it slows the beam",
    )
    beam_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None, description="The current that reached the specimen"
    )
    convergence_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The half-angle of the beam's cone at the specimen"
    )
    defocus: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The defocus set, positive for underfocus"
    )
    magnification: float | None = strawberry.field(
        default=None, description="The nominal magnification"
    )
    camera_length: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The effective distance from the specimen to the detector",
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The distance from the last lens to the focus"
    )
    dose: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The charge per area one image put on the specimen, all its frames together",
    )
    dose_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The charge per area and time, at the specimen"
    )
    dwell_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long the probe stayed on a pixel"
    )
    exposure_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long one image took, all its frames together"
    )
    frames: int | None = strawberry.field(
        default=None,
        description="How many frames were summed or averaged into one image",
    )
    chamber_pressure: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The pressure at the specimen"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The specimen's temperature"
    )
    stage: StagePose | None = strawberry.field(
        default=None, description="Where the stage held the specimen"
    )
    detection: Detection | None = strawberry.field(
        default=None, description="What was detected"
    )
    energy_window: EnergyWindow | None = strawberry.field(
        default=None, description="The energy loss an energy filter let through"
    )
    removal: Removal | None = strawberry.field(
        default=None, description="What was taken off between sections"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )


# ---- What a dataset was recorded with ----


@strawberry.type(
    name="EmSpecimen",
    description="What was imaged. Its dose, temperature and section thickness are in the recording",
)
class Specimen:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    label: str | None = strawberry.field(description="A display label")
    sectioning: RemovalMethod | None = strawberry.field(
        description="How a volume's sections were taken"
    )


@strawberry.type(
    description="The electron microscope, how its beam met the specimen, and the specimen"
)
class EmRecording:
    hardware: EmHardware = strawberry.field(
        description="Its parts, in the order the beam meets them"
    )
    mode: Mode | None = strawberry.field(description="How the beam met the specimen")
    specimen: Specimen | None = strawberry.field(description="What was imaged")


def em_recording(model: recorded.EmRecordingModel) -> EmRecording:
    """A recorded electron microscope, as GraphQL reads it."""
    held = model.specimen
    return EmRecording(
        hardware=EmHardware.from_pydantic(model.hardware),  # pyright: ignore[reportAttributeAccessIssue]
        mode=model.mode,
        specimen=held
        and Specimen(
            id=strawberry.ID(held.id), label=held.label, sectioning=held.sectioning
        ),
    )
