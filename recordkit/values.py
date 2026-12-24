"""How one setting runs over a dataset's axes: constant, linear, listed, in pieces, looked up or a sum.

No axis is special: a value names the axes it depends on, and holds along every other. A value
is stated over an *extent*, the positions of each axis it covers: the whole dataset, what the
loops around it run over, or for a piece the part its `where` selects. It counts through those
positions, first to last; a position itself is always the dataset's.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from enum import Enum
from itertools import combinations
from typing import Annotated, Literal, Self

import strawberry
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from devicekit.known import KnownBy, both, with_reason
from kanne_server import quantities
from kanne_server.scalars import (
    ARBITRARY_UNIT,
    SCALAR_MAP,
    PintQuantity,
    generic_quantity_string,
    generic_quantity_struct,
    get_registry,
    parse_generic_quantity,
)

#: More than this is an array: it belongs in a dataset, named by a LOOKUP.
MAX_LISTED = 1000
MAX_PIECES = 1000

#: The positions a value covers along each axis: `{"z": range(40), "t": range(0, 60, 5)}`.
Extent = Mapping[str, range]

#: The positions of an axis nobody knows the end of: a table's, whose rows say where they are.
ENDLESS = range(2**53)


def endless(positions: range) -> bool:
    """Whether nobody knows where these positions end."""
    return positions.stop == ENDLESS.stop


def positions_there(positions: range) -> str:
    """The positions there are, for a message."""
    first = f"positions {positions[0]}"
    return f"{first} and on" if endless(positions) else f"{first} to {positions[-1]}"


def _end_known(axis: str, extent: Extent) -> int:
    """How many positions there are along an axis; refuses one that is not known to end."""
    positions = along(axis, extent)
    if endless(positions):
        raise ValueError(
            f"counts through {axis!r}, but nobody said how many positions it has: say the `stop` of the LOOP over it"
        )
    return len(positions)


@strawberry.enum(
    description="How a value runs over the axes. CONSTANT: The same everywhere. LINEAR: In equal steps along one axis. LIST: One value per position, of one axis or several. PIECES: Another value for each part. LOOKUP: Read from an array dataset with the same axes. SUM: Several of them added, each along its own axes"
)
class AxisValueKind(str, Enum):
    CONSTANT = "CONSTANT"
    LINEAR = "LINEAR"
    LIST = "LIST"
    PIECES = "PIECES"
    LOOKUP = "LOOKUP"
    SUM = "SUM"


@dataclass(frozen=True)
class Scalar:
    """One value: a number (with its unit, if it has one), a text or a flag."""

    number: float | None = None
    unit: str | None = None
    text: str | None = None
    flag: bool | None = None

    def spelled(self) -> str | float | bool | None:
        """As a config takes it: a quantity as `5 milliwatt`, anything else as it is."""
        if self.number is not None:
            if self.unit is None:
                return self.number
            whole = float(self.number).is_integer() and abs(self.number) < 1e15
            return f"{int(self.number) if whole else self.number} {self.unit}"
        return self.text if self.text is not None else self.flag


@dataclass(frozen=True)
class Answer:
    """What a value is at one position."""

    scalar: Scalar | None = None  # None: not known there
    #: The axes the position leaves out and the value depends on.
    needs: tuple[str, ...] = ()
    #: Where to read it: the dataset, and the position in it.
    lookup: tuple[str, dict[str, int]] | None = None
    known_by: KnownBy | None = None  # None: nobody said, or there is no answer
    reason: str | None = None  # why it was taken to be so


@dataclass(frozen=True)
class Takes:
    """What a setting is given as."""

    quantity: type[PintQuantity] | None = None
    #: Or what a quantity of no scalar of its own looks like: '1000 s/mm**2' for a b-value.
    like: str | None = None
    number: bool = False
    whole: bool = False
    text: bool = False
    flag: bool = False
    least: float | None = None
    most: float | None = None
    above: float | None = None
    choices: frozenset[str] | None = None
    anything: bool = False  # a vendor's own setting

    def says(self) -> str:
        """What it takes, for a message."""
        if self.quantity is not None:
            return f"a quantity in a unit like {self.quantity.reference_unit}"
        if self.like is not None:
            return f"a quantity like {self.like!r}"
        if self.text:
            return "a text"
        if self.flag:
            return "true or false"
        return "a whole number" if self.whole else "a number without a unit"

    def canonical(self, scalar: Scalar) -> float | None:
        """A number to search by; None for a text or a flag. Refuses what the setting does not take."""
        said = scalar.spelled()
        if self.anything:
            return None
        if self.text or self.flag:
            fits = scalar.text is not None if self.text else scalar.flag is not None
            if not fits:
                raise ValueError(f"takes {self.says()}, not {said!r}")
            if self.choices is not None and scalar.text not in self.choices:
                raise ValueError(
                    f"names {scalar.text!r}, which is not one of {sorted(self.choices)}"
                )
            return None
        if scalar.number is None:
            raise ValueError(f"takes {self.says()}, not {said!r}")
        if self.quantity is not None:
            parse = SCALAR_MAP[self.quantity].parse_value
            if scalar.unit is None or parse is None:
                raise ValueError(f"takes {self.says()}, and {said!r} has no unit")
            try:
                return float(parse(said))
            except Exception as error:
                raise ValueError(f"takes {self.says()}, not {said!r}") from error
        if self.like is not None:
            return self._in_base_units(said)
        if scalar.unit not in (None, "dimensionless"):
            raise ValueError(f"takes {self.says()}, not {said!r}")
        if self.whole and not float(scalar.number).is_integer():
            raise ValueError(f"takes {self.says()}, not {said!r}")
        if self.least is not None and scalar.number < self.least:
            raise ValueError(f"is at least {self.least:g}, not {scalar.number:g}")
        if self.above is not None and scalar.number <= self.above:
            raise ValueError(f"is above {self.above:g}, not {scalar.number:g}")
        if self.most is not None and scalar.number > self.most:
            raise ValueError(f"is at most {self.most:g}, not {scalar.number:g}")
        return float(scalar.number)

    def _in_base_units(self, said: object) -> float:
        given, wanted = parse_generic_quantity(said), parse_generic_quantity(self.like)
        if given.dimensionality != wanted.dimensionality:
            raise ValueError(f"takes {self.says()}, not {said!r}")
        return float(given.to_base_units().magnitude)


@dataclass(frozen=True)
class _Adds(Takes):
    """What a part of a SUM is given as: anything that can be added to a number in `unit`."""

    unit: str | None = None

    def canonical(self, scalar: Scalar) -> float | None:
        """Its number in the sum's unit. The setting's own limits are for the total."""
        number = _converted(scalar, self.unit, "The parts of a SUM", step=True)
        if self.whole and not float(number).is_integer():
            raise ValueError(f"adds whole numbers, not {scalar.spelled()!r}")
        return number


Bounds = tuple[float, float] | None


def _around(numbers: Iterable[float | None]) -> Bounds:
    known = [number for number in numbers if number is not None]
    return (min(known), max(known)) if known else None


def along(axis: str, extent: Extent) -> range:
    """The positions there are along an axis; refuses one there is not."""
    if axis not in extent:
        raise ValueError(f"follows axis {axis!r}, but the dataset has {sorted(extent)}")
    return extent[axis]


def meet(one: range, other: range) -> range:
    """The positions two runs share."""
    step = math.lcm(one.step, other.step)
    begin = max(one.start, other.start)
    first = next((p for p in range(begin, begin + step) if p in one and p in other), 0)
    stop = min(one.stop, other.stop)
    return range(first, stop, step) if first in one and first in other else range(0)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Value(_Strict):
    #: Of everything in it that does not say so itself. None: nobody said.
    known_by: KnownBy | None = None
    #: Why it is known like that: always there for what was worked out or assumed.
    reason: str | None = Field(None, min_length=1)

    @model_validator(mode="after")
    def _explained(self) -> Self:
        with_reason(self.known_by, self.reason)
        return self

    def at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position, and how that is known."""
        answer = self._at(position, extent)
        unanswered = answer.scalar is None and answer.lookup is None
        if unanswered or answer.known_by is not None:
            return answer
        return replace(answer, known_by=self.known_by, reason=self.reason)

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        raise NotImplementedError


class ConstantValue(_Value):
    """The same everywhere it is stated for."""

    kind: Literal[AxisValueKind.CONSTANT] = AxisValueKind.CONSTANT
    quantity: quantities.GenericQuantity | None = None
    number: float | None = None
    text: str | None = None
    flag: bool | None = None

    @model_validator(mode="after")
    def _one_slot(self) -> "ConstantValue":
        filled = [self.quantity, self.number, self.text, self.flag]
        if sum(slot is not None for slot in filled) != 1:
            raise ValueError(
                "A CONSTANT is exactly one of `quantity`, `number`, `text` and `flag`."
            )
        return self

    def scalar(self) -> Scalar:
        """The one value."""
        if self.quantity is not None:
            return _scalar(self.quantity)
        return Scalar(number=self.number, text=self.text, flag=self.flag)

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        number = takes.canonical(self.scalar())
        return None if number is None else (number, number)

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        return ()

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position."""
        return Answer(self.scalar())


def _scalar(quantity: str) -> Scalar:
    struct = generic_quantity_struct(quantity)
    unit = struct["unit"]
    return Scalar(
        number=struct["magnitude"], unit=None if unit == "dimensionless" else unit
    )


def _converted(
    scalar: Scalar, unit: str | None, whose: str, *, step: bool = False
) -> float:
    """A number in another unit. A step is a difference: 2 degC is not 275 K."""
    if scalar.number is not None and scalar.unit == unit:
        return scalar.number
    apart = f"{whose} are in the same kind of unit, not {unit or 'none'} and {scalar.unit or 'none'}."
    if scalar.number is None:
        raise ValueError(f"{whose} are numbers, not {scalar.spelled()!r}.")
    if scalar.unit is None or unit is None or ARBITRARY_UNIT in (scalar.unit, unit):
        raise ValueError(apart)
    registry = get_registry()
    try:
        if step and not all(
            registry.Quantity(1, one)._is_multiplicative for one in (unit, scalar.unit)
        ):
            raise ValueError(
                f"State a difference in {unit}, as the value it is added to: in another unit it is ambiguous."
            )
        return float(registry.Quantity(scalar.number, scalar.unit).to(unit).magnitude)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError(apart) from error


def _in_unit(said: str, unit: str | None, *, step: bool = False) -> float:
    """A LINEAR's end or step, in the unit of its start."""
    return _converted(_scalar(said), unit, "A LINEAR's `start` and end", step=step)


class LinearValue(_Value):
    """In equal steps along one axis: from `start` to `stop`, the last position, or by `step`."""

    kind: Literal[AxisValueKind.LINEAR] = AxisValueKind.LINEAR
    axis: str = Field(min_length=1)
    start: quantities.GenericQuantity
    stop: quantities.GenericQuantity | None = None
    step: quantities.GenericQuantity | None = None

    @model_validator(mode="after")
    def _one_end(self) -> "LinearValue":
        if (self.stop is None) == (self.step is None):
            raise ValueError("A LINEAR has a `start` and either a `stop` or a `step`.")
        self._number(0, 2)
        return self

    def _number(self, index: int, size: int) -> float:
        first = _scalar(self.start)
        assert first.number is not None
        if self.step is not None:
            return first.number + index * _in_unit(self.step, first.unit, step=True)
        assert self.stop is not None
        last = _in_unit(self.stop, first.unit)
        if index == size - 1 and size > 1:
            return last
        return first.number + (last - first.number) * index / max(size - 1, 1)

    def _scalar_at(self, index: int, size: int) -> Scalar:
        return Scalar(number=self._number(index, size), unit=_scalar(self.start).unit)

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        if takes.whole:
            raise ValueError("takes whole numbers: list them instead of a LINEAR")
        if self.step is not None and endless(along(self.axis, extent)):
            return _around([takes.canonical(self._scalar_at(0, 2))])
        size = _end_known(self.axis, extent)
        return _around(
            takes.canonical(self._scalar_at(index, size)) for index in (0, size - 1)
        )

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        return (self.axis,)

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position."""
        if self.axis not in position:
            return Answer(needs=(self.axis,))
        covered = extent[self.axis]
        index = covered.index(position[self.axis])
        return Answer(self._scalar_at(index, len(covered)))


class ListValue(_Value):
    """One value per position, the last axis fastest. Null where nobody knows."""

    kind: Literal[AxisValueKind.LIST] = AxisValueKind.LIST
    axes: list[str] = Field(min_length=1)
    numbers: list[float | None] | None = None
    unit: str | None = None
    texts: list[str | None] | None = None
    flags: list[bool | None] | None = None

    @field_validator("axes")
    @classmethod
    def _each_axis_once(cls, axes: list[str]) -> list[str]:
        if len(set(axes)) != len(axes):
            raise ValueError(f"A LIST names an axis once, not {axes}.")
        return axes

    @field_validator("unit")
    @classmethod
    def _a_unit(cls, unit: str | None) -> str | None:
        return (
            None if unit is None else _scalar(generic_quantity_string(f"1 {unit}")).unit
        )

    @model_validator(mode="after")
    def _one_slot(self) -> "ListValue":
        filled = [slot for slot in (self.numbers, self.texts, self.flags) if slot]
        if len(filled) != 1:
            raise ValueError(
                "A LIST is exactly one of `numbers`, `texts` and `flags`, and not empty."
            )
        if self.unit is not None and not self.numbers:
            raise ValueError("Only the `numbers` of a LIST have a `unit`.")
        if len(filled[0]) > MAX_LISTED:
            raise ValueError(
                f"A LIST holds up to {MAX_LISTED} values, not {len(filled[0])}: store them as an array dataset and name it with a LOOKUP."
            )
        return self

    def _scalar_at(self, index: int) -> Scalar | None:
        if self.numbers:
            number = self.numbers[index]
            return None if number is None else Scalar(number=number, unit=self.unit)
        if self.texts:
            text = self.texts[index]
            return None if text is None else Scalar(text=text)
        assert self.flags
        flag = self.flags[index]
        return None if flag is None else Scalar(flag=flag)

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        sizes = [_end_known(axis, extent) for axis in self.axes]
        held = len(self.numbers or self.texts or self.flags or [])
        if held != math.prod(sizes):
            shape = " x ".join(
                f"{size} along {axis}"
                for axis, size in zip(self.axes, sizes, strict=True)
            )
            raise ValueError(
                f"lists {held} value{'s' if held != 1 else ''}, but there are {shape}"
            )
        scalars = (self._scalar_at(index) for index in range(held))
        return _around(takes.canonical(s) for s in scalars if s is not None)

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        return tuple(self.axes)

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position."""
        missing = tuple(axis for axis in self.axes if axis not in position)
        if missing:
            return Answer(needs=missing)
        index = 0
        for axis in self.axes:
            covered = extent[axis]
            index = index * len(covered) + covered.index(position[axis])
        return Answer(self._scalar_at(index))


class LookupValue(_Value):
    """Read from an array dataset, whose axes say what it depends on.

    The server does not read arrays, so whoever wrote it says its lowest and highest value.
    """

    kind: Literal[AxisValueKind.LOOKUP] = AxisValueKind.LOOKUP
    dataset: str = Field(min_length=1)
    unit: str | None = None
    low: float
    high: float
    #: Its axes, written when it is stored: `core.logic.recording` reads them off the dataset.
    along: list[str] = Field(default_factory=list)

    @field_validator("unit")
    @classmethod
    def _a_unit(cls, unit: str | None) -> str | None:
        return (
            None if unit is None else _scalar(generic_quantity_string(f"1 {unit}")).unit
        )

    @model_validator(mode="after")
    def _low_first(self) -> "LookupValue":
        if self.low > self.high:
            raise ValueError("A LOOKUP's `low` is not above its `high`.")
        return self

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        if takes.text or takes.flag:
            raise ValueError(f"takes {takes.says()}, and a LOOKUP holds numbers")
        return _around(
            takes.canonical(Scalar(number=number, unit=self.unit))
            for number in (self.low, self.high)
        )

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        return tuple(self.along)

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """Where to read it for a position."""
        missing = tuple(axis for axis in self.along if axis not in position)
        if missing:
            return Answer(needs=missing)
        there = {axis: extent[axis].index(position[axis]) for axis in self.along}
        return Answer(lookup=(self.dataset, there))


class Selected(_Strict):
    """The positions kept along one axis, as a lens' slice says them."""

    axis: str = Field(min_length=1)
    start: int | None = None
    stop: int | None = None
    step: int | None = Field(None, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _as_a_slice(cls, value: object) -> object:
        """A GraphQL slice arrives as its own model."""
        return value.model_dump() if isinstance(value, BaseModel) else value

    def of(self, covered: range) -> range:
        """Which of an axis' positions it keeps."""
        first, last = covered[0], covered[-1]
        start = first if self.start is None else self.start
        stop = last + 1 if self.stop is None else self.stop
        if first <= start < stop <= last + 1:
            kept = meet(covered, range(start, stop, self.step or 1))
            if kept:
                return kept
        raise ValueError(
            f"keeps {start} to {'the end' if stop == ENDLESS.stop else stop} along {self.axis!r}, where there are {positions_there(covered)}"
        )


def each_axis_once(kept: Iterable[Selected], whose: str) -> None:
    """Refuse a selection that names an axis twice."""
    axes = [one.axis for one in kept]
    if len(set(axes)) != len(axes):
        raise ValueError(f"{whose} names an axis once, not {axes}.")


class Range(Selected):
    """The positions of a piece: an unbroken run."""

    @model_validator(mode="after")
    def _without_steps(self) -> "Range":
        if self.step not in (None, 1):
            raise ValueError(
                "A piece keeps every position of its range: leave `step` out, or state one piece per position."
            )
        return self


class Piece(_Strict):
    """One part, and what holds there."""

    where: list[Range] = Field(min_length=1)
    value: "PieceValue"

    @model_validator(mode="after")
    def _each_axis_once(self) -> "Piece":
        each_axis_once(self.where, "A piece")
        return self

    def within(self, extent: Extent) -> dict[str, range]:
        """The part of an extent it covers."""
        kept = {one.axis: one.of(along(one.axis, extent)) for one in self.where}
        return {**extent, **kept}


class PiecesValue(_Value):
    """Another value for each part. No two parts overlap; between them, nobody knows."""

    kind: Literal[AxisValueKind.PIECES] = AxisValueKind.PIECES
    pieces: list[Piece] = Field(min_length=1, max_length=MAX_PIECES)

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        boxes = [piece.within(extent) for piece in self.pieces]
        for one, other in combinations(boxes, 2):
            if all(meet(one[axis], other[axis]) for axis in extent):
                both = ", ".join(
                    f"{axis} {meet(one[axis], other[axis])[0]}"
                    for axis in extent
                    if (one[axis], other[axis]) != (extent[axis], extent[axis])
                )
                raise ValueError(
                    f"has two pieces for the same place ({both or 'everywhere'}): it has one value there"
                )
        found: list[float | None] = []
        for piece, box in zip(self.pieces, boxes, strict=True):
            found.extend(piece.value.check(takes, box) or ())
        return _around(found)

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        named = [kept.axis for piece in self.pieces for kept in piece.where]
        named += [axis for piece in self.pieces for axis in piece.value.follows()]
        return tuple(dict.fromkeys(named))

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position."""
        needs: list[str] = []
        for piece in self.pieces:
            box = piece.within(extent)
            named = [kept.axis for kept in piece.where]
            if any(
                axis in position and position[axis] not in box[axis] for axis in named
            ):
                continue
            open_axes = [
                axis
                for axis in named
                if axis not in position and box[axis] != extent[axis]
            ]
            if not open_axes:
                return piece.value.at(position, box)
            needs += open_axes
        return Answer(needs=tuple(dict.fromkeys(needs)))


class SumValue(_Value):
    """Values added together, each along its own axes: a delay per frame and one per slice.

    Adding is for what the axes contribute independently. What one axis adds depending on
    another is one LIST over both.
    """

    kind: Literal[AxisValueKind.SUM] = AxisValueKind.SUM
    values: list["SummedValue"] = Field(min_length=2)

    @model_validator(mode="after")
    def _each_along_its_own(self) -> "SumValue":
        seen: set[str] = set()
        for value in self.values:
            if isinstance(value, PiecesValue) and any(
                isinstance(piece.value, SumValue | LookupValue)
                for piece in value.pieces
            ):
                raise ValueError("The PIECES in a SUM hold no SUM and no LOOKUP.")
            # Which is also what makes the lowest and the highest total exact.
            again = seen & set(value.follows())
            if again:
                raise ValueError(
                    f"Two values of a SUM follow axis {min(again)!r}: put them in one, a LIST or PIECES."
                )
            seen |= set(value.follows())
        return self

    def check(self, takes: Takes, extent: Extent) -> Bounds:
        """Refuse what the setting does not take; its lowest and highest value."""
        if takes.text or takes.flag:
            raise ValueError(f"takes {takes.says()}, and a SUM adds numbers")
        unit = _unit_of(self.values[0])
        adds = _Adds(whole=takes.whole, unit=unit)
        bounds = [value.check(adds, extent) for value in self.values]
        known = [bound for bound in bounds if bound is not None]
        if len(known) < len(bounds):
            return None  # one of them is known nowhere, and so is the sum
        return _around(
            takes.canonical(Scalar(number=sum(ends), unit=unit))
            for ends in zip(*known, strict=True)
        )

    def follows(self) -> tuple[str, ...]:
        """The axes it depends on."""
        return tuple(axis for value in self.values for axis in value.follows())

    def _at(self, position: Mapping[str, int], extent: Extent) -> Answer:
        """What it is at a position."""
        answers = [value.at(position, extent) for value in self.values]
        needs = tuple(axis for answer in answers for axis in answer.needs)
        parts = [answer.scalar for answer in answers if answer.scalar is not None]
        if needs or len(parts) < len(answers):
            return Answer(needs=needs)
        adds = _Adds(unit=_unit_of(self.values[0]))
        total = sum(adds.canonical(part) or 0 for part in parts)
        known_by, reason = both((one.known_by, one.reason) for one in answers)
        return Answer(
            Scalar(number=total, unit=adds.unit), known_by=known_by, reason=reason
        )


def _unit_of(value: "AxisValue") -> str | None:
    """The unit a value is said in: that of its first piece, or of its first part."""
    if isinstance(value, PiecesValue):
        return _unit_of(value.pieces[0].value)
    if isinstance(value, SumValue):
        return _unit_of(value.values[0])
    if isinstance(value, ConstantValue):
        return value.scalar().unit
    return _scalar(value.start).unit if isinstance(value, LinearValue) else value.unit


PieceValue = Annotated[
    ConstantValue | LinearValue | ListValue | LookupValue | SumValue,
    Field(discriminator="kind"),
]
#: A LOOKUP is left out: the server does not read arrays, and could not add it.
SummedValue = Annotated[
    ConstantValue | LinearValue | ListValue | PiecesValue, Field(discriminator="kind")
]
for _model in (Piece, PiecesValue, SumValue):
    _model.model_rebuild()

AxisValue = Annotated[
    ConstantValue | LinearValue | ListValue | PiecesValue | LookupValue | SumValue,
    Field(discriminator="kind"),
]


def assumes(value: "AxisValue", known_by: KnownBy | None = None) -> bool:
    """Whether some of a value is only assumed. `known_by` is of what it is in."""
    known_by = value.known_by or known_by
    inside: list[AxisValue] = []
    if isinstance(value, PiecesValue):
        inside = [piece.value for piece in value.pieces]
    elif isinstance(value, SumValue):
        inside = [*value.values]
    if inside:
        return any(assumes(one, known_by) for one in inside)
    return known_by is KnownBy.ASSUMED


def lookups(value: "AxisValue", extent: Extent) -> list[tuple[LookupValue, Extent]]:
    """The lookups in a value, and what each covers."""
    if isinstance(value, PiecesValue):
        return [
            (piece.value, piece.within(extent))
            for piece in value.pieces
            if isinstance(piece.value, LookupValue)
        ]
    return [(value, extent)] if isinstance(value, LookupValue) else []


@dataclass
class Checked:
    """A setting that was checked: as it is stored, and what it is searched by."""

    value: "AxisValue"
    bounds: Bounds = None
    lookups: list[tuple[LookupValue, Extent]] = field(default_factory=list)
