"""What a CT dataset was recorded with: the scanner, and how it moved.

Tube voltage, tilt and pitch are no parts: the recording says what they were, over the dataset's
axes. How the volume was calculated from its views is a RECONSTRUCTION around them.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict

from ctkit.hardware import CtHardwareModel, HardwareKind
from ctkit.models import AcquisitionKind


class CtRecordingModel(BaseModel):
    """A CT scanner, and how it moved."""

    model_config = ConfigDict(extra="forbid")

    hardware: CtHardwareModel
    acquisition: AcquisitionKind | None = None
    contrast_agent: str | None = None

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id settings can be of, and what it is."""
        for part in self.hardware.components:
            yield part.id, part.kind

    def listening(self) -> Iterator[str]:
        """The parts that can make data."""
        for part in self.hardware.components:
            if part.kind == HardwareKind.DETECTOR:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names: none."""
        yield from ()
