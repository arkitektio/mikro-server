"""Storage under concurrent writers, and its slot labels.

The races run on real threads, each with its own connection and transaction, as two replicas
would. A holder thread takes the row locks first; the racers are released only once Postgres
reports both waiting on a lock, so every run interleaves the same way, with no sleeps.
"""

import threading
import time
from collections.abc import Callable
from types import SimpleNamespace

import pytest
from django.db import connection, transaction
from kante.context import HttpContext

from entity import models, storage

pytestmark = [pytest.mark.django_db(transaction=True)]


# --- labels ------------------------------------------------------------------------------------


def test_rows_run_past_z_as_a_spreadsheet_does() -> None:
    assert [storage.row_letters(i) for i in (0, 25, 26, 27, 701, 702)] == [
        "A",
        "Z",
        "AA",
        "AB",
        "ZZ",
        "AAA",
    ]


@pytest.mark.parametrize(
    ("layout", "slot", "label"),
    [
        (storage.Layout(9, 9, None, "ALPHANUMERIC"), (2, 3, None), "C4"),
        (storage.Layout(32, 48, None, "ALPHANUMERIC"), (31, 47, None), "AF48"),
        (storage.Layout(9, 9, None, "NUMERIC"), (8, 8, None), "81"),
        (storage.Layout(3, 3, 2, "NUMERIC"), (0, 1, 1), "11"),
        (storage.Layout(3, 4, None, "COORDINATES"), (2, 3, None), "4,3"),
        (storage.Layout(3, 4, 5, "COORDINATES"), (2, 3, 4), "4,3,5"),
    ],
)
def test_a_label_reads_back_as_its_slot(
    layout: storage.Layout, slot: storage.Slot, label: str
) -> None:
    assert storage.slot_label(layout, slot) == label
    box = models.Storage(
        name="Box",
        rows=layout.rows,
        columns=layout.columns,
        levels=layout.levels,
        labelling=layout.labelling,
    )
    assert storage.resolve_slot(box, storage.SlotSpec(label=label)) == slot


def test_a_layout_is_bounded() -> None:
    with pytest.raises(ValueError, match="no room for a level"):
        storage.check_layout(storage.Layout(9, 9, 2, "ALPHANUMERIC"))
    with pytest.raises(ValueError, match="at most"):
        storage.check_layout(storage.Layout(1000, 1000, None, "NUMERIC"))
    box = models.Storage(name="Box", rows=9, columns=9, labelling="NUMERIC")
    with pytest.raises(ValueError, match="no slot 82"):
        storage.resolve_slot(box, storage.SlotSpec(label="82"))


# --- races -------------------------------------------------------------------------------------


def _info(ctx: HttpContext) -> SimpleNamespace:
    return SimpleNamespace(context=ctx)


def _waiting_on_locks() -> int:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        )
        return int(cursor.fetchone()[0])


def _race(hold: Callable[[], None], *racers: Callable[[], object]) -> list[object]:
    """Run the racers while `hold` keeps its locks, release once all wait: each one's result or error."""
    held, release = threading.Event(), threading.Event()
    results: list[object] = [None] * len(racers)

    def holder() -> None:
        try:
            with transaction.atomic():
                hold()
                held.set()
                release.wait(30)
        finally:
            connection.close()

    def racer(i: int, run: Callable[[], object]) -> None:
        try:
            with transaction.atomic():
                results[i] = run()
        except Exception as error:  # noqa: BLE001 -- the outcome is what is asserted
            results[i] = error
        finally:
            connection.close()

    lock = threading.Thread(target=holder)
    lock.start()
    assert held.wait(30)
    threads = [
        threading.Thread(target=racer, args=(i, run)) for i, run in enumerate(racers)
    ]
    for thread in threads:
        thread.start()
    deadline = time.monotonic() + 30
    while _waiting_on_locks() < len(racers):
        assert time.monotonic() < deadline, "the racers never waited on the lock"
        time.sleep(0.01)
    release.set()
    lock.join(30)
    for thread in threads:
        thread.join(30)
    return results


def _lock(*rows: models.Storage) -> Callable[[], None]:
    def hold() -> None:
        list(
            models.Storage.objects.select_for_update().filter(
                pk__in=[r.pk for r in rows]
            )
        )

    return hold


def _org(ctx: HttpContext) -> object:
    return ctx.request.organization


def _box(ctx: HttpContext, name: str, **fields: object) -> models.Storage:
    return models.Storage.objects.create(organization=_org(ctx), name=name, **fields)


def _lots(ctx: HttpContext, *names: str) -> list[models.Entity]:
    kind = models.EntityKind.objects.create(
        organization=_org(ctx), key="Lot", label="Lot", category="REAGENT"
    )
    return [
        models.Entity.objects.create(organization=_org(ctx), kind=kind, name=n)
        for n in names
    ]


def _errors(results: list[object]) -> list[str]:
    return [str(r) for r in results if isinstance(r, Exception)]


def test_two_lots_into_one_slot_one_wins_and_the_other_is_told_why(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    box = _box(ctx, "Box 12", rows=9, columns=9, labelling="ALPHANUMERIC")
    a, b = _lots(ctx, "Lot A", "Lot B")
    info = _info(ctx)

    def put(lot: models.Entity) -> Callable[[], object]:
        return lambda: storage.place(
            info,  # pyright: ignore[reportArgumentType]
            entity_id=str(lot.pk),
            storage_id=str(box.pk),
            slot=storage.SlotSpec(label="C4"),
        )

    results = _race(_lock(box), put(a), put(b))
    errors = _errors(results)
    assert len(errors) == 1 and "C4 in Box 12 holds Lot " in errors[0], results
    assert storage.current().filter(storage=box).count() == 1


def test_a_lot_and_a_box_into_one_slot_never_both(
    authenticated_context: HttpContext,
) -> None:
    """No index spans both tables: only the lock keeps a slot to one of them."""
    ctx = authenticated_context
    rack = _box(ctx, "Rack 3", rows=5, columns=1, labelling="NUMERIC")
    (lot,) = _lots(ctx, "Lot A")
    info = _info(ctx)

    results = _race(
        _lock(rack),
        lambda: storage.place(
            info,  # pyright: ignore[reportArgumentType]
            entity_id=str(lot.pk),
            storage_id=str(rack.pk),
            slot=storage.SlotSpec(label="3"),
        ),
        lambda: storage.create_storage(
            info,  # pyright: ignore[reportArgumentType]
            name="Box 12",
            parent_id=str(rack.pk),
            slot=storage.SlotSpec(label="3"),
        ),
    )
    errors = _errors(results)
    assert len(errors) == 1 and "3 in Rack 3 holds" in errors[0], results
    held = storage.current().filter(storage=rack).count()
    boxed = models.Storage.objects.filter(parent=rack).count()
    assert held + boxed == 1


def test_two_storages_moved_into_each_other_leave_no_cycle(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    x, y = _box(ctx, "X"), _box(ctx, "Y")
    info = _info(ctx)

    def move(what: models.Storage, into: models.Storage) -> Callable[[], object]:
        return lambda: storage.move_storage(
            info,  # pyright: ignore[reportArgumentType]
            what,
            parent_id=str(into.pk),
            slot=None,
        )

    results = _race(_lock(x, y), move(x, y), move(y, x))
    errors = _errors(results)
    assert len(errors) == 1 and "cannot hold it" in errors[0], results
    x.refresh_from_db()
    y.refresh_from_db()
    assert (x.parent_id is None) != (y.parent_id is None)  # pyright: ignore[reportAttributeAccessIssue]


def test_a_box_deleted_while_a_lot_goes_in_keeps_no_lost_placement(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    box = _box(ctx, "Box 12", rows=9, columns=9, labelling="ALPHANUMERIC")
    (lot,) = _lots(ctx, "Lot A")
    info = _info(ctx)

    results = _race(
        _lock(box),
        lambda: storage.place(
            info,  # pyright: ignore[reportArgumentType]
            entity_id=str(lot.pk),
            storage_id=str(box.pk),
            slot=storage.SlotSpec(label="A1"),
        ),
        lambda: storage.delete_storage(info, box),  # pyright: ignore[reportArgumentType]
    )
    errors = _errors(results)
    assert len(errors) == 1, results
    if models.Storage.objects.filter(pk=box.pk).exists():
        assert "still holds 1 thing" in errors[0]
        assert storage.current().filter(storage=box).count() == 1
    else:
        assert "deleted meanwhile" in errors[0]
        assert not storage.current().filter(entity=lot).exists()
