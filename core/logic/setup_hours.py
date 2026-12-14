"""A setup's weekly hours: read on its own wall clock, in an IANA zone."""

import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as e:
        raise ValueError(
            f"No time zone '{name}': name an IANA zone, e.g. 'Europe/Berlin'"
        ) from e


def checked_weekly(weekly: list[dict]) -> list[dict]:
    """Weekly hours, checked: a weekday 0 (Monday) to 6, opening before closing ('00:00' closes at midnight)."""
    rows = []
    for row in weekly:
        weekday = row["weekday"]
        if not 0 <= weekday <= 6:
            raise ValueError(f"A weekday is 0 (Monday) to 6 (Sunday), not {weekday}")
        try:
            opens = datetime.time.fromisoformat(row["opens"])
            closes = datetime.time.fromisoformat(row["closes"])
        except ValueError as e:
            raise ValueError(f"Give hours as 'HH:MM': {e}") from e
        if closes != datetime.time(0) and closes <= opens:
            raise ValueError(
                f"Day {weekday} closes at {row['closes']}, before it opens at {row['opens']}"
            )
        rows.append(
            {
                "weekday": weekday,
                "opens": opens.strftime("%H:%M"),
                "closes": closes.strftime("%H:%M"),
            }
        )
    return sorted(rows, key=lambda r: (r["weekday"], r["opens"]))
