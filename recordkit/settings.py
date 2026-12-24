"""The settings of every kind of part: what each is called, and what it takes.

A part says only how it was set itself. What that did at the sample -- an angle of incidence, a
dose, the period of stripes -- is no setting: a machine that says so makes a claim
(:mod:`recordkit.claims`). Times are no settings either: when, and for how long, is where a
setting stands in the recording (:mod:`recordkit.blocks`).
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional

import strawberry
from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from devicekit.models import DetectorMode
from emkit.models import Signal
from kanne_server import scalars
from mrkit.nucleus import Nucleus
from mrkit.train import Trajectory
from recordkit.values import (
    Answer,
    AxisValue,
    Checked,
    ConstantValue,
    Extent,
    Scalar,
    Takes,
    lookups,
)
from rigkit.models import ClampMode


@strawberry.enum(
    description="Which kind of part settings are of. Those of an MR scanner, an electron microscope, a CT scanner and an electrophysiology rig begin with MR_, EM_, CT_ and RIG_"
)
class SettingsKind(str, Enum):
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
    CCD = "CCD"
    SAMPLE = "SAMPLE"
    STAGE = "STAGE"
    CHANGER = "CHANGER"
    CUSTOM = "CUSTOM"
    MR_SCANNER = "MR_SCANNER"
    MR_MAGNET = "MR_MAGNET"
    MR_GRADIENT = "MR_GRADIENT"
    MR_COIL = "MR_COIL"
    MR_TABLE = "MR_TABLE"
    MR_SHIM = "MR_SHIM"
    EM_MICROSCOPE = "EM_MICROSCOPE"
    EM_SOURCE = "EM_SOURCE"
    EM_LENS = "EM_LENS"
    EM_APERTURE = "EM_APERTURE"
    EM_CORRECTOR = "EM_CORRECTOR"
    EM_MONOCHROMATOR = "EM_MONOCHROMATOR"
    EM_ENERGY_FILTER = "EM_ENERGY_FILTER"
    EM_PHASE_PLATE = "EM_PHASE_PLATE"
    EM_DETECTOR = "EM_DETECTOR"
    EM_STAGE = "EM_STAGE"
    EM_ION_COLUMN = "EM_ION_COLUMN"
    EM_SPECIMEN = "EM_SPECIMEN"
    CT_SCANNER = "CT_SCANNER"
    CT_TUBE = "CT_TUBE"
    CT_FILTER = "CT_FILTER"
    CT_GANTRY = "CT_GANTRY"
    CT_TABLE = "CT_TABLE"
    CT_DETECTOR = "CT_DETECTOR"
    RIG_ELECTRODE = "RIG_ELECTRODE"
    RIG_HEADSTAGE = "RIG_HEADSTAGE"
    RIG_AMPLIFIER = "RIG_AMPLIFIER"
    RIG_STIMULATOR = "RIG_STIMULATOR"
    RIG_DIGITIZER = "RIG_DIGITIZER"
    RIG_BATH = "RIG_BATH"


@dataclass(frozen=True)
class Setting:
    """One setting of a kind: what it takes, and where an element's `config` has it."""

    takes: Takes
    #: The way into `config`. Empty: it says whether or which, and no config holds it.
    config: tuple[str, ...] = ()


def _quantity(cls: type[scalars.PintQuantity], *config: str) -> Setting:
    return Setting(Takes(quantity=cls), config)


def _number(
    *config: str,
    whole: bool = False,
    least: float | None = None,
    most: float | None = None,
    above: float | None = None,
) -> Setting:
    takes = Takes(number=not whole, whole=whole, least=least, most=most, above=above)
    return Setting(takes, config)


def _like(example: str) -> Setting:
    return Setting(Takes(like=example))


def _text() -> Setting:
    return Setting(Takes(text=True))


def _one_of(names: type[Enum]) -> Setting:
    return Setting(Takes(text=True, choices=frozenset(name.value for name in names)))


class Selects(str, Enum):
    """What a pulse excited alone."""

    WATER = "WATER"
    FAT = "FAT"


_FLAG = Takes(flag=True)
_LENGTH, _TIME, _ANGLE = scalars.Length, scalars.Duration, scalars.Angle

IN_BEAM, SLOT, OPEN = "in_beam", "slot", "open"
MODE = "mode"
_MODES = Takes(text=True, choices=frozenset(mode.value for mode in DetectorMode))

_SOURCE = {
    "wavelength": _quantity(_LENGTH, "wavelength"),
    "power": _quantity(scalars.Power, "power"),
    "intensity": _number("intensity", least=0, most=1),
}
_DETECTOR = {
    MODE: Setting(_MODES, (MODE,)),
    "gain": _number("gain"),
    "offset": _number("offset"),
    "voltage": _quantity(scalars.ElectricPotential, "voltage"),
    "binning": _number("binning", whole=True, least=1),
    "dead_time": _quantity(_TIME, "dead_time"),
    "time_resolution": _quantity(_TIME, "time_resolution"),
}
_APERTURE = {
    "diameter": _quantity(_LENGTH, "diameter"),
    "inner_diameter": _quantity(_LENGTH, "inner_diameter"),
}
_ROTATION = {"angle": _quantity(_ANGLE, "angle")}

#: The settings of each kind of a light path's elements, besides `in_beam`.
_OWN: dict[SettingsKind, dict[str, Setting]] = {
    SettingsKind.LASER: _SOURCE,
    SettingsKind.LAMP: _SOURCE,
    SettingsKind.LENS: {},
    SettingsKind.OBJECTIVE: {
        "focus": _quantity(_LENGTH, "focus"),
        "correction_collar": _quantity(_LENGTH, "correction_collar"),
        "iris": _quantity(_LENGTH, "iris"),
    },
    # Its own angle. Where that sent the light is for whoever simulates it.
    SettingsKind.MIRROR: {"tilt": _quantity(_ANGLE)},
    SettingsKind.BEAM_SPLITTER: {},
    SettingsKind.FILTER: {
        "band_min": _quantity(_LENGTH, "band", "min"),
        "band_max": _quantity(_LENGTH, "band", "max"),
        "transmission": _number("transmission", least=0, most=1),
    },
    SettingsKind.SCANNER: {
        "zoom": _number("zoom", above=0),
        "bidirectional": Setting(_FLAG, ("bidirectional",)),
    },
    SettingsKind.PINHOLE: _APERTURE,
    SettingsKind.APERTURE: _APERTURE,
    SettingsKind.POLARIZER: _ROTATION,
    SettingsKind.WAVEPLATE: _ROTATION,
    SettingsKind.PHASE_PLATE: {},
    SettingsKind.MODULATOR: {
        OPEN: Setting(_FLAG),
        "angle": _quantity(_ANGLE, "angle"),
        "phase": _quantity(_ANGLE, "phase"),
    },
    SettingsKind.DISPERSER: {},
    SettingsKind.DETECTOR: _DETECTOR,
    SettingsKind.CCD: _DETECTOR,
    SettingsKind.SAMPLE: {
        "temperature": _quantity(scalars.Temperature, "temperature"),
        "humidity": _number("humidity", least=0, most=1),
        "co2": _number("co2", least=0, most=1),
    },
    SettingsKind.STAGE: {
        axis: _quantity(_LENGTH, "position", axis) for axis in ("x", "y", "z")
    },
    SettingsKind.CHANGER: {SLOT: Setting(Takes(text=True))},
    SettingsKind.CUSTOM: {},
}

#: Kinds that are where the light goes to, and are never taken out of it.
_ALWAYS_THERE = (SettingsKind.SAMPLE, SettingsKind.STAGE)
_IN_BEAM = {IN_BEAM: Setting(_FLAG)}

#: What moves the subject, on any scanner.
_TABLE = {
    **{axis: _quantity(_LENGTH) for axis in ("x", "y", "z")},
    "patient_position": _text(),
}

#: A coil has settings as a transmitter and as a receiver: a body coil is often both.
_MR: dict[SettingsKind, dict[str, Setting]] = {
    SettingsKind.MR_SCANNER: {
        "imaging_frequency": _quantity(scalars.Frequency),
        "nucleus": _one_of(Nucleus),
    },
    SettingsKind.MR_MAGNET: {},
    SettingsKind.MR_GRADIENT: {
        "b_value": _like("1000 s/mm**2"),
        **{f"direction_{axis}": _number(least=-1, most=1) for axis in ("x", "y", "z")},
        "gradient_duration": _quantity(_TIME),
        "gradient_separation": _quantity(_TIME),
        "velocity_encoding": _like("150 cm/s"),
        "flow_compensated": Setting(_FLAG),
        "angle": _quantity(_ANGLE),
        "trajectory": _one_of(Trajectory),
    },
    SettingsKind.MR_COIL: {
        "flip_angle": _quantity(_ANGLE),
        "thickness": _quantity(_LENGTH),
        "pixel_bandwidth": _quantity(scalars.Frequency),
        "elements": _text(),
        "reference_voltage": _quantity(scalars.ElectricPotential),
        "selects": _one_of(Selects),
        "multiband_factor": _number(whole=True, least=1),
    },
    SettingsKind.MR_TABLE: _TABLE,
    SettingsKind.MR_SHIM: {},
}

_BEAM = {
    "voltage": _quantity(scalars.ElectricPotential),
    "current": _quantity(scalars.ElectricCurrent),
}
_EM: dict[SettingsKind, dict[str, Setting]] = {
    SettingsKind.EM_MICROSCOPE: {"pressure": _quantity(scalars.Pressure)},
    SettingsKind.EM_SOURCE: _BEAM,
    SettingsKind.EM_LENS: {
        "defocus": _quantity(_LENGTH),
        "working_distance": _quantity(_LENGTH),
        "convergence_angle": _quantity(_ANGLE),
        "magnification": _number(above=0),
        "camera_length": _quantity(_LENGTH),
    },
    SettingsKind.EM_APERTURE: _IN_BEAM,
    SettingsKind.EM_CORRECTOR: _IN_BEAM,
    SettingsKind.EM_MONOCHROMATOR: _IN_BEAM,
    SettingsKind.EM_ENERGY_FILTER: {
        **_IN_BEAM,
        "energy_loss": _quantity(scalars.Energy),
        "energy_width": _quantity(scalars.Energy),
    },
    SettingsKind.EM_PHASE_PLATE: _IN_BEAM,
    SettingsKind.EM_DETECTOR: {
        "signal": Setting(Takes(text=True, choices=frozenset(s.value for s in Signal))),
        "inner_angle": _quantity(_ANGLE),
        "outer_angle": _quantity(_ANGLE),
        MODE: Setting(_MODES),
    },
    SettingsKind.EM_STAGE: {
        **{axis: _quantity(_LENGTH) for axis in ("x", "y", "z")},
        **{turn: _quantity(_ANGLE) for turn in ("tilt", "second_tilt", "rotation")},
        "bias": _quantity(scalars.ElectricPotential),
    },
    SettingsKind.EM_ION_COLUMN: _BEAM,
    SettingsKind.EM_SPECIMEN: {
        "temperature": _quantity(scalars.Temperature),
        "section_thickness": _quantity(_LENGTH),
    },
}

_CT: dict[SettingsKind, dict[str, Setting]] = {
    SettingsKind.CT_SCANNER: {},
    SettingsKind.CT_TUBE: {
        **_BEAM,
        "focal_spot": _quantity(_LENGTH),
        "current_modulation": _text(),
    },
    SettingsKind.CT_FILTER: _IN_BEAM,
    SettingsKind.CT_GANTRY: {
        "angle": _quantity(_ANGLE),
        "tilt": _quantity(_ANGLE),
        "source_to_detector": _quantity(_LENGTH),
        "source_to_isocenter": _quantity(_LENGTH),
    },
    SettingsKind.CT_TABLE: {"pitch": _number(), **_TABLE},
    SettingsKind.CT_DETECTOR: {
        "row_width": _quantity(_LENGTH),
        "collimation": _quantity(_LENGTH),
    },
}

#: An amplifier's own, or one cell's: a file may know either.
_CLAMP = {
    "clamp": Setting(Takes(text=True, choices=frozenset(m.value for m in ClampMode))),
    **_BEAM,
    "gain": _number(),
    "high_pass": _quantity(scalars.Frequency),
    "low_pass": _quantity(scalars.Frequency),
    "series_compensation": _number(least=0, most=1),
}
_RIG: dict[SettingsKind, dict[str, Setting]] = {
    SettingsKind.RIG_ELECTRODE: {axis: _quantity(_LENGTH) for axis in ("x", "y", "z")},
    SettingsKind.RIG_HEADSTAGE: _CLAMP,
    SettingsKind.RIG_AMPLIFIER: _CLAMP,
    SettingsKind.RIG_STIMULATOR: _BEAM,
    # How fast it sampled is the scale of the time axis.
    SettingsKind.RIG_DIGITIZER: {},
    SettingsKind.RIG_BATH: {
        "temperature": _quantity(scalars.Temperature),
        "solution": Setting(Takes(text=True)),
    },
}

SETTINGS: dict[SettingsKind, dict[str, Setting]] = {
    **{
        kind: own if kind in _ALWAYS_THERE else {**_IN_BEAM, **own}
        for kind, own in _OWN.items()
    },
    **_MR,
    **_EM,
    **_CT,
    **_RIG,
}
#: The kinds that give light: what they gave is what tells whether they were on.
SOURCES = (SettingsKind.LASER, SettingsKind.LAMP)
GIVEN = ("power", "intensity")


class NamedSetting(BaseModel):
    """A setting only the maker has a name for."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    value: AxisValue


class PartSettings(BaseModel):
    """How one part was set. With no setting at all: that it was used."""

    model_config = ConfigDict(extra="forbid")

    part: str = Field(min_length=1)
    named: list[NamedSetting] = Field(default_factory=list)

    @property
    def about(self) -> SettingsKind:
        """The kind of its part."""
        return self.kind  # pyright: ignore[reportAttributeAccessIssue]

    def stated(self) -> Iterator[tuple[str, Setting, AxisValue]]:
        """Every setting it says, by name."""
        for name, setting in SETTINGS[self.about].items():
            value = getattr(self, name)
            if value is not None:
                yield name, setting, value
        for own in self.named:
            yield own.name, Setting(Takes(anything=True), ("settings",)), own.value

    def values(self) -> dict[str, AxisValue]:
        """What each of its settings was."""
        return {name: value for name, _, value in self.stated()}

    def gives_light(self) -> bool:
        """Whether it says that a source was on: by what it gave, or by saying nothing else."""
        said = self.values()
        return self.about in SOURCES and (not said or any(n in said for n in GIVEN))

    @model_validator(mode="after")
    def _once(self) -> "PartSettings":
        said = [name for name, _, _ in self.stated()]
        if len(set(said)) != len(said):
            raise ValueError(f"The settings of {self.part!r} name one twice.")
        return self


def _member(kind: SettingsKind) -> type[PartSettings]:
    fields: dict[str, Any] = {
        "kind": (Literal[kind], kind),
        **{name: (Optional[AxisValue], None) for name in SETTINGS[kind]},  # noqa: UP045 -- a checker cannot `|` an alias
    }
    named = "Camera" if kind is SettingsKind.CCD else kind.value.title()
    name = f"{named.replace('_', '')}Settings"
    return create_model(name, __base__=PartSettings, **fields)


#: Each kind's strict member, by its kind.
SETTINGS_MEMBERS: dict[SettingsKind, type[PartSettings]] = {
    kind: _member(kind) for kind in SETTINGS
}

#: Any part's settings, told apart by their `kind`.
Settings = Annotated[
    reduce(or_, SETTINGS_MEMBERS.values()), Field(discriminator="kind")
]


def check(
    settings: PartSettings,
    extent: Extent,
    choices: Mapping[str, frozenset[str]] | None = None,
) -> dict[str, Checked]:
    """Every setting, held against the axes there are and what the setting takes.

    `choices` are the names a text setting may say: the slots of a changer, the modes of a
    detector.
    """
    done: dict[str, Checked] = {}
    for name, setting, value in settings.stated():
        takes = setting.takes
        if choices and name in choices:
            takes = Takes(text=True, choices=choices[name])
        try:
            done[name] = Checked(
                value, value.check(takes, extent), lookups(value, extent)
            )
        except ValueError as error:
            raise ValueError(f"`{name}` of {settings.part!r} {error}.") from error
    _pairs(settings.part, done)
    return done


#: Settings of which the first is always the smaller.
_SMALLER = (
    ("band_min", "band_max"),
    ("inner_diameter", "diameter"),
    ("inner_angle", "outer_angle"),
    ("source_to_isocenter", "source_to_detector"),
    ("high_pass", "low_pass"),
)

#: What each clamp leaves to the cell, and so cannot have held.
_FREE = {
    ClampMode.VOLTAGE_CLAMP.value: ("current",),
    ClampMode.CURRENT_CLAMP.value: ("voltage",),
    ClampMode.ZERO_CURRENT.value: ("voltage", "current"),
}


def _pairs(part: str, done: Mapping[str, Checked]) -> None:
    """Settings that only mean something together."""
    if ("band_min" in done) != ("band_max" in done):
        raise ValueError(f"The band of {part!r} needs both `band_min` and `band_max`.")
    clamp = done["clamp"].value if "clamp" in done else None
    if isinstance(clamp, ConstantValue) and clamp.text is not None:
        for free in _FREE[clamp.text]:
            if free in done:
                raise ValueError(
                    f"A {clamp.text} leaves the {free} to the cell, so {part!r} did not hold one."
                )
    for low, high in _SMALLER:
        if low not in done or high not in done:
            continue
        one, other = done[low].bounds, done[high].bounds
        if one and other and one[0] >= other[1]:
            raise ValueError(f"`{low}` of {part!r} is never smaller than its `{high}`.")


@dataclass
class Settled:
    """How one part was set at one position."""

    #: As an element's `config` takes it.
    config: dict[str, Any] = field(default_factory=dict)
    #: A source's: False when it gave no light, None when nobody said.
    on: bool | None = None
    in_beam: bool | None = None
    slot: str | None = None
    open: bool | None = None


def settle(kind: SettingsKind, answers: Mapping[str, Answer]) -> Settled:
    """What a part's settings were at one position, as an element of a light path takes them."""
    settled = Settled()
    table = SETTINGS[kind]
    for name, answer in answers.items():
        if answer.scalar is None:
            continue
        said = answer.scalar.spelled()
        if name in (IN_BEAM, SLOT, OPEN):
            setattr(settled, name, said)
        elif name not in table:
            if kind is SettingsKind.CUSTOM:
                settled.config.setdefault("settings", []).append(
                    {"name": name, **slot(answer.scalar)}
                )
        elif table[name].config:
            into = settled.config
            *way, last = table[name].config
            for step in way:
                into = into.setdefault(step, {})
            into[last] = int(said) if table[name].takes.whole else said  # pyright: ignore[reportArgumentType]
    band = settled.config.get("band")
    if band is not None and len(band) != 2:
        del settled.config["band"]
    return settled


def slot(scalar: Scalar) -> dict[str, Any]:
    """A value as the one slot of a named setting it fills."""
    if scalar.number is None:
        return {"text": scalar.text} if scalar.flag is None else {"flag": scalar.flag}
    return {"number" if scalar.unit is None else "quantity": scalar.spelled()}
