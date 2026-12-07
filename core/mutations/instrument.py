"""Store an instrument by its content."""

from kante.types import Info

from core import types
from core.creation import CreationContext
from core.logic import instrument as instrument_logic
from lightpath.inputs.types import InstrumentInput


def ensure_instrument(info: Info, input: InstrumentInput) -> types.Instrument:
    """The stored instrument with this content: the existing one, or a new one."""
    ctx = CreationContext.from_info(info)
    return instrument_logic.ensure_instrument(
        ctx.organization, input.to_pydantic().to_graph(), ctx.user
    )
