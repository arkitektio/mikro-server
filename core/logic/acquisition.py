"""When a container was acquired, as its recording states it.

These derivers keep the span on the container (``ArrayDataset.acquisition_start`` /
``acquisition_end``) so a list can filter and order by it without a join. Imported by the
models that declare those columns, so it never imports ``core.models``.
"""

from __future__ import annotations

import datetime
from typing import Any

from core.derived import UNSTATED, AnchorSet, Derivation, Stated, deriver, project
from recordkit.blocks import over, place, stored_block
from recordkit.instrument import stored_instrument


def window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime | None]]:
    """The span its recording says."""
    return anchors.memo("window", lambda: _window(anchors))


def _window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime | None]]:
    recording = getattr(anchors.container, "recording", None)
    if recording is None or recording.started_at is None:
        return UNSTATED
    return Stated((recording.started_at, _over(recording)))


def _over(recording: Any) -> datetime.datetime | None:  # noqa: ANN401 -- the model, which this cannot import
    """When a recording was over: as it says, or once its last read had ended."""
    if recording.ended_at is not None or recording.root is None:
        return recording.ended_at
    placed = place(stored_block(recording.root), recording.dataset.extent)
    seconds = over(stored_instrument(recording.instrument.graph).centre(placed))
    if seconds is None:
        return None
    return recording.started_at + datetime.timedelta(seconds=seconds)


@deriver(sources=())
def start(anchors: AnchorSet) -> Derivation[datetime.datetime]:
    """When its recording says it started."""
    return project(window(anchors), lambda span: span[0])


@deriver(sources=())
def end(anchors: AnchorSet) -> Derivation[datetime.datetime | None]:
    """When its recording says it was over."""
    return project(window(anchors), lambda span: span[1])
