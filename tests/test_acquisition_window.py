"""When a dataset was acquired: as its recording says, kept on the dataset.

``acquisitionStart`` / ``acquisitionEnd`` cache the recording's span (``core.derived``), so a
list filters by time without a join.
"""

import datetime
from typing import Never, TypeVar
from unittest.mock import patch

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import derived, models
from core.derived import Ambiguous, Conflict, Stated, Statement, agreement, envelope
from core.logic.recording import span_at
from mikro_server.schema import schema
from tests import seed
from tests.test_recording import WIDEFIELD, _state, loop, q, read

READ = """
query Read($id: ID!) {
  arrayDataset(id: $id) { acquisitionStart acquisitionEnd }
}
"""

LIST = """
query List($filters: ArrayDatasetFilter) {
  arrayDatasets(filters: $filters) { id }
}
"""


def at(hour: int, minute: int = 0) -> str:
    return datetime.datetime(
        2026, 10, 22, hour, minute, tzinfo=datetime.UTC
    ).isoformat()


def when(value: str | None) -> datetime.datetime | None:
    return None if value is None else datetime.datetime.fromisoformat(value)


async def _read(ctx: HttpContext, dataset_id: str) -> dict:
    result = await schema.execute(
        READ, context_value=ctx, variable_values={"id": dataset_id}
    )
    assert not result.errors, result.errors
    return result.data["arrayDataset"]


async def _listed(ctx: HttpContext, filters: dict) -> set[str]:
    result = await schema.execute(
        LIST, context_value=ctx, variable_values={"filters": filters}
    )
    assert not result.errors, result.errors
    return {dataset["id"] for dataset in result.data["arrayDatasets"]}


# --- derived at ingest ------------------------------------------------------------------


# --- following the anchors after ingest -------------------------------------------------


# --- nonsensical metadata ---------------------------------------------------------------


# --- filtering --------------------------------------------------------------------------


async def _acquired(
    ctx: HttpContext, name: str, start: str | None, end: str | None = None
) -> str:
    dataset = await seed.create_array_dataset(ctx, name)
    if start is not None:
        await _state(ctx, str(dataset.pk), startedAt=start, endedAt=end)
    return str(dataset.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_filter_finds_acquisitions_overlapping_the_window(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    inside = await _acquired(ctx, "inside", at(10, 10), at(10, 20))
    straddling = await _acquired(ctx, "straddling", at(9), at(10, 5))
    before = await _acquired(ctx, "before", at(8), at(9))
    after = await _acquired(ctx, "after", at(12), at(13))
    untimed = await _acquired(ctx, "untimed", None)

    told = await _read(ctx, inside)
    assert when(told["acquisitionStart"]) == when(at(10, 10))
    assert when(told["acquisitionEnd"]) == when(at(10, 20))
    assert await _read(ctx, untimed) == {
        "acquisitionStart": None,
        "acquisitionEnd": None,
    }

    found = await _listed(ctx, {"acquiredAfter": at(10), "acquiredBefore": at(11)})
    assert {inside, straddling} <= found
    assert not {before, after, untimed} & found

    ordered = await schema.execute(
        'query { arrayDatasets(filters: {acquiredAfter: "'
        + at(0)
        + '"}, ordering: [{acquisitionStart: ASC}]) { id } }',
        context_value=ctx,
    )
    assert not ordered.errors, ordered.errors
    assert ordered.data is not None
    assert [dataset["id"] for dataset in ordered.data["arrayDatasets"]] == [
        before,
        straddling,
        inside,
        after,
    ]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_anchor_was_recorded_when_its_reads_were(
    authenticated_context: HttpContext,
) -> None:
    """Channel by channel, a minute each: an anchor on one has its minute, others the whole."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(ctx, "channels")
    frame = read("left", duration=q("10 s"))
    await _state(
        ctx,
        str(dataset.pk),
        recordedWith=WIDEFIELD,
        recording=loop("c", do=[frame], every=q("60 s")),
        startedAt=at(10),
    )
    await dataset.arefresh_from_db()

    def span(**coordinates: int) -> tuple:
        anchor = models.CoordinateAnchor(dataset=dataset, coordinates=coordinates)
        return tuple(moment and moment.isoformat() for moment in span_at(anchor))

    second = await sync_to_async(span)(c=1)
    assert second == (at(10, 1), "2026-10-22T10:01:10+00:00")
    whole = await sync_to_async(span)()
    assert whole == (at(10), dataset.acquisition_end.isoformat())
    assert await sync_to_async(span)(c=99) == whole, "a position it does not know of"


# --- the abstraction --------------------------------------------------------------------


T = TypeVar("T")


def _said(value: T, anchor_id: int = 1, **coordinates: int) -> Statement[T]:
    return Statement(anchor_id, coordinates, value)


def test_covers_is_holding_over() -> None:
    assert derived.covers({}, {"t": 3})
    assert derived.covers({"t": 3}, {"t": 3, "c": 0})
    assert not derived.covers({"t": 3}, {"t": 4, "c": 0})
    assert not derived.covers({"t": 3}, {"t": 3}), "an anchor does not hold over itself"


def test_siblings_that_disagree_are_ambiguous_and_a_covering_mismatch_is_a_conflict() -> (
    None
):
    assert isinstance(
        agreement([_said("63x", 1, c=0), _said("40x", 2, c=1)]), Ambiguous
    )
    verdict = agreement([_said("63x", 1), _said("40x", 2, c=0)])
    assert isinstance(verdict, Conflict) and verdict.anchors == (1, 2)
    assert agreement([_said("63x", 1), _said("63x", 2, c=0)]) == Stated("63x")
    assert agreement([]) is derived.UNSTATED


def test_an_envelope_is_never_ambiguous() -> None:
    assert envelope([_said((1, 2), 1, t=0), _said((5, 9), 2, t=1)]) == Stated((1, 9))
    assert isinstance(envelope([_said((1, 5), 1), _said((4, 6), 2, t=0)]), Conflict)


def test_a_derived_field_migrates_as_the_plain_field_and_names_its_deriver() -> None:
    field = models.ArrayDataset._meta.get_field("acquisition_start")
    _, path, _, kwargs = field.deconstruct()
    assert path == "django.db.models.DateTimeField"
    assert "deriver" not in kwargs and "help_text" not in kwargs
    assert "core.logic.acquisition.start" in field.help_text
    assert (
        type(field.clone())
        is models.ArrayDataset._meta.get_field("created_at").__class__
    )


# --- many anchors at once ---------------------------------------------------------------


def test_deferred_derives_once_at_the_outermost_close_and_not_at_all_on_error() -> (
    Never
):
    derived_rows: list[object] = []

    class Row:
        pk = 1

    with patch.object(derived, "rederive", side_effect=derived_rows.append):
        row = Row()
        with derived.deferred():
            derived.request(row)
            with derived.deferred():
                derived.request(row)
            assert derived_rows == [], "an inner close derives nothing"
        assert derived_rows == [row]

        derived_rows.clear()
        with pytest.raises(RuntimeError), derived.deferred():
            derived.request(row)
            raise RuntimeError("rolled back")
        assert derived_rows == []

        derived.request(row)
        assert derived_rows == [row], "outside a block, a request derives at once"
