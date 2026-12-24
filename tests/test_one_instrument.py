"""One instrument, whatever goes through it: what can be joined, and who shares it."""

import re
from typing import Any

import pytest
from kante.context import HttpContext

from core import models
from mikro_server.schema import schema
from optikit.path import Stage
from recordkit.instrument import (
    InstrumentModel,
    instrument_ref,
    light_path,
    stored_instrument,
)
from recordkit.parts import ELEMENTS, PORTS, InstrumentElementKind
from recordkit.settings import SETTINGS
from tests import seed
from tests.test_recording import (
    AXES,
    MR,
    WIDEFIELD,
    _held,
    _read,
    _refusal,
    _run,
    _stack,
    _state,
    block,
    constant,
    edge,
    hold,
    loop,
    of,
    q,
    read,
    runs,
    widefield,
)

_CREATE = """
    mutation Create($input: CreateInstrumentInput!) {
        createInstrument(input: $input) {
            id name modality elements { id kind holds } edges { source target kind }
        }
    }
"""


def made(**said: Any) -> InstrumentModel:
    """An instrument as the wire spells it."""
    return InstrumentModel.model_validate(_snake(said))


def _snake(value: Any) -> Any:  # noqa: ANN401 -- a JSON-like tree
    if isinstance(value, dict):
        return {
            re.sub("([A-Z])", r"_\1", key).lower(): _snake(item)
            for key, item in value.items()
        }
    return [_snake(item) for item in value] if isinstance(value, list) else value


def joined(*others: dict) -> dict:
    """Several machines around one sample, as one instrument."""
    elements: dict[str, dict] = {}
    for machine in others:
        elements |= {element["id"]: element for element in machine["elements"]}
    edges = [edge for machine in others for edge in machine["edges"]]
    return {"elements": list(elements.values()), "edges": edges}


#: The widefield in the scanner's bore: both see the sample on the scanner's table.
OPTICS = {
    "elements": [e for e in WIDEFIELD["elements"] if e["id"] != "stage"],
    "edges": WIDEFIELD["edges"],
}
BOTH = joined(OPTICS, MR)


def test_every_kind_can_be_set_but_the_sample() -> None:
    kinds = set(InstrumentElementKind)
    assert set(ELEMENTS) == kinds and set(PORTS) < kinds
    assert kinds - set(SETTINGS) == {InstrumentElementKind.SAMPLE}


def test_an_instrument_is_the_same_in_any_order_and_unit() -> None:
    def scope(distance: str, *order: int) -> str:
        elements = [
            {"kind": "LASER", "id": "laser"},
            {"kind": "STAGE", "id": "stage", "holds": ["cells"]},
            {"kind": "SAMPLE", "id": "cells"},
        ]
        light = edge("laser", "cells", "EXCITATION") | {"distance": distance}
        return instrument_ref(
            made(elements=[elements[n] for n in order], edges=[light])
        )

    assert scope("1 mm", 0, 1, 2) == scope("1000 um", 2, 0, 1)
    assert scope("1 mm", 0, 1, 2) != scope("2 mm", 0, 1, 2)


def test_only_the_light_of_a_mixed_instrument_is_a_light_path() -> None:
    path = light_path(made(**BOTH))
    assert path is not None
    ids = [element.id for element in path.elements]
    assert ids == [
        *("violet", "blue", "objective", "wheel", "left", "right"),
        "table",
    ]
    (held,) = (one.holds for one in path.elements if isinstance(one, Stage))
    assert held is not None and held.id == "sample"
    ends = {end for way in path.edges for end in (way.source, way.target)}
    assert "table" in ends and "sample" not in ends
    assert light_path(made(**MR)) is None


def test_a_sample_reached_through_what_holds_it() -> None:
    """A dish in a bath on a stage: the light still goes to the stage's place in a path."""
    path = light_path(
        made(
            elements=[
                {"kind": "OBJECTIVE", "id": "objective"},
                {"kind": "STAGE", "id": "stage", "holds": ["bath"]},
                {"kind": "BATH", "id": "bath", "holds": ["slice"]},
                {"kind": "SAMPLE", "id": "slice"},
            ],
            edges=[edge("objective", "slice", "EXCITATION")],
        )
    )
    assert path is not None
    assert (path.edges[0].source, path.edges[0].target) == ("objective", "stage")


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_datasets_share_an_instrument(
    db: None, authenticated_context: HttpContext
) -> None:
    """Told by its id or by its parts, it is stored once; a dataset can be given another."""
    ctx = authenticated_context
    given = {"input": {"name": "Widefield 1", **WIDEFIELD}}
    created = (await _run(ctx, _CREATE, given))["createInstrument"]
    assert (created["name"], created["modality"]) == ("Widefield 1", "OPTICAL")
    assert {"id": "stage", "kind": "STAGE", "holds": ["sample"]} in created["elements"]
    again = {"input": {"name": "Another", **WIDEFIELD}}
    assert (await _run(ctx, _CREATE, again))["createInstrument"] == created

    by_id, by_parts = await _stack(ctx, "one"), await _stack(ctx, "two")
    lit = hold(of("LASER", "blue", power=q("1 mW")), do=[read("left")])
    named = {"instrument": created["id"]}
    await _state(ctx, by_id, recordedWith=named, recording=lit)
    await _state(ctx, by_parts, recordedWith=WIDEFIELD, recording=lit)
    for dataset in (by_id, by_parts):
        told = await _read(ctx, dataset, c=0)
        assert told["recordedWith"]["id"] == created["id"]
        assert _held(told["recordingAt"][0], "blue")["power"]["quantity"]
    assert await models.Instrument.objects.acount() == 1

    # Another one that has no such laser cannot have recorded it.
    bare = widefield(edges=[])
    bare["elements"] = [e for e in bare["elements"] if e["id"] != "blue"]
    assert "'blue'" in await _refusal(ctx, by_id, recordedWith=bare)
    assert await models.Instrument.objects.acount() == 1
    await _state(ctx, by_id, recordedWith=widefield({"blue": {"model": "new"}}))
    assert (await _read(ctx, by_id))["recordedWith"]["id"] != created["id"]
    assert (await _read(ctx, by_parts))["recordedWith"]["id"] == created["id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_what_is_no_instrument_to_name_is_refused(
    db: None, authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    ctx = authenticated_context
    stack = await _stack(ctx)
    foreign = (await _run(other_org_context, _CREATE, {"input": WIDEFIELD}))[
        "createInstrument"
    ]["id"]
    assert f"no instrument {foreign}" in await _refusal(
        ctx, stack, recordedWith={"instrument": foreign}
    )
    older = await models.Instrument.objects.acreate(
        organization=(
            await models.ArrayDataset.objects.select_related("organization").aget(
                pk=stack
            )
        ).organization,
        ref="sha256:older",
        graph={"elements": []},
    )
    assert "older sort" in await _refusal(
        ctx, stack, recordedWith={"instrument": str(older.pk)}
    )
    result = await schema.execute(
        _CREATE, variable_values={"input": {"elements": []}}, context_value=ctx
    )
    assert result.errors


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_microscope_in_a_scanner_is_one_instrument(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two datasets at once: the echo of one and the pictures of the other, each with its times."""
    ctx = authenticated_context
    echoes = str(
        (
            await seed.create_array_dataset(
                ctx, "echoes", axes=AXES[1:], shapes=[[5, 8, 8]]
            )
        ).pk
    )
    pictures = await _stack(ctx, "pictures")
    scan = loop(
        "z",
        every=q("1 s"),
        do=[
            block(
                "TOGETHER",
                hold(of("COIL", "body"), role="EXCITATION", at=q("0 ms")),
                read("head", at=q("30 ms"), duration=q("10 ms")),
            )
        ],
    )
    film = loop(
        "z",
        every=q("1 s"),
        do=[
            hold(
                of("LASER", "blue", power=q("1 mW")),
                do=[read("left", at=q("30 ms"), duration=q("10 ms"))],
            )
        ],
    )
    await _state(ctx, echoes, recordedWith=BOTH, recording=scan)
    await _state(ctx, pictures, recordedWith=BOTH, recording=film)
    assert await models.Instrument.objects.acount() == 1

    heard = await _read(ctx, echoes, z=1)
    seen = await _read(ctx, pictures, z=1, c=0)
    assert heard["recordedWith"] == seen["recordedWith"]
    assert heard["recordedWith"]["modality"] == "OTHER"
    (echo,), (picture,) = heard["recordingAt"], seen["recordingAt"]
    # An echo is told by its middle, a picture by when it began.
    assert (echo["after"], picture["after"]) == ("1.025 s", "1.03 s")
    assert echo["lightPath"] is None
    assert {one["id"] for one in picture["lightPath"]["elements"]} >= {"blue", "left"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_camera_can_be_triggered(
    db: None, authenticated_context: HttpContext
) -> None:
    """A wire is part of the instrument, and none of its light."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    wired = widefield()
    wired["edges"] += [
        runs("WIRE", "left", "blue")[0] | {"sourcePort": "expose out"},
    ]
    gone = hold(
        of("LASER", "blue", wavelength=q("488 nm"), power=q("1 mW")),
        slot_of("GFP"),
        do=[read("left")],
    )
    await _state(ctx, stack, recordedWith=wired, recording=gone)
    told = await _read(ctx, stack, c=0)
    wire = told["recordedWith"]["edges"][-1]
    assert (wire["kind"], wire["sourcePort"]) == ("WIRE", "expose out")
    ends = [edge["source"] for edge in told["recordingAt"][0]["lightPath"]["edges"]]
    assert "left" not in ends


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_light_an_electrode_read_the_answer_to(
    db: None, authenticated_context: HttpContext
) -> None:
    """A laser on a patched cell: its light went to the sample, and no camera saw it."""
    ctx = authenticated_context
    stack = await _stack(ctx)
    patched = widefield()
    patched["elements"].append({"kind": "ELECTRODE", "id": "pipette"})
    patched["edges"] += runs("WIRE", "sample", "pipette")
    pulse = hold(of("LASER", "blue", power=q("1 mW")), do=[read("pipette")])
    await _state(ctx, stack, recordedWith=patched, recording=pulse)
    (lit,) = (await _read(ctx, stack))["recordingAt"]
    met = {one["id"] for one in lit["lightPath"]["elements"]}
    assert met >= {"blue", "objective", "stage"} and lit["imaging"] == []
    assert not met & {"wheel", "left", "right"}
    await _state(ctx, stack, recording=read("pipette"))
    assert (await _read(ctx, stack))["recordingAt"][0]["lightPath"] is None


def slot_of(name: str) -> dict:
    return of("CHANGER", "wheel", slot=constant(text=name))


def test_what_is_stored_reads_back() -> None:
    whole = made(**BOTH)
    graph = {"instrument": whole.model_dump(mode="json", exclude_none=True)}
    assert instrument_ref(stored_instrument(graph)) == instrument_ref(whole)
