"""What to look for in recordings: a filter per kind of part, made from the settings there are.

A part's filter has what its settings and its nominal values have (:data:`recordkit.search.SEARCHED`),
so a setting that is added can be searched by without anything written here.
"""

from collections.abc import Iterator
from functools import reduce
from operator import or_
from typing import Annotated, Any, Literal, Optional, Self

import strawberry
from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator
from strawberry.types.scalar import ScalarDefinition

from core.input_unions import union_member_input
from optikit.inputs import NominalInput
from recordkit.claims import ClaimKind
from recordkit.inputs import SettingsInput
from recordkit.parts import InstrumentElementKind
from recordkit.search import SEARCHED
from recordkit.values import Takes

Kind = InstrumentElementKind


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- What is looked for ----


class RangeSought(_Strict):
    """From one number to another, both included. A value that varies is found when some of it is there."""

    min: str | float | None = None
    max: str | float | None = None

    @model_validator(mode="after")
    def _an_end(self) -> Self:
        if self.min is None and self.max is None:
            raise ValueError("A range has a `min`, a `max` or both.")
        return self


class NamedSought(_Strict):
    """A setting only the maker has a name for."""

    name: str = Field(min_length=1)
    number: RangeSought | None = None
    text: list[str] | None = None
    flag: bool | None = None

    @model_validator(mode="after")
    def _one_of_them(self) -> Self:
        if sum(one is not None for one in (self.number, self.text, self.flag)) > 1:
            raise ValueError(
                f"{self.name!r} is looked for as a `number`, a `text` or a `flag`: say one."
            )
        return self


class PartSought(_Strict):
    """One part, and what was so of it during the read. Without anything: that it was there."""

    named: list[NamedSought] = Field(default_factory=list)

    @property
    def about(self) -> Kind:
        """The kind of part it is."""
        return self.kind  # pyright: ignore[reportAttributeAccessIssue]

    def sought(self) -> Iterator[tuple[str, Takes, RangeSought | list[str] | bool]]:
        """Every value it asks for, by name."""
        for name, takes in SEARCHED[self.about].items():
            value = getattr(self, name)
            if value is not None:
                yield name, takes, value


class ClaimSought(_Strict):
    """Something the machine stated."""

    kind: ClaimKind
    name: str | None = Field(None, min_length=1)
    number: RangeSought | None = None
    text: list[str] | None = None
    flag: bool | None = None

    @model_validator(mode="after")
    def _named_when_other(self) -> Self:
        if (self.name is None) == (self.kind is ClaimKind.OTHER):
            raise ValueError("A claim has a `name` when it is an OTHER, and only then.")
        if sum(one is not None for one in (self.number, self.text, self.flag)) > 1:
            raise ValueError(
                f"{self.kind.value} is looked for as a `number`, a `text` or a `flag`: say one."
            )
        return self


def _sent_as(takes: Takes) -> Any:  # noqa: ANN401 -- a type
    if takes.text:
        return list[str]
    return bool if takes.flag else RangeSought


def _member(kind: Kind) -> type[PartSought]:
    fields: dict[str, Any] = {
        "kind": (Literal[kind], kind),
        **{
            name: (Optional[_sent_as(takes)], None)  # noqa: UP045 -- built, not written
            for name, takes in SEARCHED[kind].items()
        },
    }
    name = f"{kind.value.title().replace('_', '')}Filter"
    return create_model(name, __base__=PartSought, **fields)


#: Each kind's strict filter, by its kind.
FILTER_MEMBERS: dict[Kind, type[PartSought]] = {
    kind: _member(kind) for kind in SEARCHED
}
AnyPartSought = Annotated[
    reduce(or_, FILTER_MEMBERS.values()), Field(discriminator="kind")
]


class ReadSought(_Strict):
    """What was so during one and the same read."""

    parts: list[AnyPartSought] = Field(default_factory=list)  # pyright: ignore[reportInvalidTypeForm]
    without: list[AnyPartSought] = Field(default_factory=list)  # pyright: ignore[reportInvalidTypeForm]
    stated: list[ClaimSought] = Field(default_factory=list)
    duration: RangeSought | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if not (self.parts or self.without or self.stated or self.duration):
            raise ValueError("Say what to look for in a read.")
        return self


# ---- As sent ----


class Sought:
    """A number to look for: with its unit, as in '556 nm', or without for what has none, as in 1.3."""


def _number(raw: object) -> str | float:
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        raise ValueError(
            f"A number, or a quantity with its unit like '556 nm', not {raw!r}"
        )
    return raw


SCALAR_MAP: dict[object, ScalarDefinition] = {
    Sought: strawberry.scalar(
        name="QuantityOrNumber",
        description=Sought.__doc__,
        serialize=_number,
        parse_value=_number,
    )
}


@strawberry.input(
    description="From one value to another, both included. What varied, a power that rose with depth, is found when some of it is in the range"
)
class RangeInput:
    min: Sought | None = strawberry.field(
        default=None,
        description="The lowest, with its unit where it has one: '556 nm', or 1.3. Left out: no lower end",
    )
    max: Sought | None = strawberry.field(
        default=None, description="The highest. Left out: no upper end"
    )


@strawberry.input(
    description="A setting only the maker has a name for. With nothing but its `name`: that it was said"
)
class NamedFilterInput:
    name: str = strawberry.field(description="What the maker calls it, exactly")
    number: RangeInput | None = strawberry.field(
        default=None,
        description="Its number. With a unit, only values measuring the same are found",
    )
    text: list[str] | None = strawberry.field(
        default=None, description="Its text: any of these"
    )
    flag: bool | None = strawberry.field(default=None, description="Yes or no")


_ROLE = "What it was there for, as a HOLD or an edge says: any of these, e.g. DEPLETION"
_ANY = "Any of these"


def _described(name: str) -> str:
    """What a value is, as the input it is stated with says."""
    if name == "role":
        return _ROLE
    stated_as = {"element_count": "elements"}.get(name, name)
    order = (NominalInput,) if stated_as != name else (SettingsInput, NominalInput)
    for sent in order:
        for field in sent.__strawberry_definition__.fields:  # pyright: ignore[reportAttributeAccessIssue]
            if field.python_name == stated_as:
                return (field.description or "").split(") ", 1)[-1]
    raise LookupError(name)


def _flat() -> type:
    """Every value of every kind: the wire form of a part's filter."""
    having: dict[str, list[Kind]] = {}
    for kind, values in SEARCHED.items():
        for name in values:
            having.setdefault(name, []).append(kind)
    annotations: dict[str, object] = {
        "kind": Kind,
        "named": list[NamedFilterInput] | None,
    }
    fields: dict[str, object] = {
        "kind": strawberry.field(description="What kind of part"),
        "named": strawberry.field(
            default=None, description="Settings under the maker's own names"
        ),
    }
    for name, kinds in having.items():
        sent = {_sent_as(SEARCHED[kind][name]) for kind in kinds}
        if len(sent) != 1:
            raise TypeError(f"{name!r} is searched by in two ways: {sent}")
        what = sent.pop()
        annotations[name] = (RangeInput if what is RangeSought else what) | None
        of = ", ".join(kind.value for kind in kinds)
        any_ = f". {_ANY}" if what == list[str] and name != "role" else ""
        fields[name] = strawberry.field(
            default=None, description=f"({of}) {_described(name)}{any_}"
        )
    body = {**fields, "__annotations__": annotations, "__module__": __name__}
    return strawberry.input(
        type("RecordedPartFilterInput", (), body),
        description='A part that was used in a read, and what was so of it then: everything said here is true of the same part. Without any value: that it was there. A source at zero power, and what was out of the beam or in another slot, was not. How it was set counts, and where nobody said, what it is sold as. The member inputs annotated `@unionElementOf(union: "RecordedPartFilterInput")` say which values each kind has',
    )


RecordedPartFilterInput = _flat()


@strawberry.input(
    description="Something the machine stated, wherever it stands. With nothing but its `kind`: that it was stated"
)
class ClaimFilterInput:
    kind: ClaimKind = strawberry.field(description="What it claims")
    name: str | None = strawberry.field(
        default=None, description="(OTHER) What the maker calls it"
    )
    number: RangeInput | None = strawberry.field(
        default=None,
        description="Its value, with the unit it has: '1000 s/mm**2' for a B_VALUE",
    )
    text: list[str] | None = strawberry.field(
        default=None, description="Its text: any of these"
    )
    flag: bool | None = strawberry.field(default=None, description="Yes or no")


@strawberry.input(
    description="What was so during one read: everything said here is true of the same one, so a laser and a filter of two different channels do not match together. For several reads, join filters with `AND`"
)
class ReadFilterInput:
    parts: list[RecordedPartFilterInput] | None = strawberry.field(  # pyright: ignore[reportInvalidTypeForm]
        default=None, description="Every one of these was used"
    )
    without: list[RecordedPartFilterInput] | None = strawberry.field(  # pyright: ignore[reportInvalidTypeForm]
        default=None,
        description="None of these was, as far as anybody said: a recording that does not mention a pinhole is one without",
    )
    stated: list[ClaimFilterInput] | None = strawberry.field(
        default=None, description="The machine stated every one of these"
    )
    duration: RangeInput | None = strawberry.field(
        default=None,
        description="How long one readout took: an exposure, e.g. '100 ms'",
    )


#: Referenced by no field, so the schema must be told of them.
filter_union_types: list[type] = [
    union_member_input(
        "RecordedPartFilterInput",
        RecordedPartFilterInput,
        member,
        f"{member.__name__}Input",
        kind.value,
    )
    for kind, member in FILTER_MEMBERS.items()
]
