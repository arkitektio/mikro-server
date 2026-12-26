"""How a CT scan was driven, as a recording's acquisition says it."""

from __future__ import annotations

from enum import Enum

import strawberry


@strawberry.enum(
    name="CtAcquisitionKind",
    description="How the gantry and table moved during the scan, as DICOM `AcquisitionType` (0018,9302) names it",
)
class AcquisitionKind(str, Enum):
    """DICOM (0018,9302)."""

    SEQUENCED = "SEQUENCED"
    SPIRAL = "SPIRAL"
    CONSTANT_ANGLE = "CONSTANT_ANGLE"
    STATIONARY = "STATIONARY"
    FREE = "FREE"
