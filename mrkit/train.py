"""The pulse train: what was done to the spins, in order.

An MR scanner's pendant to a light path. A light path orders its parts in space, because
light runs through them; here nothing runs from source to detector, and the order in time is
what makes the contrast. Times count from the centre of the first excitation, so an inversion
is before zero, TI is the gap to it, and TE is where the readout sits.

What repeats is stated once: the train is one repetition, and TR is the state's
``repetition_time``. A step the header does not state but a reader can tell (a spin echo has a
refocusing pulse) is marked ``inferred``. Exact waveforms are a linked Pulseq file.
"""

from enum import Enum
from typing import Annotated, Literal

import strawberry
from pydantic import BaseModel, ConfigDict, Discriminator, Field, model_validator

from kanne_server import quantities


@strawberry.enum(
    name="MrStepKind",
    description="What a step of the pulse train does to the spins",
)
class StepKind(str, Enum):
    PREPARE = "PREPARE"
    EXCITE = "EXCITE"
    REFOCUS = "REFOCUS"
    DIFFUSE = "DIFFUSE"
    READ = "READ"
    SPOIL = "SPOIL"


@strawberry.enum(
    name="MrPreparation",
    description="How the magnetization was prepared before the excitation, as DICOM's MR Pulse Sequence and MR Modifier modules tell them apart",
)
class Preparation(str, Enum):
    INVERSION = "INVERSION"  # (0018,9009) InversionRecovery
    SATURATION_RECOVERY = "SATURATION_RECOVERY"  # (0018,9024)
    T2_PREPARATION = "T2_PREPARATION"  # (0018,9021)
    FAT_SUPPRESSION = "FAT_SUPPRESSION"  # (0018,9025) SpectrallySelectedSuppression
    WATER_SUPPRESSION = "WATER_SUPPRESSION"  # (0018,9025)
    MAGNETIZATION_TRANSFER = "MAGNETIZATION_TRANSFER"  # (0018,9020)
    SPATIAL_SATURATION = "SPATIAL_SATURATION"  # (0018,9028) SpatialPresaturation
    TAGGING = "TAGGING"  # (0018,9019)
    LABELLING = "LABELLING"  # (0018,9250) ArterialSpinLabelingContrast


@strawberry.enum(
    name="MrTrajectory",
    description="The path the readout took through k-space, as DICOM (0018,9032) names it",
)
class Trajectory(str, Enum):
    RECTILINEAR = "RECTILINEAR"
    RADIAL = "RADIAL"
    SPIRAL = "SPIRAL"


@strawberry.enum(
    name="MrSpoiling",
    description="How left-over transverse magnetization was destroyed, as DICOM (0018,9016) names it",
)
class Spoiling(str, Enum):
    RF = "RF"
    GRADIENT = "GRADIENT"
    RF_AND_GRADIENT = "RF_AND_GRADIENT"


@strawberry.enum(
    name="MrSteadyState",
    description="Which magnetization a rapid sequence held in a steady state, as DICOM (0018,9017) names it",
)
class SteadyState(str, Enum):
    FREE_PRECESSION = "FREE_PRECESSION"
    TRANSVERSE = "TRANSVERSE"
    TIME_REVERSED = "TIME_REVERSED"
    LONGITUDINAL = "LONGITUDINAL"


class StepBaseModel(BaseModel):
    """What every step says: when, for how long, by what, and whether anyone stated it."""

    model_config = ConfigDict(extra="forbid")

    at: quantities.Duration | None = None  # its centre; a readout's is its echo
    duration: quantities.Duration | None = None
    component: str | None = None
    inferred: bool = False


class PrepareStepModel(StepBaseModel):
    kind: Literal[StepKind.PREPARE] = StepKind.PREPARE
    preparation: Preparation
    flip_angle: quantities.Angle | None = None


class ExciteStepModel(StepBaseModel):
    kind: Literal[StepKind.EXCITE] = StepKind.EXCITE
    flip_angle: quantities.Angle | None = None
    variable_flip_angle: bool | None = None
    thickness: quantities.Length | None = None


class RefocusStepModel(StepBaseModel):
    kind: Literal[StepKind.REFOCUS] = StepKind.REFOCUS
    flip_angle: quantities.Angle | None = None


class DiffuseStepModel(StepBaseModel):
    """The diffusion gradients' timing. How strong and which way is the state's `diffusion`, per volume."""

    kind: Literal[StepKind.DIFFUSE] = StepKind.DIFFUSE
    gradient_duration: quantities.Duration | None = None
    gradient_separation: quantities.Duration | None = None


class ReadStepModel(StepBaseModel):
    kind: Literal[StepKind.READ] = StepKind.READ
    trajectory: Trajectory | None = None
    pixel_bandwidth: quantities.Frequency | None = None
    echo_train_length: int | None = Field(None, ge=1)
    partial_fourier: bool | None = None
    partial_fourier_fraction: float | None = Field(None, ge=0.5, le=1)


class SpoilStepModel(StepBaseModel):
    kind: Literal[StepKind.SPOIL] = StepKind.SPOIL
    spoiling: Spoiling | None = None


#: Every step kind and its model: the union, its inputs and its GraphQL types all derive from it.
STEP_MEMBERS: dict[str, type[StepBaseModel]] = {
    StepKind.PREPARE.value: PrepareStepModel,
    StepKind.EXCITE.value: ExciteStepModel,
    StepKind.REFOCUS.value: RefocusStepModel,
    StepKind.DIFFUSE.value: DiffuseStepModel,
    StepKind.READ.value: ReadStepModel,
    StepKind.SPOIL.value: SpoilStepModel,
}

Step = Annotated[
    PrepareStepModel
    | ExciteStepModel
    | RefocusStepModel
    | DiffuseStepModel
    | ReadStepModel
    | SpoilStepModel,
    Discriminator("kind"),
]


class PulseTrainModel(BaseModel):
    """One repetition of the sequence, in the order it was played."""

    steps: list[Step] = Field(min_length=1)
    averages: float | None = Field(None, gt=0)
    steady_state: SteadyState | None = None
    #: Said not to have been used. A preparation in neither list is simply not stated.
    without: list[Preparation] = Field(default_factory=list)

    @model_validator(mode="after")
    def _runs_forward_from_the_excitation(self) -> "PulseTrainModel":
        timed = [step for step in self.steps if step.at is not None]
        for before, after in zip(timed, timed[1:], strict=False):
            if (after.at or 0) < (before.at or 0):
                raise ValueError(
                    f"The steps are in the order they were played, but the {after.kind.value} comes after the {before.kind.value} and is timed before it."
                )
        first = next(
            (step for step in self.steps if isinstance(step, ExciteStepModel)), None
        )
        if first is not None and first.at not in (None, 0):
            raise ValueError(
                "Times count from the centre of the first excitation, so its `at` is 0 or left out."
            )
        prepared = {
            step.preparation
            for step in self.steps
            if isinstance(step, PrepareStepModel)
        }
        both = sorted(kind.value for kind in prepared.intersection(self.without))
        if both:
            raise ValueError(
                f"{', '.join(both)} is both a step of the train and in `without`."
            )
        return self

    def echo_times(self) -> list[int]:
        """When each timed readout has its echo, in canonical duration units."""
        return [
            step.at
            for step in self.steps
            if isinstance(step, ReadStepModel) and step.at is not None
        ]

    def inversion_time(self) -> int | None:
        """The gap from the inversion to the excitation, when the inversion is timed."""
        for step in self.steps:
            if (
                isinstance(step, PrepareStepModel)
                and step.preparation == Preparation.INVERSION
                and step.at is not None
            ):
                return -step.at
        return None

    def flip_angle(self) -> int | None:
        """The first excitation's flip angle."""
        for step in self.steps:
            if isinstance(step, ExciteStepModel):
                return step.flip_angle
        return None
