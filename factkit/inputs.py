"""GraphQL inputs of what a dataset was recorded with, and of how its parts were set.

GraphQL has no input unions, so a value and a fact are flat inputs with a `kind`; what each
kind reads is published beside them (:mod:`core.input_unions`), off the strict models.
"""

import datetime

import strawberry

from core.input_unions import union_member_input
from core.inputs import SliceInput
from ctkit.inputs import CtRecordingInput
from emkit.inputs import EmRecordingInput
from emkit.models import Signal
from factkit.facts import FACT_MEMBERS, SETTINGS, VENDOR_NAMED, FactKind
from factkit.recorded import INSTRUMENT_MEMBERS, InstrumentKind
from factkit.values import (
    ConstantValue,
    FactValueKind,
    KnownBy,
    LinearValue,
    ListValue,
    LookupValue,
    PiecesValue,
    SumValue,
)
from kanne_server import scalars
from mrkit.inputs import MrRecordingInput
from optikit.inputs import LightPathInput


@strawberry.input(
    description='What one setting was, over the axes. No axis is special, and an axis it does not name changes nothing. The member inputs annotated `@unionElementOf(union: "FactValueInput")` say which fields each kind reads'
)
class FactValueInput:
    kind: FactValueKind = strawberry.field(description="How it runs over the axes")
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
    values: list["FactValueInput"] | None = strawberry.field(
        default=None,
        description="(SUM) What is added: two or more, no two along the same axis, of any kind but SUM and LOOKUP. What one axis adds depending on another is one LIST over both",
    )
    known_by: KnownBy | None = strawberry.field(
        default=None,
        description="How it is known. In PIECES and a SUM it holds for every part that does not say so itself. Left out: nobody said. A setting both set and measured is stated as measured",
    )


@strawberry.input(description="One part of the dataset, and what a setting was there")
class PieceInput:
    where: list[SliceInput] = strawberry.field(
        description="Which positions, along each axis it names. `stop` is excluded"
    )
    value: FactValueInput = strawberry.field(
        description="What it was there: any kind but PIECES. A LINEAR or a LIST counts from the start of the part"
    )


@strawberry.input(description="A setting only the vendor has a name for")
class NamedSettingInput:
    name: str = strawberry.field(description="What the vendor calls it")
    value: FactValueInput = strawberry.field(description="What it was")


#: What each setting is, for the kinds that have it.
_SAID = {
    "in_beam": "Whether the light, or the beam, went through it; out, it goes on as if the part were not there",
    "on": "Whether it gave light",
    "wavelength": "The wavelength it was tuned to",
    "power": "Its power. At zero it gave no light",
    "intensity": "Its share of full power, 0-1. At zero it gave no light",
    "repetition_rate": "How often it fired",
    "pulse_width": "How long a pulse was",
    "pulse_delay": "When it fired, on the clock a detector's gate counts from",
    "focus": "The focus drive, when the objective moves and not the stage",
    "correction_collar": "The correction collar, as the coverslip's thickness",
    "iris": "The diameter of its iris",
    "band_min": "Where the band it let through begins",
    "band_max": "Where the band it let through ends",
    "transmission": "The fraction let through, 0-1",
    "zoom": "The scan zoom",
    "dwell_time": "The time spent on a pixel of a scan",
    "averaging": "How often a line or frame was averaged",
    "bidirectional": "Whether it scanned both ways",
    "diameter": "Its diameter",
    "inner_diameter": "Up to where a ring blocks the light",
    "angle": "How it was turned, or which way a modulator's stripes run. A gantry's, for projections, runs along their axis",
    "period": "From one stripe to the next, at the sample",
    "phase": "How far the stripes were shifted; 360 deg is one period",
    "frequency": "How fast it switched the beam",
    "exposure": "Its exposure, as a time: per image, or per projection or rotation",
    "gain": "Its gain",
    "offset": "Its offset",
    "voltage": "Its voltage: a detector's, or what a source or a tube accelerated through, e.g. '300 kV'",
    "binning": "Its binning",
    "gate_delay": "When its gate opened, within each laser period",
    "gate_width": "How long its gate was open",
    "dead_time": "How long it is blind after a photon",
    "time_resolution": "How finely a photon's arrival was timed",
    "temperature": "Its temperature, or that around it",
    "humidity": "The relative humidity around it, 0-1",
    "co2": "The fraction of CO2 around it",
    "x": "Where it was along x, as the stage reads",
    "y": "Where it was along y, as the stage reads",
    "z": "Where it was along z, as the stage reads",
    "slot": "The slot it was at, by its name",
    # An MR sequence, its steps and coils
    "repetition_time": "From one excitation to the next: TR",
    "imaging_frequency": "The resonance frequency imaged at",
    "averages": "How often the signal was averaged",
    "in_plane_acceleration": "The in-plane parallel imaging factor",
    "multiband_factor": "How many slices were excited at once",
    "at": "When its centre was, from the centre of the first excitation. A readout's is its echo: TE. An inversion's is before zero: -TI",
    "duration": "How long it took. A readout's runs along phase encoding, from its first echo to its last",
    "flip_angle": "The pulse's flip angle",
    "thickness": "The thickness excited: a slice, or a slab",
    "b_value": "How strongly it weighted diffusion, e.g. '1000 s/mm**2'. '0 s/mm**2': not at all",
    "direction_x": "The x of the unit gradient direction, in SCANNER space and not the image's",
    "direction_y": "The y of the unit gradient direction, in SCANNER space and not the image's",
    "direction_z": "The z of the unit gradient direction, in SCANNER space and not the image's",
    "gradient_duration": "How long each gradient lobe lasted (delta)",
    "gradient_separation": "The time between the lobes' leading edges (big delta)",
    "pixel_bandwidth": "The readout bandwidth per pixel, e.g. '240 Hz'",
    "echo_train_length": "How many k-space lines were read per excitation",
    "partial_fourier_fraction": "The part of k-space that was read, 0.5 to 1, e.g. 0.75 for 6/8",
    "used": "Whether it was used",
    # An electron microscope
    "pressure": "The pressure in its chamber",
    "current": "The current of its beam, e.g. '50 pA', or of its tube, e.g. '250 mA'",
    "defocus": "How far out of focus it was; negative is underfocus",
    "working_distance": "From the lens to the specimen",
    "convergence_angle": "The half-angle of the beam's cone at the specimen",
    "magnification": "The nominal magnification",
    "camera_length": "The camera length of a diffraction pattern",
    "energy_loss": "The energy loss at the centre of its window, e.g. '20 eV'. '0 eV' keeps the zero-loss peak",
    "energy_width": "How wide its window was",
    "signal": f"What it heard: {', '.join(signal.value for signal in Signal)}",
    "inner_angle": "The smallest scattering angle it collected",
    "outer_angle": "The largest scattering angle it collected",
    "frames": "How many frames were taken in one exposure",
    "counting": "Whether it counted single electrons",
    "tilt": "Its tilt: a stage's first (alpha), or a gantry's",
    "second_tilt": "Its second tilt (beta)",
    "rotation": "How it was turned in its plane",
    "bias": "The specimen's own voltage, negative where it slows the beam",
    "dose": "The dose it took, e.g. '40 e/angstrom**2'",
    "dose_rate": "The dose it took per time, e.g. '5 e/angstrom**2/s'",
    "section_thickness": "What was taken off between one section and the next",
    # A CT scanner
    "dose_index": "The volume CT dose index (CTDIvol), e.g. '12 mGy'",
    "charge": "The tube current-time product, e.g. '125 mA*s'",
    "focal_spot": "The size of its focal spot",
    "source_to_detector": "From the X-ray source to the detector",
    "source_to_isocenter": "From the X-ray source to the rotation axis",
    "pitch": "The spiral pitch factor: table feed per rotation over the total collimation",
    "kernel": "The reconstruction kernel as the scanner named it, e.g. 'B30f'",
    "slice_thickness": "The nominal thickness of a slice. Not from one slice to the next: that is the voxel size, an edge",
    "projections": "How many projections the volume was computed from",
}


def _flat() -> type:
    """Every setting of every kind: the wire form of a fact."""
    having: dict[str, list[str]] = {}
    for kind, settings in SETTINGS.items():
        for name in settings:
            having.setdefault(name, []).append(kind.value)
    annotations: dict[str, object] = {
        "kind": FactKind,
        "part": strawberry.ID | None,
        "value": FactValueInput | None,
        "start": datetime.datetime | None,
        "delay": FactValueInput | None,
        "lasting": FactValueInput | None,
        "settings": list[NamedSettingInput] | None,
    }
    fields: dict[str, object] = {
        "kind": strawberry.field(description="What it is about"),
        "part": strawberry.field(
            default=None,
            description="The part's id in `recordedWith`. Left out for LABEL, ACQUIRED and RECORDED_BY",
        ),
        "value": strawberry.field(
            default=None,
            description="(LABEL) What the data at each position is called. (RECORDED_BY) The id of the detector, or receiving coil, that recorded it",
        ),
        "start": strawberry.field(
            default=None,
            description="(ACQUIRED) When the `delay` counts from, with a time zone",
        ),
        "delay": strawberry.field(
            default=None,
            description="(ACQUIRED) How much later than `start` each position began. A `step` runs from the beginning of one to the beginning of the next, not the pause between. For several axes, a SUM: 1 min per frame, and 100 ms per slice",
        ),
        "lasting": strawberry.field(
            default=None,
            description="(ACQUIRED) How long each position took. Left out: not known",
        ),
        "settings": strawberry.field(
            default=None,
            description=f"({', '.join(kind.value for kind in VENDOR_NAMED)}) Settings under the vendor's own names",
        ),
    }
    for name, kinds in having.items():
        annotations[name] = FactValueInput | None
        read_by = "" if name == "in_beam" else f"({', '.join(kinds)}) "
        fields[name] = strawberry.field(
            default=None, description=f"{read_by}{_SAID[name]}"
        )
    body = {**fields, "__annotations__": annotations, "__module__": __name__}
    return strawberry.input(
        type("FactInput", (), body),
        description='What the data is called, when it was acquired, or how one part was set, over the whole dataset: every setting is a value over the axes. Leave out what nobody knows. The member inputs annotated `@unionElementOf(union: "FactInput")` say which settings each kind has',
    )


FactInput = _flat()


@strawberry.input(
    description='What a dataset was recorded with: what was there and how it was connected. How it was set is in `facts`. The member inputs annotated `@unionElementOf(union: "RecordedWithInput")` say which field each kind reads'
)
class RecordedWithInput:
    kind: InstrumentKind = strawberry.field(description="What sort of instrument")
    light_path: LightPathInput | None = strawberry.field(
        default=None,
        description="(LIGHT_PATH) Every element the light could meet and every way it could go, for the whole dataset. A turret or wheel lists its `slots`. No element has a `config`",
    )
    mr: MrRecordingInput | None = strawberry.field(
        default=None,
        description="(MR) The scanner and the sequence it played. Every step has an id: TE, TI and flip angle are facts about the steps",
    )
    em: EmRecordingInput | None = strawberry.field(
        default=None,
        description="(EM) The electron microscope's parts, and the specimen",
    )
    ct: CtRecordingInput | None = strawberry.field(
        default=None,
        description="(CT) The CT scanner's parts, how it moved, and the reconstruction",
    )


#: Referenced by no field, so the schema must be told of them.
fact_union_types: list[type] = [
    *(
        union_member_input(
            "FactValueInput",
            FactValueInput,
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
            "FactInput",
            FactInput,
            member,
            f"{member.__name__.removesuffix('Settings')}FactInput",
            kind.value,
        )
        for kind, member in FACT_MEMBERS.items()
    ),
    *(
        union_member_input(
            "RecordedWithInput",
            RecordedWithInput,
            member,
            f"{member.__name__}Input",
            kind.value,
        )
        for kind, member in INSTRUMENT_MEMBERS.items()
    ),
]
