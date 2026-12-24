"""Pydantic models of a device and its named settings."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from enum import Enum
from typing import Annotated, Any, Self

import strawberry
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
    model_validator,
)

from kanne_server import quantities, scalars


@strawberry.enum(
    description="What makes a detector report. INTEGRATING: It adds up what arrived, and is read out. COUNTING: It counts photons or electrons one by one. CHANGES: Each pixel reports by itself, when what it sees gets brighter or darker: an event camera"
)
class DetectorMode(str, Enum):
    INTEGRATING = "INTEGRATING"
    COUNTING = "COUNTING"
    CHANGES = "CHANGES"


@strawberry.enum(
    description="How a detector turns what hits it into a signal. DIRECT_ELECTRON: Electrons hit the chip itself. SCINTILLATOR_CAMERA: A screen makes light of them, which a camera sees. SCINTILLATOR: The same, read as one. SEMICONDUCTOR: What hits it frees charges in it. FILM: It blackens. FLAT_PANEL: A large plate of pixels, for X-rays"
)
class DetectorType(str, Enum):
    DIRECT_ELECTRON = "DIRECT_ELECTRON"
    SCINTILLATOR_CAMERA = "SCINTILLATOR_CAMERA"
    SCINTILLATOR = "SCINTILLATOR"
    SEMICONDUCTOR = "SEMICONDUCTOR"
    FILM = "FILM"
    FLAT_PANEL = "FLAT_PANEL"


def only_mode(modes: Iterable[DetectorMode] | None) -> DetectorMode | None:
    """The mode of a detector that has no other; None when it has, or nobody said."""
    known = set(modes or ())
    return known.pop() if len(known) == 1 else None


def measuring(example: str) -> BeforeValidator:
    """Refuses a quantity that is no ``example``: 45 mT/m is a gradient strength, 45 mT is not."""
    dimension = scalars.generic_quantity_struct(example)["dimension"]

    def check(value: Any) -> Any:  # noqa: ANN401 -- whatever the quantity's own parser takes
        if value is not None:
            given = (
                value
                if isinstance(value, dict)
                else scalars.generic_quantity_struct(value)
            )
            if given["dimension"] != dimension:
                raise ValueError(
                    f"Expected a quantity like {example!r}, but {value!r} is {given['dimension']}."
                )
        return value

    return BeforeValidator(check)


class SettingModel(BaseModel):
    """One named device setting, with exactly one value slot filled."""

    name: str
    quantity: quantities.GenericQuantity | None = None
    number: float | None = None
    text: str | None = None
    flag: bool | None = None

    @model_validator(mode="after")
    def _one_value_slot(self) -> SettingModel:
        filled = [
            slot
            for slot in (self.quantity, self.number, self.text, self.flag)
            if slot is not None
        ]
        if len(filled) > 1:
            raise ValueError(
                f"Setting {self.name!r} fills more than one value slot; a setting holds exactly one value, so record two settings instead."
            )
        if not filled:
            raise ValueError(
                f"Setting {self.name!r} fills no value slot; a setting holds exactly one of quantity, number, text or flag, so a setting with nothing to say is not recorded -- leave it out."
            )
        return self


class DeviceStateModel(BaseModel):
    """One hardware device's recorded state: identity plus its settings."""

    label: str = Field(
        description="The device's identity in the setup, e.g. 'filter-wheel-1'"
    )
    kind: str | None = Field(
        None, description="A free-form device kind, e.g. 'laser', 'amplifier', 'coil'"
    )
    settings: list[SettingModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _says_something(self) -> DeviceStateModel:
        if not self.settings:
            raise ValueError(
                f"Device {self.label!r} records no settings; a device state asserts a device was involved and then says nothing about it, so leave it out instead."
            )
        return self


# ---- Instruments that are not a light path: a scanner, a rig ----


def canonical(value: object) -> object:
    """A quantity by its canonical magnitude alone, so spelling never changes a hash."""
    if isinstance(value, dict):
        if set(value) == {"canonical", "given", "unit"}:
            return value["canonical"]
        return {key: canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    return value


class ComponentModel(BaseModel):
    """One part of an instrument: a scanner, a coil, an amplifier, a headstage."""

    id: str
    kind: str
    label: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    serial_number: str | None = None
    settings: list[SettingModel] = Field(default_factory=list)  # nominal, e.g. '3 T'


class ConnectionModel(BaseModel):
    """A wire between two components: headstage to amplifier channel, amplifier to digitizer input."""

    id: str = ""
    source: str
    target: str
    source_port: str | None = None
    target_port: str | None = None

    @model_validator(mode="after")
    def _default_id(self) -> ConnectionModel:
        if not self.id:
            self.id = f"{self.source}:{self.source_port or ''}->{self.target}:{self.target_port or ''}"
        return self


class ComponentGroupModel(BaseModel):
    """Components of which at most one is engaged at a time: the receive coils, the headstages on one channel."""

    name: str
    components: list[str]


class DeviceGraphModel(BaseModel):
    """An instrument that is not a light path: its components, their wiring, and its groups."""

    components: list[ComponentModel] = Field(default_factory=list)
    connections: list[ConnectionModel] = Field(default_factory=list)
    groups: list[ComponentGroupModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _ids_resolve(self) -> DeviceGraphModel:
        ids = [component.id for component in self.components]
        if len(ids) != len(set(ids)):
            raise ValueError(
                f"Component ids repeat: {sorted({i for i in ids if ids.count(i) > 1})}; a state names components by id, so each must be unique."
            )
        known = set(ids)
        for connection in self.connections:
            for end in (connection.source, connection.target):
                if end not in known:
                    raise ValueError(
                        f"Connection {connection.id!r} names component {end!r}, which the instrument does not have."
                    )
        grouped: dict[str, str] = {}
        for group in self.groups:
            for member in group.components:
                if member not in known:
                    raise ValueError(
                        f"Group {group.name!r} names component {member!r}, which the instrument does not have."
                    )
                if member in grouped:
                    raise ValueError(
                        f"Component {member!r} is in groups {grouped[member]!r} and {group.name!r}; a component belongs to one group at most."
                    )
                grouped[member] = group.name
        return self

    def component(self, component_id: str) -> ComponentModel | None:
        """The component with this id, if the instrument has it."""
        return next((c for c in self.components if c.id == component_id), None)


def _in_base_units(value: object) -> object:
    """A generic quantity by its SI base magnitude, so '3 T' and '3000 mT' hash alike."""
    if isinstance(value, dict):
        if set(value) == {"magnitude", "unit", "dimension"}:
            if value["unit"] == scalars.ARBITRARY_UNIT:
                return value
            base = scalars.parse_generic_quantity(
                f"{value['magnitude']} {value['unit']}"
            ).to_base_units()
            return {"base": float(f"{base.magnitude:.12g}"), "unit": str(base.units)}
        return {key: _in_base_units(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_in_base_units(item) for item in value]
    return value


def device_instrument_ref(modality: str, graph: DeviceGraphModel) -> str:
    """The instrument's content address: `sha256:` of its modality and canonical JSON.

    Quantities count by base magnitude and parts by id. The modality is hashed, so an MR
    and a CT scanner with the same parts stay two.
    """
    data = _in_base_units(canonical(graph.model_dump(mode="json")))
    assert isinstance(data, dict)  # a model dumps to an object, and both keep its shape
    for component in data["components"]:
        # A typed part's own fields count only when set, so one added later moves no ref.
        for name in component.keys() - ComponentModel.model_fields.keys():
            if component[name] in (None, []):
                del component[name]
    data["components"].sort(key=lambda component: component["id"])
    data["connections"].sort(key=lambda connection: connection["id"])
    for group in data["groups"]:
        group["components"].sort()
    data["groups"].sort(key=lambda group: group["name"])
    data["modality"] = modality
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


class ComponentStateModel(BaseModel):
    """How one component of the instrument was set."""

    component: str
    engaged: bool | None = None  # in use: the coil received, the headstage recorded
    settings: list[SettingModel] = Field(default_factory=list)


class InstrumentStateModel(BaseModel):
    """A state that may name its instrument and say how its components were set."""

    instrument: (
        Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")] | None
    ) = None
    components: list[ComponentStateModel] = Field(default_factory=list)

    @model_validator(mode="after")
    def _components_name_an_instrument(self) -> InstrumentStateModel:
        if (
            self.components
            and self.instrument is None
            and getattr(self, "instrument_graph", None) is None
            and getattr(self, "hardware", None) is None
        ):
            raise ValueError(
                "`components` name parts of an instrument, so the state must name it: set `instrument` or `instrumentGraph`."
            )
        return self

    def against(self, graph: DeviceGraphModel) -> Self:
        """This state checked against its instrument."""
        for entry in self.components:
            if graph.component(entry.component) is None:
                raise ValueError(
                    f"The state sets component {entry.component!r}, which instrument {self.instrument} does not have."
                )
        engaged = {entry.component for entry in self.components if entry.engaged}
        for group in graph.groups:
            both = sorted(engaged.intersection(group.components))
            if len(both) > 1:
                raise ValueError(
                    f"{both} are all engaged, but group {group.name!r} engages one at a time."
                )
        return self


class InstrumentStateInputMixin(BaseModel):
    """A state as sent: it may carry its instrument inline instead of by ref."""

    instrument_graph: DeviceGraphModel | None = None

    @model_validator(mode="after")
    def _instrument_named_once(self) -> InstrumentStateInputMixin:
        if (
            getattr(self, "instrument", None) is not None
            and self.instrument_graph is not None
        ):
            raise ValueError(
                "Name the instrument once: `instrument` (its ref) or `instrumentGraph`, not both."
            )
        return self
