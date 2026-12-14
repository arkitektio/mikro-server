"""Planned events: the lab calendar. A plan never counts as something that happened; recording its event does it."""

import dataclasses
import datetime
import uuid

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q, QuerySet
from kante.types import Info

from core import models as core_models
from core.creation import CreationContext
from core.scoping import get_for_org
from entity import availability, enums, logic, models

PLANNED = enums.PlanStatusChoices.PLANNED.value
DONE = enums.PlanStatusChoices.DONE.value


@dataclasses.dataclass(frozen=True)
class PlannedParticipantSpec:
    role: str
    entity: str | None = None
    kind: str | None = None
    count: int = 1


@dataclasses.dataclass(frozen=True)
class PlanSpec:
    category: str = logic.PROCEDURE
    protocol: str | None = None
    name: str | None = None
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None
    parameters: dict = dataclasses.field(default_factory=dict)
    setup: str | None = None
    assignee: str | None = None
    project: str | None = None
    note: str | None = None
    participants: tuple[PlannedParticipantSpec, ...] = ()
    after_plan: str | None = None
    after_event: str | None = None
    offset: datetime.timedelta | None = None


def _anchor_time(plan: models.PlannedEvent) -> datetime.datetime | None:
    """When what a plan follows begins: its event's start once done, else its own."""
    if plan.after_event is not None:
        return plan.after_event.start
    if plan.after_plan is not None:
        before = plan.after_plan
        done = before.event.start if before.event is not None else None
        return done or before.start
    return None


def _timed(plan: models.PlannedEvent) -> None:
    """Move a following plan to its anchor plus its offset, keeping its length."""
    anchor = _anchor_time(plan)
    if anchor is None:
        return
    length = plan.end - plan.start if plan.end and plan.start else None
    plan.start = anchor + (plan.offset or datetime.timedelta())
    plan.end = plan.start + length if length is not None else None


def reflow(plan: models.PlannedEvent) -> None:
    """Move the open plans that follow this one (and theirs) to its new time."""
    for follower in plan.followers.filter(status=PLANNED):  # pyright: ignore[reportAttributeAccessIssue]
        _timed(follower)
        follower.save(update_fields=["start", "end"])
        reflow(follower)


def _check_no_cycle(plan: models.PlannedEvent, after: models.PlannedEvent) -> None:
    seen = after
    while seen is not None:
        if seen.pk == plan.pk:
            raise ValueError("A plan cannot follow itself, even through others")
        seen = seen.after_plan


def _checked(info: Info, spec: PlanSpec) -> dict:
    """The plan's fields, checked: a procedure names a protocol, its roles and parameters are that protocol's."""
    recipe = (
        get_for_org(models.Protocol, info, pk=spec.protocol) if spec.protocol else None
    )
    if spec.category == logic.PROCEDURE and recipe is None:
        raise ValueError("A planned procedure names the protocol it will follow")
    if spec.category == logic.OCCURRENCE and recipe is not None:
        raise ValueError("An occurrence follows no protocol")
    if spec.category == logic.OCCURRENCE and not (spec.name or "").strip():
        raise ValueError("Name a planned occurrence: Birth, Weaning")
    parameters = (
        logic.checked_values(
            spec.parameters,
            logic.current_version(recipe).parameters,  # pyright: ignore[reportAttributeAccessIssue]
            f"Protocol '{recipe.name}'",
        )
        if recipe is not None
        else {}
    )
    if spec.parameters and recipe is None:
        raise ValueError("Parameters are checked against a `protocol`; name one")
    if recipe is not None and spec.category == logic.PROCEDURE:
        roles = logic.roles_of(logic.current_version(recipe).roles)  # pyright: ignore[reportAttributeAccessIssue]
        for p in spec.participants:
            if p.role not in roles:
                raise ValueError(
                    f"Protocol '{recipe.name}' has no role `{p.role}`; it has {sorted(roles)}"
                )
    if spec.after_plan and spec.after_event:
        raise ValueError("A plan follows one plan or one event, not both")
    if (spec.after_plan or spec.after_event) and spec.start is not None:
        raise ValueError(
            "A plan that follows another starts at it plus `offset`; leave `start` out"
        )
    if not (spec.after_plan or spec.after_event) and spec.start is None:
        raise ValueError("Say when: a `start`, or what it follows (`after`)")
    if spec.offset is not None and not (spec.after_plan or spec.after_event):
        raise ValueError("An `offset` counts from what a plan follows: name it")
    if spec.start and spec.end and spec.end < spec.start:
        raise ValueError("A plan ends after it starts")
    setup = get_for_org(core_models.Setup, info, pk=spec.setup) if spec.setup else None
    check_setup(recipe, setup)
    users = get_user_model().objects
    return dict(
        category=spec.category,
        protocol=recipe,
        name=(spec.name or "").strip() or None,
        start=spec.start,
        end=spec.end,
        parameters=parameters,
        setup=setup,
        assignee=users.get(pk=spec.assignee) if spec.assignee else None,
        project=get_for_org(models.Project, info, pk=spec.project)
        if spec.project
        else None,
        note=(spec.note or "").strip() or None,
        after_plan=get_for_org(models.PlannedEvent, info, pk=spec.after_plan)
        if spec.after_plan
        else None,
        after_event=get_for_org(models.Event, info, pk=spec.after_event)
        if spec.after_event
        else None,
        offset=spec.offset,
    )


def _participate(
    info: Info, plan: models.PlannedEvent, specs: tuple[PlannedParticipantSpec, ...]
) -> None:
    rows = []
    for p in specs:
        if (p.entity is None) == (p.kind is None):
            raise ValueError(
                f"`{p.role}`: name an entity that exists, or a kind still to be made"
            )
        if p.count < 1:
            raise ValueError(f"`{p.role}`: plan at least one")
        rows.append(
            models.PlannedParticipant(
                organization_id=plan.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
                plan=plan,
                role=p.role,
                entity=get_for_org(models.Entity, info, pk=p.entity)
                if p.entity
                else None,
                kind=get_for_org(models.EntityKind, info, pk=p.kind)
                if p.kind
                else None,
                count=p.count,
            )
        )
    models.PlannedParticipant.objects.bulk_create(rows)


def create_plans(
    info: Info,
    spec: PlanSpec,
    *,
    every: datetime.timedelta | None = None,
    count: int = 1,
) -> list[models.PlannedEvent]:
    """One plan, or (``every``, ``count``) a series of them, each on its own once made."""
    if count < 1 or count > 366:
        raise ValueError("A series has 1 to 366 plans")
    if count > 1 and every is None:
        raise ValueError("Say how often: `every`")
    ctx = CreationContext.from_info(info)
    fields = _checked(info, spec)
    series = uuid.uuid4() if count > 1 else None
    plans = []
    with transaction.atomic():
        for index in range(count):
            step = (every or datetime.timedelta()) * index
            plan = models.PlannedEvent(
                organization=ctx.organization,
                creator=ctx.user,
                series=series,
                **fields,
            )
            if plan.after_plan is not None or plan.after_event is not None:
                plan.offset = (plan.offset or datetime.timedelta()) + step
                _timed(plan)
                if plan.start is None:
                    raise ValueError("What it follows has no start yet: give it one")
            else:
                plan.start = fields["start"] + step
                plan.end = fields["end"] + step if fields["end"] else None
            if (
                plan.end is None
                and plan.protocol is not None
                and plan.protocol.duration
            ):
                plan.end = plan.start + plan.protocol.duration
            plan.save()
            _participate(info, plan, spec.participants)
            plans.append(plan)
    return plans


def update_plan(
    info: Info,
    plan_id: str,
    *,
    name: str | None = logic.KEEP,
    start: datetime.datetime | None = logic.KEEP,
    end: datetime.datetime | None = logic.KEEP,
    parameters: dict | None = logic.KEEP,
    setup: str | None = logic.KEEP,
    assignee: str | None = logic.KEEP,
    note: str | None = logic.KEEP,
    offset: datetime.timedelta | None = logic.KEEP,
    participants: tuple[PlannedParticipantSpec, ...] = logic.KEEP,
) -> models.PlannedEvent:
    """Edit an open plan; moving it moves the plans that follow it."""
    plan = get_for_org(models.PlannedEvent, info, pk=plan_id)
    if plan.status != PLANNED:
        raise ValueError(f"The plan is {str(plan.status).lower()}: open it again first")
    follows = plan.after_plan is not None or plan.after_event is not None
    with transaction.atomic():
        if name is not logic.KEEP:
            plan.name = (name or "").strip() or None
        if note is not logic.KEEP:
            plan.note = (note or "").strip() or None
        if parameters is not logic.KEEP:
            if plan.protocol is None and parameters:
                raise ValueError("Parameters are checked against a `protocol`")
            plan.parameters = (
                logic.checked_values(
                    parameters or {},
                    logic.current_version(plan.protocol).parameters,  # pyright: ignore[reportAttributeAccessIssue]
                    f"Protocol '{plan.protocol.name}'",
                )
                if plan.protocol is not None
                else {}
            )
        if setup is not logic.KEEP:
            plan.setup = (
                get_for_org(core_models.Setup, info, pk=setup) if setup else None
            )
            check_setup(plan.protocol, plan.setup)
        if assignee is not logic.KEEP:
            plan.assignee = (
                get_user_model().objects.get(pk=assignee) if assignee else None
            )
        if start is not logic.KEEP:
            if follows:
                raise ValueError(
                    "It follows another plan: move that one, or change `offset`"
                )
            length = plan.end - plan.start if plan.end else None
            plan.start = start
            if end is logic.KEEP and length is not None:
                plan.end = start + length  # pyright: ignore[reportOperatorIssue]
        if end is not logic.KEEP:
            plan.end = end
        if offset is not logic.KEEP:
            if not follows:
                raise ValueError("An `offset` counts from what a plan follows")
            plan.offset = offset
            _timed(plan)
        if plan.end is not None and plan.end < plan.start:
            raise ValueError("A plan ends after it starts")
        plan.save()
        if participants is not logic.KEEP:
            plan.participants.all().delete()  # pyright: ignore[reportAttributeAccessIssue]
            _participate(info, plan, participants)
        reflow(plan)
    return plan


def set_after(info: Info, plan_id: str, after: str | None) -> models.PlannedEvent:
    """Make a plan follow another (refusing a cycle), or nothing."""
    plan = get_for_org(models.PlannedEvent, info, pk=plan_id)
    with transaction.atomic():
        if after is None:
            plan.after_plan = plan.after_event = None
            plan.offset = None
        else:
            before = get_for_org(models.PlannedEvent, info, pk=after)
            _check_no_cycle(plan, before)
            plan.after_plan, plan.after_event = before, None
            _timed(plan)
        plan.save()
        reflow(plan)
    return plan


def set_status(
    info: Info, plan_id: str, status: str, reason: str | None
) -> models.PlannedEvent:
    """Skip, cancel or reopen a plan. DONE is set by recording its event, never here."""
    plan = get_for_org(models.PlannedEvent, info, pk=plan_id)
    if status == DONE:
        raise ValueError("A plan is done by recording its event, with `plan`")
    if plan.event is not None:
        raise ValueError("Its event is recorded: delete that to reopen the plan")
    plan.status = status  # pyright: ignore[reportAttributeAccessIssue]
    plan.reason = None if status == PLANNED else ((reason or "").strip() or None)
    plan.save(update_fields=["status", "reason"])
    return plan


def fulfil(info: Info, plan_id: str, event: models.Event) -> None:
    """Link a just-recorded event to the plan it did; the plans after it move to its time."""
    plan = (
        models.PlannedEvent.objects.select_for_update()
        .filter(pk=get_for_org(models.PlannedEvent, info, pk=plan_id).pk)
        .get()
    )
    if plan.status != PLANNED:
        raise ValueError(f"The plan is {str(plan.status).lower()}, not still to do")
    if plan.category != event.category:
        raise ValueError(
            f"The plan is a {str(plan.category).lower()}, not a {str(event.category).lower()}"
        )
    plan.event, plan.status = event, DONE  # pyright: ignore[reportAttributeAccessIssue]
    plan.save(update_fields=["event", "status"])
    reflow(plan)


def event_moved(event: models.Event) -> None:
    """An event's time corrected: the open plans after it, or after the plan it did, move with it."""
    for plan in models.PlannedEvent.objects.filter(event=event):
        reflow(plan)
    for follower in models.PlannedEvent.objects.filter(
        after_event=event, status=PLANNED
    ):
        _timed(follower)
        follower.save(update_fields=["start", "end"])
        reflow(follower)


def reopen_for(event: models.Event) -> None:
    """An event deleted: the plan it did is still to do."""
    models.PlannedEvent.objects.filter(event=event).update(event=None, status=PLANNED)


def delete_plan(info: Info, plan_id: str) -> None:
    """Delete a plan; the plans after it keep their times and follow nothing."""
    plan = get_for_org(models.PlannedEvent, info, pk=plan_id)
    with transaction.atomic():
        plan.followers.update(after_plan=None, offset=None)  # pyright: ignore[reportAttributeAccessIssue]
        plan.delete()


def overdue(plan: models.PlannedEvent, now: datetime.datetime) -> bool:
    return plan.status == PLANNED and (plan.end or plan.start) < now


def overdue_q(now: datetime.datetime, prefix: str = "") -> Q:
    return Q(**{f"{prefix}status": PLANNED}) & (
        Q(**{f"{prefix}end__lt": now})
        | Q(**{f"{prefix}end__isnull": True, f"{prefix}start__lt": now})
    )


def conflicts(plan: models.PlannedEvent) -> QuerySet:
    """Other open plans booked on its setup at an overlapping time (one without an end books its protocol's duration, else an hour)."""
    ids = [b.plan.pk for b in availability.plan_busy(plan) if b.plan is not None]
    return models.PlannedEvent.objects.filter(pk__in=ids)


def blocked_by(plan: models.PlannedEvent) -> list[core_models.SetupBlock]:
    """Its setup's blocks while it is booked."""
    return [b.block for b in availability.plan_busy(plan) if b.block is not None]


def needs_setup(plan: models.PlannedEvent) -> bool:
    """Open, its protocol runs on a setup, and none is booked yet."""
    return (
        plan.status == PLANNED
        and plan.setup is None
        and plan.protocol is not None
        and plan.protocol.setup_need is not None
    )


def needs_setup_q(prefix: str = "") -> Q:
    """Plans `needs_setup` holds for."""
    return Q(
        **{
            f"{prefix}status": PLANNED,
            f"{prefix}setup__isnull": True,
            f"{prefix}protocol__setup_need__isnull": False,
        }
    )


def check_setup(
    protocol: models.Protocol | None, setup: core_models.Setup | None
) -> None:
    """Refuse a setup its protocol does not run on."""
    if protocol is None or setup is None or logic.suits(protocol.setup_need, setup):
        return
    need = protocol.setup_need or {}
    named = list(
        core_models.Setup.objects.filter(pk__in=need.get("setups") or []).values_list(
            "name", flat=True
        )
    )
    accepts = " or ".join(
        [
            *(f"'{n}'" for n in named),
            *(f"a {c} setup" for c in need.get("categories") or []),
        ]
    )
    raise ValueError(
        f"Protocol '{protocol.name}' runs on {accepts}; '{setup.name}' is {f'a {setup.category} setup' if setup.category else 'of no category'}"
    )


# --- schedule templates ---------------------------------------------------------------------

#: Stands in for the anchor's time while a template's steps are checked.
_PROBE_TIME = datetime.datetime(2000, 1, 1, tzinfo=datetime.UTC)


def check_steps(info: Info, steps: list[dict]) -> list[dict]:
    """A template's steps, checked as plans would be: each `after` an earlier step, a procedure's roles its protocol's."""
    seen: set[str] = set()
    checked = []
    for step in steps:
        key = (step.get("key") or "").strip()
        if not key or key in seen:
            raise ValueError(f"Each step has its own `key`; `{key}` is not")
        after = step.get("after")
        if after is not None and after not in seen:
            raise ValueError(
                f"Step `{key}` follows `{after}`, which is no earlier step"
            )
        participants = step.get("participants") or []
        for p in participants:
            if not p.get("subject"):
                get_for_org(models.EntityKind, info, pk=p.get("kind"))
        # Roles, protocol and parameters, checked without an entity or a time yet.
        _checked(
            info,
            PlanSpec(
                category=step.get("category") or logic.PROCEDURE,
                protocol=step.get("protocol"),
                name=step.get("name"),
                start=_PROBE_TIME,
                parameters=step.get("parameters") or {},
                setup=step.get("setup"),
                participants=tuple(
                    PlannedParticipantSpec(role=p["role"]) for p in participants
                ),
            ),
        )
        seen.add(key)
        checked.append({**step, "key": key})
    if not checked:
        raise ValueError("A schedule has at least one step")
    return checked


def _birth(entity: models.Entity) -> models.Event | None:
    """The event an entity came OUT of: its birth, its cutting."""
    made = (
        models.Participant.objects.filter(entity=entity, direction="OUT")
        .select_related("event")
        .order_by("event__start")
        .first()
    )
    return None if made is None else made.event


def apply_schedule(
    info: Info,
    template_id: str,
    entity_ids: list[str],
    *,
    start: datetime.datetime | None,
    assignee: str | None = None,
    project: str | None = None,
) -> list[models.PlannedEvent]:
    """Each entity's chain of plans, from ``start`` or (none given) the event it was made by. Ordinary plans afterwards."""
    template = get_for_org(models.ScheduleTemplate, info, pk=template_id)
    plans: list[models.PlannedEvent] = []
    with transaction.atomic():
        for entity_id in entity_ids:
            entity = get_for_org(models.Entity, info, pk=entity_id)
            birth = None if start is not None else _birth(entity)
            if start is None and (birth is None or birth.start is None):
                raise ValueError(
                    f"{entity.name} was made by no dated event: give the schedule a `start`"
                )
            made: dict[str, models.PlannedEvent] = {}
            for step in template.steps:
                offset = datetime.timedelta(days=step.get("offset_days") or 0)
                after = made.get(step.get("after") or "")
                participants = tuple(
                    PlannedParticipantSpec(role=p["role"], entity=str(entity.pk))
                    if p.get("subject")
                    else PlannedParticipantSpec(
                        role=p["role"], kind=str(p["kind"]), count=p.get("count") or 1
                    )
                    for p in step.get("participants") or []
                )
                spec = PlanSpec(
                    category=step.get("category") or logic.PROCEDURE,
                    protocol=step.get("protocol"),
                    name=step.get("name"),
                    start=None
                    if after is not None or birth is not None
                    else start + offset,  # pyright: ignore[reportOptionalOperand]
                    parameters=step.get("parameters") or {},
                    setup=step.get("setup"),
                    assignee=assignee,
                    project=project,
                    participants=participants,
                    after_plan=str(after.pk) if after is not None else None,
                    after_event=str(birth.pk)
                    if after is None and birth is not None
                    else None,
                    offset=offset if after is not None or birth is not None else None,
                )
                (plan,) = create_plans(info, spec)
                made[step["key"]] = plan
                plans.append(plan)
    return plans
