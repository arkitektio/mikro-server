"""Mutations of storage: storage types, storages, and where entities are (`entity.storage`)."""

from typing import cast

import strawberry
from django.db import transaction
from kante.types import Info

from core.mutations._generic import assert_app_may_delete
from core.scoping import get_for_org
from entity import enums, models, storage, types


@strawberry.input(
    description="A slot: by its `label` as the storage writes it (C4), or by zero-based `row` and `column` (and `level` with levels)"
)
class SlotInput:
    label: str | None = None
    row: int | None = None
    column: int | None = None
    level: int | None = None

    def spec(self) -> storage.SlotSpec:
        return storage.SlotSpec(
            row=self.row, column=self.column, level=self.level, label=self.label
        )


def _slot(given: SlotInput | None) -> storage.SlotSpec | None:
    return given.spec() if given is not None else None


@strawberry.input(description="The slots of a storage: rows × columns (× levels)")
class StorageLayoutInput:
    rows: int
    columns: int
    levels: int | None = strawberry.field(
        default=None, description="For a stack: z; omitted, one level"
    )
    labelling: enums.SlotLabelling = strawberry.field(
        default=enums.SlotLabelling.ALPHANUMERIC,
        description="How its slots are written; ALPHANUMERIC (C4) unless said",
    )

    def layout(self) -> storage.Layout:
        return storage.check_layout(
            storage.Layout(self.rows, self.columns, self.levels, self.labelling.value)
        )


@strawberry.input(description="How something is kept")
class StorageConditionsInput:
    temperature: float | None = strawberry.field(default=None, description="In °C")
    note: str | None = strawberry.field(
        default=None, description="`keep dark`, `upright`"
    )

    def conditions(self) -> storage.Conditions:
        return storage.Conditions(temperature=self.temperature, note=self.note)


def _layout(given: StorageLayoutInput | None) -> storage.Layout | None:
    return given.layout() if given is not None else None


def _conditions(given: StorageConditionsInput | None) -> storage.Conditions | None:
    return given.conditions() if given is not None else None


# --- storage types ---------------------------------------------------------------------------


@strawberry.input(description="A template for storage: `9×9 cryobox`, `5-shelf rack`")
class CreateStorageTypeInput:
    name: str
    description: str | None = None
    layout: StorageLayoutInput | None = strawberry.field(
        default=None, description="Its slots; omitted, a place without (a shelf)"
    )
    conditions: StorageConditionsInput | None = None


def create_storage_type(info: Info, input: CreateStorageTypeInput) -> types.StorageType:
    made = storage.create_type(
        info,
        name=input.name,
        description=input.description,
        layout=_layout(input.layout),
        conditions=_conditions(input.conditions),
    )
    return cast(types.StorageType, made)


@strawberry.input(
    description="Change a storage type; the storages made from it keep what they copied. A field left out stays, a `layout` or `conditions` given as null is taken away"
)
class UpdateStorageTypeInput:
    id: strawberry.ID
    name: str | None = None
    description: str | None = None
    layout: StorageLayoutInput | None = strawberry.UNSET
    conditions: StorageConditionsInput | None = strawberry.UNSET


def update_storage_type(info: Info, input: UpdateStorageTypeInput) -> types.StorageType:
    type_ = get_for_org(models.StorageType, info, pk=input.id)
    kwargs: dict = {}
    if input.layout is not strawberry.UNSET:
        kwargs["layout"] = _layout(input.layout)
    if input.conditions is not strawberry.UNSET:
        kwargs["conditions"] = _conditions(input.conditions)
    with transaction.atomic():
        storage.update_type(
            type_, name=input.name, description=input.description, **kwargs
        )
    return cast(types.StorageType, type_)


@strawberry.input(
    description="Delete a storage type; the storages made from it keep their layout"
)
class DeleteStorageTypeInput:
    id: strawberry.ID


def delete_storage_type(info: Info, input: DeleteStorageTypeInput) -> strawberry.ID:
    type_ = get_for_org(models.StorageType, info, pk=input.id)
    assert_app_may_delete(info, type_)
    type_.delete()
    return input.id


# --- storages --------------------------------------------------------------------------------


@strawberry.input(
    description="A new storage: a freezer, a rack, a box. From a `type`, its layout and conditions are copied unless given"
)
class CreateStorageInput:
    name: str
    description: str | None = None
    parent: strawberry.ID | None = strawberry.field(
        default=None, description="The storage it is in; omitted, a top of the tree"
    )
    parent_slot: SlotInput | None = strawberry.field(
        default=None,
        description="Where in its parent, which needs one when it has a layout",
    )
    type: strawberry.ID | None = None
    layout: StorageLayoutInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="Its slots; null, none (even when its type has some); omitted, its type's",
    )
    conditions: StorageConditionsInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="How what is in it is kept; omitted, its type's",
    )


def create_storage(info: Info, input: CreateStorageInput) -> types.Storage:
    kwargs: dict = {}
    if input.layout is not strawberry.UNSET:
        kwargs["layout"] = _layout(input.layout)
    if input.conditions is not strawberry.UNSET:
        kwargs["conditions"] = _conditions(input.conditions)
    with transaction.atomic():
        made = storage.create_storage(
            info,
            name=input.name,
            description=input.description,
            parent_id=input.parent,
            slot=_slot(input.parent_slot),
            type_id=input.type,
            **kwargs,
        )
    return cast(types.Storage, made)


@strawberry.input(
    description="Rename a storage, or change its layout or conditions. A new layout must keep every slot something sits in; null takes the layout away when nothing sits in a slot"
)
class UpdateStorageInput:
    id: strawberry.ID
    name: str | None = None
    description: str | None = None
    layout: StorageLayoutInput | None = strawberry.UNSET
    conditions: StorageConditionsInput | None = strawberry.UNSET


def update_storage(info: Info, input: UpdateStorageInput) -> types.Storage:
    row = get_for_org(models.Storage, info, pk=input.id)
    kwargs: dict = {}
    if input.layout is not strawberry.UNSET:
        kwargs["layout"] = _layout(input.layout)
    if input.conditions is not strawberry.UNSET:
        kwargs["conditions"] = _conditions(input.conditions)
    with transaction.atomic():
        row = storage.update_storage(
            info, row, name=input.name, description=input.description, **kwargs
        )
    return cast(types.Storage, row)


@strawberry.input(
    description="Delete a storage; refused while it holds anything, storages included. The history of what it held goes with it"
)
class DeleteStorageInput:
    id: strawberry.ID


def delete_storage(info: Info, input: DeleteStorageInput) -> strawberry.ID:
    row = get_for_org(models.Storage, info, pk=input.id)
    assert_app_may_delete(info, row)
    with transaction.atomic():
        storage.delete_storage(info, row)
    return input.id


@strawberry.input(
    description="Move a storage into another (a box to another rack), at a slot when that one has a layout; no parent, to the top of the tree"
)
class MoveStorageInput:
    id: strawberry.ID
    parent: strawberry.ID | None = None
    slot: SlotInput | None = None


def move_storage(info: Info, input: MoveStorageInput) -> types.Storage:
    row = get_for_org(models.Storage, info, pk=input.id)
    with transaction.atomic():
        row = storage.move_storage(
            info, row, parent_id=input.parent, slot=_slot(input.slot)
        )
    return cast(types.Storage, row)


# --- placements ------------------------------------------------------------------------------


@strawberry.input(
    description="Put an entity in a storage, at a slot when it has a layout; where it was is closed: a move is one call"
)
class PlaceEntityInput:
    entity: strawberry.ID
    storage: strawberry.ID
    slot: SlotInput | None = None
    note: str | None = None
    event: strawberry.ID | None = strawberry.field(
        default=None,
        description="The protocol event the move was part of (thawed and aliquoted)",
    )


def place_entity(info: Info, input: PlaceEntityInput) -> types.Placement:
    with transaction.atomic():
        made = storage.place(
            info,
            entity_id=input.entity,
            storage_id=input.storage,
            slot=_slot(input.slot),
            note=input.note,
            event_id=input.event,
        )
    return cast(types.Placement, made)


@strawberry.input(
    description="Take an entity out of storage: used up, thrown away, sent off"
)
class RemoveFromStorageInput:
    entity: strawberry.ID
    note: str | None = None
    event: strawberry.ID | None = strawberry.field(
        default=None, description="The protocol event that took it out, if any"
    )


def remove_from_storage(info: Info, input: RemoveFromStorageInput) -> types.Placement:
    with transaction.atomic():
        closed = storage.remove(
            info, entity_id=input.entity, note=input.note, event_id=input.event
        )
    return cast(types.Placement, closed)


@strawberry.input(description="Two stored entities trade places, in one transaction")
class SwapPlacementsInput:
    a: strawberry.ID
    b: strawberry.ID
    note: str | None = None


def swap_placements(info: Info, input: SwapPlacementsInput) -> list[types.Placement]:
    with transaction.atomic():
        made = storage.swap(info, a_id=input.a, b_id=input.b, note=input.note)
    return cast(list[types.Placement], list(made))
