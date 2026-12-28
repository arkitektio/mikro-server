"""What a CT or MR image was weighted by, at an anchor. Resolved off `core.logic.contrast.Contrast`."""

import strawberry

from core import enums
from kanne_server import scalars
from mrkit.contrast import Suppressed


@strawberry.type(
    description="What a CT or MR image was weighted by, and the settings that made it so. For MR it is calculated, with how soft tissue relaxes at 1.5 T and 3 T"
)
class Contrast:
    weighting: enums.ContrastWeighting | None = strawberry.field(
        description="What sets one tissue apart from another. Null: not clear, see `undecided`"
    )
    undecided: str | None = strawberry.field(
        description="Why `weighting` is not clear, for a person to read"
    )
    suppressed: list[Suppressed] = strawberry.field(
        description="(MR) What was left no signal of. T2 with FLUID suppressed is a FLAIR"
    )
    echo_time: scalars.Duration | None = strawberry.field(
        description="(MR) From the excitation to the echo: TE"
    )
    repetition_time: scalars.Duration | None = strawberry.field(
        description="(MR) From one excitation to the next: TR"
    )
    inversion_time: scalars.Duration | None = strawberry.field(
        description="(MR) From the inversion to the excitation: TI"
    )
    flip_angle: scalars.Angle | None = strawberry.field(
        description="(MR) How far the excitation tipped the magnetization"
    )
    b_value: scalars.GenericQuantity | None = strawberry.field(
        description="(MR) How strongly diffusion was weighted, e.g. '1000 s/mm**2'"
    )
    tube_voltage: scalars.ElectricPotential | None = strawberry.field(
        description="(CT) The X-ray tube's voltage"
    )
