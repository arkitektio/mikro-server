"""The recording: a tree of what was held, repeated and read.

Four blocks make it. A loop repeats what is in it, over axes or a number of times. A hold keeps
settings while everything in it runs, or for a time. A read is a detector making data. Both say in
`stated` what the machine says came of their settings, which is never a setting. A block only
groups. What nobody mentions is not known: it is never taken to have been off.

A fifth is around reads the dataset's values were calculated from: a reconstruction. What was
read has axes of its own -- the lines of an MR scan, the stripes of a SIM -- which are only known
inside it, and it says which axes of the dataset came of them. So an axis of the dataset is made
in one of three ways: a loop runs over it, a read makes it, or it was calculated.

A sixth is a routine: something that worked by itself, such as an autofocus. As a hold does, it
lasted while everything in it ran, like a focus lock; with nothing in it, it ran once. What it did
is a description, and so are its steps. Nothing is ever worked out from them.

A recording says what happened; it is no program that says what to do. So every value in it is
written out, it has no variables and no conditions, and it is looked up and never run. What would
have to be run to be understood is a plan, and belongs to whatever made the recording.
"""

import math
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from enum import Enum
from itertools import combinations, product
from typing import Annotated, Literal

import strawberry
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)

from optikit.path import said as as_sent
from recordkit.claims import Claim, check_claims
from recordkit.settings import PartSettings, Settings, SettingsKind, check
from recordkit.values import (
    AxisValue,
    Bounds,
    Extent,
    LookupValue,
    Selected,
    Takes,
    along,
    assumes,
    each_axis_once,
    endless,
    lookups,
    meet,
)

#: More than this was written out by a program: it is a loop, with values that follow it.
MAX_BLOCKS = 500

#: Counted in seconds, and not in whole picoseconds: a pulse can be shorter.
TIME = Takes(like="1 s")


@strawberry.enum(
    description="A kind of block. LOOP: Repeats what is in it, over axes or a number of times. HOLD: Settings that were kept while everything in it ran, or for a time. READ: A detector making data. BLOCK: Only groups what is in it. RECONSTRUCTION: Around the reads that axes of the dataset were calculated from: the lines of an MR scan, the angles of a CT, the stripes of a SIM. ROUTINE: Something that worked by itself: with nothing in it, it ran once, as an autofocus does; else it kept running while everything in it ran, as a focus lock does. What it did is a description, and nothing is worked out from it"
)
class BlockKind(str, Enum):
    LOOP = "LOOP"
    HOLD = "HOLD"
    READ = "READ"
    BLOCK = "BLOCK"
    RECONSTRUCTION = "RECONSTRUCTION"
    ROUTINE = "ROUTINE"


@strawberry.enum(
    description="What something was held for, as light has a role. A light source's. EXCITATION: Makes the sample emit; an MR scanner's, tips the magnetization into view. DEPLETION: Switches emission off again around the spot, as in STED. ACTIVATION: Switches fluorophores on to be excited: PALM, RESOLFT. MANIPULATION: Changes the sample instead of imaging it: bleaching, uncaging, optogenetics, ablation. ILLUMINATION: Is imaged itself. REFERENCE: Interferes with the light from the sample. FOCUS: Finds or holds the focus. An MR scanner's coil or gradients. REFOCUSING: Brings the spins back together for a spin echo. INVERSION, SATURATION_RECOVERY, T2_PREPARATION: Prepares the contrast before the excitation. FAT_SUPPRESSION, WATER_SUPPRESSION, SPATIAL_SATURATION: Takes a signal away. MAGNETIZATION_TRANSFER, TAGGING, LABELLING: Marks tissue, or blood. BLOOD_SUPPRESSION: Takes the signal of flowing blood away. DIFFUSION: Weights the signal by how far water moved. FLOW_ENCODING: Makes the phase tell how fast something moved. SPOILING: Destroys what magnetization was left over"
)
class HoldRole(str, Enum):
    EXCITATION = "EXCITATION"
    DEPLETION = "DEPLETION"
    ACTIVATION = "ACTIVATION"
    MANIPULATION = "MANIPULATION"
    ILLUMINATION = "ILLUMINATION"
    REFERENCE = "REFERENCE"
    FOCUS = "FOCUS"
    # An MR scanner's. The preparations are named as `mrkit` names them.
    REFOCUSING = "REFOCUSING"
    INVERSION = "INVERSION"
    SATURATION_RECOVERY = "SATURATION_RECOVERY"
    T2_PREPARATION = "T2_PREPARATION"
    FAT_SUPPRESSION = "FAT_SUPPRESSION"
    WATER_SUPPRESSION = "WATER_SUPPRESSION"
    MAGNETIZATION_TRANSFER = "MAGNETIZATION_TRANSFER"
    SPATIAL_SATURATION = "SPATIAL_SATURATION"
    TAGGING = "TAGGING"
    LABELLING = "LABELLING"
    BLOOD_SUPPRESSION = "BLOOD_SUPPRESSION"
    DIFFUSION = "DIFFUSION"
    FLOW_ENCODING = "FLOW_ENCODING"
    SPOILING = "SPOILING"


@strawberry.enum(
    description="How the blocks in a block ran. IN_TURN: One after the other, as listed. TOGETHER: At the same time. UNKNOWN: Nobody said"
)
class BlockOrder(str, Enum):
    IN_TURN = "IN_TURN"
    TOGETHER = "TOGETHER"
    UNKNOWN = "UNKNOWN"


@strawberry.enum(
    description="How several reads became one value. SUM: Added up. MEAN: Averaged. MAX: The largest was kept. ROOT_SUM_OF_SQUARES: The root of their squares added up, as for the coils of an MR scanner. ADAPTIVE: Added up, each weighted by how well it heard that place. Where no value is of one read at all, a RECONSTRUCTION is around them"
)
class Combination(str, Enum):
    SUM = "SUM"
    MEAN = "MEAN"
    MAX = "MAX"
    ROOT_SUM_OF_SQUARES = "ROOT_SUM_OF_SQUARES"
    ADAPTIVE = "ADAPTIVE"


@strawberry.enum(
    description="How axes of a dataset were calculated from what was read. FOURIER: From frequencies: the lines of an MR scan, the stripes of a SIM, the spectrum of an OCT. PROJECTION: From views through the sample: a CT, a tilt series, a rotating sample. DIFFERENCE: By subtracting reads: flow, or a label. UNMIXING: By telling apart what each read had of several things: fluorophores, or water and fat. REASSIGNMENT: By moving what each detector element saw to where it came from, as in an Airyscan. LOCALIZATION: From the positions of single emitters"
)
class ReconstructedBy(str, Enum):
    FOURIER = "FOURIER"
    PROJECTION = "PROJECTION"
    DIFFERENCE = "DIFFERENCE"
    UNMIXING = "UNMIXING"
    REASSIGNMENT = "REASSIGNMENT"
    LOCALIZATION = "LOCALIZATION"


class _Block(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Only at these positions: every fifth frame.
    where: list[Selected] = Field(default_factory=list)
    #: Counted from the start of what is around it; at the outside, from the recording's.
    at: AxisValue | None = None

    @model_validator(mode="after")
    def _where_names_each_axis_once(self) -> "_Block":
        each_axis_once(self.where, "`where`")
        return self


class _Around(_Block):
    """A block with others in it."""

    how: BlockOrder = BlockOrder.UNKNOWN
    do: list["Block"] = Field(default_factory=list)


class _Combining(_Around):
    """One whose reads can have become one value."""

    #: How the reads in it that made the same data became one value.
    combined: Combination | None = None


class Loop(_Combining):
    """Repeats what is in it. A loop over no axis can have a name for values to follow."""

    kind: Literal[BlockKind.LOOP] = BlockKind.LOOP
    over: list[Selected] = Field(default_factory=list)  # the slowest first
    name: str | None = Field(None, min_length=1)
    times: int | None = Field(None, ge=1)
    every: AxisValue | None = None
    starts: AxisValue | None = None
    ordered: bool = True
    #: The part each turn waited for: a camera's trigger, a heartbeat's.
    triggered_by: str | None = Field(None, min_length=1)

    @model_validator(mode="after")
    def _one_way_to_say_it(self) -> "Loop":
        hidden = self.name is not None or self.times is not None
        if bool(self.over) == hidden:
            raise ValueError(
                "A LOOP runs `over` axes, or else has a `name` or a number of `times`."
            )
        each_axis_once(self.over, "`over`")
        if not self.do:
            raise ValueError("A LOOP says what it repeats in `do`.")
        if self.combined is not None and self.over:
            raise ValueError(
                "A LOOP over axes keeps its turns apart: `combined` is for one the data does not show, or for the blocks in it."
            )
        if self.every is not None and self.starts is not None:
            raise ValueError("A LOOP has `every` or `starts`, not both.")
        if self.every is not None and not self.ordered:
            raise ValueError(
                "A LOOP that is not `ordered` cannot say `every`: list its `starts`."
            )
        return self


class Hold(_Combining):
    """Settings that were kept: while everything in it ran, or for a time, known or not."""

    kind: Literal[BlockKind.HOLD] = BlockKind.HOLD
    settings: list[Settings] = Field(min_length=1)
    #: What the machine says that came to: a flip angle, a magnification.
    stated: list[Claim] = Field(default_factory=list)
    duration: AxisValue | None = None
    role: HoldRole | None = None  # what it was for

    @model_validator(mode="after")
    def _names_a_part_once(self) -> "Hold":
        parts = [settings.part for settings in self.settings]
        if len(set(parts)) != len(parts):
            raise ValueError(
                f"A HOLD names a part once, not {parts}: put its settings in one."
            )
        return self

    def parts(self) -> str:
        """What it holds, for a message."""
        return ", ".join(repr(settings.part) for settings in self.settings)


class Read(_Block):
    """A detector making data."""

    kind: Literal[BlockKind.READ] = BlockKind.READ
    part: str | None = Field(None, min_length=1)  # None: nobody said which
    #: The axes one readout makes at once: a camera's y and x.
    gives: list[str] = Field(default_factory=list)
    #: Which positions it made: its channel.
    into: list[Selected] = Field(default_factory=list)
    settings: list[Settings] = Field(default_factory=list, max_length=1)
    stated: list[Claim] = Field(default_factory=list)
    duration: AxisValue | None = None
    #: Counted from the recording's start, whatever is around it.
    measured_at: AxisValue | None = None

    @model_validator(mode="after")
    def _its_own(self) -> "Read":
        if any(settings.part != self.part for settings in self.settings):
            raise ValueError(
                f"The `settings` of a READ are those of its own part, {self.part!r}: a HOLD around it says how others were set."
            )
        each_axis_once(self.into, "`into`")
        named = [*self.gives, *(kept.axis for kept in self.into)]
        if len(set(named)) != len(named):
            raise ValueError(
                f"A READ names an axis once, in `gives` or in `into`, not {named}."
            )
        return self


class Group(_Combining):
    """Several blocks as one."""

    kind: Literal[BlockKind.BLOCK] = BlockKind.BLOCK

    @model_validator(mode="after")
    def _not_empty(self) -> "Group":
        if not self.do:
            raise ValueError("A BLOCK has something in it, in `do`.")
        return self


class RawAxis(BaseModel):
    """An axis of what was read, of which the dataset only has what was calculated from it."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    #: How many were really read; None: nobody said.
    size: int | None = Field(None, ge=1)
    #: The axes of the dataset that came of it.
    becomes: list[str] = Field(min_length=1)
    by: ReconstructedBy | None = None
    #: The turn that read the middle of the frequencies: what decides the contrast.
    center_index: int | None = Field(None, ge=0)
    reversed: bool | None = None
    oversampling: float | None = Field(None, ge=1)
    acceleration: float | None = Field(None, ge=1)
    reference_lines: int | None = Field(None, ge=1)
    fraction: float | None = Field(None, gt=0, le=1)

    @model_validator(mode="after")
    def _makes_sense(self) -> "RawAxis":
        if len(set(self.becomes)) != len(self.becomes):
            raise ValueError(
                f"The raw axis {self.name!r} names an axis once in `becomes`, not {self.becomes}."
            )
        if self.center_index is None:
            return self
        if self.by not in (None, ReconstructedBy.FOURIER):
            raise ValueError(
                f"The raw axis {self.name!r} has a `centerIndex`, but only frequencies have a middle, and it was read for {self.by.value}."
            )
        if self.size is not None and self.center_index >= self.size:
            raise ValueError(
                f"The raw axis {self.name!r} has {self.size} positions, so its `centerIndex` is not {self.center_index}."
            )
        return self


class Reconstruction(_Around):
    """Around the reads that axes of the dataset were calculated from.

    Only of what was done before the data was there. What was calculated from the dataset
    later is a dataset of its own.
    """

    kind: Literal[BlockKind.RECONSTRUCTION] = BlockKind.RECONSTRUCTION
    axes: list[RawAxis] = Field(min_length=1)
    method: str | None = Field(None, min_length=1)
    kernel: str | None = Field(None, min_length=1)
    corrections: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _names_an_axis_once(self) -> "Reconstruction":
        names = [axis.name for axis in self.axes]
        if len(set(names)) != len(names):
            raise ValueError(f"A RECONSTRUCTION names a raw axis once, not {names}.")
        return self

    def made(self) -> frozenset[str]:
        """The axes of the dataset it calculated."""
        return frozenset(axis for raw in self.axes for axis in raw.becomes)


class Routine(_Around):
    """Something that worked by itself: an autofocus, a shim, a seal test, a focus lock.

    It ran once, or while everything in it ran. What it `found` is not what was set
    afterwards, which only a hold says.
    """

    kind: Literal[BlockKind.ROUTINE] = BlockKind.ROUTINE
    name: str = Field(min_length=1)
    #: Everything that took part. What no part did is no part of a recording.
    parts: list[str] = Field(min_length=1)
    description: str | None = Field(None, min_length=1)
    found: list[Settings] = Field(default_factory=list)
    duration: AxisValue | None = None
    #: How it worked, where that is known. What they read is not in the dataset.
    steps: list["Block"] = Field(default_factory=list)

    @model_validator(mode="after")
    def _names_a_part_once(self) -> "Routine":
        found = [settings.part for settings in self.found]
        for parts, field_ in ((self.parts, "parts"), (found, "found")):
            if len(set(parts)) != len(parts):
                raise ValueError(
                    f"A ROUTINE names a part once in `{field_}`, not {parts}."
                )
        return self


AnyBlock = Loop | Hold | Read | Group | Reconstruction | Routine
Block = Annotated[AnyBlock, Field(discriminator="kind")]
for _model in (Loop, Hold, Group, Reconstruction, Routine):
    _model.model_rebuild()

#: As sent: a flat GraphQL input, read into the strict members.
BlockSent = Annotated[Block, BeforeValidator(as_sent)]
_BLOCK: TypeAdapter[AnyBlock] = TypeAdapter(Block)


def stored_block(root: object) -> AnyBlock:
    """A recording as it was stored."""
    return _BLOCK.validate_python(root)


BLOCK_MEMBERS: dict[BlockKind, type[AnyBlock]] = {
    BlockKind.LOOP: Loop,
    BlockKind.HOLD: Hold,
    BlockKind.READ: Read,
    BlockKind.BLOCK: Group,
    BlockKind.RECONSTRUCTION: Reconstruction,
    BlockKind.ROUTINE: Routine,
}


@dataclass(eq=False)
class Placed:
    """A block where it stands in the recording."""

    index: int
    block: AnyBlock
    parent: "Placed | None"
    #: What is around it runs over these positions, less those its `where` leaves out.
    around: Extent
    #: What its own values and those in it run over: a loop adds its own.
    extent: Extent
    #: The axes, and named loops, repeated around it or by it.
    looped: frozenset[str] = frozenset()
    #: The axes a reconstruction around it read, by name. One nobody gave a size has no extent.
    raw: Mapping[str, RawAxis] = field(default_factory=dict)
    #: The axes of the dataset it calculated, and the positions of them it made. No extent has them.
    calculated: Extent = field(default_factory=dict)
    #: What ran in it: its `do`.
    inside: list["Placed"] = field(default_factory=list)
    #: A routine's, which are told apart from what ran in it.
    steps: list["Placed"] = field(default_factory=list)
    #: Whether it is only told of: a step of a routine, or in one.
    described: bool = False

    def walk(self) -> Iterator["Placed"]:
        """Itself and what ran in it, as listed. The steps of a routine did not: they are how it worked."""
        yield self
        for one in self.inside:
            yield from one.walk()

    def told(self) -> Iterator["Placed"]:
        """Itself, what ran in it, and how that worked."""
        yield self
        for one in (*self.steps, *self.inside):
            yield from one.told()

    def up(self) -> Iterator["Placed"]:
        """What is around it, the nearest first."""
        one = self.parent
        while one is not None:
            yield one
            one = one.parent

    @property
    def covers(self) -> Extent:
        """The positions it is about, calculated ones included."""
        return {**self.extent, **self.calculated}

    def called(self) -> str:
        """Which one it is, for a message."""
        block = self.block
        if isinstance(block, Hold):
            what = f"HOLD of {block.parts()}"
        elif isinstance(block, Read):
            what = f"READ of {block.part!r}" if block.part else "READ"
        elif isinstance(block, Loop):
            over = [kept.axis for kept in block.over] or [block.name or "no axis"]
            what = f"LOOP over {', '.join(over)}"
        elif isinstance(block, Routine):
            what = f"ROUTINE {block.name!r}"
        elif isinstance(block, Reconstruction):
            what = f"RECONSTRUCTION of {', '.join(sorted(block.made()))}"
        else:
            what = "BLOCK"
        return f"the {what} (block {self.index})"


def place(root: AnyBlock, extent: Extent) -> list[Placed]:
    """Every block of a recording, as listed, with the positions it runs over."""
    placed: list[Placed] = []
    _place(root, None, extent, placed)
    return placed


def _place(
    block: AnyBlock,
    parent: Placed | None,
    dataset: Extent,
    placed: list[Placed],
    *,
    step: bool = False,
) -> Placed:
    outer = parent.extent if parent else dataset
    here = Placed(
        index=len(placed),
        block=block,
        parent=parent,
        around=outer,
        extent=outer,
        looped=parent.looped if parent else frozenset(),
        raw=parent.raw if parent else {},
        calculated=parent.calculated if parent else {},
        described=step or (parent is not None and parent.described),
    )
    placed.append(here)
    if len(placed) > MAX_BLOCKS:
        raise ValueError(
            f"A recording has up to {MAX_BLOCKS} blocks. Say what repeats as a LOOP, with values that follow its axes."
        )
    try:
        _not_calculated(here, block)
        here.around = here.extent = _narrowed(outer, block.where)
        if isinstance(block, Loop):
            _loop(here, block, dataset)
        elif isinstance(block, Read):
            _read(here, block, dataset)
        elif isinstance(block, Reconstruction):
            _reconstruction(here, block, dataset)
    except ValueError as error:
        raise ValueError(f"In the recording, {here.called()} {error}.") from error
    if isinstance(block, Routine):
        here.steps = [
            _place(one, here, dataset, placed, step=True) for one in block.steps
        ]
    if not isinstance(block, Read):
        here.inside = [_place(one, here, dataset, placed) for one in block.do]
    return here


def _narrowed(extent: Extent, kept: list[Selected]) -> Extent:
    return {**extent, **{one.axis: one.of(along(one.axis, extent)) for one in kept}}


#: The fields of a block whose values can follow axes.
_TIMES = ("at", "duration", "every", "starts", "measured_at")


def _counted_along(block: AnyBlock) -> list[str]:
    """The axes a block names positions of: in what it keeps, runs over, and what its values follow."""
    named = [one.axis for one in block.where]
    named += [one.axis for one in (getattr(block, "over", None) or [])]
    named += [one.axis for one in (getattr(block, "into", None) or [])]
    held = [*(getattr(block, "settings", None) or []), *(getattr(block, "found", []))]
    values = [getattr(block, name, None) for name in _TIMES]
    values += [value for settings in held for value in settings.values().values()]
    values += [claim.value for claim in getattr(block, "stated", [])]
    for value in values:
        named += [] if value is None else value.follows()
    return named


def _not_calculated(here: Placed, block: AnyBlock) -> None:
    """Refuse a block about an axis that was calculated from what is read in it."""
    if not here.calculated:
        return
    named = [*_counted_along(block), *(getattr(block, "gives", None) or [])]
    wrong = [axis for axis in named if axis in here.calculated]
    if wrong:
        raise ValueError(
            f"names {wrong[0]!r}, which was calculated from what was read there: inside the RECONSTRUCTION, name what was read, {sorted(here.raw)}"
        )


def check_measured(placed: Iterable[Placed], measured: Collection[str]) -> None:
    """Refuse a block that counts through an axis whose values are measured, as the time of an event is."""
    for here in placed:
        for axis in _counted_along(here.block):
            if axis in measured:
                raise ValueError(
                    f"In the recording, {here.called()} counts through {axis!r}, but its values are measured and no positions: the READ that measured them `gives` it."
                )


def _reconstruction(here: Placed, block: Reconstruction, dataset: Extent) -> None:
    taken = {*dataset, *here.around, *here.looped, *here.raw}
    for raw in block.axes:
        if raw.name in taken:
            raise ValueError(
                f"has a raw axis {raw.name!r}, but that is already the name of an axis or a loop: give what was read a name of its own"
            )
        for axis in raw.becomes:
            if axis not in dataset:
                raise ValueError(
                    f"calculates {axis!r}, but the dataset has {sorted(dataset)}"
                )
            if axis in here.calculated:
                raise ValueError(
                    f"calculates {axis!r}, but a RECONSTRUCTION around it already does"
                )
            if axis in here.looped:
                raise ValueError(
                    f"calculates {axis!r}, but a loop around it already runs over it"
                )
    here.raw = {**here.raw, **{raw.name: raw for raw in block.axes}}
    made = block.made()
    here.calculated = {
        **here.calculated,
        **{axis: here.around[axis] for axis in dataset if axis in made},
    }
    here.extent = {
        **{axis: kept for axis, kept in here.around.items() if axis not in made},
        **{raw.name: range(raw.size) for raw in block.axes if raw.size is not None},
    }


def _of_unknown_size(here: Placed, kept: list[Selected]) -> list[Selected]:
    """Those that have an extent, less the raw axes nobody gave a size."""
    sized = []
    for one in kept:
        if one.axis in here.raw and one.axis not in here.around:
            if (one.start, one.stop, one.step) != (None, None, None):
                raise ValueError(
                    f"names positions of {one.axis!r}, but nobody said how many there are: give the raw axis a `size`"
                )
            continue
        sized.append(one)
    return sized


def _loop(here: Placed, loop: Loop, dataset: Extent) -> None:
    again = here.looped.intersection(one.axis for one in loop.over)
    if again:
        raise ValueError(
            f"repeats {min(again)!r}, which a loop around it already does: to keep some of its positions, say `where`"
        )
    axes = [one.axis for one in loop.over]
    unknown = [axis for axis in axes if axis not in dataset and axis not in here.raw]
    if unknown:
        raise ValueError(f"runs over {unknown[0]!r}, but {_there_are(here, dataset)}")
    here.extent = _narrowed(here.around, _of_unknown_size(here, loop.over))
    if loop.name is not None:
        if loop.name in here.around or loop.name in here.raw or loop.name in dataset:
            raise ValueError("has the name of an axis or a loop around it")
        axes = [loop.name]
        if loop.times is not None:
            here.extent = {**here.around, loop.name: range(loop.times)}
    here.looped = here.looped.union(axes)


def _there_are(here: Placed, dataset: Extent) -> str:
    """Which axes there are, for a message."""
    if not here.raw:
        return f"the dataset has {sorted(dataset)}"
    left = [axis for axis in dataset if axis not in here.calculated]
    return f"here there are {sorted({*left, *here.raw})}"


def _read(here: Placed, read: Read, dataset: Extent) -> None:
    for axis in [*read.gives, *(one.axis for one in read.into)]:
        if axis not in dataset and axis not in here.raw:
            raise ValueError(f"makes {axis!r}, but {_there_are(here, dataset)}")
        if axis in here.looped:
            raise ValueError(
                f"makes {axis!r}, but a loop around it already runs over it"
            )
    here.extent = _narrowed(here.around, _of_unknown_size(here, read.into))


def said(read: Placed) -> frozenset[str]:
    """The axes a read is told to have made, one way or another."""
    block = read.block
    assert isinstance(block, Read)
    return read.looped.union(
        block.gives, (one.axis for one in block.into), read.calculated
    )


# ---- Checking ----


def check_blocks(
    placed: list[Placed],
    dataset: Extent,
    kinds: Mapping[str, str],
    choices: Mapping[str, Mapping[str, frozenset[str]]],
    seeing: frozenset[str],
    refuse: Callable[[Hold], str | None] = lambda _: None,
    stated: Iterable[Claim] = (),
) -> Iterator[tuple[LookupValue, Extent]]:
    """Hold a recording against the parts and axes there are; the lookups in it.

    `kinds` is what each part is, `choices` what its settings may name, `seeing` the parts that
    can make data. `refuse` says why its instrument cannot have done a hold. `stated` is what the
    machine said of the whole recording.
    """
    for here in placed:
        try:
            yield from _check_one(here, kinds, choices, seeing)
            why = refuse(here.block) if isinstance(here.block, Hold) else None
            if why is not None:
                raise ValueError(why)
        except ValueError as error:
            raise ValueError(f"In the recording, {here.called()}: {error}") from error
        if isinstance(here.block, _Around) and here.block.how is BlockOrder.TOGETHER:
            _held_once(here)
        if isinstance(here.block, Routine):
            _all_took_part(here, here.block, kinds)
        _assumes_nothing_known(here, stated)
    _made_once(placed, dataset)


def _said(
    settings: Iterable[PartSettings], stated: Iterable[Claim]
) -> Iterator[tuple[tuple[str | None, str], AxisValue]]:
    """Each thing said of a part, and its value."""
    for one in settings:
        for name, value in one.values().items():
            yield (one.part, name), value
    for claim in stated:
        yield (claim.part, claim.about()), claim.value


def _assumes_nothing_known(here: Placed, stated: Iterable[Claim]) -> None:
    """Refuse an assumption where something around it knows better: the nearest to a read wins."""
    if not isinstance(here.block, Hold | Read):
        return
    guessed = {
        about
        for about, value in _said(here.block.settings, here.block.stated)
        if assumes(value)
    }
    if not guessed:
        return
    around = [
        (outer.called(), _said(outer.block.settings, outer.block.stated))
        for outer in here.up()
        if isinstance(outer.block, Hold)
    ]
    for called, known in [
        *around,
        ("what is `stated` of all of it", _said((), stated)),
    ]:
        for (part, name), value in known:
            if (part, name) in guessed and not assumes(value):
                of = f" of {part!r}" if part else ""
                raise ValueError(
                    f"In the recording, {here.called()} only assumes `{name}`{of}, which {called} says: leave the assumption out."
                )


def _check_one(
    here: Placed,
    kinds: Mapping[str, str],
    choices: Mapping[str, Mapping[str, frozenset[str]]],
    seeing: frozenset[str],
) -> Iterator[tuple[LookupValue, Extent]]:
    block = here.block
    for name in _TIMES:
        value = getattr(block, name, None)
        if value is None:
            continue
        # A loop begins once, however often it repeats.
        extent = here.around if name == "at" else here.extent
        try:
            bounds = value.check(TIME, extent)
        except ValueError as error:
            raise ValueError(f"`{name}` {error}.") from error
        _possible(name, bounds)
        yield from lookups(value, extent)
    if isinstance(block, Read) and block.part is not None and block.part not in seeing:
        raise ValueError(
            f"{block.part!r} does not make data; what does is {sorted(seeing)}."
        )
    if isinstance(block, Loop) and block.triggered_by is not None:
        if block.triggered_by not in kinds:
            raise ValueError(
                f"it is triggered by {block.triggered_by!r}, which is not one of the parts: the dataset was recorded with {sorted(kinds)}."
            )
    read = any(isinstance(one.block, Read) for one in here.walk())
    if getattr(block, "combined", None) is not None and not read:
        raise ValueError("it is `combined`, but nothing in it was read.")
    if isinstance(block, Reconstruction) and not read:
        raise ValueError(
            "nothing in it was read: a RECONSTRUCTION is around the reads it was calculated from."
        )
    held: list[PartSettings] = []
    if isinstance(block, Hold | Read):
        held = [*block.settings]
    elif isinstance(block, Routine):
        held = [*block.found]
    for settings in held:
        part, kind = settings.part, SettingsKind(settings.about).value
        if kinds.get(part) != kind:
            has = f"is a {kinds[part]}" if part in kinds else "is not one of them"
            raise ValueError(
                f"it has settings of the {kind} {part!r}, which {has}: the dataset was recorded with {sorted(kinds)}."
            )
        for checked in check(settings, here.extent, choices.get(part)).values():
            yield from checked.lookups
    if isinstance(block, Hold | Read):
        # Of another part it would be told where that is not found.
        own = {settings.part: kinds[settings.part] for settings in block.settings}
        if isinstance(block, Read) and block.part is not None:
            own[block.part] = kinds[block.part]
        yield from check_claims(block.stated, own, here.extent)


def _all_took_part(here: Placed, routine: Routine, kinds: Mapping[str, str]) -> None:
    """Refuse a routine that names no part there is, or whose steps name one it does not."""
    unknown = [part for part in routine.parts if part not in kinds]
    if unknown:
        raise ValueError(
            f"In the recording, {here.called()} was done by {unknown[0]!r}, which is not one of the parts: the dataset was recorded with {sorted(kinds)}."
        )
    named = [settings.part for settings in routine.found]
    # What ran in it is no part of it: a focus lock does nothing to the laser.
    for one in (one for step in here.steps for one in step.told()):
        if isinstance(one.block, Hold | Read):
            named += [settings.part for settings in one.block.settings]
        if isinstance(one.block, Read) and one.block.part is not None:
            named.append(one.block.part)
        if isinstance(one.block, Routine):
            named += one.block.parts
    missing = [part for part in named if part not in routine.parts]
    if missing:
        raise ValueError(
            f"In the recording, {here.called()} says something of {missing[0]!r}, but its `parts` are {routine.parts}: they name everything that took part."
        )


def _possible(name: str, bounds: Bounds) -> None:
    low = bounds[0] if bounds else None
    if low is None or name in ("at", "starts", "measured_at"):
        return
    if low < 0 or (low == 0 and name == "every"):
        raise ValueError(f"`{name}` is a time that passed, not {low:g} s.")


def _held_once(together: Placed) -> None:
    """Refuse two things run together that hold, or state, one thing of a part at the same moment."""
    held: dict[tuple[str, str], list[tuple[int, Placed]]] = {}
    for track, child in enumerate(together.inside):
        for one in child.walk():
            if isinstance(one.block, Hold):
                for settings in one.block.settings:
                    for name in settings.values():
                        held.setdefault((settings.part, name), []).append((track, one))
                for claim in one.block.stated:
                    if claim.part is not None:
                        about = (claim.part, claim.about())
                        held.setdefault(about, []).append((track, one))
    for (part, name), holds in held.items():
        for (track, one), (other_track, other) in combinations(holds, 2):
            if track != other_track and not _apart(one, other, together):
                raise ValueError(
                    f"In the recording, {one.called()} and {other.called()} run together and both hold `{name}` of {part!r}: say when each was, with `at` and `duration`, or put one around the other."
                )


def _apart(one: Placed, other: Placed, together: Placed) -> bool:
    """Whether two holds were never at the same moment: at other positions, or other times."""
    if any(
        not meet(one.covers[axis], other.covers[axis])
        for axis in one.covers.keys() & other.covers.keys()
    ):
        return True
    spans = [_span(hold, together) for hold in (one, other)]
    if None in spans:
        return False
    (first, first_end), (second, second_end) = sorted(s for s in spans if s)
    return first_end <= second


def _span(hold: Placed, together: Placed) -> tuple[float, float] | None:
    """From when to when, when it is the same every time."""
    block = hold.block
    if hold.parent is not together or not isinstance(block, Hold):
        return None
    at = block.at.check(TIME, hold.around) if block.at else (0.0, 0.0)
    lasting = block.duration.check(TIME, hold.extent) if block.duration else None
    if not at or not lasting or at[0] != at[1]:
        return None
    return at[0], at[0] + lasting[1]


def _made_once(placed: list[Placed], dataset: Extent) -> None:
    """Refuse two detectors that made the same data, unless it is said how that was combined."""
    several = {axis for axis, positions in dataset.items() if len(positions) > 1}
    reads = [
        (one, one.block)
        for one in placed
        if isinstance(one.block, Read)
        and one.block.part
        and several <= said(one)
        and not one.described
    ]
    for (one, read), (other, other_read) in combinations(reads, 2):
        if read.part == other_read.part or _combined(one, other):
            continue
        if all(meet(one.covers[axis], other.covers[axis]) for axis in dataset):
            raise ValueError(
                f"In the recording, {one.called()} and {other.called()} made the same data: say which part each made with `into`, or on a block around both how they were `combined`."
            )


def _combined(one: Placed, other: Placed) -> bool:
    """Whether something around both says how what they read became one value."""
    around = {id(here) for here in one.up()}
    return any(
        id(here) in around
        and (
            isinstance(here.block, Reconstruction)
            or getattr(here.block, "combined", None) is not None
        )
        for here in other.up()
    )


# ---- Times ----

#: Turns whose lengths differ are looked at one by one. Past this many, nobody is told.
_MAX_ADDED = 10_000


def _seconds(
    value: AxisValue, position: Mapping[str, int], extent: Extent
) -> float | None:
    scalar = value.at(position, extent).scalar
    return None if scalar is None else TIME.canonical(scalar)


def lasted(here: Placed, position: Mapping[str, int]) -> float | None:
    """How long a hold or a read took, in seconds."""
    duration = getattr(here.block, "duration", None)
    return None if duration is None else _seconds(duration, position, here.extent)


def began(
    here: Placed,
    position: Mapping[str, int],
    *,
    last: bool = False,
    since: Placed | None = None,
    centred: bool = False,
) -> float | None:
    """When a block began, in seconds from the recording's start; None when nobody said.

    Of a loop the data does not show, or one over a raw axis the position leaves out, in its
    first turn, or the `last`. `since` counts from a
    block around it instead. `centred`: the `at` of what has a duration says its middle.
    """
    block, parent = here.block, here.parent
    if since is None and isinstance(block, Read) and block.measured_at is not None:
        return _seconds(block.measured_at, position, here.extent)
    if block.at is not None:
        offset = _seconds(block.at, position, here.around)
        if offset is not None and centred and isinstance(block, Hold | Read):
            offset -= (lasted(here, position) or 0) / 2
    else:
        # One that ran once is only told of: that it is listed first does not say when it began.
        known = _first(here) and not (isinstance(block, Routine) and not block.do)
        offset = 0.0 if known else None
    if offset is None or parent is None or parent is since:
        return offset
    around = began(parent, position, last=last, since=since, centred=centred)
    turn = _turn(parent, position, last) if around is not None else None
    return None if around is None or turn is None else around + turn + offset


def _first(here: Placed) -> bool:
    """Whether it began with what is around it."""
    parent = here.parent
    if parent is None:
        return True
    if here in parent.steps:  # a BLOCK of them can say their order
        return len(parent.steps) == 1
    if len(parent.inside) == 1:
        return True
    how = getattr(parent.block, "how", BlockOrder.UNKNOWN)
    return how is BlockOrder.TOGETHER or (
        how is BlockOrder.IN_TURN and parent.inside[0] is here
    )


def _turn(here: Placed, position: Mapping[str, int], last: bool) -> float | None:
    """How long after a loop's start its turn at a position began. Of anything else: at once."""
    loop = here.block
    if not isinstance(loop, Loop):
        return 0.0
    axes = [one.axis for one in loop.over] or ([loop.name] if loop.name else [])
    if not loop.over:
        if loop.times is None and last:
            return None
        turn = loop.times - 1 if last and loop.times else 0
        if loop.name is not None:
            turn = position.get(loop.name, turn)
            position = {**position, loop.name: turn}
    else:
        position = _raw_turns(here, axes, position, last)
        turn = _counted(here, axes, position)
        if turn is None:
            return None
    if loop.starts is not None:
        return _seconds(loop.starts, position, here.extent)
    if turn == 0 and loop.ordered:
        return 0.0
    if loop.every is None:
        return None
    if not set(loop.every.follows()).intersection(axes):
        each = _seconds(loop.every, position, here.extent)
        return None if each is None else turn * each
    if turn > _MAX_ADDED or any(axis not in here.extent for axis in axes):
        return None
    total = 0.0
    for before in range(turn):
        there, rest = dict(position), before
        for axis in reversed(axes):
            rest, index = divmod(rest, len(here.extent[axis]))
            there[axis] = here.extent[axis][index]
        each = _seconds(loop.every, there, here.extent)
        if each is None:
            return None
        total += each
    return total


def _raw_turns(
    here: Placed, axes: list[str], position: Mapping[str, int], last: bool
) -> Mapping[str, int]:
    """A position, with the first or the last turn of every raw axis it leaves out."""
    left = [axis for axis in axes if axis in here.raw and axis not in position]
    if not left:
        return position
    turns = {}
    for axis in left:
        if axis in here.extent:
            turns[axis] = here.extent[axis][-1 if last else 0]
        elif not last:
            turns[axis] = 0
    return {**position, **turns}


def _counted(here: Placed, axes: list[str], position: Mapping[str, int]) -> int | None:
    """Which turn of a loop a position is; None when an axis is missing, or nobody said how long one is."""
    turn = 0
    for axis in axes:
        if axis not in position:
            return None
        if axis in here.extent:
            covered = here.extent[axis]
            if position[axis] not in covered:
                return None
            if turn and endless(covered):
                return None
            turn = turn * len(covered) + covered.index(position[axis])
        elif turn:
            return None
        else:
            turn = position[axis]
    return turn


def over(placed: list[Placed], *, centred: bool = False) -> float | None:
    """When the last read ended, in seconds from the recording's start; None unless all say."""
    ends = [
        _latest(here, centred=centred)
        for here in placed
        if isinstance(here.block, Read) and not here.described
    ]
    known = [end for end in ends if end is not None]
    return max(known) if known and len(known) == len(ends) else None


def _latest(read: Placed, *, centred: bool) -> float | None:
    """The end of a read's last readout."""
    # Nobody knows the last turn of a loop over an axis without an end.
    if any(endless(read.extent[axis]) for axis in read.looped if axis in read.extent):
        return None
    # Loops that keep a pace end with their last turn. Along what a time is listed for, any
    # position may be the last.
    listed = {
        axis
        for here in (read, *read.up())
        for name in ("at", "duration", "measured_at", "starts")
        if (value := getattr(here.block, name, None)) is not None
        for axis in value.follows()
        if axis in read.extent
    }
    if math.prod(len(read.extent[axis]) for axis in listed) > _MAX_ADDED:
        return None
    position = {axis: positions[-1] for axis, positions in read.extent.items()}
    latest = None
    for there in product(*(read.extent[axis] for axis in listed)):
        at = {**position, **dict(zip(listed, there, strict=True))}
        start = began(read, at, last=True, centred=centred)
        lasting = lasted(read, at)
        if start is None or lasting is None:
            return None
        latest = max(start + lasting, start + lasting if latest is None else latest)
    return latest
