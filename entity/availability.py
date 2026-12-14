"""When a setup is open, what keeps it busy, and what is left: the calendar a plan is booked against."""

import dataclasses
import datetime

from django.db.models import Q

from core import models as core_models
from core.logic.setup_hours import zone
from entity import enums, models

PLANNED = enums.PlanStatusChoices.PLANNED.value
#: How long a plan or event without an end (or a protocol duration) keeps its setup.
BOOKED = datetime.timedelta(hours=1)
#: How far back an endless plan or event is looked for: one longer than this is cut short.
LOOKBACK = datetime.timedelta(days=1)
#: The widest window a schedule is asked for.
WIDEST = datetime.timedelta(days=92)

Window = tuple[datetime.datetime, datetime.datetime]


@dataclasses.dataclass(frozen=True)
class Busy:
    start: datetime.datetime
    end: datetime.datetime
    plan: models.PlannedEvent | None = None
    event: models.Event | None = None
    block: core_models.SetupBlock | None = None


def booked_until(
    start: datetime.datetime,
    end: datetime.datetime | None,
    protocol: models.Protocol | None,
) -> datetime.datetime:
    """When something on a setup frees it: its end, else its protocol's duration, else an hour."""
    if end is not None:
        return end
    return start + (protocol.duration if protocol and protocol.duration else BOOKED)


def merged(windows: list[Window]) -> list[Window]:
    out: list[Window] = []
    for start, end in sorted(windows):
        if out and start <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def open_windows(
    setup: core_models.Setup, start: datetime.datetime, end: datetime.datetime
) -> list[Window]:
    """When the setup is open within [start, end): all of it without hours, else its weekly hours on its own clock."""
    hours = core_models.SetupHours.objects.filter(setup=setup).first()
    if hours is None:
        return [(start, end)]
    tz = zone(hours.timezone)
    windows: list[Window] = []
    day = start.astimezone(tz).date() - datetime.timedelta(days=1)
    while day <= end.astimezone(tz).date():
        for row in hours.weekly:
            if row["weekday"] != day.weekday():
                continue
            opens = datetime.datetime.combine(
                day, datetime.time.fromisoformat(row["opens"]), tz
            )
            closes_at = datetime.time.fromisoformat(row["closes"])
            closes = datetime.datetime.combine(
                day + datetime.timedelta(days=1)
                if closes_at == datetime.time(0)
                else day,
                closes_at,
                tz,
            )
            lo, hi = max(opens, start), min(closes, end)
            if lo < hi:
                windows.append(
                    (lo.astimezone(datetime.UTC), hi.astimezone(datetime.UTC))
                )
        day += datetime.timedelta(days=1)
    return merged(windows)


def _overlapping(start: datetime.datetime, end: datetime.datetime) -> Q:
    return Q(start__lt=end) & (
        Q(end__gt=start) | Q(end__isnull=True, start__gt=start - LOOKBACK)
    )


def busy(
    setup: core_models.Setup,
    start: datetime.datetime,
    end: datetime.datetime,
    *,
    without: models.PlannedEvent | None = None,
) -> list[Busy]:
    """What keeps the setup busy within [start, end): open plans booked on it, events recorded on it, and its blocks."""
    found: list[Busy] = []
    plans = models.PlannedEvent.objects.filter(
        _overlapping(start, end), setup=setup, status=PLANNED
    ).select_related("protocol")
    if without is not None:
        plans = plans.exclude(pk=without.pk)
    for plan in plans:
        until = booked_until(plan.start, plan.end, plan.protocol)
        if until > start:
            found.append(Busy(plan.start, until, plan=plan))
    events = models.Event.objects.filter(
        _overlapping(start, end), setup=setup
    ).select_related("protocol")
    for event in events:
        until = booked_until(event.start, event.end, event.protocol)
        if until > start:
            found.append(Busy(event.start, until, event=event))
    blocks = core_models.SetupBlock.objects.filter(
        setup=setup, start__lt=end, end__gt=start
    )
    found += [Busy(block.start, block.end, block=block) for block in blocks]
    return sorted(found, key=lambda b: (b.start, b.end))


def free(
    windows: list[Window], taken: list[Busy], minimum: datetime.timedelta | None = None
) -> list[Window]:
    """The open windows less everything busy, each at least ``minimum`` long."""
    gaps: list[Window] = []
    occupied = merged([(b.start, b.end) for b in taken])
    for lo, hi in windows:
        cursor = lo
        for start, end in occupied:
            if end <= cursor or start >= hi:
                continue
            if start > cursor:
                gaps.append((cursor, start))
            cursor = max(cursor, end)
        if cursor < hi:
            gaps.append((cursor, hi))
    return [g for g in gaps if minimum is None or g[1] - g[0] >= minimum]


def bounded(start: datetime.datetime, end: datetime.datetime) -> None:
    if end <= start:
        raise ValueError("A schedule ends after it starts")
    if end - start > WIDEST:
        raise ValueError(f"Ask for at most {WIDEST.days} days at a time")


# --- a plan against its setup ---------------------------------------------------------------


def plan_window(plan: models.PlannedEvent) -> Window:
    return plan.start, booked_until(plan.start, plan.end, plan.protocol)


def plan_busy(plan: models.PlannedEvent) -> list[Busy]:
    """What else keeps its setup busy while it is booked; nothing without a setup."""
    if plan.setup is None:
        return []
    start, end = plan_window(plan)
    return busy(plan.setup, start, end, without=plan)


def outside_hours(plan: models.PlannedEvent) -> bool:
    """Booked on a setup at a time it is not open."""
    if plan.setup is None:
        return False
    start, end = plan_window(plan)
    return not any(
        lo <= start and end <= hi for lo, hi in open_windows(plan.setup, start, end)
    )
