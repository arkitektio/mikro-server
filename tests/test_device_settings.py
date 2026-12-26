"""A device's setting says exactly one thing.

The docstring and the SDL always said "exactly one value slot"; the validator enforced "at
most one", so a setting with nothing in it was accepted. The rule is the server's, so it is
enforced here.
"""

import pytest
from pydantic import ValidationError

from devicekit.models import SettingModel


def test_one_filled_slot_is_a_setting() -> None:
    """Each of the four slots alone is a setting."""
    assert SettingModel(name="power", number=20.0).number == 20.0
    assert SettingModel(name="position", text="GFP").text == "GFP"
    assert SettingModel(name="shutter", flag=True).flag is True


def test_two_filled_slots_are_two_settings() -> None:
    """A setting holding two values is two settings, and is refused."""
    with pytest.raises(ValidationError, match="more than one value slot"):
        SettingModel(name="power", number=20.0, text="20")


def test_an_empty_setting_is_refused() -> None:
    """Exactly one slot, not at most one: a setting with nothing to say is refused."""
    with pytest.raises(ValidationError, match="fills no value slot"):
        SettingModel(name="power")
