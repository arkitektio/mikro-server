"""An MR scanner's hardware: what can act on the spins, and what can hear them.

The typed parts of an MR instrument, as a light path's elements are of a microscope. A pulse
train's step names the part that did it, and a part's kind says what it can do: only a coil
excites or reads, only a gradient diffuses. ``CUSTOM`` is the way out: a part no kind fits,
named by what it is, with its own settings, and trusted to do any step.

What the hardware *is* belongs here. What was used, and how it was set, is the state's.
"""

from enum import Enum
from typing import Annotated, Any, Literal

import strawberry
from pydantic import BeforeValidator, ConfigDict, Discriminator, Field, model_validator

from devicekit.models import ComponentModel, DeviceGraphModel, SettingModel
from kanne_server import quantities, scalars
from mrkit.nucleus import Nucleus
from mrkit.train import StepKind


@strawberry.enum(name="MrComponentKind", description="What a part of an MR scanner is")
class HardwareKind(str, Enum):
    SCANNER = "SCANNER"
    MAGNET = "MAGNET"
    GRADIENT = "GRADIENT"
    COIL = "COIL"
    CUSTOM = "CUSTOM"


@strawberry.enum(
    name="MrCoilType",
    description="How a coil is built, as DICOM's Receive (0018,9043) and Transmit Coil Type (0018,9051) name it",
)
class CoilType(str, Enum):
    BODY = "BODY"
    VOLUME = "VOLUME"
    SURFACE = "SURFACE"
    MULTICOIL = "MULTICOIL"
    EXTREMITY = "EXTREMITY"


def _measuring(example: str) -> BeforeValidator:
    """Refuses a quantity that is no ``example``: 45 mT/m is a gradient strength, 45 mT is not."""
    dimension = scalars.generic_quantity_struct(example)["dimension"]

    def check(value: Any) -> Any:  # noqa: ANN401 -- whatever the quantity's own parser takes
        if value is not None:
            given = (
                value
                if isinstance(value, dict)
                else scalars.generic_quantity_struct(value)
            )
            if given["dimension"] != dimension:
                raise ValueError(
                    f"Expected a quantity like {example!r}, but {value!r} is {given['dimension']}."
                )
        return value

    return BeforeValidator(check)


GradientAmplitude = Annotated[quantities.GenericQuantity | None, _measuring("45 mT/m")]
SlewRate = Annotated[quantities.GenericQuantity | None, _measuring("200 T/m/s")]


class HardwareBaseModel(ComponentModel):
    """A part's identity: its id, maker, model and serial number."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _settings_are_customs(self) -> "HardwareBaseModel":
        if self.settings and self.kind != HardwareKind.CUSTOM:
            raise ValueError(
                f"A {HardwareKind(self.kind).value} has fields of its own and takes no `settings`. What they do not cover is a CUSTOM part, or a setting of the state's `components`."
            )
        return self


class ScannerModel(HardwareBaseModel):
    """The system as its maker sells it, where a header's maker, model and serial number belong."""

    kind: Literal[HardwareKind.SCANNER] = HardwareKind.SCANNER  # pyright: ignore[reportIncompatibleVariableOverride]


class MagnetModel(HardwareBaseModel):
    kind: Literal[HardwareKind.MAGNET] = HardwareKind.MAGNET  # pyright: ignore[reportIncompatibleVariableOverride]
    field_strength: quantities.MagneticFluxDensity | None = None
    bore: quantities.Length | None = None


class GradientModel(HardwareBaseModel):
    kind: Literal[HardwareKind.GRADIENT] = HardwareKind.GRADIENT  # pyright: ignore[reportIncompatibleVariableOverride]
    max_amplitude: GradientAmplitude = None
    max_slew_rate: SlewRate = None


class CoilModel(HardwareBaseModel):
    """A coil that transmits, receives or both: a body coil often does both."""

    kind: Literal[HardwareKind.COIL] = HardwareKind.COIL  # pyright: ignore[reportIncompatibleVariableOverride]
    coil_type: CoilType | None = None
    transmits: bool | None = None  # None: not stated
    receives: bool | None = None
    channels: int | None = Field(None, ge=1)
    nuclei: list[Nucleus] = Field(default_factory=list)

    @model_validator(mode="after")
    def _does_something(self) -> "CoilModel":
        if self.transmits is False and self.receives is False:
            raise ValueError(f"Coil {self.id!r} neither transmits nor receives.")
        return self


class CustomHardwareModel(HardwareBaseModel):
    """A part no other kind fits: a shim insert, a head motion tracker, an amplifier."""

    kind: Literal[HardwareKind.CUSTOM] = HardwareKind.CUSTOM  # pyright: ignore[reportIncompatibleVariableOverride]
    custom_kind: str = Field(min_length=1)
    description: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)


#: Every kind and its model: the union, its inputs and its GraphQL types all derive from it.
HARDWARE_MEMBERS: dict[str, type[HardwareBaseModel]] = {
    HardwareKind.SCANNER.value: ScannerModel,
    HardwareKind.MAGNET.value: MagnetModel,
    HardwareKind.GRADIENT.value: GradientModel,
    HardwareKind.COIL.value: CoilModel,
    HardwareKind.CUSTOM.value: CustomHardwareModel,
}

Hardware = Annotated[
    ScannerModel | MagnetModel | GradientModel | CoilModel | CustomHardwareModel,
    Discriminator("kind"),
]


class MrHardwareModel(DeviceGraphModel):
    """An MR instrument in typed parts. Stored and hashed like any other device graph."""

    components: list[Hardware] = Field(min_length=1)  # pyright: ignore[reportIncompatibleVariableOverride]

    def refuse(self, component_id: str, step: StepKind) -> str | None:
        """Why a part cannot have done a step; None when it can, or nobody said it cannot."""
        part = self.component(component_id)
        if part is None or isinstance(part, CustomHardwareModel):
            return None
        if isinstance(part, CoilModel):
            if step in (StepKind.PREPARE, StepKind.EXCITE, StepKind.REFOCUS):
                return "it does not transmit" if part.transmits is False else None
            if step == StepKind.READ:
                return "it does not receive" if part.receives is False else None
            if step == StepKind.SPOIL:  # RF spoiling
                return "it does not transmit" if part.transmits is False else None
        elif isinstance(part, GradientModel) and step in (
            StepKind.DIFFUSE,
            StepKind.SPOIL,
        ):
            return None
        return f"it is a {HardwareKind(part.kind).value}"


def device_graph(graph: dict[str, Any]) -> DeviceGraphModel:
    """A stored MR graph: typed where all its parts are, else as the free-form graph it is."""
    kinds = {part.get("kind") for part in graph.get("components") or []}
    if kinds and kinds <= HARDWARE_MEMBERS.keys():
        return MrHardwareModel(**graph)
    return DeviceGraphModel(**graph)
