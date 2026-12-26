"""How an electron microscope is used, and the units its parts are measured in."""

from __future__ import annotations

from enum import Enum
from typing import Annotated

import strawberry

from devicekit.models import (
    measuring,
)
from kanne_server import quantities

Energy = Annotated[quantities.GenericQuantity | None, measuring("20 eV")]
Pressure = Annotated[quantities.GenericQuantity | None, measuring("1e-5 Pa")]


@strawberry.enum(
    name="EmMode",
    description="How the beam meets the specimen: TEM floods it, STEM scans a probe and reads what passes through, SEM scans a probe and reads what comes back",
)
class Mode(str, Enum):
    TEM = "TEM"
    STEM = "STEM"
    SEM = "SEM"


@strawberry.enum(
    name="EmSignal",
    description="What a detector heard. The angles a STEM image was collected between tell bright field from dark field",
)
class Signal(str, Enum):
    TRANSMITTED = "TRANSMITTED"
    BRIGHT_FIELD = "BRIGHT_FIELD"
    DARK_FIELD = "DARK_FIELD"
    HIGH_ANGLE_DARK_FIELD = "HIGH_ANGLE_DARK_FIELD"
    DIFFRACTION = "DIFFRACTION"
    ENERGY_LOSS = "ENERGY_LOSS"
    SECONDARY = "SECONDARY"
    BACKSCATTERED = "BACKSCATTERED"
    XRAY = "XRAY"
    CATHODOLUMINESCENCE = "CATHODOLUMINESCENCE"
    SPECIMEN_CURRENT = "SPECIMEN_CURRENT"
