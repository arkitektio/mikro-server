"""What a dataset was recorded with and how its parts were set, as GraphQL reads it."""

import datetime
from collections.abc import Mapping
from typing import TYPE_CHECKING, Annotated, Any

import kante
import strawberry
from kante.types import Info

from core import models
from core.inputs.coords import CoordinateInput, at_map
from core.logic import facts as facts_logic
from core.logic import light_path as light_path_logic
from ctkit.types import CtRecording, ct_recording
from emkit.types import EmRecording, em_recording
from factkit import values
from factkit.facts import FactKind
from factkit.recorded import (
    CtInstrument,
    EmInstrument,
    InstrumentKind,
    MrInstrument,
)
from kanne_server import scalars
from mrkit.types import MrRecording, mr_recording
from optikit import path_types
from optikit.path_types import Imaging, LightPath

if TYPE_CHECKING:
    from core.types.array_dataset import Part

_AT = "Every axis left out is one the answer may depend on"


@strawberry.type
class _Known:
    known_by: values.KnownBy | None = strawberry.field(
        description="How it is known, for every part that does not say so itself. Null: nobody said"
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


@strawberry.type(description="The positions a piece covers along one axis")
class PieceRange:
    axis: str = strawberry.field(description="The axis")
    start: int | None = strawberry.field(description="The first; null: from the start")
    stop: int | None = strawberry.field(
        description="The one after the last; null: to the end"
    )


@strawberry.type(description="One part of the dataset, and what a setting was there")
class Piece:
    where: list[PieceRange] = strawberry.field(description="Which part")
    value: Annotated["FactValue", strawberry.lazy("core.types.facts")] = (
        strawberry.field(description="What it was there, counted from the part's start")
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
    values: list[Annotated["FactValue", strawberry.lazy("core.types.facts")]] = (
        strawberry.field(description="What is added")
    )


FactValue = Annotated[
    ConstantValue | LinearValue | ListValue | PiecesValue | LookupValue | SumValue,
    strawberry.union("FactValue", description="What a setting was, over the axes"),
]


def _value(value: Any) -> Any:  # noqa: ANN401 -- any member of `factkit.values.FactValue`
    if isinstance(value, values.ConstantValue):
        return ConstantValue(
            known_by=value.known_by,
            quantity=value.quantity,  # pyright: ignore[reportArgumentType]
            number=value.number,
            text=value.text,
            flag=value.flag,
        )
    if isinstance(value, values.LinearValue):
        return LinearValue(
            known_by=value.known_by,
            axis=value.axis,
            start=value.start,  # pyright: ignore[reportArgumentType]
            stop=value.stop,  # pyright: ignore[reportArgumentType]
            step=value.step,  # pyright: ignore[reportArgumentType]
        )
    if isinstance(value, values.ListValue):
        return ListValue(
            known_by=value.known_by,
            axes=value.axes,
            numbers=value.numbers,
            unit=value.unit,
            texts=value.texts,
            flags=value.flags,
        )
    if isinstance(value, values.LookupValue):
        return LookupValue(
            known_by=value.known_by,
            dataset=strawberry.ID(value.dataset),
            axes=value.along,
            unit=value.unit,
            low=value.low,
            high=value.high,
        )
    if isinstance(value, values.SumValue):
        return SumValue(
            known_by=value.known_by, values=[_value(added) for added in value.values]
        )
    return PiecesValue(
        known_by=value.known_by,
        pieces=[
            Piece(
                where=[
                    PieceRange(axis=kept.axis, start=kept.start, stop=kept.stop)
                    for kept in piece.where
                ],
                value=_value(piece.value),
            )
            for piece in value.pieces
        ],
    )


@strawberry.type(description="One setting of a part, over the whole dataset")
class StatedSetting:
    name: str = strawberry.field(description="The setting, e.g. `power`")
    value: FactValue = strawberry.field(description="What it was")
    depends_on: list[str] = strawberry.field(
        description="The axes it changes along; empty when it was the same everywhere"
    )


@strawberry.type(description="A position in an array dataset")
class LookupPosition:
    dataset: strawberry.ID = strawberry.field(description="The array dataset's id")
    axes: list[str] = strawberry.field(description="Its axes")
    indices: list[int] = strawberry.field(description="The position along each of them")


@strawberry.type(
    description="A setting at one position. One of its values is filled, unless it `needs` another axis, is held in a `lookup`, or nobody knows"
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
        description="How it is known. Null when nobody said, or a SUM's parts are known in different ways",
    )


@strawberry.type(description="What one fact says at one position")
class FactAt:
    kind: FactKind = strawberry.field(description="What it is about")
    part: strawberry.ID | None = strawberry.field(
        description="The part's id in the recording. Null for LABEL, ACQUIRED and RECORDED_BY"
    )
    settings: list[SettingAt] = strawberry.field(description="Its settings there")


@kante.django_type(
    models.Fact,
    description="One thing that is true over the whole dataset: what it is called, when it was acquired, or how one part was set",
)
class Fact:
    id: strawberry.ID = kante.django_field(description="Its id")

    @kante.django_field(description="What it is about")
    def kind(self, info: Info) -> FactKind:
        return FactKind(self.kind)

    @kante.django_field(
        description="The part's id in the recording. Null for LABEL, ACQUIRED and RECORDED_BY"
    )
    def part(self, info: Info) -> strawberry.ID | None:
        return strawberry.ID(self.part) if self.part else None

    @kante.django_field(
        description="Its settings. One that is not here, nobody stated. A LABEL and a RECORDED_BY have a `value`; an ACQUIRED has a `start`, a `delay` and `lasting`",
        graphql_type=list[StatedSetting],
    )
    def settings(self, root: models.Fact, info: Info) -> list[StatedSetting]:
        return [
            StatedSetting(
                name=name, value=_value(value), depends_on=list(value.follows())
            )
            for name, value in facts_logic.values_of(root).items()
        ]


@kante.django_type(
    models.Recording,
    description="What a dataset was recorded with: every part, and how they were connected",
)
class Recording:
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
        description="Every element the light could meet and every way it could go. No element says how it was set: `lightPathAt` does. Null when no light path recorded it",
        graphql_type=LightPath | None,
    )
    def light_path(self, root: models.Recording, info: Info) -> LightPath | None:
        path = facts_logic.recorded_path(root)
        return path and path_types.light_path(path)

    @kante.django_field(
        description="The MR scanner and the sequence it played. Null for any other instrument",
        graphql_type=MrRecording | None,
    )
    def mr(self, root: models.Recording, info: Info) -> MrRecording | None:
        instrument = facts_logic.instrument_of(root)
        return (
            mr_recording(instrument.mr)
            if isinstance(instrument, MrInstrument)
            else None
        )

    @kante.django_field(
        description="The electron microscope. Null for any other instrument",
        graphql_type=EmRecording | None,
    )
    def em(self, root: models.Recording, info: Info) -> EmRecording | None:
        instrument = facts_logic.instrument_of(root)
        return (
            em_recording(instrument.em)
            if isinstance(instrument, EmInstrument)
            else None
        )

    @kante.django_field(
        description="The CT scanner. Null for any other instrument",
        graphql_type=CtRecording | None,
    )
    def ct(self, root: models.Recording, info: Info) -> CtRecording | None:
        instrument = facts_logic.instrument_of(root)
        return (
            ct_recording(instrument.ct)
            if isinstance(instrument, CtInstrument)
            else None
        )

    @kante.django_field(
        description=f"What the light met at one position, each element as it was set there: worked out from the facts. {_AT}, and is then not set",
        graphql_type=LightPath | None,
    )
    def light_path_at(
        self, root: models.Recording, info: Info, at: list[CoordinateInput]
    ) -> LightPath | None:
        path = facts_logic.lit_path(root, at_map(at) or {})
        return path and path_types.light_path(path)

    @kante.django_field(
        description="What the detector saw at one position -- magnification, pixel at the sample, resolution -- calculated from `lightPathAt`",
        graphql_type=list[Imaging],
    )
    def imaging_at(
        self, root: models.Recording, info: Info, at: list[CoordinateInput]
    ) -> list[Imaging]:
        path = facts_logic.lit_path(root, at_map(at) or {})
        if path is None:
            return []
        return [
            path_types.imaging(result)
            for result in light_path_logic.imaged(root.dataset, path)
        ]


@strawberry.type(description="When one position was acquired")
class MomentAt:
    start: datetime.datetime | None = strawberry.field(
        description="From when. Null when it `needs` another axis, or the delay is not known or is held in an array dataset, which `factsAt` names"
    )
    end: datetime.datetime | None = strawberry.field(
        description="Until when. Null when nobody said how long it lasted"
    )
    needs: list[str] = strawberry.field(
        description="The axes the position left out and the time changes along"
    )


def acquired_at(dataset: models.ArrayDataset, at: Mapping[str, int]) -> MomentAt | None:
    """When one position was acquired."""
    moment = facts_logic.moment_of(dataset, at)
    return moment and MomentAt(
        start=moment.start, end=moment.end, needs=list(moment.needs)
    )


def facts_at(dataset: models.ArrayDataset, at: Mapping[str, int]) -> list[FactAt]:
    """Every fact at one position."""
    extent = dataset.extent
    where = facts_logic.position_in(dataset, at)
    answered = []
    for fact in dataset.facts.all():  # pyright: ignore[reportAttributeAccessIssue]
        settings = []
        for name, value in facts_logic.values_of(fact).items():
            answer = value.at(where, extent)
            said = answer.scalar
            settings.append(
                SettingAt(
                    name=name,
                    quantity=said.spelled() if said and said.unit else None,  # pyright: ignore[reportArgumentType]
                    number=said.number if said and not said.unit else None,
                    text=said.text if said else None,
                    flag=said.flag if said else None,
                    needs=list(answer.needs),
                    known_by=answer.known_by,
                    lookup=LookupPosition(
                        dataset=strawberry.ID(answer.lookup[0]),
                        axes=list(answer.lookup[1]),
                        indices=list(answer.lookup[1].values()),
                    )
                    if answer.lookup
                    else None,
                )
            )
        answered.append(
            FactAt(
                kind=FactKind(fact.kind),
                part=strawberry.ID(fact.part) if fact.part else None,
                settings=settings,
            )
        )
    return answered
