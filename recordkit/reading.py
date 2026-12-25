"""What was so when one position was recorded: worked out from the recording, stored nowhere.

It starts at the read that made the position and looks outward: at what was held around it, ran
together with it, and came before and after.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from itertools import chain

import strawberry

from recordkit.blocks import (
    BlockOrder,
    Hold,
    HoldRole,
    Loop,
    Placed,
    Read,
    ReconstructedBy,
    began,
    lasted,
    said,
)
from recordkit.claims import Claim, ClaimKind
from recordkit.parts import InstrumentElementKind
from recordkit.settings import PartSettings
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
    kind: InstrumentElementKind
    relation: HeldRelation
    gives_light: bool
    #: Less those a block inside it held differently for the whole read.
    settings: dict[str, Answer]
    role: HoldRole | None = None
    duration: Answer | None = None
    #: In seconds, from when it began to when the read did; from middle to middle where the
    #: instrument says middles.
    until_read: float | None = None

    @property
    def in_effect(self) -> bool:
        """Whether it was so during the read."""
        return self.relation in IN_EFFECT


@dataclass
class StatedPart:
    """One thing the machine stated, as it was for a read."""

    #: The hold or the read it stands on; None: the whole recording.
    block: int | None
    part: str | None
    kind: ClaimKind
    name: str | None
    of: str | None
    relation: HeldRelation
    answer: Answer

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
    #: What the machine said came of it, the closest to the read first.
    stated: list[StatedPart] = field(default_factory=list)
    #: In seconds from the recording's start: its first turn's beginning, its last one's end.
    start: float | None = None
    end: float | None = None
    duration: Answer | None = None
    #: Axes left open along which this read made only some positions.
    needs: tuple[str, ...] = ()
    #: Axes nobody says how it went through.
    unsaid: tuple[str, ...] = ()
    #: Axes whose values were calculated from this read and others.
    calculated: tuple[str, ...] = ()


def readouts(
    placed: list[Placed],
    position: Mapping[str, int],
    dataset: Extent,
    *,
    stated: Iterable[Claim] = (),
) -> list[Readout]:
    """Every read that made a position, and what was held for it.

    `stated` is what the machine said of the whole recording.
    """
    overall = [*_stated(None, stated, position, dataset, HeldRelation.AROUND)]
    around = {one.index: frozenset(outer.index for outer in one.up()) for one in placed}
    return [
        _readout(one, position, dataset, around, overall)
        for one in placed
        if isinstance(one.block, Read) and not one.described and _there(one, position)
    ]


def every_readout(
    placed: list[Placed], dataset: Extent, *, stated: Iterable[Claim] = ()
) -> Iterator[Readout]:
    """Every read, and what was held for it at all it made: the axes it runs over stay open.

    An answer that differs along one of those `needs` it.
    """
    stated = [*stated]
    around = {one.index: frozenset(outer.index for outer in one.up()) for one in placed}
    for one in placed:
        if not isinstance(one.block, Read) or one.described:
            continue
        covers = {axis: one.covers[axis] for axis in dataset}
        if not all(covers.values()):
            continue  # left out everywhere
        position = {
            axis: positions[0]
            for axis, positions in covers.items()
            if len(positions) == 1
        }
        overall = [*_stated(None, stated, position, dataset, HeldRelation.AROUND)]
        yield _readout(one, position, dataset, around, overall)


def _there(here: Placed, position: Mapping[str, int]) -> bool:
    covers = here.covers
    return all(
        index in covers[axis] for axis, index in position.items() if axis in covers
    )


def _readout(
    here: Placed,
    position: Mapping[str, int],
    dataset: Extent,
    around: Mapping[int, frozenset[int]],
    overall: list[StatedPart],
) -> Readout:
    block = here.block
    assert isinstance(block, Read)
    end = began(here, position, last=True)
    lasting = lasted(here, position)
    told = said(here)
    held, stated = _closest(chain(_held(here, position), overall), around)
    return Readout(
        read=here,
        part=block.part,
        held=held,
        stated=stated,
        start=began(here, position),
        end=None if end is None or lasting is None else end + lasting,
        duration=_answer(here, position),
        needs=tuple(
            axis
            for axis, positions in dataset.items()
            if axis not in position and here.covers[axis] != positions
        ),
        unsaid=tuple(
            axis
            for axis, positions in dataset.items()
            if len(positions) > 1 and axis not in told
        ),
        calculated=tuple(axis for axis in dataset if axis in here.calculated),
    )


def _answer(here: Placed, position: Mapping[str, int]) -> Answer | None:
    duration = getattr(here.block, "duration", None)
    return None if duration is None else duration.at(position, here.extent)


def _closest(
    held: Iterable[HeldPart | StatedPart], around: Mapping[int, frozenset[int]]
) -> tuple[list[HeldPart], list[StatedPart]]:
    """Of a setting held by blocks around the read, the innermost; and so of what was stated.

    What only ran beside the read overrules nothing: steps in turn all stay, and so does the
    level they stepped away from.
    """
    kept: list[HeldPart] = []
    stated: list[StatedPart] = []
    #: The blocks around one that held a setting throughout.
    over: dict[tuple[str, str], set[int]] = {}
    #: The same for what was stated, where the whole recording is around everything.
    said_: dict[tuple[str | None, ...], set[int | None]] = {}
    for one in held:
        if isinstance(one, StatedPart):
            about = (one.part, one.kind.value, one.name, one.of)
            if one.in_effect and one.block in said_.get(about, ()):
                continue
            if one.relation is HeldRelation.AROUND and one.block is not None:
                said_.setdefault(about, {None}).update(around[one.block])
            stated.append(one)
            continue
        if one.in_effect:
            had = len(one.settings)
            one.settings = {
                name: answer
                for name, answer in one.settings.items()
                if one.block not in over.get((one.part, name), ())
            }
            if one.relation is HeldRelation.AROUND:
                for name in one.settings:
                    over.setdefault((one.part, name), set()).update(around[one.block])
            if had and not one.settings:
                continue
        kept.append(one)
    return kept, stated


def _held(read: Placed, position: Mapping[str, int]) -> Iterator[HeldPart | StatedPart]:
    """What was held for a read, the closest to it first."""
    block = read.block
    assert isinstance(block, Read)
    yield from _parts(read, block, position, HeldRelation.AROUND)
    inner, looped = read, False
    for outer in read.up():
        for sibling in outer.inside:
            if sibling is not inner:
                yield from _beside(sibling, inner, outer, position, read, looped)
        if isinstance(outer.block, Hold):
            since = _until(None, read, outer, position, position)
            yield from _parts(outer, outer.block, position, HeldRelation.AROUND, since)
        inner, looped = outer, looped or isinstance(outer.block, Loop)


def _stated(
    block: int | None,
    claims: Iterable[Claim],
    position: Mapping[str, int],
    extent: Extent,
    relation: HeldRelation,
) -> Iterator[StatedPart]:
    for claim in claims:
        yield StatedPart(
            block=block,
            part=claim.part,
            kind=claim.kind,
            name=claim.name,
            of=claim.of,
            relation=relation,
            answer=claim.value.at(position, extent),
        )


def _parts(
    here: Placed,
    block: Hold | Read,
    position: Mapping[str, int],
    relation: HeldRelation,
    until_read: float | None = None,
) -> Iterator[HeldPart | StatedPart]:
    yield from _stated(here.index, block.stated, position, here.extent, relation)
    settings: list[PartSettings] = [*block.settings]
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
            until_read=until_read,
        )


def _until(
    hold: Placed | None,
    read: Placed,
    outer: Placed,
    there: Mapping[str, int],
    position: Mapping[str, int],
) -> float | None:
    """How long after a hold began the read did, the first time; both are in `outer`.

    None for `hold` is `outer` itself. Of the reads something was calculated from, the one of
    the middle of the frequencies: that of a spin echo, whatever else was read, is what the
    contrast is of.
    """
    middle = _middle(read, outer, position)
    if middle is None:
        return None
    reading = _moment(read, middle, outer)
    if reading is None:
        return None
    if hold is None:
        return reading
    if hold.centred and hold.block.at is None:
        # Times are counted from the excitation; that another pulse comes first says no time.
        if getattr(hold.block, "role", None) is not HoldRole.EXCITATION:
            return None
    held = _moment(hold, there, outer)
    return None if held is None else reading - held


def _moment(here: Placed, position: Mapping[str, int], since: Placed) -> float | None:
    start = began(here, position, since=since)
    if start is None or not here.centred:
        return start
    return start + (lasted(here, position) or 0) / 2


def _middle(
    read: Placed, outer: Placed, position: Mapping[str, int]
) -> Mapping[str, int] | None:
    """A position, with the turn that read the middle of the frequencies along the raw axes.

    None when it went through frequencies since then and nobody said which was the middle.
    """
    middle = dict(position)
    for one in read.up():
        if one is outer:
            break
        for kept in one.block.over if isinstance(one.block, Loop) else ():
            raw = read.raw.get(kept.axis)
            if raw is None or raw.name in position:
                continue
            if raw.center_index is not None:
                middle[raw.name] = raw.center_index
            elif raw.by in (None, ReconstructedBy.FOURIER) and raw.size != 1:
                return None
    return middle


def _beside(
    sibling: Placed,
    inner: Placed,
    outer: Placed,
    position: Mapping[str, int],
    read: Placed,
    looped: bool,
) -> Iterator[HeldPart | StatedPart]:
    """What was held in a block next to the one the read is in."""
    how = getattr(outer.block, "how", BlockOrder.UNKNOWN)
    # What a routine tried or found was not what was held: its steps are left out.
    everything = list(sibling.walk())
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
            relation = _by_time(here, read, outer, position)
        else:
            relation = HeldRelation.TOGETHER
        since = None
        if not _hidden_between(here, outer):
            since = _until(here, read, outer, there, position)
        yield from _parts(here, block, there, relation, since)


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
) -> HeldRelation:
    """How two stand that run side by side, one of them repeating: by their times."""
    if _hidden_between(hold, outer):
        return HeldRelation.PARALLEL
    spans = []
    for one in (hold, read):
        start = began(one, position, since=outer)
        end = began(one, position, last=True, since=outer)
        lasting = lasted(one, position)
        if start is None or end is None or lasting is None:
            return HeldRelation.PARALLEL
        spans.append((start, end + lasting))
    (start, end), (read_start, read_end) = spans
    if end <= read_start:
        return HeldRelation.BEFORE
    return HeldRelation.AFTER if read_end <= start else HeldRelation.TOGETHER
