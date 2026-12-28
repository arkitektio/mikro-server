"""What an MR image is weighted by, from its times alone."""

from math import radians

import pytest

from mrkit.contrast import Echo, Suppressed, Timing, Weighting, nulled, weighting

SPIN, GRADIENT, EITHER = [Echo.SPIN], [Echo.GRADIENT], [*Echo]


@pytest.mark.parametrize(
    ("echoes", "te", "tr", "ti", "flip", "expected", "without"),
    [
        (SPIN, 0.012, 0.6, None, 90, Weighting.T1, []),
        (SPIN, 0.1, 6.0, None, 150, Weighting.T2, []),
        (SPIN, 0.015, 4.0, None, 90, Weighting.PROTON_DENSITY, []),
        # FLAIR, whatever the sequence was called.
        (SPIN, 0.081, 9.0, 2.5, 150, Weighting.T2, [Suppressed.FLUID]),
        # MP-RAGE: T1, and an echo so early that its kind does not matter.
        (EITHER, 0.003, 1.8, 0.9, 8, Weighting.T1, [Suppressed.FLUID]),
        (GRADIENT, 0.03, 2.0, None, 70, Weighting.T2_STAR, []),
        # An echo-planar scan that does not say which echo it read.
        (EITHER, 0.087, 3.58, None, 80, None, []),
        # A fast one nobody says was spoiled may be balanced.
        (GRADIENT, 0.002, 0.004, None, 50, None, []),
    ],
)
def test_what_it_is_weighted_by(
    echoes: list[Echo],
    te: float,
    tr: float,
    ti: float | None,
    flip: float,
    expected: Weighting | None,
    without: list[Suppressed],
) -> None:
    timing = Timing(te, tr, ti, radians(flip), inverted=ti is not None)
    found, undecided = weighting(timing, echoes)
    assert found is expected, undecided
    assert (undecided is None) == (expected is not None)
    assert nulled(timing) == without
