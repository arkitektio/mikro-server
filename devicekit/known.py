"""How a value is known, and why somebody took it to be so.

A value the instrument was told, or a sensor read, speaks for itself. One that was worked out
or taken from elsewhere has a reason beside it, so that whoever reads it can judge it.
"""

import re
from collections.abc import Iterable
from enum import Enum
from typing import Any, Self

import strawberry
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


@strawberry.enum(
    description="How a value is known. SET: What the instrument was told to do. MEASURED: What a sensor read. INFERRED: Worked out from other values that were stated; it has a `reason`. ASSUMED: Taken from elsewhere, a data sheet or what such instruments do; it has a `reason`"
)
class KnownBy(str, Enum):
    SET = "SET"
    MEASURED = "MEASURED"
    INFERRED = "INFERRED"
    ASSUMED = "ASSUMED"


_SURENESS = {KnownBy.ASSUMED: 0, KnownBy.INFERRED: 1}


def sureness(known_by: KnownBy | str | None) -> int:
    """How far a value is to be believed: what is less sure never replaces what is more."""
    return 2 if known_by is None else _SURENESS.get(KnownBy(known_by), 2)


def with_reason(known_by: KnownBy | None, reason: str | None) -> None:
    """Refuse a guess nobody explains, and a reason for nothing."""
    if known_by in _SURENESS and not reason:
        raise ValueError(
            f"What is {known_by.value} has a `reason`: say what it was worked out from, or where it was taken from."  # pyright: ignore[reportOptionalMemberAccess]
        )
    if known_by is None and reason:
        raise ValueError(
            "A `reason` says why something is known as it is: say `knownBy` as well."
        )


def both(
    known: Iterable[tuple[KnownBy | None, str | None]],
) -> tuple[KnownBy | None, str | None]:
    """How what is made of several values is known: no better than the least sure of them."""
    known = list(known)
    least = min(sureness(by) for by, _ in known)
    same = {by for by, _ in known if sureness(by) == least}
    if len(same) != 1:
        return None, None
    reasons = dict.fromkeys(why for by, why in known if by in same and why)
    return same.pop(), "; ".join(reasons) or None


class BasisModel(BaseModel):
    """How one nominal value is known, where nobody read it off the part."""

    model_config = ConfigDict(extra="forbid")

    of: str
    known_by: KnownBy
    reason: str | None = Field(None, min_length=1)

    @field_validator("of")
    @classmethod
    def _as_it_is_stored(cls, name: str) -> str:
        """`pulseWidth`, as GraphQL spells it, is `pulse_width`."""
        return re.sub(r"(?<!^)([A-Z])", r"_\1", name).lower()

    @model_validator(mode="after")
    def _explained(self) -> Self:
        if self.known_by is KnownBy.SET:
            raise ValueError(
                f"`{self.of}` is what a part is, which nobody SET: what it was set to belongs in the recording."
            )
        with_reason(self.known_by, self.reason)
        return self


#: Not values of a part, but what says which it is.
_NAMES = frozenset({"id", "kind", "basis", "settings", "specs"})


class Grounded(BaseModel):
    """What a part is, with how some of it is known. What `basis` does not name, the part or its maker says."""

    basis: list[BasisModel] | None = None

    @model_validator(mode="after")
    def _of_what_is_said(self) -> Self:
        named = [one.of for one in self.basis or ()]
        if len(set(named)) != len(named):
            raise ValueError(f"A `basis` names a value once, not {named}.")
        said = {
            name
            for name in type(self).model_fields
            if name not in _NAMES and getattr(self, name) not in (None, [])
        }
        for own in ("settings", "specs"):
            said |= {one.name for one in getattr(self, own, None) or ()}
        for name in named:
            if name not in said:
                raise ValueError(
                    f"The `basis` says how `{name}` is known, but no such value is stated: there are {sorted(said)}."
                )
        return self

    def assumed(self, *names: str) -> dict[str, str]:
        """Which of these values are only assumed, and why."""
        return {
            one.of: one.reason or ""
            for one in self.basis or ()
            if one.of in names and one.known_by is KnownBy.ASSUMED
        }


def written_over(
    under: dict[str, Any], fresh: dict[str, Any], certain: Iterable[str] = ()
) -> dict[str, Any]:
    """Stored nominal values with others written over them, each with its own `basis`.

    What is less sure replaces nothing surer, but for the fields in `certain`: a person's word.
    """
    under, fresh, certain = dict(under), dict(fresh), set(certain)
    had = {one["of"]: one for one in under.pop("basis", None) or ()}
    has = {one["of"]: one for one in fresh.pop("basis", None) or ()}
    for name, value in fresh.items():
        less = sureness(has.get(name, {}).get("known_by")) < sureness(
            had.get(name, {}).get("known_by")
        )
        if name in under and less and name not in certain:
            continue
        under[name] = value
        had.pop(name, None)
        if name in has:
            had[name] = has[name]
    if had:
        under["basis"] = [had[name] for name in sorted(had)]
    return under
