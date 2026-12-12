"""Storage: where things are kept, and where each entity is.

A storage (a room, a freezer, a rack, a box) is its own model, never an entity: it is never
measured, never takes part in a protocol, and is never what the knowledge graph is about.
Storages make a tree (`parent`); one with a layout has slots, labelled in its own labelling
(`C4`), and a storage in a parent with a layout sits in one of its slots (a box in rack
position 3). A storage type is a template whose layout and conditions are copied.

A placement is an entity in a storage, from when it was placed until it was removed or moved;
closed placements are its history. The database holds one current placement per entity, one
current entity per slot and one storage per slot; that a slot holds a box *or* a lot, never both,
is checked here under row locks. Locks are taken entities first, then storages, each in pk order,
so no two writers wait on each other in a circle.
"""

import dataclasses
import re
from collections.abc import Iterable, Sequence

from django.db import connection
from django.db.models import (
    Count,
    Exists,
    Expression,
    F,
    OuterRef,
    Q,
    QuerySet,
    Subquery,
    Value,
)
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce
from django.utils import timezone
from kante.types import Info

from core.scoping import get_for_org
from entity import blinding, enums, models

#: The biggest layout: enough for a 1536-well plate in a 10-level rack, small enough to list.
MAX_SIDE = 1000
MAX_LEVELS = 100
MAX_SLOTS = 100_000
#: Deeper than this is a cycle, not a building.
MAX_DEPTH = 64

ALPHANUMERIC = "ALPHANUMERIC"
NUMERIC = "NUMERIC"
COORDINATES = "COORDINATES"


@dataclasses.dataclass(frozen=True)
class Layout:
    rows: int
    columns: int
    levels: int | None
    labelling: str

    @property
    def capacity(self) -> int:
        return self.rows * self.columns * (self.levels or 1)


@dataclasses.dataclass(frozen=True)
class SlotSpec:
    """A slot as asked for: by zero-based indices, or by its label."""

    row: int | None = None
    column: int | None = None
    level: int | None = None
    label: str | None = None


#: A slot as stored: `(row, column, level)`, zero-based; `level` is None without levels.
Slot = tuple[int, int, int | None]


@dataclasses.dataclass(frozen=True)
class Conditions:
    temperature: float | None
    note: str | None


# --- layouts and labels --------------------------------------------------------------------


def layout_of(row: models.Storage | models.StorageType) -> Layout | None:
    if row.rows is None or row.columns is None or row.labelling is None:
        return None
    return Layout(row.rows, row.columns, row.levels, str(row.labelling))


def check_layout(layout: Layout) -> Layout:
    if not (0 < layout.rows <= MAX_SIDE and 0 < layout.columns <= MAX_SIDE):
        raise ValueError(f"Rows and columns run from 1 to {MAX_SIDE}")
    if layout.levels is not None and not 0 < layout.levels <= MAX_LEVELS:
        raise ValueError(f"Levels run from 1 to {MAX_LEVELS}")
    if layout.capacity > MAX_SLOTS:
        raise ValueError(f"A layout holds at most {MAX_SLOTS} slots")
    if layout.labelling == ALPHANUMERIC and (layout.levels or 1) > 1:
        raise ValueError(
            "An ALPHANUMERIC label (C4) has no room for a level; use NUMERIC or COORDINATES with levels"
        )
    return layout


def row_letters(row: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA: as a spreadsheet's columns."""
    letters = ""
    row += 1
    while row:
        row, rest = divmod(row - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return letters


def _letters_row(letters: str) -> int:
    row = 0
    for ch in letters:
        row = row * 26 + (ord(ch) - ord("A") + 1)
    return row - 1


def slot_label(layout: Layout, slot: Slot) -> str:
    row, column, level = slot
    if layout.labelling == ALPHANUMERIC:
        return f"{row_letters(row)}{column + 1}"
    if layout.labelling == NUMERIC:
        return str(((level or 0) * layout.rows + row) * layout.columns + column + 1)
    if layout.levels is not None:
        return f"{column + 1},{row + 1},{(level or 0) + 1}"
    return f"{column + 1},{row + 1}"


def _parse(layout: Layout, label: str) -> Slot:
    text = re.sub(r"\s+", "", label).upper()
    if layout.labelling == ALPHANUMERIC:
        found = re.fullmatch(r"([A-Z]+)(\d+)", text)
        if not found:
            raise ValueError(f"`{label}` is not a slot like C4")
        return (_letters_row(found[1]), int(found[2]) - 1, None)
    if layout.labelling == NUMERIC:
        if not text.isdigit() or int(text) < 1:
            raise ValueError(f"`{label}` is not a slot number")
        index = int(text) - 1
        per_level = layout.rows * layout.columns
        level, rest = divmod(index, per_level)
        row, column = divmod(rest, layout.columns)
        return (row, column, level if layout.levels is not None else (level or None))
    parts = text.split(",")
    if not all(p.isdigit() for p in parts) or len(parts) not in (2, 3):
        raise ValueError(f"`{label}` is not a slot like 3,4 or 3,4,1")
    numbers = [int(p) - 1 for p in parts]
    return (numbers[1], numbers[0], numbers[2] if len(numbers) == 3 else None)


def _range(layout: Layout) -> str:
    first = slot_label(layout, (0, 0, 0 if layout.levels is not None else None))
    last = slot_label(
        layout,
        (
            layout.rows - 1,
            layout.columns - 1,
            layout.levels - 1 if layout.levels is not None else None,
        ),
    )
    return f"{first} to {last}"


def _fits(layout: Layout, slot: Slot) -> bool:
    row, column, level = slot
    if not (0 <= row < layout.rows and 0 <= column < layout.columns):
        return False
    if layout.levels is None:
        return level is None
    return level is not None and 0 <= level < layout.levels


def resolve_slot(storage: models.Storage, asked: SlotSpec | None) -> Slot | None:
    """The slot asked for in a storage, checked against its layout; None in one without a layout."""
    layout = layout_of(storage)
    given = asked is not None and (
        asked.label is not None or asked.row is not None or asked.column is not None
    )
    if layout is None:
        if given:
            raise ValueError(f"{storage.name} has no slots; place it without one")
        return None
    if not given or asked is None:
        raise ValueError(f"{storage.name} has slots: say which ({_range(layout)})")
    if asked.label is not None:
        if asked.row is not None or asked.column is not None or asked.level is not None:
            raise ValueError("Give a slot by its label or by its indices, not both")
        slot = _parse(layout, asked.label)
    else:
        if asked.row is None or asked.column is None:
            raise ValueError("A slot needs its row and its column")
        level = asked.level
        if layout.levels is not None and level is None:
            raise ValueError(f"{storage.name} has levels: say which")
        slot = (asked.row, asked.column, level)
    if not _fits(layout, slot):
        if asked.label is not None:
            raise ValueError(
                f"{storage.name} has no slot {asked.label}; its slots run {_range(layout)}"
            )
        if layout.levels is None and slot[2] is not None:
            raise ValueError(f"{storage.name} has no levels")
        if not 0 <= slot[0] < layout.rows:
            raise ValueError(
                f"{storage.name} has no row {slot[0]}; it has {layout.rows}"
            )
        if not 0 <= slot[1] < layout.columns:
            raise ValueError(
                f"{storage.name} has no column {slot[1]}; it has {layout.columns}"
            )
        raise ValueError(
            f"{storage.name} has no level {slot[2]}; it has {layout.levels}"
        )
    return slot


def label_in(storage: models.Storage, slot: Slot | None) -> str | None:
    layout = layout_of(storage)
    if slot is None or layout is None:
        return None
    return slot_label(layout, slot)


def placement_slot(placement: models.Placement) -> Slot | None:
    if placement.slot_row is None or placement.slot_column is None:
        return None
    return (placement.slot_row, placement.slot_column, placement.slot_level)


def parent_slot(storage: models.Storage) -> Slot | None:
    if storage.parent_row is None or storage.parent_column is None:
        return None
    return (storage.parent_row, storage.parent_column, storage.parent_level)


def _slot_q(prefix: str, slot: Slot) -> Q:
    row, column, level = slot
    return Q(
        **{
            f"{prefix}_row": row,
            f"{prefix}_column": column,
            f"{prefix}_level" if level is not None else f"{prefix}_level__isnull": (
                level if level is not None else True
            ),
        }
    )


# --- the tree ------------------------------------------------------------------------------


def subtree_ids(roots: Iterable[int]) -> list[int]:
    """The storages under these, these included: one recursive query."""
    roots = list(roots)
    if not roots:
        return []
    table = models.Storage._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH RECURSIVE tree(id, depth) AS (
                SELECT id, 0 FROM {table} WHERE id = ANY(%s)
                UNION
                SELECT s.id, tree.depth + 1 FROM {table} s
                JOIN tree ON s.parent_id = tree.id
                WHERE tree.depth < %s
            )
            SELECT DISTINCT id FROM tree
            """,
            [roots, MAX_DEPTH],
        )
        return [row[0] for row in cursor.fetchall()]


def subtree(root: int) -> RawSQL:
    """The storages under one, itself included, as a subquery the outer statement plans: never a list."""
    table = models.Storage._meta.db_table
    return RawSQL(
        f"""
        WITH RECURSIVE tree(id, depth) AS (
            SELECT id, 0 FROM {table} WHERE id = %s
            UNION
            SELECT s.id, tree.depth + 1 FROM {table} s
            JOIN tree ON s.parent_id = tree.id
            WHERE tree.depth < %s
        )
        SELECT id FROM tree
        """,
        (root, MAX_DEPTH),
    )


def ancestor_ids(storage_id: int) -> list[int]:
    """The chain from the root down to this storage, itself last: one recursive query."""
    table = models.Storage._meta.db_table
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            WITH RECURSIVE chain(id, parent_id, depth) AS (
                SELECT id, parent_id, 0 FROM {table} WHERE id = %s
                UNION ALL
                SELECT s.id, s.parent_id, chain.depth + 1 FROM {table} s
                JOIN chain ON s.id = chain.parent_id
                WHERE chain.depth < %s
            )
            SELECT id FROM chain ORDER BY depth DESC
            """,
            [storage_id, MAX_DEPTH],
        )
        return [row[0] for row in cursor.fetchall()]


def path(storage: models.Storage) -> list[models.Storage]:
    ids = ancestor_ids(storage.pk)
    rows = models.Storage.objects.in_bulk(ids)
    return [rows[i] for i in ids if i in rows]


# --- what a storage holds ------------------------------------------------------------------


def current(queryset: QuerySet | None = None) -> QuerySet:
    queryset = models.Placement.objects.all() if queryset is None else queryset
    return queryset.filter(removed_at__isnull=True)


def contents(storage: models.Storage, *, deep: bool = False) -> QuerySet:
    if not deep:
        return current().filter(storage=storage)
    return current().filter(storage_id__in=subtree(storage.pk))


def occupied(storage: models.Storage) -> int:
    """What it holds directly: its current placements and the storages in it."""
    return (
        current().filter(storage=storage).count()
        + models.Storage.objects.filter(parent=storage).count()
    )


def occupied_expression() -> Expression:
    """What a storage row holds directly, as one SQL expression: its current placements and the storages in it."""
    placed = (
        models.Placement.objects.filter(storage=OuterRef("pk"), removed_at__isnull=True)
        .order_by()
        .values("storage")
        .annotate(n=Count("pk"))
        .values("n")
    )
    children = (
        models.Storage.objects.filter(parent=OuterRef("pk"))
        .order_by()
        .values("parent")
        .annotate(n=Count("pk"))
        .values("n")
    )
    return Coalesce(Subquery(placed), Value(0)) + Coalesce(Subquery(children), Value(0))


def with_occupancy(queryset: QuerySet) -> QuerySet:
    """Storages annotated with `_occupied` and `_capacity` (null without a layout)."""
    return queryset.annotate(
        _occupied=occupied_expression(),
        _capacity=F("rows") * F("columns") * Coalesce(F("levels"), Value(1)),
    )


def has_space_q(prefix: str, value: bool) -> Q:
    """Storages that can take one more thing: a free slot, or no layout to fill."""
    free = with_occupancy(models.Storage.objects.all()).filter(
        Q(rows__isnull=True) | Q(_capacity__gt=F("_occupied"))
    )
    q = Q(**{f"{prefix}pk__in": free.values("pk")})
    return q if value else ~q


@dataclasses.dataclass(frozen=True)
class SlotState:
    slot: Slot
    label: str
    placement: models.Placement | None
    storage: models.Storage | None


def slots(storage: models.Storage) -> list[SlotState]:
    """Every slot of its layout, row by row, with what is in it: three queries."""
    layout = layout_of(storage)
    if layout is None:
        return []
    placed = {
        placement_slot(p): p
        for p in current().filter(storage=storage).select_related("entity", "storage")
    }
    boxes = {parent_slot(s): s for s in models.Storage.objects.filter(parent=storage)}
    out = []
    for level in range(layout.levels) if layout.levels is not None else [None]:
        for row in range(layout.rows):
            for column in range(layout.columns):
                slot = (row, column, level)
                out.append(
                    SlotState(
                        slot=slot,
                        label=slot_label(layout, slot),
                        placement=placed.get(slot),
                        storage=boxes.get(slot),
                    )
                )
    return out


# --- locks and refusals --------------------------------------------------------------------


def _lock_storages(ids: Iterable[int]) -> dict[int, models.Storage]:
    wanted = sorted(set(ids))
    rows = models.Storage.objects.select_for_update().filter(pk__in=wanted)
    found = {s.pk: s for s in rows.order_by("pk")}
    if len(found) != len(wanted):
        raise ValueError("A storage it needs was deleted meanwhile")
    return found


def _lock_entities(ids: Iterable[int]) -> dict[int, models.Entity]:
    wanted = sorted(set(ids))
    rows = models.Entity.objects.select_for_update().filter(pk__in=wanted)
    found = {e.pk: e for e in rows.order_by("pk")}
    if len(found) != len(wanted):
        raise ValueError("An entity it needs was deleted meanwhile")
    return found


def _name(info: Info, entity: models.Entity) -> str:
    """Its name, or its code for a user blind to it: a refusal must not unblind."""
    return blinding.view_of(info).codes.get(entity.pk) or entity.name


def _held_by(
    info: Info,
    storage: models.Storage,
    slot: Slot,
    *,
    except_entity: int | None = None,
    except_storage: int | None = None,
) -> str | None:
    """What holds this slot, as a refusal names it; None when it is free."""
    placed = (
        current()
        .filter(storage=storage)
        .filter(_slot_q("slot", slot))
        .exclude(entity_id=except_entity)
        .select_related("entity")
        .first()
    )
    label = label_in(storage, slot)
    if placed is not None:
        return f"{label} in {storage.name} holds {_name(info, placed.entity)}"
    box = (
        models.Storage.objects.filter(parent=storage)
        .filter(_slot_q("parent", slot))
        .exclude(pk=except_storage)
        .first()
    )
    if box is not None:
        return f"{label} in {storage.name} holds {box.name}"
    return None


def _user(info: Info) -> object:
    return info.context.request.user


# --- conditions ----------------------------------------------------------------------------


def _conditions(given: Conditions | None) -> dict:
    if given is None:
        return {"temperature": None, "conditions_note": None}
    return {
        "temperature": given.temperature,
        "conditions_note": (given.note or "").strip() or None,
    }


def _layout_fields(layout: Layout | None) -> dict:
    if layout is None:
        return {"rows": None, "columns": None, "levels": None, "labelling": None}
    check_layout(layout)
    return {
        "rows": layout.rows,
        "columns": layout.columns,
        "levels": layout.levels,
        "labelling": layout.labelling,
    }


def _named(name: str, what: str) -> str:
    name = (name or "").strip()
    if not name:
        raise ValueError(f"A {what} needs a name")
    return name


# --- storage types -------------------------------------------------------------------------


def create_type(
    info: Info,
    *,
    name: str,
    description: str | None,
    layout: Layout | None,
    conditions: Conditions | None,
) -> models.StorageType:
    organization = info.context.request.organization
    name = _named(name, "storage type")
    if models.StorageType.objects.filter(
        organization=organization, name__iexact=name
    ).exists():
        raise ValueError(f"There is a storage type `{name}`; use that one")
    return models.StorageType.objects.create(
        organization=organization,
        name=name,
        description=(description or "").strip() or None,
        **_layout_fields(layout),
        **_conditions(conditions),
    )


_UNSET = object()


def update_type(
    type_: models.StorageType,
    *,
    name: str | None = None,
    description: str | None = None,
    layout: "Layout | None | object" = _UNSET,
    conditions: "Conditions | None | object" = _UNSET,
) -> models.StorageType:
    """Storages made from it keep what they copied."""
    if name is not None:
        name = _named(name, "storage type")
        clash = models.StorageType.objects.filter(
            organization=type_.organization, name__iexact=name
        ).exclude(pk=type_.pk)
        if clash.exists():
            raise ValueError(f"There is another storage type `{name}`")
        type_.name = name
    if description is not None:
        type_.description = description.strip() or None
    if layout is not _UNSET:
        for key, value in _layout_fields(
            layout if isinstance(layout, Layout) else None
        ).items():
            setattr(type_, key, value)
    if conditions is not _UNSET:
        given = conditions if isinstance(conditions, Conditions) else None
        for key, value in _conditions(given).items():
            setattr(type_, key, value)
    type_.save()
    return type_


# --- storages ------------------------------------------------------------------------------


def create_storage(
    info: Info,
    *,
    name: str,
    description: str | None = None,
    parent_id: str | None = None,
    slot: SlotSpec | None = None,
    type_id: str | None = None,
    layout: "Layout | None | object" = _UNSET,
    conditions: "Conditions | None | object" = _UNSET,
) -> models.Storage:
    """A new storage; from a type, its layout and conditions copied unless given."""
    type_ = get_for_org(models.StorageType, info, pk=type_id) if type_id else None
    fields: dict = {}
    if type_ is not None:
        fields |= _layout_fields(layout_of(type_))
        fields |= {
            "temperature": type_.temperature,
            "conditions_note": type_.conditions_note,
        }
    if layout is not _UNSET:
        fields |= _layout_fields(layout if isinstance(layout, Layout) else None)
    if conditions is not _UNSET:
        fields |= _conditions(
            conditions if isinstance(conditions, Conditions) else None
        )
    storage = models.Storage(
        organization=info.context.request.organization,
        name=_named(name, "storage"),
        description=(description or "").strip() or None,
        type=type_,
        **fields,
    )
    if parent_id:
        parent = get_for_org(models.Storage, info, pk=parent_id)
        parent = _lock_storages([parent.pk])[parent.pk]
        where = resolve_slot(parent, slot)
        if where is not None:
            held = _held_by(info, parent, where)
            if held:
                raise ValueError(held)
            storage.parent_row, storage.parent_column, storage.parent_level = where
        storage.parent = parent
    elif slot is not None:
        raise ValueError("A slot is in a parent: name the parent too")
    storage.save()
    return storage


def update_storage(
    info: Info,
    storage: models.Storage,
    *,
    name: str | None = None,
    description: str | None = None,
    layout: "Layout | None | object" = _UNSET,
    conditions: "Conditions | None | object" = _UNSET,
) -> models.Storage:
    storage = _lock_storages([storage.pk])[storage.pk]
    if name is not None:
        storage.name = _named(name, "storage")
    if description is not None:
        storage.description = description.strip() or None
    if layout is not _UNSET:
        new = layout if isinstance(layout, Layout) else None
        fields = _layout_fields(new)
        _check_relayout(info, storage, new)
        for key, value in fields.items():
            setattr(storage, key, value)
    if conditions is not _UNSET:
        given = conditions if isinstance(conditions, Conditions) else None
        for key, value in _conditions(given).items():
            setattr(storage, key, value)
    storage.save()
    return storage


def _check_relayout(info: Info, storage: models.Storage, new: Layout | None) -> None:
    """What sits in a slot keeps fitting; a slot's label follows the new labelling."""
    old = layout_of(storage)
    if old is None:
        if new is not None and (
            current().filter(storage=storage).exists()
            or models.Storage.objects.filter(parent=storage).exists()
        ):
            raise ValueError(
                f"{storage.name} holds things without slots; take them out before giving it a layout"
            )
        return
    for placement in current().filter(storage=storage).select_related("entity"):
        slot = placement_slot(placement)
        if new is None or slot is None or not _fits(new, slot):
            raise ValueError(
                f"{_name(info, placement.entity)} sits in {slot_label(old, slot) if slot else '?'} of {storage.name}, which the new layout has not; move it first"
            )
    for child in models.Storage.objects.filter(parent=storage):
        slot = parent_slot(child)
        if new is None or slot is None or not _fits(new, slot):
            raise ValueError(
                f"{child.name} sits in {slot_label(old, slot) if slot else '?'} of {storage.name}, which the new layout has not; move it first"
            )


def delete_storage(info: Info, storage: models.Storage) -> None:
    """Refused while it holds anything; the history of what it held goes with it."""
    storage = _lock_storages([storage.pk])[storage.pk]
    held = current().filter(storage=storage).count()
    inside = models.Storage.objects.filter(parent=storage).count()
    if held or inside:
        what = []
        if held:
            what.append(f"{held} thing{'s' if held != 1 else ''}")
        if inside:
            what.append(f"{inside} storage{'s' if inside != 1 else ''}")
        raise ValueError(
            f"{storage.name} still holds {' and '.join(what)}; move or remove them first"
        )
    storage.delete()


def move_storage(
    info: Info,
    storage: models.Storage,
    *,
    parent_id: str | None,
    slot: SlotSpec | None,
) -> models.Storage:
    """Into another parent (a box to another rack), or to the top of the tree with none."""
    parent = get_for_org(models.Storage, info, pk=parent_id) if parent_id else None
    locked = _lock_storages([storage.pk] + ([parent.pk] if parent else []))
    storage = locked[storage.pk]
    if parent is None:
        if slot is not None:
            raise ValueError("A slot is in a parent: name the parent too")
        storage.parent = None
        storage.parent_row = storage.parent_column = storage.parent_level = None
        storage.save()
        return storage
    parent = locked[parent.pk]
    # After the locks: two moves into each other cannot both pass.
    if parent.pk in subtree_ids([storage.pk]):
        raise ValueError(f"{parent.name} is inside {storage.name}; it cannot hold it")
    where = resolve_slot(parent, slot)
    if where is not None:
        held = _held_by(info, parent, where, except_storage=storage.pk)
        if held:
            raise ValueError(held)
    storage.parent = parent
    storage.parent_row, storage.parent_column, storage.parent_level = (
        where if where is not None else (None, None, None)
    )
    storage.save()
    return storage


# --- placements ----------------------------------------------------------------------------


def _moving_event(info: Info, event_id: str | None) -> models.Event | None:
    """The event a move was part of: something done or that happened; a measurement only observes."""
    if not event_id:
        return None
    event = get_for_org(models.Event, info, pk=event_id)
    if event.category == enums.EventCategoryChoices.MEASUREMENT.value:
        raise ValueError(f"Measurement {event.pk} only observes: it moves nothing")
    return event


def _close(
    info: Info,
    placement: models.Placement,
    *,
    note: str | None = None,
    event: models.Event | None = None,
) -> models.Placement:
    placement.removed_at = timezone.now()
    placement.removed_by = _user(info)  # pyright: ignore[reportAttributeAccessIssue]
    placement.removal_note = (note or "").strip() or None
    placement.removal_event = event
    placement.save()
    return placement


def _open(
    info: Info,
    entity: models.Entity,
    storage: models.Storage,
    slot: Slot | None,
    *,
    note: str | None,
    event: models.Event | None,
) -> models.Placement:
    row, column, level = slot if slot is not None else (None, None, None)
    return models.Placement.objects.create(
        organization=entity.organization,
        entity=entity,
        storage=storage,
        slot_row=row,
        slot_column=column,
        slot_level=level,
        note=(note or "").strip() or None,
        event=event,
    )


def current_placement(entity: models.Entity) -> models.Placement | None:
    return current().filter(entity=entity).select_related("storage").first()


def place(
    info: Info,
    *,
    entity_id: str,
    storage_id: str,
    slot: SlotSpec | None,
    note: str | None = None,
    event_id: str | None = None,
) -> models.Placement:
    """Put it there, closing where it was: a move is one call. Where it already is, nothing changes."""
    entity = get_for_org(models.Entity, info, pk=entity_id)
    storage = get_for_org(models.Storage, info, pk=storage_id)
    event = _moving_event(info, event_id)
    entity = _lock_entities([entity.pk])[entity.pk]
    storage = _lock_storages([storage.pk])[storage.pk]
    where = resolve_slot(storage, slot)
    was = current_placement(entity)
    here = was is not None and was.storage_id == storage.pk  # pyright: ignore[reportAttributeAccessIssue]
    if was is not None and here and placement_slot(was) == where:
        return was
    if where is not None:
        held = _held_by(info, storage, where, except_entity=entity.pk)
        if held:
            raise ValueError(held)
    if was is not None:
        _close(info, was, event=event)
    return _open(info, entity, storage, where, note=note, event=event)


def remove(
    info: Info,
    *,
    entity_id: str,
    note: str | None = None,
    event_id: str | None = None,
) -> models.Placement:
    """Close its placement: used up, thrown away, sent off."""
    entity = get_for_org(models.Entity, info, pk=entity_id)
    event = _moving_event(info, event_id)
    entity = _lock_entities([entity.pk])[entity.pk]
    was = current_placement(entity)
    if was is None:
        raise ValueError(f"{_name(info, entity)} is not stored anywhere")
    return _close(info, was, note=note, event=event)


def swap(
    info: Info, *, a_id: str, b_id: str, note: str | None = None
) -> Sequence[models.Placement]:
    """Two stored entities trade places in one transaction, which two moves cannot while each slot is taken."""
    a = get_for_org(models.Entity, info, pk=a_id)
    b = get_for_org(models.Entity, info, pk=b_id)
    if a.pk == b.pk:
        raise ValueError("Swap two different things")
    entities = _lock_entities([a.pk, b.pk])
    a, b = entities[a.pk], entities[b.pk]
    was_a, was_b = current_placement(a), current_placement(b)
    for entity, was in ((a, was_a), (b, was_b)):
        if was is None:
            raise ValueError(f"{_name(info, entity)} is not stored anywhere")
    assert was_a is not None and was_b is not None
    storages = _lock_storages([was_a.storage_id, was_b.storage_id])  # pyright: ignore[reportAttributeAccessIssue]
    # Read again under the storage locks: what holds a slot only changes under them.
    was_a, was_b = current_placement(a), current_placement(b)
    if was_a is None or was_b is None:
        raise ValueError("One of them was moved meanwhile; try again")
    slot_a, slot_b = placement_slot(was_a), placement_slot(was_b)
    storage_a = storages[was_a.storage_id]  # pyright: ignore[reportAttributeAccessIssue]
    storage_b = storages[was_b.storage_id]  # pyright: ignore[reportAttributeAccessIssue]
    _close(info, was_a)
    _close(info, was_b)
    return [
        _open(info, a, storage_b, slot_b, note=note, event=None),
        _open(info, b, storage_a, slot_a, note=note, event=None),
    ]


def stored_q(prefix: str, value: bool) -> Q:
    q = Q(
        **{
            f"{prefix}pk__in": models.Placement.objects.filter(
                removed_at__isnull=True
            ).values("entity_id")
        }
    )
    return q if value else ~q


def stored_in_q(
    prefix: str, storage: models.Storage, deep: bool, inherited: bool = False
) -> Q:
    """Entities in this storage (and, ``deep``, below it) now; ``inherited``, by the nearest placed of each and what it is part of."""
    where = Q(storage_id__in=subtree(storage.pk)) if deep else Q(storage_id=storage.pk)
    here = models.Placement.objects.filter(where, removed_at__isnull=True)
    if not inherited:
        return Q(**{f"{prefix}pk__in": here.values("entity_id")})
    placed = models.Placement.objects.filter(removed_at__isnull=True)
    # A nearer placed ancestor (or itself) wins: the slide in the basement, not the mouse it came from.
    nearer = models.EntityAncestry.objects.filter(
        descendant_id=OuterRef("descendant_id"),
        depth__lt=OuterRef("depth"),
        ancestor_id__in=placed.values("entity_id"),
    )
    located = models.EntityAncestry.objects.filter(
        ancestor_id__in=here.values("entity_id")
    ).exclude(Exists(nearer))
    return Q(**{f"{prefix}pk__in": located.values("descendant_id")})
