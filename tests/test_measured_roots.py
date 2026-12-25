"""The home page asked by what its data is about: ``measuredRoots``.

An image matches on its own; a file matches when a series converted out of it does, and
with ``spec`` that must be one series meeting both. Every other kind drops out. The page is
still one statement: the entity filters join it as a subquery, never as a list of ids.
"""

import re

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext

from core import enums
from core import models as core_models
from mikro_server.schema import schema
from tests import seed
from tests.test_cross_container_derivation import _MEASUREMENT_COLUMNS, _table
from tests.test_entity_search import (
    FRIDAY,
    INSTANCE,
    STORAGE,
    Lab,
    _entity,
    lab,
    put,
    run,
    stain,
)
from tests.test_recording import (
    _TABLE as TABLE,
)
from tests.test_recording import (
    EVENTS,
    LIT,
    TWO_COLOURS,
    WIDEFIELD,
    _stack,
    _state,
)
from tests.test_recording_search import COLOURED

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

ROOTS = """
query R($filters: MeasuredRootFilter) {
  measuredRoots(
    kinds: [FILE, DATASET, TABLE_DATASET]
    filters: $filters
    pagination: {limit: 100}
  ) { kind name }
}
"""
EARLY = "2026-10-10T09:00:00Z"


async def _image(
    ctx: HttpContext, name: str, of: str | None, *, volume: bool
) -> core_models.ArrayDataset:
    """An image, measuring ``of`` when given."""
    dataset = await seed.create_array_dataset(
        ctx,
        name,
        axes=seed.ZYX_AXES if volume else seed.YX_AXES,
        shapes=[[4, 8, 8]] if volume else [[8, 8]],
    )
    if of is not None:
        anchor = await core_models.CoordinateAnchor.objects.acreate(
            dataset=dataset, organization=ctx.request.organization, coordinates={}
        )
        await run(
            ctx,
            INSTANCE,
            {
                "input": {
                    "verb": "MEASURES",
                    "entity": of,
                    "source": {"anchor": str(anchor.pk)},
                }
            },
        )
    return dataset


async def _file(
    ctx: HttpContext, name: str, series: list[core_models.ArrayDataset]
) -> None:
    """A file the ``series`` were converted out of."""
    folder = await seed.create_folder(ctx, f"Folder of {name}")
    raw = await seed.create_file(ctx, name, folder)
    for dataset in series:
        await sync_to_async(core_models.FileLink.objects.create)(
            file=raw,
            dataset=dataset,
            direction=enums.FileLinkDirectionChoices.SOURCE.value,
            organization=ctx.request.organization,
        )


async def _stained(ctx: HttpContext, at: Lab, name: str, where: str) -> str:
    """A slice stained with 488 before Friday, kept in ``where``."""
    made = await _entity(ctx, at.slice_kind, name)
    await stain(ctx, at, made, at.lot_488, EARLY)
    await put(ctx, made, where)
    return made


def _about(at: Lab, freezer: str) -> dict:
    return {
        "underwent": {
            "protocol": at.staining,
            "before": FRIDAY,
            "applied": {"carries": at.af488},
        },
        "storedIn": {"storage": freezer, "deep": True},
    }


async def _roots(ctx: HttpContext, filters: dict) -> list[str]:
    rows = (await run(ctx, ROOTS, {"filters": filters}))["measuredRoots"]
    return sorted(f"{row['kind']} {row['name']}" for row in rows)


async def _freezer(ctx: HttpContext, at: Lab, name: str) -> str:
    return (await run(ctx, STORAGE, {"input": {"name": name, "parent": at.basement}}))[
        "createStorage"
    ]["id"]


async def test_an_image_its_file_and_nothing_else(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    at = await lab(ctx)
    freezer = await _freezer(ctx, at, "Freezer B2")
    stained = await _stained(ctx, at, "S1", freezer)
    plain = await _entity(ctx, at.slice_kind, "S2")

    await _image(ctx, "Alone", stained, volume=True)
    await _image(ctx, "Unrelated", plain, volume=True)
    # The stained slice is only flat in here; the volume is of another slice.
    await _file(
        ctx,
        "split.czi",
        [
            await _image(ctx, "split flat", stained, volume=False),
            await _image(ctx, "split volume", plain, volume=True),
        ],
    )
    await _file(
        ctx, "whole.czi", [await _image(ctx, "whole volume", stained, volume=True)]
    )
    await _file(ctx, "other.czi", [await _image(ctx, "other", plain, volume=True)])
    await _table(ctx, "Objects", columns=_MEASUREMENT_COLUMNS)

    everything = await _roots(ctx, {})
    assert "TABLE_DATASET Objects" in everything

    about = {"about": _about(at, at.basement)}
    assert await _roots(ctx, about) == [
        "DATASET Alone",
        "FILE split.czi",
        "FILE whole.czi",
    ]
    # One series must meet both: split.czi's volume is not of the stained slice.
    assert await _roots(ctx, {**about, "spec": ["VOLUME"]}) == [
        "DATASET Alone",
        "FILE whole.czi",
    ]
    # The other filters still narrow beside it.
    assert await _roots(ctx, {**about, "search": "whole"}) == ["FILE whole.czi"]
    assert await _roots(ctx, {**about, "createdAfter": "2999-01-01T00:00:00Z"}) == []


async def test_how_it_was_recorded(authenticated_context: HttpContext) -> None:
    """An image, a file by one of its series and a table answer; what nobody recorded does not."""
    ctx = authenticated_context
    for name in ("lit", "in a file"):
        stack = await _stack(ctx, name)
        await _state(ctx, stack, recordedWith=COLOURED, recording=TWO_COLOURS)
    recorded = await core_models.ArrayDataset.objects.aget(name="in a file")
    await _file(
        ctx, "raw.lif", [await _image(ctx, "plain", None, volume=True), recorded]
    )
    await _image(ctx, "nobody said", None, volume=False)
    await _table(ctx, "Objects", columns=_MEASUREMENT_COLUMNS)
    events = await seed.table_input(
        ctx, "events", EVENTS, recordedWith=WIDEFIELD, recording=LIT
    )
    await run(ctx, TABLE, {"input": events})

    laser = {"read": {"parts": [{"kind": "LASER"}]}}
    violet = {
        "kind": "LASER",
        "wavelength": {"min": "400 nm", "max": "410 nm"},
    }
    images = ["DATASET lit", "FILE raw.lif"]
    assert await _roots(ctx, laser) == [*images, "TABLE_DATASET events"]
    assert await _roots(ctx, {"read": {"parts": [violet]}}) == images
    assert await _roots(ctx, {"read": {"parts": [{"kind": "MAGNET"}]}}) == []
    # Beside what only an image answers, a table drops out; one series must meet both.
    assert await _roots(ctx, {**laser, "spec": ["MULTICHANNEL"]}) == images
    axes = [{"type": "SPACE", "count": {"gte": 2}}]
    assert await _roots(ctx, {**laser, "axes": axes}) == images
    assert await _roots(ctx, {**laser, "search": "raw"}) == ["FILE raw.lif"]


def _bound(sql: str) -> int:
    """How many values a statement binds, in either placeholder style."""
    return len(re.findall(r"%s|%\(", sql))


async def _measured(ctx: HttpContext, filters: dict) -> tuple[list[str], int, int]:
    """The names found, how many statements ran, and what the deciding one binds: one fresh request, warmed first."""
    from tests.test_placement_queries import QueryCounter, _fresh_request

    variables = {"filters": filters}
    await schema.execute(
        ROOTS, context_value=_fresh_request(ctx), variable_values=variables
    )
    with QueryCounter() as counter:
        result = await schema.execute(
            ROOTS, context_value=_fresh_request(ctx), variable_values=variables
        )
    assert not result.errors, result.errors
    assert result.data is not None
    names = sorted(row["name"] for row in result.data["measuredRoots"])
    # The statement that decides what is listed; the ones after it name what it found.
    deciding = [_bound(sql) for sql in counter.queries if "%(offset)s" in sql]
    assert len(deciding) == 1
    return names, len(counter.queries), deciding[0]


async def test_the_page_costs_the_same_statements_whatever_it_finds(
    authenticated_context: HttpContext,
) -> None:
    """No hop hands Postgres a list: 2 matches or 6, the same statements binding as much."""
    ctx = authenticated_context
    at = await lab(ctx)
    freezer = await _freezer(ctx, at, "Freezer B2")

    async def add(numbers: range) -> None:
        # Every other image came in a file: both kinds answer on both sides.
        for n in numbers:
            series = await _image(
                ctx, f"V{n}", await _stained(ctx, at, f"S{n}", freezer), volume=True
            )
            if n % 2:
                await _file(ctx, f"F{n}.czi", [series])

    filters = {"about": _about(at, at.basement)}
    await add(range(2))
    before = await _measured(ctx, filters)
    assert before[0] == ["F1.czi", "V0"]

    await add(range(2, 6))
    after = await _measured(ctx, filters)
    assert after[0] == ["F1.czi", "F3.czi", "F5.czi", "V0", "V2", "V4"]
    assert after[1:] == before[1:]
