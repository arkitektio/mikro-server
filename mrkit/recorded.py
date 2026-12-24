"""What an MR dataset was recorded with: the scanner's parts, and which sequence it played.

What was played is no part of it: a pulse is a hold of the transmit coil, a diffusion weighting one
of the gradients and an echo a read of the receive coil. The recording says when each was, and what
for. TE is when the read was, TI how long before the excitation an inversion was.
"""

from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mrkit.hardware import CoilModel, MrHardwareModel
from mrkit.models import AcquisitionKind, EncodingAxisModel, ScanningSequence
from mrkit.nucleus import Nucleus
from mrkit.train import Preparation, SteadyState, Trajectory


class MrSequenceModel(BaseModel):
    """Which sequence was played, and how the image was encoded."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str | None = None
    families: list[ScanningSequence] = Field(default_factory=list)
    acquisition: AcquisitionKind | None = None
    phase_encoding: EncodingAxisModel | None = None
    slice_encoding: EncodingAxisModel | None = None
    nucleus: Nucleus | None = None
    steady_state: SteadyState | None = None
    trajectory: Trajectory | None = None
    partial_fourier: bool | None = None  # None: not stated
    #: Said not to have been used. One that is neither here nor held is simply not stated.
    without: list[Preparation] = Field(default_factory=list)


class MrRecordingModel(BaseModel):
    """A scanner, and the sequence it played. Either may be all that is known."""

    model_config = ConfigDict(extra="forbid")

    hardware: MrHardwareModel | None = None
    sequence: MrSequenceModel | None = None

    @model_validator(mode="after")
    def _something_is_known(self) -> "MrRecordingModel":
        if self.hardware is None and self.sequence is None:
            raise ValueError(
                "Say what the MR data was recorded with: its `hardware`, its `sequence` or both."
            )
        return self

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id settings can be of, and what it is."""
        for part in self.hardware.components if self.hardware else []:
            yield part.id, part.kind
        if self.sequence is not None:
            yield self.sequence.id, "SEQUENCE"

    def listening(self) -> Iterator[str]:
        """What can have made data: a coil that receives."""
        for part in self.hardware.components if self.hardware else []:
            if isinstance(part, CoilModel) and part.receives is not False:
                yield part.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names."""
        for encoding in (
            (self.sequence.phase_encoding, self.sequence.slice_encoding)
            if self.sequence
            else ()
        ):
            if encoding is not None:
                yield encoding.axis
