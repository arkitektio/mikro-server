"""GraphQL output types for a device and its settings."""

import strawberry
from strawberry.experimental import pydantic

from devicekit import known, models
from kanne_server import scalars as kanne_scalars


@pydantic.type(
    models.SettingModel,
    description="One named device setting, exactly one value slot filled",
)
class Setting:
    name: str = strawberry.field(description="The setting's name on the device")
    quantity: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The value as a unit-carrying quantity, when the setting has one",
    )
    number: float | None = strawberry.field(
        default=None, description="The value as a bare number"
    )
    text: str | None = strawberry.field(default=None, description="The value as text")
    flag: bool | None = strawberry.field(
        default=None, description="The value as a flag"
    )


@pydantic.type(
    known.BasisModel,
    name="NominalBasis",
    description="How one nominal value is known, where it was not read off the part",
)
class Basis:
    of: str = strawberry.field(description="Which value, e.g. 'pulse_width'")
    known_by: known.KnownBy = strawberry.field(description="How it is known")
    reason: str | None = strawberry.field(
        default=None,
        description="Why it is known like that: what it was worked out from, or where it was taken from",
    )


@pydantic.type(
    models.DeviceStateModel, description="One hardware device's recorded state"
)
class DeviceState:
    label: str = strawberry.field(description="The device's identity in the setup")
    kind: str | None = strawberry.field(
        default=None, description="A free-form device kind"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="The device's named settings"
    )


@pydantic.type(
    models.ComponentModel,
    name="DeviceComponent",
    description="One part of an instrument that is not a light path: a scanner, a coil, an amplifier, a headstage",
)
class Component:
    id: strawberry.ID = strawberry.field(description="Its id in the instrument")
    kind: str = strawberry.field(description="A free-form kind")
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Nominal specs"
    )


@pydantic.type(
    models.ConnectionModel,
    name="DeviceConnection",
    description="A wire between two components",
)
class Connection:
    id: strawberry.ID = strawberry.field(description="Its id")
    source: strawberry.ID = strawberry.field(description="The source component's id")
    target: strawberry.ID = strawberry.field(description="The target component's id")
    source_port: str | None = strawberry.field(
        default=None, description="The output it leaves"
    )
    target_port: str | None = strawberry.field(
        default=None, description="The input it enters"
    )


@pydantic.type(
    models.ComponentGroupModel,
    name="DeviceComponentGroup",
    description="Components of which at most one is engaged at a time",
)
class ComponentGroup:
    name: str = strawberry.field(description="The group's name")
    components: list[strawberry.ID] = strawberry.field(
        description="The ids of its components"
    )


@pydantic.type(
    models.DeviceGraphModel,
    description="An instrument that is not a light path: its components, their wiring and its groups",
)
class DeviceGraph:
    components: list[Component] = strawberry.field(description="Every component")
    connections: list[Connection] = strawberry.field(description="The wires")
    groups: list[ComponentGroup] = strawberry.field(
        description="Groups of which at most one component is engaged"
    )


@pydantic.type(
    models.ComponentStateModel,
    name="DeviceComponentState",
    description="How one component of the instrument was set",
)
class ComponentState:
    component: strawberry.ID = strawberry.field(
        description="The component's id in the instrument"
    )
    engaged: bool | None = strawberry.field(
        default=None, description="Whether it was in use"
    )
    settings: list[Setting] = strawberry.field(
        default_factory=list, description="Its named settings"
    )
