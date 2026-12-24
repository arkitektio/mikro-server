"""What a dataset was recorded with: a union of the instruments we know how to describe.

Whatever the instrument, the recording is about its parts by id. :class:`Instrument` is all the
recording knows of it: what each id is, what a setting may name, what can have made data, and
which of the dataset's axes it names.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterable, Iterator
from enum import Enum
from typing import Annotated, Any, ClassVar, Literal

import strawberry
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from ctkit.recorded import CtRecordingModel
from devicekit.models import DetectorMode
from emkit.hardware import DetectorModel
from emkit.recorded import EmRecordingModel
from mrkit.hardware import CoilModel, CustomHardwareModel, GradientModel
from mrkit.recorded import MrRecordingModel
from mrkit.train import Preparation
from optikit.path import Camera, Changer, Detector, LightPathModel, said
from recordkit.blocks import Hold, HoldRole
from recordkit.claims import ClaimKind
from recordkit.route import detectors
from recordkit.settings import MODE, SLOT
from rigkit.recorded import RigRecordingModel


@strawberry.enum(
    description="What sort of instrument recorded a dataset. LIGHT_PATH: A microscope, as what its light went through. MR: A magnetic resonance scanner. EM: An electron microscope. CT: An X-ray computed tomography scanner. RIG: An electrophysiology rig"
)
class InstrumentKind(str, Enum):
    LIGHT_PATH = "LIGHT_PATH"
    MR = "MR"
    EM = "EM"
    CT = "CT"
    RIG = "RIG"


class Instrument(BaseModel, ABC):
    """A member of the union: a `kind`, and the one field holding the instrument."""

    model_config = ConfigDict(extra="forbid")

    #: The field that holds it.
    holder: ClassVar[str]

    @property
    def held(self) -> Any:  # noqa: ANN401 -- each member's own model
        """The instrument itself."""
        return getattr(self, self.holder)

    @property
    def held_as(self) -> InstrumentKind:
        """Its kind."""
        return next(k for k, m in INSTRUMENT_MEMBERS.items() if isinstance(self, m))

    @abstractmethod
    def named(self) -> Iterable[tuple[str, str]]:
        """Every id settings can be of, and their kind."""

    @abstractmethod
    def listening(self) -> frozenset[str]:
        """The parts that can make data."""

    def axes(self) -> Iterable[str]:
        """The axes of the dataset it names."""
        return ()

    @property
    def centred(self) -> bool:
        """Whether the `at` of what has a duration says its middle, as for pulses and echoes."""
        return False

    def choices(self) -> dict[str, dict[str, frozenset[str]]]:
        """What a part's setting may name, by the part's id and the setting."""
        return {}

    def refuse(self, hold: Hold) -> str | None:
        """Why it cannot have done a hold; None when it can, or nobody said it cannot."""
        if hold.role is not None and hold.role in PULSES:
            return (
                f"{hold.role.value} is what an MR scanner's pulse or gradient was for."
            )
        return None

    @model_validator(mode="after")
    def _ids_are_unique(self) -> "Instrument":
        ids = [part for part, _ in self.named()]
        twice = sorted({part for part in ids if ids.count(part) > 1})
        if twice:
            raise ValueError(f"A part is named by its id, but {twice} repeat.")
        return self


def _modes(modes: Iterable[DetectorMode] | None) -> dict[str, frozenset[str]]:
    """What a detector's `mode` may say; anything, when nobody said what it can do."""
    return {MODE: frozenset(mode.value for mode in modes)} if modes else {}


class LightPathInstrument(Instrument):
    """A microscope."""

    holder = "light_path"

    kind: Literal[InstrumentKind.LIGHT_PATH] = InstrumentKind.LIGHT_PATH
    light_path: LightPathModel

    def named(self) -> Iterator[tuple[str, str]]:
        """Every element, the ones a changer holds included."""
        for element in self.light_path.walk():
            yield element.id, element.kind.value

    def listening(self) -> frozenset[str]:
        """The detectors."""
        return detectors(self.light_path)

    def choices(self) -> dict[str, dict[str, frozenset[str]]]:
        """The slots of each changer, and the modes of each detector."""
        named: dict[str, dict[str, frozenset[str]]] = {}
        for element in self.light_path.walk():
            if isinstance(element, Changer) and element.slots is not None:
                named[element.id] = {
                    SLOT: frozenset(slot.name for slot in element.slots)
                }
            elif isinstance(element, Camera | Detector) and element.nominal is not None:
                named[element.id] = _modes(element.nominal.modes)
        return named


#: What only an MR scanner holds something for.
PULSES = frozenset(
    {
        HoldRole.REFOCUSING,
        HoldRole.BLOOD_SUPPRESSION,
        HoldRole.DIFFUSION,
        HoldRole.FLOW_ENCODING,
        HoldRole.SPOILING,
        *(HoldRole(kind.value) for kind in Preparation),
    }
)

#: What the gradients do alone.
_BY_GRADIENTS = (HoldRole.DIFFUSION, HoldRole.FLOW_ENCODING)

#: A part no kind fits has the same kind of settings on every instrument.
_CUSTOM = "CUSTOM"


class _Machine(Instrument):
    """An instrument whose settings' kinds are its parts' kinds, prefixed by its own."""

    def named(self) -> Iterator[tuple[str, str]]:
        prefix = self.holder.upper()
        for part, kind in self.held.named():
            name = getattr(kind, "value", kind)
            yield part, name if name == _CUSTOM else f"{prefix}_{name}"

    def listening(self) -> frozenset[str]:
        return frozenset(self.held.listening())

    def axes(self) -> Iterable[str]:
        return self.held.axes()


class MrInstrument(_Machine):
    """An MR scanner."""

    holder = "mr"

    kind: Literal[InstrumentKind.MR] = InstrumentKind.MR
    mr: MrRecordingModel

    @property
    def centred(self) -> bool:
        """TE is the middle of an echo, and TI that of an inversion."""
        return True

    def refuse(self, hold: Hold) -> str | None:
        """A pulse needs a coil that transmits, a diffusion or flow weighting the gradients."""
        parts = {part.id: part for part in self.mr.hardware.components}
        held = [parts.get(settings.part) for settings in hold.settings]
        pulsed = hold.role is not None and hold.role not in _BY_GRADIENTS
        tipped = [one for one in hold.stated if one.kind is ClaimKind.FLIP_ANGLE]
        for settings, part in zip(hold.settings, held, strict=True):
            if isinstance(part, CoilModel) and part.transmits is False:
                drove = "voltage" in settings.values()
                if pulsed or drove or any(c.part in (None, part.id) for c in tipped):
                    return f"{part.id!r} does not transmit."
        if hold.role is None:
            return None
        if hold.role not in PULSES and hold.role is not HoldRole.EXCITATION:
            return f"{hold.role.value} is what light was for."
        doing: tuple[type, ...] = (CoilModel, CustomHardwareModel)
        what = "a coil"
        if hold.role in _BY_GRADIENTS:
            doing, what = (GradientModel, CustomHardwareModel), "the gradients"
        elif hold.role is HoldRole.SPOILING:
            doing, what = (*doing, GradientModel), "a coil or the gradients"
        if any(isinstance(part, doing) for part in held):
            return None
        return f"{hold.role.value} is done by {what}, not by {hold.parts()}."


class EmInstrument(_Machine):
    """An electron microscope."""

    holder = "em"

    kind: Literal[InstrumentKind.EM] = InstrumentKind.EM
    em: EmRecordingModel

    def choices(self) -> dict[str, dict[str, frozenset[str]]]:
        """The modes of each detector."""
        return {
            part.id: _modes(part.modes)
            for part in self.em.hardware.components
            if isinstance(part, DetectorModel)
        }


class CtInstrument(_Machine):
    """A CT scanner."""

    holder = "ct"

    kind: Literal[InstrumentKind.CT] = InstrumentKind.CT
    ct: CtRecordingModel


class RigInstrument(_Machine):
    """An electrophysiology rig."""

    holder = "rig"

    kind: Literal[InstrumentKind.RIG] = InstrumentKind.RIG
    rig: RigRecordingModel


#: Each kind's strict member, by its kind.
INSTRUMENT_MEMBERS: dict[InstrumentKind, type[Instrument]] = {
    InstrumentKind.LIGHT_PATH: LightPathInstrument,
    InstrumentKind.MR: MrInstrument,
    InstrumentKind.EM: EmInstrument,
    InstrumentKind.CT: CtInstrument,
    InstrumentKind.RIG: RigInstrument,
}


def stored_instrument(kind: str, content: Any) -> Instrument:  # noqa: ANN401 -- stored JSON
    """The member a recording was stored as."""
    member = INSTRUMENT_MEMBERS[InstrumentKind(kind)]
    return member.model_validate({"kind": kind, member.holder: content})


#: As sent: flat GraphQL inputs, read into the strict members.
RecordedWith = Annotated[
    LightPathInstrument | MrInstrument | EmInstrument | CtInstrument | RigInstrument,
    Field(discriminator="kind"),
]
RecordedWithSent = Annotated[RecordedWith, BeforeValidator(said)]
