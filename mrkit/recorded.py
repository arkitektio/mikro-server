"""What an MR dataset was recorded with: the scanner's parts.

What was played is no part of it: a pulse is a hold of the transmit coil, a diffusion weighting one
of the gradients and an echo a read of the receive coil. The recording says when each was, and what
for; how the image was calculated from the echoes is a RECONSTRUCTION around them.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict

from mrkit.hardware import CoilModel, MrHardwareModel


class MrRecordingModel(BaseModel):
    """An MR scanner."""

    model_config = ConfigDict(extra="forbid")

    hardware: MrHardwareModel
    contrast_agent: str | None = None

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id settings can be of, and what it is."""
        for part in self.hardware.components:
            yield part.id, part.kind

    def listening(self) -> Iterator[str]:
        """What can have made data: a coil that receives."""
        for part in self.hardware.components:
            if isinstance(part, CoilModel) and part.receives is not False:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names: none."""
        yield from ()
