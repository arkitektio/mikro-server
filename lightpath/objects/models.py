from __future__ import annotations

import hashlib
import json
from typing import Annotated, Generic, Literal, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    StringConstraints,
    model_validator,
)
from typing_extensions import TypeVar

from devicekit.models import SettingModel
from devicekit.models import canonical as _canonical
from kanne_server import quantities
from lightpath.enums import (
    ChannelKind,
    ElementKind,
    FilterKind,
    ObjectiveCorrectionKind,
    ObjectiveImmersion,
    PortRole,
    PulseKind,
)


# ---- Geometry / beam annotations ----
class Vec3Model(BaseModel):
    # A nested strawberry input arrives as its own input model; read it by attribute.
    model_config = ConfigDict(from_attributes=True)

    x: float | None = None
    y: float | None = None
    z: float | None = None


class EulerModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    rx: float | None = None
    ry: float | None = None
    rz: float | None = None


class Pose3DModel(BaseModel):
    """A frame placed in its parent's: position in mm, then XYZ Euler angles in degrees.

    An element's frame has its origin at its first surface's vertex (its centre without
    one) and light leaving along +z.
    """

    model_config = ConfigDict(from_attributes=True)

    position: Vec3Model | None = None
    orientation: EulerModel | None = None


class SpectrumModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    min: quantities.Length
    max: quantities.Length


class OpticalSurfaceModel(BaseModel):
    """One surface of an element's prescription, in the order light meets it.

    Spelled as optiland's surfaces. Thickness and material are what follows the surface;
    the last surface has neither, because the gap after the element is its edge's.
    """

    radius: quantities.Length | None = None  # None: flat
    thickness: quantities.Length | None = None
    material: str | None = (
        None  # glass name or refractiveindex.info shelf/book/page; None: the surrounding medium
    )
    conic: float | None = None
    semi_diameter: quantities.Length | None = None
    is_stop: bool | None = None
    reflects: bool | None = None  # a mirror surface; optiland's material="mirror"


def _check_surfaces(surfaces: list[OpticalSurfaceModel]) -> list[OpticalSurfaceModel]:
    """Refuse a prescription whose spacings are missing or run past the element."""
    for index, surface in enumerate(surfaces[:-1]):
        if surface.thickness is None:
            raise ValueError(
                f"Surface {index} has no thickness; every surface but the last needs the distance to the next."
            )
    if surfaces and (
        surfaces[-1].thickness is not None or surfaces[-1].material is not None
    ):
        raise ValueError(
            "The last surface has a thickness or material; what follows the element is its edge's (`pathLength`, `medium`), so leave them out."
        )
    return surfaces


#: An element's prescription, if known; empty when it is not.
Surfaces = Annotated[list[OpticalSurfaceModel], AfterValidator(_check_surfaces)]


class BeamStateModel(BaseModel):
    wavelength: quantities.Length | None = None
    power: quantities.Power | None = None
    polarization: str | None = None
    mode_hint: str | None = None  # e.g. TEM00


# ---- Ports ----
class LightPortModel(BaseModel):
    id: str  # unique within its element; the input defaults it to `name`
    name: str
    role: PortRole
    channel: ChannelKind = ChannelKind.FREE_SPACE
    spectrum: SpectrumModel | None = None
    max_incoming_edges: int | None = None  # allow merges


#: A kulisse model by content: `sha256:` and the hex digest of the GLB's bytes.
AssetRef = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


# ---- Optical element base + subtypes (inline fields, no nested params) ----
#: The kind an element model holds. Each subclass binds it to its own `Literal` member,
#: which narrows the base's `kind` compatibly and is what the union discriminates on.
KindT = TypeVar("KindT", bound=ElementKind, covariant=True, default=ElementKind)


class OpticalElementBaseModel(BaseModel, Generic[KindT]):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    id: str  # authored: part of the instrument's content, and what a state names
    label: str
    kind: KindT
    pose: Pose3DModel | None = None
    ports: list[LightPortModel] = Field(default_factory=list)
    manufacturer: str | None = None
    model: str | None = None
    serial_number: str | None = None
    # The part it is, as the converter keys it (`leica:article:11506353`); see `core.Part`.
    part_key: str | None = None
    # What it looks like; may name a model not uploaded yet.
    asset: AssetRef | None = None
    asset_pose: Pose3DModel | None = None  # the model's frame in the element's


class LampElementModel(OpticalElementBaseModel[Literal[ElementKind.LAMP]]):
    kind: Literal[ElementKind.LAMP] = ElementKind.LAMP
    channel: ChannelKind | None = ChannelKind.FREE_SPACE
    lamp_type: str | None = None  # e.g., LED, Halogen, Xenon, Mercury, etc.


class OtherSourceElementModel(
    OpticalElementBaseModel[Literal[ElementKind.OTHER_SOURCE]]
):
    kind: Literal[ElementKind.OTHER_SOURCE] = ElementKind.OTHER_SOURCE
    channel: ChannelKind | None = ChannelKind.FREE_SPACE
    lamp_type: str | None = None  # e.g., LED, Halogen, Xenon, Mercury, etc.


class LaserElementModel(OpticalElementBaseModel[Literal[ElementKind.LASER]]):
    kind: Literal[ElementKind.LASER] = ElementKind.LASER
    nominal_wavelength: quantities.Length
    channel: ChannelKind | None = ChannelKind.FREE_SPACE
    laser_medium: str | None = None
    pulse_kind: PulseKind | None = None
    repetition_rate: quantities.Frequency | None = None
    has_pockels_cell: bool | None = None
    has_q_switch: bool | None = None


class DetectorElementModel(OpticalElementBaseModel[Literal[ElementKind.DETECTOR]]):
    kind: Literal[ElementKind.DETECTOR] = ElementKind.DETECTOR
    nepd_w_per_sqrt_hz: float | None = None


class PinholeElementModel(OpticalElementBaseModel[Literal[ElementKind.PINHOLE]]):
    kind: Literal[ElementKind.PINHOLE] = ElementKind.PINHOLE


class MirrorElementModel(OpticalElementBaseModel[Literal[ElementKind.MIRROR]]):
    kind: Literal[ElementKind.MIRROR] = ElementKind.MIRROR
    angle_deg: float | None = None
    band: SpectrumModel | None = None
    surfaces: Surfaces = Field(default_factory=list)


class BeamSplitterElementModel(
    OpticalElementBaseModel[Literal[ElementKind.BEAM_SPLITTER]]
):
    kind: Literal[ElementKind.BEAM_SPLITTER] = ElementKind.BEAM_SPLITTER
    r_fraction: float = 0.5
    t_fraction: float = 0.5
    band: SpectrumModel | None = None
    surfaces: Surfaces = Field(default_factory=list)


class LensElementModel(OpticalElementBaseModel[Literal[ElementKind.LENS]]):
    kind: Literal[ElementKind.LENS] = ElementKind.LENS
    focal_length: quantities.Length | None = None  # nominal, as the vendor states it
    surfaces: Surfaces = Field(default_factory=list)


class CCDElementModel(OpticalElementBaseModel[Literal[ElementKind.CCD]]):
    kind: Literal[ElementKind.CCD] = ElementKind.CCD
    pixel_size: quantities.Length | None = None
    resolution: tuple[int, int] | None = None  # (width, height)


class SampleElementModel(OpticalElementBaseModel[Literal[ElementKind.SAMPLE]]):
    kind: Literal[ElementKind.SAMPLE] = ElementKind.SAMPLE
    description: str | None = None


class FilterElementModel(OpticalElementBaseModel[Literal[ElementKind.FILTER]]):
    kind: Literal[ElementKind.FILTER] = ElementKind.FILTER
    description: str | None = None
    filter_kind: FilterKind | None = None
    transmittance: float | None = None  # 0-1
    surfaces: Surfaces = Field(default_factory=list)


class OtherElementModel(OpticalElementBaseModel[Literal[ElementKind.OTHER]]):
    kind: Literal[ElementKind.OTHER] = ElementKind.OTHER
    description: str | None = None


class ObjectiveElementModel(OpticalElementBaseModel[Literal[ElementKind.OBJECTIVE]]):
    kind: Literal[ElementKind.OBJECTIVE] = ElementKind.OBJECTIVE
    magnification: float | None = None
    numerical_aperture: float | None = None
    working_distance: quantities.Length | None = None
    immersion_medium: ObjectiveImmersion | None = None
    correction_kind: ObjectiveCorrectionKind | None = None
    # As with the detector's gain: declared on the read type and the input, stored nowhere.
    iris: bool | None = None
    brand: str | None = None
    surfaces: Surfaces = Field(default_factory=list)


class ShutterElementModel(OpticalElementBaseModel[Literal[ElementKind.SHUTTER]]):
    """A blocker: open or closed, and how fast it switches.

    An AOTF or an EOM used purely as a gate is one of these -- which is what the payload
    that exposed this whole gap was: `ElementKind.SHUTTER` was in the enum, so the SDL
    advertised it and a client sent it, and there was no model to build it with.
    """

    kind: Literal[ElementKind.SHUTTER] = ElementKind.SHUTTER
    shutter_type: str | None = None  # e.g., mechanical, AOTF, EOM


class PolarizerElementModel(OpticalElementBaseModel[Literal[ElementKind.POLARIZER]]):
    """A polarization filter, at an angle."""

    kind: Literal[ElementKind.POLARIZER] = ElementKind.POLARIZER
    extinction_ratio: float | None = None


class WaveplateElementModel(OpticalElementBaseModel[Literal[ElementKind.WAVEPLATE]]):
    """A retarder: a fraction of a wave, at an angle."""

    kind: Literal[ElementKind.WAVEPLATE] = ElementKind.WAVEPLATE
    retardance: float | None = None  # design retardance in waves, e.g. 0.5
    design_wavelength: quantities.Length | None = None


class ApertureElementModel(OpticalElementBaseModel[Literal[ElementKind.APERTURE]]):
    """A stop: a hole of some diameter. A pinhole with no confocal claim attached."""

    kind: Literal[ElementKind.APERTURE] = ElementKind.APERTURE


class CustomElementModel(OpticalElementBaseModel[Literal[ElementKind.CUSTOM]]):
    """An element no other kind fits, named by what it is (an SLM, a grating, a DMD)."""

    kind: Literal[ElementKind.CUSTOM] = ElementKind.CUSTOM
    custom_kind: str
    description: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)
    surfaces: Surfaces = Field(default_factory=list)


#: Every element kind, and the model that stores it. **This table is the union**, rather
#: than a list written beside one: a fourth parallel list of element kinds is exactly how
#: `SHUTTER` came to be advertised in the SDL with nothing able to build it, failing at
#: *read* time on data ingest had already accepted. `test_lightpath_elements` asserts the
#: table covers `ElementKind` exhaustively, so adding an enum member without a model fails
#: the suite rather than a client's query.
ELEMENT_MODEL_BY_KIND: dict[ElementKind, type[OpticalElementBaseModel]] = {
    ElementKind.OTHER_SOURCE: OtherSourceElementModel,
    ElementKind.LASER: LaserElementModel,
    ElementKind.DETECTOR: DetectorElementModel,
    ElementKind.LAMP: LampElementModel,
    ElementKind.MIRROR: MirrorElementModel,
    ElementKind.PINHOLE: PinholeElementModel,
    ElementKind.BEAM_SPLITTER: BeamSplitterElementModel,
    ElementKind.LENS: LensElementModel,
    ElementKind.SAMPLE: SampleElementModel,
    ElementKind.OTHER: OtherElementModel,
    ElementKind.OBJECTIVE: ObjectiveElementModel,
    ElementKind.FILTER: FilterElementModel,
    ElementKind.CCD: CCDElementModel,
    ElementKind.SHUTTER: ShutterElementModel,
    ElementKind.POLARIZER: PolarizerElementModel,
    ElementKind.WAVEPLATE: WaveplateElementModel,
    ElementKind.APERTURE: ApertureElementModel,
    ElementKind.CUSTOM: CustomElementModel,
}

OpticalElementUnion = Annotated[
    Union[tuple(ELEMENT_MODEL_BY_KIND.values())],  # type: ignore[valid-type]  # noqa: UP007 -- a union of a computed tuple has no X | Y spelling
    Discriminator("kind"),
]


# ---- Graph edges + graph ----
class LightEdgeModel(BaseModel):
    id: str  # the input defaults it to `source:port->target:port`
    source_element_id: str
    source_port_id: str
    target_element_id: str
    target_port_id: str
    # When both ends are posed, the poses win.
    path_length: quantities.Length | None = None
    medium: str | None = "AIR"
    loss_db: float | None = 0.0


class ElementGroupModel(BaseModel):
    """Elements of which at most one is engaged at a time: a turret, a wheel, a slider."""

    name: str
    elements: list[str]


class LightpathGraphModel(BaseModel):
    """An instrument: every element it has, how light can run between them, and its groups.

    What the hardware *is*. How it was set at an acquisition is an optikit state naming
    this graph by `instrument_ref`.
    """

    elements: list[OpticalElementUnion] = Field(default_factory=list)
    edges: list[LightEdgeModel] = Field(default_factory=list)
    groups: list[ElementGroupModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ids_resolve(self) -> LightpathGraphModel:
        ids = [element.id for element in self.elements]
        if len(ids) != len(set(ids)):
            raise ValueError(
                f"Element ids repeat: {sorted({i for i in ids if ids.count(i) > 1})}; a state names elements by id, so each must be unique."
            )
        ports = {
            element.id: {port.id for port in element.ports} for element in self.elements
        }
        for edge in self.edges:
            for end, port in (
                (edge.source_element_id, edge.source_port_id),
                (edge.target_element_id, edge.target_port_id),
            ):
                if port not in ports.get(end, set()):
                    raise ValueError(
                        f"Edge {edge.id!r} names port {port!r} of element {end!r}, which the instrument does not have."
                    )
        grouped: dict[str, str] = {}
        for group in self.groups:
            for member in group.elements:
                if member not in ports:
                    raise ValueError(
                        f"Group {group.name!r} names element {member!r}, which the instrument does not have."
                    )
                if member in grouped:
                    raise ValueError(
                        f"Element {member!r} is in groups {grouped[member]!r} and {group.name!r}; an element belongs to one group at most."
                    )
                grouped[member] = group.name
        return self

    def element(self, element_id: str) -> OpticalElementBaseModel | None:
        """The element with this id, if the instrument has it."""
        return next((e for e in self.elements if e.id == element_id), None)


#: Element fields added after instruments were stored, hashed only when set.
_LATE_FIELDS = ("part_key",)


def instrument_ref(graph: LightpathGraphModel) -> str:
    """The instrument's content address: `sha256:` of its canonical JSON.

    Quantities count by magnitude, and elements, ports, edges and groups by id, so neither
    unit spelling nor order makes a second instrument.
    """
    data = _canonical(graph.model_dump(mode="json"))
    if not isinstance(data, dict):
        raise TypeError("A graph dumps to a JSON object")
    for element in data["elements"]:
        element["ports"].sort(key=lambda port: port["id"])
        # Added after refs were stored: unset, it must not change them.
        for late in _LATE_FIELDS:
            if element.get(late) is None:
                element.pop(late, None)
    data["elements"].sort(key=lambda element: element["id"])
    data["edges"].sort(key=lambda edge: edge["id"])
    for group in data["groups"]:
        group["elements"].sort()
    data["groups"].sort(key=lambda group: group["name"])
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()
