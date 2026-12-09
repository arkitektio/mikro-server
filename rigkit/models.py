"""Pydantic models of a recorded rig state.

Anchored like any spoke: ``{}`` is the whole recording, ``{"c": 1}`` the headstage
behind channel 1, ``{"sweep": 12}`` one sweep (a drifting series resistance).
"""

from __future__ import annotations

from enum import Enum

import strawberry
from pydantic import Field, model_validator

from devicekit.models import (
    DeviceStateModel,
    InstrumentStateInputMixin,
    InstrumentStateModel,
)
from kanne_server import quantities


@strawberry.enum(
    description="Which quantity the amplifier controlled: the potential (voltage clamp), the current (current clamp), or nothing at all (I=0)"
)
class ClampMode(str, Enum):
    """Which quantity the amplifier controlled."""

    VOLTAGE_CLAMP = "VOLTAGE_CLAMP"
    CURRENT_CLAMP = "CURRENT_CLAMP"
    ZERO_CURRENT = "ZERO_CURRENT"


class RigStateModel(InstrumentStateModel):
    """The recorded rig state pinned to a coordinate anchor."""

    mode: ClampMode | None = None
    holding_potential: quantities.ElectricPotential | None = None
    holding_current: quantities.ElectricCurrent | None = None
    series_resistance: quantities.ElectricalResistance | None = None
    membrane_capacitance: quantities.Capacitance | None = None
    temperature: quantities.Temperature | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _holding_level_matches_mode(self) -> RigStateModel:
        # The holding level is the level of what was clamped; the other one contradicts `mode`.
        if self.mode == ClampMode.VOLTAGE_CLAMP and self.holding_current is not None:
            raise ValueError(
                "A voltage clamp holds a potential, so `holdingCurrent` contradicts `mode: VOLTAGE_CLAMP`. State `holdingPotential`, or record the mode as CURRENT_CLAMP."
            )
        if self.mode == ClampMode.CURRENT_CLAMP and self.holding_potential is not None:
            raise ValueError(
                "A current clamp holds a current, so `holdingPotential` contradicts `mode: CURRENT_CLAMP`. State `holdingCurrent`, or record the mode as VOLTAGE_CLAMP."
            )
        if self.mode == ClampMode.ZERO_CURRENT and (
            self.holding_current is not None or self.holding_potential is not None
        ):
            raise ValueError(
                "`mode: ZERO_CURRENT` (I=0) holds nothing, so it takes neither `holdingCurrent` nor `holdingPotential`."
            )
        return self


class RigStateInputModel(InstrumentStateInputMixin, RigStateModel):
    """A state as sent: its instrument by ref, or inline to be stored by its content."""
