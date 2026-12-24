"""An electron microscope's hardware: what makes the beam, shapes it, filters it and detects it.

As a light path's elements are of a light microscope. The kind says what a part does to the
beam; ``CUSTOM`` is the way out: a part no kind fits, named by what it is, with its own
settings. What the hardware *is* belongs here. How it was set is the state's.
"""

from enum import Enum
from typing import Annotated, Any, Literal

import strawberry
from pydantic import ConfigDict, Discriminator, Field, model_validator

from devicekit.known import Grounded
from devicekit.models import (
    ComponentModel,
    DetectorMode,
    DeviceGraphModel,
    SettingModel,
    measuring,
)
from kanne_server import quantities


@strawberry.enum(
    name="EmComponentKind",
    description="What a part of an electron microscope does to the beam",
)
class HardwareKind(str, Enum):
    MICROSCOPE = "MICROSCOPE"
    SOURCE = "SOURCE"
    LENS = "LENS"
    APERTURE = "APERTURE"
    CORRECTOR = "CORRECTOR"
    MONOCHROMATOR = "MONOCHROMATOR"
    ENERGY_FILTER = "ENERGY_FILTER"
    PHASE_PLATE = "PHASE_PLATE"
    DETECTOR = "DETECTOR"
    STAGE = "STAGE"
    ION_COLUMN = "ION_COLUMN"
    CUSTOM = "CUSTOM"


@strawberry.enum(name="EmEmitterType", description="How a source frees its electrons")
class EmitterType(str, Enum):
    THERMIONIC = "THERMIONIC"
    SCHOTTKY = "SCHOTTKY"
    COLD_FIELD = "COLD_FIELD"


@strawberry.enum(name="EmLensRole", description="Where in the column a lens acts")
class LensRole(str, Enum):
    CONDENSER = "CONDENSER"
    OBJECTIVE = "OBJECTIVE"
    PROJECTOR = "PROJECTOR"


@strawberry.enum(name="EmAberration", description="What a corrector takes away")
class Aberration(str, Enum):
    SPHERICAL = "SPHERICAL"
    CHROMATIC = "CHROMATIC"


@strawberry.enum(
    name="EmDetectorType", description="How a detector turns what hits it into a signal"
)
class DetectorType(str, Enum):
    DIRECT_ELECTRON = "DIRECT_ELECTRON"
    SCINTILLATOR_CAMERA = "SCINTILLATOR_CAMERA"
    SCINTILLATOR = "SCINTILLATOR"
    SEMICONDUCTOR = "SEMICONDUCTOR"
    XRAY = "XRAY"
    FILM = "FILM"


Energy = Annotated[quantities.GenericQuantity | None, measuring("0.7 eV")]


class HardwareBaseModel(ComponentModel, Grounded):
    """A part's identity: its id, maker, model and serial number."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _settings_are_customs(self) -> "HardwareBaseModel":
        if self.settings and self.kind != HardwareKind.CUSTOM:
            raise ValueError(
                f"A {HardwareKind(self.kind).value} has fields of its own and takes no `settings`. What they do not cover is a CUSTOM part, or a setting of the state's `components`."
            )
        return self


class MicroscopeModel(HardwareBaseModel):
    """The system as its maker sells it, where a header's maker, model and serial number belong."""

    kind: Literal[HardwareKind.MICROSCOPE] = HardwareKind.MICROSCOPE  # pyright: ignore[reportIncompatibleVariableOverride]


class SourceModel(HardwareBaseModel):
    kind: Literal[HardwareKind.SOURCE] = HardwareKind.SOURCE  # pyright: ignore[reportIncompatibleVariableOverride]
    emitter: EmitterType | None = None
    material: str | None = None
    energy_spread: Energy = None


class LensModel(HardwareBaseModel):
    kind: Literal[HardwareKind.LENS] = HardwareKind.LENS  # pyright: ignore[reportIncompatibleVariableOverride]
    role: LensRole | None = None
    spherical_aberration: quantities.Length | None = None  # Cs
    chromatic_aberration: quantities.Length | None = None  # Cc
    focal_length: quantities.Length | None = None


class ApertureModel(HardwareBaseModel):
    """One hole. A strip of them is a group, of which one is engaged."""

    kind: Literal[HardwareKind.APERTURE] = HardwareKind.APERTURE  # pyright: ignore[reportIncompatibleVariableOverride]
    diameter: quantities.Length | None = Field(None, gt=0)
    role: LensRole | None = None  # the lens it belongs to


class CorrectorModel(HardwareBaseModel):
    kind: Literal[HardwareKind.CORRECTOR] = HardwareKind.CORRECTOR  # pyright: ignore[reportIncompatibleVariableOverride]
    corrects: list[Aberration] = Field(default_factory=list)
    role: LensRole | None = None  # CONDENSER corrects the probe, OBJECTIVE the image


class MonochromatorModel(HardwareBaseModel):
    kind: Literal[HardwareKind.MONOCHROMATOR] = HardwareKind.MONOCHROMATOR  # pyright: ignore[reportIncompatibleVariableOverride]
    energy_spread: Energy = None


class EnergyFilterModel(HardwareBaseModel):
    kind: Literal[HardwareKind.ENERGY_FILTER] = HardwareKind.ENERGY_FILTER  # pyright: ignore[reportIncompatibleVariableOverride]
    in_column: bool | None = None  # None: not stated


class PhasePlateModel(HardwareBaseModel):
    kind: Literal[HardwareKind.PHASE_PLATE] = HardwareKind.PHASE_PLATE  # pyright: ignore[reportIncompatibleVariableOverride]


class DetectorModel(HardwareBaseModel):
    kind: Literal[HardwareKind.DETECTOR] = HardwareKind.DETECTOR  # pyright: ignore[reportIncompatibleVariableOverride]
    detector_type: DetectorType | None = None
    pixel_size: quantities.Length | None = Field(None, gt=0)  # physical, on the chip
    #: Those it can work in. One: only ever that. Empty: not stated.
    modes: list[DetectorMode] = Field(default_factory=list)


class StageModel(HardwareBaseModel):
    kind: Literal[HardwareKind.STAGE] = HardwareKind.STAGE  # pyright: ignore[reportIncompatibleVariableOverride]
    max_tilt: quantities.Angle | None = None
    cryo: bool | None = None  # None: not stated


class IonColumnModel(HardwareBaseModel):
    """The focused ion beam of a FIB-SEM."""

    kind: Literal[HardwareKind.ION_COLUMN] = HardwareKind.ION_COLUMN  # pyright: ignore[reportIncompatibleVariableOverride]
    species: str | None = None  # 'Ga', 'Xe'


class CustomHardwareModel(HardwareBaseModel):
    """A part no other kind fits: a gas injector, a plasma cleaner, a beam blanker."""

    kind: Literal[HardwareKind.CUSTOM] = HardwareKind.CUSTOM  # pyright: ignore[reportIncompatibleVariableOverride]
    custom_kind: str = Field(min_length=1)
    description: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)


#: Every kind and its model: the union, its inputs and its GraphQL types all derive from it.
HARDWARE_MEMBERS: dict[str, type[HardwareBaseModel]] = {
    HardwareKind.MICROSCOPE.value: MicroscopeModel,
    HardwareKind.SOURCE.value: SourceModel,
    HardwareKind.LENS.value: LensModel,
    HardwareKind.APERTURE.value: ApertureModel,
    HardwareKind.CORRECTOR.value: CorrectorModel,
    HardwareKind.MONOCHROMATOR.value: MonochromatorModel,
    HardwareKind.ENERGY_FILTER.value: EnergyFilterModel,
    HardwareKind.PHASE_PLATE.value: PhasePlateModel,
    HardwareKind.DETECTOR.value: DetectorModel,
    HardwareKind.STAGE.value: StageModel,
    HardwareKind.ION_COLUMN.value: IonColumnModel,
    HardwareKind.CUSTOM.value: CustomHardwareModel,
}

Hardware = Annotated[
    MicroscopeModel
    | SourceModel
    | LensModel
    | ApertureModel
    | CorrectorModel
    | MonochromatorModel
    | EnergyFilterModel
    | PhasePlateModel
    | DetectorModel
    | StageModel
    | IonColumnModel
    | CustomHardwareModel,
    Discriminator("kind"),
]


class EmHardwareModel(DeviceGraphModel):
    """An electron microscope in typed parts. Stored and hashed like any other device graph."""

    components: list[Hardware] = Field(min_length=1)  # pyright: ignore[reportIncompatibleVariableOverride]


def device_graph(graph: dict[str, Any]) -> DeviceGraphModel:
    """A stored EM graph: typed where all its parts are, else as the free-form graph it is."""
    kinds = {part.get("kind") for part in graph.get("components") or []}
    if kinds and kinds <= HARDWARE_MEMBERS.keys():
        return EmHardwareModel(**graph)
    return DeviceGraphModel(**graph)
