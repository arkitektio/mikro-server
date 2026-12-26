"""What an amplifier held, as a recording says it."""

from __future__ import annotations

from enum import Enum

import strawberry


@strawberry.enum(
    description="Which quantity the amplifier controlled: the potential (voltage clamp), the current (current clamp), or nothing at all (I=0)"
)
class ClampMode(str, Enum):
    """Which quantity the amplifier controlled."""

    VOLTAGE_CLAMP = "VOLTAGE_CLAMP"
    CURRENT_CLAMP = "CURRENT_CLAMP"
    ZERO_CURRENT = "ZERO_CURRENT"
