"""GraphQL output types for a recorded CT scanner state."""

import strawberry
from strawberry.experimental import pydantic

from ctkit import hardware, models, recorded
from ctkit.hardware import DetectorType, HardwareKind
from ctkit.models import AcquisitionKind
from ctkit.recorded import ReconstructionMethod
from devicekit.types import (
    ComponentGroup,
    ComponentState,
    Connection,
    DeviceState,
    Setting,
)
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


# ---- What a dataset was recorded with ----


@strawberry.interface(name="CtComponent", description="One part of a CT scanner")
class HardwarePart:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    kind: HardwareKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(description="A display label")
    manufacturer: str | None = strawberry.field(description="Its maker")
    model: str | None = strawberry.field(description="The maker's model name")
    serial_number: str | None = strawberry.field(description="Its serial number")


@pydantic.type(
    hardware.ScannerModel,
    name="CtScanner",
    description="The system as its maker sells it: where the maker, model and serial number of a header belong",
)
class Scanner(HardwarePart):
    id: strawberry.ID


@pydantic.type(hardware.TubeModel, name="CtTube", description="What makes the X-rays")
class Tube(HardwarePart):
    id: strawberry.ID
    anode: str | None = strawberry.field(
        default=None, description="What its anode is made of"
    )


@pydantic.type(
    hardware.FilterModel,
    name="CtFilter",
    description="What takes away the soft X-rays",
)
class Filter(HardwarePart):
    id: strawberry.ID
    material: str | None = strawberry.field(
        default=None, description="What it is made of"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="How thick it is"
    )


@pydantic.type(
    hardware.GantryModel,
    name="CtGantry",
    description="What tube and detector turn on; on a micro-CT, what turns the subject",
)
class Gantry(HardwarePart):
    id: strawberry.ID
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The opening's diameter"
    )


@pydantic.type(
    hardware.TableModel, name="CtTable", description="What moves the subject through"
)
class Table(HardwarePart):
    id: strawberry.ID


@pydantic.type(hardware.DetectorModel, name="CtDetector", description="A detector")
class Detector(HardwarePart):
    id: strawberry.ID
    detector_type: DetectorType | None = strawberry.field(
        default=None, description="How it turns X-rays into a signal"
    )
    rows: int | None = strawberry.field(
        default=None, description="How many rows it has"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The physical pixel on the chip"
    )


@pydantic.type(
    hardware.CustomHardwareModel,
    name="CtCustomComponent",
    description="A part no other kind fits",
)
class CustomComponent(HardwarePart):
    id: strawberry.ID
    custom_kind: str = strawberry.field(
        description="What it is, e.g. 'contrast injector'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Its named settings, one value slot each"
    )


#: Selected through the interface, so the schema must be told of them.
hardware_types = [Scanner, Tube, Filter, Gantry, Table, Detector, CustomComponent]


@pydantic.type(
    hardware.CtHardwareModel, description="A CT scanner in typed parts and their wiring"
)
class CtHardware:
    components: list[HardwarePart] = strawberry.field(description="Every part")
    connections: list[Connection] = strawberry.field(description="The wires")
    groups: list[ComponentGroup] = strawberry.field(
        description="Groups of which at most one part is engaged"
    )


@strawberry.type(
    name="CtReconstruction",
    description="How the volume was computed. Its kernel and slice thickness are claims, in `stated`",
)
class Reconstruction:
    id: strawberry.ID = strawberry.field(description="Its id in the recording")
    method: ReconstructionMethod | None = strawberry.field(description="Which method")


@strawberry.type(description="The CT scanner, how it moved, and the reconstruction")
class CtRecording:
    hardware: CtHardware = strawberry.field(description="The scanner's parts")
    acquisition: AcquisitionKind | None = strawberry.field(
        description="How the gantry and table moved"
    )
    contrast_agent: str | None = strawberry.field(
        description="What the subject was given"
    )
    reconstruction: Reconstruction | None = strawberry.field(
        description="How the volume was computed. Null: it still is projections, or nobody said"
    )


def ct_recording(model: recorded.CtRecordingModel) -> CtRecording:
    """A recorded CT scanner, as GraphQL reads it."""
    made = model.reconstruction
    return CtRecording(
        hardware=CtHardware.from_pydantic(model.hardware),  # pyright: ignore[reportAttributeAccessIssue]
        acquisition=model.acquisition,
        contrast_agent=model.contrast_agent,
        reconstruction=made
        and Reconstruction(id=strawberry.ID(made.id), method=made.method),
    )
