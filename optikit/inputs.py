"""GraphQL input types for the light path of a microscope, mirrored off the pydantic models."""

import strawberry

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
    SpectrumInput,
)
from mrkit.nucleus import Nucleus
from optikit.path import (
    CurveKind,
    PartScope,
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
