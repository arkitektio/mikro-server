"""GraphQL output types of an instrument: flat, as it is sent. Built from the strict models."""

from typing import Any

import strawberry

from kanne_server import scalars
from lightpath.objects.types import Pose3D
from optikit.path import LightRole, PathElementSubkind, PathVia
from optikit.path_types import Nominal, PartIdentifier, nominal
from recordkit.instrument import InstrumentModel
from recordkit.parts import Element, InstrumentEdgeKind, InstrumentElementKind


@strawberry.type(description="One slot of a turret, wheel or slider")
class InstrumentSlot:
    name: str = strawberry.field(description="What the machine calls it")
    holds: strawberry.ID | None = strawberry.field(
        description="The id of the part in it; null for an empty slot"
    )


@strawberry.type(
    description="One part of an instrument: which one it is, and what it is. How it was set is in the `recording`"
)
class InstrumentElement:
    id: strawberry.ID = strawberry.field(description="Its id in the instrument")
    kind: InstrumentElementKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(description="Its display name")
    behaviour: str | None = strawberry.field(description="The vendor's own kind")
    identifiers: list[PartIdentifier] = strawberry.field(description="Which part it is")
    manufacturer: str | None = strawberry.field(description="Its maker")
    model: str | None = strawberry.field(description="The maker's model name")
    serial_number: str | None = strawberry.field(description="Its serial number")
    pose: Pose3D | None = strawberry.field(description="Where it sat")
    nominal: Nominal | None = strawberry.field(
        description="What it is sold as: from its part, else as the file said"
    )
    holds: list[strawberry.ID] = strawberry.field(
        description="(STAGE, BATH, GANTRY, CUSTOM) The ids of what is on or in it"
    )
    slots: list[InstrumentSlot] | None = strawberry.field(
        description="(CHANGER) Every slot that was used"
    )
    subkind: PathElementSubkind | None = strawberry.field(
        description="(MODULATOR) What sort of it; null when not stated"
    )
    custom_kind: str | None = strawberry.field(description="(CUSTOM) What it is")
    description: str | None = strawberry.field(description="(CUSTOM) What it does")


@strawberry.type(description="What goes from one part of an instrument to another")
class InstrumentEdge:
    source: strawberry.ID = strawberry.field(description="Where it comes from")
    target: strawberry.ID = strawberry.field(description="Where it goes")
    kind: InstrumentEdgeKind = strawberry.field(description="What goes along it")
    roles: list[LightRole] = strawberry.field(
        default_factory=list, description="(LIGHT) What this light is for"
    )
    photons: int | None = strawberry.field(
        default=None,
        description="(LIGHT) How many photons the sample absorbs at once: 2 for two-photon",
    )
    via: PathVia | None = strawberry.field(
        default=None, description="(LIGHT) How it left the source"
    )
    distance: scalars.Length | None = strawberry.field(
        default=None, description="(LIGHT) How far"
    )
    focused: bool = strawberry.field(
        default=False, description="(LIGHT) As far as focusing put it"
    )
    medium: str | None = strawberry.field(
        default=None, description="(LIGHT) What it went through"
    )
    source_port: str | None = strawberry.field(
        default=None, description="(WIRE) The output it leaves"
    )
    target_port: str | None = strawberry.field(
        default=None, description="(WIRE) The input it enters"
    )


def _element(element: Element) -> InstrumentElement:
    def own(name: str) -> Any:  # noqa: ANN401 -- a field only some kinds have
        return getattr(element, name, None)

    slots = own("slots")
    return InstrumentElement(
        id=strawberry.ID(element.id),
        kind=element.is_a,
        label=element.label,
        behaviour=element.behaviour,
        identifiers=element.identifiers,  # pyright: ignore[reportArgumentType]
        manufacturer=element.manufacturer,
        model=element.model,
        serial_number=element.serial_number,
        pose=element.pose,  # pyright: ignore[reportArgumentType]
        nominal=nominal(element.sold_as),
        holds=[strawberry.ID(held) for held in own("holds") or ()],
        slots=slots and [InstrumentSlot(**dict(slot)) for slot in slots],
        subkind=own("subkind"),
        custom_kind=own("custom_kind"),
        description=own("description"),
    )


def instrument_elements(instrument: InstrumentModel) -> list[InstrumentElement]:
    """Its parts, as they were listed."""
    return [_element(element) for element in instrument.elements]


def instrument_edges(instrument: InstrumentModel) -> list[InstrumentEdge]:
    """What goes between them."""
    return [InstrumentEdge(**dict(edge)) for edge in instrument.edges]
