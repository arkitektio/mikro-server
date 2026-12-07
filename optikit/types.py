"""GraphQL output types for a recorded microscope state, mirrored off the same pydantic models."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.types import DeviceState, Setting
from kanne_server import scalars as kanne_scalars
from lightpath.enums import ElementKind
from lightpath.objects.types import Pose3D, Spectrum
from optikit import models


@pydantic.type(
    models.StageStateModel,
    description="Where the stage was, per axis, as physical lengths",
)
class StageState:
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage x position"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage y position"
    )
    z: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage z position"
    )


@pydantic.type(
    models.ElementStateModel,
    description="How one element of the instrument was set; only the slots its kind reads are ever filled",
)
class ElementState:
    element: strawberry.ID = strawberry.field(
        description="The element's id in the instrument"
    )
    kind: ElementKind | None = strawberry.field(
        default=None, description="The element's kind"
    )
    engaged: bool | None = strawberry.field(
        default=None, description="Whether it was in the beam"
    )
    pose: Pose3D | None = strawberry.field(
        default=None,
        description="Where an actuated element was; wins over its recorded pose",
    )
    settings: list[Setting] = strawberry.field(
        description="Vendor-specific named settings"
    )
    on: bool | None = strawberry.field(default=None, description="Emitting")
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Output power"
    )
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Emitted wavelength, for a tunable source"
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="Pulse repetition rate, for a tunable source"
    )
    intensity: float | None = strawberry.field(
        default=None, description="Relative intensity, 0-1"
    )
    open: bool | None = strawberry.field(default=None, description="Open")
    transmission: float | None = strawberry.field(
        default=None, description="Fraction let through, 0-1"
    )
    exposure: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Exposure, or a point detector's dwell"
    )
    gain: float | None = strawberry.field(default=None, description="Gain")
    offset: float | None = strawberry.field(default=None, description="Offset")
    voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="Detector voltage"
    )
    binning: int | None = strawberry.field(default=None, description="Binning")
    correction_collar: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Correction collar, as the coverslip thickness"
    )
    iris: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Objective iris diameter"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Focal length, for a zoom or tunable lens"
    )
    band: Spectrum | None = strawberry.field(
        default=None, description="Passband, for a tunable filter"
    )
    transmittance: float | None = strawberry.field(
        default=None, description="Transmittance, 0-1"
    )
    tilt_x: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Tilt about x"
    )
    tilt_y: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Tilt about y"
    )
    r_fraction: float | None = strawberry.field(
        default=None, description="Reflected fraction"
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Pinhole or aperture diameter"
    )
    angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Rotation of a polarizer or waveplate"
    )
    retardance: float | None = strawberry.field(
        default=None, description="Retardance in waves"
    )


@pydantic.type(
    models.EdgeBeamModel, description="The light on one edge of the instrument"
)
class EdgeBeam:
    edge: strawberry.ID = strawberry.field(
        description="The edge's id in the instrument"
    )
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Wavelength"
    )
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Power"
    )
    polarization: str | None = strawberry.field(
        default=None, description="Polarization"
    )
    mode_hint: str | None = strawberry.field(
        default=None, description="Mode, e.g. TEM00"
    )


@pydantic.type(models.ScanStateModel, description="How a point scanner swept")
class ScanState:
    dwell_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Pixel dwell time"
    )
    zoom: float | None = strawberry.field(default=None, description="Scan zoom")
    averaging: int | None = strawberry.field(
        default=None, description="Averages per line or frame"
    )
    bidirectional: bool | None = strawberry.field(
        default=None, description="Scanned both ways"
    )


@pydantic.type(
    models.ChannelSpectrumModel,
    description="What one channel excited and detected",
)
class ChannelSpectrum:
    excitation: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The excitation line or centre"
    )
    emission: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The detected emission centre"
    )
    detection: Spectrum | None = strawberry.field(
        default=None, description="The detected band"
    )


@pydantic.type(
    models.OptikitStateModel,
    description="The recorded microscope state: the instrument it names and how that was set at the moment of acquisition",
)
class OptikitStateGraph:
    instrument: str | None = strawberry.field(
        default=None, description="The instrument's ref (`sha256:<hex>`)"
    )
    elements: list[ElementState] = strawberry.field(
        description="How its elements were set"
    )
    beams: list[EdgeBeam] = strawberry.field(description="The light on its edges")
    stage: StageState | None = strawberry.field(
        default=None, description="Where the stage was"
    )
    focus: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The focus drive's position"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The environment temperature"
    )
    humidity: float | None = strawberry.field(
        default=None, description="Relative humidity, 0-1"
    )
    co2: float | None = strawberry.field(default=None, description="CO2 fraction, 0-1")
    scan: ScanState | None = strawberry.field(
        default=None, description="How a point scanner swept"
    )
    channel: ChannelSpectrum | None = strawberry.field(
        default=None, description="What this channel excited and detected"
    )
    devices: list[DeviceState] = strawberry.field(
        description="Other devices' named settings"
    )
