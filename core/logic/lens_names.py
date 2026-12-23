"""What a lens is called: the labels at the positions it pins, and the shape it was cut to.

A lens is one row per selection, so a name typed onto a row names only that row: calling
``c[1:2]`` "GFP" left the crop ``c[1:2], y[0:32]`` and every scene bootstrapped through
channel 1 none the wiser. The name lives where the data does instead -- at the coordinate
anchor of the positions a lens pins (:func:`core.logic.coords.pins`) -- and every lens
pinning them reads it:

* **Which labels hold.** An anchor of the lens' container whose coordinates are non-empty and
  all among the lens' pins (the same axis at the same position). It is global along every
  axis it omits, so it holds over the whole of the lens. ``{c: 1, z: 5}`` does *not* hold
  over ``c[1:2]``: the lens keeps every z, the label speaks of one.
* **Or a LABEL fact**, which says a dataset's labels as one value over its axes: what it says
  at the pins holds like an anchor's label at the axes it took to say it.
* **The most specific wins.** An anchor whose axes are a strict subset of another holding
  anchor's says less about the lens and is dropped: ``{c: 1, t: 5}`` "after washout" over
  ``{c: 1}`` "GFP".
* **A person over a record.** At the same positions a :class:`~core.models.PositionLabel`
  beats a LABEL fact, and that the :class:`~core.models.ChannelLabel` ingest wrote; deleting
  it brings the record back.
* **A region by its shape.** An array lens cut to an annotation (``LensCut``) adds the name
  of the first shape it was cut to.

The result is cached on ``Lens.name`` -- search and the pickers filter on it in SQL -- and,
its inputs being mutable, refreshed by whoever writes one: the spoke and cut signals in
:mod:`core.signals`, ``_mint`` for a lens being made, and ``merge_duplicate_lenses`` for drift.
The container's own name is never part of it, so renaming a dataset touches no lens.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from core import models
from core.logic import coords as coords_logic
from factkit.facts import VALUE, FactKind, read_values

#: The lens kinds whose container carries anchors, and the anchor's foreign key to it.
ANCHOR_FIELD: dict[type[models.Lens], str] = {
    models.ArrayLens: "dataset",
    models.TableLens: "table",
    models.SparseLens: "sparse",
}

#: The anchor's foreign key, by the container model.
_ANCHOR_FIELD_BY_CONTAINER: dict[type, str] = {
    models.ArrayDataset: "dataset",
    models.TableDataset: "table",
    models.SparseDataset: "sparse",
}

SEPARATOR = " · "


#: Who named a position, the first over the others: a person, a fact, or ingest's anchor.
PERSON, FACT, RECORD = range(3)

Pins = dict[str, int | float]


@dataclass(frozen=True)
class Named:
    """One label, and the axes whose positions it speaks of."""

    text: str
    axes: frozenset[str]
    by: int
    anchor: models.CoordinateAnchor | None = None


@dataclass(frozen=True)
class Labels:
    """Everything that names positions of one container."""

    anchors: list[models.CoordinateAnchor] = field(default_factory=list)
    #: The value of its LABEL fact, any member of `factkit.values.FactValue`, and its axes.
    fact: Any = None
    extent: dict[str, tuple[int, int]] = field(default_factory=dict)

    def fact_at(self, pinned: Pins) -> Named | None:
        """What the LABEL fact says of a selection with these pins; None when it varies over it."""
        if self.fact is None:
            return None
        follows = self.fact.follows()
        at = {
            axis: index
            for axis, index in pinned.items()
            if axis in follows and isinstance(index, int)
        }
        text = _text(self.fact.at(at, self.extent))
        if text is None:
            return None
        # Only the axes it takes to say so: a piece at `c = 0` that holds over all time
        # speaks of the channel, whatever the other pieces follow.
        for axis in list(at):
            fewer = {name: index for name, index in at.items() if name != axis}
            if _text(self.fact.at(fewer, self.extent)) == text:
                at = fewer
        return Named(text, frozenset(at), FACT) if at else None


def _text(answer: Any) -> str | None:  # noqa: ANN401 -- a `factkit.values.Answer`
    said = answer.scalar.text if answer.scalar else None
    return (said or "").strip() or None


def anchor_name(anchor: models.CoordinateAnchor) -> Named | None:
    """The name an anchor gives its coordinates: a person's over ingest's, or None."""
    for spoke_name, by in (("position_label", PERSON), ("channel_label", RECORD)):
        try:
            spoke = getattr(anchor, spoke_name)
        except (models.PositionLabel.DoesNotExist, models.ChannelLabel.DoesNotExist):
            continue
        text = (spoke.label or "").strip()
        if text:
            return Named(text, frozenset(anchor.coordinates), by, anchor)
    return None


def labels_of(container: object) -> Labels:
    """What names positions of a container: its anchors that carry a label and pin something, and its LABEL fact."""
    anchor_field = _ANCHOR_FIELD_BY_CONTAINER.get(type(container))
    if anchor_field is None:
        return Labels()
    query = (
        models.CoordinateAnchor.objects.filter(**{anchor_field: container})
        .exclude(coordinates={})
        .select_related("position_label", "channel_label")
        .order_by("pk")
    )
    anchors = [anchor for anchor in query if anchor_name(anchor) is not None]
    if isinstance(container, models.ArrayDataset):
        fact = models.Fact.objects.filter(
            dataset=container, kind=FactKind.LABEL.value
        ).first()
        if fact is not None:
            return Labels(anchors, read_values(fact.values)[VALUE], container.extent)
    return Labels(anchors)


def holding(pinned: Pins, labels: Labels) -> list[Named]:
    """The labels that name a selection with these pins, most specific only, in the order of the pins' axes."""
    if not pinned:
        return []
    found = [
        anchor_name(anchor)
        for anchor in labels.anchors
        if isinstance(anchor.coordinates, dict)
        and anchor.coordinates
        and all(
            axis in pinned and pinned[axis] == value
            for axis, value in anchor.coordinates.items()
        )
    ]
    named = [one for one in (*found, labels.fact_at(pinned)) if one is not None]
    specific = [
        one
        for one in named
        if not any(
            one.axes < other.axes or (one.axes == other.axes and other.by < one.by)
            for other in named
        )
    ]
    order = list(pinned)
    return sorted(
        specific, key=lambda one: sorted(order.index(axis) for axis in one.axes)
    )


def compose(pinned: Pins, labels: Labels, cut: str | None) -> str | None:
    """The name: the holding labels in axis order, then the shape's, or None when nothing names the selection."""
    parts = [one.text for one in holding(pinned, labels)]
    if cut and cut.strip():
        parts.append(cut.strip())
    return SEPARATOR.join(parts) if parts else None


def position_names(dataset: models.ArrayDataset, axis: str) -> dict[int, str]:
    """What each position along one axis is called.

    What names the lens there first, so a layer and the lens it draws through are called
    alike; then the first anchor pinning it along with another axis.
    """
    labels = labels_of(dataset)
    said: list[tuple[int, int, str]] = []
    for anchor in labels.anchors:
        index, name = anchor.coordinates.get(axis), anchor_name(anchor)
        if isinstance(index, int) and name is not None:
            alone = len(anchor.coordinates) == 1
            said.append((name.by if alone else RECORD + 1, index, name.text))
    if labels.fact is not None:
        for index in range(*labels.extent[axis]):
            name = labels.fact_at({axis: index})
            if name is not None:
                said.append((FACT, index, name.text))
    names: dict[int, str] = {}
    for _, index, text in sorted(said, key=lambda one: one[0]):
        names.setdefault(index, text)
    return names


def named_axes(lens: models.Lens) -> set[str]:
    """The axes a lens' name already speaks for: those of the labels that make it up.

    Empty for a lens nothing names, without a query. What :attr:`~core.models.Lens.detail`
    leaves out of the selection it spells.
    """
    real = lens._real()
    if not (real.name or "").strip() or type(real) not in ANCHOR_FIELD:
        return set()
    pinned = coords_logic.pins(real.selection)
    if not pinned:
        return set()
    return {
        axis for one in holding(pinned, labels_of(real.container)) for axis in one.axes
    }


def _cut_names(lens_ids: Sequence[int]) -> dict[int, str]:
    """The name of the first shape each array lens was cut to, by lens id."""
    names: dict[int, str] = {}
    for lens_id, name in (
        models.LensCut.objects.filter(lens_id__in=lens_ids)
        .order_by("created_at", "id")
        .values_list("lens_id", "annotation__name")
    ):
        if lens_id not in names and name and name.strip():
            names[lens_id] = name
    return names


def resolve_name(lens: models.Lens) -> str | None:
    """What one lens is called now. Works on an unsaved row, which has no cut yet."""
    real = lens._real()
    pinned = coords_logic.pins(real.selection)
    labels = (
        labels_of(real.container) if pinned and type(real) in ANCHOR_FIELD else Labels()
    )
    cut = (
        _cut_names([real.pk]).get(real.pk)
        if real.pk is not None and isinstance(real, models.ArrayLens)
        else None
    )
    return compose(pinned, labels, cut)


def _store(lens: models.Lens, name: str | None, *, announce: bool) -> bool:
    """Write a changed name: a save (described again, and announced as an update) or, from a job, a silent update."""
    if lens.name == name:
        return False
    lens.name = name
    if announce:
        lens.save(update_fields=["name"])
    else:
        type(lens).objects.filter(pk=lens.pk).update(name=name)
    return True


def refresh_container(container: object, *, announce: bool = True) -> int:
    """Name every lens over a container again, writing the ones that changed. How many did."""
    kind = models.Lens.KIND_BY_CONTAINER.get(type(container))
    if kind is None:
        return 0
    lenses = list(kind.objects.filter(**{kind.CONTAINER_FIELD: container}))
    pinned = {lens.pk: coords_logic.pins(lens.selection) for lens in lenses}
    # An ingest writes its labels before any lens but the whole one exists: nothing pins, and
    # the anchors -- one per plane, perhaps, and this runs once per label -- are not read.
    labels = (
        labels_of(container)
        if kind in ANCHOR_FIELD and any(pinned.values())
        else Labels()
    )
    cuts = (
        _cut_names([lens.pk for lens in lenses])
        if kind is models.ArrayLens and lenses
        else {}
    )
    return sum(
        _store(
            lens,
            compose(pinned[lens.pk], labels, cuts.get(lens.pk)),
            announce=announce,
        )
        for lens in lenses
    )


def refresh_lenses(lens_ids: Iterable[int], *, announce: bool = True) -> int:
    """Name these array lenses again: a shape they were cut to was renamed, or a cut came or went."""
    changed = 0
    for lens in models.ArrayLens.objects.filter(pk__in=list(lens_ids)).select_related(
        "dataset"
    ):
        changed += _store(lens, resolve_name(lens), announce=announce)
    return changed
