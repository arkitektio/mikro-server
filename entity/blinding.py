"""Blinding: a user kept from a project's groups, what its `blind_to` protocols used, and its `blind_attributes`.

Worked out once per request (:func:`view_of`) and applied where entities and events are read:
names become codes (`code_names`); a USED protocol's events show without parameters or reagents,
an ALL protocol's not at all; blinded attributes are left out. Data and measurements stay visible.
"""

import dataclasses
import random

from django.db.models import Q
from django.db.models.functions import Coalesce
from django.utils import timezone
from kante.types import Info

from core.utils import per_request
from entity import enums, models

_CACHE = "_mikro_blinding_view"


@dataclasses.dataclass(frozen=True)
class View:
    #: What the user sees each coded entity as (members and their parts, where the project codes names).
    codes: dict[int, str]
    #: Events kept from the user entirely (`hide: ALL`).
    hidden_events: frozenset[int]
    #: Events shown without what was used (`hide: USED`): event id → the roles withheld.
    withheld: dict[int, frozenset[str]]
    #: The projects the user is blind to.
    projects: frozenset[int]
    #: Protocols no rule of this user may name: those groups are decided by, and those blinded.
    protocols: frozenset[str] = frozenset()
    #: Attributes withheld: entity id → keys.
    attributes: dict[int, frozenset[str]] = dataclasses.field(default_factory=dict)
    #: Attribute keys no rule or filter of this user may name: blinded, or deciding groups.
    attribute_keys: frozenset[str] = frozenset()

    def shows(self, event: int, role: str) -> bool:
        """Whether a participation is visible: its event is, and its role is not withheld."""
        return event not in self.hidden_events and role not in self.withheld.get(
            event, ()
        )


def visible(info: Info, entity: int, values: dict) -> dict:
    """An entity's attributes without those the user is blind to."""
    hidden = view_of(info).attributes.get(entity)
    return {k: v for k, v in values.items() if k not in hidden} if hidden else values


def withheld_q(view: View, prefix: str = "") -> Q:
    """The participations a USED blinding withholds, as a filter to exclude; ``prefix`` reaches them from another model."""
    by_roles: dict[frozenset[str], list[int]] = {}
    for event, roles in view.withheld.items():
        by_roles.setdefault(roles, []).append(event)
    q = Q(pk__in=[])
    for roles, events in by_roles.items():
        q |= Q(**{f"{prefix}event_id__in": events, f"{prefix}role__in": roles})
    return q


EMPTY = View(codes={}, hidden_events=frozenset(), withheld={}, projects=frozenset())


def assign_codes(project: models.Project, members: list[int]) -> dict[int, str]:
    """Codes for the members, shuffled once; a later member gets the next number."""
    codes: dict[str, str] = dict(project.codes or {})
    missing = [pk for pk in members if str(pk) not in codes]
    if missing:
        random.SystemRandom().shuffle(missing)
        start = len(codes) + 1
        for offset, pk in enumerate(missing):
            codes[str(pk)] = f"S-{start + offset:02d}"
        models.Project.objects.filter(pk=project.pk).update(codes=codes)
        project.codes = codes
    return {pk: codes[str(pk)] for pk in members}


def _with_parts(top: dict[int, str]) -> dict[int, str]:
    """The members' codes, and their parts' as `S-07.2`, numbered in the order they were made."""
    codes = dict(top)
    frontier = list(top)
    while frontier:
        rows = models.Entity.objects.filter(part_of_id__in=frontier).order_by("pk")
        frontier = []
        counter: dict[int, int] = {}
        for pk, parent in rows.values_list("pk", "part_of_id"):
            if pk in codes:
                continue
            counter[parent] = counter.get(parent, 0) + 1
            codes[pk] = f"{codes[parent]}.{counter[parent]}"
            frontier.append(pk)
    return codes


def _task_subs() -> set[str]:
    """Who a task's request is for: its caller and the human at its root (none outside a task)."""
    from koherent.vars import get_current_provenance

    provenance = get_current_provenance()
    if provenance is None:
        return set()
    return {provenance.sub, provenance.rcb}


def _compute(info: Info) -> View:
    from entity import design
    from entity.logic import applied_roles_by_event

    request = info.context.request
    sub = getattr(getattr(request, "user", None), "sub", None)
    if not sub:
        return EMPTY  # no user (a system read): nothing is blinded
    # An agent working on a task reads as blind as whoever asked for it: the caller of this
    # hop and the human at the root of the task, from its verified provenance token.
    subs = {sub, *_task_subs()}
    blindings = models.ProjectBlinding.objects.filter(
        organization_id=request.organization.id,
        sub__in=subs,
        unblinded_at__isnull=True,
    ).select_related("project")
    codes: dict[int, str] = {}
    protocols: set[str] = set()
    projects: set[int] = set()
    hidden: set[int] = set()
    withheld: dict[int, frozenset[str]] = {}
    attributes: dict[int, frozenset[str]] = {}
    attribute_keys: set[str] = set()
    for blinding in blindings:
        project = blinding.project
        projects.add(project.pk)
        top = [pk for slot in design.slots(project) for pk in slot.members] or list(
            project.entities.values_list("pk", flat=True)
        )
        subjects = _with_parts(assign_codes(project, top))
        if project.code_names:
            codes |= subjects
        for group in project.groups or []:
            rule = group["rule"]
            if rule.get("protocol"):
                protocols.add(str(rule["protocol"]))
            attribute_keys.update(c["attribute"] for c in rule.get("has") or [])
        for spec in project.blind_attributes or []:
            keys = frozenset(spec["attributes"])
            attribute_keys.update(keys)
            of_kind = models.Entity.objects.filter(
                pk__in=list(subjects), kind_id=spec["kind"]
            ).values_list("pk", flat=True)
            for pk in of_kind:
                attributes[pk] = attributes.get(pk, frozenset()) | keys
        for spec in project.blind_to or []:
            protocols.add(str(spec["protocol"]))
            events = models.Event.objects.filter(
                category=enums.EventCategoryChoices.PROCEDURE.value,
                protocol_id=spec["protocol"],
                participants__entity_id__in=list(subjects),
            ).values_list("pk", flat=True)
            if spec.get("hide") == "ALL":
                hidden.update(events)
                continue
            # Withheld under USED whatever the project says: the IN roles of the version it followed.
            listed = frozenset(spec.get("roles") or [])
            for pk, applied in applied_roles_by_event(events).items():
                withheld[pk] = withheld.get(pk, frozenset()) | applied | listed
    if not projects:
        return EMPTY
    return View(
        codes=codes,
        hidden_events=frozenset(hidden),
        withheld={pk: roles for pk, roles in withheld.items() if pk not in hidden},
        projects=frozenset(projects),
        protocols=frozenset(protocols),
        attributes=attributes,
        attribute_keys=frozenset(attribute_keys),
    )


def view_of(info: Info) -> View:
    """What the requesting user is blind to, worked out once per request."""
    return per_request(info, _CACHE, lambda: _compute(info))


def is_owner(info: Info, project: models.Project) -> bool:
    return project.creator_id == info.context.request.user.id  # pyright: ignore[reportAttributeAccessIssue]


def blind(info: Info, project: models.Project, subs: list[str]) -> None:
    """Keep these users from the project's groups; its owner sees everything, so cannot be blinded."""
    from entity import design

    if not is_owner(info, project):
        raise ValueError("Only the project's owner blinds people to it")
    own = getattr(info.context.request.user, "sub", None)
    if own in subs:
        raise ValueError("The owner designs the groups and cannot be blind to them")
    open_ = set(
        models.ProjectBlinding.objects.filter(
            project=project, unblinded_at__isnull=True
        ).values_list("sub", flat=True)
    )
    top = [pk for slot in design.slots(project) for pk in slot.members] or list(
        project.entities.values_list("pk", flat=True)
    )
    assign_codes(project, top)
    for sub in dict.fromkeys(subs):
        if sub not in open_:
            models.ProjectBlinding.objects.create(
                organization=project.organization,
                project=project,
                sub=sub,
                blinded_by=info.context.request.user,
            )


def unblind(info: Info, project: models.Project, subs: list[str] | None) -> None:
    """Lift the blinding for these users, or (none named) for everyone; each lifting is recorded."""
    if not is_owner(info, project):
        raise ValueError("Only the project's owner unblinds people")
    open_ = models.ProjectBlinding.objects.filter(
        project=project, unblinded_at__isnull=True
    )
    if subs is not None:
        open_ = open_.filter(sub__in=subs)
    open_.update(unblinded_at=timezone.now(), unblinded_by=info.context.request.user)


# --- what names give away -------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Leak:
    """A name of data about a project's members that holds a word of its condition."""

    kind: str
    pk: int
    name: str
    word: str
    why: str


def _plain(text: object) -> str:
    """Lower-case words: `KO_mouse-3` → `ko mouse 3`."""
    return " ".join(
        "".join(c if c.isalnum() else " " for c in str(text).lower()).split()
    )


def condition_words(project: models.Project, subjects: list[int]) -> dict[str, str]:
    """Each word a blinded user must not read → why: the groups' names and what decides them,
    and what the blinded and group-deciding protocols recorded for the members."""
    words: dict[str, str] = {}

    def add(value: object, why: str) -> None:
        if isinstance(value, bool) or value is None:
            return
        word = _plain(value)
        # A bare number (`10`) or a letter matches half of all names: no warning is better.
        if len(word) >= 2 and not word.replace(" ", "").isdigit():
            words.setdefault(word, why)

    protocols: set[str] = {str(spec["protocol"]) for spec in project.blind_to or []}
    for group in project.groups or []:
        label = group.get("label") or group["key"]
        add(group["key"], f"the name of group '{label}'")
        add(group.get("label"), f"the name of group '{label}'")
        rule = group.get("rule") or {}
        if rule.get("protocol"):
            protocols.add(str(rule["protocol"]))
        for condition in [*(rule.get("where") or []), *(rule.get("has") or [])]:
            add(condition.get("equals"), f"what decides group '{label}'")
    events = models.Event.objects.filter(
        protocol_id__in=protocols, participants__entity_id__in=subjects
    ).distinct()
    for event in events.select_related("protocol"):
        for value in (event.parameters or {}).values():
            add(value, f"a value '{event.protocol.name}' recorded")  # pyright: ignore[reportOptionalMemberAccess]
    used = models.Participant.objects.filter(event__in=events).exclude(
        entity_id__in=subjects
    )
    for name, protocol in used.values_list(
        Coalesce("entity__name", "kind__label", "kind__key"), "event__protocol__name"
    ):
        add(name, f"what '{protocol}' used")
    return words


def leaks(project: models.Project) -> list[Leak]:
    """Data about the members whose name holds a word of the condition: what to rename before a
    blinded user reads it. Names are matched word by word, so `KO` finds `KO_mouse3`, not `KOala`."""
    from core.logic import lineage
    from entity import design, readouts

    top = [pk for slot in design.slots(project) for pk in slot.members] or list(
        project.entities.values_list("pk", flat=True)
    )
    subjects = list(_with_parts({pk: "" for pk in top}))
    words = condition_words(project, subjects)
    if not words:
        return []
    roots = sorted(
        {
            ("dataset", d) if d else ("tabledataset", t)
            for d, t in models.InstanceMention.objects.filter(
                verb="MEASURES", entity_id__in=subjects, anchor__isnull=False
            ).values_list("anchor__dataset_id", "anchor__table_id")
        }
    )
    named: dict[tuple[str, int], str] = {}
    walked = lineage.descendants(
        roots,
        organization=project.organization,
        down=lineage.MAX_DEPTH,
        limit=lineage.MAX_LIMIT,
        fanout=lineage.MAX_FANOUT,
    )
    for d in walked:
        for node in d.nodes:
            named[(node.kind, node.pk)] = node.name
    datasets = {pk for kind, pk in [*roots, *named] if kind == "dataset"}
    keyed = {t for held in readouts.keyed_tables(datasets).values() for t in held}
    for kind, pks in (
        ("dataset", {pk for k, pk in roots if k == "dataset"}),
        ("tabledataset", {pk for k, pk in roots if k == "tabledataset"} | keyed),
    ):
        for pk, name in (
            lineage.model_of(kind).objects.filter(pk__in=pks).values_list("pk", "name")
        ):
            named[(kind, pk)] = name
    out = []
    for (kind, pk), name in sorted(named.items()):
        padded = f" {_plain(name)} "
        for word, why in words.items():
            if f" {word} " in padded:
                out.append(Leak(kind=kind, pk=pk, name=name, word=word, why=why))
    return out
