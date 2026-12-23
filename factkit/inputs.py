"""GraphQL inputs of what a dataset was recorded with, and of how its parts were set.

GraphQL has no input unions, so a value and a fact are flat inputs with a `kind`; what each
kind reads is published beside them (:mod:`core.input_unions`), off the strict models.
"""

import datetime

import strawberry

from core.input_unions import union_member_input
from core.inputs import SliceInput
from factkit.facts import FACT_MEMBERS, SETTINGS, FactKind
from factkit.recorded import InstrumentKind, LightPathInstrument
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
    "in_beam": "Whether the light went through it; out, the light goes on as if it were not there",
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
    "dwell_time": "The time spent on a pixel",
    "averaging": "How often a line or frame was averaged",
    "bidirectional": "Whether it scanned both ways",
    "diameter": "Its diameter",
    "inner_diameter": "Up to where a ring blocks the light",
    "angle": "How it was turned, or which way a modulator's stripes run",
    "period": "From one stripe to the next, at the sample",
    "phase": "How far the stripes were shifted; 360 deg is one period",
    "frequency": "How fast it switched the beam",
    "exposure": "Its exposure",
    "gain": "Its gain",
    "offset": "Its offset",
    "voltage": "Its voltage",
    "binning": "Its binning",
    "gate_delay": "When its gate opened, within each laser period",
    "gate_width": "How long its gate was open",
    "dead_time": "How long it is blind after a photon",
    "time_resolution": "How finely a photon's arrival was timed",
    "temperature": "The temperature around it",
    "humidity": "The relative humidity around it, 0-1",
    "co2": "The fraction of CO2 around it",
    "x": "Where it was along x, as the stage reads",
    "y": "Where it was along y, as the stage reads",
    "z": "Where it was along z, as the stage reads",
    "slot": "The slot it was at, by its name",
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
            description="(LABEL) What the data at each position is called. (RECORDED_BY) The id of the detector that recorded it",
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
            default=None, description="(CUSTOM) Settings under the vendor's own names"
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
    description="What a dataset was recorded with: what was there and how it was connected. How it was set is in `facts`"
)
class RecordedWithInput:
    kind: InstrumentKind = strawberry.field(description="What sort of instrument")
    light_path: LightPathInput | None = strawberry.field(
        default=None,
        description="(LIGHT_PATH) Every element the light could meet and every way it could go, for the whole dataset. A turret or wheel lists its `slots`. No element has a `config`",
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
    union_member_input(
        "RecordedWithInput",
        RecordedWithInput,
        LightPathInstrument,
        "LightPathInstrumentInput",
        InstrumentKind.LIGHT_PATH.value,
    ),
]
