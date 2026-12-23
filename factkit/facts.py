"""What is true along a dataset's axes: its names, its times, and how each part was set.

A fact holds settings, each a value over the axes (:mod:`factkit.values`). Most are about one
part of the dataset's `recordedWith`; a LABEL and an ACQUIRED are about the data itself. A
setting left out is not known.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import Enum
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional

import strawberry
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    create_model,
    field_validator,
    model_validator,
)

from emkit.models import Signal
from factkit.values import (
    Checked,
    ConstantValue,
    Extent,
    FactValue,
    Scalar,
    Takes,
    lookups,
)
from kanne_server import scalars


@strawberry.enum(
    description="What a fact is about. LABEL: What the data at each position is called, a channel's stain for one. ACQUIRED: When each position was acquired. RECORDED_BY: Which detector, or receiving coil, recorded each position. Any other: A part of that kind, and how it was set. Those of an MR scanner, an electron microscope and a CT scanner begin with MR_, EM_ and CT_"
)
class FactKind(str, Enum):
    LABEL = "LABEL"
    ACQUIRED = "ACQUIRED"
    RECORDED_BY = "RECORDED_BY"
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
    MR_SEQUENCE = "MR_SEQUENCE"
    MR_PREPARE = "MR_PREPARE"
    MR_EXCITE = "MR_EXCITE"
    MR_REFOCUS = "MR_REFOCUS"
    MR_DIFFUSE = "MR_DIFFUSE"
    MR_READ = "MR_READ"
    MR_SPOIL = "MR_SPOIL"
    MR_COIL = "MR_COIL"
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
    CT_RECONSTRUCTION = "CT_RECONSTRUCTION"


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


_FLAG = Takes(flag=True)
_LENGTH, _TIME, _ANGLE = scalars.Length, scalars.Duration, scalars.Angle

IN_BEAM, SLOT, ON = "in_beam", "slot", "on"

_SOURCE = {
    ON: Setting(_FLAG),
    "wavelength": _quantity(_LENGTH, "wavelength"),
    "power": _quantity(scalars.Power, "power"),
    "intensity": _number("intensity", least=0, most=1),
    "repetition_rate": _quantity(scalars.Frequency, "repetition_rate"),
    "pulse_width": _quantity(_TIME, "pulse_width"),
    "pulse_delay": _quantity(_TIME, "pulse_delay"),
}
_DETECTOR = {
    "exposure": _quantity(_TIME, "exposure"),
    "gain": _number("gain"),
    "offset": _number("offset"),
    "voltage": _quantity(scalars.ElectricPotential, "voltage"),
    "binning": _number("binning", whole=True, least=1),
    "gate_delay": _quantity(_TIME, "gate", "delay"),
    "gate_width": _quantity(_TIME, "gate", "width"),
    "dead_time": _quantity(_TIME, "dead_time"),
    "time_resolution": _quantity(_TIME, "time_resolution"),
}
_APERTURE = {
    "diameter": _quantity(_LENGTH, "diameter"),
    "inner_diameter": _quantity(_LENGTH, "inner_diameter"),
}
_ROTATION = {"angle": _quantity(_ANGLE, "angle")}

#: The settings of each kind of a light path's elements, besides `in_beam`.
_OWN: dict[FactKind, dict[str, Setting]] = {
    FactKind.LASER: _SOURCE,
    FactKind.LAMP: _SOURCE,
    FactKind.LENS: {},
    FactKind.OBJECTIVE: {
        "focus": _quantity(_LENGTH, "focus"),
        "correction_collar": _quantity(_LENGTH, "correction_collar"),
        "iris": _quantity(_LENGTH, "iris"),
    },
    FactKind.MIRROR: {},
    FactKind.BEAM_SPLITTER: {},
    FactKind.FILTER: {
        "band_min": _quantity(_LENGTH, "band", "min"),
        "band_max": _quantity(_LENGTH, "band", "max"),
        "transmission": _number("transmission", least=0, most=1),
    },
    FactKind.SCANNER: {
        "zoom": _number("zoom", above=0),
        "dwell_time": _quantity(_TIME, "dwell_time"),
        "averaging": _number("averaging", whole=True, least=1),
        "bidirectional": Setting(_FLAG, ("bidirectional",)),
    },
    FactKind.PINHOLE: _APERTURE,
    FactKind.APERTURE: _APERTURE,
    FactKind.POLARIZER: _ROTATION,
    FactKind.WAVEPLATE: _ROTATION,
    FactKind.PHASE_PLATE: {},
    FactKind.MODULATOR: {
        "period": _quantity(_LENGTH, "period"),
        "angle": _quantity(_ANGLE, "angle"),
        "phase": _quantity(_ANGLE, "phase"),
        "frequency": _quantity(scalars.Frequency, "frequency"),
    },
    FactKind.DISPERSER: {},
    FactKind.DETECTOR: _DETECTOR,
    FactKind.CCD: _DETECTOR,
    FactKind.SAMPLE: {
        "temperature": _quantity(scalars.Temperature, "temperature"),
        "humidity": _number("humidity", least=0, most=1),
        "co2": _number("co2", least=0, most=1),
    },
    FactKind.STAGE: {
        axis: _quantity(_LENGTH, "position", axis) for axis in ("x", "y", "z")
    },
    FactKind.CHANGER: {SLOT: Setting(Takes(text=True))},
    FactKind.CUSTOM: {},
}

#: Kinds that are where the light goes to, and are never taken out of it.
_ALWAYS_THERE = (FactKind.SAMPLE, FactKind.STAGE)
_IN_BEAM = {IN_BEAM: Setting(_FLAG)}

#: When a step was, and for how long. Times count from the first excitation.
_STEP = {"at": _quantity(_TIME), "duration": _quantity(_TIME)}
_FLIP = {"flip_angle": _quantity(_ANGLE)}

#: What was played, and the coils. Magnet and gradients are what they are.
_MR: dict[FactKind, dict[str, Setting]] = {
    FactKind.MR_SEQUENCE: {
        "repetition_time": _quantity(_TIME),
        "imaging_frequency": _quantity(scalars.Frequency),
        "averages": _number(above=0),
        "in_plane_acceleration": _number(above=0),
        "multiband_factor": _number(whole=True, least=1),
    },
    FactKind.MR_PREPARE: {**_STEP, **_FLIP},
    FactKind.MR_EXCITE: {**_STEP, **_FLIP, "thickness": _quantity(_LENGTH)},
    FactKind.MR_REFOCUS: {**_STEP, **_FLIP},
    FactKind.MR_DIFFUSE: {
        **_STEP,
        "b_value": _like("1000 s/mm**2"),
        **{f"direction_{axis}": _number(least=-1, most=1) for axis in ("x", "y", "z")},
        "gradient_duration": _quantity(_TIME),
        "gradient_separation": _quantity(_TIME),
    },
    FactKind.MR_READ: {
        **_STEP,
        "pixel_bandwidth": _quantity(scalars.Frequency),
        "echo_train_length": _number(whole=True, least=1),
        "partial_fourier_fraction": _number(least=0.5, most=1),
    },
    FactKind.MR_SPOIL: _STEP,
    FactKind.MR_COIL: {"used": Setting(_FLAG)},
}

_BEAM = {
    "voltage": _quantity(scalars.ElectricPotential),
    "current": _quantity(scalars.ElectricCurrent),
}
_EM: dict[FactKind, dict[str, Setting]] = {
    FactKind.EM_MICROSCOPE: {"pressure": _quantity(scalars.Pressure)},
    FactKind.EM_SOURCE: _BEAM,
    FactKind.EM_LENS: {
        "defocus": _quantity(_LENGTH),
        "working_distance": _quantity(_LENGTH),
        "convergence_angle": _quantity(_ANGLE),
        "magnification": _number(above=0),
        "camera_length": _quantity(_LENGTH),
    },
    FactKind.EM_APERTURE: _IN_BEAM,
    FactKind.EM_CORRECTOR: _IN_BEAM,
    FactKind.EM_MONOCHROMATOR: _IN_BEAM,
    FactKind.EM_ENERGY_FILTER: {
        **_IN_BEAM,
        "energy_loss": _quantity(scalars.Energy),
        "energy_width": _quantity(scalars.Energy),
    },
    FactKind.EM_PHASE_PLATE: _IN_BEAM,
    FactKind.EM_DETECTOR: {
        "signal": Setting(Takes(text=True, choices=frozenset(s.value for s in Signal))),
        "inner_angle": _quantity(_ANGLE),
        "outer_angle": _quantity(_ANGLE),
        "exposure": _quantity(_TIME),
        "dwell_time": _quantity(_TIME),
        "frames": _number(whole=True, least=1),
        "counting": Setting(_FLAG),
    },
    FactKind.EM_STAGE: {
        **{axis: _quantity(_LENGTH) for axis in ("x", "y", "z")},
        **{turn: _quantity(_ANGLE) for turn in ("tilt", "second_tilt", "rotation")},
        "bias": _quantity(scalars.ElectricPotential),
    },
    FactKind.EM_ION_COLUMN: _BEAM,
    FactKind.EM_SPECIMEN: {
        "temperature": _quantity(scalars.Temperature),
        "dose": _like("40 e/angstrom**2"),
        "dose_rate": _like("5 e/angstrom**2/s"),
        "section_thickness": _quantity(_LENGTH),
    },
}

_CT: dict[FactKind, dict[str, Setting]] = {
    FactKind.CT_SCANNER: {"dose_index": _like("12 mGy")},
    FactKind.CT_TUBE: {
        **_BEAM,
        "exposure": _quantity(_TIME),
        "charge": _quantity(scalars.ElectricCharge),
        "focal_spot": _quantity(_LENGTH),
    },
    FactKind.CT_FILTER: _IN_BEAM,
    FactKind.CT_GANTRY: {
        "angle": _quantity(_ANGLE),
        "tilt": _quantity(_ANGLE),
        "source_to_detector": _quantity(_LENGTH),
        "source_to_isocenter": _quantity(_LENGTH),
    },
    FactKind.CT_TABLE: {"pitch": _number()},
    FactKind.CT_RECONSTRUCTION: {
        "kernel": Setting(Takes(text=True)),
        "slice_thickness": _quantity(_LENGTH),
        "projections": _number(whole=True, least=1),
    },
}

SETTINGS: dict[FactKind, dict[str, Setting]] = {
    **{
        kind: own if kind in _ALWAYS_THERE else {**_IN_BEAM, **own}
        for kind, own in _OWN.items()
    },
    **_MR,
    **_EM,
    **_CT,
}
#: Kinds that take settings under the vendor's own names: a part no kind fits, and a
#: machine or its sequence as a whole.
VENDOR_NAMED = (
    FactKind.CUSTOM,
    FactKind.MR_SEQUENCE,
    FactKind.EM_MICROSCOPE,
    FactKind.CT_SCANNER,
)
#: The only setting of a RECORDED_BY and of a LABEL.
VALUE = "value"
_NAME = Setting(Takes(text=True))
#: An ACQUIRED's: when the first of it was, how much later each position, and for how long.
START, DELAY, LASTING = "start", "delay", "lasting"
_LATER = _quantity(_TIME)

#: Facts about the data itself, which need no `recordedWith`.
OF_THE_DATA = (FactKind.LABEL, FactKind.ACQUIRED)
#: Facts that name no part.
PARTLESS = (*OF_THE_DATA, FactKind.RECORDED_BY)


class _Fact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def _says_something(self) -> "_Fact":
        said = [name for name, _, _ in _stated(self)]
        if len(set(said)) != len(said):
            raise ValueError(f"The fact about {_about(self)} names a setting twice.")
        if not said:
            raise ValueError(
                f"The fact about {_about(self)} states no setting: leave it out."
            )
        return self


class NamedSetting(BaseModel):
    """A setting only the vendor has a name for."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    value: FactValue


def _member(kind: FactKind) -> type[_Fact]:
    fields: dict[str, Any] = {
        "kind": (Literal[kind], kind),
        "part": (str, Field(min_length=1)),
        **{name: (Optional[FactValue], None) for name in SETTINGS[kind]},  # noqa: UP045 -- a checker cannot `|` an alias
    }
    if kind in VENDOR_NAMED:
        fields["settings"] = (list[NamedSetting], Field(default_factory=list))
    named = "Camera" if kind is FactKind.CCD else kind.value.title().replace("_", "")
    return create_model(f"{named}Settings", __base__=_Fact, **fields)


class RecordedBy(_Fact):
    """Which detector recorded each position, by its id in the recording."""

    kind: Literal[FactKind.RECORDED_BY] = FactKind.RECORDED_BY
    value: FactValue


class Label(_Fact):
    """What the data at each position is called."""

    kind: Literal[FactKind.LABEL] = FactKind.LABEL
    value: FactValue


class Acquired(_Fact):
    """When each position was acquired: `delay` after `start`."""

    kind: Literal[FactKind.ACQUIRED] = FactKind.ACQUIRED
    start: datetime
    delay: Optional[FactValue] = None  # noqa: UP045 -- as in `_member`
    lasting: Optional[FactValue] = None  # noqa: UP045 -- as in `_member`

    @field_validator("start")
    @classmethod
    def _somewhere(cls, start: datetime) -> datetime:
        if start.utcoffset() is None:
            raise ValueError(
                f"`start` ({start.isoformat()}) has no time zone. State it with an offset, e.g. {start.isoformat()}+00:00 for UTC."
            )
        return start


#: Each kind's strict member, by its kind.
FACT_MEMBERS: dict[FactKind, type[_Fact]] = {
    FactKind.LABEL: Label,
    FactKind.ACQUIRED: Acquired,
    FactKind.RECORDED_BY: RecordedBy,
    **{kind: _member(kind) for kind in SETTINGS},
}


def _about(fact: Any) -> str:  # noqa: ANN401 -- any fact
    return repr(getattr(fact, "part", None) or fact.kind.value)


def _stated(fact: Any) -> Iterator[tuple[str, Setting, FactValue]]:  # noqa: ANN401 -- as above
    if fact.kind is FactKind.ACQUIRED:
        yield START, _NAME, ConstantValue(text=fact.start.isoformat())
        if fact.delay is not None:
            yield DELAY, _LATER, fact.delay
        if fact.lasting is not None:
            yield LASTING, _LATER, fact.lasting
        return
    if fact.kind in PARTLESS:
        yield VALUE, _NAME, fact.value
        return
    for name, setting in SETTINGS[fact.kind].items():
        value = getattr(fact, name)
        if value is not None:
            yield name, setting, value
    for own in getattr(fact, "settings", ()):
        yield own.name, Setting(Takes(anything=True), ("settings", own.name)), own.value


def check(
    fact: Any,  # noqa: ANN401 -- as above
    extent: Extent,
    choices: Mapping[str, frozenset[str]] | None = None,
) -> dict[str, Checked]:
    """Every setting of a fact, held against the dataset's axes and what the setting takes.

    `choices` are the names a text setting may say: the slots of a changer, the detectors.
    """
    done: dict[str, Checked] = {}
    for name, setting, value in _stated(fact):
        takes = setting.takes
        if choices and name in choices:
            takes = Takes(text=True, choices=choices[name])
        try:
            done[name] = Checked(value, value.check(takes, extent), lookups(value))
        except ValueError as error:
            raise ValueError(f"`{name}` of {_about(fact)} {error}.") from error
    _pairs(fact, done)
    return done


#: Settings of which the first is always the smaller.
_SMALLER = (
    ("band_min", "band_max"),
    ("inner_diameter", "diameter"),
    ("inner_angle", "outer_angle"),
    ("source_to_isocenter", "source_to_detector"),
)


def _pairs(fact: Any, done: Mapping[str, Checked]) -> None:  # noqa: ANN401 -- as above
    """Settings that only mean something together."""
    lasting = done.get(LASTING)
    if lasting and lasting.bounds and lasting.bounds[0] < 0:
        raise ValueError("An ACQUIRED's `lasting` is never less than nothing.")
    if ("band_min" in done) != ("band_max" in done):
        raise ValueError(
            f"The band of {_about(fact)} needs both `band_min` and `band_max`."
        )
    for low, high in _SMALLER:
        if low not in done or high not in done:
            continue
        one, other = done[low].bounds, done[high].bounds
        if one and other and one[0] >= other[1]:
            raise ValueError(
                f"`{low}` of {_about(fact)} is never smaller than its `{high}`."
            )


@dataclass
class Settled:
    """One part's settings at one position."""

    #: As an element's `config` takes them.
    config: dict[str, Any] = field(default_factory=dict)
    on: bool | None = None
    in_beam: bool | None = None
    slot: str | None = None
    #: A RECORDED_BY's: the detector.
    value: str | None = None
    #: Settings that depend on an axis the position leaves out, and which axes.
    needs: dict[str, tuple[str, ...]] = field(default_factory=dict)
    #: Settings held in an array dataset, and where in it.
    lookups: dict[str, tuple[str, dict[str, int]]] = field(default_factory=dict)


def settle(
    kind: FactKind,
    values: Mapping[str, FactValue],
    position: Mapping[str, int],
    extent: Extent,
) -> Settled:
    """What a part's stored settings are at one position."""
    settled = Settled()
    table = SETTINGS.get(kind, {VALUE: _NAME})
    for name, value in values.items():
        answer = value.at(position, extent)
        if answer.needs:
            settled.needs[name] = answer.needs
        if answer.lookup is not None:
            settled.lookups[name] = answer.lookup
        if answer.scalar is None:
            continue
        said = answer.scalar.spelled()
        if name in (ON, IN_BEAM, SLOT) or kind is FactKind.RECORDED_BY:
            setattr(settled, name, said)
        elif name not in table:
            settled.config.setdefault("settings", []).append(
                {"name": name, **_slot(answer.scalar)}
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


_VALUE: TypeAdapter[Any] = TypeAdapter(FactValue)


def read_values(stored: Mapping[str, Any]) -> dict[str, Any]:
    """Stored settings, as values that can be asked for a position."""
    return {name: _VALUE.validate_python(value) for name, value in stored.items()}


def fact_of(kind: FactKind, part: str, values: Mapping[str, Any]) -> Any:  # noqa: ANN401 -- as above
    """The strict member of a fact kept as its settings' values by name."""
    data: dict[str, Any] = {"kind": kind.value}
    if kind is FactKind.ACQUIRED:
        data["start"] = values[START]["text"]
        data["delay"] = values.get(DELAY)
        data["lasting"] = values.get(LASTING)
        return Acquired.model_validate(data)
    if kind in PARTLESS:
        return FACT_MEMBERS[kind].model_validate({**data, VALUE: values[VALUE]})
    known = SETTINGS[kind]
    data |= {"part": part, **{k: v for k, v in values.items() if k in known}}
    own = [{"name": k, "value": v} for k, v in values.items() if k not in known]
    if own:
        data["settings"] = own
    return FACT_MEMBERS[kind].model_validate(data)


#: `Duration` counts in picoseconds.
_PER_MICROSECOND = 1_000_000

Span = tuple[datetime, datetime]


def _later(start: datetime, picoseconds: float) -> datetime:
    return start + timedelta(microseconds=picoseconds / _PER_MICROSECOND)


def span_of(values: Mapping[str, Any], bounds: Mapping[str, list[float]]) -> Span:
    """From the first moment a stored ACQUIRED says to the last."""
    start = datetime.fromisoformat(values[START]["text"])
    low, high = bounds.get(DELAY, (0, 0))
    return _later(start, low), _later(start, high + bounds.get(LASTING, (0, 0))[1])


@dataclass
class Moment:
    """When one position was acquired."""

    start: datetime | None = None
    end: datetime | None = None  # None: not known how long it lasted
    needs: tuple[str, ...] = ()


def moment_at(
    values: Mapping[str, Any], position: Mapping[str, int], extent: Extent
) -> Moment:
    """When one position was acquired, off an ACQUIRED's values."""
    answers = {name: value.at(position, extent) for name, value in values.items()}
    needs = [axis for answer in answers.values() for axis in answer.needs]
    known = {
        name: _LATER.takes.canonical(answer.scalar) or 0
        for name, answer in answers.items()
        if name != START and answer.scalar is not None
    }
    moment = Moment(needs=tuple(dict.fromkeys(needs)))
    if DELAY in known or DELAY not in values:
        start = datetime.fromisoformat(values[START].text)
        moment.start = _later(start, known.get(DELAY, 0))
        if LASTING in known:
            moment.end = _later(moment.start, known[LASTING])
    return moment


def _slot(scalar: Scalar) -> dict[str, Any]:
    """A value as the one slot of a named setting it fills."""
    if scalar.number is None:
        return {"text": scalar.text} if scalar.flag is None else {"flag": scalar.flag}
    slot = "number" if scalar.unit is None else "quantity"
    return {slot: scalar.spelled()}


#: Any fact, told apart by its `kind`.
Fact = Annotated[reduce(or_, FACT_MEMBERS.values()), Field(discriminator="kind")]
