"""Finding datasets by how they were recorded."""

from typing import Any

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from kante.context import HttpContext

from core import models
from mikro_server.schema import schema
from recordkit.filter_inputs import FILTER_MEMBERS
from recordkit.search import SEARCHED
from recordkit.settings import SETTINGS
from tests.test_recording import (
    C0,
    C1,
    FRAME,
    MR,
    TWO_COLOURS,
    WIDEFIELD,
    _run,
    _stack,
    _state,
    block,
    claim,
    constant,
    hold,
    listed,
    loop,
    of,
    q,
    read,
    shot,
    widefield,
)

_FIND = """
    query Find($read: ReadFilterInput!) { arrayDatasets(filters: {read: $read}) { name } }
"""

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]


async def _found(ctx: HttpContext, **sought: object) -> list[str]:
    told = await _run(ctx, _FIND, {"read": sought})
    return sorted(one["name"] for one in told["arrayDatasets"])


async def _refused(ctx: HttpContext, **sought: object) -> str:
    result = await schema.execute(
        _FIND, variable_values={"read": sought}, context_value=ctx
    )
    assert result.errors
    return result.errors[0].message


def between(low: Any = None, high: Any = None) -> dict:  # noqa: ANN401 -- a number or a quantity
    return {"min": low, "max": high}


COLOURED = widefield(
    {
        "violet": {"nominal": {"wavelength": "405 nm"}},
        "blue": {"nominal": {"wavelength": "488 nm"}},
        "dapi": {"nominal": {"bands": [{"min": "430 nm", "max": "470 nm"}]}},
        "gfp": {"nominal": {"bands": [{"min": "500 nm", "max": "550 nm"}]}},
    }
)


async def test_all_that_is_sought_is_of_one_read(
    db: None, authenticated_context: HttpContext
) -> None:
    """The violet laser went with the blue filter: with the green one there was another read."""
    ctx = authenticated_context
    await _state(
        ctx, await _stack(ctx, "two"), recordedWith=COLOURED, recording=TWO_COLOURS
    )
    await _stack(ctx, "nobody said")

    violet = {"kind": "LASER", "wavelength": between("400 nm", "410 nm")}
    green = {"kind": "FILTER", "bands": between("510 nm", "520 nm")}
    blue = {"kind": "FILTER", "bands": between("440 nm", "450 nm")}
    assert await _found(ctx, parts=[violet]) == ["two"]
    assert await _found(ctx, parts=[violet, blue]) == ["two"]
    assert await _found(ctx, parts=[violet, green]) == []
    assert await _found(ctx, parts=[green], without=[violet]) == ["two"]
    assert await _found(ctx, parts=[blue], without=[violet]) == []


async def test_all_that_is_sought_of_a_part_is_of_one_part(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two lasers in one read: the strong one is not the violet one."""
    ctx = authenticated_context
    both = hold(
        of("LASER", "violet", power=q("1 mW")),
        of("LASER", "blue", power=q("20 mW")),
        do=[read("left", **FRAME)],
    )
    await _state(ctx, await _stack(ctx), recordedWith=COLOURED, recording=both)

    strong = between("10 mW")
    violet, blue = between("405 nm", "405 nm"), between("488 nm", "488 nm")
    weak = {"kind": "LASER", "wavelength": violet, "power": strong}
    assert await _found(ctx, parts=[weak]) == []
    assert await _found(ctx, parts=[{**weak, "wavelength": blue}]) == ["stack"]
    apart = [
        {"kind": "LASER", "wavelength": violet},
        {"kind": "LASER", "power": strong},
    ]
    assert await _found(ctx, parts=apart) == ["stack"]


async def test_what_varied_is_found_by_any_of_it(
    db: None, authenticated_context: HttpContext
) -> None:
    """A power that rose in five slices from 5 to 40 mW was 22.5 mW in one of them, and never 50."""
    ctx = authenticated_context
    await _state(ctx, await _stack(ctx), recordedWith=COLOURED, recording=TWO_COLOURS)

    async def powered(*ends: str) -> list[str]:
        return await _found(ctx, parts=[{"kind": "LASER", "power": between(*ends)}])

    assert await powered("22 mW", "23 mW") == ["stack"]
    assert await powered("0.04 W") == ["stack"]
    assert await powered("50 mW") == []
    assert await _found(ctx, duration=between("50 ms", "50 ms")) == ["stack"]
    assert await _found(ctx, duration=between("51 ms")) == []


async def test_a_list_is_found_by_what_is_in_it(
    db: None, authenticated_context: HttpContext
) -> None:
    """2 and 10 mW: 5 mW, in between, never was. And each channel has its own of them."""
    ctx = authenticated_context
    powers = listed("c", 2, 10, unit="mW")
    each = loop(
        "z",
        do=[
            hold(
                of("LASER", "blue", power=powers),
                do=[read("left", **FRAME, **C0), read("right", **FRAME, **C1)],
            )
        ],
    )
    await _state(ctx, await _stack(ctx), recordedWith=COLOURED, recording=each)

    def laser(low: str, high: str) -> dict:
        return {"kind": "LASER", "power": between(low, high)}

    left = {"kind": "CAMERA", "pixelSize": between("6.5 um", "6.5 um")}
    assert await _found(ctx, parts=[laser("4 mW", "6 mW")]) == []
    assert await _found(ctx, parts=[laser("1 mW", "3 mW"), left]) == ["stack"]
    assert await _found(ctx, parts=[laser("9 mW", "11 mW"), left]) == []


async def test_what_was_off_was_not_there(
    db: None, authenticated_context: HttpContext
) -> None:
    """A laser at zero, a part out of the beam, a filter in another slot, a camera that slept."""
    ctx = authenticated_context
    one = hold(
        of("LASER", "violet", power=q("0 mW")),
        of("LASER", "blue", power=q("3 mW")),
        of("CHANGER", "wheel", slot=constant(text="GFP")),
        of("OBJECTIVE", "objective", in_beam=constant(flag=False))
        | {"inBeam": constant(flag=False)},
        do=[read("right", **FRAME)],
    )
    one["settings"][3].pop("in_beam")
    await _state(ctx, await _stack(ctx), recordedWith=COLOURED, recording=one)

    def nm(low: int, high: int) -> dict:
        return between(f"{low} nm", f"{high} nm")

    assert await _found(ctx, parts=[{"kind": "LASER"}]) == ["stack"]
    assert (
        await _found(ctx, parts=[{"kind": "LASER", "wavelength": nm(400, 410)}]) == []
    )
    assert await _found(ctx, parts=[{"kind": "OBJECTIVE"}]) == []
    assert await _found(ctx, parts=[{"kind": "FILTER", "bands": nm(440, 450)}]) == []
    assert await _found(ctx, parts=[{"kind": "FILTER", "bands": nm(510, 520)}])
    left = {"kind": "CAMERA", "pixelSize": between("6 um", "7 um")}
    assert await _found(ctx, parts=[left]) == []
    assert await _found(ctx, parts=[{"kind": "CAMERA"}]) == ["stack"]


async def test_the_parts_before_another_detector_are_not_its_own(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two arms: what the left camera read did not go through the filter of the right one."""
    ctx = authenticated_context
    arms = widefield(
        {
            "dapi": {"nominal": {"bands": [{"min": "430 nm", "max": "470 nm"}]}},
            "gfp": {"nominal": {"bands": [{"min": "500 nm", "max": "550 nm"}]}},
        }
    )
    arms["elements"] = [one for one in arms["elements"] if one["id"] != "wheel"]
    light = {"kind": "LIGHT", "roles": ["EMISSION"]}
    arms["edges"] = [
        one for one in arms["edges"] if "wheel" not in (one["source"], one["target"])
    ] + [
        {**light, "source": source, "target": target}
        for source, target in (
            ("objective", "dapi"),
            ("dapi", "left"),
            ("objective", "gfp"),
            ("gfp", "right"),
        )
    ]
    await _state(
        ctx,
        await _stack(ctx),
        recordedWith=arms,
        recording=hold(of("LASER", "blue"), do=[read("left", **FRAME)]),
    )
    green = {"kind": "FILTER", "bands": between("510 nm", "520 nm")}
    blue = {"kind": "FILTER", "bands": between("440 nm", "450 nm")}
    assert await _found(ctx, parts=[blue]) == ["stack"]
    assert await _found(ctx, parts=[green]) == []


async def test_pulses_before_a_read_count_and_a_flash_does_when_nothing_was_lit(
    db: None, authenticated_context: HttpContext
) -> None:
    """They made its contrast. A bleaching pulse before a lit image did not light it."""
    ctx = authenticated_context
    pulse = hold(
        of("COIL", "body"),
        role="INVERSION",
        stated=[claim("FLIP_ANGLE", q("180 deg"), "body")],
    )
    echo = block("IN_TURN", pulse, read("head", gives=["x"]))
    await _state(
        ctx,
        await _stack(ctx, "inverted"),
        recordedWith=MR,
        recording=loop("y", do=[echo]),
    )
    turned = {"kind": "FLIP_ANGLE", "number": between("170 deg", "190 deg")}
    assert await _found(ctx, stated=[turned]) == ["inverted"]
    assert await _found(ctx, stated=[{"kind": "FLIP_ANGLE"}]) == ["inverted"]
    assert await _found(ctx, parts=[{"kind": "COIL", "role": ["INVERSION"]}])
    assert not await _found(ctx, parts=[{"kind": "COIL", "role": ["SPOILING"]}])

    bleached = block(
        "IN_TURN",
        hold(of("LASER", "violet", power=q("9 mW")), duration=q("1 s")),
        shot("blue", q("1 mW"), "10 ms"),
    )
    flashed = block(
        "IN_TURN",
        hold(of("LASER", "violet", power=q("9 mW")), duration=q("1 ns")),
        read("left", **FRAME),
    )
    for name, recording in (("bleached", bleached), ("flashed", flashed)):
        dataset = await _stack(ctx, name)
        await _state(ctx, dataset, recordedWith=COLOURED, recording=recording)
    violet = {"kind": "LASER", "wavelength": between("405 nm", "405 nm")}
    assert await _found(ctx, parts=[violet]) == ["flashed"]


async def test_a_makers_own_settings_and_claims_are_found_by_name(
    db: None, authenticated_context: HttpContext
) -> None:
    """With what they measure, as nobody else knows what they are."""
    ctx = authenticated_context
    named = [
        {"name": "Scan Speed", "value": q("700 Hz")},
        {"name": "Mode", "value": constant(text="Fast")},
    ]
    await _state(
        ctx,
        await _stack(ctx),
        recordedWith=COLOURED,
        recording=hold(of("CAMERA", "left", named=named), do=[read("left", **FRAME)]),
        stated=[claim("OTHER", q("675 nm"), name="Emission wavelength")],
    )

    async def camera(**sought: object) -> list[str]:
        return await _found(ctx, parts=[{"kind": "CAMERA", "named": [sought]}])

    assert await camera(name="Scan Speed") == ["stack"]
    assert await camera(name="Scan Speed", number=between("0.5 kHz")) == ["stack"]
    assert await camera(name="Scan Speed", number=between("5 mm")) == []
    assert await camera(name="Scan Speed", number=between(5)) == []
    assert await camera(name="Mode", text=["slow", "fast"]) == ["stack"]
    emission = {"kind": "OTHER", "name": "Emission wavelength"}
    red = {**emission, "number": between("600 nm", "700 nm")}
    assert await _found(ctx, stated=[red]) == ["stack"]
    blue = {**emission, "number": between("400 nm", "500 nm")}
    assert await _found(ctx, stated=[blue]) == []


async def test_a_corrected_part_is_found_as_it_is_now(
    db: None, authenticated_context: HttpContext
) -> None:
    """What it is sold as is the part's own, and what it was set to wins over it."""
    ctx = authenticated_context
    key = {"identifiers": [{"scope": "PRODUCT", "value": "obj-1"}]}
    sold = {**key, "nominal": {"magnification": 60, "numericalAperture": 1.2}}
    with_it = widefield({"objective": sold})
    recording = hold(of("LASER", "blue"), do=[read("left", **FRAME)])
    await _state(ctx, await _stack(ctx), recordedWith=with_it, recording=recording)

    def aperture(value: float) -> dict:
        return {"kind": "OBJECTIVE", "numericalAperture": between(value, value)}

    assert await _found(ctx, parts=[aperture(1.2)]) == ["stack"]
    part = await models.Part.objects.aget(key="obj-1")
    correct = """
        mutation Correct($input: UpdatePartInput!) { updatePart(input: $input) { id } }
    """
    given = {"id": str(part.pk), "nominal": {"numericalAperture": 1.4}}
    await _run(ctx, correct, {"input": given})
    assert await _found(ctx, parts=[aperture(1.2)]) == []
    assert await _found(ctx, parts=[aperture(1.4)]) == ["stack"]


async def test_the_list_follows_the_recording_and_can_be_made_again(
    db: None, authenticated_context: HttpContext
) -> None:
    """Saying it anew replaces it; one that is missing is written by the command."""
    ctx = authenticated_context
    dataset = await _stack(ctx)
    await _state(ctx, dataset, recordedWith=COLOURED, recording=TWO_COLOURS)

    def rows() -> list[tuple]:
        kept = models.RecordedValue.objects.exclude(name="").order_by(
            "read", "part", "name", "low", "text"
        )
        return [
            *kept.values_list("read", "part", "name", "low", "high", "text", "nominal")
        ]

    written = await sync_to_async(rows)()
    await models.RecordedValue.objects.all().adelete()
    assert await _found(ctx, parts=[{"kind": "LASER"}]) == []
    await sync_to_async(call_command)("index_recordings")
    assert await sync_to_async(rows)() == written
    await sync_to_async(call_command)("index_recordings", "--all")
    assert await sync_to_async(rows)() == written

    dark = hold(of("LAMP", "lamp"), do=[read("left", **FRAME)])
    lamp = widefield()
    lamp["elements"].append({"kind": "LAMP", "id": "lamp"})
    await _state(ctx, dataset, recordedWith=lamp, recording=dark)
    assert await _found(ctx, parts=[{"kind": "LASER"}]) == []
    assert await _found(ctx, parts=[{"kind": "LAMP"}]) == ["stack"]


async def test_claims_are_found_when_nobody_described_a_read(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    await _state(
        ctx,
        await _stack(ctx),
        recordedWith=WIDEFIELD,
        stated=[claim("SEQUENCE", constant(text="tfl3d1"))],
    )
    assert await _found(ctx, stated=[{"kind": "SEQUENCE", "text": ["TFL3D1"]}])
    assert await _found(ctx, parts=[{"kind": "LASER"}]) == []


@pytest.mark.parametrize(
    ("sought", "why"),
    [
        ({}, "Say what to look for in a read"),
        ({"parts": [{"kind": "LASER", "zoom": between(1)}]}, "zoom"),
        ({"parts": [{"kind": "LASER", "power": {}}]}, "a `min`, a `max` or both"),
        ({"parts": [{"kind": "LASER", "power": between(5)}]}, "has no unit"),
        ({"parts": [{"kind": "LASER", "power": between("5 nm")}]}, "LASER.power"),
        ({"parts": [{"kind": "LASER", "power": between("5 W", "1 W")}]}, "above its"),
        ({"parts": [{"kind": "LASER", "role": ["BLEACH"]}]}, "never 'BLEACH'"),
        ({"stated": [{"kind": "B_VALUE", "text": ["high"]}]}, "a quantity like"),
        ({"stated": [{"kind": "OTHER"}]}, "a `name` when it is an OTHER"),
    ],
)
async def test_what_cannot_be_is_refused(
    db: None, authenticated_context: HttpContext, sought: dict, why: str
) -> None:
    assert why in await _refused(authenticated_context, **sought)


async def test_every_setting_can_be_searched_by() -> None:
    """The filters are made from the settings: nothing is added to one and not the other."""
    for kind, settings in SETTINGS.items():
        assert set(settings) - {"in_beam"} <= set(SEARCHED[kind])
        assert set(SEARCHED[kind]) <= set(FILTER_MEMBERS[kind].model_fields)
    sdl = schema.as_str()
    assert "input LaserFilterInput" in sdl
    assert (
        'union: "RecordedPartFilterInput", discriminator: "kind", key: "LASER"' in sdl
    )
