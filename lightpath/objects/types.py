import strawberry
from strawberry.experimental import pydantic

from devicekit.types import Setting
from kanne_server import scalars as kanne_scalars
from lightpath.enums import (
    ChannelKind,
    ElementKind,
    FilterKind,
    ObjectiveCorrectionKind,
    ObjectiveImmersion,
    PortRole,
    PulseKind,
)
from lightpath.objects import models


# ---- Geometry / beam annotations ----
@pydantic.type(models.Vec3Model, description="3D vector or point in space")
class Vec3:
    x: float | None = strawberry.field(default=None, description="X coordinate")
    y: float | None = strawberry.field(default=None, description="Y coordinate")
    z: float | None = strawberry.field(default=None, description="Z coordinate")


@pydantic.type(models.EulerModel, description="Euler angles for 3D orientation")
class Euler:
    rx: float | None = strawberry.field(
        default=None, description="Rotation around X axis in degrees"
    )
    ry: float | None = strawberry.field(
        default=None, description="Rotation around Y axis in degrees"
    )
    rz: float | None = strawberry.field(
        default=None, description="Rotation around Z axis in degrees"
    )


@pydantic.type(
    models.Pose3DModel,
    description="A frame placed in its parent's: position in mm, then XYZ Euler angles in degrees. An element's frame has its origin at its first surface's vertex (its centre without one) and light leaving along +z",
)
class Pose3D:
    position: Vec3 | None = strawberry.field(
        default=None, description="XYZ position (optional)"
    )
    orientation: Euler | None = strawberry.field(
        default=None, description="Euler orientation (optional)"
    )


@pydantic.type(models.SpectrumModel, description="Spectral window")
class Spectrum:
    min: kanne_scalars.Length = strawberry.field(
        description="Minimum wavelength (e.g. '400 nm')"
    )
    max: kanne_scalars.Length = strawberry.field(
        description="Maximum wavelength (e.g. '700 nm')"
    )


@pydantic.type(
    models.OpticalSurfaceModel,
    description="One surface of an element's prescription, in the order light meets it",
)
class OpticalSurface:
    radius: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Radius of curvature; null for a flat surface"
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Distance to the next surface; null on the last"
    )
    material: str | None = strawberry.field(
        default=None,
        description="What follows the surface: a glass name or a refractiveindex.info 'shelf/book/page'; null for the surrounding medium",
    )
    conic: float | None = strawberry.field(default=None, description="Conic constant")
    semi_diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Clear semi-diameter"
    )
    is_stop: bool | None = strawberry.field(
        default=None, description="Whether this surface is the aperture stop"
    )
    reflects: bool | None = strawberry.field(
        default=None, description="Whether the surface reflects (a mirror surface)"
    )


@pydantic.type(
    models.BeamStateModel, description="Beam properties carried on a light edge"
)
class BeamState:
    wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Wavelength (e.g. '488 nm')"
    )
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Optical power (e.g. '20 mW')"
    )
    polarization: str | None = strawberry.field(
        default=None, description="Polarization label"
    )
    mode_hint: str | None = strawberry.field(
        default=None, description="Mode hint, e.g., TEM00"
    )


# ---------- Port ----------
@pydantic.type(models.LightPortModel, description="Optical port on an element")
class LightPort:
    id: strawberry.ID = strawberry.field(description="Port UUID")
    name: str = strawberry.field(description="Port name")
    role: PortRole = strawberry.field(description="Port role")
    channel: ChannelKind = strawberry.field(description="Channel type")
    spectrum: Spectrum | None = strawberry.field(
        default=None, description="Supported spectrum"
    )
    max_incoming_edges: int | None = strawberry.field(
        default=None, description="Max fan-in (for merges)"
    )


# ---------- Optical Element Interface ----------
@strawberry.interface(description="Common interface for all optical elements")
class OpticalElement:
    id: strawberry.ID = strawberry.field(description="Element UUID")
    label: str = strawberry.field(description="Element label")
    kind: ElementKind = strawberry.field(description="Element kind")
    pose: Pose3D | None = strawberry.field(
        default=None,
        description="Where the element sits in the light path's frame. Where both ends of an edge are posed, the poses win over its `pathLength`",
    )
    manufacturer: str | None = strawberry.field(default=None)
    model: str | None = strawberry.field(default=None)
    ports: list[LightPort] = strawberry.field(
        description="List of ports on the element"
    )
    serial_number: str | None = strawberry.field(default=None)
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`), matched against `KulisseStore.ref`. It may name a model not uploaded yet; `LightPath.assets` holds those that are",
    )
    asset_pose: Pose3D | None = strawberry.field(
        default=None,
        description="Where the model's frame sits in the element's. The model's coordinates are glTF metres",
    )


# ---------- Element Subtypes (inline fields, no nested params) ----------
@pydantic.type(models.LaserElementModel, description="Light source")
class LaserElement(OpticalElement):
    id: strawberry.ID
    nominal_wavelength: kanne_scalars.Length | None = strawberry.field(
        description="Source wavelength (e.g. '488 nm')"
    )
    power: kanne_scalars.Power | None = strawberry.field(
        default=None, description="Source power (e.g. '20 mW')"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Output channel type"
    )
    laser_medium: str | None = strawberry.field(
        default=None, description="Laser medium (e.g., 'Ti:Sapphire', 'Nd:YAG')"
    )
    pulse_kind: PulseKind | None = strawberry.field(
        default=None, description="Pulse type (e.g., 'CW', 'PULSED')"
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="Repetition rate (e.g. '80 MHz')"
    )
    has_pockels_cell: bool | None = strawberry.field(
        default=None, description="Has Pockels cell"
    )
    has_q_switch: bool | None = strawberry.field(
        default=None, description="Has Q-switch"
    )


@pydantic.type(models.LampElementModel, description="Light source")
class LampElement(OpticalElement):
    id: strawberry.ID
    lamp_type: str | None = strawberry.field(
        default=None, description="Lamp type (e.g., LED, Halogen, Xenon, Mercury)"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Output channel type"
    )


@pydantic.type(models.OtherSourceElementModel, description="Light source")
class OtherSourceElement(OpticalElement):
    id: strawberry.ID
    lamp_type: str | None = strawberry.field(
        default=None, description="Lamp type (e.g., LED, Halogen, Xenon, Mercury)"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Output channel type"
    )


@pydantic.type(models.DetectorElementModel, description="Detector")
class DetectorElement(OpticalElement):
    id: strawberry.ID
    nepd_w_per_sqrt_hz: float | None = strawberry.field(
        default=None, description="Noise-equivalent power density (W/√Hz)"
    )
    amplifier_gain_db: float | None = strawberry.field(
        default=None, description="Amplifier gain (dB)"
    )
    gain: float | None = strawberry.field(
        default=None, description="Overall gain (unitless)"
    )


@pydantic.type(models.CCDElementModel, description="Detector")
class CCDElement(OpticalElement):
    id: strawberry.ID
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Pixel size (e.g. '6.5 µm')"
    )
    resolution: list[int] | None = strawberry.field(
        default=None, description="Sensor resolution (width, height) in pixels"
    )


@pydantic.type(models.MirrorElementModel, description="Mirror")
class MirrorElement(OpticalElement):
    id: strawberry.ID
    angle_deg: float | None = strawberry.field(
        default=None, description="Nominal incidence angle (deg)"
    )
    band: Spectrum | None = strawberry.field(default=None, description="Coating band")
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


@pydantic.type(models.PinholeElementModel, description="Pinhole")
class PinholeElement(OpticalElement):
    id: strawberry.ID
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Diameter (e.g. '50 µm')"
    )


@pydantic.type(models.BeamSplitterElementModel, description="Beam splitter")
class BeamSplitterElement(OpticalElement):
    id: strawberry.ID
    r_fraction: float = strawberry.field(description="Reflectance fraction (0–1)")
    t_fraction: float = strawberry.field(description="Transmittance fraction (0–1)")
    band: Spectrum | None = strawberry.field(default=None, description="Coating band")
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


@pydantic.type(models.LensElementModel, description="A lens")
class LensElement(OpticalElement):
    id: strawberry.ID
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Nominal focal length (e.g. '200 mm')"
    )
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


@pydantic.type(models.SampleElementModel, description="The sample")
class SampleElement(OpticalElement):
    id: strawberry.ID
    label: str
    kind: ElementKind
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the sample"
    )


@pydantic.type(models.OtherElementModel, description="An element no kind names")
class OtherElement(OpticalElement):
    id: strawberry.ID
    label: str
    kind: ElementKind
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the element"
    )


@pydantic.type(models.FilterElementModel, description="A filter")
class FilterElement(OpticalElement):
    id: strawberry.ID
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the filter"
    )
    filter_kind: FilterKind | None = strawberry.field(
        default=None, description="The kind of filter, e.g. 'Dichroic'"
    )
    transmittance: float | None = strawberry.field(
        default=None, description="Peak transmittance (0-1)"
    )
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


@pydantic.type(models.ObjectiveElementModel, description="Microscope objective")
class ObjectiveElement(OpticalElement):
    id: strawberry.ID
    correction_kind: ObjectiveCorrectionKind | None = strawberry.field(
        default=None, description="Optical correction type"
    )
    magnification: float | None = strawberry.field(
        default=None, description="Magnification (e.g., 20 for 20x)"
    )
    numerical_aperture: float | None = strawberry.field(default=None, description="NA")
    iris: bool | None = strawberry.field(
        default=None, description="Has iris (aperture stop)"
    )
    brand: str | None = strawberry.field(
        default=None, description="Brand of the objective"
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Working distance (e.g. '2 mm')"
    )
    immersion_medium: ObjectiveImmersion | None = strawberry.field(
        default=None, description="Immersion medium (e.g., 'OIL', 'WATER')"
    )
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


@pydantic.type(
    models.ShutterElementModel,
    description="A blocker: open or closed. An AOTF or EOM used purely as a gate is one of these",
)
class ShutterElement(OpticalElement):
    id: strawberry.ID
    is_open: bool | None = strawberry.field(
        default=None, description="Whether the shutter was open at this coordinate"
    )
    shutter_type: str | None = strawberry.field(
        default=None, description="How it switches, e.g. 'mechanical', 'AOTF', 'EOM'"
    )
    gain: float | None = strawberry.field(
        default=None, description="Drive gain, for an AOTF or EOM (unitless)"
    )


@pydantic.type(
    models.PolarizerElementModel, description="A polarization filter, at an angle"
)
class PolarizerElement(OpticalElement):
    id: strawberry.ID
    angle_deg: float | None = strawberry.field(
        default=None, description="Transmission axis angle, in degrees"
    )
    extinction_ratio: float | None = strawberry.field(
        default=None, description="Ratio of transmitted to blocked polarization"
    )


@pydantic.type(
    models.WaveplateElementModel,
    description="A retarder: a fraction of a wave, at an angle",
)
class WaveplateElement(OpticalElement):
    id: strawberry.ID
    angle_deg: float | None = strawberry.field(
        default=None, description="Fast-axis angle, in degrees"
    )
    retardance: float | None = strawberry.field(
        default=None, description="Retardance in waves, e.g. 0.5 for a half-wave plate"
    )
    design_wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="The wavelength the retardance is specified at (e.g. '532 nm')",
    )


@pydantic.type(
    models.ApertureElementModel,
    description="A stop: a hole of some diameter. A pinhole with no confocal claim attached",
)
class ApertureElement(OpticalElement):
    id: strawberry.ID
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Aperture diameter (e.g. '5 mm')"
    )


@pydantic.type(
    models.CustomElementModel,
    description="An element no other kind fits, named by what it is",
)
class CustomElement(OpticalElement):
    id: strawberry.ID
    custom_kind: str = strawberry.field(
        description="What the element is, e.g. 'SLM', 'grating', 'DMD'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the element"
    )
    settings: list[Setting] = strawberry.field(
        description="Its named settings, one value slot each"
    )
    surfaces: list[OpticalSurface] = strawberry.field(
        description="The prescription, surface by surface; empty when not known"
    )


# ---------- Edge ----------
@pydantic.type(models.LightEdgeModel, description="Directed edge connecting two ports")
class LightEdge:
    id: strawberry.ID = strawberry.field(description="Edge UUID")
    source_element_id: strawberry.ID = strawberry.field(
        description="Source element UUID"
    )
    source_port_id: strawberry.ID = strawberry.field(description="Source port UUID")
    target_element_id: strawberry.ID = strawberry.field(
        description="Target element UUID"
    )
    target_port_id: strawberry.ID = strawberry.field(description="Target port UUID")
    path_length: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="Path length (e.g. '100 mm'); where both ends are posed, the poses win",
    )
    medium: str | None = strawberry.field(
        default="AIR", description="Propagation medium"
    )
    loss_db: float | None = strawberry.field(
        default=0.0, description="Insertion loss (dB)"
    )
    beam: BeamState | None = strawberry.field(
        default=None, description="Beam state annotation"
    )


# ---------- Graph DTO ----------
@pydantic.type(
    models.LightpathGraphModel, description="Graph of optical elements and edges"
)
class LightpathGraph:
    elements: list[OpticalElement] = strawberry.field(
        description="All elements in the graph"
    )
    edges: list[LightEdge] = strawberry.field(description="All edges in the graph")
