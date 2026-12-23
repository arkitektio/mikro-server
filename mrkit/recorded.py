"""What an MR dataset was recorded with: the scanner, and the sequence it played.

The sequence says which steps there were, not when or how strong: each step and the sequence
itself have an id, and the recording says when it was played and how it was set. TE is when a
READ was, TI how long before the excitation a PREPARE was.
"""

from collections.abc import Iterator
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, model_validator

from mrkit.hardware import CoilModel, MrHardwareModel
from mrkit.models import AcquisitionKind, EncodingAxisModel, ScanningSequence
from mrkit.nucleus import Nucleus
from mrkit.train import (
    Preparation,
    Spoiling,
    SteadyState,
    StepKind,
    Trajectory,
)


class PlayedStepModel(BaseModel):
    """What every step says: its id, what did it, and whether anyone stated it."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    component: str | None = None
    inferred: bool = False


class PreparePlayed(PlayedStepModel):
    kind: Literal[StepKind.PREPARE] = StepKind.PREPARE
    preparation: Preparation


class ExcitePlayed(PlayedStepModel):
    kind: Literal[StepKind.EXCITE] = StepKind.EXCITE


class RefocusPlayed(PlayedStepModel):
    kind: Literal[StepKind.REFOCUS] = StepKind.REFOCUS


class DiffusePlayed(PlayedStepModel):
    kind: Literal[StepKind.DIFFUSE] = StepKind.DIFFUSE


class ReadPlayed(PlayedStepModel):
    kind: Literal[StepKind.READ] = StepKind.READ
    trajectory: Trajectory | None = None
    partial_fourier: bool | None = None  # None: not stated


class SpoilPlayed(PlayedStepModel):
    kind: Literal[StepKind.SPOIL] = StepKind.SPOIL
    spoiling: Spoiling | None = None


#: Every step kind and its model.
PLAYED_MEMBERS: dict[str, type[PlayedStepModel]] = {
    StepKind.PREPARE.value: PreparePlayed,
    StepKind.EXCITE.value: ExcitePlayed,
    StepKind.REFOCUS.value: RefocusPlayed,
    StepKind.DIFFUSE.value: DiffusePlayed,
    StepKind.READ.value: ReadPlayed,
    StepKind.SPOIL.value: SpoilPlayed,
}

PlayedStep = Annotated[
    PreparePlayed
    | ExcitePlayed
    | RefocusPlayed
    | DiffusePlayed
    | ReadPlayed
    | SpoilPlayed,
    Discriminator("kind"),
]


class MrSequenceModel(BaseModel):
    """One repetition of what was played, in order, and how the image was encoded."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    name: str | None = None
    families: list[ScanningSequence] = Field(default_factory=list)
    acquisition: AcquisitionKind | None = None
    phase_encoding: EncodingAxisModel | None = None
    slice_encoding: EncodingAxisModel | None = None
    nucleus: Nucleus | None = None
    steady_state: SteadyState | None = None
    #: Said not to have been used. A preparation in neither list is simply not stated.
    without: list[Preparation] = Field(default_factory=list)
    steps: list[PlayedStep] = Field(default_factory=list)

    @model_validator(mode="after")
    def _not_both(self) -> "MrSequenceModel":
        prepared = {s.preparation for s in self.steps if isinstance(s, PreparePlayed)}
        both = sorted(kind.value for kind in prepared.intersection(self.without))
        if both:
            raise ValueError(
                f"{', '.join(both)} is both a step of the sequence and in `without`."
            )
        return self


class MrRecordingModel(BaseModel):
    """A scanner and the sequence it played. Either may be all that is known."""

    model_config = ConfigDict(extra="forbid")

    hardware: MrHardwareModel | None = None
    sequence: MrSequenceModel | None = None

    @model_validator(mode="after")
    def _parts_that_can_be(self) -> "MrRecordingModel":
        if self.hardware is None and self.sequence is None:
            raise ValueError(
                "Say what the MR data was recorded with: its `hardware`, its `sequence` or both."
            )
        for step in self.sequence.steps if self.sequence else []:
            if step.component is None:
                continue
            kind = StepKind(getattr(step, "kind", None)).value
            if self.hardware is None or not self.hardware.component(step.component):
                raise ValueError(
                    f"The {kind} step {step.id!r} names component {step.component!r}, which the `hardware` does not have."
                )
            why = self.hardware.refuse(step.component, StepKind(kind))
            if why is not None:
                raise ValueError(
                    f"Component {step.component!r} cannot have done the {kind} step {step.id!r}: {why}."
                )
        return self

    def named(self) -> Iterator[tuple[str, str]]:
        """Every id settings can be of, and what it is."""
        for part in self.hardware.components if self.hardware else []:
            yield part.id, part.kind
        if self.sequence is not None:
            yield self.sequence.id, "SEQUENCE"
            for step in self.sequence.steps:
                yield step.id, StepKind(getattr(step, "kind", None)).value

    def listening(self) -> Iterator[str]:
        """What can have made data: a readout of the sequence, or a coil that receives."""
        for part in self.hardware.components if self.hardware else []:
            if isinstance(part, CoilModel) and part.receives is not False:
                yield part.id
        for step in self.sequence.steps if self.sequence else []:
            if isinstance(step, ReadPlayed):
                yield step.id

    def axes(self) -> Iterator[str]:
        """The axes of the dataset it names."""
        for encoding in (
            (self.sequence.phase_encoding, self.sequence.slice_encoding)
            if self.sequence
            else ()
        ):
            if encoding is not None:
                yield encoding.axis
