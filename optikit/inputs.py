"""GraphQL input types for the light path of a microscope, mirrored off the pydantic models."""

import strawberry
from strawberry.experimental import pydantic

from devicekit.inputs import BasisInput, SettingInput
from devicekit.models import DetectorMode, DetectorType
from devicekit.nominal import (
    Aberration,
    CoilType,
    ColumnPosition,
    ElectrodeType,
    EmitterType,
)
from kanne_server import scalars as kanne_scalars
from lightpath.inputs.types import (
    OpticalSurfaceInput,
    Pose3DInput,
    SpectrumInput,
)
from mrkit.nucleus import Nucleus
from optikit.path import (
    CurveKind,
    PartScope,
    PathElementKind,
    PathElementSubkind,
    StageStateModel,
    StatedBasis,
    StatedKind,
    StatedTrust,
)


@pydantic.input(
    StageStateModel,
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


# ---- Light path: flat on the wire, read into the strict members of `optikit.path` ----


@strawberry.input(
    description="Names a part. An app is held to `value` being unique within `scope`; the server adds which app from the login"
)
class PartIdentifierInput:
    scope: PartScope = strawberry.field(description="How much `value` names")
    value: str = strawberry.field(
        description="The serial number, article number or design name"
    )


@strawberry.input(
    description="What a piece is sold as. Only the fields its kind has: LASER and LAMP wavelength/bandwidth/pulseWidth/repetitionRate/tunable/lampType; LENS focalLength/numericalAperture/magnification; OBJECTIVE magnification/designTubeLength/numericalAperture/immersion/workingDistance; FILTER bands/material/thickness; BEAM_SPLITTER reflects; WAVEPLATE retardance; PHASE_PLATE retardance/vortexCharge; DISPERSER lineSpacing/freeSpectralRange; DETECTOR elements/modes/detectorType/pixelSize/rows; CCD and CAMERA pixelSize/width/height/modes/detectorType; the other kinds of an instrument's parts as their own inputs say; every kind basis"
)
class NominalInput:
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="A source's line, e.g. '488 nm'"
    )
    bandwidth: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="How broad a source is: the full width at half maximum",
    )
    pulse_width: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="How long a pulse is, of a laser that knows only one length, e.g. '650 ps'",
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None,
        description="How often a laser pulses that knows only one rate, e.g. '80 MHz'",
    )
    tunable: SpectrumInput | None = strawberry.field(
        default=None, description="The range a source can be tuned over"
    )
    lamp_type: str | None = strawberry.field(
        default=None, description="e.g. 'halogen', 'led'"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="A lens' focal length, of glass or an electron lens"
    )
    numerical_aperture: float | None = strawberry.field(
        default=None, description="Numerical aperture"
    )
    magnification: float | None = strawberry.field(
        default=None,
        description="An objective's engraved magnification, or a camera adapter's",
    )
    design_tube_length: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The tube lens an objective's magnification is engraved for, e.g. '200 mm'",
    )
    immersion: str | None = strawberry.field(
        default=None, description="The medium an objective is made for"
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Working distance"
    )
    bands: list[SpectrumInput] | None = strawberry.field(
        default=None, description="What a filter lets through"
    )
    reflects: float | None = strawberry.field(
        default=None, description="The fraction a splitter reflects, 0-1"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="A camera's or detector's physical pixel, unbinned"
    )
    width: int | None = strawberry.field(default=None, description="Pixels across")
    height: int | None = strawberry.field(default=None, description="Pixels down")
    retardance: float | None = strawberry.field(
        default=None,
        description="Retardance in waves: a waveplate's, or a phase ring's",
    )
    vortex_charge: int | None = strawberry.field(
        default=None,
        description="Turns of phase a vortex plate adds around the axis: 1 makes a doughnut beam",
    )
    line_spacing: kanne_scalars.Length | None = strawberry.field(
        default=None, description="From one line of a grating to the next"
    )
    free_spectral_range: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="After how much an etalon's spectrum repeats"
    )
    elements: int | None = strawberry.field(
        default=None,
        description="How many detectors are read as this one: 32 for an Airyscan",
    )
    modes: list[DetectorMode] | None = strawberry.field(
        default=None,
        description="The modes a detector or camera can work in. One: it can only ever work in that",
    )
    detector_type: DetectorType | None = strawberry.field(
        default=None,
        description="How a detector or camera turns what hits it into a signal",
    )
    rows: int | None = strawberry.field(
        default=None,
        description="How many rows of pixels a CT scanner's detector has",
    )
    material: str | None = strawberry.field(
        default=None,
        description="What an electron source's tip, an X-ray tube's anode or a filter's sheet is of, e.g. 'W'",
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="How thick a filter's sheet is",
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The diameter of an aperture's hole",
    )
    column: ColumnPosition | None = strawberry.field(
        default=None,
        description="Where in an electron column it acts, or for an aperture: which lens it belongs to",
    )
    emitter: EmitterType | None = strawberry.field(
        default=None,
        description="How an electron source frees its electrons",
    )
    energy_spread: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The width of the beam's energies, e.g. '0.7 eV'",
    )
    spherical_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="An electron lens's Cs, e.g. '2.7 mm'",
    )
    chromatic_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="An electron lens's Cc",
    )
    corrects: list[Aberration] | None = strawberry.field(
        default=None,
        description="What a corrector takes away",
    )
    in_column: bool | None = strawberry.field(
        default=None,
        description="Whether an energy filter is in the column, and not behind it",
    )
    species: str | None = strawberry.field(
        default=None,
        description="The ions a column sends, e.g. 'Ga'",
    )
    field_strength: kanne_scalars.MagneticFluxDensity | None = strawberry.field(
        default=None,
        description="A magnet's field, e.g. '3 T'",
    )
    bore: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="How wide a magnet's or a gantry's opening is",
    )
    max_amplitude: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The strongest gradient per axis, e.g. '45 mT/m'",
    )
    max_slew_rate: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="How fast a gradient rises, e.g. '200 T/m/s'",
    )
    coil_type: CoilType | None = strawberry.field(
        default=None,
        description="How a coil is built",
    )
    transmits: bool | None = strawberry.field(
        default=None,
        description="Whether a coil sends pulses. Null: not stated",
    )
    receives: bool | None = strawberry.field(
        default=None,
        description="Whether a coil hears echoes. Null: not stated",
    )
    channels: int | None = strawberry.field(
        default=None,
        description="How many channels a coil receives with",
    )
    nuclei: list[Nucleus] | None = strawberry.field(
        default=None,
        description="The nuclei a coil is tuned to",
    )
    electrode_type: ElectrodeType | None = strawberry.field(
        default=None,
        description="What sort of electrode it is",
    )
    resistance: kanne_scalars.ElectricalResistance | None = strawberry.field(
        default=None,
        description="An electrode's resistance in the bath, before it was sealed, e.g. '5 Mohm'",
    )
    contacts: int | None = strawberry.field(
        default=None,
        description="How many contacts an electrode has",
    )
    filling: str | None = strawberry.field(
        default=None,
        description="What a pipette is filled with, as the lab names it",
    )
    bits: int | None = strawberry.field(
        default=None,
        description="How finely a digitizer reads, e.g. 16",
    )
    max_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="How far a stage tilts, e.g. '70 deg'",
    )
    cryo: bool | None = strawberry.field(
        default=None,
        description="Whether a stage is cooled for frozen specimens. Null: not stated",
    )
    specs: list[SettingInput] | None = strawberry.field(
        default=None,
        description="What a CUSTOM part is sold as, under the maker's own names",
    )
    basis: list[BasisInput] | None = strawberry.field(
        default=None,
        description="How some of these are known. Those it does not name, the part or its maker says",
    )


@strawberry.input(description="When a detector counted, within each laser period")
class DetectorGateInput:
    delay: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="When it opens"
    )
    width: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it stays open"
    )


@strawberry.input(
    description="How an element was set. Only the fields its kind has: LASER and LAMP wavelength/power/intensity/repetitionRate/pulseWidth/pulseDelay; FILTER band/transmission; DETECTOR and CCD mode/exposure/gain/offset/voltage/binning/gate/deadTime/timeResolution; SCANNER zoom/dwellTime/averaging/bidirectional; OBJECTIVE focus/correctionCollar/iris; PINHOLE and APERTURE diameter/innerDiameter; POLARIZER and WAVEPLATE angle; MODULATOR transmission/period/angle/phase/frequency; STAGE position; SAMPLE temperature/humidity/co2; CUSTOM settings"
)
class ElementConfigInput:
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The wavelength emitted"
    )
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Output power, e.g. '20 mW'"
    )
    intensity: float | None = strawberry.field(
        default=None, description="Relative intensity, 0-1"
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="Pulse repetition rate"
    )
    pulse_width: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long each pulse is, e.g. '100 ps'"
    )
    pulse_delay: kanne_scalars.Duration | None = strawberry.field(
        default=None,
        description="When it fires, on the clock a detector's gate counts from",
    )
    band: SpectrumInput | None = strawberry.field(
        default=None, description="What a tunable filter let through"
    )
    transmission: float | None = strawberry.field(
        default=None, description="Fraction let through, 0-1"
    )
    mode: DetectorMode | None = strawberry.field(
        default=None,
        description="The mode a detector worked in, of those it has",
    )
    exposure: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Exposure"
    )
    gain: float | None = strawberry.field(default=None, description="Gain")
    offset: float | None = strawberry.field(default=None, description="Offset")
    voltage: kanne_scalars.ElectricPotential | None = strawberry.field(
        default=None, description="Detector voltage"
    )
    binning: int | None = strawberry.field(default=None, description="Binning")
    gate: DetectorGateInput | None = strawberry.field(
        default=None, description="When it counted, within each laser period"
    )
    dead_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it is blind after a photon"
    )
    time_resolution: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How finely a photon's arrival was timed (FLIM)"
    )
    zoom: float | None = strawberry.field(default=None, description="Scan zoom")
    dwell_time: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="Pixel dwell time"
    )
    averaging: int | None = strawberry.field(
        default=None, description="Averages per line or frame"
    )
    bidirectional: bool | None = strawberry.field(
        default=None, description="Scanned both ways"
    )
    focus: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The focus drive, when the objective moves. When the stage does, its `position.z`",
    )
    correction_collar: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Correction collar, as the coverslip thickness"
    )
    iris: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Objective iris diameter"
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Pinhole or aperture diameter"
    )
    inner_diameter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="Up to where a ring stop blocks the light: dark field, phase contrast",
    )
    angle: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="Rotation of a polarizer or waveplate, or of a modulator's stripes",
    )
    period: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="From one stripe of a modulator to the next, at the sample",
    )
    phase: kanne_scalars.Angle | None = strawberry.field(
        default=None,
        description="How far a modulator's stripes are shifted; 360 deg is one period",
    )
    frequency: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="How fast a modulator switches the beam"
    )
    position: StageStateInput | None = strawberry.field(
        default=None, description="Where the stage was, as it reads"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="Around the sample, e.g. '37 degC'"
    )
    humidity: float | None = strawberry.field(
        default=None, description="Relative humidity, 0-1"
    )
    co2: float | None = strawberry.field(default=None, description="CO2 fraction, 0-1")
    settings: list[SettingInput] | None = strawberry.field(
        default=None, description="Named settings of a CUSTOM element"
    )


@strawberry.input(
    description='One thing the light met. A turret, wheel or slider is a CHANGER, with the element it had in the beam as `active`; the stage is a STAGE that `holds` the sample. Alternatives that were not in the beam are left out. The member inputs annotated `@unionElementOf(union: "LightPathElementInput")` say which fields each kind reads'
)
class LightPathElementInput:
    id: strawberry.ID = strawberry.field(description="Unique within the path")
    kind: PathElementKind = strawberry.field(description="How it acts on the light")
    label: str | None = strawberry.field(default=None, description="Its display name")
    behaviour: str | None = strawberry.field(
        default=None,
        description="The vendor's own kind, prefixed: 'nikon/filter-turret'",
    )
    identifiers: list[PartIdentifierInput] = strawberry.field(
        default_factory=list, description="Which part it is, as far as the file says"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where it sat, in the microscope's frame"
    )
    nominal: NominalInput | None = strawberry.field(
        default=None,
        description="What it is sold as. Goes to its part when an identifier names one (PRODUCT before UNIT), and stays on the path otherwise",
    )
    config: ElementConfigInput | None = strawberry.field(
        default=None, description="How it was set"
    )
    subkind: PathElementSubkind | None = strawberry.field(
        default=None, description="(MODULATOR) What sort of it; null when not stated"
    )
    custom_kind: str | None = strawberry.field(
        default=None, description="(CUSTOM) What it is"
    )
    slot: str | None = strawberry.field(
        default=None, description="(CHANGER) The slot it was at"
    )
    active: "LightPathElementInput | None" = strawberry.field(
        default=None, description="(CHANGER) What that slot had in the beam"
    )
    empty: bool | None = strawberry.field(
        default=None,
        description="(CHANGER) The slot was empty. Neither this nor `active`: not known",
    )
    holds: "LightPathElementInput | None" = strawberry.field(
        default=None, description="(STAGE) The SAMPLE on it"
    )
    slots: "list[ChangerSlotInput] | None" = strawberry.field(
        default=None,
        description="(CHANGER) Every slot the dataset used, instead of `slot`, `active` and `empty`. Only in `recordedWith`: which slot, when, is a fact",
    )


@strawberry.input(description="One slot of a turret, wheel or slider")
class ChangerSlotInput:
    name: str = strawberry.field(description="What the machine calls it")
    holds: LightPathElementInput | None = strawberry.field(
        default=None, description="What is in it. Leave it out for an empty slot"
    )


@strawberry.input(
    description='A value the machine states and the path can be calculated to: kept beside the calculation, never as fact. The member inputs annotated `@unionElementOf(union: "StatedValueInput")` say which fields each kind reads'
)
class StatedValueInput:
    kind: StatedKind = strawberry.field(
        description="What is stated, and which fields are read: PIXEL_SIZE detector/x/y; PINHOLE_AIRY pinhole/airy/wavelength"
    )
    trust: StatedTrust = strawberry.field(
        default=StatedTrust.SUGGESTION,
        description="Whether it wins over the calculated value",
    )
    basis: StatedBasis | None = strawberry.field(
        default=None, description="How the machine came by it; null when unknown"
    )
    detector: strawberry.ID | None = strawberry.field(
        default=None, description="The detector whose pixel it is"
    )
    x: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The pixel along x, at the sample"
    )
    y: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The pixel along y; null when square"
    )
    pinhole: strawberry.ID | None = strawberry.field(
        default=None, description="The pinhole"
    )
    airy: float | None = strawberry.field(
        default=None, description="Its diameter in Airy units"
    )
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The wavelength those Airy units are for"
    )


# ---- What a part adds ----


@strawberry.input(description="One point of a measured curve")
class CurvePointInput:
    wavelength: kanne_scalars.Length = strawberry.field(description="Where")
    value: float = strawberry.field(description="How much, usually 0-1")


@strawberry.input(
    description='Something over wavelength. Only the fields its kind has: BANDS bands; LONG_PASS and SHORT_PASS edge; TABLE points. The member inputs annotated `@unionElementOf(union: "OpticalCurveInput")` say the same'
)
class OpticalCurveInput:
    kind: CurveKind = strawberry.field(description="How the curve is given")
    bands: list[SpectrumInput] | None = strawberry.field(
        default=None, description="(BANDS) Where it is 1"
    )
    edge: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LONG_PASS, SHORT_PASS) Where it turns"
    )
    points: list[CurvePointInput] | None = strawberry.field(
        default=None, description="(TABLE) The measured points"
    )


@strawberry.input(
    description="What a simulation needs of a part: its surfaces, and what it does over wavelength"
)
class PartOpticsInput:
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="Its prescription, in the order light meets it"
    )
    transmission: OpticalCurveInput | None = strawberry.field(
        default=None, description="What it lets through"
    )
    reflection: OpticalCurveInput | None = strawberry.field(
        default=None, description="What it reflects"
    )
    sensitivity: OpticalCurveInput | None = strawberry.field(
        default=None, description="What a detector sees"
    )
    emission: OpticalCurveInput | None = strawberry.field(
        default=None, description="What a source emits"
    )
