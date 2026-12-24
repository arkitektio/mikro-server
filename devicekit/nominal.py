"""What parts are sold as, besides those only light goes through (:mod:`optikit.path`)."""

from enum import Enum
from typing import Annotated

import strawberry
from pydantic import ConfigDict, Field, model_validator

from devicekit.known import Grounded
from devicekit.models import SettingModel, measuring
from kanne_server import quantities
from mrkit.nucleus import Nucleus


@strawberry.enum(description="How a source frees its electrons")
class EmitterType(str, Enum):
    THERMIONIC = "THERMIONIC"
    SCHOTTKY = "SCHOTTKY"
    COLD_FIELD = "COLD_FIELD"


@strawberry.enum(description="What a corrector takes away")
class Aberration(str, Enum):
    SPHERICAL = "SPHERICAL"
    CHROMATIC = "CHROMATIC"


@strawberry.enum(
    description="Where in an electron column a part acts. CONDENSER: Before the specimen. OBJECTIVE: At it. PROJECTOR: Behind it"
)
class ColumnPosition(str, Enum):
    CONDENSER = "CONDENSER"
    OBJECTIVE = "OBJECTIVE"
    PROJECTOR = "PROJECTOR"


@strawberry.enum(
    description="How a coil is built, as DICOM's Receive (0018,9043) and Transmit Coil Type (0018,9051) name it"
)
class CoilType(str, Enum):
    BODY = "BODY"
    VOLUME = "VOLUME"
    SURFACE = "SURFACE"
    MULTICOIL = "MULTICOIL"
    EXTREMITY = "EXTREMITY"


@strawberry.enum(
    description="What sort of electrode it is. PATCH_PIPETTE: Glass, sealed to a membrane. SHARP: Glass, pushed through it. FIELD: One contact outside the cells. PROBE: A shank with many contacts. ARRAY: Contacts in the bottom of a dish. REFERENCE: What the others are measured against",
)
class ElectrodeType(str, Enum):
    PATCH_PIPETTE = "PATCH_PIPETTE"
    SHARP = "SHARP"
    FIELD = "FIELD"
    PROBE = "PROBE"
    ARRAY = "ARRAY"
    REFERENCE = "REFERENCE"


_EnergySpread = Annotated[quantities.GenericQuantity | None, measuring("0.7 eV")]
_Diameter = Annotated[quantities.Length | None, Field(gt=0)]
_Count = Annotated[int | None, Field(ge=1)]


class Nominal(Grounded):
    """What a part is sold as, with how some of it is known."""

    model_config = ConfigDict(extra="forbid")


class ApertureNominal(Nominal):
    """One hole. A strip of them is a CHANGER."""

    diameter: _Diameter = None
    column: ColumnPosition | None = None  # the lens it belongs to


class ElectronSourceNominal(Nominal):
    emitter: EmitterType | None = None
    material: str | None = None  # of its tip
    energy_spread: _EnergySpread = None


class ElectronLensNominal(Nominal):
    column: ColumnPosition | None = None
    spherical_aberration: quantities.Length | None = None  # Cs
    chromatic_aberration: quantities.Length | None = None  # Cc
    focal_length: quantities.Length | None = None


class CorrectorNominal(Nominal):
    corrects: list[Aberration] | None = None
    column: ColumnPosition | None = None  # CONDENSER corrects the probe


class MonochromatorNominal(Nominal):
    energy_spread: _EnergySpread = None


class EnergyFilterNominal(Nominal):
    in_column: bool | None = None  # None: not stated


class IonColumnNominal(Nominal):
    species: str | None = None  # 'Ga', 'Xe'


class XrayTubeNominal(Nominal):
    material: str | None = None  # of its anode: 'W', 'Mo'


class MagnetNominal(Nominal):
    field_strength: quantities.MagneticFluxDensity | None = None
    bore: quantities.Length | None = None


class GradientNominal(Nominal):
    max_amplitude: Annotated[
        quantities.GenericQuantity | None, measuring("45 mT/m")
    ] = None
    max_slew_rate: Annotated[
        quantities.GenericQuantity | None, measuring("200 T/m/s")
    ] = None


class CoilNominal(Nominal):
    """A coil transmits, receives or both: a body coil often does both."""

    coil_type: CoilType | None = None
    transmits: bool | None = None  # None: not stated
    receives: bool | None = None
    channels: _Count = None
    nuclei: list[Nucleus] | None = None

    @model_validator(mode="after")
    def _does_something(self) -> "CoilNominal":
        if self.transmits is False and self.receives is False:
            raise ValueError("A coil that neither transmits nor receives is no coil.")
        return self


class ElectrodeNominal(Nominal):
    electrode_type: ElectrodeType | None = None
    resistance: quantities.ElectricalResistance | None = None  # in the bath, unsealed
    contacts: _Count = None
    filling: str | None = None  # the internal solution, as the lab names it


class DigitizerNominal(Nominal):
    bits: _Count = None


class StageNominal(Nominal):
    max_tilt: quantities.Angle | None = None
    cryo: bool | None = None  # None: not stated


class GantryNominal(Nominal):
    bore: _Diameter = None


class CustomNominal(Nominal):
    """What no kind has a field for, under the maker's own names."""

    specs: list[SettingModel] | None = None
