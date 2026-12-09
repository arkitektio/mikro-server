"""GraphQL output types for a recorded CT scanner state."""

import strawberry
from strawberry.experimental import pydantic

from ctkit import models
from ctkit.models import AcquisitionKind
from devicekit.types import ComponentState, DeviceState
from kanne_server import scalars as kanne_scalars


@pydantic.type(
    models.CtStateModel,
    description="The recorded CT scanner state: the hardware truth at the moment of acquisition",
)
class CtStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The ref of the instrument it was taken on"
    )
    components: list[ComponentState] = strawberry.field(
        default_factory=list, description="How the instrument's components were set"
    )
    tube_voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="The peak tube voltage"
    )
    tube_current: kanne_scalars.ElectricCurrent | None = strawberry.field(
        default=None, description="The X-ray tube current"
    )
    exposure_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long the tube was on per rotation or projection"
    )
    exposure: kanne_scalars.ElectricCharge | None = strawberry.field(
        default=None, description="The tube current-time product"
    )
    acquisition: AcquisitionKind | None = strawberry.field(
        default=None, description="How the gantry and table moved"
    )
    pitch: float | None = strawberry.field(
        default=None, description="The spiral pitch factor"
    )
    gantry_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="The gantry tilt"
    )
    slice_thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The nominal reconstructed slice thickness"
    )
    convolution_kernel: str | None = strawberry.field(
        default=None, description="The reconstruction kernel as the scanner named it"
    )
    focal_spot: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The focal spot size"
    )
    source_to_detector: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The distance from the X-ray source to the detector"
    )
    source_to_isocenter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The distance from the X-ray source to the rotation axis",
    )
    projections: int | None = strawberry.field(
        default=None,
        description="How many projections the volume was reconstructed from",
    )
    dose_index: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None, description="The volume CT dose index (CTDIvol)"
    )
    contrast_agent: str | None = strawberry.field(
        default=None, description="The contrast agent given"
    )
    devices: list[DeviceState] = strawberry.field(
        default_factory=list, description="The recorded per-device states"
    )
