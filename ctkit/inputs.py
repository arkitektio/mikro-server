"""GraphQL input types for a recorded CT scanner state."""

import strawberry
from strawberry.experimental import pydantic

from ctkit import models
from ctkit.models import AcquisitionKind
from devicekit.inputs import (
    ComponentStateInput,
    DeviceGraphInput,
    DeviceStateInput,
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
