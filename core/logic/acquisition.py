"""When a container was acquired, as its facts or its anchors state it.

Its ACQUIRED fact is the truth, or else its anchors' ``AcquisitionWindow`` spokes; these
derivers keep the envelope on the container (``ArrayDataset.acquisition_start`` /
``acquisition_end``) so a list can filter and order by it without a join. Imported by the models that declare those columns, so it names
its spoke by label and never imports ``core.models``.
"""

from __future__ import annotations

import datetime

from core.derived import AnchorSet, Derivation, Stated, deriver, envelope, project
from factkit.facts import FactKind, span_of

WINDOW = "core.AcquisitionWindow"


def window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime]]:
    """The span its ACQUIRED fact says, else the one every acquisition window falls in."""
    return anchors.memo(WINDOW, lambda: _window(anchors))


def _window(
    anchors: AnchorSet,
) -> Derivation[tuple[datetime.datetime, datetime.datetime]]:
    # A fact speaks for every position, so no window is left to ask. Only an array has facts.
    facts = getattr(anchors.container, "facts", None)
    fact = facts and facts.filter(kind=FactKind.ACQUIRED.value).first()
    if fact:
        return Stated(span_of(fact.values, fact.bounds))
    return envelope(anchors.statements(WINDOW, lambda spoke: (spoke.start, spoke.end)))


@deriver(sources=(WINDOW,))
def start(anchors: AnchorSet) -> Derivation[datetime.datetime]:
    """The earliest moment its facts or anchors say it was acquired at."""
    return project(window(anchors), lambda span: span[0])


@deriver(sources=(WINDOW,))
def end(anchors: AnchorSet) -> Derivation[datetime.datetime]:
    """The latest moment its facts or anchors say it was acquired at."""
    return project(window(anchors), lambda span: span[1])
