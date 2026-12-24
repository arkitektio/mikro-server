from collections.abc import Callable

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_memberships
from devicekit.inputs import SettingInput
from kanne_server import scalars as kanne_scalars
from lightpath.enums import (
    ChannelKind,
    ElementKind,
    FilterKind,
    ObjectiveImmersion,
    PortRole,
    PulseKind,
)
from lightpath.inputs import models  # your Pydantic input models
from lightpath.objects import models as object_models


# ---- Small value types ----
@pydantic.input(
    models.Vec3InputModel,
    description="A 3D vector representing a point or offset in space.",
)
class Vec3Input:
    x: float | None = strawberry.field(
        default=None, description="X coordinate of the vector."
    )
    y: float | None = strawberry.field(
        default=None, description="Y coordinate of the vector."
    )
    z: float | None = strawberry.field(
        default=None, description="Z coordinate of the vector."
    )


@pydantic.input(
    models.EulerInputModel,
    description="Euler angles representing rotation in 3D space.",
)
class EulerInput:
    rx: float | None = strawberry.field(
        default=None, description="Rotation around the X axis, in degrees."
    )
    ry: float | None = strawberry.field(
        default=None, description="Rotation around the Y axis, in degrees."
    )
    rz: float | None = strawberry.field(
        default=None, description="Rotation around the Z axis, in degrees."
    )


@pydantic.input(
    models.Pose3DInputModel,
    description="A frame placed in its parent's: position in mm, then XYZ Euler angles in degrees. An element's frame has its origin at its first surface's vertex (its centre without one) and light leaving along +z.",
)
class Pose3DInput:
    position: Vec3Input | None = strawberry.field(
        default=None, description="3D position vector of the element."
    )
    orientation: EulerInput | None = strawberry.field(
        default=None, description="3D orientation as Euler angles."
    )


@pydantic.input(
    models.SpectrumInputModel,
    description="Spectral window for wavelength-dependent components.",
)
class SpectrumInput:
    min: kanne_scalars.Length = strawberry.field(
        description="Minimum wavelength supported (e.g. '400 nm')."
    )
    max: kanne_scalars.Length = strawberry.field(
        description="Maximum wavelength supported (e.g. '700 nm')."
    )


@pydantic.input(
    object_models.OpticalSurfaceModel,
    description="One surface of an element's prescription, in the order light meets it. Thickness and material are what follows it; the last surface has neither (the edge after the element carries that).",
)
class OpticalSurfaceInput:
    radius: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Radius of curvature; omit for a flat surface."
    )
    thickness: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Distance to the next surface; omit on the last."
    )
    material: str | None = strawberry.field(
        default=None,
        description="What follows the surface: a glass name (e.g. 'N-BK7') or a refractiveindex.info 'shelf/book/page'; omit for the surrounding medium.",
    )
    conic: float | None = strawberry.field(default=None, description="Conic constant.")
    semi_diameter: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Clear semi-diameter."
    )
    is_stop: bool | None = strawberry.field(
        default=None, description="Whether this surface is the aperture stop."
    )
    reflects: bool | None = strawberry.field(
        default=None, description="Whether the surface reflects (a mirror surface)."
    )


# ---- Port input ----
@pydantic.input(
    models.LightPortInputModel,
    description="Input definition for an optical port on an element.",
)
class LightPortInput:
    id: strawberry.ID | None = strawberry.field(
        default=None,
        description="The port's id, unique within its element; defaults to its name.",
    )
    name: str = strawberry.field(description="Human-readable name for the port.")
    role: PortRole = strawberry.field(
        description="Directionality of the port: INPUT, OUTPUT, or BIDIRECTIONAL."
    )
    channel: ChannelKind = strawberry.field(
        default=ChannelKind.FREE_SPACE,
        description="Propagation channel type for the port.",
    )
    spectrum: SpectrumInput | None = strawberry.field(
        default=None, description="Spectral range supported by this port."
    )


# ---- Optical element input ----
#
# The wire type stays flat, because GraphQL has no input unions -- but `kind` now *selects*
# a member, and only that member's fields are read. Anything else is an error naming both
# the kind and the field, where it used to be carried along in the dump and then explode on
# a later read. The member inputs below are the same truth, published for codegen.


@prose_errors
@strawberry.input(
    description=(
        "One optical element, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected, never carried. "
        'The member inputs annotated `@unionElementOf(union: "OpticalElementInput")` say which fields each kind reads'
    ),
)
class OpticalElementInput:
    """One optical element, discriminated by `kind`.

    Deliberately not pydantic-backed: the wire type is flat, and ``to_pydantic`` is where
    that flatness is corrected into the strict member model.
    """

    label: str = strawberry.field(
        description="Human-readable label for the optical element."
    )
    kind: ElementKind = strawberry.field(
        description="Kind of optical element. It fixes which of the fields below are read; any field outside the chosen kind's member is rejected."
    )
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument (e.g. 'obj-60x'): part of its content, and what a state names."
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element."
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="List of optical ports belonging to the element."
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element."
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element."
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element."
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content, `sha256:` and the hex digest of its GLB. Accepted before the model is uploaded.",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None,
        description="Where the model's frame sits in the element's. The model's coordinates are glTF metres.",
    )

    nominal_wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LASER) Nominal output wavelength (e.g. '488 nm')."
    )
    channel: ChannelKind | None = strawberry.field(
        default=None,
        description="(LASER, LAMP, OTHER_SOURCE) Propagation channel of the output.",
    )
    lamp_type: str | None = strawberry.field(
        default=None,
        description="(LAMP, OTHER_SOURCE) Lamp type, e.g. 'LED', 'Halogen', 'Xenon', 'Mercury'.",
    )
    laser_medium: str | None = strawberry.field(
        default=None, description="(LASER) Laser medium, e.g. 'Ti:Sapphire', 'Nd:YAG'."
    )
    pulse_kind: PulseKind | None = strawberry.field(
        default=None, description="(LASER) Pulse type, e.g. 'CW', 'ModeLocked'."
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="(LASER) Repetition rate (e.g. '80 MHz')."
    )
    has_pockels_cell: bool | None = strawberry.field(
        default=None, description="(LASER) Has a Pockels cell."
    )
    has_q_switch: bool | None = strawberry.field(
        default=None, description="(LASER) Has a Q-switch."
    )

    nepd_w_per_sqrt_hz: float | None = strawberry.field(
        default=None, description="(DETECTOR) Noise-equivalent power density (W/√Hz)."
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(CCD) Pixel size (e.g. '6.5 µm')."
    )
    resolution: list[int] | None = strawberry.field(
        default=None, description="(CCD) Sensor resolution (width, height) in pixels."
    )

    angle_deg: float | None = strawberry.field(
        default=None,
        description="(MIRROR) The fold angle, in degrees.",
    )
    band_min: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(MIRROR, BEAM_SPLITTER) Minimum wavelength of the coating band (e.g. '400 nm').",
    )
    band_max: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(MIRROR, BEAM_SPLITTER) Maximum wavelength of the coating band (e.g. '700 nm').",
    )
    r_fraction: float | None = strawberry.field(
        default=None, description="(BEAM_SPLITTER) Reflectance fraction (0-1)."
    )
    t_fraction: float | None = strawberry.field(
        default=None, description="(BEAM_SPLITTER) Transmittance fraction (0-1)."
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Focal length (e.g. '200 mm')."
    )

    magnification: float | None = strawberry.field(
        default=None, description="(OBJECTIVE) Magnification factor, e.g. 20 for 20x."
    )
    numerical_aperture: float | None = strawberry.field(
        default=None, description="(OBJECTIVE) Numerical aperture."
    )
    brand: str | None = strawberry.field(
        default=None, description="(OBJECTIVE) Brand of the objective."
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(OBJECTIVE) Working distance (e.g. '2 mm')."
    )
    immersion_medium: ObjectiveImmersion | None = strawberry.field(
        default=None, description="(OBJECTIVE) Immersion medium, e.g. 'Oil', 'Water'."
    )
    iris: bool | None = strawberry.field(
        default=None, description="(OBJECTIVE) Has an iris (aperture stop)."
    )

    filter_kind: FilterKind | None = strawberry.field(
        default=None,
        description="(FILTER) The kind of filter, e.g. 'Dichroic', 'BandPass'.",
    )
    transmittance: float | None = strawberry.field(
        default=None, description="(FILTER) Peak transmittance (0-1)."
    )
    extinction_ratio: float | None = strawberry.field(
        default=None,
        description="(POLARIZER) Ratio of transmitted to blocked polarization.",
    )
    retardance: float | None = strawberry.field(
        default=None,
        description="(WAVEPLATE) Retardance in waves, e.g. 0.5 for a half-wave plate.",
    )
    design_wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(WAVEPLATE) The wavelength the retardance is specified at (e.g. '532 nm').",
    )
    shutter_type: str | None = strawberry.field(
        default=None,
        description="(SHUTTER) How it switches, e.g. 'mechanical', 'AOTF', 'EOM'.",
    )
    description: str | None = strawberry.field(
        default=None,
        description="(SAMPLE, OTHER, FILTER, CUSTOM) A free-form description of the element.",
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None,
        description="(LENS, OBJECTIVE, MIRROR, FILTER, BEAM_SPLITTER, CUSTOM) The prescription, surface by surface, if known.",
    )
    custom_kind: str | None = strawberry.field(
        default=None,
        description="(CUSTOM) What the element is, e.g. 'SLM', 'grating', 'DMD'.",
    )
    settings: list[SettingInput] | None = strawberry.field(
        default=None,
        description="(CUSTOM) Its named settings, one value slot each.",
    )

    def to_pydantic(self) -> BaseModel:
        """Match the flat wire fields to the member model `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _ELEMENT_WIRE_FIELDS}
        data = {name: value for name, value in supplied.items() if value is not None}
        data["ports"] = [port.to_pydantic() for port in (self.ports or [])]
        # The one nested input among the wire fields: a strawberry instance here would
        # fail `model_validate` ("Input should be a valid dictionary").
        for pose in ("pose", "asset_pose"):
            if (value := getattr(self, pose)) is not None:
                data[pose] = value.to_pydantic()
        for nested in ("surfaces", "settings"):
            if (items := getattr(self, nested)) is not None:
                data[nested] = [item.to_pydantic() for item in items]
        return parse_union_member(models.ELEMENT_MEMBERS, data, noun="optical element")


#: The wire fields, read off the flat input once. `ports` is handled separately: it is a
#: list of nested inputs rather than a scalar, and an empty one is meaningful.
_ELEMENT_WIRE_FIELDS = [
    name for name in models.OpticalElementInputBase.model_fields if name != "ports"
] + [
    "nominal_wavelength",
    "channel",
    "lamp_type",
    "laser_medium",
    "pulse_kind",
    "repetition_rate",
    "has_pockels_cell",
    "has_q_switch",
    "nepd_w_per_sqrt_hz",
    "pixel_size",
    "resolution",
    "angle_deg",
    "band_min",
    "band_max",
    "r_fraction",
    "t_fraction",
    "focal_length",
    "magnification",
    "numerical_aperture",
    "brand",
    "working_distance",
    "immersion_medium",
    "iris",
    "filter_kind",
    "transmittance",
    "extinction_ratio",
    "retardance",
    "design_wavelength",
    "shutter_type",
    "description",
    "surfaces",
    "custom_kind",
    "settings",
]

# ---- The union members, published for codegen ----
#
# Referenced by no field, exactly like the transform union's members: they exist so a
# generated client can rebuild the tagged union from the `@unionElementOf` annotations.
#
# **Each member declares the parent's common fields as well as its own.** That is what makes
# a member a usable type rather than a fragment: GraphQL input types have no inheritance, so
# a client that generates `ShutterElementInput` from the annotation alone would otherwise be
# unable to say what the element is *called*, where it sits, or what ports it has. `kind` is
# declared too, and carries the member's own value as its default -- so the generated type
# is self-describing about which member it is, and the discriminator does not have to be
# threaded in by hand at every call site.

_BASE_DESCRIPTION = (
    "Published for codegen; the wire type is the flat OpticalElementInput"
)


def _member(
    model: type[BaseModel], key: ElementKind, description: str
) -> Callable[..., type]:
    """Publish one member input of the OpticalElementInput union."""
    return pydantic.input(
        model,
        directives=union_memberships("OpticalElementInput", key=key.value),
        description=f"{description}. {_BASE_DESCRIPTION}",
    )


@_member(
    models.LaserElementInputModel, ElementKind.LASER, "The fields a LASER element reads"
)
class LaserElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    nominal_wavelength: kanne_scalars.Length = strawberry.field(
        description="Nominal output wavelength (e.g. '488 nm')"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Propagation channel of the output"
    )
    laser_medium: str | None = strawberry.field(
        default=None, description="Laser medium, e.g. 'Ti:Sapphire'"
    )
    pulse_kind: PulseKind | None = strawberry.field(
        default=None, description="Pulse type, e.g. 'CW'"
    )
    repetition_rate: kanne_scalars.Frequency | None = strawberry.field(
        default=None, description="Repetition rate (e.g. '80 MHz')"
    )
    has_pockels_cell: bool | None = strawberry.field(
        default=None, description="Has a Pockels cell"
    )
    has_q_switch: bool | None = strawberry.field(
        default=None, description="Has a Q-switch"
    )


@_member(
    models.LampElementInputModel, ElementKind.LAMP, "The fields a LAMP element reads"
)
class LampElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Propagation channel of the output"
    )
    lamp_type: str | None = strawberry.field(
        default=None, description="Lamp type, e.g. 'LED', 'Xenon'"
    )


@_member(
    models.OtherSourceElementInputModel,
    ElementKind.OTHER_SOURCE,
    "The fields an OTHER_SOURCE element reads",
)
class OtherSourceElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    channel: ChannelKind | None = strawberry.field(
        default=None, description="Propagation channel of the output"
    )
    lamp_type: str | None = strawberry.field(
        default=None, description="Source type, if it has a name"
    )


@_member(
    models.DetectorElementInputModel,
    ElementKind.DETECTOR,
    "The fields a DETECTOR element reads",
)
class DetectorElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    nepd_w_per_sqrt_hz: float | None = strawberry.field(
        default=None, description="Noise-equivalent power density (W/√Hz)"
    )


@_member(models.CCDElementInputModel, ElementKind.CCD, "The fields a CCD element reads")
class CCDElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Pixel size (e.g. '6.5 µm')"
    )
    resolution: list[int] | None = strawberry.field(
        default=None, description="Sensor resolution (width, height) in pixels"
    )


@_member(
    models.MirrorElementInputModel,
    ElementKind.MIRROR,
    "The fields a MIRROR element reads",
)
class MirrorElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    angle_deg: float | None = strawberry.field(
        default=None, description="Angle of incidence, in degrees"
    )
    band_min: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Minimum wavelength of the coating band"
    )
    band_max: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Maximum wavelength of the coating band"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


@_member(
    models.BeamSplitterElementInputModel,
    ElementKind.BEAM_SPLITTER,
    "The fields a BEAM_SPLITTER element reads",
)
class BeamSplitterElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    r_fraction: float | None = strawberry.field(
        default=None, description="Reflectance fraction (0-1)"
    )
    t_fraction: float | None = strawberry.field(
        default=None, description="Transmittance fraction (0-1)"
    )
    band_min: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Minimum wavelength of the coating band"
    )
    band_max: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Maximum wavelength of the coating band"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


@_member(
    models.LensElementInputModel, ElementKind.LENS, "The fields a LENS element reads"
)
class LensElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Focal length (e.g. '200 mm')"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


@_member(
    models.ObjectiveElementInputModel,
    ElementKind.OBJECTIVE,
    "The fields an OBJECTIVE element reads",
)
class ObjectiveElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    magnification: float | None = strawberry.field(
        default=None, description="Magnification factor, e.g. 20 for 20x"
    )
    numerical_aperture: float | None = strawberry.field(
        default=None, description="Numerical aperture"
    )
    brand: str | None = strawberry.field(
        default=None, description="Brand of the objective"
    )
    working_distance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Working distance (e.g. '2 mm')"
    )
    immersion_medium: ObjectiveImmersion | None = strawberry.field(
        default=None, description="Immersion medium, e.g. 'Oil'"
    )
    iris: bool | None = strawberry.field(
        default=None, description="Has an iris (aperture stop)"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


@_member(
    models.PinholeElementInputModel,
    ElementKind.PINHOLE,
    "The fields a PINHOLE element reads",
)
class PinholeElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )


@_member(
    models.ApertureElementInputModel,
    ElementKind.APERTURE,
    "The fields an APERTURE element reads",
)
class ApertureElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )


@_member(
    models.FilterElementInputModel,
    ElementKind.FILTER,
    "The fields a FILTER element reads",
)
class FilterElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the filter"
    )
    filter_kind: FilterKind | None = strawberry.field(
        default=None, description="The kind of filter, e.g. 'Dichroic'"
    )
    transmittance: float | None = strawberry.field(
        default=None, description="Peak transmittance (0-1)"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


@_member(
    models.PolarizerElementInputModel,
    ElementKind.POLARIZER,
    "The fields a POLARIZER element reads",
)
class PolarizerElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    extinction_ratio: float | None = strawberry.field(
        default=None, description="Ratio of transmitted to blocked polarization"
    )


@_member(
    models.WaveplateElementInputModel,
    ElementKind.WAVEPLATE,
    "The fields a WAVEPLATE element reads",
)
class WaveplateElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    retardance: float | None = strawberry.field(
        default=None, description="Retardance in waves, e.g. 0.5 for a half-wave plate"
    )
    design_wavelength: kanne_scalars.Length | None = strawberry.field(
        default=None, description="The wavelength the retardance is specified at"
    )


@_member(
    models.ShutterElementInputModel,
    ElementKind.SHUTTER,
    "The fields a SHUTTER element reads",
)
class ShutterElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    shutter_type: str | None = strawberry.field(
        default=None, description="How it switches, e.g. 'mechanical', 'AOTF', 'EOM'"
    )


@_member(
    models.SampleElementInputModel,
    ElementKind.SAMPLE,
    "The fields a SAMPLE element reads",
)
class SampleElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the sample"
    )


@_member(
    models.OtherElementInputModel,
    ElementKind.OTHER,
    "The fields an OTHER element reads",
)
class OtherElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the element"
    )


@_member(
    models.CustomElementInputModel,
    ElementKind.CUSTOM,
    "The fields a CUSTOM element reads",
)
class CustomElementInput:
    id: strawberry.ID = strawberry.field(
        description="The element's id, authored and unique within the instrument"
    )
    label: str = strawberry.field(
        description="Human-readable label for the optical element"
    )
    kind: ElementKind = strawberry.field(
        description="The discriminator: which member of OpticalElementInput this is"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Optional spatial pose of the element"
    )
    ports: list[LightPortInput] | None = strawberry.field(
        default=None, description="The optical ports belonging to the element"
    )
    manufacturer: str | None = strawberry.field(
        default=None, description="Manufacturer of the optical element"
    )
    model: str | None = strawberry.field(
        default=None, description="Model name or number of the optical element"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Serial number of the optical element"
    )
    part_key: str | None = strawberry.field(
        default=None,
        description="The part it is, keyed by whoever issued the identifier: `leica:article:11506353`, `leica:serial:1L0030`. The same key is the same part across instruments. None: no part",
    )
    asset: str | None = strawberry.field(
        default=None,
        description="What the element looks like: a kulisse model by content (`sha256:<hex>`)",
    )
    asset_pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where the model's frame sits in the element's"
    )
    custom_kind: str = strawberry.field(
        description="What the element is, e.g. 'SLM', 'grating', 'DMD'"
    )
    description: str | None = strawberry.field(
        default=None, description="A free-form description of the element"
    )
    settings: list[SettingInput] | None = strawberry.field(
        default=None, description="Its named settings, one value slot each"
    )
    surfaces: list[OpticalSurfaceInput] | None = strawberry.field(
        default=None, description="The prescription, surface by surface, if known"
    )


#: The member inputs published to the SDL, for the schema's ``types=[...]``. Dropping one
#: erases it from the SDL silently -- they are referenced by no field.
element_union_types: list[type] = [
    LaserElementInput,
    LampElementInput,
    OtherSourceElementInput,
    DetectorElementInput,
    CCDElementInput,
    MirrorElementInput,
    BeamSplitterElementInput,
    LensElementInput,
    ObjectiveElementInput,
    PinholeElementInput,
    ApertureElementInput,
    FilterElementInput,
    PolarizerElementInput,
    WaveplateElementInput,
    ShutterElementInput,
    SampleElementInput,
    OtherElementInput,
    CustomElementInput,
]


# ---- Edge input ----
@pydantic.input(
    models.LightEdgeInputModel,
    name="LightpathGraphEdgeInput",
    description="Input for connecting two optical ports.",
)
class LightEdgeInput:
    id: str | None = strawberry.field(
        default=None,
        description="The edge's id; defaults to `sourceElementId:sourcePortId->targetElementId:targetPortId`.",
    )
    source_element_id: strawberry.ID = strawberry.field(
        description="Id of the source element."
    )
    source_port_id: strawberry.ID = strawberry.field(
        description="Id of the source port."
    )
    target_element_id: strawberry.ID = strawberry.field(
        description="Id of the target element."
    )
    target_port_id: strawberry.ID = strawberry.field(
        description="Id of the target port."
    )
    path_length: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="Geometric path length between ports (e.g. '100 mm'). Where both ends are posed, the poses win.",
    )
    medium: str | None = strawberry.field(
        default="AIR", description="Propagation medium for the edge (default is AIR)."
    )
    loss_db: float | None = strawberry.field(
        default=0.0, description="Insertion loss along this edge, in decibels."
    )


@pydantic.input(
    models.ElementGroupInputModel,
    description="Elements of which at most one is engaged at a time: a turret, a filter wheel, a slider.",
)
class ElementGroupInput:
    name: str = strawberry.field(
        description="The group's name, e.g. 'objective-turret'."
    )
    elements: list[strawberry.ID] = strawberry.field(
        description="The ids of its elements."
    )


# ---- Instrument input ----
@pydantic.input(
    models.LightpathGraphInputModel,
    name="InstrumentInput",
    description="An instrument: every element it has, the edges light can take between their ports, and the groups of which one is engaged at a time. Stored once by its content; an optikit state names it and says how it was set.",
)
class InstrumentInput:
    elements: list[OpticalElementInput] = strawberry.field(
        description="Every optical element of the instrument, alternatives included."
    )
    edges: list[LightEdgeInput] = strawberry.field(
        description="The edges light can take between the elements' ports."
    )
    groups: list[ElementGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one element is engaged.",
    )
