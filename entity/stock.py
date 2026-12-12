"""How much is probably left of a QUANTIFIED entity: its last stock check, or its starting amount, less the uses recorded since."""

import dataclasses
import datetime

from django.db.models import F
from django.db.models.functions import Coalesce

from entity import models
from entity.logic import same_unit
from kanne_server.registry import get_registry
from kanne_server.scalars import normalize_compact_units

QUANTIFIED = "QUANTIFIED"


def counted(kind: models.EntityKind) -> tuple[str, str] | None:
    """(column, unit) a kind counts each one's amount in; None, it is not QUANTIFIED."""
    column = (
        models.KindBehaviour.objects.filter(kind=kind, type=QUANTIFIED)
        .values_list("attribute", flat=True)
        .first()
    )
    if column is None:
        return None
    spec = next((a for a in kind.attributes if a["key"] == column), None)
    if spec is None or spec.get("unit") is None:
        return None
    return column, spec["unit"]


def in_kind_unit(kind: models.EntityKind, amount: tuple[float, str]) -> float:
    """An amount in the unit its kind counts in; refused for a kind not QUANTIFIED, or another dimension."""
    value, unit = amount
    found = counted(kind)
    if found is None:
        raise ValueError(
            f"{kind.key} is not counted: give it a QUANTIFIED behaviour to record amounts"
        )
    _, kind_unit = found
    if same_unit(unit, kind_unit):
        return value
    ureg = get_registry()
    try:
        quantity = ureg.Quantity(value, normalize_compact_units(unit))
        return float(quantity.to(normalize_compact_units(kind_unit)).magnitude)
    except Exception as exc:  # noqa: BLE001 - pint raises various types
        raise ValueError(
            f"{kind.key} is counted in {kind_unit}: {value} {unit} is not an amount of it"
        ) from exc


@dataclasses.dataclass
class Stock:
    unit: str
    amount: float | None
    since: datetime.datetime
    since_check: bool
    used: float
    uses: int
    uncounted_uses: int

    @property
    def leftover(self) -> float | None:
        return None if self.amount is None else self.amount - self.used


def stock_of(entity: models.Entity) -> Stock | None:
    """Its last check (else its starting amount), less what each use since says it took; None, its kind is not counted."""
    found = counted(entity.kind)
    if found is None:
        return None
    column, unit = found
    check = (
        models.StockCheck.objects.filter(entity=entity).order_by("-at", "-pk").first()
    )
    if check is not None:
        amount, since, since_check = check.amount, check.at, True
    else:
        start = (entity.attributes or {}).get(column)
        amount = float(start) if isinstance(start, int | float) else None
        since, since_check = entity.created_at, False
    uses = models.Participant.objects.filter(entity=entity).exclude(direction="OUT")
    if since_check:  # without one, every use drew from the starting amount
        uses = uses.annotate(
            at=Coalesce(F("event__start"), F("event__created_at"))
        ).filter(at__gte=since)
    taken = list(uses.values_list("amount", flat=True))
    return Stock(
        unit=unit,
        amount=amount,
        since=since,
        since_check=since_check,
        used=sum(a for a in taken if a is not None),
        uses=len(taken),
        uncounted_uses=sum(1 for a in taken if a is None),
    )


def record_check(
    entity: models.Entity,
    amount: tuple[float, str],
    *,
    at: datetime.datetime,
    note: str | None,
    creator: object,
) -> models.StockCheck:
    """What someone found there: the baseline later uses draw from."""
    return models.StockCheck.objects.create(
        organization_id=entity.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
        entity=entity,
        amount=in_kind_unit(entity.kind, amount),
        at=at,
        note=(note or "").strip() or None,
        creator=creator,
    )
