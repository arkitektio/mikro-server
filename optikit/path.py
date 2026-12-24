"""A light path: what the light of one image went through, and how each piece was set.

The path says what happened, a part (:class:`core.models.Part`) what a thing is. Only
elements the light met are in it; a turret or wheel names the one it had in the beam.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from enum import Enum
from typing import Annotated, Any, Literal, get_args

import strawberry
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PrivateAttr,
    TypeAdapter,
    field_validator,
    model_validator,
)

from devicekit.known import Grounded
from devicekit.models import DetectorMode, DetectorType, SettingModel, canonical
from kanne_server import quantities
from lightpath.objects.models import Pose3DModel, SpectrumModel, Surfaces

Fraction = Annotated[float, Field(ge=0, le=1)]
Positive = Annotated[float, Field(gt=0)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- Which part it is ----


@strawberry.enum(
    description="How much one identifier names. UNIT: One physical piece, by its serial or device id. PRODUCT: A model anyone can buy, by its article number. SCHEMATIC: A design, with its version"
)
class PartScope(str, Enum):
    UNIT = "UNIT"
    PRODUCT = "PRODUCT"
    SCHEMATIC = "SCHEMATIC"


class IdentifierModel(_Model):
    """Names a part. `app` guarantees `value` is unique; the server fills it from the login."""

    scope: PartScope
    value: str = Field(min_length=1)
    app: str = ""


# ---- Nominal: what a piece is sold as ----

#: The modes a detector can work in. One: it can only ever work in that.
Modes = Annotated[list[DetectorMode], Field(min_length=1)]


class _Nominal(Grounded):
    model_config = ConfigDict(extra="forbid")


class SourceNominal(_Nominal):
    wavelength: quantities.Length | None = None
    bandwidth: quantities.Length | None = None  # full width at half maximum
    pulse_width: quantities.Duration | None = None  # of a laser that has only one
    repetition_rate: quantities.Frequency | None = None
    tunable: SpectrumModel | None = None
    lamp_type: str | None = None


class LensNominal(_Nominal):
    focal_length: quantities.Length | None = None
    numerical_aperture: Positive | None = None
    magnification: Positive | None = None  # a camera adapter: 0.7


class ObjectiveNominal(_Nominal):
    magnification: Positive | None = None  # engraved
    design_tube_length: quantities.Length | None = None
    numerical_aperture: Positive | None = None
    immersion: str | None = None
    working_distance: quantities.Length | None = None


class FilterNominal(_Nominal):
    bands: list[SpectrumModel] | None = None
    material: str | None = None  # 'Al', 'Cu': a sheet X-rays go through
    thickness: quantities.Length | None = None


class SplitterNominal(_Nominal):
    reflects: Fraction | None = None


class CameraNominal(_Nominal):
    pixel_size: quantities.Length | None = None
    width: int | None = None
    height: int | None = None
    modes: Modes | None = None
    detector_type: DetectorType | None = None


class DetectorNominal(_Nominal):
    elements: Annotated[int, Field(ge=1)] | None = None  # 32: an Airyscan
    modes: Modes | None = None
    detector_type: DetectorType | None = None
    pixel_size: quantities.Length | None = None  # physical, of one with pixels
    rows: Annotated[int, Field(ge=1)] | None = None  # 64: of a CT scanner's


class WaveplateNominal(_Nominal):
    retardance: float | None = None  # waves


class PhasePlateNominal(_Nominal):
    retardance: float | None = None  # waves: a phase ring's
    vortex_charge: int | None = None  # turns of phase around the axis: a doughnut beam


class DisperserNominal(_Nominal):
    line_spacing: quantities.Length | None = None  # a grating's
    free_spectral_range: quantities.Frequency | None = None  # an etalon's


# ---- Config: how it was set ----


class SourceConfig(_Model):
    wavelength: quantities.Length | None = None  # emitted
    power: quantities.Power | None = None
    intensity: Fraction | None = None
    repetition_rate: quantities.Frequency | None = None
    pulse_width: quantities.Duration | None = None
    pulse_delay: quantities.Duration | None = None  # against the clock gates count from


class FilterConfig(_Model):
    band: SpectrumModel | None = None  # a tunable filter's
    transmission: Fraction | None = None


class GateModel(_Model):
    """When a detector counted, within each laser period."""

    delay: quantities.Duration | None = None
    width: quantities.Duration | None = None


class DetectorConfig(_Model):
    mode: DetectorMode | None = None
    exposure: quantities.Duration | None = None
    gain: float | None = None
    offset: float | None = None
    voltage: quantities.ElectricPotential | None = None
    binning: Annotated[int, Field(ge=1)] | None = None
    gate: GateModel | None = None
    dead_time: quantities.Duration | None = None  # blind after each photon
    time_resolution: quantities.Duration | None = None  # of a photon's arrival: FLIM


class ScannerConfig(_Model):
    zoom: Positive | None = None
    dwell_time: quantities.Duration | None = None
    averaging: int | None = None
    bidirectional: bool | None = None


class ObjectiveConfig(_Model):
    focus: quantities.Length | None = None  # when the objective moves, not the stage
    correction_collar: quantities.Length | None = None
    iris: quantities.Length | None = None


class ApertureConfig(_Model):
    diameter: quantities.Length | None = None
    inner_diameter: quantities.Length | None = None  # blocked up to here: a ring

    @model_validator(mode="after")
    def _is_a_ring(self) -> ApertureConfig:
        if (
            self.diameter
            and self.inner_diameter
            and self.inner_diameter >= self.diameter
        ):
            raise ValueError(
                "An aperture's `innerDiameter` is smaller than its `diameter`."
            )
        return self


class ModulatorConfig(_Model):
    period: quantities.Length | None = None  # of its stripes, at the sample
    angle: quantities.Angle | None = None  # which way they run
    phase: quantities.Angle | None = None  # how far they are shifted: 360 deg, a period
    frequency: quantities.Frequency | None = None  # how fast it switches the beam
    transmission: Fraction | None = (
        None  # how far it dims the beam: an AOTF's, a Pockels cell's
    )


class RotationConfig(_Model):
    angle: quantities.Angle | None = None


class StageStateModel(_Model):
    """Where the stage was, per axis, as physical lengths."""

    x: quantities.Length | None = None
    y: quantities.Length | None = None
    z: quantities.Length | None = None


class StageConfig(_Model):
    position: StageStateModel | None = None  # as the stage reads it; not its pose


class SampleConfig(_Model):
    temperature: quantities.Temperature | None = None
    humidity: Fraction | None = None
    co2: Fraction | None = None


class CustomConfig(_Model):
    settings: list[SettingModel] | None = None


#: Settings that decide which way the light goes, so they are part of the content.
ROUTING = frozenset({"wavelength", "band"})


# ---- Elements ----


@strawberry.enum(description="How an element acts on the light")
class PathElementKind(str, Enum):
    LASER = "LASER"
    LAMP = "LAMP"
    LENS = "LENS"
    OBJECTIVE = "OBJECTIVE"
    MIRROR = "MIRROR"
    BEAM_SPLITTER = "BEAM_SPLITTER"
    FILTER = "FILTER"
    SCANNER = "SCANNER"
    PINHOLE = "PINHOLE"
    APERTURE = "APERTURE"
    POLARIZER = "POLARIZER"
    WAVEPLATE = "WAVEPLATE"
    PHASE_PLATE = "PHASE_PLATE"
    MODULATOR = "MODULATOR"
    DISPERSER = "DISPERSER"
    DETECTOR = "DETECTOR"
    CCD = "CCD"
    SAMPLE = "SAMPLE"
    STAGE = "STAGE"
    CHANGER = "CHANGER"
    CUSTOM = "CUSTOM"


@strawberry.enum(
    description="What sort of its kind an element is. A MODULATOR's: SLM: A spatial light modulator, which shapes phase or polarization by pixel. DMD: A digital micromirror device, which switches light by pixel. DEFORMABLE_MIRROR: Bends the wavefront, as adaptive optics do. AOM: Acousto-optic: switches, dims or shifts a beam. EOM: Electro-optic: turns phase or polarization fast, a Pockels cell. GRATING: Projects stripes, as in structured illumination"
)
class PathElementSubkind(str, Enum):
    SLM = "SLM"
    DMD = "DMD"
    DEFORMABLE_MIRROR = "DEFORMABLE_MIRROR"
    AOM = "AOM"
    EOM = "EOM"
    GRATING = "GRATING"


class _Element(_Model):
    id: str = Field(min_length=1)
    label: str | None = None
    behaviour: str | None = None  # the vendor's own kind: "nikon/filter-turret"
    identifiers: list[IdentifierModel] = Field(default_factory=list)
    pose: Pose3DModel | None = None


# `nominal` stays on an element only when no part holds it (`core.logic.light_path`).
class Laser(_Element):
    kind: Literal[PathElementKind.LASER] = PathElementKind.LASER
    nominal: SourceNominal | None = None
    config: SourceConfig | None = None


class Lamp(_Element):
    kind: Literal[PathElementKind.LAMP] = PathElementKind.LAMP
    nominal: SourceNominal | None = None
    config: SourceConfig | None = None


class Lens(_Element):
    kind: Literal[PathElementKind.LENS] = PathElementKind.LENS
    nominal: LensNominal | None = None


class Objective(_Element):
    kind: Literal[PathElementKind.OBJECTIVE] = PathElementKind.OBJECTIVE
    nominal: ObjectiveNominal | None = None
    config: ObjectiveConfig | None = None


class Mirror(_Element):
    kind: Literal[PathElementKind.MIRROR] = PathElementKind.MIRROR


class BeamSplitter(_Element):
    kind: Literal[PathElementKind.BEAM_SPLITTER] = PathElementKind.BEAM_SPLITTER
    nominal: SplitterNominal | None = None


class Filter(_Element):
    kind: Literal[PathElementKind.FILTER] = PathElementKind.FILTER
    nominal: FilterNominal | None = None
    config: FilterConfig | None = None


class Scanner(_Element):
    kind: Literal[PathElementKind.SCANNER] = PathElementKind.SCANNER
    config: ScannerConfig | None = None


class Pinhole(_Element):
    kind: Literal[PathElementKind.PINHOLE] = PathElementKind.PINHOLE
    config: ApertureConfig | None = None


class Aperture(_Element):
    kind: Literal[PathElementKind.APERTURE] = PathElementKind.APERTURE
    config: ApertureConfig | None = None


class Polarizer(_Element):
    kind: Literal[PathElementKind.POLARIZER] = PathElementKind.POLARIZER
    config: RotationConfig | None = None


class Waveplate(_Element):
    kind: Literal[PathElementKind.WAVEPLATE] = PathElementKind.WAVEPLATE
    nominal: WaveplateNominal | None = None
    config: RotationConfig | None = None


class PhasePlate(_Element):
    """Glass that shifts part of the light's phase, always the same: a phase ring, a vortex plate."""

    kind: Literal[PathElementKind.PHASE_PLATE] = PathElementKind.PHASE_PLATE
    nominal: PhasePlateNominal | None = None


class Modulator(_Element):
    """A device that shapes a beam as it is told to, in space or time."""

    kind: Literal[PathElementKind.MODULATOR] = PathElementKind.MODULATOR
    subkind: PathElementSubkind | None = None  # None: not stated
    config: ModulatorConfig | None = None


class Disperser(_Element):
    """Spreads light by its wavelength: a prism, a spectrometer's grating, a VIPA."""

    kind: Literal[PathElementKind.DISPERSER] = PathElementKind.DISPERSER
    nominal: DisperserNominal | None = None


class Detector(_Element):
    """A point detector: a PMT, a HyD, or a small array read as one."""

    kind: Literal[PathElementKind.DETECTOR] = PathElementKind.DETECTOR
    nominal: DetectorNominal | None = None
    config: DetectorConfig | None = None


class Camera(_Element):
    kind: Literal[PathElementKind.CCD] = PathElementKind.CCD
    nominal: CameraNominal | None = None
    config: DetectorConfig | None = None


class Sample(_Element):
    kind: Literal[PathElementKind.SAMPLE] = PathElementKind.SAMPLE
    config: SampleConfig | None = None


class Stage(_Element):
    """Stands in the path for the sample it holds."""

    kind: Literal[PathElementKind.STAGE] = PathElementKind.STAGE
    holds: Sample | None = None
    config: StageConfig | None = None


class Custom(_Element):
    kind: Literal[PathElementKind.CUSTOM] = PathElementKind.CUSTOM
    custom_kind: str = Field(min_length=1)
    config: CustomConfig | None = None


class ChangerSlot(_Model):
    """One slot of a changer, and what is in it. Nothing: an empty slot."""

    name: str = Field(min_length=1)
    holds: Element | None = None


class Changer(_Element):
    """A turret, wheel or slider: stands in the path for what it had in the beam."""

    kind: Literal[PathElementKind.CHANGER] = PathElementKind.CHANGER
    slot: str | None = None
    active: Element | None = None
    empty: bool = False  # an empty slot; neither: not stated
    # Of a dataset's `recordedWith`: every slot it used. Which one, when, is a fact.
    slots: list[ChangerSlot] | None = None

    @model_validator(mode="after")
    def _one_answer(self) -> Changer:
        if self.slots is not None:
            if self.empty or self.active is not None or self.slot is not None:
                raise ValueError(
                    f"Changer {self.id!r} has `slots`: which one was in the beam is a fact, not `slot`, `active` or `empty`."
                )
            names = [slot.name for slot in self.slots]
            if len(set(names)) != len(names):
                raise ValueError(f"Changer {self.id!r} has two slots of one name.")
        if self.empty and self.active is not None:
            raise ValueError(
                f"Changer {self.id!r} is `empty` and has an `active` element; say one."
            )
        return self


Element = Annotated[
    Laser
    | Lamp
    | Lens
    | Objective
    | Mirror
    | BeamSplitter
    | Filter
    | Scanner
    | Pinhole
    | Aperture
    | Polarizer
    | Waveplate
    | PhasePlate
    | Modulator
    | Disperser
    | Detector
    | Camera
    | Sample
    | Stage
    | Custom
    | Changer,
    Field(discriminator="kind"),
]

#: Each kind's strict member, by its kind.
ELEMENT_BY_KIND: dict[str, type[_Element]] = {
    member.model_fields["kind"].default.value: member
    for member in get_args(get_args(Element)[0])
}

#: What a part of each kind can be sold as; a kind not listed has no nominal values.
NOMINAL_BY_KIND: dict[str, type[_Nominal]] = {
    PathElementKind.LASER.value: SourceNominal,
    PathElementKind.LAMP.value: SourceNominal,
    PathElementKind.LENS.value: LensNominal,
    PathElementKind.OBJECTIVE.value: ObjectiveNominal,
    PathElementKind.BEAM_SPLITTER.value: SplitterNominal,
    PathElementKind.FILTER.value: FilterNominal,
    PathElementKind.WAVEPLATE.value: WaveplateNominal,
    PathElementKind.PHASE_PLATE.value: PhasePlateNominal,
    PathElementKind.DISPERSER.value: DisperserNominal,
    PathElementKind.DETECTOR.value: DetectorNominal,
    PathElementKind.CCD.value: CameraNominal,
}


# ---- Stated: what the machine claims, where we can calculate it too ----


@strawberry.enum(
    description="Whether a stated value wins over the calculated one. OVERRIDE: It wins: a calibration known to be measured. SUGGESTION: Used only where nothing complete can be calculated"
)
class StatedTrust(str, Enum):
    OVERRIDE = "OVERRIDE"
    SUGGESTION = "SUGGESTION"


@strawberry.enum(description="How the machine came by a stated value")
class StatedBasis(str, Enum):
    MEASURED = "MEASURED"
    CALCULATED = "CALCULATED"


@strawberry.enum(
    description="What a machine stated. PIXEL_SIZE: A detector's pixel, at the sample. PINHOLE_AIRY: A pinhole's diameter, in Airy units"
)
class StatedKind(str, Enum):
    PIXEL_SIZE = "PIXEL_SIZE"
    PINHOLE_AIRY = "PINHOLE_AIRY"


class _Stated(_Model):
    trust: StatedTrust = StatedTrust.SUGGESTION
    basis: StatedBasis | None = None  # None: the file does not say


class StatedPixelSize(_Stated):
    kind: Literal[StatedKind.PIXEL_SIZE] = StatedKind.PIXEL_SIZE
    detector: str
    x: quantities.Length
    y: quantities.Length | None = None


class StatedPinhole(_Stated):
    kind: Literal[StatedKind.PINHOLE_AIRY] = StatedKind.PINHOLE_AIRY
    pinhole: str
    airy: Positive
    wavelength: quantities.Length | None = None


#: Add a member only with whatever reads it (`optikit.imaging`).
Stated = Annotated[StatedPixelSize | StatedPinhole, Field(discriminator="kind")]


# ---- The path ----


@strawberry.enum(description="How light left an element")
class PathVia(str, Enum):
    TRANSMITTED = "TRANSMITTED"
    REFLECTED = "REFLECTED"


@strawberry.enum(
    description="What light is for. EXCITATION: Makes the sample emit; both beams of CARS or SRS. DEPLETION: Switches emission off again around the spot, as in STED. ACTIVATION: Switches fluorophores on to be excited: PALM, RESOLFT. MANIPULATION: Changes the sample instead of imaging it: bleaching, uncaging, optogenetics, ablation. EMISSION: Comes from the sample, at a wavelength of its own. SCATTER: Was sent another way by the sample: dark field, iSCAT, Brillouin. ILLUMINATION: Is imaged itself, transmitted or reflected. REFERENCE: Interferes with the light from the sample: OCT, holography, iSCAT. FOCUS: Finds or holds the focus and is not in the image"
)
class LightRole(str, Enum):
    EXCITATION = "EXCITATION"
    DEPLETION = "DEPLETION"
    ACTIVATION = "ACTIVATION"
    MANIPULATION = "MANIPULATION"
    EMISSION = "EMISSION"
    SCATTER = "SCATTER"
    ILLUMINATION = "ILLUMINATION"
    REFERENCE = "REFERENCE"
    FOCUS = "FOCUS"


class PathEdgeModel(_Model):
    source: str
    target: str
    roles: list[LightRole] = Field(default_factory=list)  # several where beams share it
    photons: Annotated[int, Field(ge=1)] | None = (
        None  # absorbed at once: 2, two-photon
    )
    via: PathVia | None = None
    distance: quantities.Length | None = None
    focused: bool = False  # as far as focusing put it, instead of a distance
    medium: str | None = None
    field: quantities.Length | None = None  # how wide it lights the sample
    thickness: quantities.Length | None = None  # and how thick: a light sheet
    incidence: quantities.Angle | None = None  # off the optical axis, in `medium`

    @field_validator("roles")
    @classmethod
    def _each_once(cls, roles: list[LightRole]) -> list[LightRole]:
        return [role for role in LightRole if role in roles]

    @model_validator(mode="after")
    def _one_distance(self) -> PathEdgeModel:
        if self.focused and self.distance is not None:
            raise ValueError(
                f"The edge {self.source} -> {self.target} has a `distance` and is `focused`; say one."
            )
        return self


class LightPathModel(_Model):
    identifiers: list[IdentifierModel] = Field(default_factory=list)  # the body's
    elements: list[Element] = Field(min_length=1)
    edges: list[PathEdgeModel] = Field(default_factory=list)
    stated: list[Stated] = Field(default_factory=list)
    #: Settings and claims it was made with that were only assumed, by part and name, and why.
    _assumed: dict[tuple[str, str], str] = PrivateAttr(default_factory=dict)

    def assume(self, assumed: Iterable[tuple[str, str, str]]) -> None:
        """Keep what was only assumed of its parts, for what is calculated from it."""
        self._assumed = {(part, name): why for part, name, why in assumed}

    def guessed(self, element: Any, *names: str) -> list[str]:  # noqa: ANN401 -- any element
        """Which of these of an element were only assumed, each as a sentence.

        That it was in the beam at all counts too, and so does what a changer around it had there.
        """
        nominal = getattr(element, "nominal", None)
        found = nominal.assumed(*names) if nominal is not None else {}
        for name in names:
            if (element.id, name) in self._assumed:
                found[name] = self._assumed[element.id, name]
        called = element.label or element.id
        told = [
            f"only assumed: the {name.replace('_', ' ').lower()} of {called!r} ({why})"
            for name, why in found.items()
        ]
        # Itself, and each changer it is in.
        around = [
            one for one in self.walk() if any(held is element for held in _held(one))
        ]
        for one in around:
            for name in ("in_beam", "slot"):
                why = self._assumed.get((one.id, name))
                if why is not None:
                    told.append(f"only assumed: {called!r} was in the beam ({why})")
        return told

    @model_validator(mode="after")
    def _names_resolve(self) -> LightPathModel:
        kinds: dict[str, PathElementKind] = {}
        for element in self.walk():
            if element.id in kinds:
                raise ValueError(f"Element id {element.id!r} is used twice.")
            kinds[element.id] = element.kind
        stations = {element.id for element in self.elements}
        for edge in self.edges:
            for end in (edge.source, edge.target):
                if end not in stations:
                    raise ValueError(
                        f"The edge {edge.source} -> {edge.target} names {end!r}, which is not an element of the path. What a changer or stage holds is reached through it."
                    )
        for stated in self.stated:
            if isinstance(stated, StatedPinhole):
                name, allowed = stated.pinhole, (PathElementKind.PINHOLE,)
            else:
                name = stated.detector
                allowed = (PathElementKind.CCD, PathElementKind.DETECTOR)
            if kinds.get(name) not in allowed:
                raise ValueError(
                    f"{stated.kind.value} is stated of {name!r}, which is no {' or '.join(kind.value for kind in allowed)} of the path."
                )
        return self

    def sources(self) -> list[str]:
        """The ids of its light sources, those that excite first."""
        exciting = {e.source for e in self.edges if LightRole.EXCITATION in e.roles}
        found = [
            (top.id not in exciting, element.id)
            for top in self.elements
            for element in _held(top)
            if isinstance(element, (Laser, Lamp))
        ]
        return [name for _, name in sorted(found, key=lambda one: one[0])]

    def walk(self) -> Iterator[Any]:
        """Every element, then what it holds."""
        stack: list[Any] = list(self.elements)
        while stack:
            element = stack.pop(0)
            yield element
            stack[:0] = all_held_by(element)


ChangerSlot.model_rebuild()
Changer.model_rebuild()
LightPathModel.model_rebuild()


def held_by(element: Any) -> Any | None:  # noqa: ANN401 -- any member of Element
    """What a changer has in the beam, or a stage carries."""
    if isinstance(element, Changer):
        return element.active
    return element.holds if isinstance(element, Stage) else None


def all_held_by(element: Any) -> list[Any]:  # noqa: ANN401 -- as above
    """What an element holds, in any of its slots."""
    if isinstance(element, Changer) and element.slots is not None:
        return [slot.holds for slot in element.slots if slot.holds is not None]
    held = held_by(element)
    return [] if held is None else [held]


def _held(element: Any) -> Iterator[Any]:  # noqa: ANN401 -- as above
    """An element, then what it holds, and what that holds."""
    while element is not None:
        yield element
        element = held_by(element)


def said(value: Any) -> Any:  # noqa: ANN401 -- a JSON-like tree
    """A wire tree without its unset fields, so a strict member refuses only what was sent."""
    if isinstance(value, dict):
        return {key: said(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [said(item) for item in value]
    return value


#: A light path as sent: a flat GraphQL input, read into the strict members.
LightPathSent = Annotated[LightPathModel, BeforeValidator(said)]


# ---- Stored once by content, its settings beside it ----


def split(path: LightPathModel) -> tuple[LightPathModel, dict[str, dict]]:
    """The path without how it was set (routing settings stay), and each element's settings."""
    content = path.model_copy(deep=True)
    content.stated = []
    configs: dict[str, dict] = {}
    for element in content.walk():
        config = getattr(element, "config", None)
        if config is None:
            continue
        configs[element.id] = config.model_dump(mode="json", exclude_none=True)
        routing = {
            name: value
            for name, value in config
            if name in ROUTING and value is not None
        }
        element.config = type(config)(**routing) if routing else None
    return content, configs


def join(
    content: LightPathModel, configs: dict[str, dict], stated: list[Any]
) -> LightPathModel:
    """The path as it was sent."""
    path = content.model_copy(deep=True)
    for element in path.walk():
        if element.id in configs:
            if "config" not in type(element).model_fields:
                raise ValueError(
                    f"Element {element.id!r} is a {element.kind.value}, which has no settings."
                )
            member = TypeAdapter(type(element).model_fields["config"].annotation)
            element.config = member.validate_python(configs[element.id])
    path.stated = list(stated)
    return path


def _filled(value: Any) -> Any:  # noqa: ANN401 -- a JSON-like tree
    """Without unset fields, so one added later changes no stored ref."""
    if isinstance(value, dict):
        kept = {key: _filled(item) for key, item in value.items()}
        return {k: v for k, v in kept.items() if v not in (None, [], {}, False)}
    return [_filled(item) for item in value] if isinstance(value, list) else value


def path_ref(content: LightPathModel) -> str:
    """The content address of a path: whatever its order, spelling of units or settings."""
    data = canonical(content.model_dump(mode="json"))
    if not isinstance(data, dict):
        raise TypeError("A path dumps to a JSON object")
    data["elements"].sort(key=lambda element: element["id"])
    data["edges"].sort(key=lambda e: (e["source"], e["target"], e["via"] or ""))
    payload = json.dumps(
        {"light_path": _filled(data)}, sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


# ---- What a part adds ----


@strawberry.enum(
    description="How a curve is given. BANDS: Everything inside `bands`, nothing outside. LONG_PASS: Everything above `edge`. SHORT_PASS: Everything below `edge`. TABLE: Measured `points`"
)
class CurveKind(str, Enum):
    BANDS = "BANDS"
    LONG_PASS = "LONG_PASS"
    SHORT_PASS = "SHORT_PASS"
    TABLE = "TABLE"


class BandCurve(_Model):
    kind: Literal[CurveKind.BANDS] = CurveKind.BANDS
    bands: list[SpectrumModel] = Field(min_length=1)


class EdgeCurve(_Model):
    kind: Literal[CurveKind.LONG_PASS, CurveKind.SHORT_PASS]
    edge: quantities.Length


class CurvePointModel(_Model):
    wavelength: quantities.Length
    value: float


class TableCurve(_Model):
    kind: Literal[CurveKind.TABLE] = CurveKind.TABLE
    points: list[CurvePointModel] = Field(min_length=2)


Curve = Annotated[BandCurve | EdgeCurve | TableCurve, Field(discriminator="kind")]


class OpticsModel(_Model):
    """What a simulation needs of a part, over wavelength and surface by surface."""

    surfaces: Surfaces = Field(default_factory=list)
    transmission: Curve | None = None
    reflection: Curve | None = None
    sensitivity: Curve | None = None
    emission: Curve | None = None
