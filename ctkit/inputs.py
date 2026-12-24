"""GraphQL input types for a recorded CT scanner state."""

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_member_input
from ctkit import hardware, models, recorded
from ctkit.hardware import DetectorType, HardwareKind
from ctkit.models import AcquisitionKind
from ctkit.recorded import ReconstructionMethod
from devicekit.inputs import (
    ComponentGroupInput,
    ComponentStateInput,
    ConnectionInput,
    DeviceGraphInput,
    DeviceStateInput,
    SettingInput,
)
from kanne_server import scalars as kanne_scalars


@pydantic.input(
    models.CtStateInputModel,
    description="The recorded CT scanner state: the hardware truth at the moment of acquisition. The common facts are first-class and quantity-typed, named after the DICOM CT Image module; everything else (detector, filter, collimation) is per-device named settings. Voxel spacing is a transformation edge: it does not belong here",
)
class CtStateInput:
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
    tube_voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="The peak tube voltage (DICOM `KVP`), e.g. '120 kV'"
    )
    tube_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None, description="The X-ray tube current, e.g. '250 mA'"
    )
    exposure_time: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="How long the tube was on per rotation or projection, e.g. '500 ms'",
    )
    exposure: kanne_scalars.ElectricCharge | None = strawberry.field(
        default=None, description="The tube current-time product, e.g. '125 mA*s'"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="How the gantry and table moved"
    )
    pitch: float | None = strawberry.field(
        default=None,
        description="The spiral pitch factor: table feed per rotation over the total collimation",
    )
    gantry_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The gantry tilt, e.g. '0 deg'"
    )
    slice_thickness: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The nominal reconstructed slice thickness, e.g. '1.25 mm'. Not the slice spacing: that is the voxel size, an edge",
    )
    convolution_kernel: str | None = strawberry.field(
        default=None,
        description="The reconstruction kernel as the scanner named it, e.g. 'B30f', 'STANDARD'",
    )
    focal_spot: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The focal spot size, e.g. '1.2 mm' (micro-CT: '5 um')",
    )
    source_to_detector: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The distance from the X-ray source to the detector"
    )
    source_to_isocenter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The distance from the X-ray source to the rotation axis; with `sourceToDetector` it gives the magnification",
    )
    projections: int | None = strawberry.field(
        default=None,
        description="How many projections the volume was reconstructed from (cone-beam, micro-CT)",
    )
    dose_index: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The volume CT dose index (CTDIvol), e.g. '12 mGy'"
    )
    contrast_agent: str | None = strawberry.field(
        default=None, description="The contrast agent given, as named"
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list,
        description="The recorded per-device states: the tube, the detector, the filter",
    )


# ---- What a dataset was recorded with ----


@prose_errors
@strawberry.input(
    name="CtComponentInput",
    description=(
        "One part of a CT scanner, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. CUSTOM takes a part no kind fits, with free settings. "
        'The member inputs annotated `@unionElementOf(union: "CtComponentInput")` say which fields each kind reads'
    ),
)
class HardwareInput:
    """One part, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: HardwareKind = strawberry.field(
        description="What the part is. It fixes which of the fields below are read"
    )
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'tube-a'. Its settings name it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    anode: str | None = strawberry.field(
        default=None, description="(TUBE) What its anode is made of, e.g. 'W'"
    )
    material: str | None = strawberry.field(
        default=None, description="(FILTER) What it is made of, e.g. 'Al' or 'Sn'"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(FILTER) How thick it is, e.g. '0.6 mm'"
    )
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(GANTRY) The opening's diameter, e.g. '70 cm'"
    )
    detector_type: DetectorType | None = strawberry.field(
        default=None, description="(DETECTOR) How it turns X-rays into a signal"
    )
    rows: int | None = strawberry.field(
        default=None, description="(DETECTOR) How many rows it has"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(DETECTOR) The physical pixel on the chip. Not the voxel size: that is an edge",
    )
    custom_kind: str | None = strawberry.field(
        default=None, description="(CUSTOM) What it is, e.g. 'contrast injector'"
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
            dict(hardware.HARDWARE_MEMBERS), data, noun="CT component"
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
        "CtComponentInput",
        HardwareInput,
        member,
        f"Ct{member.__name__.removesuffix('Model').removesuffix('Hardware')}{'Component' if kind == HardwareKind.CUSTOM else ''}Input",
        kind,
        without=frozenset() if kind == HardwareKind.CUSTOM else frozenset({"settings"}),
    )
    for kind, member in hardware.HARDWARE_MEMBERS.items()
]


@prose_errors
@pydantic.input(
    hardware.CtHardwareModel, description="A CT scanner in typed parts and their wiring"
)
class CtHardwareInput:
    components: list[HardwareInput] = strawberry.field(description="Every part")
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list,
        description="Which tube shines on which detector, when there are two",
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list, description="Groups of which at most one part is engaged"
    )


@pydantic.input(
    recorded.CtReconstructionModel,
    name="CtReconstructionInput",
    description="How the volume was computed from its projections. Its kernel and slice thickness are claims of the machine, in `stated`",
)
class ReconstructionInput:
    id: strawberry.ID = strawberry.field(
        description="Its id in the recording, e.g. 'reconstruction'. Its settings name it by this"
    )
    method: ReconstructionMethod | None = strawberry.field(
        default=None, description="Which method"
    )


@prose_errors
@pydantic.input(
    recorded.CtRecordingModel,
    name="CtRecordingInput",
    description="The CT scanner a dataset was recorded with. How it was set -- tube voltage, tilt, pitch, kernel -- is in the `recording`",
)
class CtRecordingInput:
    hardware: CtHardwareInput = strawberry.field(description="The scanner's parts")
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="How the gantry and table moved"
    )
    contrast_agent: str | None = strawberry.field(
        default=None, description="What the subject was given, e.g. 'iohexol'"
    )
    reconstruction: ReconstructionInput | None = strawberry.field(
        default=None,
        description="How the volume was computed. Left out for data that still is projections",
    )
