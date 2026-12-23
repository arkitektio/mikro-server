"""What an electron microscope dataset was recorded with: the column, and what was in it.

Voltage, defocus, tilt and dose are settings: a fact says what they were, over the dataset's
axes. The parts stand in the order the beam meets them.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict, Field

from emkit.hardware import EmHardwareModel, HardwareKind
from emkit.models import Mode, RemovalMethod


class EmSpecimenModel(BaseModel):
    """What was imaged, and how a volume of it was cut."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    label: str | None = None
    sectioning: RemovalMethod | None = None


class EmRecordingModel(BaseModel):
    """An electron microscope, how its beam met the specimen, and the specimen."""

    model_config = ConfigDict(extra="forbid")

    hardware: EmHardwareModel
    mode: Mode | None = None
    specimen: EmSpecimenModel | None = None

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id a fact can be about, and what it is."""
        for part in self.hardware.components:
            yield part.id, part.kind
        if self.specimen is not None:
            yield self.specimen.id, "SPECIMEN"

    def listening(self) -> Iterator[str]:
        """The parts that can have recorded a position."""
        for part in self.hardware.components:
            if part.kind == HardwareKind.DETECTOR:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names: none."""
        yield from ()
