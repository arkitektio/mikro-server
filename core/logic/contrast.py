"""What the values at an anchor were weighted by, worked out from how they were recorded.

Read off the recording each time and stored nowhere, so it is never out of date. `mrkit.contrast`
calculates; this finds the times, by what each pulse was for and never by what a scan was called.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from math import radians

from core import enums, models
from core.logic import recording as recording_logic
from kanne_server import scalars
from mrkit.contrast import Echo, Suppressed, Timing, nulled, weighting
from mrkit.nucleus import Nucleus
from recordkit.blocks import HoldRole, Loop, Placed
from recordkit.claims import CLAIMS, ClaimKind
from recordkit.parts import InstrumentElementKind as Kind
from recordkit.reading import HeldPart, Readout
from recordkit.settings import SETTINGS
from recordkit.values import Answer, Takes

_TIME = Takes(quantity=scalars.Duration)
_VOLTAGE = SETTINGS[Kind.XRAY_TUBE]["voltage"].takes
_FLIP = CLAIMS[ClaimKind.FLIP_ANGLE]
_B_VALUE = CLAIMS[ClaimKind.B_VALUE]

#: What changes the signal in ways that are not calculated.
_NOT_CALCULATED = frozenset(
    {
        HoldRole.SATURATION_RECOVERY,
        HoldRole.T2_PREPARATION,
        HoldRole.MAGNETIZATION_TRANSFER,
        HoldRole.TAGGING,
        HoldRole.LABELLING,
    }
)
_SUPPRESSES = {
    HoldRole.FAT_SUPPRESSION: Suppressed.FAT,
    HoldRole.WATER_SUPPRESSION: Suppressed.WATER,
}
#: As the converters spell DICOM's Scanning Sequence (0018,0020): a code, not a name.
_ECHOES = {"SPIN_ECHO": Echo.SPIN, "GRADIENT_RECALLED": Echo.GRADIENT}
#: And "spoiled" in its Sequence Variant (0018,0021).
_SPOILED = "SP"


_HOW_MUCH = (None, enums.ValueQuantity.SIGNAL, enums.ValueQuantity.MAGNITUDE)


@dataclass(frozen=True)
class Contrast:
    """Times, angle and voltage in the integer units their scalars are stored in."""

    weighting: enums.ContrastWeighting | None
    undecided: str | None = None
    suppressed: list[Suppressed] = field(default_factory=list)
    echo_time: int | None = None
    repetition_time: int | None = None
    inversion_time: int | None = None
    flip_angle: int | None = None
    b_value: str | None = None
    tube_voltage: int | None = None


def contrast_at(anchor: models.CoordinateAnchor) -> Contrast | None:
    """None: no MR scanner and no CT made it, or nobody said how it was recorded."""
    dataset = anchor.dataset
    recording = dataset and recording_logic.recording_of(dataset)
    if dataset is None or recording is None:
        return None
    placed, readouts = recording_logic.readouts_at(recording, anchor.coordinates or {})
    spatial = {
        axis.name
        for axis in dataset.axis_specs
        if axis.type == enums.AxisTypeChoices.SPACE.value
    }
    meaning = getattr(anchor, "meaning", None)
    quantity = meaning and enums.ValueQuantity(meaning.quantity)
    found = [
        one
        for readout in readouts
        if (
            one := _of_ct(readout, quantity)
            or _of_mr(readout, placed, spatial, quantity)
        )
    ]
    if not found:
        return None
    if any(one != found[0] for one in found):
        return Contrast(None, "It was made from reads that were timed differently")
    return found[0]


def _of_ct(readout: Readout, quantity: enums.ValueQuantity | None) -> Contrast | None:
    tube = next(
        (h for h in readout.held if h.in_effect and h.kind is Kind.XRAY_TUBE), None
    )
    if tube is None or not readout.calculated:
        return None
    voltage = _number(tube.settings.get("voltage"), _VOLTAGE)
    if quantity not in (None, enums.ValueQuantity.ATTENUATION):
        return Contrast(None, _other(quantity), tube_voltage=voltage)
    return Contrast(enums.ContrastWeighting.ATTENUATION, tube_voltage=voltage)


def _of_mr(
    readout: Readout,
    placed: list[Placed],
    spatial: set[str],
    quantity: enums.ValueQuantity | None,
) -> Contrast | None:
    # The nearest of each: a scan that inverts twice was last inverted by it.
    pulses: dict[HoldRole, HeldPart] = {}
    for held in readout.held:
        if held.role is not None:
            pulses.setdefault(held.role, held)
    excitation = pulses.get(HoldRole.EXCITATION)
    if excitation is None or excitation.kind is not Kind.COIL:
        return None
    echo = excitation.until_read
    inversion = pulses.get(HoldRole.INVERSION)
    inverted = None
    if inversion and inversion.until_read is not None and echo is not None:
        inverted = inversion.until_read - echo
    repetition = _repetition(readout, placed, excitation, spatial)
    flip = _number(_stated(readout, ClaimKind.FLIP_ANGLE, excitation.block), _FLIP)
    timing = Timing(
        echo=echo,
        repetition=None if repetition is None else repetition / scalars.Duration.scale,
        inversion=inverted,
        flip=None if flip is None else radians(flip / scalars.Angle.scale),
        inverted=inversion is not None,
        spoiled=HoldRole.SPOILING in pulses or _SPOILED in _codes(readout, "variant"),
    )
    suppressed = {_SUPPRESSES[role] for role in pulses if role in _SUPPRESSES}
    diffusion = _stated(readout, ClaimKind.B_VALUE, None)
    weighted, undecided = _weighting(readout, timing, pulses, diffusion, quantity)
    return Contrast(
        weighted,
        undecided,
        suppressed=sorted(suppressed | {*nulled(timing)}, key=lambda one: one.value),
        echo_time=_ticks(echo),
        repetition_time=repetition,
        inversion_time=_ticks(inverted),
        flip_angle=flip,
        b_value=str(diffusion.scalar.spelled())
        if diffusion and diffusion.scalar
        else None,
        tube_voltage=None,
    )


def _weighting(
    readout: Readout,
    timing: Timing,
    pulses: Mapping[HoldRole, HeldPart],
    diffusion: Answer | None,
    quantity: enums.ValueQuantity | None,
) -> tuple[enums.ContrastWeighting | None, str | None]:
    if quantity not in _HOW_MUCH:
        return None, _other(quantity)
    nucleus = next(
        (
            answer.scalar.text
            for held in readout.held
            if held.in_effect
            and (answer := held.settings.get("nucleus"))
            and answer.scalar
        ),
        None,
    )
    if nucleus not in (None, Nucleus.H1.value):
        return None, f"Only calculated for hydrogen, not {nucleus}"
    if HoldRole.DIFFUSION in pulses:
        b_value = _number(diffusion, _B_VALUE)
        if b_value is None:
            return None, "The b-value is not known here, or differs along an axis"
        if b_value > 0:
            return enums.ContrastWeighting.DIFFUSION, None
    for role in pulses:
        if role in _NOT_CALCULATED:
            return None, f"What {role.value} adds is not calculated"
    family = _codes(readout, "family")
    echoes = {echo for code, echo in _ECHOES.items() if code in family}
    if HoldRole.REFOCUSING in pulses:
        echoes = {Echo.SPIN}
    found, undecided = weighting(timing, echoes or {*Echo})
    return None if found is None else enums.ContrastWeighting(found.value), undecided


def _repetition(
    readout: Readout, placed: list[Placed], excitation: HeldPart, spatial: set[str]
) -> int | None:
    """How often the same spins were excited: a loop from slice to slice goes to others."""
    pulse = next((one for one in placed if one.index == excitation.block), None)
    around = {one.index for one in pulse.up()} if pulse else set[int]()
    for one in readout.read.up():
        loop = one.block
        if one.index not in around or not isinstance(loop, Loop) or loop.every is None:
            continue
        if not spatial.isdisjoint(kept.axis for kept in loop.over):
            continue
        return _number(loop.every.at({}, one.extent), _TIME)
    return None


def _stated(readout: Readout, kind: ClaimKind, block: int | None) -> Answer | None:
    """What the machine said of it, the closest to the read; of one pulse, where `block` says which."""
    said = [one for one in readout.stated if one.kind is kind]
    of_it = [one for one in said if block is not None and one.block == block]
    return next((one.answer for one in of_it or said), None)


def _codes(readout: Readout, of: str) -> set[str]:
    return {
        code.strip()
        for one in readout.stated
        if one.kind is ClaimKind.SEQUENCE and one.of == of and one.answer.scalar
        for code in (one.answer.scalar.text or "").split(",")
    }


def _number(answer: Answer | None, takes: Takes) -> int | None:
    """None where nobody said, or where it is only known along an axis left open."""
    if answer is None or answer.scalar is None or answer.needs:
        return None
    number = takes.canonical(answer.scalar)
    return None if number is None else round(number)


def _ticks(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * scalars.Duration.scale)


def _other(quantity: enums.ValueQuantity | None) -> str:
    return f"The values are {quantity.value if quantity else 'something else'}, not how much signal there was"
