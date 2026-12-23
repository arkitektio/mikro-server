"""What a dataset was recorded with, and how each part was set: stored once, read anywhere.

The recording has the parts and every way the light could go. A fact has one part's settings,
each a value over the dataset's axes. What held at one position, and which way the light went
there, is worked out on reading (:mod:`factkit.route`).
"""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from django.db import transaction
from pydantic import TypeAdapter

from core import models
from core.logic import derivation_key
from core.logic import light_path as light_path_logic
from factkit.facts import (
    FACT_MEMBERS,
    SETTINGS,
    SLOT,
    VALUE,
    FactKind,
    Settled,
    check,
    settle,
)
from factkit.recorded import InstrumentKind
from factkit.route import detectors, path_at
from factkit.values import FactValue
from optikit.path import Changer, LightPathModel

if TYPE_CHECKING:
    from authentikate.models import Organization

_VALUE: TypeAdapter[Any] = TypeAdapter(FactValue)


def extent_of(dataset: models.ArrayDataset) -> dict[str, tuple[int, int]]:
    """Every axis of a dataset, from its first position to past its last."""
    return {
        name: (0, size)
        for name, size in zip(dataset.axis_names, dataset.shape_list, strict=True)
    }


def _path(recording: models.Recording) -> LightPathModel:
    return LightPathModel.model_validate(recording.content)


# ---- Storing ----


def record(
    organization: "Organization", dataset: models.ArrayDataset, path: LightPathModel
) -> models.Recording:
    """Store what a dataset was recorded with: its parts and their connections."""
    for element in path.walk():
        if getattr(element, "config", None) is not None:
            raise ValueError(
                f"Element {element.id!r} has a `config`, but `recordedWith` only says what was there: say how it was set in `facts`."
            )
    with transaction.atomic():
        content, parts = light_path_logic.register_parts(organization, path)
        recording = models.Recording.objects.create(
            dataset=dataset,
            kind=InstrumentKind.LIGHT_PATH.value,
            content=content.model_dump(mode="json", exclude_none=True),
        )
        recording.parts.add(*parts)
    return recording


def _choices(path: LightPathModel) -> dict[str, dict[str, frozenset[str]]]:
    """The slots of each changer, by its id."""
    return {
        element.id: {SLOT: frozenset(slot.name for slot in element.slots)}
        for element in path.walk()
        if isinstance(element, Changer) and element.slots is not None
    }


def _look_up(
    organization: "Organization",
    dataset: models.ArrayDataset,
    fact: Any,  # noqa: ANN401 -- any member of FACT_MEMBERS
    extent: Mapping[str, tuple[int, int]],
) -> dict[str, list[models.ArrayDataset]]:
    """The datasets a fact reads from, by setting, each checked against the axes it follows."""
    found: dict[str, list[models.ArrayDataset]] = {}
    for name, checked in check(fact, extent).items():
        for lookup in checked.lookups:
            held = models.ArrayDataset.objects.filter(
                organization=organization,
                pk=lookup.dataset if lookup.dataset.isdigit() else None,
            ).first()
            if held is None:
                raise ValueError(f"There is no array dataset {lookup.dataset}.")
            if held.pk == dataset.pk:
                raise ValueError("A dataset cannot be looked up in itself.")
            sizes = {axis: stop for axis, (_, stop) in extent_of(held).items()}
            for axis, size in sizes.items():
                have = extent.get(axis)
                if have is None or have[1] - have[0] != size:
                    raise ValueError(
                        f"'{held.name}' has {size} positions along {axis!r}, but '{dataset.name}' has {have[1] - have[0] if have else 'no such axis'}: a lookup has the axes it follows, by name and size."
                    )
            lookup.along = list(sizes)
            found.setdefault(name, []).append(held)
    return found


def _whole(kind: FactKind, part: str, values: Mapping[str, Any]) -> Any:  # noqa: ANN401 -- as above
    """A stored fact as its strict member again."""
    known = {VALUE} if kind is FactKind.RECORDED_BY else set(SETTINGS[kind])
    data: dict[str, Any] = {k: v for k, v in values.items() if k in known}
    own = [{"name": k, "value": v} for k, v in values.items() if k not in known]
    if own:
        data["settings"] = own
    if kind is not FactKind.RECORDED_BY:
        data["part"] = part
    return FACT_MEMBERS[kind].model_validate({"kind": kind.value, **data})


def assert_acquired(dataset: models.ArrayDataset) -> None:
    """Refuse data computed from other data: its source says what recorded it."""
    if dataset.key not in (derivation_key.ROOT, derivation_key.PENDING):
        raise ValueError(
            f"'{dataset.name}' was computed from other data: say how its parts were set on what it was computed from."
        )


def state(
    organization: "Organization", dataset: models.ArrayDataset, facts: Iterable[Any]
) -> list[models.Fact]:
    """Store what is said of a dataset's parts. A setting said before is replaced, whole."""
    assert_acquired(dataset)
    recording = models.Recording.objects.filter(dataset=dataset).first()
    if recording is None:
        raise ValueError(
            f"Nobody said what '{dataset.name}' was recorded with: `facts` are about the parts of its `recordedWith`."
        )
    path, extent = _path(recording), extent_of(dataset)
    kinds = {element.id: element.kind.value for element in path.walk()}
    choices, stored = _choices(path), []
    said: set[str] = set()
    with transaction.atomic():
        for fact in facts:
            part = getattr(fact, "part", "")
            if part in said:
                raise ValueError(
                    f"Two facts are about {part or 'which detector recorded'!r}: put its settings in one."
                )
            said.add(part)
            if part and kinds.get(part) != fact.kind.value:
                has = f"is a {kinds[part]}" if part in kinds else "is not one of them"
                raise ValueError(
                    f"A fact is about the {fact.kind.value} {part!r}, which {has}: the dataset was recorded with {sorted(kinds)}."
                )
            row = models.Fact.objects.select_for_update().filter(
                dataset=dataset, kind=fact.kind.value, part=part
            ).first() or models.Fact(dataset=dataset, kind=fact.kind.value, part=part)
            fresh = {name: _dump(c.value) for name, c in check(fact, extent).items()}
            whole = _whole(fact.kind, part, {**(row.values or {}), **fresh})
            lookups = _look_up(organization, dataset, whole, extent)
            allowed = choices.get(part) or {VALUE: detectors(path)}
            checked = check(whole, extent, allowed)
            row.values = {name: _dump(c.value) for name, c in checked.items()}
            row.bounds = {n: list(c.bounds) for n, c in checked.items() if c.bounds}
            row.save()
            row.lookups.all().delete()
            models.FactLookup.objects.bulk_create(
                models.FactLookup(fact=row, setting=name, dataset=held)
                for name, several in lookups.items()
                for held in several
            )
            stored.append(row)
    return stored


def _dump(value: Any) -> dict[str, Any]:  # noqa: ANN401 -- any member of FactValue
    return value.model_dump(mode="json", exclude_none=True)


# ---- Reading ----


def values_of(fact: models.Fact) -> dict[str, Any]:
    """A stored fact's settings, as the values they are."""
    return {n: _VALUE.validate_python(v) for n, v in fact.values.items()}


def position_in(dataset: models.ArrayDataset, at: Mapping[str, int]) -> dict[str, int]:
    """A position, held against the axes a dataset has."""
    extent = extent_of(dataset)
    for axis, index in at.items():
        if axis not in extent:
            raise ValueError(f"'{dataset.name}' has no axis {axis!r}: {list(extent)}.")
        if not 0 <= index < extent[axis][1]:
            raise ValueError(
                f"'{dataset.name}' has positions 0 to {extent[axis][1] - 1} along {axis!r}, not {index}."
            )
    return dict(at)


def settled_at(
    dataset: models.ArrayDataset, at: Mapping[str, int]
) -> dict[str, Settled]:
    """How every part was set at one position, by its id. Which detector recorded is at ''."""
    extent, position = extent_of(dataset), position_in(dataset, at)
    return {
        fact.part: settle(FactKind(fact.kind), values_of(fact), position, extent)
        for fact in dataset.facts.all()  # pyright: ignore[reportAttributeAccessIssue]
    }


def recorded_path(recording: models.Recording) -> LightPathModel:
    """Everything a dataset was recorded with, and what its parts are sold as."""
    path, parts = _path(recording), light_path_logic.parts_of(recording)
    for element in path.walk():
        light_path_logic.fill(element, parts)
    return path


def lit_path(recording: models.Recording, at: Mapping[str, int]) -> LightPathModel:
    """What the light met at one position, each piece as it was set there."""
    settled = settled_at(recording.dataset, at)
    seen_by = settled.pop("", Settled()).value
    return path_at(recorded_path(recording), settled, seen_by)
