"""GraphQL input types for a recorded electron microscope state."""

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_member_input
from devicekit.inputs import (
    ComponentGroupInput,
    ComponentStateInput,
    ConnectionInput,
    DeviceGraphInput,
    DeviceStateInput,
    SettingInput,
)
from devicekit.models import DetectorMode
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

# ---- The hardware ----


@prose_errors
@strawberry.input(
    name="EmComponentInput",
    description=(
        "One part of an electron microscope, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. CUSTOM takes a part no kind fits, with free settings. "
        'The member inputs annotated `@unionElementOf(union: "EmComponentInput")` say which fields each kind reads'
    ),
)
class HardwareInput:
    """One part, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: HardwareKind = strawberry.field(
        description="What the part is. It fixes which of the fields below are read"
    )
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'haadf'. A state names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    emitter: EmitterType | None = strawberry.field(
        default=None, description="(SOURCE) How it frees its electrons"
    )
    material: str | None = strawberry.field(
        default=None, description="(SOURCE) What it is made of, e.g. 'LaB6'"
    )
    energy_spread: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="(SOURCE, MONOCHROMATOR) The spread of the energies it lets out, e.g. '0.7 eV'",
    )
    role: LensRole | None = strawberry.field(
        default=None,
        description="(LENS, APERTURE, CORRECTOR) Where in the column it acts: an aperture by the lens it belongs to, a corrector by CONDENSER for the probe and OBJECTIVE for the image",
    )
    spherical_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its Cs, e.g. '2.7 mm'"
    )
    chromatic_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its Cc, e.g. '2.7 mm'"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its focal length"
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(APERTURE) The hole's diameter, e.g. '70 um'. Each hole of a strip is a part, and the strip a group",
    )
    corrects: list[Aberration] | None = strawberry.field(
        default=None, description="(CORRECTOR) What it takes away. Empty: not stated"
    )
    in_column: bool | None = strawberry.field(
        default=None,
        description="(ENERGY_FILTER) Whether it sits in the column (an omega filter) or behind it. Null: not stated",
    )
    detector_type: DetectorType | None = strawberry.field(
        default=None, description="(DETECTOR) How it turns a hit into a signal"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(DETECTOR) The physical pixel on the chip, e.g. '5 um'. Not the image's pixel size: that is an edge",
    )
    modes: list[DetectorMode] | None = strawberry.field(
        default=None,
        description="(DETECTOR) The modes it can work in. One: it can only ever work in that. Empty: not stated",
    )
    max_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="(STAGE) How far it tilts, e.g. '70 deg'"
    )
    cryo: bool | None = strawberry.field(
        default=None,
        description="(STAGE) Whether it keeps the specimen cold. Null: not stated",
    )
    species: str | None = strawberry.field(
        default=None, description="(ION_COLUMN) The ions it shoots, e.g. 'Ga'"
    )
    custom_kind: str | None = strawberry.field(
        default=None,
        description="(CUSTOM) What it is, e.g. 'gas injector' or 'beam blanker'",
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
        if "settings" in data:
            data["settings"] = [item.to_pydantic() for item in data["settings"]]
        return parse_union_member(
            dict(hardware.HARDWARE_MEMBERS), data, noun="EM component"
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
        "EmComponentInput",
        HardwareInput,
        member,
        f"Em{member.__name__.removesuffix('Model').removesuffix('Hardware')}{'Component' if kind == HardwareKind.CUSTOM else ''}Input",
        kind,
        without=frozenset() if kind == HardwareKind.CUSTOM else frozenset({"settings"}),
    )
    for kind, member in hardware.HARDWARE_MEMBERS.items()
]


@prose_errors
@pydantic.input(
    hardware.EmHardwareModel,
    description="An electron microscope in typed parts: what makes the beam, shapes it, filters it and detects it. Stored once by its content. Keep to the hardware's identity -- voltage, defocus and the detector used belong in the state, or every session makes a new instrument",
)
class EmHardwareInput:
    components: list[HardwareInput] = strawberry.field(
        description="Every part, alternatives included"
    )
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list, description="What the beam goes through after what"
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one part is engaged: the holes of an aperture strip",
    )


# ---- The state ----


@pydantic.input(
    models.StagePoseModel,
    name="EmStagePoseInput",
    description="Where the stage held the specimen",
)
class StagePoseInput:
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
        default=None,
        description="The tilt about the holder's axis (alpha), e.g. '-60 deg'",
    )
    second_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The tilt about the axis across it (beta)"
    )
    rotation: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The turn in the stage's own plane"
    )


@pydantic.input(
    models.DetectionModel,
    name="EmDetectionInput",
    description="What was detected, by which detector, between which angles",
)
class DetectionInput:
    signal: Signal | None = strawberry.field(
        default=None, description="What the detector heard"
    )
    component: str | None = strawberry.field(
        default=None, description="The DETECTOR of the instrument that heard it, by id"
    )
    inner_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="The smallest scattering angle collected, half-angle, e.g. '60 mrad'",
    )
    outer_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="The largest scattering angle collected, half-angle, e.g. '200 mrad'",
    )
    counting: bool | None = strawberry.field(
        default=None,
        description="Whether it counted single electrons rather than integrate their signal. Null: not stated",
    )


@pydantic.input(
    models.EnergyWindowModel,
    name="EmEnergyWindowInput",
    description="The energy loss an energy filter let through",
)
class EnergyWindowInput:
    component: str | None = strawberry.field(
        default=None, description="The ENERGY_FILTER of the instrument, by id"
    )
    loss: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The loss the window is centred on. '0 eV' keeps the electrons that lost nothing",
    )
    width: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The slit's width, e.g. '20 eV'"
    )


@pydantic.input(
    models.RemovalModel,
    name="EmRemovalInput",
    description="What was taken off between one section of a volume and the next",
)
class RemovalInput:
    method: RemovalMethod = strawberry.field(description="How it was taken off")
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The nominal thickness, e.g. '8 nm'. Not the slice spacing: that is the voxel size, an edge",
    )
    component: str | None = strawberry.field(
        default=None,
        description="The part of the instrument that did it, by id: the ION_COLUMN, or a CUSTOM microtome",
    )


@prose_errors
@pydantic.input(
    models.EmStateInputModel,
    description="The recorded electron microscope state: the hardware truth at the moment of acquisition. The common facts are first-class and quantity-typed, named after OSC-EM and NeXus NXem; everything else is per-device named settings. Pixel size and slice spacing are transformation edges: they do not belong here",
)
class EmStateInput:
    instrument: str | None = strawberry.field(
        default=None,
        description="The instrument -- the microscope and its parts -- by its ref (`sha256:<hex>`, from `ensureEmInstrument`)",
    )
    hardware: EmHardwareInput | None = strawberry.field(
        default=None,
        description="The instrument inline, in typed parts: stored once by its content, as `ensureEmInstrument` would",
    )
    instrument_graph: DeviceGraphInput | None = strawberry.field(
        default=None,
        description="The instrument inline, in free-form parts. Prefer `hardware`",
    )
    components: list[ComponentStateInput] = strawberry.field(
        default_factory=list,
        description="How the instrument's components were set: which were in use, and their settings",
    )
    mode: Mode | None = strawberry.field(
        default=None, description="How the beam met the specimen"
    )
    acceleration_voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="What the source accelerated through, e.g. '300 kV'"
    )
    stage_bias: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None,
        description="The specimen's own voltage, negative where it slows the beam, e.g. '-4 kV'",
    )
    beam_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None,
        description="The current that reached the specimen, e.g. '50 pA'",
    )
    convergence_angle: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="The half-angle of the beam's cone at the specimen, e.g. '25 mrad'",
    )
    defocus: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The defocus set, positive for underfocus, e.g. '1.5 um'. Some headers write underfocus negative: turn those",
    )
    magnification: float | None = strawberry.field(
        default=None,
        description="The nominal magnification, as the microscope showed it. The pixel size is the voxel size, an edge",
    )
    camera_length: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The effective distance from the specimen to the detector for diffraction and STEM, e.g. '115 mm'",
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(SEM) The distance from the last lens to the focus, e.g. '5 mm'",
    )
    dose: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The charge per area one image put on the specimen, all its frames together, e.g. '40 e/angstrom**2' or '3 mC/cm**2'",
    )
    dose_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The charge per area and time, at the specimen, e.g. '5 e/angstrom**2/s'",
    )
    dwell_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="(STEM, SEM) How long the probe stayed on a pixel, e.g. '2 us'",
    )
    exposure_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long one image took, all its frames together"
    )
    frames: int | None = strawberry.field(
        default=None,
        description="How many frames were summed or averaged into one image",
    )
    chamber_pressure: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The pressure at the specimen, e.g. '1e-5 Pa' or '0.3 mbar'",
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The specimen's temperature, e.g. '90 K'"
    )
    stage: StagePoseInput | None = strawberry.field(
        default=None,
        description="Where the stage held the specimen. Pin it to each step of a tilt series",
    )
    detection: DetectionInput | None = strawberry.field(
        default=None,
        description="What was detected. Pin it to each channel where several detectors listened",
    )
    energy_window: EnergyWindowInput | None = strawberry.field(
        default=None, description="The energy loss an energy filter let through"
    )
    removal: RemovalInput | None = strawberry.field(
        default=None,
        description="(FIB-SEM, block face, serial sections) What was taken off between sections",
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )


# ---- What a dataset was recorded with ----


@pydantic.input(
    recorded.EmSpecimenModel,
    name="EmSpecimenInput",
    description="What was imaged. Its dose, temperature and section thickness are EM_SPECIMEN settings, in the `recording`",
)
class SpecimenInput:
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'specimen'. Its settings name it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    sectioning: RemovalMethod | None = strawberry.field(
        default=None,
        description="How a volume's sections were taken. Left out: not a volume, or not known",
    )


@prose_errors
@pydantic.input(
    recorded.EmRecordingModel,
    name="EmRecordingInput",
    description="The electron microscope a dataset was recorded with. How it was set -- voltage, defocus, tilt, which aperture was in -- is in the `recording`",
)
class EmRecordingInput:
    hardware: EmHardwareInput = strawberry.field(
        description="Its parts, in the order the beam meets them"
    )
    mode: Mode | None = strawberry.field(
        default=None, description="How the beam met the specimen"
    )
    specimen: SpecimenInput | None = strawberry.field(
        default=None, description="What was imaged"
    )
