"""The recording as a tree of blocks: what fits, when each read was, and what was held for it."""

from typing import Any

import pytest

from core.logic.recording import lit_path
from optikit.path import LightPathModel, LightRole
from recordkit.blocks import (
    MAX_BLOCKS,
    Combination,
    Hold,
    HoldRole,
    Placed,
    Read,
    Routine,
    began,
    check_blocks,
    check_measured,
    over,
    place,
    stored_block,
)
from recordkit.parts import InstrumentElementKind
from recordkit.reading import HeldRelation, Readout, readouts
from recordkit.route import path_at
from recordkit.settings import Settled, settle
from recordkit.values import ENDLESS, Answer, LinearValue, PiecesValue, Scalar, meet

EXTENT = {
    "t": range(60),
    "c": range(2),
    "z": range(5),
    "y": range(8),
    "x": range(8),
}

KINDS = {
    "red": "LASER",
    "blue": "LASER",
    "green": "LASER",
    "wheel": "CHANGER",
    "slm": "MODULATOR",
    "stage": "STAGE",
    "camera": "CAMERA",
    "other": "CAMERA",
}
SEEING = frozenset({"camera", "other"})


def q(quantity: str) -> dict:
    return {"kind": "CONSTANT", "quantity": quantity}


def listed(axis: str, *numbers: float, unit: str | None = None) -> dict:
    return {"kind": "LIST", "axes": [axis], "numbers": list(numbers), "unit": unit}


def cut(
    axis: str, start: int | None = None, stop: int | None = None, **more: int
) -> dict:
    return {"axis": axis, "start": start, "stop": stop, **more}


def loop(*axes: Any, do: list, **more: Any) -> dict:
    over = [cut(axis) if isinstance(axis, str) else axis for axis in axes]
    return {"kind": "LOOP", "over": over, "do": do, **more}


def laser(part: str, power: str | dict = "1 mW", **more: Any) -> dict:
    value = q(power) if isinstance(power, str) else power
    return {"kind": "HOLD", "settings": [_laser(part, value)], **more}


def _laser(part: str, value: dict) -> dict:
    return {"kind": "LASER", "part": part, "power": value}


def read(part: str | None = "camera", **more: Any) -> dict:
    return {"kind": "READ", "part": part, **more}


def group(how: str, *do: dict, **more: Any) -> dict:
    return {"kind": "BLOCK", "how": how, "do": list(do), **more}


def checked(root: dict, kinds: dict[str, str] = KINDS) -> list[Placed]:
    placed = place(stored_block(root), EXTENT)
    list(check_blocks(placed, EXTENT, kinds, {}, SEEING))
    return placed


def centred(placed: list[Placed]) -> list[Placed]:
    """As in a scanner: `at` is the middle of a pulse or an echo."""
    for here in placed:
        here.centred = isinstance(here.block, Hold | Read)
    return placed


def at(root: dict, **position: int) -> list[Readout]:
    return readouts(checked(root), position, EXTENT)


def held(readout: Readout) -> dict[str, HeldRelation]:
    return {one.part: one.relation for one in readout.held}


def number(readout: Readout, part: str, name: str = "power") -> float | None:
    for one in readout.held:
        if one.part == part and name in one.settings:
            scalar = one.settings[name].scalar
            return scalar and scalar.number
    return None


FRAME: dict[str, Any] = {"gives": ["y", "x"]}
C0: dict[str, Any] = {"into": [cut("c", 0, 1)]}
C1: dict[str, Any] = {"into": [cut("c", 1, 2)]}


# ---- What fits ----


@pytest.mark.parametrize(
    ("root", "words"),
    [
        (loop("t", do=[]), "what it repeats"),
        (group("TOGETHER"), "something in it"),
        (loop("t", do=[read()], times=3), "or else has"),
        ({"kind": "LOOP", "do": [read()]}, "or else has"),
        (loop("t", do=[loop("t", do=[read()])]), "already does"),
        (loop("w", do=[read()]), "has \\['c'"),
        (loop("y", do=[read(gives=["y"])]), "already runs over it"),
        (read(gives=["c"], into=[cut("c", 0, 1)]), "once"),
        (read(into=[cut("c", 0, 5)]), "positions 0 to 1"),
        (loop("t", do=[read()], every=q("1 s"), starts=q("1 s")), "not both"),
        (loop("t", do=[read()], every=q("1 s"), ordered=False), "`starts`"),
        (loop("t", do=[read()], every=q("0 s")), "time that passed"),
        (loop("t", do=[read()], every=q("1 mW")), "like '1 s'"),
        (loop("t", do=[read()], combined="MEAN"), "keeps its turns apart"),
        (
            group("TOGETHER", laser("blue", duration=q("1 s")), combined="SUM"),
            "nothing in it was read",
        ),
        (read(duration=q("-1 s")), "time that passed"),
        (read("blue"), "does not make data"),
        (laser("blue", duration=q("1 s"), at=listed("t", 1, 2)), "60 along t"),
        (laser("camera", duration=q("1 s")), "is a CAMERA"),
        (laser("purple", duration=q("1 s")), "not one of them"),
        (read(settings=[_laser("blue", q("1 mW"))]), "its own part"),
        (group("UNKNOWN", *[read()] * MAX_BLOCKS), "up to 500 blocks"),
        (
            laser("blue", listed("lap", 1, 2, unit="mW"), duration=q("1 s")),
            "axis 'lap'",
        ),
    ],
)
def test_what_cannot_be_so_is_refused(root: dict, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        checked(root)


def test_two_holds_together_are_at_different_times() -> None:
    """Pulses of one laser alternate; two powers at once are no recording."""

    def pulse(at_: str, power: str) -> dict:
        return laser("blue", power, at=q(at_), duration=q("100 ps"))

    checked(group("TOGETHER", pulse("0 ps", "1 mW"), pulse("50 ns", "2 mW"), read()))
    for second in (
        pulse("50 ps", "2 mW"),
        laser("blue", "2 mW", duration=q("1 s")),
    ):
        with pytest.raises(ValueError, match="run together and both hold `power`"):
            checked(group("TOGETHER", pulse("0 ps", "1 mW"), second))
    # In turn, or at other positions, the same is fine.
    checked(group("IN_TURN", pulse("0 ps", "1 mW"), pulse("50 ps", "2 mW"), read()))
    checked(
        group(
            "TOGETHER",
            laser("blue", do=[read(**C0)], where=[cut("t", 0, 5)]),
            laser("blue", "2 mW", do=[read(**C0)], where=[cut("t", 5, 60)]),
        )
    )


def test_two_detectors_make_the_same_data_only_when_it_says_so() -> None:
    reads = [read(part, **FRAME, **C0) for part in ("camera", "other")]
    with pytest.raises(ValueError, match="made the same data"):
        checked(loop("t", "z", do=reads, how="TOGETHER"))
    # However far around both of them it is said.
    summed = group("TOGETHER", *reads, combined="SUM")
    checked(loop("t", "z", do=[summed]))
    checked(
        loop(
            "t", "z", do=[laser("blue", do=[group("TOGETHER", *reads)], combined="SUM")]
        )
    )
    # Around one of them it says nothing of the other.
    alone = group("UNKNOWN", reads[0], combined="SUM")
    with pytest.raises(ValueError, match="made the same data"):
        checked(loop("t", "z", do=[alone, reads[1]], how="TOGETHER"))
    # One detector may add to its own data, and nobody has to know which made what.
    checked(loop("t", "z", do=[read(**FRAME, **C0), read(**FRAME, **C0)]))
    checked(group("UNKNOWN", read("camera"), read("other")))


def test_runs_of_positions_meet() -> None:
    assert meet(range(0, 60, 5), range(7, 30)) == range(10, 30, 5)
    assert not meet(range(0, 10, 2), range(1, 10, 2))
    assert list(meet(range(0, 60, 4), range(2, 60, 6))) == [8, 20, 32, 44, 56]


# ---- When ----


def test_times_add_up_from_the_outside() -> None:
    root = loop(
        "t",
        every=q("30 s"),
        do=[
            loop(
                "z",
                every=q("200 ms"),
                how="IN_TURN",
                do=[
                    read(**FRAME, **C0, duration=q("50 ms")),
                    read(**FRAME, **C1, at=q("100 ms"), duration=q("50 ms")),
                ],
            )
        ],
    )
    (one,) = at(root, t=2, z=3, c=1)
    assert one.start == pytest.approx(60.7)
    assert one.end == pytest.approx(60.75)
    assert at(root, z=3, c=1)[0].start is None
    assert over(checked(root)) == pytest.approx(59 * 30 + 4 * 0.2 + 0.15)


def test_a_time_nobody_said_is_not_made_up() -> None:
    """The second of two in turn began some time after the first; how long, nobody knows."""
    turns = group(
        "IN_TURN",
        read(**C0, duration=q("50 ms")),
        read(**C1, duration=q("50 ms")),
    )
    assert at(turns, c=0)[0].start == 0
    assert at(turns, c=1)[0].start is None
    assert over(checked(turns)) is None
    unpaced = loop("t", do=[read(duration=q("50 ms"))])
    assert at(unpaced, t=0)[0].start == 0
    assert at(unpaced, t=1)[0].start is None


def test_measured_times_win() -> None:
    wobbly = listed("c", 0, 0.7, unit="s")
    root = loop("c", every=q("0.5 s"), do=[read(duration=q("0.1 s"))])
    assert at(root, c=1)[0].start == pytest.approx(0.5)
    root["do"][0]["measured_at"] = wobbly
    assert at(root, c=1)[0].start == pytest.approx(0.7)
    assert over(checked(root)) == pytest.approx(0.8)
    starts = loop("c", starts=wobbly, do=[read(duration=q("0.1 s"))])
    assert at(starts, c=1)[0].start == pytest.approx(0.7)
    assert over(checked(starts)) == pytest.approx(0.8)


def test_turns_of_different_lengths_add_up() -> None:
    """A pixel dwells longer in every row."""
    slower = {"kind": "LINEAR", "axis": "y", "start": "1 us", "step": "1 us"}
    root = loop("y", "x", every=slower, do=[read(duration=slower)])
    assert at(root, y=2, x=1)[0].start == pytest.approx(8e-6 + 16e-6 + 3e-6)
    assert over(checked(root)) == pytest.approx(8 * 36e-6)


def test_the_last_readout_is_the_last_one_and_not_the_longest() -> None:
    shorter = {"kind": "LINEAR", "axis": "t", "start": "500 ms", "stop": "100 ms"}
    root = loop("t", every=q("1 s"), do=[read(duration=shorter)])
    assert over(checked(root)) == pytest.approx(59.1)
    # Listed in any order, it is the latest of all of them.
    lasting = listed("c", 1, 2.5, unit="s")
    both = loop("c", starts=listed("c", 1, 0, unit="s"), do=[read(duration=lasting)])
    assert over(checked(both)) == pytest.approx(2.5)


def test_a_loop_the_data_does_not_show_is_one_readout() -> None:
    """From its first turn to its last, and what it stepped through can be asked for."""
    stripes = listed("stripe", 0, 120, 240, unit="deg")
    slm = {"kind": "MODULATOR", "part": "slm", "phase": stripes}
    inner = {"kind": "HOLD", "settings": [slm], "do": [read(duration=q("10 ms"))]}
    root = loop(name="stripe", times=3, every=q("20 ms"), do=[inner])
    (one,) = at(root, t=0)
    assert (one.start, one.end) == (0, pytest.approx(0.05))
    assert one.held[0].settings["phase"].needs == ("stripe",)
    (second,) = at(root, stripe=1)
    assert second.start == pytest.approx(0.02)
    assert number(second, "slm", "phase") == 120


def test_a_loop_the_data_does_not_show_says_what_became_of_its_turns() -> None:
    line = loop(do=[read()], times=8, combined="MEAN")
    line.pop("over")
    root = checked(loop("t", "z", "y", "x", do=[line]))
    assert root[1].block.combined is Combination.MEAN  # pyright: ignore[reportAttributeAccessIssue]


def test_an_echo_is_told_by_its_middle() -> None:
    placed = place(stored_block(read(None, at=q("30 ms"), duration=q("10 ms"))), EXTENT)
    (one,) = readouts(centred(placed), {}, EXTENT)
    assert (one.start, one.end) == (pytest.approx(0.025), pytest.approx(0.035))
    assert over(placed) == pytest.approx(0.035)


def pulse(role: str, angle: dict | None = None, **more: Any) -> dict:
    """A pulse of the body coil."""
    turn = {"kind": "FLIP_ANGLE", "part": "body", "value": angle}
    turned = [] if angle is None else [turn]
    held = {"kind": "COIL", "part": "body"}
    return {
        "kind": "HOLD",
        "role": role,
        "settings": [held],
        "stated": turned,
        **more,
    }


def weighting(role: str, **more: Any) -> dict:
    held = {"kind": "GRADIENT", "part": "gradients", **more}
    return {"kind": "HOLD", "role": role, "settings": [held]}


def weighting_around(settings: dict, *do: dict) -> dict:
    held = {"kind": "GRADIENT", "part": "gradients", **settings}
    return {"kind": "HOLD", "settings": [held], "do": list(do)}


def echo(at: str, *gives: str, **more: Any) -> dict:
    return read("head", gives=list(gives or ["kx"]), at=q(at), **more)


def raw(name: str, size: int | None, *becomes: str, **more: Any) -> dict:
    """An axis of what was read, as frequencies unless it says otherwise."""
    return {
        "name": name,
        "size": size,
        "becomes": list(becomes),
        "by": "FOURIER",
        **more,
    }


def made_of(*axes: dict, do: list, **more: Any) -> dict:
    return {
        "kind": "RECONSTRUCTION",
        "how": "IN_TURN",
        "axes": list(axes),
        "do": do,
        **more,
    }


def turns(*axes: str, do: list, **more: Any) -> dict:
    return loop(*axes, do=do, how="IN_TURN", **more)


KX = raw("kx", 512, "x", oversampling=2)
IMAGE = {"y": range(256), "x": range(256)}
SCANNER = {
    "body": "COIL",
    "head": "COIL",
    "gradients": "GRADIENT",
    "ecg": "CUSTOM",
}


def seen(
    root: dict, extent: dict[str, range], position: dict, parts: dict = SCANNER
) -> list[Readout]:
    placed = place(stored_block(root), extent)
    listening = frozenset({"head", "camera", "other"})
    list(check_blocks(placed, extent, parts, {}, listening))
    if parts is SCANNER:
        centred(placed)
    return readouts(placed, position, extent)


def until(readout: Readout) -> dict[str, float | None]:
    """How long after each hold the read of the middle of the frequencies was."""
    return {
        one.role.value: one.until_read and round(one.until_read, 6)
        for one in readout.held
        if one.role is not None and one.role is not HoldRole.SPOILING
    }


@pytest.mark.parametrize(
    ("extent", "root", "position", "start", "times"),
    [
        pytest.param(
            {"z": range(24), **IMAGE},
            made_of(
                raw("shot", 16, "y"),
                raw("echo", 16, "y", center_index=9),
                KX,
                do=[
                    turns(
                        "shot",
                        every=q("4 s"),
                        do=[
                            turns(
                                "z",
                                every=q("160 ms"),
                                do=[
                                    pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                                    turns(
                                        "echo",
                                        at=q("10 ms"),
                                        every=q("10 ms"),
                                        do=[
                                            pulse(
                                                "REFOCUSING",
                                                q("150 deg"),
                                                at=q("-5 ms"),
                                            ),
                                            echo("0 ms"),
                                        ],
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            ),
            {"z": 2, "y": 7},
            0.330,
            {"EXCITATION": 0.1, "REFOCUSING": 0.005},
            id="turbo spin echo",
        ),
        pytest.param(
            {"t": range(65), "z": range(60), **IMAGE},
            turns(
                "t",
                every=q("5.1 s"),
                do=[
                    made_of(
                        raw(
                            "ky",
                            82,
                            "y",
                            center_index=24,
                            acceleration=2,
                            fraction=0.75,
                            reversed=True,
                        ),
                        KX,
                        method="GRAPPA",
                        do=[
                            turns(
                                "z",
                                # Two at once: they began together.
                                starts=listed(
                                    "z",
                                    *(round((i % 30) * 0.17, 3) for i in range(60)),
                                    unit="s",
                                ),
                                do=[
                                    pulse("FAT_SUPPRESSION"),
                                    pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                                    weighting(
                                        "DIFFUSION",
                                        strength=listed(
                                            "t", 0, *([40] * 64), unit="mT/m"
                                        ),
                                    ),
                                    pulse("REFOCUSING", q("180 deg"), at=q("44 ms")),
                                    turns(
                                        "ky",
                                        at=q("75.56 ms"),
                                        every=q("0.56 ms"),
                                        do=[echo("0 ms")],
                                    ),
                                ],
                            )
                        ],
                    )
                ],
            ),
            {"t": 1, "z": 31},
            5.1 + 0.17 + 0.07556,
            {
                "EXCITATION": 0.089,
                "REFOCUSING": 0.045,
                "DIFFUSION": None,
                "FAT_SUPPRESSION": None,
            },
            id="diffusion, two slices at once",
        ),
        pytest.param(
            {"z": range(176), **IMAGE},
            made_of(
                raw("ky", 256, "y"),
                raw("kz", 176, "z", center_index=88),
                KX,
                do=[
                    turns(
                        "ky",
                        every=q("2.3 s"),
                        do=[
                            pulse("INVERSION", q("180 deg"), at=q("0 ms")),
                            turns(
                                "kz",
                                at=q("284 ms"),
                                every=q("7 ms"),
                                do=[
                                    pulse("EXCITATION", q("9 deg"), at=q("0 ms")),
                                    echo("3 ms"),
                                    weighting("SPOILING"),
                                ],
                            ),
                        ],
                    )
                ],
            ),
            {"z": 3},
            0.287,
            {"INVERSION": 0.903, "EXCITATION": 0.003},
            id="mprage",
        ),
        pytest.param(
            {"c": range(2), "z": range(176), **IMAGE},
            made_of(
                raw("ky", 256, "y"),
                raw("kz", 176, "z", center_index=88),
                KX,
                do=[
                    turns(
                        "ky",
                        every=q("5 s"),
                        do=[
                            pulse("INVERSION", q("180 deg"), at=q("0 ms")),
                            *(
                                turns(
                                    "kz",
                                    at=q(at_),
                                    every=q("7 ms"),
                                    do=[
                                        pulse("EXCITATION", q(angle), at=q("0 ms")),
                                        echo("3 ms", into=[cut("c", c, c + 1)]),
                                    ],
                                )
                                for c, (at_, angle) in enumerate(
                                    (("84 ms", "4 deg"), ("1884 ms", "5 deg"))
                                )
                            ),
                        ],
                    )
                ],
            ),
            {"c": 1},
            1.887,
            {"INVERSION": 2.503, "EXCITATION": 0.003},
            id="mp2rage",
        ),
        pytest.param(
            {"t": range(40), "z": range(32), **IMAGE},
            made_of(
                raw("spoke", 1000, "x", "y", "t"),
                raw("sample", 512, "x", "y"),
                raw("kz", 32, "z", center_index=16),
                do=[
                    turns(
                        "spoke",
                        every=q("144 ms"),
                        do=[
                            weighting_around(
                                {
                                    "angle": {
                                        "kind": "LINEAR",
                                        "axis": "spoke",
                                        "start": "0 deg",
                                        "step": "111.25 deg",
                                    }
                                },
                                turns(
                                    "kz",
                                    every=q("4.5 ms"),
                                    do=[
                                        pulse("EXCITATION", q("12 deg"), at=q("0 ms")),
                                        echo("2 ms", "sample"),
                                    ],
                                ),
                            )
                        ],
                    )
                ],
            ),
            {"t": 5, "spoke": 10},
            1.442,
            {"EXCITATION": 0.002},
            id="radial, at the golden angle",
        ),
        pytest.param(
            {"t": range(25), **IMAGE},
            made_of(
                raw("ky", 256, "y"),
                KX,
                do=[
                    turns(
                        "ky",
                        triggered_by="ecg",
                        do=[
                            turns(
                                "t",
                                every=q("40 ms"),
                                do=[
                                    pulse("EXCITATION", q("50 deg"), at=q("0 ms")),
                                    echo("1.5 ms"),
                                ],
                            )
                        ],
                    )
                ],
            ),
            {"t": 2},
            0.0815,
            {"EXCITATION": 0.0015},
            id="a beating heart",
        ),
        pytest.param(
            {"c": range(4), "t": range(20), "z": range(40), **IMAGE},
            made_of(
                raw("ky", 128, "y"),
                raw("kz", 40, "z"),
                KX,
                raw("flow", 4, "c", by="DIFFERENCE"),
                do=[
                    turns(
                        "kz",
                        "ky",
                        ordered=False,
                        do=[
                            turns(
                                "t",
                                every=q("20 ms"),
                                do=[
                                    turns(
                                        "flow",
                                        every=q("5 ms"),
                                        do=[
                                            pulse(
                                                "EXCITATION", q("8 deg"), at=q("0 ms")
                                            ),
                                            weighting(
                                                "FLOW_ENCODING",
                                                strength=q("20 mT/m"),
                                                direction_x=listed("flow", 0, 1, 0, 0),
                                                direction_y=listed("flow", 0, 0, 1, 0),
                                                direction_z=listed("flow", 0, 0, 0, 1),
                                            ),
                                            echo("2.6 ms"),
                                        ],
                                    )
                                ],
                            )
                        ],
                    )
                ],
            ),
            {"t": 2, "c": 1},
            None,
            {"EXCITATION": 0.0026, "FLOW_ENCODING": None},
            id="flow in all directions",
        ),
        pytest.param(
            {"c": range(2), **IMAGE},
            made_of(
                raw("ky", 256, "y"),
                KX,
                raw("echo", 2, "c", by="UNMIXING"),
                do=[
                    turns(
                        "ky",
                        every=q("6 ms"),
                        do=[
                            pulse("EXCITATION", q("10 deg"), at=q("0 ms")),
                            turns(
                                "echo",
                                at=q("1.2 ms"),
                                every=q("1.2 ms"),
                                do=[echo("0 ms")],
                            ),
                        ],
                    )
                ],
            ),
            {"c": 1},
            0.0012,
            {"EXCITATION": 0.0012},
            id="water and fat",
        ),
        pytest.param(
            {"t": range(60), "z": range(20), **IMAGE},
            turns(
                "t",
                every=q("4.5 s"),
                do=[
                    pulse(
                        "LABELLING",
                        at=q("0.9 s"),
                        duration=q("1.8 s"),
                        where=[cut("t", 0, step=2)],
                    ),
                    made_of(
                        raw("ky", 64, "y", center_index=32),
                        KX,
                        at=q("3.6 s"),
                        do=[
                            turns(
                                "z",
                                every=q("40 ms"),
                                do=[
                                    pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                                    turns(
                                        "ky",
                                        at=q("0 ms"),
                                        every=q("0.5 ms"),
                                        do=[echo("0 ms")],
                                    ),
                                ],
                            )
                        ],
                    ),
                ],
            ),
            {"t": 2, "z": 1},
            12.64,
            {"EXCITATION": 0.016, "LABELLING": 2.756},
            id="labelled blood",
        ),
        pytest.param(
            {"c": range(2), **IMAGE},
            made_of(
                raw("pulse", 100, "c", "x", "y", by=None),
                raw("sample", 2048, "x", "y"),
                do=[
                    pulse("INVERSION", q("180 deg"), at=q("0 ms")),
                    turns(
                        "pulse",
                        at=q("20 ms"),
                        every=listed(
                            "pulse", *(12 + i % 3 for i in range(100)), unit="ms"
                        ),
                        do=[
                            pulse(
                                "EXCITATION",
                                listed(
                                    "pulse",
                                    *(10 + i % 60 for i in range(100)),
                                    unit="deg",
                                ),
                                at=q("0 ms"),
                            ),
                            echo("2 ms", "sample"),
                        ],
                    ),
                ],
            ),
            {"pulse": 3},
            0.061,
            {"EXCITATION": 0.002, "INVERSION": 0.061},
            id="fingerprinting",
        ),
        pytest.param(
            {"z": range(24), **IMAGE},
            made_of(
                raw("ky", None, "y"),
                raw("kx", None, "x"),
                do=[
                    {
                        "kind": "LOOP",
                        "name": "repetition",
                        "every": q("4 s"),
                        "do": [
                            pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                            echo("100 ms", "ky", "kx"),
                        ],
                    }
                ],
            ),
            {"z": 3},
            0.1,
            {"EXCITATION": 0.1},
            id="a header with TR, TE and flip angle",
        ),
        pytest.param(
            IMAGE,
            made_of(
                raw("ky", None, "y", center_index=20),
                raw("kx", None, "x"),
                do=[
                    pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                    turns("ky", at=q("10 ms"), every=q("1 ms"), do=[echo("0 ms")]),
                ],
            ),
            {},
            0.01,
            {"EXCITATION": 0.03},
            id="a train nobody said the length of",
        ),
        pytest.param(
            IMAGE,
            made_of(
                raw("ky", 64, "y"),
                KX,
                do=[
                    pulse("EXCITATION", q("90 deg"), at=q("0 ms")),
                    turns("ky", at=q("10 ms"), every=q("1 ms"), do=[echo("0 ms")]),
                ],
            ),
            {},
            0.01,
            {"EXCITATION": None},
            id="a train nobody said the middle of",
        ),
    ],
)
def test_an_mr_image_is_calculated_from_its_lines(
    extent: dict,
    root: dict,
    position: dict,
    start: float | None,
    times: dict,
) -> None:
    (one,) = seen(root, extent, position, SCANNER)
    assert one.start == (None if start is None else pytest.approx(start))
    assert until(one) == times
    assert {"x", "y"} <= set(one.calculated)
    unknown = {"z"} if root.get("axes", [{}])[0].get("size", 0) is None else set()
    assert set(one.unsaid) == unknown & extent.keys()


#: 3 angles, 5 phases, and twice as many pixels as the camera has.
STRIPES = made_of(
    raw("angle", 3, "y", "x"),
    raw("phase", 5, "y", "x"),
    raw("row", 128, "y"),
    raw("column", 128, "x"),
    do=[
        turns(
            "angle",
            every=q("120 ms"),
            do=[
                turns(
                    "phase",
                    every=q("20 ms"),
                    do=[
                        {
                            "kind": "HOLD",
                            "settings": [
                                {
                                    "kind": "MODULATOR",
                                    "part": "slm",
                                    "angle": listed("angle", 0, 60, 120, unit="deg"),
                                    "phase": {
                                        "kind": "LINEAR",
                                        "axis": "phase",
                                        "start": "0 deg",
                                        "step": "72 deg",
                                    },
                                },
                                _laser("blue", q("5 mW")),
                            ],
                            "do": [
                                read(
                                    "camera",
                                    gives=["row", "column"],
                                    duration=q("10 ms"),
                                )
                            ],
                        }
                    ],
                )
            ],
        )
    ],
)


def test_a_sim_image_is_calculated_from_its_stripes_as_an_mr_image_from_its_lines() -> (
    None
):
    extent = {"t": range(4), "c": range(1), **IMAGE}
    root = loop("t", every=q("1 s"), do=[STRIPES])
    (one,) = seen(root, extent, {"t": 2, "y": 9}, KINDS)
    # Which stripes it was lit with depends on what was read, and there were fifteen.
    slm = {n: a for h in one.held if h.part == "slm" for n, a in h.settings.items()}
    assert slm["angle"].needs == ("angle",) and slm["phase"].needs == ("phase",)
    assert number(one, "blue") == 5
    assert one.calculated == ("y", "x") and one.unsaid == () and one.needs == ()
    assert (one.start, one.end) == (pytest.approx(2), pytest.approx(2.33))

    (one,) = seen(root, extent, {"t": 2, "angle": 1, "phase": 3}, KINDS)
    assert (number(one, "slm", "angle"), number(one, "slm", "phase")) == (60, 216)
    assert one.start == pytest.approx(2.18)


@pytest.mark.parametrize(
    ("extent", "root", "calculated"),
    [
        pytest.param(
            {"c": range(3), "z": range(5), **IMAGE},
            loop(
                "z",
                do=[
                    made_of(
                        raw("line", 128, "y", by="REASSIGNMENT"),
                        raw("pixel", 128, "x", by="REASSIGNMENT"),
                        raw("element", 32, "y", "x", by="REASSIGNMENT"),
                        do=[
                            loop(
                                "c",
                                "line",
                                "pixel",
                                do=[read("camera", gives=["element"])],
                            )
                        ],
                    )
                ],
            ),
            ("y", "x"),
            id="airyscan",
        ),
        pytest.param(
            {"z": range(256), **IMAGE},
            made_of(
                raw("angle", 400, "z", "x", by="PROJECTION"),
                raw("column", 300, "z", "x", by="PROJECTION"),
                do=[
                    loop(
                        "angle",
                        do=[
                            {
                                "kind": "HOLD",
                                "settings": [{"kind": "STAGE", "part": "stage"}],
                                "do": [read("camera", gives=["y", "column"])],
                            }
                        ],
                    )
                ],
            ),
            ("z", "x"),
            id="a rotating sample",
        ),
        pytest.param(
            {"c": range(4), **IMAGE},
            made_of(
                raw("band", 32, "c", by="UNMIXING"),
                do=[loop("y", "x", do=[read("camera", gives=["band"])])],
            ),
            ("c",),
            id="unmixed spectra",
        ),
    ],
)
def test_microscopes_calculate_axes_too(
    extent: dict, root: dict, calculated: tuple[str, ...]
) -> None:
    (one,) = seen(root, extent, {}, KINDS)
    assert one.calculated == calculated and one.unsaid == ()


def test_slabs_are_calculated_each_for_itself() -> None:
    """A part of an axis can be calculated from reads the rest is not of."""
    extent = {"z": range(20), **IMAGE}
    slabs = [
        made_of(
            raw("kz", 16, "z"),
            raw("ky", 256, "y"),
            KX,
            where=[cut("z", first, first + 10)],
            do=[loop("kz", "ky", do=[echo("0 ms")])],
        )
        for first in (0, 10)
    ]
    root = group("IN_TURN", *slabs)
    assert [one.read.parent.parent.index for one in seen(root, extent, {"z": 12})] == [  # pyright: ignore[reportOptionalMemberAccess]
        4
    ]
    both = seen(root, extent, {})
    assert [one.needs for one in both] == [("z",), ("z",)]


def test_two_coils_an_image_was_calculated_from_need_no_word_more() -> None:
    reads = group("TOGETHER", echo("0 ms"), read("camera", gives=["kx"]))
    root = made_of(raw("ky", 8, "y"), KX, do=[loop("ky", do=[reads])])
    coils = {**SCANNER, "camera": "COIL"}
    assert len(seen(root, dict(IMAGE), {}, coils)) == 2


Y = raw("ky", 8, "y")


@pytest.mark.parametrize(
    ("root", "words"),
    [
        (
            made_of(Y, do=[loop("y", do=[echo("0 ms", "x")])]),
            "names 'y', which was calc",
        ),
        (made_of(Y, do=[loop("ky", do=[echo("0 ms", "x", "y")])]), "names 'y', which"),
        (
            made_of(Y, do=[loop("ky", do=[echo("0 ms", "x", into=[cut("y", 0, 1)])])]),
            "names 'y', which",
        ),
        (
            made_of(
                Y,
                do=[
                    pulse("EXCITATION", listed("y", *range(8), unit="deg")),
                    echo("0 ms", "ky", "x"),
                ],
            ),
            "name what was read, ['ky']",
        ),
        (loop("y", do=[made_of(Y, do=[echo("0 ms", "ky", "x")])]), "already runs over"),
        (loop("ky", do=[echo("0 ms", "x")]), "runs over 'ky'"),
        (
            group(
                "IN_TURN",
                made_of(Y, do=[echo("0 ms", "ky", "x")]),
                pulse("EXCITATION", listed("ky", *range(8), unit="deg")),
            ),
            "follows axis 'ky'",
        ),
        (made_of(raw("y", 8, "y"), do=[echo("0 ms", "x")]), "already the name"),
        (made_of(raw("ky", 8, "v"), do=[echo("0 ms", "x")]), "calculates 'v'"),
        (made_of(Y, Y, do=[echo("0 ms", "x")]), "names a raw axis once"),
        (made_of(Y, do=[pulse("EXCITATION")]), "nothing in it was read"),
        (made_of(Y, do=[]), "nothing in it was read"),
        (made_of(do=[echo("0 ms", "x")]), "at least 1"),
        (
            made_of(raw("ky", 8, "y", center_index=8), do=[echo("0 ms", "x")]),
            "has 8 positions",
        ),
        (
            made_of(
                raw("angle", 8, "y", center_index=4, by="PROJECTION"),
                do=[echo("0 ms", "x")],
            ),
            "only frequencies have a middle",
        ),
        (
            made_of(
                raw("ky", None, "y"),
                do=[loop(cut("ky", 0, 4), do=[echo("0 ms", "x")])],
            ),
            "give the raw axis a `size`",
        ),
        (
            made_of(Y, do=[made_of(raw("line", 8, "y"), do=[echo("0 ms", "x")])]),
            "around it already does",
        ),
        (
            loop("t", triggered_by="heart", do=[echo("0 ms", "x")]),
            "triggered by 'heart'",
        ),
    ],
)
def test_a_reconstruction_that_cannot_be_is_refused(root: dict, words: str) -> None:
    with pytest.raises(ValueError) as error:
        seen(root, EXTENT, {}, SCANNER)
    assert words in str(error.value)


def test_pulses_of_one_coil_need_an_order_or_their_times() -> None:
    both = [pulse("INVERSION", q("180 deg")), pulse("EXCITATION", q("9 deg"))]
    root = group("TOGETHER", *both, echo("3 ms", "x"))
    placed = place(stored_block(root), EXTENT)
    with pytest.raises(ValueError, match="say when each was"):
        list(check_blocks(placed, EXTENT, SCANNER, {}, frozenset({"head"})))


# ---- What was held ----


def test_the_inner_hold_wins() -> None:
    root = laser(
        "blue", "1 mW", do=[laser("blue", "20 mW", do=[read(**C0)]), read(**C1)]
    )
    assert number(at(root, c=0)[0], "blue") == 20
    assert number(at(root, c=1)[0], "blue") == 1


def test_steps_hide_neither_each_other_nor_the_level_they_leave() -> None:
    """Three powers during one exposure, on top of a resting one."""

    def step(power: str) -> dict:
        return laser("blue", power, duration=q("10 ms"))

    steps = group("IN_TURN", step("5 mW"), step("9 mW"))
    frame = read(**C0, duration=q("50 ms"))
    root = laser("blue", "1 mW", do=[group("TOGETHER", frame, steps)])
    (one,) = at(root, c=0)
    powers = {
        held.block: (held.settings["power"].scalar, held.relation) for held in one.held
    }
    assert [
        (scalar and scalar.spelled(), relation)
        for _, (scalar, relation) in sorted(powers.items())
    ] == [
        ("1 milliwatt", HeldRelation.AROUND),
        ("5 milliwatt", HeldRelation.TOGETHER),
        ("9 milliwatt", HeldRelation.TOGETHER),
    ]


def test_a_poor_file_says_what_belonged_together() -> None:
    root = group(
        "UNKNOWN", laser("blue", do=[read(**C0)]), laser("green", do=[read(**C1)])
    )
    (one,) = at(root, c=1, z=0)
    assert held(one) == {"green": HeldRelation.AROUND}
    assert one.unsaid == ("t", "z", "y", "x")
    assert [r.needs for r in at(root)] == [("c",), ("c",)]


def test_a_bleach_came_before_the_frames_after_it() -> None:
    def frames(start: int, stop: int) -> dict:
        shot = group("TOGETHER", laser("blue", duration=q("50 ms")), read(**FRAME))
        return loop(cut("t", start, stop), do=[shot])

    bleach = laser("green", "20 mW", duration=q("200 ms"))
    root = group("IN_TURN", frames(0, 5), bleach, frames(5, 60))
    (early,), (late,) = at(root, t=4), at(root, t=5)
    assert held(early) == {"blue": HeldRelation.TOGETHER, "green": HeldRelation.AFTER}
    assert held(late) == {"blue": HeldRelation.TOGETHER, "green": HeldRelation.BEFORE}


def test_values_in_a_loop_count_through_what_it_runs_over() -> None:
    fading = {"kind": "LINEAR", "axis": "t", "start": "10 mW", "stop": "1 mW"}
    root = loop(cut("t", 50), do=[laser("blue", fading, do=[read()])])
    assert number(at(root, t=50)[0], "blue") == 10
    assert number(at(root, t=59)[0], "blue") == 1
    assert at(root, t=3) == []


def test_every_fifth_frame() -> None:
    now_and_then = laser("green", do=[read(**C1)], where=[cut("t", 0, 60, step=5)])
    root = loop("t", do=[laser("blue", do=[read(**C0)]), now_and_then])
    assert len(at(root, t=5, c=1)) == 1
    assert at(root, t=6, c=1) == []
    assert at(root, c=1)[0].needs == ("t",)


def test_what_runs_on_its_own_clock_ran_alongside() -> None:
    """A flash every 100 ms and a film: whether one met a frame, nobody said."""
    film = loop("t", every=q("1 s"), do=[read(duration=q("50 ms"))])
    flash = loop(times=100, every=q("100 ms"), do=[laser("green", duration=q("1 ms"))])
    (one,) = at(group("TOGETHER", film, flash), t=3)
    assert held(one) == {"green": HeldRelation.PARALLEL}


def test_times_tell_which_frames_a_pulse_met() -> None:
    film = loop("t", every=q("1 s"), do=[read(duration=q("0.5 s"))])
    pulse = laser("green", at=q("2.2 s"), duration=q("1 s"))
    root = group("TOGETHER", film, pulse)
    relations = [held(at(root, t=t)[0])["green"] for t in (1, 2, 3, 4)]
    assert relations == [
        HeldRelation.AFTER,
        HeldRelation.TOGETHER,
        HeldRelation.TOGETHER,
        HeldRelation.BEFORE,
    ]


def test_sted_and_confocal_in_one_dataset() -> None:
    """400 pulses for every pixel of the one channel, and a plain scan for the other."""
    pulses = group(
        "TOGETHER",
        laser("red", at=q("0 ps"), duration=q("100 ps")),
        laser("green", "150 mW", at=q("150 ps"), duration=q("600 ps"))
        | {"role": "DEPLETION"},
        read(**C0, at=q("750 ps"), duration=q("8 ns")),
    )
    sted = loop("y", "x", do=[loop(times=400, every=q("25 ns"), do=[pulses])])
    plain = loop(
        "y",
        "x",
        do=[
            group(
                "TOGETHER",
                laser("blue", duration=q("2 us")),
                read(**C1, duration=q("2 us")),
            )
        ],
    )
    root = loop("t", every=q("30 s"), do=[sted, plain], how="IN_TURN")
    (one,), (two,) = at(root, t=0, c=0, y=0, x=0), at(root, t=0, c=1, y=0, x=0)
    assert held(one) == {"red": HeldRelation.TOGETHER, "green": HeldRelation.TOGETHER}
    assert [h.role for h in one.held if h.part == "green"] == [LightRole.DEPLETION]
    assert one.start == pytest.approx(750e-12)
    assert one.end == pytest.approx(399 * 25e-9 + 8.75e-9)
    assert held(two) == {"blue": HeldRelation.TOGETHER}


# ---- Values and the way the light went ----


def test_a_piece_says_positions_of_the_dataset() -> None:
    """Whatever it is in; what it holds counts through them."""
    inner = [
        {"where": [cut("z", 2, 4)], "value": {"kind": "CONSTANT", "number": 1}},
        {"where": [cut("z", 4, 6)], "value": {"kind": "CONSTANT", "number": 2}},
    ]
    ten = {"kind": "CONSTANT", "number": 10}
    piece = {
        "where": [cut("z", 2, 6)],
        "value": {"kind": "SUM", "values": [{"kind": "PIECES", "pieces": inner}, ten]},
    }
    value = PiecesValue.model_validate({"kind": "PIECES", "pieces": [piece]})
    answers = [value.at({"z": z}, {"z": range(8)}).scalar for z in range(8)]
    assert [a and a.number for a in answers] == [None, None, 11, 11, 12, 12, None, None]


@pytest.mark.parametrize(
    ("start", "step"), [("300 kelvin", "2 degC"), ("20 degC", "2 kelvin")]
)
def test_a_step_between_temperature_scales_is_refused(start: str, step: str) -> None:
    """2 degC more is not 275 K more."""
    with pytest.raises(ValueError, match="ambiguous"):
        LinearValue.model_validate({"axis": "z", "start": start, "step": step})


def edge(source: str, target: str, *roles: str) -> dict:
    return {"source": source, "target": target, "roles": list(roles)}


def test_a_way_with_pieces_taken_out() -> None:
    """Nothing left is no path, and light never goes straight back where it came from."""
    alone = LightPathModel.model_validate({"elements": [{"id": "l", "kind": "LASER"}]})
    assert path_at(alone, {"l": Settled(on=False)}, None) is None

    there_and_back = [
        edge(source, target)
        for one, other in (("stage", "lens"), ("lens", "cube"))
        for source, target in ((one, other), (other, one))
    ]
    scope = LightPathModel.model_validate(
        {
            "elements": [
                {"id": "stage", "kind": "STAGE"},
                {"id": "lens", "kind": "OBJECTIVE"},
                {"id": "cube", "kind": "FILTER"},
            ],
            "edges": there_and_back,
        }
    )
    out = Settled(in_beam=False)
    left = path_at(scope, {"cube": out, "lens": out}, None)
    assert left is not None
    assert [element.id for element in left.elements] == ["stage"]
    assert left.edges == []


def test_a_modulator_says_how_much_of_a_laser_it_let_through() -> None:
    """The laser is on by being named; what dims it is a setting of the part that did."""
    (hold, _) = checked(
        {
            "kind": "HOLD",
            "settings": [
                {"kind": "LASER", "part": "red"},
                {
                    "kind": "MODULATOR",
                    "part": "slm",
                    "transmission": {"kind": "CONSTANT", "number": 0.02},
                },
            ],
            "do": [{"kind": "READ", "part": "camera"}],
        }
    )
    assert isinstance(hold.block, Hold)
    red, slm = hold.block.settings
    assert red.gives_light()
    assert not slm.gives_light()
    set_ = settle(
        InstrumentElementKind.MODULATOR, {"transmission": Answer(Scalar(number=0.02))}
    )
    assert set_.config == {"transmission": 0.02}
    with pytest.raises(ValueError, match="transmission"):
        checked(
            {
                "kind": "HOLD",
                "settings": [
                    {
                        "kind": "MODULATOR",
                        "part": "slm",
                        "transmission": {"kind": "CONSTANT", "number": 2},
                    }
                ],
                "do": [{"kind": "READ", "part": "camera"}],
            }
        )


def test_a_closed_shutter_lets_nothing_through() -> None:
    scope = LightPathModel.model_validate(
        {
            "elements": [
                {"id": "one", "kind": "LASER"},
                {"id": "two", "kind": "LASER"},
                {"id": "aom", "kind": "MODULATOR"},
                {"id": "sample", "kind": "SAMPLE"},
                {"id": "camera", "kind": "CCD"},
            ],
            "edges": [
                edge("one", "aom"),
                edge("aom", "sample"),
                edge("two", "sample"),
                edge("sample", "camera"),
            ],
        }
    )
    left = path_at(
        scope, {"aom": Settled(open=False)}, "camera", {"two": LightRole.DEPLETION}
    )
    assert left is not None
    assert {e.id for e in left.elements} == {"two", "sample", "camera"}
    assert left.edges[0].roles == [LightRole.DEPLETION]


def test_a_source_is_dark_only_when_it_is_known_to_be() -> None:
    """On at the read, off in its turn, flashing at nobody knows which moments, or before it."""
    lasers = ("red", "blue", "green")
    scope = LightPathModel.model_validate(
        {
            "elements": [
                *({"id": one, "kind": "LASER"} for one in lasers),
                {"id": "sample", "kind": "SAMPLE"},
                {"id": "camera", "kind": "CCD"},
            ],
            "edges": [
                *(edge(one, "sample") for one in lasers),
                edge("sample", "camera"),
            ],
        }
    )

    def lit(root: dict, **position: int) -> set[str]:
        (one,) = at(root, **position)
        path = lit_path(scope, checked(root), one)
        assert path is not None
        return {element.id for element in path.elements} & set(lasers)

    channels = group(
        "UNKNOWN", laser("blue", do=[read(**C0)]), laser("green", do=[read(**C1)])
    )
    # Red is mentioned nowhere: nobody knows.
    assert lit(channels, c=0) == {"blue", "red"}
    flashes = loop(times=9, every=q("1 s"), do=[laser("green", duration=q("1 ms"))])
    film = laser("blue", do=[loop("t", do=[read()])])
    off = laser("red", duration=q("1 s"), where=[cut("t", 0, 1)])
    assert lit(group("TOGETHER", film, flashes, off), t=5) == {"blue", "green"}
    flash = laser("blue", duration=q("1 ms"))
    late = laser("green", duration=q("1 ms"))
    never = laser("red", "0 mW", duration=q("1 ms"))
    assert lit(group("IN_TURN", flash, never, read(), late), t=0) == {"blue"}


# ---- Routines ----


def autofocus(**more: Any) -> dict:
    """Eleven looks along z before the picture, none of which is in the data."""
    looks = {
        "kind": "LOOP",
        "name": "look",
        "times": 11,
        "do": [
            laser("green", "9 mW", do=[read(gives=["y", "x"], duration=q("10 ms"))])
        ],
    }
    return {
        "kind": "ROUTINE",
        "name": "Autofocus",
        "parts": ["stage", "camera", "green"],
        "found": [{"kind": "STAGE", "part": "stage", "z": q("12 um")}],
        "steps": [looks],
        **more,
    }


@pytest.mark.parametrize("how", ["IN_TURN", "TOGETHER", "UNKNOWN"])
def test_nothing_is_worked_out_from_a_routine(how: str) -> None:
    shot = laser("red", do=[loop("c", "z", do=[read(gives=["y", "x"])])], at=q("0 s"))
    root = loop("t", do=[autofocus(), shot], how=how, every=q("5 s"))
    (one,) = at(root, t=3, c=0, z=0, y=0, x=0)
    assert held(one) == {"red": HeldRelation.AROUND}
    assert one.part == "camera" and one.duration is None
    # Nobody said when the search was, listed first or not.
    search = next(p for p in checked(root) if isinstance(p.block, Routine))
    assert began(search, {"t": 0}) is None


def test_a_picture_after_a_routine_began_when_it_says() -> None:
    root = group("IN_TURN", autofocus(), read(gives=["t", "c", "z", "y", "x"]))
    (one,) = at(root, t=0, c=0, z=0, y=0, x=0)
    assert one.start is None


def focus_lock(*do: dict, **more: Any) -> dict:
    """Kept running while `do` did: it names its own parts, and not the lasers'."""
    return {
        "kind": "ROUTINE",
        "name": "Focus lock",
        "parts": ["stage"],
        "do": [*do],
        **more,
    }


@pytest.mark.parametrize("how", ["IN_TURN", "TOGETHER", "UNKNOWN"])
def test_what_ran_during_a_routine_is_as_if_it_had_not_been_there(how: str) -> None:
    colours = [
        laser(
            "red",
            do=[read(gives=["y", "x"], into=[cut("c", 0, 1)], duration=q("10 ms"))],
        ),
        laser("green", role="DEPLETION", duration=q("1 ms")),
    ]
    scan = loop("t", "z", do=colours, how=how, every=q("1 s"))
    found = [
        {"kind": "STAGE", "part": "stage", "z": listed("t", *range(60), unit="um")}
    ]
    steps = [laser("blue", "9 mW", do=[read("camera", duration=q("1 ms"))])]
    lock = focus_lock(
        scan, found=found, steps=steps, parts=["stage", "blue", "camera"], how=how
    )

    def answers(root: dict) -> list:
        return [
            (one.start, one.end, one.part, one.calculated, one.unsaid)
            + tuple(
                (h.part, h.relation, h.role, h.until_read, str(h.settings))
                for h in one.held
            )
            for one in at(root, t=3, c=0, z=1, y=0, x=0)
        ]

    assert answers(lock) == answers(scan)
    assert over(checked(lock)) == over(checked(scan))
    # And beside it: what was lit during the lock was lit, what its steps lit was not.
    (one,) = at(
        group("TOGETHER", focus_lock(laser("green"), steps=steps, parts=["stage", "blue", "camera"]),
              read(gives=["t", "c", "z", "y", "x"])),
        t=0,
    )  # fmt: skip
    assert held(one) == {"green": HeldRelation.TOGETHER}


def test_only_the_steps_of_a_routine_are_told_of() -> None:
    root = focus_lock(
        loop("t", do=[read()]), steps=[laser("red")], parts=["stage", "red"]
    )
    lock, step, turns, picture = checked(root)
    assert lock.steps == [step] and lock.inside == [turns]
    assert [one.described for one in (lock, step, turns, picture)] == [
        False,
        True,
        False,
        False,
    ]
    with pytest.raises(ValueError, match="says something of 'red'"):
        checked(focus_lock(loop("t", do=[read()]), steps=[laser("red")]))
    # Two detectors that made the same data are refused, whatever ran around them.
    every: dict[str, Any] = {"gives": ["t", "c", "z", "y", "x"]}
    checked(
        focus_lock(
            read(**every),
            steps=[read(**every), read("other", **every)],
            parts=["camera", "other"],
        )
    )
    with pytest.raises(ValueError, match="made the same data"):
        checked(focus_lock(read(**every), read("other", **every)))


def test_a_routine_finds_a_value_every_time_it_ran() -> None:
    def every_tenth(*found: float) -> dict:
        z = listed("t", *found, unit="um")
        return loop(
            "t",
            do=[
                autofocus(
                    where=[cut("t", 0, 60, step=10)],
                    found=[{"kind": "STAGE", "part": "stage", "z": z}],
                ),
                read(gives=["c", "z", "y", "x"]),
            ],
        )

    checked(every_tenth(12, 12.5, 12.4, 12, 13, 13))
    with pytest.raises(ValueError, match="6 along t"):
        checked(every_tenth(12, 13))


@pytest.mark.parametrize(
    ("more", "words"),
    [
        ({"parts": []}, "at least 1 item"),
        ({"parts": ["nurse"], "found": [], "steps": []}, "not one of the parts"),
        ({"parts": ["green", "camera"]}, "something of 'stage'"),
        ({"parts": ["stage", "camera"]}, "something of 'green'"),
        ({"parts": ["stage", "stage"]}, "names a part once"),
        ({"name": ""}, "at least 1 character"),
    ],
)
def test_a_routine_says_which_parts_took_part(more: dict, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        checked(loop("t", do=[autofocus(**more), read()]))


# ---- A table, a row per event: nobody knows where its axes end ----

EVENTS = {"t": ENDLESS, "y": ENDLESS, "x": ENDLESS}


def events(root: dict) -> list[Placed]:
    placed = place(stored_block(root), EVENTS)
    list(check_blocks(placed, EVENTS, KINDS, {}, SEEING))
    check_measured(placed, {"t"})
    return placed


def test_a_table_is_recorded_as_an_image_is() -> None:
    """An event camera makes all of it at once; a laser scan goes through y and x."""
    made = read(gives=["t", "y", "x"], duration=q("10 s"))
    placed = events(laser("blue", do=[made]))
    assert over(placed) == 10
    (one,) = readouts(placed, {"y": 4711, "x": 3}, EVENTS)
    assert number(one, "blue") == 1

    deeper = {"kind": "LINEAR", "axis": "y", "start": "1 mW", "stop": "3 mW"}
    line = loop(cut("x", 0, 512), every=q("10 us"), do=[read(gives=["t"])])
    scan = loop(
        cut("y", 0, 512),
        every=q("10 ms"),
        do=[laser("blue", deeper, do=[line], duration=q("6 ms"))],
    )
    placed = events(scan)
    (one,) = readouts(placed, {"y": 511, "x": 2}, EVENTS)
    assert number(one, "blue") == pytest.approx(3)
    assert one.start == pytest.approx(5.11002)


def test_a_loop_without_an_end_has_no_last_turn() -> None:
    turn = read(gives=["t", "x"], duration=q("1 ms"))
    placed = events(loop("y", every=q("10 ms"), do=[turn]))
    assert over(placed) is None
    (one,) = readouts(placed, {"y": 3, "x": 0}, EVENTS)
    assert one.start == pytest.approx(0.03)
    # Every third line, and still without an end.
    some = loop(cut("y", step=3), every=q("10 ms"), do=[turn])
    assert over(events(some)) is None
    (one,) = readouts(events(some), {"y": 6, "x": 0}, EVENTS)
    assert one.start == pytest.approx(0.02)


@pytest.mark.parametrize(
    ("root", "words"),
    [
        (loop("t", do=[read(gives=["y", "x"])]), "counts through 't'"),
        (read(gives=["y", "x"], into=[cut("t", 0, 1)]), "counts through 't'"),
        (
            laser(
                "blue",
                {"kind": "LINEAR", "axis": "t", "start": "1 mW", "step": "1 mW"},
                do=[read(gives=["t", "y", "x"])],
            ),
            "counts through 't'",
        ),
        (
            loop(
                "y",
                do=[laser("blue", listed("y", 1, 2, unit="mW"), duration=q("1 s"))],
            ),
            "say the `stop` of the LOOP",
        ),
        (
            loop(
                "y",
                do=[
                    laser(
                        "blue",
                        {
                            "kind": "LINEAR",
                            "axis": "y",
                            "start": "1 mW",
                            "stop": "2 mW",
                        },
                        duration=q("1 s"),
                    )
                ],
            ),
            "say the `stop` of the LOOP",
        ),
    ],
)
def test_what_a_table_cannot_say_is_refused(root: dict, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        events(root)
