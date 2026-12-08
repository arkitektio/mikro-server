"""Store an instrument by its content, and name it."""

import kante
import strawberry
from kante.types import Info
from pydantic import BaseModel

from core import models, types
from core.creation import CreationContext
from core.logic import instrument as instrument_logic
from core.scoping import get_for_org
from lightpath.inputs.types import InstrumentInput


def ensure_instrument(info: Info, input: InstrumentInput) -> types.Instrument:
    """The stored instrument with this content: the existing one, or a new one."""
    ctx = CreationContext.from_info(info)
    return instrument_logic.ensure_instrument(
        ctx.organization, input.to_pydantic().to_graph(), ctx.user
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
    return instrument
