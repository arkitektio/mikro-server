"""GraphQL output types of a light path: flat, as it is sent. Built from the pydantic members."""

from typing import Any

import strawberry

from devicekit.models import DetectorMode, DetectorType
from devicekit.nominal import (
    Aberration,
    CoilType,
    ColumnPosition,
    ElectrodeType,
    EmitterType,
)
from devicekit.types import Basis, Setting
from kanne_server import scalars as kanne_scalars
from lightpath.objects.types import OpticalSurface, Pose3D, Spectrum
from mrkit.nucleus import Nucleus
from optikit.imaging import Derived, DerivedSource, ImagingModel
from optikit.path import (
    CurveKind,
    LightPathModel,
    LightRole,
    OpticsModel,
    PartScope,
    PathElementKind,
    PathElementSubkind,
    PathVia,
    StatedBasis,
    StatedKind,
    StatedTrust,
    held_by,
)
from optikit.types import StageState


@strawberry.type(
    description="Names a part: `app` is held to `value` being unique within `scope`"
)
class PartIdentifier:
    app: str = strawberry.field(description="The app whose name it is")
    scope: PartScope = strawberry.field(description="How much `value` names")
    value: str = strawberry.field(
        description="The serial number, article number or design name"
    )


@strawberry.type(
    description="What a piece is sold as; only the fields its kind has are ever filled"
)
class Nominal:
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
    tunable: Spectrum | None = strawberry.field(
        default=None, description="The range a source can be tuned over"
    )
    lamp_type: str | None = strawberry.field(
        default=None, description="e.g. 'halogen', 'led'"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="A lens' focal length"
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
    bands: list[Spectrum] | None = strawberry.field(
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
    specs: list[Setting] | None = strawberry.field(
        default=None,
        description="What a CUSTOM part is sold as, under the maker's own names",
    )
    basis: list[Basis] | None = strawberry.field(
        default=None,
        description="How some of these are known. Those it does not name, the part or its maker says",
    )


@strawberry.type(description="When a detector counted, within each laser period")
class DetectorGate:
    delay: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="When it opens"
    )
    width: kanne_scalars.Duration | None = strawberry.field(
        default=None, description="How long it stays open"
    )


@strawberry.type(
    description="How an element was set; only the fields its kind has are ever filled"
)
class ElementConfig:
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
    band: Spectrum | None = strawberry.field(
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
    gate: DetectorGate | None = strawberry.field(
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
    position: StageState | None = strawberry.field(
        default=None, description="Where the stage was, as it reads"
    )
    temperature: kanne_scalars.Temperature | None = strawberry.field(
        default=None, description="Around the sample, e.g. '37 degC'"
    )
    humidity: float | None = strawberry.field(
        default=None, description="Relative humidity, 0-1"
    )
    co2: float | None = strawberry.field(default=None, description="CO2 fraction, 0-1")
    settings: list[Setting] | None = strawberry.field(
        default=None, description="Named settings of a CUSTOM element"
    )


@strawberry.type(description="One thing the light met")
class LightPathElement:
    id: strawberry.ID = strawberry.field(description="Unique within the path")
    kind: PathElementKind = strawberry.field(description="How it acts on the light")
    label: str | None = strawberry.field(description="Its display name")
    behaviour: str | None = strawberry.field(description="The vendor's own kind")
    identifiers: list[PartIdentifier] = strawberry.field(
        description="Which part it is, by `app`, `scope` and `key`"
    )
    pose: Pose3D | None = strawberry.field(
        description="Where it sat, in the microscope's frame"
    )
    nominal: Nominal | None = strawberry.field(
        description="What it is sold as: from its part, else as the file said"
    )
    config: ElementConfig | None = strawberry.field(description="How it was set")
    subkind: PathElementSubkind | None = strawberry.field(
        description="(MODULATOR) What sort of it; null when not stated"
    )
    custom_kind: str | None = strawberry.field(description="(CUSTOM) What it is")
    slot: str | None = strawberry.field(description="(CHANGER) The slot it was at")
    active: "LightPathElement | None" = strawberry.field(
        description="(CHANGER) What that slot had in the beam"
    )
    empty: bool = strawberry.field(description="(CHANGER) The slot was empty")
    holds: "LightPathElement | None" = strawberry.field(
        description="(STAGE) The sample on it"
    )
    slots: "list[ChangerSlot] | None" = strawberry.field(
        default=None,
        description="(CHANGER) Every slot the dataset used, in `Recording.lightPath`. Null at a position: `slot` and `active` say which",
    )


@strawberry.type(description="One slot of a turret, wheel or slider")
class ChangerSlot:
    name: str = strawberry.field(description="What the machine calls it")
    holds: LightPathElement | None = strawberry.field(
        description="What is in it; null for an empty slot"
    )


@strawberry.type(description="Light going from one element of the path to the next")
class LightPathEdge:
    source: strawberry.ID = strawberry.field(description="Where it came from")
    target: strawberry.ID = strawberry.field(description="Where it went")
    roles: list[LightRole] = strawberry.field(description="What this light is for")
    photons: int | None = strawberry.field(
        description="How many photons the sample absorbs at once: 2 for two-photon"
    )
    via: PathVia | None = strawberry.field(description="How it left the source")
    distance: kanne_scalars.Length | None = strawberry.field(description="How far")
    focused: bool = strawberry.field(description="As far as focusing put it")
    medium: str | None = strawberry.field(description="What it went through")
    field: kanne_scalars.Length | None = strawberry.field(
        description="How wide it lights the sample"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        description="How thick a sheet it lights the sample with"
    )
    incidence: kanne_scalars.Angle | None = strawberry.field(
        description="At what angle to the optical axis it arrived, in `medium`"
    )


@strawberry.type(
    description="A value the machine stated and the path can be calculated to"
)
class StatedValue:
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


@strawberry.type(
    description="What the light of an image went through, and how each piece was set"
)
class LightPath:
    identifiers: list[PartIdentifier] = strawberry.field(
        description="Which microscope: its serial, its design"
    )
    elements: list[LightPathElement] = strawberry.field(
        description="What the light met"
    )
    edges: list[LightPathEdge] = strawberry.field(description="Which way it went")
    stated: list[StatedValue] = strawberry.field(
        description="What the machine said it comes to"
    )


@strawberry.type(description="One answer, and where it came from")
class DerivedNumber:
    value: float = strawberry.field(description="The value")
    source: DerivedSource = strawberry.field(description="Where it came from")
    missing: list[str] = strawberry.field(
        description="What was not stated, or only assumed, and could change it; empty when complete"
    )


@strawberry.type(description="One answer, and where it came from")
class DerivedLength:
    value: kanne_scalars.Length = strawberry.field(description="The value")
    source: DerivedSource = strawberry.field(description="Where it came from")
    missing: list[str] = strawberry.field(
        description="What was not stated, or only assumed, and could change it; empty when complete"
    )


@strawberry.type(
    description="What one detector saw, calculated on reading. Every answer there is, the one to trust first; none when nothing says"
)
class Imaging:
    detector: strawberry.ID = strawberry.field(description="The detector's element id")
    magnification: list[DerivedNumber] = strawberry.field(
        description="From the sample to a camera, adapters and extra zoom included"
    )
    pixel_at_sample: list[DerivedLength] = strawberry.field(
        description="One pixel, at the sample"
    )
    numerical_aperture: list[DerivedNumber] = strawberry.field(
        description="The objective's, or that of the lens used as one"
    )
    resolution: list[DerivedLength] = strawberry.field(
        description="The Rayleigh limit at the middle of the detected band"
    )
    scan_magnification: list[DerivedNumber] = strawberry.field(
        description="From the intermediate image to a confocal's pinhole"
    )
    contradicts: bool = strawberry.field(
        description="Whether two answers are more than 5 % apart: something stated is wrong or missing"
    )


@strawberry.type(
    description="What a changer had in the beam in other images of the same microscope. Seen, not installed: slots nobody used are unknown"
)
class SeenSlot:
    slot: str | None = strawberry.field(description="The slot")
    active: LightPathElement | None = strawberry.field(
        description="What it had in the beam; null for an empty slot"
    )
    dataset_count: int = strawberry.field(description="In how many array datasets")


@strawberry.type(description="One point of a measured curve")
class CurvePoint:
    wavelength: kanne_scalars.Length = strawberry.field(description="Where")
    value: float = strawberry.field(description="How much, usually 0-1")


@strawberry.type(description="Something over wavelength")
class OpticalCurve:
    kind: CurveKind = strawberry.field(description="How the curve is given")
    bands: list[Spectrum] | None = strawberry.field(
        default=None, description="(BANDS) Where it is 1"
    )
    edge: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LONG_PASS, SHORT_PASS) Where it turns"
    )
    points: list[CurvePoint] | None = strawberry.field(
        default=None, description="(TABLE) The measured points"
    )


@strawberry.type(
    description="What a simulation needs of a part: its surfaces, and what it does over wavelength"
)
class PartOptics:
    surfaces: list[OpticalSurface] = strawberry.field(
        description="Its prescription, in the order light meets it"
    )
    transmission: OpticalCurve | None = strawberry.field(
        description="What it lets through"
    )
    reflection: OpticalCurve | None = strawberry.field(description="What it reflects")
    sensitivity: OpticalCurve | None = strawberry.field(
        description="What a detector sees"
    )
    emission: OpticalCurve | None = strawberry.field(description="What a source emits")


def nominal(member: Any) -> Nominal | None:  # noqa: ANN401 -- any member of NOMINAL_BY_KIND
    return None if member is None else Nominal(**dict(member))


def element(member: Any) -> LightPathElement:  # noqa: ANN401 -- any member of Element
    config = getattr(member, "config", None)
    held = held_by(member)
    inner = None if held is None else element(held)
    changer = member.kind == PathElementKind.CHANGER
    return LightPathElement(
        id=member.id,
        kind=member.kind,
        label=member.label,
        behaviour=member.behaviour,
        identifiers=member.identifiers,
        pose=member.pose,
        nominal=nominal(getattr(member, "nominal", None)),
        config=None if config is None else ElementConfig(**dict(config)),
        subkind=getattr(member, "subkind", None),
        custom_kind=getattr(member, "custom_kind", None),
        slot=getattr(member, "slot", None),
        active=inner if changer else None,
        empty=getattr(member, "empty", False),
        holds=None if changer else inner,
        slots=None
        if getattr(member, "slots", None) is None
        else [
            ChangerSlot(name=s.name, holds=element(s.holds) if s.holds else None)
            for s in member.slots
        ],
    )


def light_path(path: LightPathModel) -> LightPath:
    return LightPath(
        identifiers=path.identifiers,  # pyright: ignore[reportArgumentType]
        elements=[element(member) for member in path.elements],
        edges=path.edges,  # pyright: ignore[reportArgumentType]
        stated=[StatedValue(**dict(stated)) for stated in path.stated],
    )


def _numbers(answers: list[Derived]) -> list[DerivedNumber]:
    return [
        DerivedNumber(value=a.value, source=a.source, missing=a.missing)
        for a in answers
    ]


def _lengths(answers: list[Derived]) -> list[DerivedLength]:
    return [
        DerivedLength(value=round(a.value), source=a.source, missing=a.missing)  # pyright: ignore[reportArgumentType]
        for a in answers
    ]


def imaging(result: ImagingModel) -> Imaging:
    return Imaging(
        detector=strawberry.ID(result.detector),
        magnification=_numbers(result.magnification),
        pixel_at_sample=_lengths(result.pixel_at_sample),
        numerical_aperture=_numbers(result.numerical_aperture),
        resolution=_lengths(result.resolution),
        scan_magnification=_numbers(result.scan_magnification),
        contradicts=result.contradicts,
    )


def _curve(curve: Any) -> OpticalCurve | None:  # noqa: ANN401 -- any member of Curve
    return None if curve is None else OpticalCurve(**dict(curve))


def optics(model: OpticsModel) -> PartOptics:
    return PartOptics(
        surfaces=model.surfaces,  # pyright: ignore[reportArgumentType]
        transmission=_curve(model.transmission),
        reflection=_curve(model.reflection),
        sensitivity=_curve(model.sensitivity),
        emission=_curve(model.emission),
    )
