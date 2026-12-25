"""Datasets by how they were recorded: the flat list beside each recording, written and searched.

What is in the list, and by which rules, is :mod:`recordkit.search`. A recording's rows are written
with it, in the same transaction. What a part is sold as is the part's and can be corrected later,
so whoever corrects one calls :func:`refresh_nominal`.
"""

from collections.abc import Iterable, Iterator

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet

from core import models
from core.logic import light_path as light_path_logic
from core.logic.instrument import part_instruments
from kanne_server import scalars
from recordkit.blocks import Placed
from recordkit.claims import CLAIMS, Claim
from recordkit.filter_inputs import (
    ClaimSought,
    NamedSought,
    PartSought,
    RangeSought,
    ReadSought,
)
from recordkit.instrument import InstrumentModel, is_stored, stored_instrument
from recordkit.search import (
    DURATION,
    READ,
    Found,
    claimed,
    in_base_units,
    named,
    searched,
    sold,
)
from recordkit.values import Scalar, Takes

_BATCH = 2000


# ---- Writing ----


def completed(row: models.Instrument) -> InstrumentModel:
    """An instrument, each of its parts with what it is sold as."""
    instrument = stored_instrument(row.graph)
    parts = light_path_logic.parts_of(row)
    for element in instrument.elements:
        light_path_logic.fill(element, parts)
    return instrument


def index(
    recording: models.Recording, placed: list[Placed], claims: list[Claim]
) -> None:
    """Write what a recording is found by, in place of what it was. Its blocks and claims are given."""
    row = recording.instrument
    instrument = completed(row) if row is not None and is_stored(row.graph) else None
    found = searched(placed, instrument, recording.container.extent, claims)
    with transaction.atomic():
        recording.found_by.all().delete()  # pyright: ignore[reportAttributeAccessIssue]
        _write((recording.pk, one) for one in sorted(found, key=str))


def _write(found: Iterable[tuple[int, Found]]) -> None:
    models.RecordedValue.objects.bulk_create(
        (
            models.RecordedValue(
                recording_id=recording,
                read=one.read,
                part=one.part,
                name=one.name,
                low=one.low,
                high=one.high,
                text=one.text,
                nominal=one.nominal,
            )
            for recording, one in found
        ),
        batch_size=_BATCH,
    )


@transaction.atomic
def refresh_nominal(parts: Iterable[models.Part]) -> None:
    """What these parts are sold as has changed: write it anew for all that was recorded with them."""
    instruments = {row.pk: row for part in parts for row in part_instruments(part)}
    for row in instruments.values():
        if not is_stored(row.graph) or not row.recordings.exists():  # pyright: ignore[reportAttributeAccessIssue]
            continue
        rows = models.RecordedValue.objects.filter(recording__instrument=row)
        rows.filter(nominal=True).delete()
        _write(_sold_in(rows, completed(row)))


def _sold_in(
    rows: "QuerySet[models.RecordedValue]", instrument: InstrumentModel
) -> Iterator[tuple[int, Found]]:
    """What the parts of an instrument are sold as, for each read they were there for."""
    there: dict[tuple[int, int, str], set[str]] = {}
    for recording, read, part, name in rows.exclude(part="").values_list(
        "recording_id", "read", "part", "name"
    ):
        there.setdefault((recording, read, part), set()).add(name.partition(".")[2])
    for (recording, read, part), said in there.items():
        element = instrument.by_id.get(part)
        if (
            element is not None and "" in said
        ):  # a claim alone does not say it was there
            for one in sold(read, element, said):
                yield recording, one


# ---- Searching ----

#: Of a number that was calculated, the last digits say nothing.
_SLACK = 1e-9


def recorded_with(sought: ReadSought) -> "QuerySet[models.Recording]":
    """The recordings with a read of which everything that is sought is true."""
    reads = models.RecordedValue.objects.filter(name=READ)
    for part in sought.parts:
        reads = reads.filter(_a_part(part))
    for part in sought.without:
        reads = reads.filter(~_a_part(part))
    for claim in sought.stated:
        takes = CLAIMS[claim.kind]
        called = claimed(claim.kind, claim.name)
        reads = reads.filter(_in_read(_value(called, takes, _asked(claim))))
    if sought.duration is not None:
        lasted = Takes(quantity=scalars.Duration)
        reads = reads.filter(_in_read(_value(DURATION, lasted, sought.duration)))
    return models.Recording.objects.filter(pk__in=reads.values("recording"))


def _in_read(condition: Q) -> Exists:
    return Exists(
        models.RecordedValue.objects.filter(
            condition, recording=OuterRef("recording"), read=OuterRef("read")
        )
    )


def _a_part(part: PartSought) -> Exists:
    """That one part was there of which all of it is true."""
    kind = part.about.value
    conditions = [
        _value(f"{kind}.{name}", takes, value) for name, takes, value in part.sought()
    ]
    conditions += [
        _value(f"{kind}.{named(one.name)}", Takes(anything=True), _asked(one))
        for one in part.named
    ]
    first, *others = conditions or [Q(name=kind)]
    rows = models.RecordedValue.objects.filter(
        first, recording=OuterRef("recording"), read=OuterRef("read")
    )
    for other in others:
        rows = rows.filter(
            Exists(
                models.RecordedValue.objects.filter(
                    other,
                    recording=OuterRef("recording"),
                    read=OuterRef("read"),
                    part=OuterRef("part"),
                )
            )
        )
    return Exists(rows)


def _asked(one: ClaimSought | NamedSought) -> RangeSought | list[str] | bool | None:
    return next((v for v in (one.number, one.text, one.flag) if v is not None), None)


def _value(name: str, takes: Takes, sought: RangeSought | list[str] | bool | None) -> Q:
    """The rows with a value that is sought. None: that it was said at all."""
    called = Q(name=name)
    if sought is None:
        return called
    wrong = f"`{name}` takes {takes.says()}" if not takes.anything else ""
    if isinstance(sought, bool):
        if wrong and not takes.flag:
            raise ValueError(f"{wrong}: look for that, not for a flag.")
        return called & Q(text=str(sought).lower())
    if isinstance(sought, list):
        if wrong and not takes.text:
            raise ValueError(f"{wrong}: look for that, not for a text.")
        strangers = set(sought) - takes.choices if takes.choices else set()
        if strangers:
            raise ValueError(
                f"`{name}` is never {min(strangers)!r}, but one of {sorted(takes.choices or ())}."
            )
        any_ = Q(pk__in=[])
        for text in sought:
            any_ |= Q(text__iexact=text)
        return called & any_
    if takes.text or takes.flag:
        raise ValueError(f"{wrong}: look for that, not for a range.")
    return called & _overlaps(name, takes, sought)


def _overlaps(name: str, takes: Takes, sought: RangeSought) -> Q:
    ends, measuring = [], set[str | None]()
    for end in (sought.min, sought.max):
        number, unit = (None, None) if end is None else _number(name, takes, end)
        ends.append(number)
        if end is not None:
            measuring.add(unit)
    low, high = ends
    if len(measuring) > 1:
        raise ValueError(f"The ends of the range of `{name}` do not measure the same.")
    if low is not None and high is not None and low > high:
        raise ValueError(f"The `min` of `{name}` is above its `max`.")
    condition = Q()
    if low is not None:
        condition &= Q(high__gte=low - abs(low) * _SLACK)
    if high is not None:
        condition &= Q(low__lte=high + abs(high) * _SLACK)
    if takes.anything:
        (unit,) = measuring
        condition &= Q(text__isnull=True) if unit is None else Q(text=unit)
    return condition


def _number(name: str, takes: Takes, end: str | float) -> tuple[float, str | None]:
    """One end of a range in base units, and what it measures where the setting does not say."""
    if not isinstance(end, str):
        scalar = Scalar(number=float(end))
    else:
        try:
            struct = scalars.generic_quantity_struct(end)
        except ValueError as error:
            raise ValueError(f"`{name}` cannot be {end!r}: {error}") from error
        unit = struct["unit"]
        scalar = Scalar(
            number=struct["magnitude"], unit=None if unit == "dimensionless" else unit
        )
    if takes.anything:
        if scalar.unit is None:
            assert scalar.number is not None
            return scalar.number, None
        number, _, unit = in_base_units(str(end))
        assert number is not None
        return number, unit
    # A range may end where no setting can be: a share above 1.
    free = Takes(quantity=takes.quantity, like=takes.like, number=True)
    try:
        number = free.canonical(scalar)
    except ValueError as error:
        raise ValueError(f"`{name}` {error}.") from error
    assert number is not None
    return number, None
