"""The recording as a tree of blocks: what fits, when each read was, and what was held for it."""

from typing import Any

import pytest

from core.logic.recording import lit_path
from optikit.path import LightPathModel, LightRole
from recordkit.blocks import (
    MAX_BLOCKS,
    Combination,
    HoldRole,
    Placed,
    Routine,
    began,
    check_blocks,
    over,
    place,
    stored_block,
)
from recordkit.reading import HeldRelation, Readout, readouts
from recordkit.route import path_at
from recordkit.settings import Settled
from recordkit.values import LinearValue, PiecesValue, meet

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
    "camera": "CCD",
    "other": "CCD",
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
        (laser("camera", duration=q("1 s")), "is a CCD"),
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
    (one,) = readouts(placed, {}, EXTENT, centred=True)
    assert (one.start, one.end) == (pytest.approx(0.025), pytest.approx(0.035))
    assert over(placed, centred=True) == pytest.approx(0.035)


def pulse(role: str, angle: dict | None = None, **more: Any) -> dict:
    """A pulse of the body coil."""
    turned = {} if angle is None else {"flip_angle": angle}
    held = {"kind": "MR_COIL", "part": "body", **turned}
    return {"kind": "HOLD", "role": role, "settings": [held], **more}


def weighting(role: str, **more: Any) -> dict:
    held = {"kind": "MR_GRADIENT", "part": "gradients", **more}
    return {"kind": "HOLD", "role": role, "settings": [held]}


def lines(*do: dict, every: str = "2 s", how: str = "IN_TURN") -> dict:
    """A repetition per line of k-space, which the image does not show."""
    hidden = loop(do=list(do), name="line", times=8, every=q(every), how=how)
    hidden.pop("over")
    return {**hidden, "combined": "RECONSTRUCTED"}


def echo(at: str, **more: Any) -> dict:
    return read("head", gives=["x"], at=q(at), **more)


SCANNER = {"body": "MR_COIL", "head": "MR_COIL", "gradients": "MR_GRADIENT"}
TURBO = {
    **lines(pulse("REFOCUSING", q("150 deg")), echo("5 ms"), every="10 ms"),
    "name": "echo",
    "at": q("5 ms"),
}


@pytest.mark.parametrize(
    ("root", "position", "start", "pulses"),
    [
        pytest.param(
            lines(
                pulse("INVERSION", q("180 deg"), at=q("0 ms")),
                pulse("FAT_SUPPRESSION"),
                pulse("EXCITATION", q("9 deg"), at=q("900 ms"), duration=q("1 ms")),
                echo("903 ms"),
                weighting("SPOILING"),
            ),
            {},
            0.903,
            {"INVERSION": 180, "FAT_SUPPRESSION": None, "EXCITATION": 9},
            id="mprage",
        ),
        pytest.param(
            lines(pulse("EXCITATION", q("9 deg")), echo("3 ms"), how="UNKNOWN"),
            {},
            0.003,
            {"EXCITATION": 9},
            id="a header with TR, TE and flip angle",
        ),
        pytest.param(
            loop(
                "t",
                every=q("3 s"),
                how="IN_TURN",
                do=[
                    pulse("EXCITATION", q("90 deg")),
                    weighting(
                        "DIFFUSION",
                        b_value={
                            "kind": "LINEAR",
                            "axis": "t",
                            "start": "0 s/mm**2",
                            "step": "10 s/mm**2",
                        },
                    ),
                    pulse("REFOCUSING", q("180 deg"), at=q("44 ms")),
                    echo("89 ms"),
                ],
            ),
            {"t": 2},
            6.089,
            {"EXCITATION": 90, "DIFFUSION": 20, "REFOCUSING": 180},
            id="diffusion",
        ),
        pytest.param(
            lines(pulse("EXCITATION", q("90 deg")), TURBO),
            {},
            0.010,
            {"EXCITATION": 90, "REFOCUSING": 150},
            id="turbo spin echo",
        ),
        pytest.param(
            loop(
                "t",
                every=q("1 min"),
                do=[
                    lines(
                        pulse("EXCITATION", listed("t", *range(60), unit="deg")),
                        echo("3 ms"),
                    )
                ],
            ),
            {"t": 7},
            420.003,
            {"EXCITATION": 7},
            id="variable flip angle",
        ),
    ],
)
def test_an_mr_scan_is_pulses_of_a_coil_and_a_read_of_another(
    root: dict, position: dict, start: float, pulses: dict
) -> None:
    placed = place(stored_block(root), EXTENT)
    list(check_blocks(placed, EXTENT, SCANNER, {}, frozenset({"head"})))
    (one,) = readouts(placed, position, EXTENT, centred=True)
    assert one.start == pytest.approx(start)
    told = {
        held.role.value: next(
            (answer.scalar.number for answer in held.settings.values()), None
        )
        for held in one.held
        if held.role and held.role is not HoldRole.SPOILING
    }
    assert told == pulses


def test_pulses_of_one_coil_need_an_order_or_their_times() -> None:
    both = [pulse("INVERSION", q("180 deg")), pulse("EXCITATION", q("9 deg"))]
    root = lines(*both, echo("3 ms"), how="TOGETHER")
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
        "do": [looks],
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
        ({"parts": ["nurse"], "found": [], "do": []}, "not one of the parts"),
        ({"parts": ["green", "camera"]}, "something of 'stage'"),
        ({"parts": ["stage", "camera"]}, "something of 'green'"),
        ({"parts": ["stage", "stage"]}, "names a part once"),
        ({"name": ""}, "at least 1 character"),
    ],
)
def test_a_routine_says_which_parts_took_part(more: dict, words: str) -> None:
    with pytest.raises(ValueError, match=words):
        checked(loop("t", do=[autofocus(**more), read()]))
