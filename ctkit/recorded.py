"""What a CT dataset was recorded with: the scanner, how it moved, and how the volume was made.

Tube voltage, tilt, pitch and kernel are settings: a fact says what they were, over the
dataset's axes.
"""

from collections.abc import Iterator
from enum import Enum

import strawberry
from pydantic import BaseModel, ConfigDict, Field

from ctkit.hardware import CtHardwareModel, HardwareKind
from ctkit.models import AcquisitionKind


@strawberry.enum(
    name="CtReconstructionMethod",
    description="How a volume was computed from its projections, as DICOM (0018,9315) names it",
)
class ReconstructionMethod(str, Enum):
    FILTERED_BACK_PROJECTION = "FILTERED_BACK_PROJECTION"
    ITERATIVE = "ITERATIVE"


class CtReconstructionModel(BaseModel):
    """How the volume was computed. Left out for data that still is projections."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    method: ReconstructionMethod | None = None


class CtRecordingModel(BaseModel):
    """A CT scanner, how it moved, and the reconstruction."""

    model_config = ConfigDict(extra="forbid")

    hardware: CtHardwareModel
    acquisition: AcquisitionKind | None = None
    contrast_agent: str | None = None
    reconstruction: CtReconstructionModel | None = None

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id a fact can be about, and what it is."""
        for part in self.hardware.components:
            yield part.id, part.kind
        if self.reconstruction is not None:
            yield self.reconstruction.id, "RECONSTRUCTION"

    def listening(self) -> Iterator[str]:
        """The parts that can have recorded a position."""
        for part in self.hardware.components:
            if part.kind == HardwareKind.DETECTOR:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names: none."""
        yield from ()
