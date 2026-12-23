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
    description="What a fact is about. LABEL: What the data at each position is called, a channel's stain for one. ACQUIRED: When each position was acquired. RECORDED_BY: Which detector recorded each position. Any other: A part of that kind, and how it was set"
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

#: The settings of each kind of part, besides `in_beam`.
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

SETTINGS: dict[FactKind, dict[str, Setting]] = {
    kind: own if kind in _ALWAYS_THERE else {IN_BEAM: Setting(_FLAG), **own}
    for kind, own in _OWN.items()
}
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
    if kind is FactKind.CUSTOM:
        fields["settings"] = (list[NamedSetting], Field(default_factory=list))
    named = "Camera" if kind is FactKind.CCD else kind.value.title().replace("_", "")
    return create_model(f"{named}Settings", __base__=_Fact, **fields)


class RecordedBy(_Fact):
    """Which detector recorded each position, by its id in the light path."""

    kind: Literal[FactKind.RECORDED_BY] = FactKind.RECORDED_BY
    value: FactValue


class Label(_Fact):
    """What the data at each position is called."""

    kind: Literal[FactKind.LABEL] = FactKind.LABEL
    value: FactValue


class Acquired(_Fact):
    """When each position was acquired: `start`, and every delay that applies to it added."""

    kind: Literal[FactKind.ACQUIRED] = FactKind.ACQUIRED
    start: datetime
    delays: list[FactValue] = Field(default_factory=list)
    lasting: Optional[FactValue] = None  # noqa: UP045 -- as in `_member`

    @field_validator("start")
    @classmethod
    def _somewhere(cls, start: datetime) -> datetime:
        if start.utcoffset() is None:
            raise ValueError(
                f"`start` ({start.isoformat()}) has no time zone. State it with an offset, e.g. {start.isoformat()}+00:00 for UTC."
            )
        return start

    @model_validator(mode="after")
    def _one_delay_per_axis(self) -> "Acquired":
        seen: set[str] = set()
        for delay in self.delays:
            again = seen & set(delay.follows())
            if again:
                raise ValueError(
                    f"Two `delays` follow axis {min(again)!r}: put them in one, a LIST or PIECES."
                )
            seen |= set(delay.follows())
        return self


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
        for number, delay in enumerate(fact.delays, 1):
            yield f"{DELAY}_{number}", _LATER, delay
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


def _pairs(fact: Any, done: Mapping[str, Checked]) -> None:  # noqa: ANN401 -- as above
    """Settings that only mean something together."""
    lasting = done.get(LASTING)
    if lasting and lasting.bounds and lasting.bounds[0] < 0:
        raise ValueError("An ACQUIRED's `lasting` is never less than nothing.")
    if ("band_min" in done) != ("band_max" in done):
        raise ValueError(
            f"The band of {_about(fact)} needs both `band_min` and `band_max`."
        )
    for low, high in (("band_min", "band_max"), ("inner_diameter", "diameter")):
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
        data["delays"] = [v for k, v in values.items() if k.startswith(DELAY)]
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
    delays = [bound for name, bound in bounds.items() if name.startswith(DELAY)]
    first, last = sum(low for low, _ in delays), sum(high for _, high in delays)
    return _later(start, first), _later(start, last + bounds.get(LASTING, [0, 0])[1])


@dataclass
class Moment:
    """When one position was acquired."""

    start: datetime | None = None
    end: datetime | None = None  # None: not known how long it lasted
    needs: tuple[str, ...] = ()


def moment_at(
    values: Mapping[str, FactValue], position: Mapping[str, int], extent: Extent
) -> Moment:
    """When one position was acquired, off an ACQUIRED's values."""
    answers = {name: value.at(position, extent) for name, value in values.items()}
    needs = [axis for answer in answers.values() for axis in answer.needs]
    known = {
        name: _LATER.takes.canonical(answer.scalar)
        for name, answer in answers.items()
        if name != START and answer.scalar is not None
    }
    first = answers[START].scalar
    delays = [name for name in answers if name.startswith(DELAY)]
    if first is None or first.text is None or any(n not in known for n in delays):
        return Moment(needs=tuple(dict.fromkeys(needs)))
    start = _later(
        datetime.fromisoformat(first.text), sum(known[name] or 0 for name in delays)
    )
    lasted = known.get(LASTING)
    return Moment(
        start,
        None if lasted is None else _later(start, lasted),
        tuple(dict.fromkeys(needs)),
    )


def _slot(scalar: Scalar) -> dict[str, Any]:
    """A value as the one slot of a named setting it fills."""
    if scalar.number is None:
        return {"text": scalar.text} if scalar.flag is None else {"flag": scalar.flag}
    slot = "number" if scalar.unit is None else "quantity"
    return {slot: scalar.spelled()}


#: Any fact, told apart by its `kind`.
Fact = Annotated[reduce(or_, FACT_MEMBERS.values()), Field(discriminator="kind")]
