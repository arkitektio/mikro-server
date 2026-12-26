"""GraphQL output types for the hardware of an electron microscope."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import (
    ComponentGroup,
    Connection,
    Setting,
)
from emkit import hardware
from emkit.hardware import (
    Aberration,
    DetectorType,
    EmitterType,
    HardwareKind,
    LensRole,
)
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
