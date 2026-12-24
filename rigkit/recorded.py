"""What an electrophysiology dataset was recorded with: the rig's parts and their wiring.

Clamp mode, the level a cell was held at and the bath's temperature are no parts: the recording
says what they were, over the dataset's axes. What an amplifier measured of the cell -- its
series resistance, its membrane's capacitance -- is a claim.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict

from rigkit.hardware import HardwareKind, RigHardwareModel

#: What can have made a trace: whichever of them a file knows.
_LISTENING = (HardwareKind.ELECTRODE, HardwareKind.HEADSTAGE, HardwareKind.AMPLIFIER)


class RigRecordingModel(BaseModel):
    """An electrophysiology rig."""

    model_config = ConfigDict(extra="forbid")

    hardware: RigHardwareModel

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id settings can be of, and what it is."""
        for part in self.hardware.components:
            yield part.id, part.kind

    def listening(self) -> Iterator[str]:
        """The parts that can make data."""
        for part in self.hardware.components:
            if part.kind in _LISTENING:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names: none."""
        yield from ()
