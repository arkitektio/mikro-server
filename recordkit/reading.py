"""What was so when one position was recorded: worked out from the recording, stored nowhere.

It starts at the read that made the position and looks outward: at what was held around it, ran
together with it, and came before and after.
"""

from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum

import strawberry

from optikit.path import LightRole
from recordkit.blocks import (
    BlockOrder,
    Hold,
    Loop,
    Placed,
    Read,
    began,
    lasted,
    said,
)
from recordkit.settings import PartSettings, SettingsKind
from recordkit.values import Answer, Extent


@strawberry.enum(
    description="How a held setting stands to a read. AROUND: It was held while the read ran. TOGETHER: It ran at the same time. PARALLEL: It ran alongside, on its own clock, and nobody said whether at that moment. BEFORE, AFTER: Its turn came earlier, or later. UNKNOWN: Both belong together, but nobody said how"
)
class HeldRelation(str, Enum):
    AROUND = "AROUND"
    TOGETHER = "TOGETHER"
    PARALLEL = "PARALLEL"
    BEFORE = "BEFORE"
    AFTER = "AFTER"
    UNKNOWN = "UNKNOWN"


#: What counts as having been so during a read.
IN_EFFECT = (HeldRelation.AROUND, HeldRelation.TOGETHER, HeldRelation.UNKNOWN)


@dataclass
class HeldPart:
    """One part's settings, as one block held them."""

    block: int
    part: str
    kind: SettingsKind
    relation: HeldRelation
    gives_light: bool
    #: Less those a block inside it held differently for the whole read.
    settings: dict[str, Answer]
    role: LightRole | None = None
    duration: Answer | None = None

    @property
    def in_effect(self) -> bool:
        """Whether it was so during the read."""
        return self.relation in IN_EFFECT


@dataclass
class Readout:
    """One read that made a position."""

    read: Placed
    part: str | None
    held: list[HeldPart] = field(default_factory=list)
    #: In seconds from the recording's start: its first turn's beginning, its last one's end.
    start: float | None = None
    end: float | None = None
    duration: Answer | None = None
    #: Axes left open along which this read made only some positions.
    needs: tuple[str, ...] = ()
    #: Axes nobody says how it went through.
    unsaid: tuple[str, ...] = ()


def readouts(
    placed: list[Placed],
    position: Mapping[str, int],
    dataset: Extent,
    *,
    centred: bool = False,
) -> list[Readout]:
    """Every read that made a position, and what was held for it."""
    around = {one.index: frozenset(outer.index for outer in one.up()) for one in placed}
    return [
        _readout(one, position, dataset, around, centred)
        for one in placed
        if isinstance(one.block, Read) and not one.described and _there(one, position)
    ]


def _there(here: Placed, position: Mapping[str, int]) -> bool:
    return all(
        index in here.extent[axis]
        for axis, index in position.items()
        if axis in here.extent
    )


def _readout(
    here: Placed,
    position: Mapping[str, int],
    dataset: Extent,
    around: Mapping[int, frozenset[int]],
    centred: bool,
) -> Readout:
    block = here.block
    assert isinstance(block, Read)
    end = began(here, position, last=True, centred=centred)
    lasting = lasted(here, position)
    told = said(here)
    return Readout(
        read=here,
        part=block.part,
        held=_closest(_held(here, position, centred), around),
        start=began(here, position, centred=centred),
        end=None if end is None or lasting is None else end + lasting,
        duration=_answer(here, position),
        needs=tuple(
            axis
            for axis, positions in dataset.items()
            if axis not in position and here.extent[axis] != positions
        ),
        unsaid=tuple(
            axis
            for axis, positions in dataset.items()
            if len(positions) > 1 and axis not in told
        ),
    )


def _answer(here: Placed, position: Mapping[str, int]) -> Answer | None:
    duration = getattr(here.block, "duration", None)
    return None if duration is None else duration.at(position, here.extent)


def _closest(
    held: Iterator[HeldPart], around: Mapping[int, frozenset[int]]
) -> list[HeldPart]:
    """Of a setting held by blocks around the read, the innermost.

    What only ran beside the read overrules nothing: steps in turn all stay, and so does the
    level they stepped away from.
    """
    kept: list[HeldPart] = []
    #: The blocks around one that held a setting throughout.
    over: dict[tuple[str, str], set[int]] = {}
    for one in held:
        if one.in_effect:
            stated = len(one.settings)
            one.settings = {
                name: answer
                for name, answer in one.settings.items()
                if one.block not in over.get((one.part, name), ())
            }
            if one.relation is HeldRelation.AROUND:
                for name in one.settings:
                    over.setdefault((one.part, name), set()).update(around[one.block])
            if stated and not one.settings:
                continue
        kept.append(one)
    return kept


def _held(
    read: Placed, position: Mapping[str, int], centred: bool
) -> Iterator[HeldPart]:
    """What was held for a read, the closest to it first."""
    block = read.block
    assert isinstance(block, Read)
    yield from _parts(read, block.settings, position, HeldRelation.AROUND)
    inner, looped = read, False
    for outer in read.up():
        for sibling in outer.inside:
            if sibling is not inner:
                yield from _beside(
                    sibling, inner, outer, position, read, looped, centred
                )
        if isinstance(outer.block, Hold):
            yield from _parts(
                outer, outer.block.settings, position, HeldRelation.AROUND
            )
        inner, looped = outer, looped or isinstance(outer.block, Loop)


def _parts(
    here: Placed,
    settings: list[PartSettings],
    position: Mapping[str, int],
    relation: HeldRelation,
) -> Iterator[HeldPart]:
    block = here.block
    for one in settings:
        yield HeldPart(
            block=here.index,
            part=one.part,
            kind=one.about,
            relation=relation,
            gives_light=one.gives_light(),
            settings={
                name: value.at(position, here.extent)
                for name, value in one.values().items()
            },
            role=block.role if isinstance(block, Hold) else None,
            duration=_answer(here, position) if isinstance(block, Hold) else None,
        )


def _beside(
    sibling: Placed,
    inner: Placed,
    outer: Placed,
    position: Mapping[str, int],
    read: Placed,
    looped: bool,
    centred: bool,
) -> Iterator[HeldPart]:
    """What was held in a block next to the one the read is in."""
    how = getattr(outer.block, "how", BlockOrder.UNKNOWN)
    # What a routine tried or found was not what was held.
    everything = list(sibling.recorded())
    if how is not BlockOrder.TOGETHER and any(
        isinstance(o.block, Read) for o in everything
    ):
        return  # it made other data, and what it held was for that
    # The innermost first, as around a read.
    for here in reversed(everything):
        block = here.block
        if not isinstance(block, Hold):
            continue
        # Another loop over the same axis is at a turn of its own.
        there = {
            axis: index
            for axis, index in position.items()
            if axis not in here.looped - outer.looped
            or index in here.extent.get(axis, ())
        }
        if not _there(here, there):
            continue
        if how is BlockOrder.IN_TURN:
            first = outer.inside.index(sibling) < outer.inside.index(inner)
            relation = HeldRelation.BEFORE if first else HeldRelation.AFTER
        elif how is BlockOrder.UNKNOWN:
            relation = HeldRelation.UNKNOWN
        elif looped or _hidden_between(here, outer):
            relation = _by_time(here, read, outer, position, centred)
        else:
            relation = HeldRelation.TOGETHER
        yield from _parts(here, block.settings, there, relation)


def _hidden_between(here: Placed, outer: Placed) -> bool:
    """Whether a loop lies between, one without a name included."""
    for one in here.up():
        if one is outer:
            return False
        if isinstance(one.block, Loop):
            return True
    return False


def _by_time(
    hold: Placed,
    read: Placed,
    outer: Placed,
    position: Mapping[str, int],
    centred: bool,
) -> HeldRelation:
    """How two stand that run side by side, one of them repeating: by their times."""
    if _hidden_between(hold, outer):
        return HeldRelation.PARALLEL
    spans = []
    for one in (hold, read):
        start = began(one, position, since=outer, centred=centred)
        end = began(one, position, last=True, since=outer, centred=centred)
        lasting = lasted(one, position)
        if start is None or end is None or lasting is None:
            return HeldRelation.PARALLEL
        spans.append((start, end + lasting))
    (start, end), (read_start, read_end) = spans
    if end <= read_start:
        return HeldRelation.BEFORE
    return HeldRelation.AFTER if read_end <= start else HeldRelation.TOGETHER
