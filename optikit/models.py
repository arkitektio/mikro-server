"""Pydantic models of a recorded microscope state.

One model family serves input and output alike: a state is a *snapshot*, so
unlike the lightpath graph nothing is generated server-side and the structure a
client sends is exactly the structure every reader gets back.

The shape is deliberately two-layered. The fields every microscope has -- a
stage pose, an environment -- are first-class and quantity-typed, so a client
can ask "where was the stage" without knowing whose hardware recorded it. What
is left is honest heterogeneity: hardware exposes arbitrary named settings, so
devices carry a list of :class:`devicekit.models.SettingModel`. That keeps the
state composable without inventing a hardware ontology a real Optikit would
immediately outgrow.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from devicekit.models import DeviceStateModel, SettingModel
from kanne_server import quantities

__all__ = [
    "DeviceStateModel",
    "OptikitStateModel",
    "SettingModel",
    "StageStateModel",
]


class StageStateModel(BaseModel):
    """Where the stage was, per axis, as physical lengths."""

    x: quantities.Length | None = None
    y: quantities.Length | None = None
    z: quantities.Length | None = None


class OptikitStateModel(BaseModel):
    """The recorded microscope state pinned to a coordinate anchor."""

    stage: StageStateModel | None = None
    temperature: quantities.Temperature | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)
