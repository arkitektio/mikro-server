"""GraphQL input types for a device and its settings."""

import strawberry
from strawberry.experimental import pydantic

from devicekit import known, models
from kanne_server import scalars as kanne_scalars


@pydantic.input(
    models.SettingModel,
    description="One named device setting with exactly one value slot filled: a quantity when the setting carries a unit, else a number, text or flag. A setting holding two values is two settings",
)
class SettingInput:
    name: str = strawberry.field(
        description="The setting's name on the device, e.g. 'power', 'gain', 'lowpass'"
    )
    quantity: kanne_scalars.GenericQuantity | None = strawberry.field(
        default=None,
        description="The value as a unit-carrying quantity, e.g. '20 mW', '10 kHz'",
    )
    number: float | None = strawberry.field(
        default=None, description="The value as a bare number, for a unitless setting"
    )
    text: str | None = strawberry.field(
        default=None, description="The value as text, e.g. a named position 'GFP'"
    )
    flag: bool | None = strawberry.field(
        default=None, description="The value as a flag, e.g. shutter open"
    )


@pydantic.input(
    known.BasisModel,
    name="NominalBasisInput",
    description="How one nominal value is known, where it was not read off the part",
)
class BasisInput:
    of: str = strawberry.field(
        description="Which of the values beside it, by its name, e.g. 'pulseWidth'"
    )
    known_by: known.KnownBy = strawberry.field(
        description="How it is known: MEASURED, INFERRED or ASSUMED. Never SET: what a part was set to belongs in the recording"
    )
    reason: str | None = strawberry.field(
        default=None,
        description="Why it is known like that. What is INFERRED or ASSUMED has one: what it was worked out from, or where it was taken from",
    )


@pydantic.input(
    models.DeviceStateModel,
    description="One hardware device's recorded state: its identity in the setup plus its settings at this coordinate",
)
class DeviceStateInput:
    label: str = strawberry.field(
        description="The device's identity in the setup, e.g. 'filter-wheel-1'"
    )
    kind: str | None = strawberry.field(
        default=None,
        description="A free-form device kind, e.g. 'laser', 'amplifier', 'coil'",
    )
    settings: list[SettingInput] = strawberry.field(
        default_factory=list,
        description="The device's named settings, one value slot each",
    )


@pydantic.input(
    models.ComponentModel,
    name="DeviceComponentInput",
    description="One part of an instrument that is not a light path: a scanner, a coil, an amplifier, a headstage. Its identity and nominal specs, never how it was set",
)
class ComponentInput:
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, authored, e.g. 'scanner' or 'headstage-1'. A state names it by this"
    )
    kind: str = strawberry.field(
        description="A free-form kind, e.g. 'scanner', 'receive coil', 'amplifier', 'headstage'"
    )
    label: str | None = strawberry.field(default=None, description="A display label")
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    settings: list[SettingInput] = strawberry.field(
        default_factory=list,
        description="Nominal specs, e.g. field strength '3 T' or feedback resistor '500 Mohm'",
    )


@pydantic.input(
    models.ConnectionModel,
    name="DeviceConnectionInput",
    description="A wire between two components, e.g. headstage to amplifier channel 1",
)
class ConnectionInput:
    source: strawberry.ID = strawberry.field(description="The source component's id")
    target: strawberry.ID = strawberry.field(description="The target component's id")
    source_port: str | None = strawberry.field(
        default=None, description="The output it leaves, e.g. 'out'"
    )
    target_port: str | None = strawberry.field(
        default=None, description="The input it enters, e.g. 'AI0' or 'channel 1'"
    )
    id: strawberry.ID | None = strawberry.field(
        default=None, description="Its id; defaults to `source:port->target:port`"
    )


@pydantic.input(
    models.ComponentGroupModel,
    name="DeviceComponentGroupInput",
    description="Components of which at most one is engaged at a time",
)
class ComponentGroupInput:
    name: str = strawberry.field(description="The group's name, e.g. 'receive coils'")
    components: list[strawberry.ID] = strawberry.field(
        description="The ids of its components"
    )


@pydantic.input(
    models.DeviceGraphModel,
    description="An instrument that is not a light path: its components, their wiring and its groups. Stored once by its content",
)
class DeviceGraphInput:
    components: list[ComponentInput] = strawberry.field(
        description="Every component, alternatives included"
    )
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list, description="The wires between them"
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one component is engaged",
    )


@pydantic.input(
    models.ComponentStateModel,
    name="DeviceComponentStateInput",
    description="How one component of the instrument was set",
)
class ComponentStateInput:
    component: strawberry.ID = strawberry.field(
        description="The component's id in the instrument"
    )
    engaged: bool | None = strawberry.field(
        default=None,
        description="Whether it was in use: the coil that received, the headstage that recorded",
    )
    settings: list[SettingInput] = strawberry.field(
        default_factory=list, description="Its named settings at this coordinate"
    )
