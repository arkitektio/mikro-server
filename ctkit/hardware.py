"""A CT scanner's hardware: what makes the X-rays, turns around the subject and detects them.

What the hardware *is* belongs here. How it was set is in the recording. ``CUSTOM`` is the way out: a
part no kind fits, named by what it is, with its own settings.
"""

from enum import Enum
from typing import Annotated, Literal

import strawberry
from pydantic import ConfigDict, Discriminator, Field, model_validator

from devicekit.known import Grounded
from devicekit.models import ComponentModel, DeviceGraphModel, SettingModel
from kanne_server import quantities


@strawberry.enum(name="CtComponentKind", description="What a part of a CT scanner is")
class HardwareKind(str, Enum):
    SCANNER = "SCANNER"
    TUBE = "TUBE"
    FILTER = "FILTER"
    GANTRY = "GANTRY"
    TABLE = "TABLE"
    DETECTOR = "DETECTOR"
    CUSTOM = "CUSTOM"


@strawberry.enum(
    name="CtDetectorType", description="How a detector turns X-rays into a signal"
)
class DetectorType(str, Enum):
    ENERGY_INTEGRATING = "ENERGY_INTEGRATING"
    PHOTON_COUNTING = "PHOTON_COUNTING"
    FLAT_PANEL = "FLAT_PANEL"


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


class ScannerModel(HardwareBaseModel):
    """The system as its maker sells it, where a header's maker, model and serial number belong."""

    kind: Literal[HardwareKind.SCANNER] = HardwareKind.SCANNER  # pyright: ignore[reportIncompatibleVariableOverride]


class TubeModel(HardwareBaseModel):
    """What makes the X-rays. A dual-source scanner has two."""

    kind: Literal[HardwareKind.TUBE] = HardwareKind.TUBE  # pyright: ignore[reportIncompatibleVariableOverride]
    anode: str | None = None  # 'W', 'Mo'


class FilterModel(HardwareBaseModel):
    """A sheet or a bow-tie that takes away soft X-rays."""

    kind: Literal[HardwareKind.FILTER] = HardwareKind.FILTER  # pyright: ignore[reportIncompatibleVariableOverride]
    material: str | None = None
    thickness: quantities.Length | None = Field(None, gt=0)


class GantryModel(HardwareBaseModel):
    """What tube and detector turn on; on a micro-CT, what turns the subject."""

    kind: Literal[HardwareKind.GANTRY] = HardwareKind.GANTRY  # pyright: ignore[reportIncompatibleVariableOverride]
    bore: quantities.Length | None = Field(None, gt=0)


class TableModel(HardwareBaseModel):
    """What moves the subject through."""

    kind: Literal[HardwareKind.TABLE] = HardwareKind.TABLE  # pyright: ignore[reportIncompatibleVariableOverride]


class DetectorModel(HardwareBaseModel):
    kind: Literal[HardwareKind.DETECTOR] = HardwareKind.DETECTOR  # pyright: ignore[reportIncompatibleVariableOverride]
    detector_type: DetectorType | None = None
    rows: int | None = Field(None, ge=1)
    pixel_size: quantities.Length | None = Field(None, gt=0)  # physical, on the chip


class CustomHardwareModel(HardwareBaseModel):
    """A part no other kind fits: a contrast injector, a respiratory gate."""

    kind: Literal[HardwareKind.CUSTOM] = HardwareKind.CUSTOM  # pyright: ignore[reportIncompatibleVariableOverride]
    custom_kind: str = Field(min_length=1)
    description: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)


#: Every kind and its model: the union, its inputs and its GraphQL types all derive from it.
HARDWARE_MEMBERS: dict[str, type[HardwareBaseModel]] = {
    HardwareKind.SCANNER.value: ScannerModel,
    HardwareKind.TUBE.value: TubeModel,
    HardwareKind.FILTER.value: FilterModel,
    HardwareKind.GANTRY.value: GantryModel,
    HardwareKind.TABLE.value: TableModel,
    HardwareKind.DETECTOR.value: DetectorModel,
    HardwareKind.CUSTOM.value: CustomHardwareModel,
}

Hardware = Annotated[
    ScannerModel
    | TubeModel
    | FilterModel
    | GantryModel
    | TableModel
    | DetectorModel
    | CustomHardwareModel,
    Discriminator("kind"),
]


class CtHardwareModel(DeviceGraphModel):
    """A CT scanner in typed parts."""

    components: list[Hardware] = Field(min_length=1)  # pyright: ignore[reportIncompatibleVariableOverride]
