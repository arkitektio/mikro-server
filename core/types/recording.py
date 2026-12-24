"""What a dataset was recorded with and its recording, as GraphQL reads them."""

import datetime
from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Annotated, Any

import kante
import strawberry
from asgiref.sync import sync_to_async
from kante.types import Info

from core import models
from core.logic import light_path as light_path_logic
from core.logic import recording as recording_logic
from core.types.array_dataset import Slice
from ctkit.types import CtRecording, ct_recording
from emkit.types import EmRecording, em_recording
from kanne_server import scalars
from mrkit.types import MrRecording, mr_recording
from optikit import path_types
from optikit.path import LightPathModel
from optikit.path_types import Imaging, LightPath
from recordkit import blocks, reading, values
from recordkit import claims as claims_
from recordkit.blocks import HoldRole
from recordkit.claims import ClaimKind
from recordkit.instruments import (
    CtInstrument,
    EmInstrument,
    InstrumentKind,
    MrInstrument,
    RigInstrument,
)
from recordkit.settings import PartSettings, SettingsKind
from rigkit.types import RigRecording, rig_recording

if TYPE_CHECKING:
    from core.types.array_dataset import Part


@strawberry.type
class _Known:
    known_by: values.KnownBy | None = strawberry.field(
        description="How it is known, for every part that does not say so itself. Null: nobody said"
    )
    reason: str | None = strawberry.field(
        description="Why it is known like that: what it was worked out from, or where it was taken from"
    )


@strawberry.type(description="The same everywhere")
class ConstantValue(_Known):
    quantity: scalars.GenericQuantity | None = strawberry.field(
        description="With its unit"
    )
    number: float | None = strawberry.field(description="A number without a unit")
    text: str | None = strawberry.field(description="A name")
    flag: bool | None = strawberry.field(description="Yes or no")


@strawberry.type(description="In equal steps along one axis")
class LinearValue(_Known):
    axis: str = strawberry.field(description="The axis it runs along")
    start: scalars.GenericQuantity = strawberry.field(
        description="At the first position"
    )
    stop: scalars.GenericQuantity | None = strawberry.field(
        description="At the last position; null when a `step` was stated"
    )
    step: scalars.GenericQuantity | None = strawberry.field(
        description="From one position to the next; null when a `stop` was stated"
    )


@strawberry.type(description="One value per position")
class ListValue(_Known):
    axes: list[str] = strawberry.field(
        description="The axes it lists, the last one running fastest"
    )
    numbers: list[float | None] | None = strawberry.field(description="The numbers")
    unit: str | None = strawberry.field(description="Their unit")
    texts: list[str | None] | None = strawberry.field(description="Or the names")
    flags: list[bool | None] | None = strawberry.field(
        description="Or the yeses and noes"
    )


@strawberry.type(description="One part of the dataset, and what a setting was there")
class Piece:
    where: list[Slice] = strawberry.field(description="Which part")
    value: Annotated["AxisValue", strawberry.lazy("core.types.recording")] = (
        strawberry.field(description="What it was there, counted through the part")
    )


@strawberry.type(description="Another value for each part; between them, nobody knows")
class PiecesValue(_Known):
    pieces: list[Piece] = strawberry.field(description="The parts")


@strawberry.type(description="Read from an array dataset with the axes it follows")
class LookupValue(_Known):
    dataset: strawberry.ID = strawberry.field(description="The array dataset's id")
    axes: list[str] = strawberry.field(description="That dataset's axes")
    unit: str | None = strawberry.field(description="The unit of its numbers")
    low: float = strawberry.field(description="The lowest number in it")
    high: float = strawberry.field(description="The highest number in it")


@strawberry.type(description="Several values added, each along its own axes")
class SumValue(_Known):
    values: list[Annotated["AxisValue", strawberry.lazy("core.types.recording")]] = (
        strawberry.field(description="What is added")
    )


AxisValue = Annotated[
    ConstantValue | LinearValue | ListValue | PiecesValue | LookupValue | SumValue,
    strawberry.union("AxisValue", description="What a setting was, over the axes"),
]


def _slices(kept: Iterable[values.Selected]) -> list[Slice]:
    return [
        Slice(axis=one.axis, start=one.start, stop=one.stop, step=one.step)
        for one in kept
    ]


def _value(value: Any) -> Any:  # noqa: ANN401 -- any member of `recordkit.values.AxisValue`
    if isinstance(value, values.ConstantValue):
        return ConstantValue(
            known_by=value.known_by,
            reason=value.reason,
            quantity=value.quantity,  # pyright: ignore[reportArgumentType]
            number=value.number,
            text=value.text,
            flag=value.flag,
        )
    if isinstance(value, values.LinearValue):
        return LinearValue(
            known_by=value.known_by,
            reason=value.reason,
            axis=value.axis,
            start=value.start,  # pyright: ignore[reportArgumentType]
            stop=value.stop,  # pyright: ignore[reportArgumentType]
            step=value.step,  # pyright: ignore[reportArgumentType]
        )
    if isinstance(value, values.ListValue):
        return ListValue(
            known_by=value.known_by,
            reason=value.reason,
            axes=value.axes,
            numbers=value.numbers,
            unit=value.unit,
            texts=value.texts,
            flags=value.flags,
        )
    if isinstance(value, values.LookupValue):
        return LookupValue(
            known_by=value.known_by,
            reason=value.reason,
            dataset=strawberry.ID(value.dataset),
            axes=value.along,
            unit=value.unit,
            low=value.low,
            high=value.high,
        )
    if isinstance(value, values.SumValue):
        return SumValue(
            known_by=value.known_by,
            reason=value.reason,
            values=[_value(added) for added in value.values],
        )
    return PiecesValue(
        known_by=value.known_by,
        reason=value.reason,
        pieces=[
            Piece(
                where=_slices(piece.where),
                value=_value(piece.value),
            )
            for piece in value.pieces
        ],
    )


@strawberry.type(description="One setting of a part, as a block held it")
class StatedSetting:
    name: str = strawberry.field(description="The setting, e.g. `power`")
    value: AxisValue = strawberry.field(description="What it was")
    depends_on: list[str] = strawberry.field(
        description="The axes it changes along; empty when it was the same everywhere"
    )


@strawberry.type(description="A position in an array dataset")
class LookupPosition:
    dataset: strawberry.ID = strawberry.field(description="The array dataset's id")
    axes: list[str] = strawberry.field(description="Its axes")
    indices: list[int] = strawberry.field(description="The position along each of them")


@strawberry.type(
    description="What something was at one position. One of its values is filled, unless it `needs` another axis, is held in a `lookup`, or nobody knows"
)
class SettingAt:
    name: str = strawberry.field(description="The setting, e.g. `power`")
    quantity: scalars.GenericQuantity | None = strawberry.field(
        default=None, description="With its unit"
    )
    number: float | None = strawberry.field(
        default=None, description="A number without a unit"
    )
    text: str | None = strawberry.field(default=None, description="A name")
    flag: bool | None = strawberry.field(default=None, description="Yes or no")
    needs: list[str] = strawberry.field(
        default_factory=list,
        description="The axes the position left out and it changes along",
    )
    lookup: LookupPosition | None = strawberry.field(
        default=None, description="Where to read it, when an array dataset holds it"
    )
    known_by: values.KnownBy | None = strawberry.field(
        default=None,
        description="How it is known: a SUM no better than the least sure of its parts. Null when nobody said, or its parts are SET and MEASURED",
    )
    reason: str | None = strawberry.field(
        default=None, description="Why it is known like that"
    )


@kante.django_type(
    models.RecordedWith,
    description="What a dataset was recorded with: every part, and how they were connected",
)
class RecordedWith:
    id: strawberry.ID = kante.django_field(description="Its id")

    @kante.django_field(description="What sort of instrument it was")
    def kind(self, info: Info) -> InstrumentKind:
        return InstrumentKind(self.kind)

    @kante.django_field(description="The hardware its elements are, by their names")
    def parts(
        self, info: Info
    ) -> list[Annotated["Part", strawberry.lazy("core.types.array_dataset")]]:
        return list(self.parts.order_by("kind", "key"))

    @kante.django_field(
        description="Every element the light could meet and every way it could go. No element says how it was set: the `recording` does. Null when no light path recorded it",
        graphql_type=LightPath | None,
    )
    def light_path(self, root: models.RecordedWith, info: Info) -> LightPath | None:
        path = recording_logic.recorded_path(root)
        return path and path_types.light_path(path)

    @kante.django_field(
        description="The MR scanner. Null for any other instrument",
        graphql_type=MrRecording | None,
    )
    def mr(self, root: models.RecordedWith, info: Info) -> MrRecording | None:
        instrument = recording_logic.instrument_of(root)
        return (
            mr_recording(instrument.mr)
            if isinstance(instrument, MrInstrument)
            else None
        )

    @kante.django_field(
        description="The electron microscope. Null for any other instrument",
        graphql_type=EmRecording | None,
    )
    def em(self, root: models.RecordedWith, info: Info) -> EmRecording | None:
        instrument = recording_logic.instrument_of(root)
        return (
            em_recording(instrument.em)
            if isinstance(instrument, EmInstrument)
            else None
        )

    @kante.django_field(
        description="The CT scanner. Null for any other instrument",
        graphql_type=CtRecording | None,
    )
    def ct(self, root: models.RecordedWith, info: Info) -> CtRecording | None:
        instrument = recording_logic.instrument_of(root)
        return (
            ct_recording(instrument.ct)
            if isinstance(instrument, CtInstrument)
            else None
        )

    @kante.django_field(
        description="The electrophysiology rig. Null for any other instrument",
        graphql_type=RigRecording | None,
    )
    def rig(self, root: models.RecordedWith, info: Info) -> RigRecording | None:
        instrument = recording_logic.instrument_of(root)
        return (
            rig_recording(instrument.rig)
            if isinstance(instrument, RigInstrument)
            else None
        )


@strawberry.type(description="One part's settings, as a block held them")
class HeldSettings:
    part: strawberry.ID = strawberry.field(
        description="The part's id in `recordedWith`"
    )
    kind: SettingsKind = strawberry.field(description="What kind of part it is")
    settings: list[StatedSetting] = strawberry.field(
        description="How it was set. Empty: only that it was used, a laser that was on"
    )


@strawberry.type(
    description="What the machine says its settings came to, and no part's setting: a flip angle, a magnification, a dose"
)
class Claim:
    kind: ClaimKind = strawberry.field(description="What it claims")
    name: str | None = strawberry.field(
        description="What the maker calls it, when it is an OTHER"
    )
    of: str | None = strawberry.field(
        description="What it is of, where the machine states several, e.g. 'whole body'"
    )
    part: strawberry.ID | None = strawberry.field(
        description="The id in `recordedWith` of the part it is about, if it is about one"
    )
    value: AxisValue = strawberry.field(description="What it says it was")
    depends_on: list[str] = strawberry.field(
        description="The axes it changes along; empty when it was the same everywhere"
    )


def _claims(claims: Iterable[claims_.Claim]) -> list[Claim]:
    return [
        Claim(
            kind=claim.kind,
            name=claim.name,
            of=claim.of,
            part=strawberry.ID(claim.part) if claim.part else None,
            value=_value(claim.value),
            depends_on=list(claim.value.follows()),
        )
        for claim in claims
    ]


@strawberry.interface(
    description="One block of a recording. They are listed as they were said, each before what is in it. A client that does not know a block's type says that there is something it cannot show"
)
class RecordedBlock:
    index: int = strawberry.field(description="Its place in the list")
    parent: int | None = strawberry.field(
        description="The place of the block it is in. Null for the outermost"
    )
    kind: blocks.BlockKind = strawberry.field(description="What sort of block")
    where: list[Slice] = strawberry.field(
        description="Only at these positions; empty: at all"
    )
    at: AxisValue | None = strawberry.field(
        description="When it began, counted from the start of what is around it. Of an MR sequence's pulses and readouts, the middle. Null: nobody said"
    )


@strawberry.type(description="Repeats what is in it")
class RecordedLoop(RecordedBlock):
    how: blocks.BlockOrder = strawberry.field(description="How the blocks in it ran")
    combined: blocks.Combination | None = strawberry.field(
        description="How the reads in it that made the same data became one value. Null: nobody said, or none did"
    )
    over: list[Slice] = strawberry.field(
        description="The axes it runs over, the slowest first. Empty for a loop the data does not show"
    )
    name: str | None = strawberry.field(
        description="What a loop the data does not show is called; values in it can follow it"
    )
    times: int | None = strawberry.field(
        description="How often a loop the data does not show ran"
    )
    every: AxisValue | None = strawberry.field(
        description="From the start of one turn to the start of the next"
    )
    starts: AxisValue | None = strawberry.field(
        description="When each turn began, counted from the loop's start"
    )
    ordered: bool = strawberry.field(
        description="Whether it went from the first position to the last. False: nobody said"
    )
    triggered_by: strawberry.ID | None = strawberry.field(
        description="The id in `recordedWith` of what each turn waited for. Null: nothing, or nobody said"
    )


@strawberry.type(
    description="Settings that were kept, for a `duration` or while everything in it ran"
)
class RecordedHold(RecordedBlock):
    how: blocks.BlockOrder = strawberry.field(description="How the blocks in it ran")
    combined: blocks.Combination | None = strawberry.field(
        description="How the reads in it that made the same data became one value. Null: nobody said, or none did"
    )
    settings: list[HeldSettings] = strawberry.field(description="What was held")
    stated: list[Claim] = strawberry.field(
        description="What the machine says came of that: a pulse's flip angle, a lens's magnification"
    )
    duration: AxisValue | None = strawberry.field(
        description="For how long. Null: as long as what is in it"
    )
    role: HoldRole | None = strawberry.field(description="What it was for")


@strawberry.type(description="A detector making data")
class RecordedRead(RecordedBlock):
    part: strawberry.ID | None = strawberry.field(
        description="The id in `recordedWith` of what made the data. Null: nobody said"
    )
    gives: list[str] = strawberry.field(
        description="The axes one readout makes at once"
    )
    into: list[Slice] = strawberry.field(description="Which positions it made")
    settings: list[HeldSettings] = strawberry.field(description="How it was set itself")
    stated: list[Claim] = strawberry.field(
        description="What the machine says came of that"
    )
    duration: AxisValue | None = strawberry.field(description="How long it took")
    measured_at: AxisValue | None = strawberry.field(
        description="When each readout really began, counted from the recording's `startedAt`"
    )


@strawberry.type(description="Several blocks as one")
class RecordedGroup(RecordedBlock):
    how: blocks.BlockOrder = strawberry.field(description="How the blocks in it ran")
    combined: blocks.Combination | None = strawberry.field(
        description="How the reads in it that made the same data became one value. Null: nobody said, or none did"
    )


@strawberry.type(
    description="An axis of what was read, of which the dataset only has what was calculated from it"
)
class RawAxis:
    name: str = strawberry.field(description="What it is called, e.g. `ky`")
    becomes: list[str] = strawberry.field(
        description="The axes of the dataset that came of it"
    )
    size: int | None = strawberry.field(
        description="How many were really read. Null: nobody said"
    )
    by: blocks.ReconstructedBy | None = strawberry.field(
        description="How they came of it. Null: nobody said"
    )
    center_index: int | None = strawberry.field(
        description="Which turn read the middle of the frequencies"
    )
    reversed: bool | None = strawberry.field(
        description="Whether it was read against the axis it became"
    )
    oversampling: float | None = strawberry.field(
        description="How many times more was read than the dataset shows"
    )
    acceleration: float | None = strawberry.field(
        description="Every how many-th was read, the others filled in from several coils"
    )
    reference_lines: int | None = strawberry.field(
        description="How many were read in full to know how to fill in the others"
    )
    fraction: float | None = strawberry.field(
        description="Which part was read, the rest filled in by symmetry"
    )


@strawberry.type(
    description="Around the reads that axes of the dataset were calculated from: the lines of an MR scan, the angles of a CT, the stripes of a SIM. The blocks in it name its raw `axes`, and not the ones that were calculated"
)
class RecordedReconstruction(RecordedBlock):
    how: blocks.BlockOrder = strawberry.field(description="How the blocks in it ran")
    axes: list[RawAxis] = strawberry.field(
        description="What was read, and what became of it"
    )
    method: str | None = strawberry.field(description="What the calculation is called")
    kernel: str | None = strawberry.field(
        description="Which filter it used, as the machine names it"
    )
    corrections: list[str] = strawberry.field(
        description="What it corrected on the way, as the machine names it"
    )


@strawberry.type(
    description="Something that worked by itself: once, as an autofocus, or while everything in it ran, as a focus lock. What it did is only a description: nothing the server says of a position is worked out from it, or from its `steps`"
)
class RecordedRoutine(RecordedBlock):
    # It always has one. As nullable as a loop's, or no query could ask for both.
    name: str | None = strawberry.field(description="What it is called")
    parts: list[strawberry.ID] = strawberry.field(
        description="The ids in `recordedWith` of everything that took part"
    )
    description: str | None = strawberry.field(
        description="How it was gone about, in somebody's own words"
    )
    found: list[HeldSettings] = strawberry.field(
        description="What it came up with. Empty: nobody said, or nothing"
    )
    duration: AxisValue | None = strawberry.field(description="How long it took")
    how: blocks.BlockOrder = strawberry.field(description="How the blocks in it ran")
    steps: list[int] = strawberry.field(
        description="Which of the blocks with it as their `parent` are how it worked, by `index`. The others ran while it did"
    )


def _optional(value: Any) -> Any:  # noqa: ANN401 -- any member of `AxisValue`, or none
    return None if value is None else _value(value)


def _held(settings: Iterable[PartSettings]) -> list[HeldSettings]:
    return [
        HeldSettings(
            part=strawberry.ID(one.part),
            kind=one.about,
            settings=[
                StatedSetting(
                    name=name, value=_value(value), depends_on=list(value.follows())
                )
                for name, value in one.values().items()
            ],
        )
        for one in settings
    ]


def _block(placed: blocks.Placed) -> RecordedBlock:
    block = placed.block
    shared: dict[str, Any] = {
        "index": placed.index,
        "parent": placed.parent.index if placed.parent else None,
        "kind": block.kind,
        "where": _slices(block.where),
        "at": _optional(block.at),
    }
    if isinstance(block, blocks.Loop):
        return RecordedLoop(
            **shared,
            how=block.how,
            combined=block.combined,
            over=_slices(block.over),
            name=block.name,
            times=block.times,
            every=_optional(block.every),
            starts=_optional(block.starts),
            ordered=block.ordered,
            triggered_by=strawberry.ID(block.triggered_by)
            if block.triggered_by
            else None,
        )
    if isinstance(block, blocks.Hold):
        return RecordedHold(
            **shared,
            how=block.how,
            combined=block.combined,
            settings=_held(block.settings),
            stated=_claims(block.stated),
            duration=_optional(block.duration),
            role=block.role,
        )
    if isinstance(block, blocks.Read):
        return RecordedRead(
            **shared,
            part=strawberry.ID(block.part) if block.part else None,
            gives=block.gives,
            into=_slices(block.into),
            settings=_held(block.settings),
            stated=_claims(block.stated),
            duration=_optional(block.duration),
            measured_at=_optional(block.measured_at),
        )
    if isinstance(block, blocks.Reconstruction):
        return RecordedReconstruction(
            **shared,
            how=block.how,
            axes=[RawAxis(**raw.model_dump()) for raw in block.axes],
            method=block.method,
            kernel=block.kernel,
            corrections=block.corrections,
        )
    if isinstance(block, blocks.Routine):
        return RecordedRoutine(
            **shared,
            name=block.name,
            parts=[strawberry.ID(part) for part in block.parts],
            description=block.description,
            found=_held(block.found),
            duration=_optional(block.duration),
            how=block.how,
            steps=[step.index for step in placed.steps],
        )
    return RecordedGroup(**shared, how=block.how, combined=block.combined)


@kante.django_type(
    models.Recording,
    description="How a dataset was recorded: what was held, repeated and read, and when. What nobody mentioned is not known; it was not necessarily off",
)
class Recording:
    id: strawberry.ID = kante.django_field(description="Its id")
    started_at: datetime.datetime | None = kante.django_field(
        description="When it began; every time in it counts from here. Null: nobody said"
    )
    ended_at: datetime.datetime | None = kante.django_field(
        description="When it was over, as somebody said it. Null: nobody said"
    )

    @kante.django_field(
        description="Its blocks, each before what is in it: a tree, by their `parent`",
        graphql_type=list[RecordedBlock],
    )
    def blocks(self, root: models.Recording, info: Info) -> list[RecordedBlock]:
        return [_block(placed) for placed in recording_logic.blocks_of(root)]

    @kante.django_field(
        description="What the machine says of the whole of it: a dose, what it calls its sequence. What it says of one hold or read is there",
        graphql_type=list[Claim],
    )
    def stated(self, root: models.Recording, info: Info) -> list[Claim]:
        return _claims(recording_logic.claims_of(root))


# ---- At one position ----


def _setting_at(name: str, answer: values.Answer) -> SettingAt:
    said = answer.scalar
    return SettingAt(
        name=name,
        quantity=said.spelled() if said and said.unit else None,  # pyright: ignore[reportArgumentType]
        number=said.number if said and not said.unit else None,
        text=said.text if said else None,
        flag=said.flag if said else None,
        needs=list(answer.needs),
        known_by=answer.known_by,
        reason=answer.reason,
        lookup=LookupPosition(
            dataset=strawberry.ID(answer.lookup[0]),
            axes=list(answer.lookup[1]),
            indices=list(answer.lookup[1].values()),
        )
        if answer.lookup
        else None,
    )


@strawberry.type(description="How one block held a part, seen from a read")
class HeldAt:
    part: strawberry.ID = strawberry.field(
        description="The part's id in `recordedWith`"
    )
    kind: SettingsKind = strawberry.field(description="What kind of part it is")
    relation: reading.HeldRelation = strawberry.field(
        description="How it stands to the read"
    )
    block: int = strawberry.field(
        description="The place of the block that held it in the recording's `blocks`"
    )
    settings: list[SettingAt] = strawberry.field(
        description="How it was set, less what a block closer to the read holds differently. Empty: only that it was used"
    )
    duration: SettingAt | None = strawberry.field(
        description="For how long. Null: as long as what is in the block"
    )
    role: HoldRole | None = strawberry.field(description="What it was for")
    until_read: scalars.Duration | None = strawberry.field(
        description="From when it began to when the read did, the first time. On an MR scanner from middle to middle, and of the reads an image was calculated from, to the one of the middle of the frequencies: of an EXCITATION that is TE, and an INVERSION's less that is TI. Negative: it began after the read. Null: nobody said"
    )


@strawberry.type(description="What the machine said its settings came to, for a read")
class StatedAt:
    kind: ClaimKind = strawberry.field(description="What it claims")
    name: str | None = strawberry.field(
        description="What the maker calls it, when it is an OTHER"
    )
    of: str | None = strawberry.field(
        description="What it is of, where the machine states several"
    )
    part: strawberry.ID | None = strawberry.field(
        description="The id in `recordedWith` of the part it is about, if it is about one"
    )
    block: int | None = strawberry.field(
        description="The place in the recording's `blocks` of the hold or read it is of. Null: of the whole recording"
    )
    relation: reading.HeldRelation = strawberry.field(
        description="How what it is of stands to the read"
    )
    value: SettingAt = strawberry.field(description="What it says it was, here")


@strawberry.type(description="One read that made a position, and what was so meanwhile")
class ReadoutAt:
    recorded: strawberry.Private[models.ArrayDataset | None]
    path: strawberry.Private[LightPathModel | None]
    part: strawberry.ID | None = strawberry.field(
        description="The id in `recordedWith` of what made the data. Null: nobody said"
    )
    block: int = strawberry.field(
        description="The read's place in the recording's `blocks`"
    )
    start: datetime.datetime | None = strawberry.field(
        description="When it began; the first time, if a loop the data does not show repeated it. Null when nobody said, or the position leaves out an axis it needs"
    )
    end: datetime.datetime | None = strawberry.field(
        description="When it was over, the last time. Null when nobody said"
    )
    after: scalars.Duration | None = strawberry.field(
        description="How long after the recording's start it began, whether or not anyone said when that was"
    )
    duration: SettingAt | None = strawberry.field(
        description="How long one readout took"
    )
    held: list[HeldAt] = strawberry.field(
        description="What was held, the closest to the read first"
    )
    stated: list[StatedAt] = strawberry.field(
        description="What the machine said that came to, the closest to the read first and what it said of the whole recording last, less what is stated differently closer to the read"
    )
    needs: list[str] = strawberry.field(
        description="The axes the position left out along which this read made only some positions"
    )
    unsaid: list[str] = strawberry.field(
        description="The axes nobody said how it went through"
    )
    calculated: list[str] = strawberry.field(
        description="The axes whose values were calculated from this read together with others, by a RECONSTRUCTION around it. Along them no value is of this read alone"
    )

    @strawberry.field(
        description="What the light met on its way to this read, each element as it was set: worked out from what was held around it and together with it. Null when no light path recorded it, or nothing was used"
    )
    def light_path(self) -> LightPath | None:
        return self.path and path_types.light_path(self.path)

    @strawberry.field(
        description="What the detector saw -- magnification, pixel at the sample, resolution -- calculated from `lightPath`"
    )
    async def imaging(self) -> list[Imaging]:
        if self.path is None:
            return []
        seen = await sync_to_async(light_path_logic.imaged)(self.recorded, self.path)
        return [path_types.imaging(result) for result in seen]


def recording_at(
    dataset: recording_logic.Recorded, at: Mapping[str, int]
) -> list[ReadoutAt]:
    """Every read that made one position."""
    recording = recording_logic.recording_of(dataset)
    if recording is None:
        return []
    placed, found = recording_logic.readouts_at(recording, at)
    recorded = recording_logic.recorded_with_of(dataset)
    path = recorded and recording_logic.recorded_path(recorded)

    def moment(seconds: float | None) -> datetime.datetime | None:
        if seconds is None or recording.started_at is None:
            return None
        return recording.started_at + datetime.timedelta(seconds=seconds)

    def ticks(seconds: float | None) -> Any:  # noqa: ANN401 -- a Duration, as stored
        return None if seconds is None else round(seconds * scalars.Duration.scale)

    return [
        ReadoutAt(
            # A table has no pixels to hold the image's scale against.
            recorded=dataset if isinstance(dataset, models.ArrayDataset) else None,
            path=path and recording_logic.lit_path(path, placed, one),
            part=strawberry.ID(one.part) if one.part else None,
            block=one.read.index,
            start=moment(one.start),
            end=moment(one.end),
            after=ticks(one.start),
            duration=one.duration and _setting_at("duration", one.duration),
            held=[
                HeldAt(
                    part=strawberry.ID(held.part),
                    kind=held.kind,
                    relation=held.relation,
                    block=held.block,
                    settings=[
                        _setting_at(name, answer)
                        for name, answer in held.settings.items()
                    ],
                    duration=held.duration and _setting_at("duration", held.duration),
                    role=held.role,
                    until_read=ticks(held.until_read),
                )
                for held in one.held
            ],
            stated=[
                StatedAt(
                    kind=claim.kind,
                    name=claim.name,
                    of=claim.of,
                    part=strawberry.ID(claim.part) if claim.part else None,
                    block=claim.block,
                    relation=claim.relation,
                    value=_setting_at(
                        claim.name or claim.kind.value.lower(), claim.answer
                    ),
                )
                for claim in one.stated
            ],
            needs=list(one.needs),
            unsaid=list(one.unsaid),
            calculated=list(one.calculated),
        )
        for one in found
    ]


recorded_block_types: list[type] = [
    RecordedLoop,
    RecordedHold,
    RecordedRead,
    RecordedGroup,
    RecordedReconstruction,
    RecordedRoutine,
]
