"""The parts an instrument can have: one list, whatever sort of machine it is.

A part's kind says what it is and not which machine it is in: a stage is a stage under an objective,
in an electron column and in a scanner's bore. So a microscope inside an MR scanner is one instrument,
and a recording speaks of all of its parts alike.

What a part *is* belongs here. How it was set is the recording's (:mod:`recordkit.settings`).
``CUSTOM`` is the way out: a part no kind fits, named by what it is.
"""

from collections.abc import Iterator, Mapping
from enum import Enum
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional

import strawberry
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    create_model,
    field_validator,
    model_validator,
)

from devicekit.known import Grounded
from devicekit.nominal import (
    ApertureNominal,
    CoilNominal,
    CorrectorNominal,
    CustomNominal,
    DigitizerNominal,
    ElectrodeNominal,
    ElectronLensNominal,
    ElectronSourceNominal,
    EnergyFilterNominal,
    GantryNominal,
    GradientNominal,
    IonColumnNominal,
    MagnetNominal,
    MonochromatorNominal,
    StageNominal,
    XrayTubeNominal,
)
from lightpath.objects.models import Pose3DModel
from optikit import path as optics
from optikit.path import IdentifierModel, PathElementSubkind


@strawberry.enum(
    description="What a part of an instrument is. One list for every machine, as one instrument can be several: a microscope inside an MR scanner"
)
class InstrumentElementKind(str, Enum):
    LASER = "LASER"
    LAMP = "LAMP"
    LENS = "LENS"
    OBJECTIVE = "OBJECTIVE"
    MIRROR = "MIRROR"
    BEAM_SPLITTER = "BEAM_SPLITTER"
    FILTER = "FILTER"
    SCANNER = "SCANNER"
    PINHOLE = "PINHOLE"
    APERTURE = "APERTURE"
    POLARIZER = "POLARIZER"
    WAVEPLATE = "WAVEPLATE"
    PHASE_PLATE = "PHASE_PLATE"
    MODULATOR = "MODULATOR"
    DISPERSER = "DISPERSER"
    DETECTOR = "DETECTOR"
    CAMERA = "CAMERA"
    CHANGER = "CHANGER"
    ELECTRON_SOURCE = "ELECTRON_SOURCE"
    ELECTRON_LENS = "ELECTRON_LENS"
    CORRECTOR = "CORRECTOR"
    MONOCHROMATOR = "MONOCHROMATOR"
    ENERGY_FILTER = "ENERGY_FILTER"
    ION_COLUMN = "ION_COLUMN"
    XRAY_TUBE = "XRAY_TUBE"
    MAGNET = "MAGNET"
    GRADIENT = "GRADIENT"
    COIL = "COIL"
    SHIM = "SHIM"
    ELECTRODE = "ELECTRODE"
    HEADSTAGE = "HEADSTAGE"
    AMPLIFIER = "AMPLIFIER"
    STIMULATOR = "STIMULATOR"
    DIGITIZER = "DIGITIZER"
    SAMPLE = "SAMPLE"
    STAGE = "STAGE"
    BATH = "BATH"
    GANTRY = "GANTRY"
    CONSOLE = "CONSOLE"
    CUSTOM = "CUSTOM"


Kind = InstrumentElementKind


# ---- Edges, and which kind of part each can leave and enter ----


@strawberry.enum(
    description="What goes from one part to another. LIGHT: Visible or not, as far as optics shape it. ELECTRON: A beam of electrons. XRAY: X-rays. ION: A beam of ions. RADIO: Radio waves, between a coil and the spins. FIELD: A magnetic field. WIRE: An electric signal: what an electrode picked up, or a trigger"
)
class InstrumentEdgeKind(str, Enum):
    LIGHT = "LIGHT"
    ELECTRON = "ELECTRON"
    XRAY = "XRAY"
    ION = "ION"
    RADIO = "RADIO"
    FIELD = "FIELD"
    WIRE = "WIRE"


_E = InstrumentEdgeKind
_BEAMS = frozenset({_E.LIGHT, _E.ELECTRON, _E.XRAY, _E.ION})
_NONE: frozenset[InstrumentEdgeKind] = frozenset()
_LIGHT, _ELECTRONS, _RADIO = (
    frozenset({one}) for one in (_E.LIGHT, _E.ELECTRON, _E.RADIO)
)
_ALL = frozenset(_E) - {_E.WIRE}

#: What enters and leaves each kind, besides wires, which go anywhere but into a sample. A kind that
#: is not listed has wires only.
PORTS: dict[Kind, tuple[frozenset[_E], frozenset[_E]]] = {
    **dict.fromkeys((Kind.LASER, Kind.LAMP), (_NONE, _LIGHT)),
    **dict.fromkeys(
        (
            Kind.LENS,
            Kind.OBJECTIVE,
            Kind.MIRROR,
            Kind.BEAM_SPLITTER,
            Kind.SCANNER,
            Kind.PINHOLE,
            Kind.POLARIZER,
            Kind.WAVEPLATE,
            Kind.MODULATOR,
            Kind.DISPERSER,
        ),
        (_LIGHT, _LIGHT),
    ),
    Kind.FILTER: (_LIGHT | {_E.XRAY}, _LIGHT | {_E.XRAY}),
    Kind.PHASE_PLATE: (_LIGHT | _ELECTRONS, _LIGHT | _ELECTRONS),
    Kind.APERTURE: (_BEAMS, _BEAMS),
    **dict.fromkeys((Kind.DETECTOR, Kind.CAMERA), (_BEAMS, _NONE)),
    Kind.ELECTRON_SOURCE: (_NONE, _ELECTRONS),
    **dict.fromkeys(
        (Kind.ELECTRON_LENS, Kind.CORRECTOR, Kind.MONOCHROMATOR, Kind.ENERGY_FILTER),
        (_ELECTRONS, _ELECTRONS),
    ),
    Kind.ION_COLUMN: (_NONE, frozenset({_E.ION})),
    Kind.XRAY_TUBE: (_NONE, frozenset({_E.XRAY})),
    **dict.fromkeys(
        (Kind.MAGNET, Kind.GRADIENT, Kind.SHIM), (_NONE, frozenset({_E.FIELD}))
    ),
    Kind.COIL: (_RADIO, _RADIO),
    Kind.SAMPLE: (
        _ALL,
        _ALL - {_E.FIELD},
    ),
    Kind.CUSTOM: (_ALL, _ALL),
}
#: The only parts a wire joins to a sample: what touches it.
TOUCHING = (Kind.ELECTRODE, Kind.CUSTOM)


# ---- What they are sold as ----

#: What a part of each kind can be sold as; a kind that is not listed has no nominal values.
NOMINALS: dict[Kind, type[Grounded]] = {
    Kind.LASER: optics.SourceNominal,
    Kind.LAMP: optics.SourceNominal,
    Kind.LENS: optics.LensNominal,
    Kind.OBJECTIVE: optics.ObjectiveNominal,
    Kind.BEAM_SPLITTER: optics.SplitterNominal,
    Kind.FILTER: optics.FilterNominal,
    Kind.WAVEPLATE: optics.WaveplateNominal,
    Kind.PHASE_PLATE: optics.PhasePlateNominal,
    Kind.DISPERSER: optics.DisperserNominal,
    Kind.DETECTOR: optics.DetectorNominal,
    Kind.CAMERA: optics.CameraNominal,
    Kind.APERTURE: ApertureNominal,
    Kind.ELECTRON_SOURCE: ElectronSourceNominal,
    Kind.ELECTRON_LENS: ElectronLensNominal,
    Kind.CORRECTOR: CorrectorNominal,
    Kind.MONOCHROMATOR: MonochromatorNominal,
    Kind.ENERGY_FILTER: EnergyFilterNominal,
    Kind.ION_COLUMN: IonColumnNominal,
    Kind.XRAY_TUBE: XrayTubeNominal,
    Kind.MAGNET: MagnetNominal,
    Kind.GRADIENT: GradientNominal,
    Kind.COIL: CoilNominal,
    Kind.ELECTRODE: ElectrodeNominal,
    Kind.DIGITIZER: DigitizerNominal,
    Kind.STAGE: StageNominal,
    Kind.GANTRY: GantryNominal,
    Kind.CUSTOM: CustomNominal,
}


def part_kind(kind: Kind) -> str:
    """The kind a part of the database has. A camera was a CCD there first."""
    return optics.PathElementKind.CCD.value if kind is Kind.CAMERA else kind.value


#: The same by the kinds parts of the database have.
NOMINAL_BY_PART_KIND: Mapping[str, type[Grounded]] = {
    part_kind(kind): nominal for kind, nominal in NOMINALS.items()
}


# ---- The parts ----


class Element(BaseModel):
    """One part of an instrument: which one it is, and what it is."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    label: str | None = None
    behaviour: str | None = None  # the vendor's own kind: "nikon/filter-turret"
    identifiers: list[IdentifierModel] = Field(default_factory=list)
    manufacturer: str | None = None
    model: str | None = None
    serial_number: str | None = None
    pose: Pose3DModel | None = None

    @property
    def is_a(self) -> Kind:
        """Its kind."""
        return self.kind  # pyright: ignore[reportAttributeAccessIssue]

    @property
    def sold_as(self) -> Any:  # noqa: ANN401 -- the nominal values of its kind
        """What it is sold as; None when nobody said, or its kind has no such values."""
        return getattr(self, "nominal", None)

    def carries(self) -> Iterator[str]:
        """The ids of what it holds, or has in one of its slots."""
        yield from getattr(self, "holds", None) or ()


class _Holder(Element):
    """What other parts, or the sample, are on or in."""

    holds: list[str] = Field(default_factory=list)

    @field_validator("holds")
    @classmethod
    def _each_once(cls, holds: list[str]) -> list[str]:
        if len(set(holds)) != len(holds):
            raise ValueError(f"A part holds another once, not {holds}.")
        return holds


class Slot(BaseModel):
    """One slot of a changer, and the part in it. None: an empty slot."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    holds: str | None = None


class _Changer(Element):
    """A turret, wheel or slider: beams meet it, and through it what was in the beam."""

    #: Every slot the recordings use. Which one, when, is a setting.
    slots: list[Slot] | None = None

    @model_validator(mode="after")
    def _slots_have_names(self) -> "_Changer":
        names = [slot.name for slot in self.slots or ()]
        if len(set(names)) != len(names):
            raise ValueError(f"Changer {self.id!r} has two slots of one name.")
        return self

    def carries(self) -> Iterator[str]:
        for slot in self.slots or ():
            if slot.holds is not None:
                yield slot.holds


class _Modulator(Element):
    """A device that shapes a beam as it is told to, in space or time."""

    subkind: PathElementSubkind | None = None  # None: not stated


class _Custom(_Holder):
    """A part no other kind fits: a gas injector, a motion tracker, a treadmill."""

    custom_kind: str = Field(min_length=1)
    description: str | None = None


_BASES: dict[Kind, type[Element]] = {
    Kind.STAGE: _Holder,
    Kind.BATH: _Holder,
    Kind.GANTRY: _Holder,
    Kind.CHANGER: _Changer,
    Kind.MODULATOR: _Modulator,
    Kind.CUSTOM: _Custom,
}


def _element(kind: Kind) -> type[Element]:
    fields: dict[str, Any] = {"kind": (Literal[kind], kind)}
    if kind in NOMINALS:
        fields["nominal"] = (Optional[NOMINALS[kind]], None)  # noqa: UP045 -- built, not written
    name = kind.value.title().replace("_", "")
    return create_model(name, __base__=_BASES.get(kind, Element), **fields)


#: Each kind's strict member, by its kind.
ELEMENTS: dict[Kind, type[Element]] = {kind: _element(kind) for kind in Kind}

#: Any part, told apart by its `kind`.
AnyElement = Annotated[reduce(or_, ELEMENTS.values()), Field(discriminator="kind")]
