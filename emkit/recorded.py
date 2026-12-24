"""What an electron microscope dataset was recorded with: the column.

Voltage, defocus, tilt and dose are no parts: the recording says what they were, over the dataset's
axes. Nor is the specimen: what `measures` the dataset says what it was. The parts stand in the order
the beam meets them.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict

from emkit.hardware import EmHardwareModel, HardwareKind
from emkit.models import Mode


class EmRecordingModel(BaseModel):
    """An electron microscope, and how its beam met the specimen."""

    model_config = ConfigDict(extra="forbid")

    hardware: EmHardwareModel
    mode: Mode | None = None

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
