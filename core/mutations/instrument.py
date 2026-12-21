"""Store an instrument by its content, and name it."""

import datetime
from typing import cast

import kante
import strawberry
from django.db import transaction
from kante.types import Info
from pydantic import BaseModel

from core import enums, models, types
from core.creation import CreationContext
from core.input_unions import prose_errors
from core.logic import instrument as instrument_logic
from core.logic import setup_hours
from core.logic.organization import organization_row, user_row
from core.mutations._generic import make_delete
from core.scoping import get_for_org
from devicekit.inputs import ComponentGroupInput, ComponentInput, ConnectionInput
from devicekit.models import DeviceGraphModel
from lightpath.inputs.types import InstrumentInput
from mrkit.inputs import MrHardwareInput


def ensure_instrument(info: Info, input: InstrumentInput) -> types.Instrument:
    """The stored instrument with this content: the existing one, or a new one."""
    ctx = CreationContext.from_info(info)
    return cast(
        types.Instrument,
        instrument_logic.ensure_instrument(
            organization_row(ctx.organization),
            input.to_pydantic().to_graph(),
            user_row(ctx.user),
        ),
    )


class DeviceInstrumentInputModel(DeviceGraphModel):
    modality: enums.InstrumentModality


@kante.pydantic_input(
    DeviceInstrumentInputModel,
    description="An MR, CT or rig instrument: its components, their wiring and its groups. Stored once by its content; an mr, ct or rig state names it and says how it was set",
)
class DeviceInstrumentInput:
    """An MR, CT or rig instrument."""

    modality: enums.InstrumentModality = strawberry.field(
        description="MR, CT or RIG. OPTICAL instruments are light paths: `ensureInstrument`"
    )
    components: list[ComponentInput] = strawberry.field(
        description="Every component, alternatives included. Keep to the hardware's identity -- per-series facts (software version, the coil used) belong in the state, or every series makes a new instrument"
    )
    connections: list[ConnectionInput] = strawberry.field(
        default_factory=list, description="The wires between them"
    )
    groups: list[ComponentGroupInput] = strawberry.field(
        default_factory=list,
        description="Groups of which at most one component is engaged",
    )


def ensure_device_instrument(
    info: Info, input: DeviceInstrumentInput
) -> types.Instrument:
    """The stored MR, CT or rig instrument with this content."""
    ctx = CreationContext.from_info(info)
    model = input.to_pydantic()
    graph = DeviceGraphModel(**model.model_dump(exclude={"modality"}))
    return cast(
        types.Instrument,
        instrument_logic.ensure_device_instrument(
            organization_row(ctx.organization),
            model.modality,
            graph,
            user_row(ctx.user),
        ),
    )


def ensure_mr_instrument(info: Info, input: MrHardwareInput) -> types.Instrument:
    """The stored MR instrument with these typed parts."""
    ctx = CreationContext.from_info(info)
    return cast(
        types.Instrument,
        instrument_logic.ensure_device_instrument(
            organization_row(ctx.organization),
            enums.InstrumentModality.MR,
            input.to_pydantic(),
            user_row(ctx.user),
        ),
    )


class UpdateInstrumentInputModel(BaseModel):
    id: str
    name: str | None = None


@kante.pydantic_input(
    UpdateInstrumentInputModel,
    description="Input for naming an instrument. The name is a label: the instrument's ref and optics stay",
)
class UpdateInstrumentInput:
    """Input for naming an instrument."""

    id: strawberry.ID = strawberry.field(description="The instrument to name")
    name: str | None = strawberry.field(
        default=None, description="Its new name; null or empty clears it"
    )


def update_instrument(info: Info, input: UpdateInstrumentInput) -> types.Instrument:
    """Name an instrument. Anyone in its organization may: it is the facility's."""
    model = input.to_pydantic()
    instrument = get_for_org(models.Instrument, info, id=model.id)
    instrument.name = model.name or None
    instrument.save(update_fields=["name"])
    return cast(types.Instrument, instrument)


class CreateSetupInputModel(BaseModel):
    name: str
    category: str | None = None
    description: str | None = None
    instruments: list[str] = []
    thing: str | None = None


@kante.pydantic_input(
    CreateSetupInputModel,
    description="Input for a setup: a name, and the instruments that are its revisions",
)
class CreateSetupInput:
    """Input for a setup."""

    name: str = strawberry.field(description="What the facility calls it")
    category: str | None = strawberry.field(
        default=None,
        description="What kind of machine it is: 'vibratome', 'confocal'. A machine with no instrument revisions (a vibratome, a pump) is a setup too",
    )
    description: str | None = strawberry.field(
        default=None, description="Free text about it"
    )
    instruments: list[strawberry.ID] = strawberry.field(
        default_factory=list,
        description="Instruments to group in it; one already in another setup moves",
    )
    thing: strawberry.ID | None = strawberry.field(
        default=None, description="The rekuest agent (kind THING) it is"
    )


def _group(info: Info, setup: models.Setup, instrument_ids: list[str]) -> None:
    for instrument_id in instrument_ids:
        instrument = get_for_org(models.Instrument, info, id=instrument_id)
        instrument.setup = setup
        instrument.save(update_fields=["setup"])


def create_setup(info: Info, input: CreateSetupInput) -> types.Setup:
    """Make a setup, with its first revisions."""
    ctx = CreationContext.from_info(info)
    model = input.to_pydantic()
    setup = models.Setup.objects.create(
        organization=ctx.organization,
        name=model.name,
        category=model.category or None,
        description=model.description,
        thing=model.thing or None,
        creator=ctx.user,
    )
    _group(info, setup, model.instruments)
    return cast(types.Setup, setup)


class UpdateSetupInputModel(BaseModel):
    id: str
    name: str | None = None
    category: str | None = None
    description: str | None = None
    thing: str | None = None


@kante.pydantic_input(
    UpdateSetupInputModel,
    description="Input for renaming or describing a setup. Unset fields stay",
)
class UpdateSetupInput:
    """Input for renaming or describing a setup."""

    id: strawberry.ID = strawberry.field(description="The setup")
    name: str | None = strawberry.field(default=None, description="Its new name")
    category: str | None = strawberry.field(
        default=None, description='What kind of machine it is; "" clears it'
    )
    description: str | None = strawberry.field(
        default=None, description="Its new description"
    )
    thing: str | None = strawberry.field(
        default=None, description='The rekuest agent (kind THING) it is; "" unlinks it'
    )


def update_setup(info: Info, input: UpdateSetupInput) -> types.Setup:
    """Rename or describe a setup. Anyone in its organization may."""
    model = input.to_pydantic()
    setup = get_for_org(models.Setup, info, id=model.id)
    if model.name:
        setup.name = model.name
    if model.description is not None:
        setup.description = model.description or None  # "" clears it
    if model.category is not None:
        setup.category = model.category or None
    if model.thing is not None:
        setup.thing = model.thing or None
    setup.save(update_fields=["name", "description", "category", "thing"])
    return cast(types.Setup, setup)


class SetInstrumentSetupInputModel(BaseModel):
    instrument: str
    setup: str | None = None


@kante.pydantic_input(
    SetInstrumentSetupInputModel,
    description="Input for putting an instrument in a setup, moving it, or taking it out",
)
class SetInstrumentSetupInput:
    """Input for grouping one instrument."""

    instrument: strawberry.ID = strawberry.field(description="The instrument")
    setup: strawberry.ID | None = strawberry.field(
        default=None, description="The setup it is a revision of; null takes it out"
    )


def set_instrument_setup(
    info: Info, input: SetInstrumentSetupInput
) -> types.Instrument:
    """Put an instrument in a setup, move it, or take it out. Its ref stays."""
    model = input.to_pydantic()
    instrument = get_for_org(models.Instrument, info, id=model.instrument)
    instrument.setup = (
        get_for_org(models.Setup, info, id=model.setup) if model.setup else None
    )
    instrument.save(update_fields=["setup"])
    return cast(types.Instrument, instrument)


class MergeSetupsInputModel(BaseModel):
    into: str
    setups: list[str]


@kante.pydantic_input(
    MergeSetupsInputModel,
    description="Input for merging setups: their revisions move into one, the others go",
)
class MergeSetupsInput:
    """Input for merging setups."""

    into: strawberry.ID = strawberry.field(description="The setup that stays")
    setups: list[strawberry.ID] = strawberry.field(
        description="The setups whose revisions move into it; they are deleted"
    )


def merge_setups(info: Info, input: MergeSetupsInput) -> types.Setup:
    """Move every revision into one setup and delete the emptied ones."""
    model = input.to_pydantic()
    into = get_for_org(models.Setup, info, id=model.into)
    others = [
        get_for_org(models.Setup, info, id=setup_id)
        for setup_id in model.setups
        if setup_id != model.into
    ]
    with transaction.atomic():
        for setup in others:
            setup.instruments.update(setup=into)
            setup.delete()
    return cast(types.Setup, into)


class DeleteSetupInputModel(BaseModel):
    id: str


@kante.pydantic_input(
    DeleteSetupInputModel,
    description="Input for deleting a setup. Its instruments stay, ungrouped",
)
class DeleteSetupInput:
    """Input for deleting a setup."""

    id: strawberry.ID = strawberry.field(description="The setup to delete")


delete_setup = make_delete(models.Setup, DeleteSetupInput)


class SetupOpeningModel(BaseModel):
    weekday: int
    opens: str
    closes: str


class SetSetupHoursInputModel(BaseModel):
    setup: str
    timezone: str
    weekly: list[SetupOpeningModel]


@kante.pydantic_input(
    SetupOpeningModel, description="Hours a setup is open on one weekday"
)
class SetupOpeningInput:
    weekday: int = strawberry.field(description="0 (Monday) to 6 (Sunday)")
    opens: str = strawberry.field(description="'HH:MM' on the setup's clock")
    closes: str = strawberry.field(description="'HH:MM'; '00:00' is midnight")


@prose_errors
@kante.pydantic_input(
    SetSetupHoursInputModel,
    description="When a setup can be booked: weekly hours on its own clock, replacing the ones it had",
)
class SetSetupHoursInput:
    setup: strawberry.ID
    timezone: str = strawberry.field(
        description="The IANA zone the hours are read in, e.g. 'Europe/Berlin'"
    )
    weekly: list[SetupOpeningInput] = strawberry.field(
        description="Its openings; several a day for a break, none for a closed day"
    )


def set_setup_hours(info: Info, input: SetSetupHoursInput) -> types.Setup:
    """Set a setup's weekly hours."""
    model = input.to_pydantic()
    setup = get_for_org(models.Setup, info, id=model.setup)
    setup_hours.zone(model.timezone)
    weekly = setup_hours.checked_weekly([o.model_dump() for o in model.weekly])
    models.SetupHours.objects.update_or_create(
        setup=setup, defaults={"timezone": model.timezone, "weekly": weekly}
    )
    return cast(types.Setup, setup)


@strawberry.input(description="Make a setup bookable at any time again")
class ClearSetupHoursInput:
    setup: strawberry.ID


def clear_setup_hours(info: Info, input: ClearSetupHoursInput) -> types.Setup:
    """Drop a setup's hours: it is open at any time."""
    setup = get_for_org(models.Setup, info, id=input.setup)
    models.SetupHours.objects.filter(setup=setup).delete()
    return cast(types.Setup, setup)


class CreateSetupBlockInputModel(BaseModel):
    setup: str
    start: datetime.datetime
    end: datetime.datetime
    reason: str | None = None


@prose_errors
@kante.pydantic_input(
    CreateSetupBlockInputModel,
    description="Block a setup for a time: maintenance, a service visit, another facility's booking",
)
class CreateSetupBlockInput:
    setup: strawberry.ID
    start: datetime.datetime
    end: datetime.datetime
    reason: str | None = strawberry.field(default=None, description="Why it is blocked")


def create_setup_block(info: Info, input: CreateSetupBlockInput) -> types.SetupBlock:
    """Block a setup for a time."""
    model = input.to_pydantic()
    if model.end <= model.start:
        raise ValueError("A block ends after it starts")
    ctx = CreationContext.from_info(info)
    block = models.SetupBlock.objects.create(
        organization=ctx.organization,
        setup=get_for_org(models.Setup, info, id=model.setup),
        start=model.start,
        end=model.end,
        reason=(model.reason or "").strip() or None,
        creator=ctx.user,
    )
    return cast(types.SetupBlock, block)


class DeleteSetupBlockInputModel(BaseModel):
    id: str


@kante.pydantic_input(DeleteSetupBlockInputModel, description="Unblock a setup")
class DeleteSetupBlockInput:
    id: strawberry.ID = strawberry.field(description="The block to take away")


delete_setup_block = make_delete(models.SetupBlock, DeleteSetupBlockInput)


class MergePartsInputModel(BaseModel):
    into: str
    parts: list[str]


@kante.pydantic_input(
    MergePartsInputModel,
    description="Input for merging parts found to be one piece of hardware",
)
class MergePartsInput:
    """Input for merging parts."""

    into: strawberry.ID = strawberry.field(
        description="The part that stays; if it was merged itself, the one it joined"
    )
    parts: list[strawberry.ID] = strawberry.field(
        description="The parts that join it, with any merged into them. Their keys stay, so a key seen again lands on it"
    )


def merge_parts(info: Info, input: MergePartsInput) -> types.Part:
    """Make parts aliases of one; keys, instruments and refs stay."""
    model = input.to_pydantic()
    return cast(
        types.Part,
        instrument_logic.merge_parts(
            get_for_org(models.Part, info, id=model.into),
            [get_for_org(models.Part, info, id=part) for part in model.parts],
        ),
    )


class UnmergePartInputModel(BaseModel):
    id: str


@kante.pydantic_input(
    UnmergePartInputModel,
    description="Input for taking a part out of the one it was merged into",
)
class UnmergePartInput:
    """Input for unmerging a part."""

    id: strawberry.ID = strawberry.field(description="The merged part")


def unmerge_part(info: Info, input: UnmergePartInput) -> types.Part:
    """Let a merged part stand for itself again."""
    part = get_for_org(models.Part, info, id=input.to_pydantic().id)
    part.alias = None
    part.save(update_fields=["alias"])
    return cast(types.Part, part)


@strawberry.input(description="Make a space a setup's own frame: its stage, its bore")
class BindSetupFrameInput:
    setup: strawberry.ID
    frame: strawberry.ID = strawberry.field(description="The coordinate system")


def bind_setup_frame(info: Info, input: BindSetupFrameInput) -> types.Setup:
    """A frame has one owner: a setup, a specimen or an atlas."""
    setup = get_for_org(models.Setup, info, id=input.setup)
    frame = get_for_org(models.CoordinateSystem, info, id=input.frame)
    with transaction.atomic():
        held = models.SetupFrame.objects.filter(frame=frame).first()
        if held is not None and held.setup_id != setup.pk:
            raise ValueError(f"'{frame.name}' is already the frame of another setup")
        # By relation name: core never imports the apps that own the others.
        if models.CoordinateSystem.objects.filter(
            pk=frame.pk, specimen_frame__isnull=False
        ).exists():
            raise ValueError(f"'{frame.name}' is a specimen's frame")
        if models.CoordinateSystem.objects.filter(
            pk=frame.pk, atlases__isnull=False
        ).exists():
            raise ValueError(f"'{frame.name}' is an atlas frame")
        if held is None:
            models.SetupFrame.objects.create(setup=setup, frame=frame)
    return cast(types.Setup, setup)


@strawberry.input(description="Make a space no longer a setup's frame")
class UnbindSetupFrameInput:
    frame: strawberry.ID


def unbind_setup_frame(info: Info, input: UnbindSetupFrameInput) -> types.Setup:
    held = models.SetupFrame.objects.select_related("setup").get(
        frame=get_for_org(models.CoordinateSystem, info, id=input.frame)
    )
    held.delete()
    return cast(types.Setup, held.setup)
