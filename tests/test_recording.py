"""What a dataset was recorded with and its recording, over GraphQL."""

import json
from datetime import datetime, timedelta
from itertools import pairwise
from typing import Any
from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from asgiref.sync import sync_to_async
from django.db.models import RestrictedError
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import enums, models
from core.logic import instrument as instrument_logic
from core.logic import vouch
from mikro_server.schema import schema
from tests import seed

AXES = [
    seed.axis("c", enums.AxisType.CHANNEL),
    seed.axis("z", enums.AxisType.SPACE),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

_STATE = """
    mutation State($input: StateRecordingInput!) { stateRecording(input: $input) { id } }
"""

_VALUE = """
    fragment Value on AxisValue {
        __typename
        ... on ConstantValue { quantity number text flag knownBy }
        ... on LinearValue { axis start stop step }
        ... on ListValue { axes numbers unit texts }
        ... on PiecesValue { pieces { where { axis start stop } value {
            ... on LinearValue { axis start stop }
        } } }
    }
"""

_READ = (
    _VALUE
    + """
    query Read($dataset: ID!, $at: [CoordinateInput!]!) {
        arrayDataset(id: $dataset) {
            acquisitionStart
            acquisitionEnd
            recordedWith {
                id
                modality
                parts { key }
                elements { id kind holds slots { name holds } customKind
                    nominal { magnification fieldStrength column material electrodeType resistance basis { of } } }
                edges { source target kind roles via sourcePort targetPort }
            }
            recording {
                startedAt
                endedAt
                stated { kind name of part dependsOn value { ...Value } }
                blocks {
                    __typename index parent kind where { axis start stop step } at { ...Value }
                    ... on RecordedLoop { how combined over { axis start stop step } name times ordered triggeredBy
                        every { ...Value } starts { ...Value } }
                    ... on RecordedHold { how combined role duration { ...Value }
                        stated { kind part value { ...Value } }
                        settings { part kind settings { name dependsOn value { ...Value } } } }
                    ... on RecordedRead { part gives into { axis start stop }
                        duration { ...Value } measuredAt { ...Value } }
                    ... on RecordedReconstruction { how method kernel corrections
                        axes { name size becomes by centerIndex reversed oversampling
                            acceleration referenceLines fraction } }
                    ... on RecordedRoutine { name parts description how steps
                        found { part kind settings { name value { ...Value } } } }
                }
            }
            recordingAt(at: $at) {
                part block start end after needs unsaid calculated
                duration { quantity knownBy }
                held { part kind relation block role untilRead duration { quantity } settings {
                    name quantity number text flag needs knownBy reason
                    lookup { dataset axes indices }
                } }
                stated { kind name of part block relation value { name quantity number text flag needs knownBy reason } }
                lightPath {
                    elements { id slot empty active { id } config { power exposure wavelength mode } }
                    edges { source target roles }
                }
                imaging { magnification { value missing } resolution { missing }
                    pixelAtSample { value source missing } }
            }
        }
    }
"""
)


def constant(**value: object) -> dict:
    return {"kind": "CONSTANT", **value}


def q(quantity: str) -> dict:
    return constant(quantity=quantity)


def listed(axis: str, *numbers: float, unit: str | None = None) -> dict:
    return {"kind": "LIST", "axes": [axis], "numbers": list(numbers), "unit": unit}


def cut(axis: str, start: int | None = None, stop: int | None = None) -> dict:
    return {"axis": axis, "start": start, "stop": stop}


def loop(*axes: str, do: list, **more: object) -> dict:
    return {"kind": "LOOP", "over": [cut(axis) for axis in axes], "do": do, **more}


def claim(kind: str, value: dict, part: str | None = None, **more: object) -> dict:
    return {"kind": kind, "part": part, "value": value, **more}


def of(kind: str, part: str, **settings: object) -> dict:
    return {"kind": kind, "part": part, **settings}


def hold(*settings: dict, **more: object) -> dict:
    return {"kind": "HOLD", "settings": list(settings), **more}


def read(part: str | None, **more: object) -> dict:
    return {"kind": "READ", "part": part, **more}


def block(how: str, *do: dict) -> dict:
    return {"kind": "BLOCK", "how": how, "do": list(do)}


def edge(source: str, target: str, *roles: str) -> dict:
    return {"kind": "LIGHT", "source": source, "target": target, "roles": list(roles)}


def runs(what: str, *way: str) -> list[dict]:
    """Edges of one kind, from each part to the next."""
    return [
        {"kind": what, "source": source, "target": target}
        for source, target in pairwise(way)
    ]


OUT, BACK = "EXCITATION", "EMISSION"
C0: dict[str, Any] = {"into": [cut("c", 0, 1)]}
C1: dict[str, Any] = {"into": [cut("c", 1, 2)]}
FRAME: dict[str, Any] = {"gives": ["y", "x"]}

#: A widefield: two lasers, a filter wheel, two cameras.
WIDEFIELD: dict[str, Any] = {
    "elements": [
        {"kind": "LASER", "id": "violet"},
        {
            "kind": "LASER",
            "id": "blue",
            "identifiers": [{"scope": "UNIT", "value": "laser-7"}],
        },
        {
            "kind": "OBJECTIVE",
            "id": "objective",
            "nominal": {"magnification": 60, "numericalAperture": 1.2},
        },
        {"kind": "STAGE", "id": "stage", "holds": ["sample"]},
        {"kind": "SAMPLE", "id": "sample"},
        {
            "kind": "CHANGER",
            "id": "wheel",
            "slots": [
                {"name": "DAPI", "holds": "dapi"},
                {"name": "GFP", "holds": "gfp"},
                {"name": "open"},
            ],
        },
        {"kind": "FILTER", "id": "dapi"},
        {"kind": "FILTER", "id": "gfp"},
        {"kind": "CAMERA", "id": "left", "nominal": {"pixelSize": "6.5 um"}},
        {"kind": "CAMERA", "id": "right"},
    ],
    "edges": [
        edge("violet", "objective", OUT),
        edge("blue", "objective", OUT),
        edge("objective", "sample", OUT),
        edge("sample", "objective", BACK),
        edge("objective", "wheel", BACK),
        edge("wheel", "left", BACK),
        edge("wheel", "right", BACK),
    ],
}


def widefield(changes: dict[str, dict] | None = None, **more: object) -> dict:
    """The widefield, with some of its parts changed."""
    made = json.loads(json.dumps(WIDEFIELD)) | more
    for element in made["elements"]:
        element |= (changes or {}).get(element["id"], {})
    return made


DEEPER = {"kind": "LINEAR", "axis": "z", "start": "5 mW", "stop": "40 mW"}


def slot(name: str) -> dict:
    return of("CHANGER", "wheel", slot=constant(text=name))


def shot(laser: str, power: dict, exposure: str, **into: object) -> dict:
    return block(
        "TOGETHER",
        hold(of("LASER", laser, power=power), duration=q(exposure)),
        read("left", **FRAME, **into, duration=q(exposure)),
    )


#: DAPI and then GFP in every slice, the blue laser stronger with depth.
TWO_COLOURS = loop(
    "z",
    every=q("1 s"),
    how="IN_TURN",
    do=[
        hold(slot("DAPI"), do=[shot("violet", q("2 mW"), "10 ms", **C0)]),
        hold(slot("GFP"), do=[shot("blue", DEEPER, "50 ms", **C1)], at=q("200 ms")),
    ],
)
STARTED = "2026-03-01T10:00:00+01:00"


async def _run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, variable_values=variables, context_value=ctx)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def _state(ctx: HttpContext, dataset: str, **said: object) -> None:
    await _run(ctx, _STATE, {"input": {"dataset": dataset, **said}})


async def _refusal(ctx: HttpContext, dataset: str, **said: object) -> str:
    result = await schema.execute(
        _STATE,
        variable_values={"input": {"dataset": dataset, **said}},
        context_value=ctx,
    )
    assert result.errors
    return result.errors[0].message


async def _stack(ctx: HttpContext, name: str = "stack") -> str:
    dataset = await seed.create_array_dataset(
        ctx, name, axes=AXES, shapes=[[2, 5, 8, 8]]
    )
    return str(dataset.pk)


async def _scan(ctx: HttpContext, first: str, size: int) -> str:
    axes = [seed.axis(first, enums.AxisType.CHANNEL), *AXES[2:]]
    dataset = await seed.create_array_dataset(
        ctx, "scan", axes=axes, shapes=[[size, 8, 8]]
    )
    return str(dataset.pk)


async def _read(ctx: HttpContext, dataset: str, **at: int) -> dict:
    pins = [{"name": axis, "value": index} for axis, index in at.items()]
    return (await _run(ctx, _READ, {"dataset": dataset, "at": pins}))["arrayDataset"]


async def _asked(ctx: HttpContext, dataset: str, **at: int) -> ExecutionResult:
    """The answer to a position, whatever it is."""
    pins = [{"name": axis, "value": index} for axis, index in at.items()]
    given = {"dataset": dataset, "at": pins}
    result = await schema.execute(_READ, variable_values=given, context_value=ctx)
    assert isinstance(result, ExecutionResult)
    return result


def _blocks(told: dict, kind: str, over: str | None = None) -> list[dict]:
    """A recording's blocks of one kind, or its loops over one axis."""
    return [
        block
        for block in told["recording"]["blocks"]
        if block["__typename"] == kind
        and (over is None or [kept["axis"] for kept in block["over"]] == [over])
    ]


def _held(readout: dict, part: str) -> dict:
    """A part's settings during a read, by name."""
    return {
        setting["name"]: setting
        for held in readout["held"]
        if held["part"] == part
        for setting in held["settings"]
    }


def _moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_one_recording_answers_for_every_position(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two colours through depth: said once, read at any channel and slice."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _state(
        ctx, stack, recordedWith=WIDEFIELD, recording=TWO_COLOURS, startedAt=STARTED
    )

    deep = await _read(ctx, stack, c=1, z=2)
    assert [part["key"] for part in deep["recordedWith"]["parts"]] == ["laser-7"]
    elements = deep["recordedWith"]["elements"]
    wheel = next(e for e in elements if e["id"] == "wheel")
    assert [slot["name"] for slot in wheel["slots"]] == ["DAPI", "GFP", "open"]

    (readout,) = deep["recordingAt"]
    met = {e["id"]: e for e in readout["lightPath"]["elements"]}
    assert set(met) == {"blue", "objective", "stage", "wheel", "left"}
    assert met["blue"]["config"]["power"] == "22.5 mW"
    assert (met["wheel"]["slot"], met["wheel"]["active"]) == ("GFP", {"id": "gfp"})
    assert met["left"]["config"]["exposure"] == "50 ms"
    assert readout["imaging"][0]["magnification"][0]["value"] == 60
    assert [(h["part"], h["relation"]) for h in readout["held"]] == [
        ("blue", "TOGETHER"),
        ("wheel", "AROUND"),
    ]
    assert readout["after"] == "2.2 s"
    assert _moment(readout["start"]) == _moment("2026-03-01T09:00:02.200+00:00")
    assert _moment(readout["end"]) == _moment("2026-03-01T09:00:02.250+00:00")
    assert readout["unsaid"] == []

    (first,) = (await _read(ctx, stack, c=0, z=2))["recordingAt"]
    assert {e["id"] for e in first["lightPath"]["elements"]} == set(met) - {"blue"} | {
        "violet"
    }
    # The dataset's own times come from it.
    assert _moment(deep["acquisitionStart"]) == _moment(STARTED)
    assert _moment(deep["acquisitionEnd"]) == _moment("2026-03-01T09:00:04.250+00:00")


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_blocks_come_back_as_a_list_with_parents(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=TWO_COLOURS)
    recording = (await _read(ctx, stack))["recording"]
    blocks = recording["blocks"]
    assert [(b["index"], b["parent"], b["kind"]) for b in blocks] == [
        (0, None, "LOOP"),
        (1, 0, "HOLD"),
        (2, 1, "BLOCK"),
        (3, 2, "HOLD"),
        (4, 2, "READ"),
        (5, 0, "HOLD"),
        (6, 5, "BLOCK"),
        (7, 6, "HOLD"),
        (8, 6, "READ"),
    ]
    assert blocks[0]["how"] == "IN_TURN" and blocks[0]["ordered"] is True
    assert blocks[0]["every"]["quantity"] == "1.0 second"
    assert blocks[8]["into"] == [cut("c", 1, 2)]
    (blue,) = blocks[7]["settings"]
    assert blue["settings"][0]["dependsOn"] == ["z"]
    assert blue["settings"][0]["value"]["__typename"] == "LinearValue"
    assert recording["startedAt"] is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_routine_is_told_and_changes_no_answer(
    db: None, authenticated_context: HttpContext
) -> None:
    """Everything said of a position is the same as if nobody had mentioned the autofocus."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    lit = hold(
        of("LASER", "blue"),
        do=[read("left", gives=["z", "y", "x"], **C1)],
        at=q("0 s"),
    )
    search = {
        "kind": "ROUTINE",
        "name": "Autofocus",
        "parts": ["stage", "violet", "left"],
        "description": "Searched 10 um, on the first channel",
        "found": [of("STAGE", "stage", z=q("909.711 um"))],
        "steps": [hold(of("LASER", "violet"), do=[read("left", duration=q("10 ms"))])],
    }
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=block("IN_TURN", lit))
    (without,) = (await _read(ctx, stack, c=1, z=0, y=0, x=0))["recordingAt"]
    await _state(ctx, stack, recording=block("IN_TURN", search, lit))
    told = await _read(ctx, stack, c=1, z=0, y=0, x=0)
    routine = told["recording"]["blocks"][1]
    assert routine["kind"] == "ROUTINE" and routine["name"] == "Autofocus"
    assert routine["parts"] == ["stage", "violet", "left"]
    assert routine["steps"] == [2]
    (found,) = routine["found"]
    assert found["part"] == "stage"
    assert found["settings"][0]["value"]["quantity"] == "909.711 micrometer"

    (readout,) = told["recordingAt"]
    for one in (readout, without):
        one.pop("block")  # each block's place in the list
        for held in one["held"]:
            held.pop("block")
    assert readout == without and readout["after"] is not None

    # One that kept running is around what ran, and changes as little.
    lock = {"kind": "ROUTINE", "name": "Focus lock", "parts": ["stage"], "do": [lit]}
    await _state(ctx, stack, recording=block("IN_TURN", lock))
    kept = await _read(ctx, stack, c=1, z=0, y=0, x=0)
    routine, inside = kept["recording"]["blocks"][1:3]
    assert routine["steps"] == [] and inside["parent"] == routine["index"]
    (during,) = kept["recordingAt"]
    during.pop("block")
    for held in during["held"]:
        held.pop("block")
    assert during == without

    by_hand = {"kind": "ROUTINE", "name": "Drug added", "parts": []}
    assert "at least 1" in await _refusal(ctx, stack, recording=by_hand)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_position_left_open_names_what_it_needs(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=TWO_COLOURS)
    (readout,) = (await _read(ctx, stack, c=1))["recordingAt"]
    assert _held(readout, "blue")["power"]["needs"] == ["z"]
    assert _held(readout, "wheel")["slot"]["text"] == "GFP"
    assert readout["after"] is None
    both = (await _read(ctx, stack, z=1))["recordingAt"]
    assert [one["needs"] for one in both] == [["c"], ["c"]]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_file_that_knows_little_says_little(
    db: None, authenticated_context: HttpContext
) -> None:
    """No order, no loops, no detector for one channel, and times for each image."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    images = listed("z", 0, 1.1, 1.9, 3, 4.2, unit="s") | {"knownBy": "MEASURED"}
    root = {
        "kind": "BLOCK",
        "do": [
            hold(of("LASER", "violet"), do=[read("left", **C0, measuredAt=images)]),
            hold(of("LASER", "blue", power=q("1 mW")), do=[read(None, **C1)]),
        ],
    }
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=root, startedAt=STARTED)
    (one,) = (await _read(ctx, stack, c=0, z=3))["recordingAt"]
    met = {e["id"] for e in one["lightPath"]["elements"]}
    assert "violet" in met and "blue" not in met
    assert one["unsaid"] == ["z", "y", "x"]
    assert one["after"] == "3 s"
    (two,) = (await _read(ctx, stack, c=1, z=3))["recordingAt"]
    assert two["part"] is None and two["after"] is None
    assert {"left", "right"} <= {e["id"] for e in two["lightPath"]["elements"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_depletion_beam_is_told_by_its_hold(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    path = widefield()
    path["edges"][1]["roles"] = []
    pulses = block(
        "TOGETHER",
        hold(of("LASER", "violet", power=q("5 uW")), duration=q("100 ps")),
        hold(
            of("LASER", "blue", power=q("150 mW")),
            at=q("150 ps"),
            duration=q("600 ps"),
            role="DEPLETION",
        ),
        read("left", **C0, at=q("750 ps"), duration=q("8 ns")),
    )
    pixel = {"kind": "LOOP", "times": 400, "every": q("25 ns"), "do": [pulses]}
    plain = shot("violet", q("5 uW"), "2 us", **C1)
    plain["do"][1].pop("gives")
    root = loop("y", "x", do=[pixel, plain], how="IN_TURN")
    await _state(ctx, stack, recordedWith=path, recording=root)

    (sted,) = (await _read(ctx, stack, c=0, y=0, x=0))["recordingAt"]
    roles = {e["source"]: e["roles"] for e in sted["lightPath"]["edges"]}
    assert roles["blue"] == ["DEPLETION"]
    assert {h["part"]: h["role"] for h in sted["held"]} == {
        "violet": None,
        "blue": "DEPLETION",
    }
    (confocal,) = (await _read(ctx, stack, c=1, y=0, x=0))["recordingAt"]
    assert "blue" not in {e["id"] for e in confocal["lightPath"]["elements"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_detector_works_in_a_mode_it_has(
    db: None, authenticated_context: HttpContext
) -> None:
    """What a camera can do is its part's; what it did is the recording's."""
    ctx = authenticated_context
    stack = await _stack(ctx)

    def seen_by(*modes: str, **more: object) -> dict:
        return widefield({"left": {"nominal": {"modes": modes}, **more}})

    def movie(**settings: object) -> dict:
        return read("left", settings=[of("CAMERA", "left", **settings)])

    async def mode() -> str:
        (readout,) = (await _read(ctx, stack, c=0))["recordingAt"]
        met = {e["id"]: e for e in readout["lightPath"]["elements"]}
        return met["left"]["config"]["mode"]

    counting = movie(mode=constant(text="COUNTING"))
    switchable = seen_by("INTEGRATING", "COUNTING")
    await _state(ctx, stack, recordedWith=switchable, recording=counting)
    assert await mode() == "COUNTING"

    # An event camera is one whether or not the recording says so.
    await _state(ctx, stack, recordedWith=seen_by("CHANGES"), recording=movie())
    assert await mode() == "CHANGES"
    assert "'COUNTING'" in await _refusal(ctx, stack, recording=counting)

    # Also when it is a part of its own, that other datasets were recorded with too.
    unit = {"identifiers": [{"scope": "UNIT", "value": "evk-4"}]}
    known = seen_by("CHANGES", **unit)
    assert "'COUNTING'" in await _refusal(
        ctx, stack, recordedWith=known, recording=counting
    )
    await _state(ctx, stack, recordedWith=known, recording=movie())
    assert await mode() == "CHANGES"
    assert "at least 1" in await _refusal(ctx, stack, recordedWith=seen_by())


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_cannot_be_so_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    assert "recorded with" in await _refusal(ctx, stack, recording=TWO_COLOURS)

    stage, camera = {"kind": "STAGE", "id": "stage"}, {"kind": "CAMERA", "id": "camera"}
    sample = {"kind": "SAMPLE", "id": "sample"}
    lone = {"kind": "LASER", "id": "x"}
    for wrong, words in (
        (widefield({"violet": {"config": {"power": "1 mW"}}}), "config"),
        (widefield({"sample": {"label": "HeLa cells"}}), "`measures` the dataset"),
        (widefield({"stage": {"holds": ["cells"]}}), "holds 'cells'"),
        (widefield({"left": {"id": "right"}}), "['right'] repeat"),
        (widefield(edges=[edge("wheel", "eyepiece")]), "'eyepiece'"),
        (widefield(edges=[edge("gfp", "left")]), "name the changer"),
        (widefield(edges=[edge("left", "sample")]), "comes out of a CAMERA"),
        (widefield(edges=[edge("sample", "blue")]), "goes into a LASER"),
        (widefield(edges=runs("ELECTRON", "blue", "sample")), "comes out of a LASER"),
        (widefield(edges=runs("WIRE", "left", "sample")), "only an ELECTRODE touches"),
        (widefield(edges=[edge("wheel", "wheel")]), "goes nowhere"),
        (
            {
                "elements": [stage, sample],
                "edges": [{**edge("sample", "stage"), "sourcePort": "1"}],
            },
            "sourcePort",
        ),
        ({"elements": [{**camera, "holds": ["x"]}, lone]}, "holds"),
        (
            {
                "elements": [
                    stage | {"holds": ["bath"]},
                    {"kind": "BATH", "id": "bath", "holds": ["stage"]},
                ]
            },
            "holds itself",
        ),
        ({"instrument": "1", "elements": [stage]}, "Say what recorded it once"),
        ({}, "Say what recorded it once"),
        ({"instrument": "987654"}, "987654"),
    ):
        assert words in await _refusal(ctx, stack, recordedWith=wrong), words
    assert not await models.Instrument.objects.aexists()

    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=TWO_COLOURS)
    power = q("1 mW")
    for settings, words in (
        (of("LASER", "red", power=power), "'red'"),
        (of("LAMP", "blue", power=power), "is a LASER"),
        (of("LASER", "blue", power=q("1 ms")), "unit like watt"),
        (of("LASER", "blue", gain=constant(number=1)), "gain"),
        (of("LASER", "blue", power={**DEEPER, "axis": "t"}), "axis 't'"),
        (slot("Cy5"), "'Cy5'"),
    ):
        root = hold(settings, duration=q("1 s"))
        assert words in await _refusal(ctx, stack, recording=root), settings
    assert "does not make data" in await _refusal(ctx, stack, recording=read("blue"))
    assert "time zone" in await _refusal(ctx, stack, startedAt="2026-03-01T10:00:00")
    assert "not before" in await _refusal(
        ctx, stack, startedAt=STARTED, endedAt="2026-02-01T10:00:00+01:00"
    )
    # What is there no longer fits other parts.
    other = {"elements": [lone]}
    assert "not one of them" in await _refusal(ctx, stack, recordedWith=other)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_is_said_again_replaces_only_itself(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    claim = {"kind": "FIELD_WIDTH", "value": q("200 um")}
    await _state(
        ctx,
        stack,
        recordedWith=WIDEFIELD,
        recording=TWO_COLOURS,
        startedAt=STARTED,
        stated=[claim],
    )
    ended = "2026-03-01T10:05:00+01:00"
    await _state(ctx, stack, recording=read("left"), endedAt=ended)
    told = await _read(ctx, stack)
    assert [b["kind"] for b in told["recording"]["blocks"]] == ["READ"]
    assert told["recording"]["stated"][0]["value"]["quantity"] == "200.0 micrometer"
    assert _moment(told["acquisitionStart"]) == _moment(STARTED)
    assert _moment(told["acquisitionEnd"]) == _moment(ended)
    assert await models.Recording.objects.acount() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_claims_are_the_machines_and_run_over_the_axes(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    angle = {"kind": "LINEAR", "axis": "z", "start": "60 deg", "stop": "64 deg"}
    claims = [
        {"kind": "INCIDENCE_ANGLE", "part": "objective", "value": angle},
        {"kind": "OTHER", "name": "TIRF depth", "value": q("100 nm")},
    ]
    await _state(ctx, stack, recordedWith=WIDEFIELD, stated=claims)
    stated = (await _read(ctx, stack))["recording"]["stated"]
    assert [(c["kind"], c["name"], c["part"], c["dependsOn"]) for c in stated] == [
        ("INCIDENCE_ANGLE", None, "objective", ["z"]),
        ("OTHER", "TIRF depth", None, []),
    ]
    for wrong, words in (
        ([claims[0], claims[0]], "twice"),
        ([{**claims[0], "part": "prism"}], "'prism'"),
        ([{"kind": "DOSE", "value": q("5 mW")}], "e/angstrom**2"),
        ([{"kind": "OTHER", "value": q("5 mW")}], "`name`"),
    ):
        assert words in await _refusal(ctx, stack, stated=wrong)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_came_of_a_setting_stands_on_what_it_came_of(
    db: None, authenticated_context: HttpContext
) -> None:
    """The nearest to the read wins, and a stated pixel is what the path is calculated to."""
    ctx = authenticated_context
    stack = await _stack(ctx)

    def pixel(size: str, **known: str) -> dict:
        return claim("PIXEL_SIZE", {**q(size), **known}, "left")

    def seen(*stated: dict) -> dict:
        return hold(
            of("STAGE", "stage", temperature=q("37 degC")),
            do=[read("left", **FRAME, **C0, stated=list(stated)), read("right", **C1)],
        )

    whole = [pixel("0.2 um"), claim("FIELD_WIDTH", q("200 um"))]
    measured = seen(pixel("0.1 um", knownBy="MEASURED"))
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=measured, stated=whole)
    told = await _read(ctx, stack, c=0)
    (one,) = told["recordingAt"]
    assert [(c["kind"], c["value"]["quantity"]) for c in one["stated"]] == [
        ("PIXEL_SIZE", "0.1 micrometer"),
        ("FIELD_WIDTH", "200 micrometer"),
    ]
    assert _held(one, "stage")["temperature"]["quantity"] == "37 degree_Celsius"
    (camera,) = one["imaging"]
    assert camera["pixelAtSample"][0]["source"] == "STATED"
    (read_,) = [b for b in _blocks(told, "RecordedHold")]
    assert read_["stated"] == []
    (other,) = (await _read(ctx, stack, c=1))["recordingAt"]
    assert other["stated"][0]["value"]["quantity"] == "0.2 micrometer"

    twice = seen(pixel("0.1 um"), pixel("0.2 um"))
    assert "twice" in await _refusal(ctx, stack, recording=twice)
    of_another = seen(claim("PIXEL_SIZE", q("0.1 um"), "right"))
    assert "this is about ['left']" in await _refusal(ctx, stack, recording=of_another)
    # Read back, the path would be calculated with it.
    no_pinhole = seen(claim("PINHOLE_AIRY", {"kind": "CONSTANT", "number": 1}, "left"))
    assert "not a PINHOLE" in await _refusal(ctx, stack, recording=no_pinhole)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_lookup_follows_its_dataset_and_keeps_it(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    measured = await seed.create_array_dataset(
        ctx, "powers", axes=AXES[:2], shapes=[[2, 5]]
    )
    other = await seed.create_array_dataset(
        ctx, "short", axes=AXES[:2], shapes=[[2, 4]]
    )

    def reads(dataset: models.ArrayDataset) -> dict:
        value = {"kind": "LOOKUP", "dataset": str(dataset.pk), "unit": "mW"}
        value |= {"low": 1, "high": 9}
        return hold(of("LASER", "blue", power=value), do=[read("left")])

    refused = await _refusal(ctx, stack, recordedWith=WIDEFIELD, recording=reads(other))
    assert "4 positions along 'z'" in refused
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=reads(measured))
    (readout,) = (await _read(ctx, stack, c=1, z=4))["recordingAt"]
    assert _held(readout, "blue")["power"]["lookup"] == {
        "dataset": str(measured.pk),
        "axes": ["c", "z"],
        "indices": [1, 4],
    }
    with pytest.raises(RestrictedError):
        await sync_to_async(measured.delete)()
    await _state(ctx, stack, recording=read("left"))
    await sync_to_async(measured.delete)()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_recording_is_found_by_its_parts_and_not_signed_yet(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = int(await _stack(ctx))
    await _state(ctx, str(stack), recordedWith=WIDEFIELD)

    def found() -> tuple[list[int], set[int], int]:
        laser = models.Part.objects.get(key="laser-7")
        setup = models.Setup.objects.create(
            name="Room 2", organization_id=laser.organization_id
        )
        models.SetupPart.objects.create(setup=setup, part=laser)
        by_part = instrument_logic.part_dataset_ids(laser)
        by_setup = models.ArrayDataset.objects.filter(
            instrument_logic.setup_datasets(setup)
        )
        assert [d.pk for d in by_setup] == [stack]
        setups = instrument_logic.setups_of_datasets([stack], laser.organization_id)
        return [row["id"] for row in by_part], setups, setup.pk

    by_part, setups, setup = await sync_to_async(found)()
    assert by_part == [stack]
    assert setups == {setup}

    def problems() -> list[str]:
        organization = models.ArrayDataset.objects.get(pk=stack).organization
        built = vouch.manifest([("dataset", stack)], organization=organization)
        assert not built.exportable
        return [said for node in built.nodes for said in node.problems]

    assert any("recording" in said for said in await sync_to_async(problems)())


_CREATE = """
    mutation Create($input: CreateArrayDatasetInput!) {
        createArrayDataset(input: $input) { id }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_upload_says_it_all_or_makes_nothing(
    db: None, authenticated_context: HttpContext
) -> None:
    """One call makes the dataset and its recording; a wrong value makes neither."""
    ctx = authenticated_context
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key="stack",
        bucket="zarr",
        shape=[2, 5, 8, 8],
        chunks=[1, 1, 8, 8],
        version="3",
        dtype="uint16",
        populated=True,
    )
    given = {
        "name": "Uploaded",
        "data": str(store.pk),
        "axes": [{"name": a.name, "type": a.type.value} for a in AXES],
        "recording": TWO_COLOURS,
        "startedAt": STARTED,
    }

    async def refused(sent: dict) -> str:
        result = await schema.execute(
            _CREATE, variable_values={"input": sent}, context_value=ctx
        )
        assert result.errors
        return result.errors[0].message

    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        assert "recorded with" in await refused(given)
        given["recordedWith"] = WIDEFIELD
        short = hold(
            of("LASER", "blue", power=listed("c", 1, unit="mW")), do=[read("left")]
        )
        assert "2 along c" in await refused({**given, "recording": short})
        assert not await models.ArrayDataset.objects.filter(name="Uploaded").aexists()
        made = await _run(ctx, _CREATE, {"input": given})

    uploaded = made["createArrayDataset"]["id"]
    told = await _read(ctx, uploaded, c=1, z=4)
    (readout,) = told["recordingAt"]
    assert _held(readout, "blue")["power"]["quantity"] == "40 milliwatt"
    assert _moment(told["acquisitionStart"]) == _moment(STARTED)

    await models.ArrayDataset.objects.filter(pk=uploaded).aupdate(key="mask")
    assert "computed from" in await _refusal(ctx, uploaded, recording=read("left"))


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_anchor_takes_no_slots(
    db: None, authenticated_context: HttpContext
) -> None:
    """The per-anchor form says what one image had in the beam, not what there was."""
    ctx = authenticated_context
    wheel = {"kind": "CHANGER", "id": "wheel", "slots": [{"name": "open"}]}
    path = {"elements": [wheel]}
    result = await schema.execute(
        """mutation Anchor($dataset: ID!, $path: LightPathInput!) {
            createCoordinateAnchor(input: { dataset: $dataset, anchor: {
                axisAnchors: [], microscope: { lightPath: $path }
            }}) { id }
        }""",
        variable_values={"dataset": await _stack(ctx), "path": path},
        context_value=ctx,
    )
    assert result.errors and "`recordedWith`" in result.errors[0].message


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_value_says_how_it_is_known(
    db: None, authenticated_context: HttpContext
) -> None:
    """A part speaks for itself, and the whole for the parts that do not."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    pieces = [
        {"where": [cut("c", 0, 1)], "value": q("1 mW") | {"knownBy": "MEASURED"}},
        {"where": [cut("c", 1, 2)], "value": q("2 mW")},
    ]
    power = {"kind": "PIECES", "pieces": pieces, "knownBy": "SET"}
    why = "what a laser of this name has"
    wavelength = q("488 nm") | {"knownBy": "ASSUMED", "reason": why}
    root = hold(
        of("LASER", "blue", power=power, wavelength=wavelength), do=[read("left")]
    )
    await _state(ctx, stack, recordedWith=WIDEFIELD, recording=root)

    async def known(**at: int) -> dict[str, str | None]:
        (readout,) = (await _read(ctx, stack, **at))["recordingAt"]
        blue = _held(readout, "blue")
        return {name: setting["knownBy"] for name, setting in blue.items()}

    assert await known(c=0) == {"wavelength": "ASSUMED", "power": "MEASURED"}
    assert (await known(c=1))["power"] == "SET"
    assert (await known())["power"] is None
    (readout,) = (await _read(ctx, stack, c=0))["recordingAt"]
    blue = _held(readout, "blue")
    assert (blue["wavelength"]["reason"], blue["power"]["reason"]) == (why, None)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_guess_is_explained_and_never_wins(
    db: None, authenticated_context: HttpContext
) -> None:
    """What nobody read off has a reason, and stays out where something around it knows."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    guess = {"knownBy": "ASSUMED", "reason": "what such lasers do"}

    def powered(value: dict, inside: dict | None = None) -> dict:
        does = [read("left")]
        if inside is not None:
            does = [hold(of("LASER", "blue", power=inside), do=does)]
        return hold(of("LASER", "blue", power=value), do=does)

    parts = [{"where": [cut("c", 0, 1)], "value": q("2 mW") | guess}]
    pieces = {"kind": "PIECES", "pieces": parts}
    total = {"kind": "SUM", "values": [q("2 mW") | guess, listed("c", 1, 2, unit="mW")]}
    measured = q("1 mW") | {"knownBy": "MEASURED"}
    for wrong, words in (
        (powered(q("1 mW") | {"knownBy": "ASSUMED"}), "`reason`"),
        (powered(q("1 mW") | {"knownBy": "INFERRED"}), "`reason`"),
        (powered(q("1 mW") | {"reason": "because"}), "`knownBy`"),
        (powered(measured, q("2 mW") | guess), "leave the assumption out"),
        (powered(q("1 mW"), pieces), "leave the assumption out"),
        (powered(q("1 mW"), total), "leave the assumption out"),
    ):
        assert words in await _refusal(
            ctx, stack, recordedWith=WIDEFIELD, recording=wrong
        )
    refused = await _refusal(
        ctx,
        stack,
        recordedWith=WIDEFIELD,
        recording=read("left", stated=[claim("FIELD_WIDTH", q("1 um") | guess)]),
        stated=[claim("FIELD_WIDTH", q("2 um"))],
    )
    assert "`stated` of all of it" in refused

    worked_out = {"knownBy": "INFERRED", "reason": "from the slider's position"}
    for fine in (
        powered(q("2 mW") | guess, measured),
        powered(q("2 mW") | guess, q("3 mW") | guess),
        powered(measured, q("2 mW") | worked_out),
    ):
        await _state(ctx, stack, recordedWith=WIDEFIELD, recording=fine)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_is_calculated_from_a_guess_is_one(
    db: None, authenticated_context: HttpContext
) -> None:
    """An assumed magnification makes an assumed pixel, and one that was stated goes first."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    path = widefield()
    objective = next(e for e in path["elements"] if e["id"] == "objective")
    assert objective["nominal"]["magnification"] == 60
    objective["nominal"]["basis"] = [
        {"of": "magnification", "knownBy": "ASSUMED", "reason": "the usual one"}
    ]
    guess = {"knownBy": "ASSUMED", "reason": "never binned here"}
    root = hold(
        of("CAMERA", "left", binning=constant(number=1) | guess),
        slot("GFP") | {"slot": constant(text="GFP") | guess},
        do=[read("left", **FRAME)],
    )
    pixel = claim("PIXEL_SIZE", q("0.2 um"), "left")
    await _state(ctx, stack, recordedWith=path, recording=root, stated=[pixel])
    (readout,) = (await _read(ctx, stack, c=0))["recordingAt"]
    (camera,) = readout["imaging"]
    stated, calculated = camera["pixelAtSample"]
    assert (stated["source"], stated["missing"]) == ("STATED", [])
    assert calculated["source"] == "PATH"
    told = " ".join(calculated["missing"])
    assert "magnification of 'objective' (the usual one)" in told
    assert "binning of 'left' (never binned here)" in told

    del objective["nominal"]["basis"]
    pixel["value"] |= guess
    await _state(ctx, stack, recordedWith=path, recording=root, stated=[pixel])
    (readout,) = (await _read(ctx, stack, c=0))["recordingAt"]
    first, *_ = readout["imaging"][0]["magnification"]
    assert first["value"] == 60


def test_what_a_kind_needs_is_published_as_needed() -> None:
    """A generated client must not think the pieces, or what a loop repeats, optional."""
    sdl = schema.as_str()
    for member, field in (
        ("PiecesValueInput", "pieces: [PieceInput!]!"),
        ("SumValueInput", "values: [AxisValueInput!]!"),
        ("ListValueInput", "axes: [String!]!"),
        ("HoldInput", "settings: [SettingsInput!]!"),
        ("LaserSettingsInput", "part: ID!"),
    ):
        body = sdl.split(f"input {member} ")[1].split("\n}")[0]
        assert field in body, member
    assert 'union: "RecordingBlockInput"' in sdl


# ---- Scanners and electron microscopes ----

#: A 3 T scanner.
MR: dict[str, Any] = {
    "elements": [
        {"kind": "CONSOLE", "id": "scanner"},
        {"kind": "MAGNET", "id": "magnet", "nominal": {"fieldStrength": "3 T"}},
        {"kind": "GRADIENT", "id": "gradients"},
        {
            "kind": "COIL",
            "id": "body",
            "nominal": {"transmits": True, "receives": False},
        },
        {"kind": "COIL", "id": "head", "nominal": {"transmits": False}},
        {"kind": "STAGE", "id": "table", "holds": ["sample"]},
        {"kind": "SAMPLE", "id": "sample"},
        {"kind": "SHIM", "id": "shim"},
        {"kind": "CUSTOM", "id": "ecg", "customKind": "electrocardiograph"},
    ],
    "edges": [
        *runs("FIELD", "magnet", "sample"),
        *runs("FIELD", "gradients", "sample"),
        *runs("RADIO", "body", "sample", "head"),
        *runs("WIRE", "ecg", "scanner"),
    ],
}


def raw(name: str, size: int | None, *becomes: str, **more: object) -> dict:
    return {"name": name, "size": size, "becomes": list(becomes), **more}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_mr_scan_is_calculated_from_its_lines(
    db: None, authenticated_context: HttpContext
) -> None:
    """An inversion recovery EPI: TE is when the middle line was, TI how long before the excitation."""
    ctx = authenticated_context
    scan = await _scan(ctx, "volume", 3)
    lines = loop(
        "ky",
        at=q("20 ms"),
        every=q("0.5 ms"),
        how="IN_TURN",
        do=[read("head", gives=["kx"], at=q("0 ms"))],
    )
    image = {
        "kind": "RECONSTRUCTION",
        "how": "IN_TURN",
        "axes": [
            raw("ky", 96, "y", by="FOURIER", centerIndex=32, reversed=True)
            | {"acceleration": 2, "referenceLines": 24, "fraction": 0.75},
            raw("kx", 256, "x", by="FOURIER", oversampling=2),
        ],
        "method": "GRAPPA",
        "corrections": ["DIS2D"],
        "do": [
            hold(of("COIL", "body"), role="INVERSION", at=q("-900 ms")),
            hold(
                of("COIL", "body", voltage=q("210 V")),
                stated=[
                    claim("FLIP_ANGLE", q("90 deg"), "body"),
                    claim("MULTIBAND_FACTOR", constant(number=2), "body"),
                    claim("SELECTS", constant(text="WATER"), "body"),
                ],
                role="EXCITATION",
                at=q("0 ms"),
                duration=q("3 ms"),
            ),
            hold(
                of(
                    "GRADIENT",
                    "gradients",
                    strength=q("40 mT/m"),
                    directionX=listed("volume", 0, 1, 0.6),
                ),
                stated=[
                    claim("B_VALUE", listed("volume", 0, 1000, 2000, unit="s/mm**2"))
                ],
                role="DIFFUSION",
            ),
            lines,
        ],
    }
    root = hold(
        of("CONSOLE", "scanner", nucleus=constant(text="H1")),
        of("STAGE", "table", z=q("-12 mm"), patientPosition=constant(text="HFS")),
        {"kind": "SHIM", "part": "shim"}
        | {"named": [{"name": "Z2", "value": constant(number=7)}]},
        do=[loop("volume", every=q("2300 ms"), triggeredBy="ecg", do=[image])],
    )
    stated = [
        {"kind": "SAR", "of": "whole body", "value": q("0.1 W/kg")},
        {"kind": "SAR", "of": "head", "value": q("0.4 W/kg")},
        {"kind": "B1_RMS", "value": q("1.5 uT")},
        {"kind": "DB_DT", "value": q("10.6 T/s")},
        {"kind": "SEQUENCE", "of": "name", "value": constant(text="ep2d_diff")},
    ]
    await _state(ctx, scan, recordedWith=MR, recording=root, stated=stated)

    told = await _read(ctx, scan, volume=1)
    with_ = told["recordedWith"]
    assert with_["modality"] == "MR"
    parts = {part["id"]: part for part in with_["elements"]}
    assert parts["magnet"]["nominal"]["fieldStrength"] == "3 T"
    assert parts["table"]["holds"] == ["sample"] and parts["shim"]["kind"] == "SHIM"
    assert [edge["kind"] for edge in with_["edges"]] == [
        *("FIELD", "FIELD", "RADIO", "RADIO", "WIRE")
    ]
    claims = told["recording"]["stated"]
    assert [claim["of"] for claim in claims] == [
        "whole body",
        "head",
        None,
        None,
        "name",
    ]

    (volumes,) = _blocks(told, "RecordedLoop", over="volume")
    assert volumes["triggeredBy"] == "ecg"
    (made,) = _blocks(told, "RecordedReconstruction")
    assert (made["method"], made["kernel"], made["corrections"]) == (
        "GRAPPA",
        None,
        ["DIS2D"],
    )
    assert made["axes"][0] == {
        "name": "ky",
        "size": 96,
        "becomes": ["y"],
        "by": "FOURIER",
        "centerIndex": 32,
        "reversed": True,
        "oversampling": None,
        "acceleration": 2,
        "referenceLines": 24,
        "fraction": 0.75,
    }

    (readout,) = told["recordingAt"]
    assert readout["part"] == "head" and readout["calculated"] == ["y", "x"]
    assert readout["unsaid"] == [] and readout["needs"] == []
    assert readout["lightPath"] is None and readout["imaging"] == []
    assert _held(readout, "scanner")["nucleus"]["text"] == "H1"
    assert _held(readout, "table")["patient_position"]["text"] == "HFS"
    pulses = {h["role"]: h for h in readout["held"] if h["role"]}
    assert list(pulses) == ["INVERSION", "EXCITATION", "DIFFUSION"]
    assert {pulse["relation"] for pulse in pulses.values()} == {"BEFORE"}
    tipped = {one["name"]: one for one in pulses["EXCITATION"]["settings"]}
    assert tipped["voltage"]["quantity"] == "210 volt"
    came = {one["kind"]: one for one in readout["stated"]}
    assert came["FLIP_ANGLE"]["value"]["quantity"] == "90 degree"
    assert came["FLIP_ANGLE"]["block"] == pulses["EXCITATION"]["block"]
    assert came["MULTIBAND_FACTOR"]["value"]["number"] == 2
    assert came["B_VALUE"]["value"]["quantity"] == "1000 second / millimeter ** 2"
    assert came["B_VALUE"]["relation"] == "BEFORE" and came["B_VALUE"]["part"] is None
    # What it said of the whole recording comes last.
    assert came["SEQUENCE"]["block"] is None
    assert [one["kind"] for one in readout["stated"]][-5:] == [
        one["kind"] for one in stated
    ]
    assert pulses["EXCITATION"]["untilRead"] == "36 ms"  # TE
    assert pulses["INVERSION"]["untilRead"] == "936 ms"  # less TE: TI
    assert pulses["DIFFUSION"]["untilRead"] is None
    diffusion = _held(readout, "gradients")
    assert diffusion["strength"]["quantity"] == "40 millitesla / meter"
    assert diffusion["direction_x"]["number"] == 1
    assert readout["after"] == "2.32 s"  # its first line
    (line,) = (await _read(ctx, scan, volume=0, ky=2))["recordingAt"]
    assert line["after"] == "21 ms"
    refused = await _asked(ctx, scan, ky=96)
    assert refused.errors and "0 to 95 along 'ky'" in refused.errors[0].message

    unsized = {**image, "axes": [raw("ky", None, "y"), raw("kx", None, "x")]}
    await _state(ctx, scan, recording=unsized)
    refused = await _asked(ctx, scan, ky=0)
    assert refused.errors and "how many 'ky'" in refused.errors[0].message

    for block_, words in (
        (
            hold(of("GRADIENT", "gradients"), stated=[claim("B_VALUE", q("5 ms"))]),
            "like '1000 s/mm**2'",
        ),
        (
            hold(
                of("GRADIENT", "gradients"),
                stated=[claim("TRAJECTORY", constant(text="ZIGZAG"))],
            ),
            "'ZIGZAG'",
        ),
        (hold(of("COIL", "head"), role="EXCITATION"), "does not transmit"),
        (hold(of("COIL", "head", voltage=q("9 V"))), "does not transmit"),
        (
            hold(of("COIL", "head"), stated=[claim("FLIP_ANGLE", q("9 deg"))]),
            "does not transmit",
        ),
        (
            hold(of("COIL", "body"), stated=[claim("B_VALUE", q("0 s/mm**2"), "head")]),
            "this is about ['body']",
        ),
        (hold(of("COIL", "body"), role="DIFFUSION"), "the gradients"),
        (hold(of("COIL", "body"), role="FLOW_ENCODING"), "the gradients"),
        (hold(of("GRADIENT", "gradients"), role="REFOCUSING"), "a coil"),
        (hold(of("COIL", "body"), role="DEPLETION"), "what light was for"),
        (read("body"), "'head'"),
        (loop("y", do=[image]), "already runs over it"),
    ):
        assert words in await _refusal(ctx, scan, recording=block_)
    twice = [stated[0], stated[0]]
    assert "`of` what each is" in await _refusal(ctx, scan, stated=twice)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_tilt_series_tilts_along_its_axis(
    db: None, authenticated_context: HttpContext
) -> None:
    """One loop over the tilt, and a dose the microscope adds up."""
    ctx = authenticated_context
    series = await _scan(ctx, "tilt", 3)
    microscope = {
        "elements": [
            {
                "kind": "ELECTRON_SOURCE",
                "id": "gun",
                "nominal": {"emitter": "COLD_FIELD"},
            },
            {
                "kind": "ELECTRON_LENS",
                "id": "objective",
                "nominal": {"column": "OBJECTIVE"},
            },
            {"kind": "APERTURE", "id": "small", "nominal": {"diameter": "40 um"}},
            {
                "kind": "STAGE",
                "id": "stage",
                "nominal": {"cryo": True},
                "holds": ["sample"],
            },
            {"kind": "SAMPLE", "id": "sample"},
            {"kind": "DETECTOR", "id": "haadf", "nominal": {"modes": ["COUNTING"]}},
        ],
        "edges": runs("ELECTRON", "gun", "small", "objective", "sample", "haadf"),
    }

    def ring(**settings: object) -> dict:
        return of("DETECTOR", "haadf", **settings)

    tilts = {"kind": "LINEAR", "axis": "tilt", "start": "-60 deg", "stop": "60 deg"}
    adds = {"kind": "LINEAR", "axis": "tilt", "start": "3 e/angstrom**2"}
    dark = ring(
        signal=constant(text="HIGH_ANGLE_DARK_FIELD"),
    )
    seen = [
        claim("INNER_COLLECTION_ANGLE", q("60 mrad"), "haadf"),
        claim("OUTER_COLLECTION_ANGLE", q("200 mrad"), "haadf"),
    ]
    root = hold(
        of("ELECTRON_SOURCE", "gun", voltage=q("300 kV")),
        of("APERTURE", "small", inBeam=constant(flag=False)),
        do=[
            loop(
                "tilt",
                do=[
                    hold(
                        of("STAGE", "stage", tilt=tilts),
                        do=[
                            loop(
                                "y",
                                "x",
                                do=[read("haadf", settings=[dark], stated=seen)],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    dose = {
        "kind": "DOSE",
        "value": {**adds, "step": "3 e/angstrom**2"},
    }
    mode = claim("ACQUISITION_MODE", constant(text="STEM"))
    stated = [dose, mode]
    await _state(ctx, series, recordedWith=microscope, recording=root, stated=stated)

    told = await _read(ctx, series, tilt=2)
    em = told["recordedWith"]
    assert em["modality"] == "EM"
    assert em["elements"][1]["nominal"]["column"] == "OBJECTIVE"
    (readout,) = told["recordingAt"]
    assert _held(readout, "stage")["tilt"]["quantity"] == "60 degree"
    assert _held(readout, "gun")["voltage"]["quantity"] == "300 kilovolt"
    assert _held(readout, "small")["in_beam"]["flag"] is False
    assert _held(readout, "haadf")["signal"]["text"] == "HIGH_ANGLE_DARK_FIELD"
    assert told["recording"]["stated"][0]["dependsOn"] == ["tilt"]
    came = {one["kind"]: one["value"] for one in readout["stated"]}
    assert came["INNER_COLLECTION_ANGLE"]["quantity"] == "60 milliradian"
    assert came["DOSE"]["quantity"].startswith("9 ")
    assert came["ACQUISITION_MODE"]["text"] == "STEM"
    assert readout["lightPath"] is None and readout["imaging"] == []

    angles = [
        claim("INNER_COLLECTION_ANGLE", q("300 mrad"), "haadf"),
        claim("OUTER_COLLECTION_ANGLE", q("200 mrad"), "haadf"),
    ]
    wide = read("haadf", settings=[dark], stated=angles)
    assert "above the outer" in await _refusal(ctx, series, recording=wide)
    loud = read("haadf", settings=[ring(signal=constant(text="LOUD"))])
    assert "'LOUD'" in await _refusal(ctx, series, recording=loud)
    summing = read("haadf", settings=[ring(mode=constant(text="INTEGRATING"))])
    assert "'INTEGRATING'" in await _refusal(ctx, series, recording=summing)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_ct_turns_a_thousand_times_for_one_volume(
    db: None, authenticated_context: HttpContext
) -> None:
    """The projections are in no axis of the volume, and are still told."""
    ctx = authenticated_context
    scan = await _scan(ctx, "energy", 2)
    scanner = {
        "elements": [
            {"kind": "CONSOLE", "id": "scanner", "manufacturer": "Siemens"},
            {"kind": "XRAY_TUBE", "id": "tube", "nominal": {"material": "W"}},
            {
                "kind": "GANTRY",
                "id": "gantry",
                "nominal": {"bore": "70 cm"},
                "holds": ["tube", "rows"],
            },
            {"kind": "STAGE", "id": "table", "holds": ["patient"]},
            {"kind": "SAMPLE", "id": "patient"},
            {"kind": "DETECTOR", "id": "rows"},
            {"kind": "CUSTOM", "id": "pump", "customKind": "injector"},
        ],
        "edges": runs("XRAY", "tube", "patient", "rows"),
    }
    turned = {"kind": "LINEAR", "axis": "projection", "start": "0 deg", "step": "1 deg"}
    tube = of("XRAY_TUBE", "tube", voltage=listed("energy", 80, 140, unit="kV"))
    wide = [
        claim("ROW_WIDTH", q("0.6 mm"), "rows"),
        claim("COLLIMATION", q("38.4 mm"), "rows"),
    ]
    rate = {"name": "rate", "value": q("3 ml/s")}
    root = hold(
        of("STAGE", "table"),
        {"kind": "CUSTOM", "part": "pump", "named": [rate]},
        stated=[claim("PITCH", constant(number=0.8), "table")],
        do=[
            loop(
                "energy",
                do=[
                    {
                        "kind": "RECONSTRUCTION",
                        "axes": [
                            raw("projection", 1000, "y", "x", by="PROJECTION"),
                            raw("column", 736, "y", "x", by="PROJECTION"),
                        ],
                        "method": "iterative",
                        "kernel": "B30f",
                        "do": [
                            loop(
                                "projection",
                                do=[
                                    hold(
                                        of("GANTRY", "gantry", angle=turned),
                                        tube,
                                        do=[
                                            read(
                                                "rows",
                                                gives=["column"],
                                                duration=q("1 ms"),
                                                stated=wide,
                                            )
                                        ],
                                    )
                                ],
                            )
                        ],
                    }
                ],
            )
        ],
    )
    stated = [
        {"kind": "CT_DOSE_INDEX", "value": q("12 mGy")},
        {"kind": "TUBE_CHARGE", "part": "tube", "value": q("125 mA*s")},
        {
            "kind": "DOSE_LENGTH_PRODUCT",
            "of": "32 cm phantom",
            "value": q("500 mGy*cm"),
        },
        claim("ACQUISITION_MODE", constant(text="SPIRAL")),
    ]
    await _state(ctx, scan, recordedWith=scanner, recording=root, stated=stated)

    told = await _read(ctx, scan, energy=1)
    ct = told["recordedWith"]
    assert ct["modality"] == "CT"
    assert ct["elements"][1]["nominal"]["material"] == "W"
    assert ct["elements"][2]["holds"] == ["tube", "rows"]
    (readout,) = told["recordingAt"]
    assert _held(readout, "tube")["voltage"]["quantity"] == "140 kilovolt"
    assert _held(readout, "gantry")["angle"]["needs"] == ["projection"]
    came = {one["kind"]: one["value"] for one in readout["stated"]}
    assert came["ROW_WIDTH"]["quantity"] == "0.6 millimeter"
    assert came["PITCH"]["number"] == 0.8
    assert readout["calculated"] == ["y", "x"]
    (made,) = _blocks(told, "RecordedReconstruction")
    assert (made["method"], made["kernel"]) == ("iterative", "B30f")
    assert _held(readout, "pump")["rate"]["quantity"] == "3 milliliter / second"
    assert len(told["recording"]["stated"]) == 4
    (one,) = (await _read(ctx, scan, energy=1, projection=90))["recordingAt"]
    assert _held(one, "gantry")["angle"]["quantity"] == "90 degree"


RIG: dict[str, Any] = {
    "elements": [
        {
            "kind": "ELECTRODE",
            "id": "pipette",
            "nominal": {"electrodeType": "PATCH_PIPETTE", "resistance": "5 Mohm"},
        },
        {"kind": "HEADSTAGE", "id": "headstage", "model": "CV-7B"},
        {"kind": "AMPLIFIER", "id": "amplifier", "model": "MultiClamp 700B"},
        {"kind": "DIGITIZER", "id": "digitizer", "nominal": {"bits": 16}},
        {"kind": "BATH", "id": "bath", "holds": ["cell"]},
        {"kind": "SAMPLE", "id": "cell"},
    ],
    "edges": [
        *runs("WIRE", "cell", "pipette", "headstage", "amplifier"),
        {
            **runs("WIRE", "amplifier", "digitizer")[0],
            "sourcePort": "primary output",
            "targetPort": "AI0",
        },
    ],
}


async def _sweeps(ctx: HttpContext, count: int) -> str:
    axes = [
        seed.axis("sweep", enums.AxisType.CHANNEL),
        seed.axis("t", enums.AxisType.TIME),
    ]
    dataset = await seed.create_array_dataset(
        ctx, "patched", axes=axes, shapes=[[count, 100]]
    )
    return str(dataset.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_patched_cell_is_stepped_through_voltages(
    db: None, authenticated_context: HttpContext
) -> None:
    """One trace per sweep: a step that grows, a drug from the third on, a drifting access."""
    ctx = authenticated_context
    cell = await _sweeps(ctx, 4)
    rest = of("HEADSTAGE", "headstage", voltage=q("-70 mV"))
    steps = {"kind": "LINEAR", "axis": "sweep", "start": "-60 mV", "step": "20 mV"}
    step = of("HEADSTAGE", "headstage", voltage=steps)
    solution = {
        "kind": "LIST",
        "axes": ["sweep"],
        "texts": ["ACSF", "ACSF", "TTX", "TTX"],
    }
    root = hold(
        of("HEADSTAGE", "headstage", clamp=constant(text="VOLTAGE_CLAMP")),
        of("AMPLIFIER", "amplifier", lowPass=q("10 kHz")),
        of("BATH", "bath", temperature=q("32 degC"), solution=solution),
        do=[
            loop(
                "sweep",
                every=q("5 s"),
                how="TOGETHER",
                do=[
                    read("headstage", gives=["t"], duration=q("1 s")),
                    block(
                        "IN_TURN",
                        hold(rest, duration=q("100 ms")),
                        hold(step, duration=q("500 ms")),
                        hold(rest, duration=q("400 ms")),
                    ),
                ],
            )
        ],
    )
    stated = [
        {
            "kind": "SERIES_RESISTANCE",
            "part": "headstage",
            "value": listed("sweep", 12, 12, 13, 15, unit="Mohm"),
        },
    ]
    await _state(
        ctx, cell, recordedWith=RIG, recording=root, stated=stated, startedAt=STARTED
    )

    told = await _read(ctx, cell, sweep=2)
    rig = told["recordedWith"]
    assert rig["modality"] == "RIG"
    assert rig["elements"][0]["nominal"]["electrodeType"] == "PATCH_PIPETTE"
    assert rig["elements"][0]["nominal"]["resistance"] == "5 MΩ"
    assert rig["edges"][-1]["targetPort"] == "AI0"
    assert [edge["source"] for edge in rig["edges"]] == [
        *("cell", "pipette", "headstage", "amplifier")
    ]
    (readout,) = told["recordingAt"]
    assert readout["part"] == "headstage" and readout["after"] == "10 s"
    assert _held(readout, "bath")["solution"]["text"] == "TTX"
    assert _held(readout, "amplifier")["low_pass"]["quantity"] == "10 kilohertz"
    levels = [
        (setting["quantity"], held["duration"]["quantity"])
        for held in sorted(readout["held"], key=lambda one: one["block"])
        for setting in held["settings"]
        if setting["name"] == "voltage"
    ]
    assert levels == [
        ("-70 millivolt", "100 millisecond"),
        ("-20 millivolt", "500 millisecond"),
        ("-70 millivolt", "400 millisecond"),
    ]
    (access,) = readout["stated"]
    assert access["value"]["quantity"] == "13 megaohm" and access["block"] is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_rig_that_cannot_have_recorded_it_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    cell = await _sweeps(ctx, 2)

    def head(**settings: object) -> dict:
        return read("headstage", settings=[of("HEADSTAGE", "headstage", **settings)])

    clamped = constant(text="CURRENT_CLAMP")
    for root, words in (
        (head(clamp=clamped, voltage=q("-70 mV")), "leaves the voltage to the cell"),
        (head(clamp=constant(text="PATCHED")), "'PATCHED'"),
        (head(highPass=q("10 kHz"), lowPass=q("300 Hz")), "never smaller"),
        (head(seriesCompensation=constant(number=70)), "`series_compensation`"),
        (read("bath"), "'bath'"),
    ):
        assert words in await _refusal(ctx, cell, recordedWith=RIG, recording=root)
    bits = {"elements": [{"kind": "ELECTRODE", "id": "tip", "nominal": {"bits": 16}}]}
    assert "bits" in await _refusal(ctx, cell, recordedWith=bits)


# ---- Tables ----

_TABLE = """
    mutation Table($input: CreateTableDatasetInput!) { createTableDataset(input: $input) { id } }
"""
_STATE_TABLE = """
    mutation State($input: StateTableRecordingInput!) { stateTableRecording(input: $input) { id } }
"""
_READ_TABLE = _READ.replace("arrayDataset(id: $dataset)", "tableDataset(id: $dataset)")
_READ_TABLE = _READ_TABLE.replace("acquisitionStart", "").replace("acquisitionEnd", "")

EVENTS = [
    {"name": "t", "dtype": "BIGINT", "axisType": "TIME", "unit": "microsecond"},
    {"name": "y", "dtype": "INTEGER", "axisType": "SPACE"},
    {"name": "x", "dtype": "INTEGER", "axisType": "SPACE"},
    {"name": "brighter", "dtype": "BOOLEAN"},
]
LIT = hold(
    of("LASER", "blue", power=q("2 mW")),
    do=[read("left", gives=["t", "y", "x"], duration=q("10 s"))],
)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_table_of_events_says_how_it_was_recorded(
    db: None, authenticated_context: HttpContext
) -> None:
    """An event camera: a row per event, with its own time, from one long read."""
    ctx = authenticated_context
    given = await seed.table_input(
        ctx,
        "events",
        EVENTS,
        recordedWith=WIDEFIELD,
        recording=LIT,
        startedAt=STARTED,
        stated=[claim("FIELD_WIDTH", q("200 um"))],
    )
    table = (await _run(ctx, _TABLE, {"input": given}))["createTableDataset"]["id"]

    async def asked(**at: int) -> ExecutionResult:
        pins = [{"name": axis, "value": index} for axis, index in at.items()]
        given = {"dataset": table, "at": pins}
        result = await schema.execute(
            _READ_TABLE, variable_values=given, context_value=ctx
        )
        assert isinstance(result, ExecutionResult)
        return result

    async def refused(**said: object) -> str:
        given = {"input": {"table": table, **said}}
        result = await schema.execute(
            _STATE_TABLE, variable_values=given, context_value=ctx
        )
        assert result.errors
        return result.errors[0].message

    result = await asked(y=700, x=2)
    assert not result.errors, result.errors
    assert result.data is not None
    told = result.data["tableDataset"]
    assert told["recordedWith"]["parts"][0]["key"] == "laser-7"
    assert [b["kind"] for b in told["recording"]["blocks"]] == ["HOLD", "READ"]
    assert _moment(told["recording"]["startedAt"]) == _moment(STARTED)
    (readout,) = told["recordingAt"]
    assert (readout["part"], readout["needs"]) == ("left", [])
    assert _moment(readout["end"]) - _moment(readout["start"]) == timedelta(seconds=10)
    assert _held(readout, "blue")["power"]["quantity"] == "2 milliwatt"
    assert "left" in {e["id"] for e in readout["lightPath"]["elements"]}

    # The row says when it was. The recording has nothing to count there.
    result = await asked(t=3)
    assert result.errors
    assert "are measured and no positions" in result.errors[0].message
    steps = loop("t", do=[read("left", gives=["y", "x"])])
    assert "counts through 't'" in await refused(recording=steps)
    follows = {"kind": "LINEAR", "axis": "t", "start": "1 um", "step": "1 um"}
    said = [claim("FIELD_WIDTH", follows)]
    assert "are measured and no positions" in await refused(stated=said)

    # Said again, it replaces only itself.
    given = {"input": {"table": table, "recording": read("right", gives=["t"])}}
    await _run(ctx, _STATE_TABLE, given)
    row = await models.Recording.objects.aget(table_id=table)
    assert (row.dataset_id, len(row.stated)) == (None, 1)
    assert await models.Recording.objects.acount() == 1
    facts = await sync_to_async(_problems)(int(table))
    assert facts == ["Its recording has no statement yet"]


def _problems(table: int) -> list[str]:
    kind = "tabledataset"
    node: Any = object()
    told = vouch._facts({(kind, table): node})[(kind, table)][2]
    return [problem for problem in told if "recording" in problem]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_table_computed_from_other_data_was_not_recorded(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    given = await seed.table_input(ctx, "cells", EVENTS)
    table = (await _run(ctx, _TABLE, {"input": given}))["createTableDataset"]["id"]
    assert not await models.Recording.objects.aexists()
    await models.TableDataset.objects.filter(pk=table).aupdate(key="cells")
    result = await schema.execute(
        _STATE_TABLE,
        variable_values={"input": {"table": table, "startedAt": STARTED}},
        context_value=ctx,
    )
    assert result.errors
    assert "computed" in result.errors[0].message
