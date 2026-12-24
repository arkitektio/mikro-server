"""How a value is known: what is less sure never replaces what is more."""

import pytest
from pydantic import ValidationError

from devicekit.known import KnownBy, both, written_over
from optikit.path import LightPathModel, SourceNominal, path_ref
from recordkit.instrument import InstrumentModel

GUESS = {"of": "pulseWidth", "known_by": "ASSUMED", "reason": "an application note"}


def test_a_basis_names_a_value_there_is() -> None:
    """Once, by the name GraphQL or Python has for it, and with a reason."""
    laser = SourceNominal.model_validate({"pulse_width": "650 ps", "basis": [GUESS]})
    assert laser.assumed("pulse_width", "wavelength") == {
        "pulse_width": "an application note"
    }
    for basis, words in (
        ([GUESS | {"of": "wavelength"}], "no such value"),
        ([GUESS, GUESS], "once"),
        ([GUESS | {"reason": None}], "`reason`"),
        ([GUESS | {"known_by": "SET"}], "nobody SET"),
    ):
        with pytest.raises(ValidationError, match=words):
            SourceNominal.model_validate({"pulse_width": "650 ps", "basis": basis})


def test_a_sum_is_as_sure_as_its_least_sure_part() -> None:
    """And has that one's reasons."""
    guess, sum_ = (KnownBy.ASSUMED, "a data sheet"), (KnownBy.INFERRED, "a sum")
    assert both([guess, sum_, (KnownBy.SET, None)]) == guess
    assert both([(KnownBy.SET, None), sum_]) == sum_
    assert both([(KnownBy.SET, None), (KnownBy.MEASURED, None)]) == (None, None)
    assert both([(KnownBy.SET, None), (KnownBy.SET, None)]) == (KnownBy.SET, None)


def test_a_guess_replaces_nothing_surer() -> None:
    """Unless a person says it, and what is surer takes the guess's place."""
    guess = {"of": "pulse_width", "known_by": "ASSUMED", "reason": "a data sheet"}
    guessed = {"pulse_width": "650 ps", "basis": [guess]}
    stated = {"pulse_width": "300 ps"}
    assert written_over(stated, guessed) == stated
    assert written_over(guessed, stated) == stated
    assert written_over({}, guessed) == guessed
    assert written_over(stated, guessed, ["pulse_width"]) == guessed


def test_every_kind_of_part_says_how_it_is_known() -> None:
    """The same list for all of them, beside what the part is."""
    basis = [{"of": "material", "known_by": "ASSUMED", "reason": "all such tubes"}]
    nominal = {"material": "tungsten", "basis": basis}
    tube = {"id": "tube", "kind": "XRAY_TUBE", "nominal": nominal}
    ct = InstrumentModel.model_validate({"elements": [tube]})
    assert ct.by_id["tube"].sold_as.assumed("material") == {
        "material": "all such tubes"
    }


def test_a_ref_moves_only_when_something_was_said() -> None:
    """A laser whose basis nobody gave is the laser it always was."""

    def ref(**nominal: object) -> str:
        laser = {"id": "laser", "kind": "LASER", "nominal": nominal}
        return path_ref(LightPathModel.model_validate({"elements": [laser]}))

    assert ref(pulse_width="650 ps") == ref(pulse_width="650 ps", basis=None)
    assert ref(pulse_width="650 ps") != ref(pulse_width="650 ps", basis=[GUESS])
