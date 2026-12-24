"""What a dataset was recorded with, and its recording: stored once, read anywhere.

`RecordedWith` has the parts: every way the light could go, or a scanner and what it could play.
The recording says what was held, repeated and read, each value over the dataset's axes. What
held at one position, and which way the light went there, is worked out on reading
(:mod:`recordkit.reading`, :mod:`recordkit.route`).
"""

import datetime
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from django.db import transaction

from core import derived, models
from core.logic import derivation_key
from core.logic import light_path as light_path_logic
from devicekit.models import only_mode
from optikit.path import (
    LightPathModel,
    LightRole,
    PathElementKind,
    Sample,
    StatedPinhole,
    StatedPixelSize,
    StatedTrust,
)
from recordkit.blocks import (
    AnyBlock,
    Hold,
    Loop,
    Placed,
    Reconstruction,
    check_blocks,
    check_measured,
    place,
    stored_block,
)
from recordkit.claims import Claim, ClaimKind, check_claims
from recordkit.instruments import (
    Instrument,
    LightPathInstrument,
    stored_instrument,
)
from recordkit.reading import HeldPart, HeldRelation, Readout, readouts
from recordkit.route import path_at
from recordkit.settings import MODE, SOURCES, SettingsKind, Settled, settle
from recordkit.values import (
    Answer,
    Extent,
    KnownBy,
    LookupValue,
    endless,
    positions_there,
)

if TYPE_CHECKING:
    from authentikate.models import Organization

#: What an instrument makes: an array, or a table with a row per event.
Recorded = models.ArrayDataset | models.TableDataset


def instrument_of(recorded: models.RecordedWith) -> Instrument:
    """What a dataset was recorded with, as its kind's own model."""
    return stored_instrument(recorded.kind, recorded.content)


def recorded_with_of(dataset: Recorded) -> models.RecordedWith | None:
    """What a dataset was recorded with; None when nobody said."""
    return getattr(dataset, "recorded_with", None)


def recording_of(dataset: Recorded) -> models.Recording | None:
    """A dataset's recording; None when nobody said anything of it."""
    return getattr(dataset, "recording", None)


def _of(dataset: Recorded) -> dict[str, Any]:
    """The column that says what a row is of."""
    return {"table" if isinstance(dataset, models.TableDataset) else "dataset": dataset}


def _measured(dataset: Recorded) -> frozenset[str]:
    """The axes whose values are no positions to count through. An array has none."""
    if isinstance(dataset, models.TableDataset):
        return dataset.measured_axis_names
    return frozenset()


# ---- Storing ----


def assert_acquired(dataset: Recorded) -> None:
    """Refuse data computed from other data: its source says what recorded it."""
    if dataset.key not in (derivation_key.ROOT, derivation_key.PENDING):
        raise ValueError(
            f"'{dataset.name}' was computed from other data: say how it was recorded on what it was computed from."
        )


def record(
    organization: "Organization",
    dataset: Recorded,
    *,
    recorded_with: Instrument | None = None,
    recording: AnyBlock | None = None,
    started_at: datetime.datetime | None = None,
    ended_at: datetime.datetime | None = None,
    stated: list[Claim] | None = None,
) -> None:
    """Store what is said of how a dataset was recorded. Each replaces what was said before, whole; None leaves it."""
    said = {
        "root": None if recording is None else _dump(recording),
        "started_at": started_at,
        "ended_at": ended_at,
        "stated": None if stated is None else [_dump(claim) for claim in stated],
    }
    said = {name: value for name, value in said.items() if value is not None}
    if recorded_with is None and not said:
        return
    assert_acquired(dataset)
    with transaction.atomic():
        if recorded_with is not None:
            _record_with(organization, dataset, recorded_with)
        row = models.Recording.objects.select_for_update().filter(
            **_of(dataset)
        ).first() or models.Recording(stated=[])
        for name, value in _of(dataset).items():
            setattr(row, name, value)  # which is also what the dataset now reads
        for name, value in said.items():
            setattr(row, name, value)
        if row.started_at and row.ended_at and row.ended_at < row.started_at:
            raise ValueError("`endedAt` is not before `startedAt`.")
        can = recorded_with.choices() if recorded_with is not None else {}
        lookups = _check(organization, dataset, row, can)
        row.save()
        models.RecordingLookup.objects.filter(recording=row).delete()
        models.RecordingLookup.objects.bulk_create(
            models.RecordingLookup(recording=row, dataset=held) for held in lookups
        )
    derived.request(dataset)


def _record_with(
    organization: "Organization", dataset: Recorded, instrument: Instrument
) -> None:
    """Store the parts a dataset was recorded with, and their connections."""
    axes = dataset.extent
    for axis in instrument.axes():
        if axis not in axes:
            raise ValueError(
                f"`recordedWith` names axis {axis!r}, but '{dataset.name}' has {list(axes)}."
            )
    held, parts = instrument.held, []
    if isinstance(instrument, LightPathInstrument):
        _only_what_was_there(instrument.light_path)
        held, parts = light_path_logic.register_parts(
            organization, instrument.light_path
        )
    row, _ = models.RecordedWith.objects.update_or_create(
        **_of(dataset),
        defaults={"kind": instrument.held_as.value, "content": _dump(held)},
    )
    row.parts.set(parts)
    for name, value in _of(dataset).items():
        setattr(row, name, value)


def _only_what_was_there(path: LightPathModel) -> None:
    """Refuse a setting, what came of one, or what the sample is, among the parts."""
    if path.stated:
        raise ValueError(
            "The light path has something `stated`, but `recordedWith` only says what was there: a PIXEL_SIZE or a PINHOLE_AIRY is `stated` on a HOLD or a READ of the `recording`, or on all of it."
        )
    for element in path.walk():
        if isinstance(element, Sample) and (element.label or element.identifiers):
            raise ValueError(
                f"The sample {element.id!r} is where the light went, not what it was: that is said by what `measures` the dataset."
            )
        if getattr(element, "config", None) is not None:
            raise ValueError(
                f"Element {element.id!r} has a `config`, but `recordedWith` only says what was there: say how it was set in the `recording`."
            )
    for edge in path.edges:
        for name in ("incidence", "thickness", "field"):
            if getattr(edge, name) is not None:
                raise ValueError(
                    f"The edge {edge.source} -> {edge.target} has a `{name}`, but `recordedWith` only says what was there: what the machine says the light did at the sample is `stated`."
                )


def _check(
    organization: "Organization",
    dataset: Recorded,
    row: models.Recording,
    can: Mapping[str, Mapping[str, frozenset[str]]],
) -> list[models.ArrayDataset]:
    """Hold everything said of a dataset together; the datasets its values are read from.

    `can` is what was sent of what settings may name. What a part says by itself refuses
    nothing: others share it, and somebody may still correct it.
    """
    recorded = recorded_with_of(dataset)
    instrument = None if recorded is None else instrument_of(recorded)
    kinds = dict(instrument.named()) if instrument else {}
    extent, measured = dataset.extent, _measured(dataset)
    claims = [Claim.model_validate(claim) for claim in row.stated]
    for claim in claims:
        if follows := measured.intersection(claim.value.follows()):
            raise ValueError(
                f"What is `stated` follows {min(follows)!r}, but its values are measured and no positions."
            )
    found: list[tuple[LookupValue, Extent]] = list(check_claims(claims, kinds, extent))
    if row.root is not None:
        if instrument is None:
            raise ValueError(
                f"Nobody said what '{dataset.name}' was recorded with: a `recording` is about the parts of its `recordedWith`."
            )
        root = stored_block(row.root)
        placed = place(root, extent)
        check_measured(placed, measured)
        found += check_blocks(
            placed,
            extent,
            kinds,
            {**instrument.choices(), **can},
            instrument.listening(),
            instrument.refuse,
            claims,
        )
        held = _look_up(organization, dataset, found)
        row.root = _dump(root)  # its lookups know their axes now
    else:
        held = _look_up(organization, dataset, found)
    row.stated = [_dump(claim) for claim in claims]
    return held


def _look_up(
    organization: "Organization",
    dataset: Recorded,
    lookups: Iterable[tuple[LookupValue, Extent]],
) -> list[models.ArrayDataset]:
    """The datasets values are read from, each held against the axes it follows."""
    found: dict[str, models.ArrayDataset] = {}
    for lookup, extent in lookups:
        held = found.get(lookup.dataset) or (
            models.ArrayDataset.objects.filter(
                organization=organization,
                pk=lookup.dataset if lookup.dataset.isdigit() else None,
            ).first()
        )
        if held is None:
            raise ValueError(f"There is no array dataset {lookup.dataset}.")
        if held == dataset:
            raise ValueError("A dataset cannot be looked up in itself.")
        for axis, positions in held.extent.items():
            have = "no such axis"
            if axis in extent:
                ends = not endless(extent[axis])
                have = len(extent[axis]) if ends else "no known end"
            if have != len(positions):
                raise ValueError(
                    f"'{held.name}' has {len(positions)} positions along {axis!r}, but where it is read '{dataset.name}' has {have}: a lookup has the axes it follows, by name and size."
                )
        lookup.along = list(held.extent)
        found[lookup.dataset] = held
    return list(found.values())


def _dump(value: Any) -> dict[str, Any]:  # noqa: ANN401 -- any stored model
    return value.model_dump(mode="json", exclude_none=True)


# ---- Reading ----


def blocks_of(recording: models.Recording) -> list[Placed]:
    """A recording's blocks, as listed; none when only its times or claims are known."""
    if recording.root is None:
        return []
    return place(stored_block(recording.root), recording.container.extent)


def claims_of(recording: models.Recording) -> list[Claim]:
    """What the machine stated."""
    return [Claim.model_validate(claim) for claim in recording.stated]


def _position(
    dataset: Recorded, placed: list[Placed], at: Mapping[str, int]
) -> dict[str, int]:
    """A position, held against the axes there are and the named loops of the recording."""
    extent = dict(dataset.extent)
    for here in placed:
        if isinstance(here.block, Loop) and here.block.name and here.block.times:
            extent.setdefault(here.block.name, range(here.block.times))
    for here in placed:
        if isinstance(here.block, Reconstruction):
            for raw in here.block.axes:
                # Another reconstruction may have read more under the same name.
                known = max(raw.size or 0, len(extent.get(raw.name, ())))
                extent[raw.name] = range(known)
    measured = _measured(dataset)
    for axis, index in at.items():
        if axis in measured:
            raise ValueError(
                f"The values of {axis!r} in '{dataset.name}' are measured and no positions: a row says when or where it was itself."
            )
        if axis in extent and not extent[axis]:
            raise ValueError(f"Nobody said how many {axis!r} there were.")
        if axis not in extent:
            raise ValueError(f"'{dataset.name}' has no axis {axis!r}: {list(extent)}.")
        if index not in extent[axis]:
            raise ValueError(
                f"'{dataset.name}' has {positions_there(extent[axis])} along {axis!r}, not {index}."
            )
    return dict(at)


def readouts_at(
    recording: models.Recording, at: Mapping[str, int]
) -> tuple[list[Placed], list[Readout]]:
    """The recording's blocks, and every read that made one position."""
    dataset, placed = recording.container, blocks_of(recording)
    position = _position(dataset, placed, at)
    recorded = recorded_with_of(dataset)
    centred = recorded is not None and instrument_of(recorded).centred
    return placed, readouts(
        placed,
        position,
        dataset.extent,
        centred=centred,
        stated=claims_of(recording),
    )


def recorded_path(recorded: models.RecordedWith) -> LightPathModel | None:
    """Everything the light could meet, and what it is sold as. None: no light path recorded it."""
    instrument = instrument_of(recorded)
    if not isinstance(instrument, LightPathInstrument):
        return None
    path, parts = instrument.light_path, light_path_logic.parts_of(recorded)
    for element in path.walk():
        light_path_logic.fill(element, parts)
    return path


def lit_path(
    path: LightPathModel, placed: Iterable[Placed], readout: Readout
) -> LightPathModel | None:
    """What the light met on its way to one read, each piece as it was set there."""
    shining = [one for one in readout.held if one.in_effect and one.gives_light]
    earlier: list[HeldPart] = []
    if not shining:
        # A flash, and then the read: what it lit was still glowing.
        earlier = [
            one
            for one in readout.held
            if one.relation is HeldRelation.BEFORE and one.gives_light
        ]
    in_effect = [one for one in readout.held if one.in_effect] + earlier
    perhaps = {
        one.part
        for one in readout.held
        if one.relation is HeldRelation.PARALLEL and one.gives_light
    }
    lit = {one.part for one in shining + earlier}
    #: Said to have given light somewhere, and so dark where it is not said to.
    sources = {
        settings.part
        for here in placed
        if isinstance(here.block, Hold) and not here.described
        for settings in here.block.settings
        if settings.gives_light()
    }

    answers: dict[str, dict[str, Answer]] = {}
    roles: dict[str, LightRole] = {}
    for one in in_effect:
        mine = answers.setdefault(one.part, {})
        for name, answer in one.settings.items():
            mine.setdefault(name, answer)
        if one.role is not None and one.part in lit:
            roles.setdefault(one.part, LightRole(one.role.value))

    settled: dict[str, Settled] = {}
    for element in path.walk():
        if element.kind is PathElementKind.SAMPLE:
            continue  # where the light went, and no part of the instrument
        kind = SettingsKind(element.kind.value)
        settled[element.id] = own = settle(kind, answers.get(element.id, {}))
        if kind in SOURCES and element.id in sources:
            own.on = element.id in lit or (None if element.id in perhaps else False)
        only = only_mode(getattr(getattr(element, "nominal", None), "modes", None))
        if only is not None:
            own.config.setdefault(MODE, only.value)  # it can do no other
        exposure = readout.duration and readout.duration.scalar
        if (
            element.id == readout.part
            and element.kind is PathElementKind.CCD
            and exposure
        ):
            own.config["exposure"] = exposure.spelled()
    path = path.model_copy(update={"stated": [*_calibrated(readout)]})
    lit = path_at(path, settled, readout.part, roles)
    if lit is not None:
        lit.assume(_assumed(answers, readout))
    return lit


def _assumed(
    answers: Mapping[str, Mapping[str, Answer]], readout: Readout
) -> Iterator[tuple[str, str, str]]:
    """What a path is calculated with that was only assumed: of which part, what, and why."""
    said = [
        (part, name, one) for part in answers for name, one in answers[part].items()
    ]
    said += [
        (one.part or readout.part or "", one.kind.value, one.answer)
        for one in readout.stated
        if one.in_effect
    ]
    for part, name, answer in said:
        if answer.known_by is KnownBy.ASSUMED:
            yield part, name, answer.reason or ""


def _calibrated(readout: Readout) -> Iterator[StatedPixelSize | StatedPinhole]:
    """What was stated that the path can be calculated to."""
    for one in readout.stated:
        said, part = one.answer.scalar, one.part
        if not one.in_effect or said is None or said.number is None:
            continue
        if one.kind is ClaimKind.PIXEL_SIZE and (part or readout.part):
            measured = one.answer.known_by is KnownBy.MEASURED
            yield StatedPixelSize(
                detector=part or readout.part,  # pyright: ignore[reportArgumentType]
                x=said.spelled(),  # pyright: ignore[reportArgumentType]
                trust=StatedTrust.OVERRIDE if measured else StatedTrust.SUGGESTION,
            )
        elif one.kind is ClaimKind.PINHOLE_AIRY and part:
            yield StatedPinhole(pinhole=part, airy=said.number)
