"""Ask how a lens would be shown, without showing it."""

import strawberry
from kante.types import Info

from core import models
from core.scoping import get_for_org
from visualization import logic
from visualization.types import VisualizationKind, VisualizationOption


def visualization_options(info: Info, lens: strawberry.ID) -> list[VisualizationOption]:
    """Every space a lens could be shown in, its own first, with the one autoVisualize takes marked."""
    found = get_for_org(models.Lens, info, id=lens)
    options = logic.options_for_lens(found)
    chosen = logic.choose(options)
    return [
        VisualizationOption(
            world=option.world,  # type: ignore[arg-type]
            kind=VisualizationKind(option.kind) if option.kind else None,
            reason=option.reason,
            own=option.own,
            chosen=option is chosen,
        )
        for option in options
    ]
