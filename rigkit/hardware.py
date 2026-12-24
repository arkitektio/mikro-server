"""An electrophysiology rig's hardware: what touches the cell, and what listens to it.

What the hardware *is* belongs here. How it was set is the recording's. ``CUSTOM`` is the way
out: a part no kind fits, named by what it is, with its own settings.
"""

from enum import Enum
from typing import Annotated, Literal

import strawberry
from pydantic import ConfigDict, Discriminator, Field, model_validator

from devicekit.known import Grounded
from devicekit.models import ComponentModel, DeviceGraphModel, SettingModel
from kanne_server import quantities


@strawberry.enum(
    name="RigComponentKind",
    description="What a part of an electrophysiology rig is",
)
class HardwareKind(str, Enum):
    ELECTRODE = "ELECTRODE"
    HEADSTAGE = "HEADSTAGE"
    AMPLIFIER = "AMPLIFIER"
    STIMULATOR = "STIMULATOR"
    DIGITIZER = "DIGITIZER"
    BATH = "BATH"
    CUSTOM = "CUSTOM"


@strawberry.enum(
    name="RigElectrodeType",
    description="What sort of electrode it is. PATCH_PIPETTE: Glass, sealed to a membrane. SHARP: Glass, pushed through it. FIELD: One contact outside the cells. PROBE: A shank with many contacts. ARRAY: Contacts in the bottom of a dish. REFERENCE: What the others are measured against",
)
class ElectrodeType(str, Enum):
    PATCH_PIPETTE = "PATCH_PIPETTE"
    SHARP = "SHARP"
    FIELD = "FIELD"
    PROBE = "PROBE"
    ARRAY = "ARRAY"
    REFERENCE = "REFERENCE"


class HardwareBaseModel(ComponentModel, Grounded):
    """A part's identity: its id, maker, model and serial number."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _settings_are_customs(self) -> "HardwareBaseModel":
        if self.settings and self.kind != HardwareKind.CUSTOM:
            raise ValueError(
                f"A {HardwareKind(self.kind).value} has fields of its own and takes no `settings`. What they do not cover is a CUSTOM part."
            )
        return self


class ElectrodeModel(HardwareBaseModel):
    """What touches the cell, or lies beside it."""

    kind: Literal[HardwareKind.ELECTRODE] = HardwareKind.ELECTRODE  # pyright: ignore[reportIncompatibleVariableOverride]
    electrode_type: ElectrodeType | None = None
    resistance: quantities.ElectricalResistance | None = None  # in the bath, unsealed
    contacts: int | None = Field(None, ge=1)
    filling: str | None = None  # the internal solution, as the lab names it


class HeadstageModel(HardwareBaseModel):
    """The first amplification, right at the electrode. There is one per cell."""

    kind: Literal[HardwareKind.HEADSTAGE] = HardwareKind.HEADSTAGE  # pyright: ignore[reportIncompatibleVariableOverride]


class AmplifierModel(HardwareBaseModel):
    kind: Literal[HardwareKind.AMPLIFIER] = HardwareKind.AMPLIFIER  # pyright: ignore[reportIncompatibleVariableOverride]


class StimulatorModel(HardwareBaseModel):
    """What sends current through an electrode that does not record."""

    kind: Literal[HardwareKind.STIMULATOR] = HardwareKind.STIMULATOR  # pyright: ignore[reportIncompatibleVariableOverride]


class DigitizerModel(HardwareBaseModel):
    kind: Literal[HardwareKind.DIGITIZER] = HardwareKind.DIGITIZER  # pyright: ignore[reportIncompatibleVariableOverride]
    bits: int | None = Field(None, ge=1)


class BathModel(HardwareBaseModel):
    """What the cells lie in. Its solution and temperature are settings: both are changed."""

    kind: Literal[HardwareKind.BATH] = HardwareKind.BATH  # pyright: ignore[reportIncompatibleVariableOverride]


class CustomHardwareModel(HardwareBaseModel):
    """A part no other kind fits: a puffer, a treadmill."""

    kind: Literal[HardwareKind.CUSTOM] = HardwareKind.CUSTOM  # pyright: ignore[reportIncompatibleVariableOverride]
    custom_kind: str = Field(min_length=1)
    description: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)


#: Every kind and its model: the union, its inputs and its GraphQL types all derive from it.
HARDWARE_MEMBERS: dict[str, type[HardwareBaseModel]] = {
    HardwareKind.ELECTRODE.value: ElectrodeModel,
    HardwareKind.HEADSTAGE.value: HeadstageModel,
    HardwareKind.AMPLIFIER.value: AmplifierModel,
    HardwareKind.STIMULATOR.value: StimulatorModel,
    HardwareKind.DIGITIZER.value: DigitizerModel,
    HardwareKind.BATH.value: BathModel,
    HardwareKind.CUSTOM.value: CustomHardwareModel,
}

Hardware = Annotated[
    ElectrodeModel
    | HeadstageModel
    | AmplifierModel
    | StimulatorModel
    | DigitizerModel
    | BathModel
    | CustomHardwareModel,
    Discriminator("kind"),
]


class RigHardwareModel(DeviceGraphModel):
    """A rig in typed parts."""

    components: list[Hardware] = Field(min_length=1)  # pyright: ignore[reportIncompatibleVariableOverride]
