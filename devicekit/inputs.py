"""GraphQL input types for a device and its settings."""

import strawberry
from strawberry.experimental import pydantic

from devicekit import models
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
