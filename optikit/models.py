"""Pydantic models of a recorded microscope state.

One model family serves input and output alike: a state is a *snapshot*, so the
structure a client sends is exactly the structure every reader gets back.

The microscope itself is an *instrument* (:mod:`lightpath`), stored once by its content.
A state names it by `instrument` and says how it was set: which elements were engaged and
how each was driven (`elements`), the light on its edges (`beams`), plus the facts every
microscope has (stage, focus, environment, scan). Anything else is a device's named
settings (:class:`devicekit.models.SettingModel`).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field, model_serializer, model_validator

from devicekit.models import DeviceStateModel, SettingModel
from kanne_server import quantities
from lightpath.enums import ElementKind
from lightpath.objects.models import (
    AssetRef,
    BeamStateModel,
    LightpathGraphModel,
    Pose3DModel,
    SpectrumModel,
)
from optikit.path import StageStateModel, Stated

__all__ = [
    "ChannelSpectrumModel",
    "DeviceStateModel",
    "EdgeBeamModel",
    "ElementStateModel",
    "OptikitStateModel",
    "ScanStateModel",
    "SettingModel",
    "StageStateModel",
]


class ElementStateModel(BaseModel):
    """How one element of the instrument was set. Only the slots its kind reads."""

    element: str
    kind: ElementKind | None = None  # filled from the instrument at ingest
    engaged: bool | None = (
        None  # in the beam: turret slot selected, slider in, flip mirror up
    )
    pose: Pose3DModel | None = (
        None  # where an actuated element was; wins over the instrument's
    )
    settings: list[SettingModel] = Field(default_factory=list)
    on: bool | None = None
    power: quantities.Power | None = None
    wavelength: quantities.Length | None = None  # tunable sources
    repetition_rate: quantities.Frequency | None = None  # tunable sources
    intensity: float | None = None  # 0-1
    open: bool | None = None
    transmission: float | None = None  # 0-1
    exposure: quantities.Duration | None = None
    gain: float | None = None
    offset: float | None = None
    voltage: quantities.ElectricPotential | None = None
    binning: int | None = None
    correction_collar: quantities.Length | None = None
    iris: quantities.Length | None = None
    focal_length: quantities.Length | None = None
    band: SpectrumModel | None = None
    transmittance: float | None = None  # 0-1
    tilt_x: quantities.Angle | None = None
    tilt_y: quantities.Angle | None = None
    r_fraction: float | None = None
    diameter: quantities.Length | None = None
    angle: quantities.Angle | None = None
    retardance: float | None = None  # waves


_COMMON = frozenset({"element", "kind", "engaged", "pose", "settings"})

#: The behaviour each kind has, beyond being engaged, moved and named settings.
SLOTS_BY_KIND: dict[ElementKind, frozenset[str]] = {
    ElementKind.LASER: frozenset({"on", "power", "wavelength", "repetition_rate"}),
    ElementKind.LAMP: frozenset({"on", "intensity"}),
    ElementKind.OTHER_SOURCE: frozenset({"on", "intensity", "power", "wavelength"}),
    ElementKind.SHUTTER: frozenset({"open", "transmission"}),
    ElementKind.DETECTOR: frozenset({"exposure", "gain", "offset", "voltage"}),
    ElementKind.CCD: frozenset({"exposure", "gain", "offset", "binning"}),
    ElementKind.OBJECTIVE: frozenset({"correction_collar", "iris"}),
    ElementKind.LENS: frozenset({"focal_length"}),
    ElementKind.FILTER: frozenset({"band", "transmittance"}),
    ElementKind.MIRROR: frozenset({"tilt_x", "tilt_y"}),
    ElementKind.BEAM_SPLITTER: frozenset({"r_fraction"}),
    ElementKind.PINHOLE: frozenset({"diameter"}),
    ElementKind.APERTURE: frozenset({"diameter"}),
    ElementKind.POLARIZER: frozenset({"angle"}),
    ElementKind.WAVEPLATE: frozenset({"angle", "retardance"}),
    ElementKind.SAMPLE: frozenset(),
    ElementKind.CUSTOM: frozenset(),
    ElementKind.OTHER: frozenset(),
}


class EdgeBeamModel(BeamStateModel):
    """The light on one edge of the instrument."""

    edge: str


class ScanStateModel(BaseModel):
    """How a point scanner swept."""

    dwell_time: quantities.Duration | None = None
    zoom: float | None = None
    averaging: int | None = None
    bidirectional: bool | None = None


class ChannelSpectrumModel(BaseModel):
    """What one channel excited and detected: the facts a fluorophore is matched against."""

    excitation: quantities.Length | None = None
    emission: quantities.Length | None = None
    detection: SpectrumModel | None = None


class OptikitStateModel(BaseModel):
    """The recorded microscope state pinned to a coordinate anchor."""

    instrument: AssetRef | None = None
    elements: list[ElementStateModel] = Field(default_factory=list)
    beams: list[EdgeBeamModel] = Field(default_factory=list)
    stage: StageStateModel | None = None
    focus: quantities.Length | None = None
    temperature: quantities.Temperature | None = None
    humidity: float | None = None  # relative, 0-1
    co2: float | None = None  # fraction, 0-1
    scan: ScanStateModel | None = None
    channel: ChannelSpectrumModel | None = None
    devices: list[DeviceStateModel] = Field(default_factory=list)
    # Only when the instrument is a light path: its elements' settings, by element id.
    path_config: dict[str, dict[str, Any]] | None = None
    stated: list[Stated] = Field(default_factory=list)

    @model_serializer(mode="wrap")
    def _without_an_unused_path(
        self, dump: Callable[[Any], dict[str, Any]]
    ) -> dict[str, Any]:
        # A state on an instrument graph dumps as it always did, or signed ones would differ.
        data = dump(self)
        if data.get("path_config") is None:
            data.pop("path_config", None)
        if not data.get("stated"):
            data.pop("stated", None)
        return data

    @model_validator(mode="after")
    def _names_its_instrument(self) -> OptikitStateModel:
        if (self.elements or self.beams) and self.instrument is None:
            raise ValueError(
                "`elements` and `beams` name parts of an instrument, so the state must name it: set `instrument` (or `instrumentGraph`)."
            )
        return self

    def against(self, graph: LightpathGraphModel) -> OptikitStateModel:
        """This state checked against its instrument, each entry's `kind` filled in."""
        edges = {edge.id for edge in graph.edges}
        entries = []
        for entry in self.elements:
            element = graph.element(entry.element)
            if element is None:
                raise ValueError(
                    f"The state sets element {entry.element!r}, which instrument {self.instrument} does not have."
                )
            stray = {
                name
                for name in entry.model_fields_set - _COMMON
                if getattr(entry, name) is not None
            } - SLOTS_BY_KIND[element.kind]
            if stray:
                raise ValueError(
                    f"Element {entry.element!r} is a {element.kind.value}, which does not read {', '.join(f'`{name}`' for name in sorted(stray))}."
                )
            entries.append(entry.model_copy(update={"kind": element.kind}))
        engaged = {entry.element for entry in entries if entry.engaged}
        for group in graph.groups:
            both = sorted(engaged.intersection(group.elements))
            if len(both) > 1:
                raise ValueError(
                    f"{both} are all engaged, but group {group.name!r} engages one at a time."
                )
        for beam in self.beams:
            if beam.edge not in edges:
                raise ValueError(
                    f"The state puts a beam on edge {beam.edge!r}, which instrument {self.instrument} does not have."
                )
        return self.model_copy(update={"elements": entries})


def engaged_path(
    graph: LightpathGraphModel, state: OptikitStateModel
) -> LightpathGraphModel:
    """The part of the instrument this state engaged.

    An element drops out when the state disengages it, or engages another of its group;
    an edge when either end does. Unstated elements stay.
    """
    engaged = {e.element for e in state.elements if e.engaged}
    out = {e.element for e in state.elements if e.engaged is False}
    for group in graph.groups:
        if engaged.intersection(group.elements):
            out |= set(group.elements) - engaged
    elements = [e for e in graph.elements if e.id not in out]
    return LightpathGraphModel(
        elements=elements,
        edges=[
            edge
            for edge in graph.edges
            if edge.source_element_id not in out and edge.target_element_id not in out
        ],
        groups=[],
    )
