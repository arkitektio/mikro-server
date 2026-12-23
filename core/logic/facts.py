"""What a dataset was recorded with, and what is true along its axes: stored once, read anywhere.

The recording has the parts: every way the light could go, or a scanner and what it played. A fact has one part's settings,
each a value over the dataset's axes. What held at one position, and which way the light went
there, is worked out on reading (:mod:`factkit.route`).
"""

from collections.abc import Iterable, Mapping
from typing import TYPE_CHECKING, Any

from django.db import transaction

from core import derived, models
from core.logic import derivation_key, lens_names
from core.logic import light_path as light_path_logic
from factkit.facts import (
    OF_THE_DATA,
    PARTLESS,
    VALUE,
    FactKind,
    Moment,
    Settled,
    check,
    fact_of,
    moment_at,
    read_values,
    settle,
)
from factkit.recorded import (
    Instrument,
    InstrumentKind,
    LightPathInstrument,
    stored_instrument,
)
from factkit.route import path_at
from optikit.path import LightPathModel

if TYPE_CHECKING:
    from authentikate.models import Organization


def instrument_of(recording: models.Recording) -> Instrument:
    """What a recording says the dataset was recorded with."""
    return stored_instrument(recording.kind, recording.content)


# ---- Storing ----


def record(
    organization: "Organization", dataset: models.ArrayDataset, instrument: Instrument
) -> models.Recording:
    """Store what a dataset was recorded with: its parts and their connections."""
    axes = dataset.extent
    for axis in instrument.axes():
        if axis not in axes:
            raise ValueError(
                f"`recordedWith` names axis {axis!r}, but '{dataset.name}' has {list(axes)}."
            )
    if isinstance(instrument, LightPathInstrument):
        return _record_path(organization, dataset, instrument.light_path)
    return models.Recording.objects.create(
        dataset=dataset,
        kind=instrument.held_as.value,
        content=instrument.held.model_dump(mode="json", exclude_none=True),
    )


def _record_path(
    organization: "Organization", dataset: models.ArrayDataset, path: LightPathModel
) -> models.Recording:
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
            sizes = {axis: stop for axis, (_, stop) in held.extent.items()}
            for axis, size in sizes.items():
                have = extent.get(axis)
                if have is None or have[1] - have[0] != size:
                    raise ValueError(
                        f"'{held.name}' has {size} positions along {axis!r}, but '{dataset.name}' has {have[1] - have[0] if have else 'no such axis'}: a lookup has the axes it follows, by name and size."
                    )
            lookup.along = list(sizes)
            found.setdefault(name, []).append(held)
    return found


def assert_acquired(dataset: models.ArrayDataset) -> None:
    """Refuse data computed from other data: its source says what recorded it."""
    if dataset.key not in (derivation_key.ROOT, derivation_key.PENDING):
        raise ValueError(
            f"'{dataset.name}' was computed from other data: say how its parts were set on what it was computed from."
        )


def state(
    organization: "Organization", dataset: models.ArrayDataset, facts: Iterable[Any]
) -> list[models.Fact]:
    """Store facts about a dataset. A setting said before is replaced, whole.

    Data computed from other data may be given a LABEL: its channels can be its own. What
    recorded it, and when, is its source's.
    """
    facts = list(facts)
    if any(fact.kind is not FactKind.LABEL for fact in facts):
        assert_acquired(dataset)
    kinds: dict[str, str] = {}
    choices: dict[str, dict[str, frozenset[str]]] = {}
    seeing: frozenset[str] = frozenset()
    if any(fact.kind not in OF_THE_DATA for fact in facts):
        recording = models.Recording.objects.filter(dataset=dataset).first()
        if recording is None:
            raise ValueError(
                f"Nobody said what '{dataset.name}' was recorded with: facts about parts are about those of its `recordedWith`."
            )
        instrument = instrument_of(recording)
        kinds = dict(instrument.named())
        choices, seeing = instrument.choices(), instrument.listening()

    extent, stored = dataset.extent, []
    said: set[tuple[FactKind, str]] = set()
    with transaction.atomic():
        for fact in facts:
            kind, part = fact.kind, getattr(fact, "part", "")
            if (kind, part) in said:
                raise ValueError(
                    f"Two facts are about {repr(part) if part else kind.value}: put them in one."
                )
            said.add((kind, part))
            if part and kinds.get(part) != kind.value:
                has = f"is a {kinds[part]}" if part in kinds else "is not one of them"
                raise ValueError(
                    f"A fact is about the {kind.value} {part!r}, which {has}: the dataset was recorded with {sorted(kinds)}."
                )
            allowed = {VALUE: seeing} if kind is FactKind.RECORDED_BY else None
            stored.append(
                _store(organization, dataset, fact, extent, choices.get(part, allowed))
            )
    if any(fact.kind is FactKind.ACQUIRED for fact in facts):
        derived.request(dataset)
    if any(fact.kind is FactKind.LABEL for fact in facts):
        lens_names.refresh_container(dataset)
    return stored


def _store(
    organization: "Organization",
    dataset: models.ArrayDataset,
    fact: Any,  # noqa: ANN401 -- any member of FACT_MEMBERS
    extent: Mapping[str, tuple[int, int]],
    choices: Mapping[str, frozenset[str]] | None,
) -> models.Fact:
    """Write one fact, over what was said of the same part before."""
    kind, part = fact.kind, getattr(fact, "part", "")
    row = models.Fact.objects.select_for_update().filter(
        dataset=dataset, kind=kind.value, part=part
    ).first() or models.Fact(dataset=dataset, kind=kind.value, part=part)
    whole = fact
    if row.pk is not None and kind not in PARTLESS:
        fresh = {name: _dump(c.value) for name, c in check(fact, extent).items()}
        whole = fact_of(kind, part, {**row.values, **fresh})
    lookups = _look_up(organization, dataset, whole, extent)
    checked = check(whole, extent, choices)
    row.values = {name: _dump(c.value) for name, c in checked.items()}
    row.bounds = {name: list(c.bounds) for name, c in checked.items() if c.bounds}
    row.save()
    row.lookups.all().delete()
    models.FactLookup.objects.bulk_create(
        models.FactLookup(fact=row, setting=name, dataset=held)
        for name, several in lookups.items()
        for held in several
    )
    return row


def _dump(value: Any) -> dict[str, Any]:  # noqa: ANN401 -- any member of FactValue
    return value.model_dump(mode="json", exclude_none=True)


# ---- Reading ----


def values_of(fact: models.Fact) -> dict[str, Any]:
    """A stored fact's settings, as values that can be asked for a position."""
    return read_values(fact.values)


def position_in(dataset: models.ArrayDataset, at: Mapping[str, int]) -> dict[str, int]:
    """A position, held against the axes a dataset has."""
    extent = dataset.extent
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
    extent, position = dataset.extent, position_in(dataset, at)
    return {
        fact.part: settle(FactKind(fact.kind), values_of(fact), position, extent)
        for fact in dataset.facts.all()  # pyright: ignore[reportAttributeAccessIssue]
        if fact.kind not in OF_THE_DATA
    }


def moment_of(dataset: models.ArrayDataset, at: Mapping[str, int]) -> Moment | None:
    """When one position was acquired. None: nobody stated it as a fact."""
    position = position_in(dataset, at)
    fact = models.Fact.objects.filter(
        dataset=dataset, kind=FactKind.ACQUIRED.value
    ).first()
    return fact and moment_at(values_of(fact), position, dataset.extent)


def recorded_path(recording: models.Recording) -> LightPathModel | None:
    """Everything the light could meet, and what it is sold as. None: no light path recorded it."""
    instrument = instrument_of(recording)
    if not isinstance(instrument, LightPathInstrument):
        return None
    path, parts = instrument.light_path, light_path_logic.parts_of(recording)
    for element in path.walk():
        light_path_logic.fill(element, parts)
    return path


def lit_path(
    recording: models.Recording, at: Mapping[str, int]
) -> LightPathModel | None:
    """What the light met at one position, each piece as it was set there."""
    path = recorded_path(recording)
    if path is None:
        return None
    settled = settled_at(recording.dataset, at)
    seen_by = settled.pop("", Settled()).value
    return path_at(path, settled, seen_by)
