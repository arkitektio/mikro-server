"""The settings of every kind of part: what each is called, and what it takes.

A part says only what it did itself. What came of that -- an angle of incidence, a flip angle, a
magnification -- is no setting: a machine that says so makes a claim, on the hold or the read it
came of (:mod:`recordkit.claims`). What the sample is or was given is no part's either: it belongs to
the specimen that `measures` the dataset. Times are no settings either: when, and for how long, is where a
setting stands in the recording (:mod:`recordkit.blocks`).
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from devicekit.models import DetectorMode
from emkit.models import Signal
from kanne_server import scalars
from mrkit.nucleus import Nucleus
from recordkit.parts import InstrumentElementKind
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

Kind = InstrumentElementKind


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
_VOLTAGE = {"voltage": _quantity(scalars.ElectricPotential, "voltage")}
_BEAM = {
    "voltage": _quantity(scalars.ElectricPotential),
    "current": _quantity(scalars.ElectricCurrent),
}
_READING = {
    MODE: Setting(_MODES, (MODE,)),
    "gain": _number("gain"),
    "offset": _number("offset"),
    **_VOLTAGE,
    "binning": _number("binning", whole=True, least=1),
    "dead_time": _quantity(_TIME, "dead_time"),
    "time_resolution": _quantity(_TIME, "time_resolution"),
}
_HOLE = {
    "diameter": _quantity(_LENGTH, "diameter"),
    "inner_diameter": _quantity(_LENGTH, "inner_diameter"),
}
_TURNED = {"angle": _quantity(_ANGLE, "angle")}
_PLACE = {axis: _quantity(_LENGTH) for axis in ("x", "y", "z")}
#: An amplifier's own, or one cell's: a file may know either.
_CLAMP = {
    "clamp": Setting(Takes(text=True, choices=frozenset(m.value for m in ClampMode))),
    **_BEAM,
    "gain": _number(),
    "high_pass": _quantity(scalars.Frequency),
    "low_pass": _quantity(scalars.Frequency),
    "series_compensation": _number(least=0, most=1),
    "capacitance_compensation": _quantity(scalars.Capacitance),
}

#: What a beam goes through, and so can be taken out of it.
_IN_A_BEAM: dict[Kind, dict[str, Setting]] = {
    Kind.LASER: {
        **_SOURCE,
        "repetition_rate": _quantity(scalars.Frequency, "repetition_rate"),
    },
    Kind.LAMP: _SOURCE,
    Kind.LENS: {},
    Kind.OBJECTIVE: {
        "focus": _quantity(_LENGTH, "focus"),
        "correction_collar": _quantity(_LENGTH, "correction_collar"),
        "iris": _quantity(_LENGTH, "iris"),
    },
    # Its own angle. Where that sent the light is for whoever simulates it.
    Kind.MIRROR: {"tilt": _quantity(_ANGLE)},
    Kind.BEAM_SPLITTER: {},
    Kind.FILTER: {
        "band_min": _quantity(_LENGTH, "band", "min"),
        "band_max": _quantity(_LENGTH, "band", "max"),
        "transmission": _number("transmission", least=0, most=1),
    },
    Kind.SCANNER: {
        "zoom": _number("zoom", above=0),
        "bidirectional": Setting(_FLAG, ("bidirectional",)),
    },
    Kind.PINHOLE: _HOLE,
    Kind.APERTURE: _HOLE,
    Kind.POLARIZER: _TURNED,
    Kind.WAVEPLATE: _TURNED,
    Kind.PHASE_PLATE: {},
    Kind.MODULATOR: {
        OPEN: Setting(_FLAG),
        "transmission": _number("transmission", least=0, most=1),
        "angle": _quantity(_ANGLE, "angle"),
        "phase": _quantity(_ANGLE, "phase"),
    },
    Kind.DISPERSER: {},
    Kind.DETECTOR: {
        **_READING,
        "signal": Setting(Takes(text=True, choices=frozenset(s.value for s in Signal))),
    },
    Kind.CAMERA: _READING,
    Kind.CHANGER: {SLOT: Setting(Takes(text=True))},
    Kind.CORRECTOR: {},
    Kind.MONOCHROMATOR: {},
    Kind.ENERGY_FILTER: {
        "energy_loss": _quantity(scalars.Energy),
        "energy_width": _quantity(scalars.Energy),
    },
    Kind.CUSTOM: {},
}

#: The settings of each kind of part. A sample has none: what it was given is the specimen's.
SETTINGS: dict[Kind, dict[str, Setting]] = {
    **{kind: {IN_BEAM: Setting(_FLAG), **own} for kind, own in _IN_A_BEAM.items()},
    Kind.ELECTRON_SOURCE: _BEAM,
    Kind.ELECTRON_LENS: {"current": _quantity(scalars.ElectricCurrent)},
    Kind.ION_COLUMN: _BEAM,
    Kind.XRAY_TUBE: {
        **_BEAM,
        "focal_spot": _quantity(_LENGTH),
        "current_modulation": _text(),
    },
    Kind.MAGNET: {},
    Kind.GRADIENT: {
        "strength": _like("40 mT/m"),
        **{f"direction_{axis}": _number(least=-1, most=1) for axis in ("x", "y", "z")},
        "gradient_duration": _quantity(_TIME),
        "gradient_separation": _quantity(_TIME),
        "angle": _quantity(_ANGLE),
    },
    # As a transmitter and as a receiver: a body coil is often both.
    Kind.COIL: {
        "voltage": _quantity(scalars.ElectricPotential),
        "reference_voltage": _quantity(scalars.ElectricPotential),
        "elements": _text(),
    },
    Kind.SHIM: {},
    Kind.ELECTRODE: _PLACE,
    Kind.HEADSTAGE: _CLAMP,
    Kind.AMPLIFIER: _CLAMP,
    Kind.STIMULATOR: _BEAM,
    # How fast it sampled is the scale of the time axis.
    Kind.DIGITIZER: {},
    # Where it was, and what it kept around the sample: under an objective, in a column or a bore.
    Kind.STAGE: {
        **{axis: _quantity(_LENGTH, "position", axis) for axis in ("x", "y", "z")},
        **{turn: _quantity(_ANGLE) for turn in ("tilt", "second_tilt", "rotation")},
        "temperature": _quantity(scalars.Temperature),
        "humidity": _number(least=0, most=1),
        "co2": _number(least=0, most=1),
        "bias": _quantity(scalars.ElectricPotential),
        "patient_position": _text(),
    },
    Kind.BATH: {
        "temperature": _quantity(scalars.Temperature),
        "solution": Setting(Takes(text=True)),
    },
    Kind.GANTRY: {
        "angle": _quantity(_ANGLE),
        "tilt": _quantity(_ANGLE),
        "source_to_detector": _quantity(_LENGTH),
        "source_to_isocenter": _quantity(_LENGTH),
    },
    Kind.CONSOLE: {
        "imaging_frequency": _quantity(scalars.Frequency),
        "nucleus": _one_of(Nucleus),
        "pressure": _quantity(scalars.Pressure),
    },
}
#: The kinds that give light: what they gave is what tells whether they were on.
SOURCES = (Kind.LASER, Kind.LAMP)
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
    def about(self) -> Kind:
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


def _member(kind: Kind) -> type[PartSettings]:
    fields: dict[str, Any] = {
        "kind": (Literal[kind], kind),
        **{name: (Optional[AxisValue], None) for name in SETTINGS[kind]},  # noqa: UP045 -- a checker cannot `|` an alias
    }
    name = f"{kind.value.title().replace('_', '')}Settings"
    return create_model(name, __base__=PartSettings, **fields)


#: Each kind's strict member, by its kind.
SETTINGS_MEMBERS: dict[Kind, type[PartSettings]] = {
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


def settle(kind: Kind, answers: Mapping[str, Answer]) -> Settled:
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
            if kind is Kind.CUSTOM:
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
