"""GraphQL inputs of what a dataset was recorded with, and of its recording.

GraphQL has no input unions, so a value, a part's settings and a block are flat inputs with a
`kind`; what each kind reads is published beside them (:mod:`core.input_unions`), off the
strict models.
"""

import strawberry

from core.input_unions import input_reading, union_member_input
from core.inputs import SliceInput
from devicekit.models import DetectorMode
from emkit.models import Signal
from kanne_server import scalars
from lightpath.inputs.types import Pose3DInput
from mrkit.nucleus import Nucleus
from optikit.inputs import NominalInput, PartIdentifierInput
from optikit.path import LightRole, PathElementSubkind, PathVia
from optikit.path_unions import PUBLISHED
from recordkit.blocks import (
    BLOCK_MEMBERS,
    BlockKind,
    BlockOrder,
    Combination,
    HoldRole,
    ReconstructedBy,
)
from recordkit.claims import ClaimKind
from recordkit.instrument import EDGES
from recordkit.parts import (
    ELEMENTS,
    NOMINALS,
    InstrumentEdgeKind,
    InstrumentElementKind,
)
from recordkit.settings import (
    SETTINGS,
    SETTINGS_MEMBERS,
)
from recordkit.values import (
    AxisValueKind,
    ConstantValue,
    KnownBy,
    LinearValue,
    ListValue,
    LookupValue,
    PiecesValue,
    SumValue,
)
from rigkit.models import ClampMode


@strawberry.input(
    description='What something was, over the axes. No axis is special, and an axis it does not name changes nothing. In a loop it counts through the positions the loop runs over. The member inputs annotated `@unionElementOf(union: "AxisValueInput")` say which fields each kind reads'
)
class AxisValueInput:
    kind: AxisValueKind = strawberry.field(description="How it runs over the axes")
    quantity: scalars.GenericQuantity | None = strawberry.field(
        default=None, description="(CONSTANT) With its unit, e.g. '37 degC'"
    )
    number: float | None = strawberry.field(
        default=None, description="(CONSTANT) A number that has no unit"
    )
    text: str | None = strawberry.field(default=None, description="(CONSTANT) A name")
    flag: bool | None = strawberry.field(
        default=None, description="(CONSTANT) Yes or no"
    )
    axis: str | None = strawberry.field(
        default=None, description="(LINEAR) The axis it runs along"
    )
    start: scalars.GenericQuantity | None = strawberry.field(
        default=None, description="(LINEAR) At the first position, e.g. '5 mW'"
    )
    stop: scalars.GenericQuantity | None = strawberry.field(
        default=None, description="(LINEAR) At the last position. This or `step`"
    )
    step: scalars.GenericQuantity | None = strawberry.field(
        default=None, description="(LINEAR) From one position to the next"
    )
    axes: list[str] | None = strawberry.field(
        default=None,
        description="(LIST) The axes it lists, the last one running fastest",
    )
    numbers: list[float | None] | None = strawberry.field(
        default=None,
        description="(LIST) One number per position; null where nobody knows",
    )
    unit: str | None = strawberry.field(
        default=None, description="(LIST, LOOKUP) The unit of the numbers"
    )
    texts: list[str | None] | None = strawberry.field(
        default=None, description="(LIST) One name per position"
    )
    flags: list[bool | None] | None = strawberry.field(
        default=None, description="(LIST) One yes or no per position"
    )
    pieces: list["PieceInput"] | None = strawberry.field(
        default=None,
        description="(PIECES) The parts, none overlapping another. Between them, nobody knows",
    )
    dataset: strawberry.ID | None = strawberry.field(
        default=None,
        description="(LOOKUP) The array dataset holding it. It follows that dataset's axes, which this one has under the same names and sizes; it cannot be deleted while it is used",
    )
    low: float | None = strawberry.field(
        default=None, description="(LOOKUP) The lowest number in it"
    )
    high: float | None = strawberry.field(
        default=None, description="(LOOKUP) The highest number in it"
    )
    values: list["AxisValueInput"] | None = strawberry.field(
        default=None,
        description="(SUM) What is added: two or more, no two along the same axis, of any kind but SUM and LOOKUP. What one axis adds depending on another is one LIST over both",
    )
    known_by: KnownBy | None = strawberry.field(
        default=None,
        description="How it is known. In PIECES and a SUM it holds for every part that does not say so itself. Left out: nobody said. A setting both set and measured is stated as measured",
    )
    reason: str | None = strawberry.field(
        default=None,
        description="Why it is known like that. What is INFERRED or ASSUMED has one: what it was worked out from, or where it was taken from",
    )


@strawberry.input(description="One part of the dataset, and what a setting was there")
class PieceInput:
    where: list[SliceInput] = strawberry.field(
        description="Which of the dataset's positions, along each axis it names. `stop` is excluded"
    )
    value: AxisValueInput = strawberry.field(
        description="What it was there: any kind but PIECES. A LINEAR or a LIST counts through the part"
    )


@strawberry.input(description="A setting only the vendor has a name for")
class NamedSettingInput:
    name: str = strawberry.field(description="What the vendor calls it")
    value: AxisValueInput = strawberry.field(description="What it was")


#: What each setting is, for the kinds that have it.
_SAID = {
    "open": "Whether it let light through: a shutter, or a modulator used as one",
    "in_beam": "Whether the light, or the beam, went through it; out, it goes on as if the part were not there",
    "wavelength": "The wavelength it was tuned to",
    "power": "Its power. At zero it gave no light",
    "intensity": "Its share of full power, 0-1. At zero it gave no light",
    "repetition_rate": "How often it pulsed, e.g. '80 MHz': the clock a fluorescence lifetime is read against",
    "focus": "The focus drive, when the objective moves and not the stage",
    "correction_collar": "The correction collar, as the coverslip's thickness",
    "iris": "The diameter of its iris",
    "band_min": "Where the band it let through begins",
    "band_max": "Where the band it let through ends",
    "transmission": "The fraction let through, 0-1",
    "zoom": "The scan zoom",
    "bidirectional": "Whether it scanned both ways",
    "diameter": "Its diameter",
    "inner_diameter": "Up to where a ring blocks the light",
    "angle": "How it was turned, or which way a modulator's stripes run. A gantry's, for projections, runs along their axis, and so does a gradient's for the spokes of a radial scan",
    "phase": "How far its stripes were shifted; 360 deg is from one to the next",
    "mode": f"What made it report: {', '.join(mode.value for mode in DetectorMode)}. One of the `modes` its part has, where those are known; a part that has only one need not say it",
    "gain": "Its gain",
    "offset": "Its offset",
    "voltage": "Its voltage: a detector's, or what an MR pulse was sent with, or what a source or a tube accelerated through, e.g. '300 kV', or what a cell was held at, e.g. '-70 mV'",
    "binning": "Its binning",
    "dead_time": "How long it is blind after a photon",
    "time_resolution": "How finely a photon's arrival was timed",
    "temperature": "The temperature it kept",
    "humidity": "The relative humidity it kept, 0-1",
    "co2": "The fraction of CO2 it kept",
    "x": "Where it was along x, as it reads itself",
    "y": "Where it was along y, as it reads itself",
    "z": "Where it was along z, as it reads itself",
    "slot": "The slot it was at, by its name",
    # An MR scanner
    "imaging_frequency": "The resonance frequency it was tuned to",
    "nucleus": f"The nucleus it was tuned to: {', '.join(nucleus.value for nucleus in Nucleus)}",
    "elements": "Which of its elements were used, as the scanner names them, e.g. 'HEA;HEP'",
    "reference_voltage": "What it was calibrated to need for a standard pulse, e.g. '213.4 V'",
    "direction_x": "The x of the unit gradient direction, in SCANNER space and not the image's",
    "direction_y": "The y of the unit gradient direction, in SCANNER space and not the image's",
    "direction_z": "The z of the unit gradient direction, in SCANNER space and not the image's",
    "strength": "How strong a gradient it made, e.g. '40 mT/m'",
    "gradient_duration": "How long each gradient lobe lasted (delta)",
    "gradient_separation": "The time between the lobes' leading edges (big delta)",
    # An electron microscope
    "pressure": "The pressure in its chamber",
    "current": "The current of its beam, e.g. '50 pA', of its tube, e.g. '250 mA', or through its lens, or what a cell was held at, e.g. '-50 pA'",
    "energy_loss": "The energy loss at the centre of its window, e.g. '20 eV'. '0 eV' keeps the zero-loss peak",
    "energy_width": "How wide its window was",
    "signal": f"What it heard: {', '.join(signal.value for signal in Signal)}",
    "tilt": "Its own tilt: a mirror's, a gantry's, or a stage's first (alpha). Not the angle the light met the sample at, which is `stated`",
    "second_tilt": "Its second tilt (beta)",
    "rotation": "How it was turned in its plane",
    "bias": "The specimen's own voltage, negative where it slows the beam",
    # A CT scanner
    "focal_spot": "The size of its focal spot",
    "source_to_detector": "From the X-ray source to the detector",
    "source_to_isocenter": "From the X-ray source to the rotation axis",
    "patient_position": "How the subject lay on it, as DICOM (0018,5100) names it, e.g. 'HFS' for head first, on the back",
    "current_modulation": "How its current followed the subject, as the scanner names it",
    # An electrophysiology rig
    "clamp": f"What it held, and so what it left to the cell: {', '.join(mode.value for mode in ClampMode)}",
    "high_pass": "What is slower than this it took out of the signal, e.g. '300 Hz'",
    "low_pass": "What is faster than this it took out of the signal, e.g. '10 kHz'",
    "series_compensation": "The share of the series resistance it made up for, 0-1",
    "capacitance_compensation": "The capacitance of the cell it was set to make up for, e.g. '25 pF'",
    "solution": "The solution that ran through it, as the lab names it",
}


def _flat() -> type:
    """Every setting of every kind: the wire form of a part's settings."""
    having: dict[str, list[str]] = {}
    for kind, settings in SETTINGS.items():
        for name in settings:
            having.setdefault(name, []).append(kind.value)
    annotations: dict[str, object] = {
        "kind": InstrumentElementKind,
        "part": strawberry.ID,
        "named": list[NamedSettingInput] | None,
    }
    fields: dict[str, object] = {
        "kind": strawberry.field(description="What kind of part it is"),
        "part": strawberry.field(description="The part's id in `recordedWith`"),
        "named": strawberry.field(
            default=None,
            description="Settings under the maker's own names",
        ),
    }
    for name, kinds in having.items():
        annotations[name] = AxisValueInput | None
        read_by = "" if name == "in_beam" else f"({', '.join(kinds)}) "
        fields[name] = strawberry.field(
            default=None, description=f"{read_by}{_SAID[name]}"
        )
    body = {**fields, "__annotations__": annotations, "__module__": __name__}
    return strawberry.input(
        type("SettingsInput", (), body),
        description='How one part was set. Without any setting: that it was used, a laser that was on. A part says only what it did itself. What came of it is `stated`. The member inputs annotated `@unionElementOf(union: "SettingsInput")` say which settings each kind has',
    )


SettingsInput = _flat()


@strawberry.input(
    description="An axis of what was read, of which the dataset only has what was calculated from it: the lines of an MR scan, the stripes of a SIM, the detector elements of an Airyscan"
)
class RawAxisInput:
    name: str = strawberry.field(
        description="What it is called, e.g. 'ky'. Not like an axis of the dataset: what was read is not what was calculated from it, and has another size"
    )
    becomes: list[str] = strawberry.field(
        description="The axes of the dataset that came of it: ['y'] for a line of an MR scan, ['y', 'x'] for a SIM's stripe angle"
    )
    size: int | None = strawberry.field(
        default=None,
        description="How many were really read. Left out: nobody said; loops can run over it, but values cannot follow it",
    )
    by: ReconstructedBy | None = strawberry.field(
        default=None, description="How they came of it. Left out: nobody said"
    )
    center_index: int | None = strawberry.field(
        default=None,
        description="Which turn read the middle of the frequencies, counted from 0. The middle decides the contrast: the time from the excitation to it is what a header calls TE",
    )
    reversed: bool | None = strawberry.field(
        default=None,
        description="Whether it was read against the axis it became: the direction distortions go",
    )
    oversampling: float | None = strawberry.field(
        default=None,
        description="How many times more was read than the dataset shows, e.g. 2",
    )
    acceleration: float | None = strawberry.field(
        default=None,
        description="Every how many-th was read, the others filled in from several coils, e.g. 2",
    )
    reference_lines: int | None = strawberry.field(
        default=None,
        description="How many were read in full to know how to fill in the others",
    )
    fraction: float | None = strawberry.field(
        default=None,
        description="Which part was read, the rest filled in by symmetry, e.g. 0.75 for 6/8",
    )


@strawberry.input(
    description="What the machine says its settings came to, and no part's setting: a flip angle, a magnification, a dose. It stands where it holds: on the HOLD or the READ it came of, or on the whole recording"
)
class ClaimInput:
    kind: ClaimKind = strawberry.field(description="What it claims")
    value: AxisValueInput = strawberry.field(description="What it says it was")
    part: strawberry.ID | None = strawberry.field(
        default=None,
        description="The id in `recordedWith` of the part it is about, if it is about one. In a HOLD or a READ, one of those it has settings of",
    )
    name: str | None = strawberry.field(
        default=None, description="(OTHER) What the maker calls it"
    )
    of: str | None = strawberry.field(
        default=None,
        description="What it is of, where the machine states several: 'whole body' and 'head', '32 cm phantom'",
    )


@strawberry.input(
    description='One block of a recording: a tree of what was held, repeated and read. It says what happened, and is no program: every value is written out, nothing refers to another block, and it is looked up and never run. What nobody mentions is not known; it is never taken to have been off. The member inputs annotated `@unionElementOf(union: "RecordingBlockInput")` say which fields each kind reads'
)
class RecordingBlockInput:
    kind: BlockKind = strawberry.field(description="What sort of block")
    where: list[SliceInput] | None = strawberry.field(
        default=None,
        description="Only at these positions, e.g. every fifth frame. `stop` is excluded. Left out: at all",
    )
    at: AxisValueInput | None = strawberry.field(
        default=None,
        description="When it began, counted from the start of what is around it: a loop's turn, a hold, or at the outside the recording's `startedAt`. Can be negative. Of a coil or a gradient, the middle of its pulse or readout, counted from the middle of the first excitation: TE, and -TI",
    )
    how: BlockOrder | None = strawberry.field(
        default=None,
        description="(LOOP, HOLD, BLOCK, RECONSTRUCTION, ROUTINE) How the blocks in `do` ran. Left out: UNKNOWN",
    )
    do: list["RecordingBlockInput"] | None = strawberry.field(
        default=None,
        description="(LOOP, HOLD, BLOCK, RECONSTRUCTION, ROUTINE) The blocks in it. Those in a HOLD or a ROUTINE ran while it lasted. A ROUTINE without any ran once",
    )
    combined: Combination | None = strawberry.field(
        default=None,
        description="(LOOP, HOLD, BLOCK) How the reads in it became one value, where several made the same data: the turns of a loop the data does not show, or several detectors. A RECONSTRUCTION around them says so by itself. Only what was done before the data was there; what was calculated from it later is a dataset of its own. Left out: nobody said",
    )
    over: list[SliceInput] | None = strawberry.field(
        default=None,
        description="(LOOP) The axes it runs over, the slowest first, and which of their positions: the dataset's, or the raw ones of a RECONSTRUCTION around it. Or, when the data does not show it, a `name` or `times`",
    )
    name: str | None = strawberry.field(
        default=None,
        description="(LOOP) What a loop the data does not show is called. With `times`, values in it can follow it as they follow an axis. (ROUTINE) What it is called, e.g. 'Autofocus'",
    )
    times: int | None = strawberry.field(
        default=None,
        description="(LOOP) How often a loop the data does not show ran",
    )
    every: AxisValueInput | None = strawberry.field(
        default=None,
        description="(LOOP) From the start of one turn to the start of the next, e.g. '30 s'",
    )
    starts: AxisValueInput | None = strawberry.field(
        default=None,
        description="(LOOP) When each turn began, counted from the loop's start. This or `every`",
    )
    ordered: bool | None = strawberry.field(
        default=None,
        description="(LOOP) False when nobody said in which order it went. Left out: from the first position to the last",
    )
    triggered_by: strawberry.ID | None = strawberry.field(
        default=None,
        description="(LOOP) The id in `recordedWith` of what each turn waited for: a gate, a heartbeat's trace. Its turns then keep no pace, and an `every` is their average",
    )
    settings: list[SettingsInput] | None = strawberry.field(  # pyright: ignore[reportInvalidTypeForm]
        default=None,
        description="(HOLD, READ) What was held, one entry per part. A READ has those of its own part. A setting a block further in holds differently is overruled there",
    )
    stated: list[ClaimInput] | None = strawberry.field(
        default=None,
        description="(HOLD, READ) What the machine says came of those settings: the flip angle of a pulse, the magnification of a lens. One a block further in states differently is overruled there",
    )
    duration: AxisValueInput | None = strawberry.field(
        default=None,
        description="(HOLD, READ, ROUTINE) How long it took: an exposure, a pulse, a pixel, a search. A HOLD without one lasted as long as what is in it; with nothing in it, nobody said how long",
    )
    role: HoldRole | None = strawberry.field(
        default=None,
        description="(HOLD) What it was for: a laser's DEPLETION, where the edges do not say, or an MR pulse's INVERSION",
    )
    parts: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="(ROUTINE) The ids in `recordedWith` of everything that took part, at least one. That is not what the blocks in it name. What no part of the instrument did is not part of a recording",
    )
    description: str | None = strawberry.field(
        default=None,
        description="(ROUTINE) How it was gone about, in your own words. Only of one that ran: a file that merely plans it does not say that it did",
    )
    found: list[SettingsInput] | None = strawberry.field(  # pyright: ignore[reportInvalidTypeForm]
        default=None,
        description="(ROUTINE) What it came up with, one entry per part: a value that follows `t` for one that kept looking. That is not how the part was set afterwards, which only a HOLD says",
    )
    steps: list["RecordingBlockInput"] | None = strawberry.field(
        default=None,
        description="(ROUTINE) How it worked, where that is known. What they held and read is not taken for how the data was made: that is in `do`. A BLOCK of them says their order",
    )
    axes: list["RawAxisInput"] | None = strawberry.field(
        default=None,
        description="(RECONSTRUCTION) The axes that were read, at least one. They are known in the blocks in it only: loops run over them, reads make them, and values follow them. The dataset's axes they became are not",
    )
    method: str | None = strawberry.field(
        default=None,
        description="(RECONSTRUCTION) What the calculation is called, e.g. 'GRAPPA' or 'iterative'",
    )
    kernel: str | None = strawberry.field(
        default=None,
        description="(RECONSTRUCTION) Which filter it used, as the machine names it, e.g. 'B30f'",
    )
    corrections: list[str] | None = strawberry.field(
        default=None,
        description="(RECONSTRUCTION) What it corrected on the way, as the machine names it, e.g. 'DIS2D'",
    )
    part: strawberry.ID | None = strawberry.field(
        default=None,
        description="(READ) The id in `recordedWith` of what made the data: a detector, a receiving coil, or an electrode or the headstage or amplifier behind it. Left out: not known which",
    )
    gives: list[str] | None = strawberry.field(
        default=None,
        description="(READ) The axes one readout makes at once: a camera's y and x, or the raw ones of a RECONSTRUCTION around it",
    )
    into: list[SliceInput] | None = strawberry.field(
        default=None,
        description="(READ) Which positions it made, along axes no loop around it runs over: its channel",
    )
    measured_at: AxisValueInput | None = strawberry.field(
        default=None,
        description="(READ) When each readout really began, counted from the recording's `startedAt`, whatever is around it. It wins over what the blocks add up to",
    )


# ---- The instrument ----


@strawberry.input(description="One slot of a turret, wheel or slider")
class InstrumentSlotInput:
    name: str = strawberry.field(description="What the machine calls it")
    holds: strawberry.ID | None = strawberry.field(
        default=None,
        description="The id of the part in it. Leave it out for an empty slot",
    )


@strawberry.input(
    description='One part of an instrument, whatever sort of machine it is: which one it is and what it is, never how it was set. The member inputs annotated `@unionElementOf(union: "InstrumentElementInput")` say which fields each kind reads'
)
class InstrumentElementInput:
    id: strawberry.ID = strawberry.field(
        description="Its id in the instrument, e.g. 'objective' or 'head-coil'. Edges and the `recording` name it by this"
    )
    kind: InstrumentElementKind = strawberry.field(description="What it is")
    label: str | None = strawberry.field(default=None, description="Its display name")
    behaviour: str | None = strawberry.field(
        default=None,
        description="The vendor's own kind, prefixed: 'nikon/filter-turret'",
    )
    identifiers: list[PartIdentifierInput] = strawberry.field(
        default_factory=list,
        description="Which part it is, as far as the file says. The same part in another instrument is found by them",
    )
    manufacturer: str | None = strawberry.field(default=None, description="Its maker")
    model: str | None = strawberry.field(
        default=None, description="The maker's model name"
    )
    serial_number: str | None = strawberry.field(
        default=None, description="Its serial number"
    )
    pose: Pose3DInput | None = strawberry.field(
        default=None, description="Where it sat, in the instrument's frame"
    )
    nominal: NominalInput | None = strawberry.field(
        default=None,
        description="What it is sold as. Goes to its part when an identifier names one (PRODUCT before UNIT), and stays on the instrument otherwise",
    )
    holds: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="(STAGE, BATH, GANTRY, CUSTOM) The ids of what is on or in it: the sample on a stage or in a bath, the tube and the detector on a gantry. It needs no edge to them",
    )
    slots: list[InstrumentSlotInput] | None = strawberry.field(
        default=None,
        description="(CHANGER) Every slot that was used. Edges name the changer, which stands for what it had in the beam; which slot, when, is in the `recording`",
    )
    subkind: PathElementSubkind | None = strawberry.field(
        default=None, description="(MODULATOR) What sort of it; null when not stated"
    )
    custom_kind: str | None = strawberry.field(
        default=None,
        description="(CUSTOM) What it is, e.g. 'gas injector' or 'treadmill'",
    )
    description: str | None = strawberry.field(
        default=None, description="(CUSTOM) What it does, in your own words"
    )


@strawberry.input(
    description='What goes from one part to another. An edge that cannot be is refused: light into a coil. The member inputs annotated `@unionElementOf(union: "InstrumentEdgeInput")` say which fields each kind reads'
)
class InstrumentEdgeInput:
    source: strawberry.ID = strawberry.field(description="Where it comes from")
    target: strawberry.ID = strawberry.field(description="Where it goes")
    kind: InstrumentEdgeKind = strawberry.field(description="What goes along it")
    roles: list[LightRole] | None = strawberry.field(
        default=None,
        description="(LIGHT) What this light is for; several where beams share the way",
    )
    photons: int | None = strawberry.field(
        default=None,
        description="(LIGHT) How many photons the sample absorbs at once: 2 for two-photon",
    )
    via: PathVia | None = strawberry.field(
        default=None, description="(LIGHT) How it left the source"
    )
    distance: scalars.Length | None = strawberry.field(
        default=None, description="(LIGHT) How far"
    )
    focused: bool | None = strawberry.field(
        default=None,
        description="(LIGHT) As far as focusing put it: an objective and its sample. Instead of a distance",
    )
    medium: str | None = strawberry.field(
        default=None, description="(LIGHT) What it went through: 'air', 'oil'"
    )
    source_port: str | None = strawberry.field(
        default=None, description="(WIRE) The output it leaves, e.g. 'trigger out'"
    )
    target_port: str | None = strawberry.field(
        default=None,
        description="(WIRE) The input it enters, e.g. 'AI0' or 'channel 1'",
    )


ELEMENTS_SAID = "Every part, alternatives included: a turret lists its `slots`. The sample is one of them"
EDGES_SAID = "What goes between them: light, electrons, X-rays, radio waves, fields and wires. Between a coil and the sample one edge is enough, either way around"
IDENTIFIERS_SAID = (
    "Which machine it is as a whole, as far as the file says: its serial, its design"
)


@strawberry.input(
    description="The instrument a dataset was recorded with: one that is stored, by its id, or its parts and what goes between them. Parts that make an instrument there already is name that one, so datasets share it. How it was set is in the `recording`"
)
class RecordedWithInput:
    instrument: strawberry.ID | None = strawberry.field(
        default=None,
        description="The id of a stored instrument (`createInstrument`). This or `elements`",
    )
    elements: list[InstrumentElementInput] | None = strawberry.field(
        default=None, description=ELEMENTS_SAID
    )
    edges: list[InstrumentEdgeInput] | None = strawberry.field(
        default=None, description=EDGES_SAID
    )
    identifiers: list[PartIdentifierInput] | None = strawberry.field(
        default=None, description=IDENTIFIERS_SAID
    )


def _nominal_inputs() -> dict[type, type]:
    """What each kind is sold as, by its strict model."""
    kinds: dict[type, list[str]] = {}
    for kind, model in NOMINALS.items():
        kinds.setdefault(model, []).append(kind.value)
    return {
        model: PUBLISHED.get(model)
        or input_reading(
            NominalInput,
            model,
            f"{model.__name__}Input",
            f"What {' or '.join(of)} is sold as. Published for codegen; the wire type is the flat NominalInput",
        )
        for model, of in kinds.items()
    }


_NOMINALS = _nominal_inputs()


#: Referenced by no field, so the schema must be told of them.
recording_union_types: list[type] = [
    *(
        union_member_input(
            "AxisValueInput",
            AxisValueInput,
            model,
            f"{model.__name__}Input",
            model.model_fields["kind"].default.value,
            without=frozenset({"along"}),
        )
        for model in (
            ConstantValue,
            LinearValue,
            ListValue,
            PiecesValue,
            LookupValue,
            SumValue,
        )
    ),
    *(
        union_member_input(
            "SettingsInput",
            SettingsInput,
            member,
            f"{member.__name__}Input",
            kind.value,
        )
        for kind, member in SETTINGS_MEMBERS.items()
    ),
    *(
        union_member_input(
            "RecordingBlockInput",
            RecordingBlockInput,
            member,
            f"{kind.value.title()}Input",
            kind.value,
        )
        for kind, member in BLOCK_MEMBERS.items()
    ),
    *(made for model, made in _NOMINALS.items() if model not in PUBLISHED),
    *(
        union_member_input(
            "InstrumentElementInput",
            InstrumentElementInput,
            member,
            f"{member.__name__}Input",
            kind.value,
            {"nominal": _NOMINALS[NOMINALS[kind]] | None} if kind in NOMINALS else None,
        )
        for kind, member in ELEMENTS.items()
    ),
    *(
        union_member_input(
            "InstrumentEdgeInput",
            InstrumentEdgeInput,
            member,
            f"{member.__name__}Input",
            kind.value,
        )
        for kind, member in EDGES.items()
    ),
]
