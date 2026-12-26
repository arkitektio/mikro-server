"""What a dataset was recorded with, and its recording: stored once, read anywhere.

Its instrument has the parts, and everything that could go between them. The recording says what was held, repeated and read, each value over the dataset's axes. What
held at one position, and which way the light went there, is worked out on reading
(:mod:`recordkit.reading`, :mod:`recordkit.route`).
"""

import datetime
from collections.abc import Iterable, Iterator, Mapping
from typing import TYPE_CHECKING, Any

from django.db import transaction

from core import derived, models
from core.logic import derivation_key, recording_search
from core.logic import light_path as light_path_logic
from devicekit.models import only_mode
from optikit.path import (
    LightPathModel,
    LightRole,
    PathElementKind,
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
from recordkit.instrument import (
    InstrumentModel,
    RecordedWith,
    is_stored,
    path_kind,
    stored_instrument,
)
from recordkit.parts import Kind
from recordkit.reading import (
    HeldPart,
    HeldRelation,
    Readout,
    every_readout,
    readouts,
)
from recordkit.route import path_at
from recordkit.settings import MODE, SOURCES, Settled, settle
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
    from django.contrib.auth.models import AbstractBaseUser

#: What an instrument makes: an array, or a table with a row per event.
Recorded = models.ArrayDataset | models.TableDataset


def recording_of(dataset: Recorded) -> models.Recording | None:
    """A dataset's recording; None when nobody said anything of it."""
    return getattr(dataset, "recording", None)


def recorded_with_of(dataset: Recorded) -> models.Instrument | None:
    """What a dataset was recorded with; None when nobody said."""
    recording = recording_of(dataset)
    return None if recording is None else recording.instrument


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
    recorded_with: RecordedWith | None = None,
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
        row = models.Recording.objects.select_for_update().filter(
            **_of(dataset)
        ).first() or models.Recording(stated=[])
        for name, value in _of(dataset).items():
            setattr(row, name, value)  # which is also what the dataset now reads
        instrument = None
        if recorded_with is not None:
            row.instrument, instrument = _instrument(
                organization, recorded_with, getattr(dataset, "creator", None)
            )
        for name, value in said.items():
            setattr(row, name, value)
        if row.started_at and row.ended_at and row.ended_at < row.started_at:
            raise ValueError("`endedAt` is not before `startedAt`.")
        lookups = _check(organization, dataset, row, instrument)
        row.save()
        models.RecordingLookup.objects.filter(recording=row).delete()
        models.RecordingLookup.objects.bulk_create(
            models.RecordingLookup(recording=row, dataset=held) for held in lookups
        )
        index(row)
    derived.request(dataset)


def _instrument(
    organization: "Organization",
    recorded_with: RecordedWith,
    creator: "AbstractBaseUser | None",
) -> tuple[models.Instrument, InstrumentModel]:
    """The stored instrument that was said to have recorded it, and as it was sent."""
    made_of = recorded_with.made_of
    if made_of is not None:
        row = light_path_logic.store_instrument(organization, made_of, creator)
        return row, made_of
    named = recorded_with.instrument or ""
    row = models.Instrument.objects.filter(
        organization=organization, pk=named if named.isdigit() else None
    ).first()
    if row is None:
        raise ValueError(f"There is no instrument {named}.")
    if not is_stored(row.graph):
        raise ValueError(
            f"Instrument {named} is of the older sort that a state names: say what recorded this in `elements` and `edges`."
        )
    return row, stored_instrument(row.graph)


def _check(
    organization: "Organization",
    dataset: Recorded,
    row: models.Recording,
    instrument: InstrumentModel | None,
) -> list[models.ArrayDataset]:
    """Hold everything said of a dataset together; the datasets its values are read from.

    `instrument` is what was sent. One that is stored left what its parts are sold as to them, and
    that refuses nothing: others share a part, and somebody may still correct it.
    """
    if instrument is None and row.instrument is not None:
        instrument = stored_instrument(row.instrument.graph)
    kinds = instrument.named() if instrument else {}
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
            instrument.choices(),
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
    placed = place(stored_block(recording.root), recording.container.extent)
    if recording.instrument is None:
        return placed
    return stored_instrument(recording.instrument.graph).centre(placed)


def claims_of(recording: models.Recording) -> list[Claim]:
    """What the machine stated."""
    return [Claim.model_validate(claim) for claim in recording.stated]


def index(recording: models.Recording) -> None:
    """Write what a recording is searched by, from what it says."""
    recording_search.index(recording, blocks_of(recording), claims_of(recording))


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
    return placed, readouts(
        placed,
        position,
        dataset.extent,
        stated=claims_of(recording),
    )


def span_at(
    anchor: models.CoordinateAnchor,
) -> tuple[datetime.datetime | None, datetime.datetime | None]:
    """When what an anchor pins was recorded: its own reads' span where that is known, else the whole recording's."""
    dataset = anchor.container
    recording = getattr(dataset, "recording", None)
    if recording is None or recording.started_at is None:
        return None, None
    started = recording.started_at
    if not isinstance(dataset, models.ArrayDataset):
        return started, recording.ended_at
    whole = dataset.acquisition_start or started, dataset.acquisition_end
    if not anchor.coordinates:
        return whole
    try:
        _, reads = readouts_at(recording, anchor.coordinates)
    except ValueError:
        return whole  # a position the recording does not know of
    if not reads or any(read.start is None for read in reads):
        return whole  # it did not say when, or an axis left open decides it
    ends = [read.start if read.end is None else read.end for read in reads]
    return (
        started + datetime.timedelta(seconds=min(read.start for read in reads)),  # pyright: ignore[reportArgumentType]
        started + datetime.timedelta(seconds=max(ends)),  # pyright: ignore[reportArgumentType]
    )


#: The kind of part an element of a light path is.
_KIND = {
    PathElementKind(path_kind(kind)): kind
    for kind in Kind
    if path_kind(kind) in set(PathElementKind)
}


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
    blind = readout.part is not None and all(
        element.id != readout.part for element in path.walk()
    )
    if blind and not lit:
        return None  # read by a coil or an electrode, and no light was on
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
        kind = _KIND[element.kind]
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


def pulse_rate(recording: models.Recording) -> int | None:
    """How often the laser pulsed, canonical: as it was set, else as it is sold.

    None when nobody said, and when there is no one answer: lasers that were on pulsed
    differently, or one was changed on the way.
    """
    path = recording.instrument and light_path_logic.read_path(recording.instrument)
    if path is None:
        return None
    placed = blocks_of(recording)
    reads = [
        *every_readout(placed, recording.container.extent, stated=claims_of(recording))
    ]
    rates: set[int] = set()
    # Nobody said what was read: the lasers there were.
    for readout in reads or [None]:
        lit = path if readout is None else lit_path(path, placed, readout)
        on = {
            held.part
            for held in ([] if readout is None else readout.held)
            if held.in_effect and held.gives_light
        }
        for source in [] if lit is None else lit.walk():
            if source.kind is not PathElementKind.LASER:
                continue
            if on and source.id not in on:
                continue  # nobody said it was on, and of another they did
            rate = source.config and source.config.repetition_rate
            if rate is None and readout is not None and _set_so(readout, source.id):
                return None
            rate = rate or (source.nominal and source.nominal.repetition_rate)
            if rate is not None:
                rates.add(rate)
    return rates.pop() if len(rates) == 1 else None


def _set_so(readout: Readout, part: str) -> bool:
    """Whether a laser's pulse rate was set, though to no one value for the whole read."""
    return any(
        held.part == part and "repetition_rate" in held.settings
        for held in readout.held
    )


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
