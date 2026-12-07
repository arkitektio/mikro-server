"""GraphQL input types for a recorded microscope state, mirrored off the pydantic models."""

import strawberry
from pydantic import model_validator
from strawberry.experimental import pydantic

from devicekit.inputs import DeviceStateInput, SettingInput
from kanne_server import scalars as kanne_scalars
from lightpath.inputs.models import LightpathGraphInputModel
from lightpath.inputs.types import InstrumentInput, Pose3DInput, SpectrumInput
from optikit import models


class OptikitStateInputModel(models.OptikitStateModel):
    """A state as sent: it may carry its instrument inline instead of by ref."""

    instrument_graph: LightpathGraphInputModel | None = None

    @model_validator(mode="after")
    def _names_its_instrument(self) -> "OptikitStateInputModel":
        if self.instrument is not None and self.instrument_graph is not None:
            raise ValueError(
                "Name the instrument once: `instrument` (its ref) or `instrumentGraph`, not both."
            )
        if (self.elements or self.beams) and (
            self.instrument is None and self.instrument_graph is None
        ):
            raise ValueError(
                "`elements` and `beams` name parts of an instrument, so the state must name it: set `instrument` or `instrumentGraph`."
            )
        return self


@pydantic.input(
    models.StageStateModel,
    description="Where the stage was, per axis, as physical lengths (e.g. '100.5 um')",
)
class StageStateInput:
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage x position, e.g. '100.5 um'"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage y position"
    )
    z: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The stage z position"
    )


@pydantic.input(
    models.ElementStateModel,
    description="How one element of the instrument was set. Besides `engaged`, `pose` and `settings`, only the slots its kind reads: LASER on/power/wavelength/repetitionRate; LAMP on/intensity; OTHER_SOURCE on/intensity/power/wavelength; SHUTTER open/transmission; DETECTOR exposure/gain/offset/voltage; CCD exposure/gain/offset/binning; OBJECTIVE correctionCollar/iris; LENS focalLength; FILTER band/transmittance; MIRROR tiltX/tiltY; BEAM_SPLITTER rFraction; PINHOLE and APERTURE diameter; POLARIZER angle; WAVEPLATE angle/retardance",
)
class ElementStateInput:
    element: strawberry.ID = strawberry.field(
        description="The element's id in the instrument"
    )
    engaged: bool | None = strawberry.field(
        default=None,
        description="Whether it was in the beam: a turret slot selected, a slider in, a flip mirror up",
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None,
        description="Where an actuated element was, in the instrument's frame; wins over its recorded pose",
    )
    settings: list[SettingInput] = strawberry.field(
        default_factory=list, description="Vendor-specific named settings"
    )
    on: bool | None = strawberry.field(default=None, description="Emitting")
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Output power, e.g. '20 mW'"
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
        default=None, description="Fraction let through, 0-1 (AOTF, EOM, Pockels)"
    )
    exposure: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Exposure, or a point detector's dwell"
    )
    gain: float | None = strawberry.field(default=None, description="Gain")
    offset: float | None = strawberry.field(default=None, description="Offset")
    voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="Detector voltage, e.g. a PMT's '650 V'"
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
    band: SpectrumInput | None = strawberry.field(
        default=None, description="Passband, for a tunable filter"
    )
    transmittance: float | None = strawberry.field(
        default=None, description="Transmittance, 0-1, for a variable ND"
    )
    tilt_x: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Tilt about x, for a galvo or steering mirror"
    )
    tilt_y: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Tilt about y"
    )
    r_fraction: float | None = strawberry.field(
        default=None, description="Reflected fraction, for a variable splitter"
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Pinhole or aperture diameter"
    )
    angle: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="Rotation of a polarizer or waveplate"
    )
    retardance: float | None = strawberry.field(
        default=None, description="Retardance in waves, for a variable retarder"
    )


@pydantic.input(
    models.EdgeBeamModel, description="The light on one edge of the instrument"
)
class EdgeBeamInput:
    edge: strawberry.ID = strawberry.field(
        description="The edge's id in the instrument"
    )
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Wavelength, e.g. '488 nm'"
    )
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Power, e.g. '20 mW'"
    )
    polarization: str | None = strawberry.field(
        default=None, description="Polarization"
    )
    mode_hint: str | None = strawberry.field(
        default=None, description="Mode, e.g. TEM00"
    )


@pydantic.input(models.ScanStateModel, description="How a point scanner swept")
class ScanStateInput:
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


@pydantic.input(
    models.ChannelSpectrumModel,
    description="What one channel excited and detected, written on its `{c: i}` anchor",
)
class ChannelSpectrumInput:
    excitation: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The excitation line or centre, e.g. '488 nm'"
    )
    emission: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The detected emission centre, e.g. '525 nm'"
    )
    detection: SpectrumInput | None = strawberry.field(
        default=None, description="The detected band"
    )


@pydantic.input(
    OptikitStateInputModel,
    description="The recorded microscope state: which instrument (by ref, or inline to be stored by its content), how its elements were set, and the facts every microscope has",
)
class OptikitStateInput:
    instrument: str | None = strawberry.field(
        default=None,
        description="The instrument, by its ref (`sha256:<hex>`, from `ensureInstrument`)",
    )
    instrument_graph: InstrumentInput | None = strawberry.field(
        default=None,
        description="The instrument inline: stored once by its content, as `ensureInstrument` would",
    )
    elements: list[ElementStateInput] = strawberry.field(
        default_factory=list, description="How its elements were set"
    )
    beams: list[EdgeBeamInput] = strawberry.field(
        default_factory=list, description="The light on its edges"
    )
    stage: StageStateInput | None = strawberry.field(
        default=None, description="Where the stage was"
    )
    focus: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The focus drive's position"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="The environment temperature, e.g. '37 degC'"
    )
    humidity: float | None = strawberry.field(
        default=None, description="Relative humidity, 0-1"
    )
    co2: float | None = strawberry.field(default=None, description="CO2 fraction, 0-1")
    scan: ScanStateInput | None = strawberry.field(
        default=None, description="How a point scanner swept"
    )
    channel: ChannelSpectrumInput | None = strawberry.field(
        default=None, description="What this channel excited and detected"
    )
    devices: list[DeviceStateInput] = strawberry.field(
        default_factory=list, description="Other devices' named settings"
    )
