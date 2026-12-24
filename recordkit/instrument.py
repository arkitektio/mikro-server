"""What a dataset was recorded with: one instrument, as its parts and what goes between them.

An instrument is the same thing whether light, electrons, X-rays or radio waves go through it. The
edges say which, and each edge is held against what the parts at its ends can send and take. It is
stored once by its content and never changed, so several datasets can be recorded with one: what an
MR scanner and the microscope in its bore each made.

It says nothing about how anything was set. The recording does, about the parts, by their ids.
"""

import hashlib
import json
from collections.abc import Iterable, Iterator, Mapping
from functools import cached_property
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from devicekit.models import DetectorMode, _in_base_units, canonical
from kanne_server import quantities
from mrkit.train import Preparation
from optikit import path as optics
from optikit.path import IdentifierModel, LightRole, PathVia, said
from recordkit.blocks import Hold, HoldRole, Placed, Read
from recordkit.claims import ClaimKind
from recordkit.parts import (
    ELEMENTS,
    PORTS,
    TOUCHING,
    AnyElement,
    Element,
    InstrumentEdgeKind,
    InstrumentElementKind,
)
from recordkit.settings import MODE, SLOT

Kind = InstrumentElementKind


# ---- Edges ----


class Edge(BaseModel):
    """Something goes from one part to another."""

    model_config = ConfigDict(extra="forbid")

    source: str
    target: str

    @property
    def carries(self) -> InstrumentEdgeKind:
        """What goes along it."""
        return self.kind  # pyright: ignore[reportAttributeAccessIssue]


class LightEdge(Edge):
    kind: Literal[InstrumentEdgeKind.LIGHT] = InstrumentEdgeKind.LIGHT
    roles: list[LightRole] = Field(default_factory=list)  # several where beams share it
    photons: Annotated[int, Field(ge=1)] | None = None  # absorbed at once
    via: PathVia | None = None
    distance: quantities.Length | None = None
    focused: bool = False  # as far as focusing put it, instead of a distance
    medium: str | None = None

    @field_validator("roles")
    @classmethod
    def _each_once(cls, roles: list[LightRole]) -> list[LightRole]:
        return [role for role in LightRole if role in roles]

    @model_validator(mode="after")
    def _one_distance(self) -> "LightEdge":
        if self.focused and self.distance is not None:
            raise ValueError(
                f"The edge {self.source} -> {self.target} has a `distance` and is `focused`; say one."
            )
        return self


class ElectronEdge(Edge):
    kind: Literal[InstrumentEdgeKind.ELECTRON] = InstrumentEdgeKind.ELECTRON


class XrayEdge(Edge):
    kind: Literal[InstrumentEdgeKind.XRAY] = InstrumentEdgeKind.XRAY


class IonEdge(Edge):
    kind: Literal[InstrumentEdgeKind.ION] = InstrumentEdgeKind.ION


class RadioEdge(Edge):
    """Between a coil and the spins. One says that they hear each other, either way around."""

    kind: Literal[InstrumentEdgeKind.RADIO] = InstrumentEdgeKind.RADIO


class FieldEdge(Edge):
    kind: Literal[InstrumentEdgeKind.FIELD] = InstrumentEdgeKind.FIELD


class WireEdge(Edge):
    kind: Literal[InstrumentEdgeKind.WIRE] = InstrumentEdgeKind.WIRE
    source_port: str | None = None  # the output it leaves
    target_port: str | None = None  # the input it enters: 'channel 1', 'AI0'


#: Each kind's strict member, by its kind.
EDGES: dict[InstrumentEdgeKind, type[Edge]] = {
    InstrumentEdgeKind.LIGHT: LightEdge,
    InstrumentEdgeKind.ELECTRON: ElectronEdge,
    InstrumentEdgeKind.XRAY: XrayEdge,
    InstrumentEdgeKind.ION: IonEdge,
    InstrumentEdgeKind.RADIO: RadioEdge,
    InstrumentEdgeKind.FIELD: FieldEdge,
    InstrumentEdgeKind.WIRE: WireEdge,
}
AnyEdge = Annotated[
    LightEdge | ElectronEdge | XrayEdge | IonEdge | RadioEdge | FieldEdge | WireEdge,
    Field(discriminator="kind"),
]


# ---- The instrument ----

#: What can make data. A coil does when it receives.
_LISTENING = (
    Kind.DETECTOR,
    Kind.CAMERA,
    Kind.ELECTRODE,
    Kind.HEADSTAGE,
    Kind.AMPLIFIER,
)
#: What acts on spins, or hears them.
_ON_SPINS = (Kind.COIL, Kind.GRADIENT, Kind.MAGNET, Kind.SHIM)

#: What only a pulse or a gradient is for.
PULSES = frozenset(
    {
        HoldRole.REFOCUSING,
        HoldRole.BLOOD_SUPPRESSION,
        HoldRole.DIFFUSION,
        HoldRole.FLOW_ENCODING,
        HoldRole.SPOILING,
        *(HoldRole(kind.value) for kind in Preparation),
    }
)
#: What the gradients do alone.
_BY_GRADIENTS = (HoldRole.DIFFUSION, HoldRole.FLOW_ENCODING)


class InstrumentModel(BaseModel):
    """An instrument: its parts, and what goes between them."""

    model_config = ConfigDict(extra="forbid")

    identifiers: list[IdentifierModel] = Field(default_factory=list)  # the body's
    elements: list[AnyElement] = Field(min_length=1)  # pyright: ignore[reportInvalidTypeForm]
    edges: list[AnyEdge] = Field(default_factory=list)

    @cached_property
    def by_id(self) -> dict[str, Element]:
        """Its parts by their ids."""
        return {element.id: element for element in self.elements}

    @cached_property
    def carriers(self) -> dict[str, Element]:
        """What holds a part, or has it in a slot, by the id of that part."""
        return {held: one for one in self.elements for held in one.carries()}

    def walk(self) -> Iterator[Element]:
        """Every part, those in a changer included."""
        yield from self.elements

    def named(self) -> dict[str, str]:
        """Every part, and what kind it is."""
        return {element.id: element.is_a.value for element in self.elements}

    # ---- Whether it can be ----

    @model_validator(mode="after")
    def _is_one(self) -> "InstrumentModel":
        ids = [element.id for element in self.elements]
        twice = sorted({part for part in ids if ids.count(part) > 1})
        if twice:
            raise ValueError(f"A part is named by its id, but {twice} repeat.")
        self._holds_what_there_is()
        for edge in self.edges:
            self._can_go(edge)
        for element in self.elements:
            if element.is_a is not Kind.SAMPLE:
                continue
            said_ = element.model_dump(
                exclude={"id", "kind", "pose"}, exclude_none=True
            )
            if any(said_.values()):
                raise ValueError(
                    f"The sample {element.id!r} is where things go to, not what it was: that is said by what `measures` the dataset."
                )
        return self

    def _holds_what_there_is(self) -> None:
        by: dict[str, str] = {}
        for element in self.elements:
            for held in element.carries():
                if held not in self.by_id:
                    raise ValueError(
                        f"{element.id!r} holds {held!r}, which is not one of the parts."
                    )
                if held in by:
                    raise ValueError(
                        f"{held!r} is held by {by[held]!r} and by {element.id!r}: it can be in one place."
                    )
                by[held] = element.id
        for start in by:
            around, seen = start, {start}
            while around in by:
                around = by[around]
                if around in seen:
                    raise ValueError(f"{start!r} holds itself, by way of others.")
                seen.add(around)

    def _in_slot(self, name: str) -> Element | None:
        """The changer a part is in, if it is in one."""
        around = self.carriers.get(name)
        return around if around is not None and around.is_a is Kind.CHANGER else None

    def _ports(self, name: str) -> tuple[frozenset[Any], frozenset[Any]]:
        """What can enter and leave a part; a changer, what can go through any part in it."""
        element = self.by_id[name]
        if element.is_a is not Kind.CHANGER:
            return PORTS.get(element.is_a, (frozenset(), frozenset()))
        inside = [self._ports(held) for held in element.carries()]
        if not inside:
            return PORTS[Kind.CUSTOM]
        return (
            frozenset().union(*(into for into, _ in inside)),
            frozenset().union(*(out for _, out in inside)),
        )

    def _can_go(self, edge: Edge) -> None:
        """Refuse an edge its ends cannot have."""
        what, called = edge.carries, f"The edge {edge.source} -> {edge.target}"
        for end in (edge.source, edge.target):
            if end not in self.by_id:
                raise ValueError(f"{called} names {end!r}, which is not a part of it.")
            changer = self._in_slot(end)
            if changer is not None and what is not InstrumentEdgeKind.WIRE:
                raise ValueError(
                    f"{called} names {end!r}, which is in the changer {changer.id!r}: name the changer, which stands for what it had in the beam."
                )
        source, target = self.by_id[edge.source], self.by_id[edge.target]
        if edge.source == edge.target:
            raise ValueError(f"{called} goes nowhere.")
        if what is InstrumentEdgeKind.WIRE:
            for one, other in ((source, target), (target, source)):
                if one.is_a is Kind.SAMPLE and other.is_a not in TOUCHING:
                    raise ValueError(
                        f"{called} is a WIRE to the sample {one.id!r}, which only an ELECTRODE touches, and {other.id!r} is a {other.is_a.value}."
                    )
            return
        if what not in self._ports(edge.source)[1]:
            raise ValueError(
                f"{called} is {what.value}, but no {what.value} comes out of a {source.is_a.value}."
            )
        if what not in self._ports(edge.target)[0]:
            raise ValueError(
                f"{called} is {what.value}, but no {what.value} goes into a {target.is_a.value}."
            )

    # ---- What a recording may say of it ----

    def listening(self) -> frozenset[str]:
        """The parts that can make data."""
        return frozenset(
            one.id
            for one in self.elements
            if one.is_a in _LISTENING
            or (
                one.is_a is Kind.COIL
                and (one.sold_as is None or one.sold_as.receives is not False)
            )
        )

    def choices(self) -> dict[str, dict[str, frozenset[str]]]:
        """What a part's setting may name: the slots of a changer, the modes of a detector."""
        named: dict[str, dict[str, frozenset[str]]] = {}
        for one in self.elements:
            slots = getattr(one, "slots", None)
            if slots is not None:
                named[one.id] = {SLOT: frozenset(slot.name for slot in slots)}
            modes: Iterable[DetectorMode] | None = getattr(one.sold_as, "modes", None)
            if modes:
                named[one.id] = {MODE: frozenset(mode.value for mode in modes)}
        return named

    def centre(self, placed: list[Placed]) -> list[Placed]:
        """Mark the blocks whose `at` says their middle, as for pulses and echoes.

        TE is the middle of an echo, and TI that of an inversion. A camera beside the scanner
        still begins its exposure when it says.
        """
        hearing = {self.by_id[part].is_a for part in self.listening()}
        for here in placed:
            block, about = here.block, set[Kind]()
            if isinstance(block, Hold):
                about = self._kinds(one.part for one in block.settings)
                here.centred = block.role in PULSES or bool(about & set(_ON_SPINS))
            elif isinstance(block, Read):
                about = self._kinds([block.part]) if block.part else hearing
                here.centred = about == {Kind.COIL}
        return placed

    def _kinds(self, names: Iterable[str]) -> set[Kind]:
        return {self.by_id[name].is_a for name in names if name in self.by_id}

    def refuse(self, hold: Hold) -> str | None:
        """Why it cannot have done a hold; None when it can, or nobody said it cannot."""
        role = hold.role
        held = [self.by_id.get(settings.part) for settings in hold.settings]
        kinds = {part.is_a for part in held if part is not None}
        tipped = [one for one in hold.stated if one.kind is ClaimKind.FLIP_ANGLE]
        pulsed = role is not None and role not in _BY_GRADIENTS
        for settings, part in zip(hold.settings, held, strict=True):
            if part is None or part.is_a is not Kind.COIL or part.sold_as is None:
                continue
            drove = "voltage" in settings.values()
            if part.sold_as.transmits is False and (
                pulsed or drove or any(c.part in (None, part.id) for c in tipped)
            ):
                return f"{part.id!r} does not transmit."
        if role is None:
            return None
        spins = bool(kinds) and kinds <= set(_ON_SPINS)
        if role not in PULSES:
            if not spins or (role is HoldRole.EXCITATION and Kind.COIL in kinds):
                return None
            if role is HoldRole.EXCITATION:
                return f"{role.value} is done by a coil, not by {hold.parts()}."
            return f"{role.value} is what light was for."
        doing, what = {Kind.COIL, Kind.CUSTOM}, "a coil"
        if role in _BY_GRADIENTS:
            doing, what = {Kind.GRADIENT, Kind.CUSTOM}, "the gradients"
        elif role is HoldRole.SPOILING:
            doing, what = {*doing, Kind.GRADIENT}, "a coil or the gradients"
        if kinds & doing:
            return None
        return f"{role.value} is done by {what}, not by {hold.parts()}."


class InstrumentSent(InstrumentModel):
    """An instrument as sent: flat GraphQL inputs, read into the strict members."""

    @model_validator(mode="before")
    @classmethod
    def _as_said(cls, data: Any) -> Any:  # noqa: ANN401 -- as sent
        return said(data)

    def alone(self) -> InstrumentModel:
        """The instrument, without what was sent beside it."""
        own = {name: getattr(self, name) for name in InstrumentModel.model_fields}
        return InstrumentModel.model_construct(**own)


class RecordedWith(InstrumentSent):
    """The instrument a dataset was recorded with: a stored one, or what it is made of."""

    #: The id of a stored one.
    instrument: str | None = None
    elements: list[AnyElement] = Field(default_factory=list)  # pyright: ignore[reportInvalidTypeForm]

    @model_validator(mode="after")
    def _one_of_them(self) -> "RecordedWith":
        parts = bool(self.elements or self.edges or self.identifiers)
        if (self.instrument is not None) == parts or (parts and not self.elements):
            raise ValueError(
                "Say what recorded it once: a stored `instrument`, or its `elements` and `edges`."
            )
        return self

    @property
    def made_of(self) -> InstrumentModel | None:
        """What it is made of; None for a stored one."""
        return self.alone() if self.elements else None


# ---- Stored once by content ----

#: `Instrument.graph` of one told in these parts; an older one has no such key.
KEY = "instrument"


def is_stored(graph: Mapping[str, Any] | None) -> bool:
    """Whether what the database holds of an instrument is told in these parts."""
    return KEY in (graph or {})


def stored_instrument(graph: Mapping[str, Any]) -> InstrumentModel:
    """An instrument as it was stored."""
    return InstrumentModel.model_validate(graph[KEY])


def _filled(value: Any) -> Any:  # noqa: ANN401 -- a JSON-like tree
    """Without unset fields, so one added later changes no stored ref."""
    if isinstance(value, dict):
        kept = {key: _filled(item) for key, item in value.items()}
        return {k: v for k, v in kept.items() if v not in (None, [], {}, "")}
    return [_filled(item) for item in value] if isinstance(value, list) else value


def _ordered(rows: Iterable[Any]) -> list[Any]:
    return sorted(rows, key=lambda row: json.dumps(row, sort_keys=True))


def instrument_ref(instrument: InstrumentModel) -> str:
    """The content address of an instrument: whatever its order, or how its units are spelled."""
    data = _filled(_in_base_units(canonical(instrument.model_dump(mode="json"))))
    for element in data["elements"]:
        if "holds" in element:
            element["holds"].sort()
        for name in ("identifiers", "slots"):
            if name in element:
                element[name] = _ordered(element[name])
    for name in ("elements", "edges", "identifiers"):
        if name in data:
            data[name] = _ordered(data[name])
    payload = json.dumps({"instrument": data}, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


# ---- Its light, as a path ----

#: What only light goes through.
FOR_LIGHT = frozenset(
    kind
    for kind, (into, out) in PORTS.items()
    if into | out == {InstrumentEdgeKind.LIGHT}
)
#: What something else goes through than light.
_FOR_OTHERS = frozenset(
    kind
    for kind, (into, out) in PORTS.items()
    if InstrumentEdgeKind.LIGHT not in into | out
) | {Kind.GANTRY}


def path_kind(kind: Kind) -> str:
    """What a light path calls a kind."""
    return optics.PathElementKind.CCD.value if kind is Kind.CAMERA else kind.value


_PATH_KINDS = {kind.value for kind in optics.PathElementKind}


def light_path(instrument: InstrumentModel) -> optics.LightPathModel | None:
    """What light goes through in it; None when no light does.

    What is joined to nothing is there too, unless it may be for something else than light. A stage
    stands in the path for the sample on it.
    """
    edges = [edge for edge in instrument.edges if isinstance(edge, LightEdge)]
    kinds = {one.is_a for one in instrument.elements}
    alone = not kinds & _FOR_OTHERS
    seeing = bool(kinds & {Kind.CAMERA, Kind.DETECTOR})
    if not edges and not kinds & FOR_LIGHT and not (alone and seeing):
        return None
    met = {end for edge in edges for end in (edge.source, edge.target)}
    there = [
        one
        for one in instrument.elements
        if path_kind(one.is_a) in _PATH_KINDS
        and not isinstance(instrument.carriers.get(one.id), ELEMENTS[Kind.CHANGER])
        and (alone or one.is_a in FOR_LIGHT or one.id in met)
    ]
    stands = _stages(instrument, [one.id for one in there if one.is_a is Kind.SAMPLE])
    holding = {stage: sample for sample, stage in stands.items()}
    return optics.LightPathModel.model_validate(
        {
            "identifiers": _dumped(instrument.identifiers),
            "elements": [
                _optical(one, instrument, holding)
                for one in instrument.elements
                if one.id in holding or (one in there and one.id not in stands)
            ],
            "edges": [
                {
                    **edge.model_dump(mode="json", exclude={"kind"}, exclude_none=True),
                    "source": stands.get(edge.source, edge.source),
                    "target": stands.get(edge.target, edge.target),
                }
                for edge in edges
            ],
        }
    )


def _dumped(models: Iterable[BaseModel]) -> list[dict[str, Any]]:
    return [one.model_dump(mode="json", exclude_none=True) for one in models]


def _stages(instrument: InstrumentModel, samples: Iterable[str]) -> dict[str, str]:
    """The stage each sample is on, whatever is between them; a stage stands for one sample."""
    found: dict[str, str] = {}
    for sample in samples:
        around = instrument.carriers.get(sample)
        while around is not None and around.is_a is not Kind.STAGE:
            around = instrument.carriers.get(around.id)
        if around is not None and around.id not in found.values():
            found[sample] = around.id
    return found


def _optical(
    element: Element, instrument: InstrumentModel, holding: Mapping[str, str]
) -> dict[str, Any]:
    """A part as an element of a light path, with what stands in it."""
    kind = path_kind(element.is_a)
    member = optics.ELEMENT_BY_KIND[kind].model_fields
    data = {
        name: value
        for name, value in element.model_dump(mode="json", exclude_none=True).items()
        if name in member and name not in ("kind", "holds", "slots")
    }
    if "nominal" in data and kind not in optics.NOMINAL_BY_KIND:
        del data["nominal"]
    if element.id in holding:
        sample = instrument.by_id[holding[element.id]]
        data["holds"] = _optical(sample, instrument, {})
    slots = getattr(element, "slots", None)
    if slots is not None:
        data["slots"] = [
            {
                "name": slot.name,
                "holds": slot.holds
                and _optical(instrument.by_id[slot.holds], instrument, {}),
            }
            for slot in slots
        ]
    return {**data, "kind": kind}
