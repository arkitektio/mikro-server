"""What a recording is searched by: a flat list, worked out from it and written beside it.

A search asks what was so during one read: this laser, that strongly, through that objective. So the
list has a row per read, part and value, with every setting that was said around several reads
repeated for each of them, by the rules a position is answered with (:mod:`recordkit.reading`).
The recording stays the truth; the list can be made again from it at any time.

What counts for a read
    What was held while it ran; the pulses and gradients played before it, which made its contrast;
    and a flash before it, when nothing was lit during it.
What does not
    What only ran beside it, or in another turn. A source at zero power, a part out of the beam or in
    another slot, a filter on the way to another detector: the part is then not in the list at all.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import Enum
from itertools import product
from math import prod
from types import NoneType
from typing import Any, get_args

from devicekit.models import SettingModel
from kanne_server import scalars
from kanne_server.scalars import SCALAR_MAP, generic_quantity_struct
from optikit.inputs import NominalInput, SpectrumInput
from optikit.path import LightRole
from recordkit.blocks import Hold, HoldRole, Placed, Read
from recordkit.claims import CLAIMS, Claim, ClaimKind
from recordkit.instrument import FOR_LIGHT, ON_SPINS, InstrumentModel, LightEdge
from recordkit.parts import NOMINALS, Element, InstrumentEdgeKind, InstrumentElementKind
from recordkit.reading import HeldPart, HeldRelation, Readout, StatedPart, every_readout
from recordkit.settings import (
    GIVEN,
    IN_BEAM,
    SETTINGS,
    SLOT,
    SOURCES,
)
from recordkit.values import (
    AxisValue,
    ConstantValue,
    Extent,
    Scalar,
    Takes,
    endless,
    meet,
)

Kind = InstrumentElementKind

#: Up to so many different values are listed one by one; more are kept as their range.
MAX_DISTINCT = 32
#: Up to so many positions are looked at one by one; of more, the whole value's range is taken.
MAX_POSITIONS = 1000

#: Of a maker's name, as much as an index holds.
MAX_NAME = 200

#: The name of the row every read has.
READ = "READ"
DURATION = f"{READ}.duration"
ROLE = "role"


@dataclass(frozen=True)
class Found:
    """One value a dataset is found by. Without one: that the part was there, or that it was said."""

    read: int
    part: str
    name: str
    #: In the base unit of its setting, both ends included.
    low: float | None = None
    high: float | None = None
    text: str | None = None
    #: What the part is sold as, and not how it was set.
    nominal: bool = False


Span = tuple[float | None, float | None, str | None]
_SAID: Span = (None, None, None)


# ---- What can be searched by ----


def _nominal_takes(kind: Kind) -> dict[str, Takes]:
    """What a part of a kind is sold as, by the types it is sent in."""
    found: dict[str, Takes] = {}
    for name in NOMINALS[kind].model_fields if kind in NOMINALS else ():
        if name not in ("basis", "specs"):
            found[_NOMINAL_NAMES.get(name, name)] = _takes(name)
    return found


#: Those whose name is a setting of another sort elsewhere: the elements of a coil are names.
_NOMINAL_NAMES = {"elements": "element_count"}
#: Quantities no scalar of their own stands for.
_LIKE = {
    "energy_spread": "0.7 eV",
    "max_amplitude": "45 mT/m",
    "max_slew_rate": "200 T/m/s",
}


def _takes(name: str) -> Takes:
    (sent,) = {
        inner
        for one in get_args(NominalInput.__annotations__[name])
        if one is not NoneType
        for inner in (get_args(one) or (one,))
    }
    if sent is SpectrumInput:
        return Takes(quantity=scalars.Length)
    if name in _LIKE:
        return Takes(like=_LIKE[name])
    if sent in SCALAR_MAP:
        return Takes(quantity=sent)
    if issubclass(sent, Enum):
        return Takes(text=True, choices=frozenset(one.value for one in sent))
    return {
        bool: Takes(flag=True),
        int: Takes(whole=True),
        float: Takes(number=True),
        str: Takes(text=True),
    }[sent]


#: Who can be there for something.
_WITH_ROLES = (*SOURCES, Kind.COIL, Kind.GRADIENT)
_ROLES = Takes(
    text=True,
    choices=frozenset(one.value for roles in (HoldRole, LightRole) for one in roles),
)

#: What each kind of part is found by: how it was set, what it is sold as, and what it was for.
SEARCHED: dict[Kind, dict[str, Takes]] = {
    kind: {
        **_nominal_takes(kind),
        **{name: one.takes for name, one in SETTINGS[kind].items() if name != IN_BEAM},
        **({ROLE: _ROLES} if kind in _WITH_ROLES else {}),
    }
    for kind in SETTINGS
}


def named(name: str) -> str:
    """How a setting is called that only the maker has a name for."""
    return f"named.{name[:MAX_NAME]}"


def claimed(kind: ClaimKind, name: str | None = None) -> str:
    """The name of the row of a claim."""
    return f"stated.{kind.value}" + (f".{name[:MAX_NAME]}" if name else "")


# ---- Values ----


def spanned(scalar: Scalar, takes: Takes) -> Span:
    """One value, as it is searched by."""
    if scalar.number is None:
        flag = None if scalar.flag is None else str(scalar.flag).lower()
        return None, None, scalar.text if flag is None else flag
    if not takes.anything:
        number = takes.canonical(scalar)
        return number, number, None
    if scalar.unit is None:
        return scalar.number, scalar.number, None
    return in_base_units(str(scalar.spelled()))


def in_base_units(quantity: str) -> Span:
    """A quantity nobody said the kind of: its number, and beside it what it measures."""
    struct = generic_quantity_struct(quantity)
    if struct["dimension"] == scalars.ARBITRARY_DIMENSION:
        number = float(struct["magnitude"])
    else:
        parsed = scalars.parse_generic_quantity(quantity).to_base_units()
        number = float(parsed.magnitude)
    return number, number, struct["dimension"]


def _spans(
    value: AxisValue,
    takes: Takes,
    position: Mapping[str, int],
    extent: Extent,
    covers: Extent,
) -> list[Span]:
    """What a value was at everything a read made: one by one, or from the lowest to the highest.

    `extent` is what the value counts through, `covers` what the read made of it, and `position` where
    it made a single one.
    """
    at = {
        axis: index for axis, index in position.items() if index in extent.get(axis, ())
    }
    open_ = {
        axis: meet(extent[axis], covers[axis]) if axis in covers else extent[axis]
        for axis in value.follows()
        if axis not in at and axis in extent
    }
    ended = not any(endless(positions) for positions in open_.values())
    if ended and prod(map(len, open_.values())) <= MAX_POSITIONS:
        answers = [
            value.at({**at, **dict(zip(open_, turn, strict=True))}, extent)
            for turn in product(*open_.values())
        ]
        if all(one.lookup is None and not one.needs for one in answers):
            known = {one.scalar for one in answers if one.scalar is not None}
            return _gathered({spanned(one, takes) for one in known})
    bounds = None if takes.anything else value.check(takes, extent)
    return [_SAID if bounds is None else (*bounds, None)]


def _gathered(spans: set[Span]) -> list[Span]:
    """Different values as they are, or as one range per unit when there are many."""
    if len(spans) <= MAX_DISTINCT:
        return sorted(spans, key=str)
    numbers: dict[str | None, list[float]] = {}
    kept: list[Span] = []
    for low, high, text in spans:
        if low is None or high is None:
            kept.append((low, high, text))
        else:
            numbers.setdefault(text, []).extend((low, high))
    return kept + [(min(all_), max(all_), text) for text, all_ in numbers.items()]


def nominal_spans(element: Element) -> dict[str, list[Span]]:
    """What a part is sold as, by the names it is found by."""
    found: dict[str, list[Span]] = {}
    sold_as = element.sold_as
    for name in type(sold_as).model_fields if sold_as is not None else ():
        said: Any = getattr(sold_as, name)
        if name == "basis" or said is None:
            continue
        if name == "specs":
            for spec in said:
                found[named(spec.name)] = [_specified(spec)]
            continue
        called = _NOMINAL_NAMES.get(name) or name
        each = said if isinstance(said, list) else [said]
        found[called] = [_sold(one, SEARCHED[element.is_a][called]) for one in each]
    return found


def _specified(spec: SettingModel) -> Span:
    value = ConstantValue(
        **spec.model_dump(exclude={"name"}, exclude_none=True)
    ).scalar()
    return spanned(value, Takes(anything=True))


def _sold(said: Any, takes: Takes) -> Span:  # noqa: ANN401 -- a nominal value
    if hasattr(said, "min"):  # a band
        return float(said.min), float(said.max), None
    if isinstance(said, Enum):
        return None, None, said.value
    if isinstance(said, bool):
        return None, None, str(said).lower()
    if takes.like is not None:
        number, _, _ = in_base_units(said)
        return number, number, None
    if isinstance(said, str):
        return None, None, said
    return float(said), float(said), None  # a quantity is in its canonical unit already


# ---- A recording ----


def searched(
    placed: list[Placed],
    instrument: InstrumentModel | None,
    extent: Extent,
    claims: Iterable[Claim],
) -> set[Found]:
    """Everything a recording is found by. Its instrument knows what its parts are sold as."""
    claims = [*claims]
    found: set[Found] = set()
    for readout in every_readout(placed, extent, stated=claims):
        found.update(_of_read(readout, placed, instrument, extent, claims))
    return found or {*_of_whole(claims, extent)}


def _of_read(
    readout: Readout,
    placed: list[Placed],
    instrument: InstrumentModel | None,
    extent: Extent,
    claims: list[Claim],
) -> Iterator[Found]:
    here, read = readout.read, readout.read.index
    block, covers = here.block, here.covers
    assert isinstance(block, Read)
    position = {axis: covers[axis][0] for axis in extent if len(covers[axis]) == 1}

    def seen(value: AxisValue, takes: Takes, own: Extent) -> list[Span]:
        return _spans(value, takes, position, own, covers)

    yield Found(read, "", READ)
    if block.duration is not None:
        takes = Takes(quantity=scalars.Duration)
        for span in seen(block.duration, takes, here.extent):
            yield Found(read, "", DURATION, *span)

    counting = [*_counting(readout)]
    parts: dict[str, dict[str, set[Span]]] = {}
    kinds = {held.part: held.kind for held in counting}
    for held in counting:
        mine = parts.setdefault(held.part, {})
        for name, takes, value in _said_of(held, placed[held.block]):
            spans = seen(value, takes, placed[held.block].extent)
            mine.setdefault(name, set()).update(spans)
        if held.role is not None:
            mine.setdefault(ROLE, set()).add((None, None, held.role.value))
    if instrument is not None:
        kinds |= {one.id: one.is_a for one in instrument.elements}
        _what_nobody_set(parts, instrument, readout.part)
    for part in _there(parts, kinds, readout.part, instrument):
        kind, settings = kinds[part].value, parts[part]
        yield Found(read, part, kind)
        for name, spans in settings.items():
            if name != IN_BEAM:
                for span in _gathered(spans):
                    yield Found(read, part, f"{kind}.{name}", *span)
        if instrument is not None and part in instrument.by_id:
            yield from sold(read, instrument.by_id[part], settings)

    blocks = {held.block for held in counting}
    for one in readout.stated:
        if one.in_effect or one.block in blocks:
            own, among = extent, claims
            if one.block is not None:
                on = placed[one.block]
                own, among = on.extent, on.block.stated  # pyright: ignore[reportAttributeAccessIssue]
            takes = CLAIMS[one.kind]
            for claim in among:
                if _is_same(claim, one):
                    called = claimed(claim.kind, claim.name)
                    for span in seen(claim.value, takes, own):
                        yield Found(read, claim.part or "", called, *span)


def _is_same(claim: Claim, stated: StatedPart) -> bool:
    return (claim.kind, claim.part, claim.name, claim.of) == (
        stated.kind,
        stated.part,
        stated.name,
        stated.of,
    )


def _of_whole(claims: list[Claim], extent: Extent) -> Iterator[Found]:
    """What a recording is found by of which nobody described a read."""
    yield Found(0, "", READ)
    for claim in claims:
        for span in _spans(claim.value, CLAIMS[claim.kind], {}, extent, extent):
            yield Found(0, claim.part or "", claimed(claim.kind, claim.name), *span)


def sold(read: int, element: Element, said: Iterable[str]) -> Iterator[Found]:
    """What a part is sold as, but for what was `said` of how it was set."""
    said, kind = {*said}, element.is_a.value
    for name, spans in nominal_spans(element).items():
        if name not in said:
            for span in spans:
                yield Found(read, element.id, f"{kind}.{name}", *span, nominal=True)


def _counting(readout: Readout) -> Iterator[HeldPart]:
    """What was held for a read, as far as it counts for it."""
    lit = any(one.in_effect and one.gives_light for one in readout.held)
    for one in readout.held:
        made_contrast = one.kind in ON_SPINS or (one.gives_light and not lit)
        if one.in_effect or (one.relation is HeldRelation.BEFORE and made_contrast):
            yield one


def _said_of(held: HeldPart, here: Placed) -> Iterator[tuple[str, Takes, AxisValue]]:
    """What one block held of a part, less what a block further in overruled."""
    block = here.block
    assert isinstance(block, Hold | Read)
    for settings in block.settings:
        if settings.part != held.part:
            continue
        table = SETTINGS[settings.about]
        for name, value in settings.values().items():
            if name in table and name in held.settings:
                yield name, table[name].takes, value
            elif name in held.settings:
                yield named(name), Takes(anything=True), value


# ---- Which parts were there ----

#: Those that are only there when they were read, or said to have been used.
_READING = (Kind.DETECTOR, Kind.CAMERA)
_WHEN_USED = (
    *SOURCES,
    Kind.COIL,
    Kind.GRADIENT,
    Kind.ELECTRODE,
    Kind.HEADSTAGE,
    Kind.AMPLIFIER,
    Kind.STIMULATOR,
    Kind.SAMPLE,
)


def _what_nobody_set(
    parts: dict[str, dict[str, set[Span]]],
    instrument: InstrumentModel,
    reading: str | None,
) -> None:
    """Add the parts of an instrument nobody said a setting of, and what its light was for."""
    for element in instrument.elements:
        if element.is_a not in _WHEN_USED or element.id == reading:
            parts.setdefault(element.id, {})
    for edge in instrument.edges:
        if not isinstance(edge, LightEdge) or edge.source not in parts:
            continue
        mine = parts[edge.source]
        if instrument.by_id[edge.source].is_a in SOURCES and ROLE not in mine:
            mine[ROLE] = {(None, None, role.value) for role in edge.roles}


def _there(
    parts: Mapping[str, Mapping[str, set[Span]]],
    kinds: Mapping[str, Kind],
    reading: str | None,
    instrument: InstrumentModel | None,
) -> Iterator[str]:
    """The parts that were there for a read: used, in the beam, and on the way to what read it."""
    dark = {(0.0, 0.0, None)}
    lit = {
        part
        for part in parts
        if kinds[part] in SOURCES
        and not any(parts[part].get(given) == dark for given in GIVEN)
    }
    on_the_way = _on_the_way(instrument, reading, lit)
    for part, settings in parts.items():
        kind = kinds[part]
        out = settings.get(IN_BEAM) == {(None, None, "false")}
        if out or (kind in SOURCES and part not in lit):
            continue
        if kind in _READING and reading not in (None, part):
            continue
        changer = instrument.carriers.get(part) if instrument else None
        if changer is not None and changer.is_a is Kind.CHANGER:
            slots = {name for _, _, name in parts.get(changer.id, {}).get(SLOT, ())}
            holding = {slot.name for slot in changer.slots or () if slot.holds == part}  # pyright: ignore[reportAttributeAccessIssue]
            if not slots & holding or changer.id not in on_the_way:
                continue
        elif part not in on_the_way and kind not in SOURCES:
            continue
        yield part


class _Everywhere(frozenset[str]):
    """When nobody knows the way, everything may be on it."""

    def __contains__(self, part: object) -> bool:
        return True


def _on_the_way(
    instrument: InstrumentModel | None, reading: str | None, lit: set[str]
) -> frozenset[str]:
    """The parts between what gave light and what read it, and those nothing goes to or from."""
    if instrument is None or reading is None:
        return _Everywhere()
    into: dict[str, set[str]] = {}
    out: dict[str, set[str]] = {}
    for edge in instrument.edges:
        if edge.carries is not InstrumentEdgeKind.WIRE:
            into.setdefault(edge.target, set()).add(edge.source)
            out.setdefault(edge.source, set()).add(edge.target)
    if reading not in into:
        return _Everywhere()
    before = _reached({reading}, into)
    after = _reached(lit, out)
    return frozenset(
        one.id
        for one in instrument.elements
        if (one.id not in into and one.id not in out)
        or (
            one.id in before
            and (one.id in after or not lit or one.is_a not in FOR_LIGHT)
        )
    )


def _reached(start: set[str], steps: Mapping[str, set[str]]) -> set[str]:
    found, todo = set(start), list(start)
    while todo:
        for step in steps.get(todo.pop(), ()):
            if step not in found:
                found.add(step)
                todo.append(step)
    return found
