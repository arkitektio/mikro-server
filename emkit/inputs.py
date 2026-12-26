"""GraphQL input types for the hardware of an electron microscope."""

import strawberry
from pydantic import BaseModel
from strawberry.experimental import pydantic

from core.input_unions import parse_union_member, prose_errors, union_member_input
from devicekit.inputs import (
    ComponentGroupInput,
    ConnectionInput,
    SettingInput,
)
from emkit import hardware
from emkit.hardware import (
    Aberration,
    DetectorType,
    EmitterType,
    HardwareKind,
    LensRole,
)
from kanne_server import scalars as kanne_scalars

# ---- The hardware ----


@prose_errors
@strawberry.input(
    name="EmComponentInput",
    description=(
        "One part of an electron microscope, as a discriminated union: `kind` selects a member, and only that member's fields are read -- any other supplied field is rejected. CUSTOM takes a part no kind fits, with free settings. "
        'The member inputs annotated `@unionElementOf(union: "EmComponentInput")` say which fields each kind reads'
    ),
)
class HardwareInput:
    """One part, flat on the wire; ``to_pydantic`` matches it to its member."""

    kind: HardwareKind = strawberry.field(
        description="What the part is. It fixes which of the fields below are read"
    )
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'haadf'. A state names it by this"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    emitter: EmitterType | None = strawberry.field(
        default=None, description="(SOURCE) How it frees its electrons"
    )
    material: str | None = strawberry.field(
        default=None, description="(SOURCE) What it is made of, e.g. 'LaB6'"
    )
    energy_spread: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="(SOURCE, MONOCHROMATOR) The spread of the energies it lets out, e.g. '0.7 eV'",
    )
    role: LensRole | None = strawberry.field(
        default=None,
        description="(LENS, APERTURE, CORRECTOR) Where in the column it acts: an aperture by the lens it belongs to, a corrector by CONDENSER for the probe and OBJECTIVE for the image",
    )
    spherical_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its Cs, e.g. '2.7 mm'"
    )
    chromatic_aberration: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its Cc, e.g. '2.7 mm'"
    )
    focal_length: kanne_scalars.Length | None = strawberry.field(
        default=None, description="(LENS) Its focal length"
    )
    diameter: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(APERTURE) The hole's diameter, e.g. '70 um'. Each hole of a strip is a part, and the strip a group",
    )
    corrects: list[Aberration] | None = strawberry.field(
        default=None, description="(CORRECTOR) What it takes away. Empty: not stated"
    )
    in_column: bool | None = strawberry.field(
        default=None,
        description="(ENERGY_FILTER) Whether it sits in the column (an omega filter) or behind it. Null: not stated",
    )
    detector_type: DetectorType | None = strawberry.field(
        default=None, description="(DETECTOR) How it turns a hit into a signal"
    )
    pixel_size: kanne_scalars.Length | None = strawberry.field(
        default=None,
        description="(DETECTOR) The physical pixel on the chip, e.g. '5 um'. Not the image's pixel size: that is an edge",
    )
    max_tilt: kanne_scalars.Angle | None = strawberry.field(
        default=None, description="(STAGE) How far it tilts, e.g. '70 deg'"
    )
    cryo: bool | None = strawberry.field(
        default=None,
        description="(STAGE) Whether it keeps the specimen cold. Null: not stated",
    )
    species: str | None = strawberry.field(
        default=None, description="(ION_COLUMN) The ions it shoots, e.g. 'Ga'"
    )
    custom_kind: str | None = strawberry.field(
        default=None,
        description="(CUSTOM) What it is, e.g. 'gas injector' or 'beam blanker'",
    )
    description: str | None = strawberry.field(
        default=None, description="(CUSTOM) A free-form description"
    )
    settings: list[SettingInput] | None = strawberry.field(
        default=None, description="(CUSTOM) Its named settings, one value slot each"
    )

    def to_pydantic(self) -> BaseModel:
        """The member `kind` selects, strictly."""
        supplied = {name: getattr(self, name) for name in _WIRE_FIELDS}
        data = {name: value for name, value in supplied.items() if value is not None}
        if "settings" in data:
            data["settings"] = [item.to_pydantic() for item in data["settings"]]
        return parse_union_member(
            dict(hardware.HARDWARE_MEMBERS), data, noun="EM component"
        )


#: Every member's fields: the flat input declares them all.
_WIRE_FIELDS = sorted(
    {
        name
        for member in hardware.HARDWARE_MEMBERS.values()
        for name in member.model_fields
    }
)

#: Referenced by no field, so the schema must be told of them.
hardware_union_types: list[type] = [
    union_member_input(
        "EmComponentInput",
        HardwareInput,
        member,
        f"Em{member.__name__.removesuffix('Model').removesuffix('Hardware')}{'Component' if kind == HardwareKind.CUSTOM else ''}Input",
        kind,
        without=frozenset() if kind == HardwareKind.CUSTOM else frozenset({"settings"}),
    )
    for kind, member in hardware.HARDWARE_MEMBERS.items()
]


@prose_errors
@pydantic.input(
    hardware.EmHardwareModel,
    description="An electron microscope in typed parts: what makes the beam, shapes it, filters it and detects it. Stored once by its content. Keep to the hardware's identity -- voltage, defocus and the detector used belong in the state, or every session makes a new instrument",
)
class EmHardwareInput:
    components: list[HardwareInput] = strawberry.field(
        description="Every part, alternatives included"
    )
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list, description="What the beam goes through after what"
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one part is engaged: the holes of an aperture strip",
    )


# ---- The state ----
