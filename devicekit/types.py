"""GraphQL output types for a device and its settings."""

import strawberry
from strawberry.experimental import pydantic

from devicekit import models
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
