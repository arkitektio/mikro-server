"""When a container was acquired, as its recording or its anchors state it.

Its recording's start is the truth, or else its anchors' ``AcquisitionWindow`` spokes; these
derivers keep the envelope on the container (``ArrayDataset.acquisition_start`` /
``acquisition_end``) so a list can filter and order by it without a join. Imported by the
models that declare those columns, so it names its spoke by label and never imports
``core.models``.
"""

from __future__ import annotations

import datetime
from typing import Any

from core.derived import AnchorSet, Derivation, Stated, deriver, envelope, project
from recordkit.blocks import over, place, stored_block
from recordkit.instruments import stored_instrument

WINDOW = "core.AcquisitionWindow"


def window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime | None]]:
    """The span its recording says, else the one every acquisition window falls in."""
    return anchors.memo(WINDOW, lambda: _window(anchors))


def _window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime | None]]:
    # A recording speaks for every position, so no window is left to ask. Only an array has one.
    recording = getattr(anchors.container, "recording", None)
    if recording is not None and recording.started_at is not None:
        return Stated((recording.started_at, _over(recording)))
    return envelope(anchors.statements(WINDOW, lambda spoke: (spoke.start, spoke.end)))


def _over(recording: Any) -> datetime.datetime | None:  # noqa: ANN401 -- the model, which this cannot import
    """When a recording was over: as it says, or once its last read had ended."""
    if recording.ended_at is not None or recording.root is None:
        return recording.ended_at
    dataset = recording.dataset
    with_ = dataset.recorded_with
    centred = stored_instrument(with_.kind, with_.content).centred
    placed = place(stored_block(recording.root), dataset.extent)
    seconds = over(placed, centred=centred)
    if seconds is None:
        return None
    return recording.started_at + datetime.timedelta(seconds=seconds)


@deriver(sources=(WINDOW,))
def start(anchors: AnchorSet) -> Derivation[datetime.datetime]:
    """The earliest moment its recording or anchors say it was acquired at."""
    return project(window(anchors), lambda span: span[0])


@deriver(sources=(WINDOW,))
def end(anchors: AnchorSet) -> Derivation[datetime.datetime | None]:
    """The latest moment its recording or anchors say it was acquired at."""
    return project(window(anchors), lambda span: span[1])
