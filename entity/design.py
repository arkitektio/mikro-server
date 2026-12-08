"""A project's design: its layout (slots), its groups, and the event rules both are written in.

Nothing here is stored beyond the declarations on the project: who matches a rule, who is in
which slot or group, is worked out from the recorded events on every read.
"""

import dataclasses
import datetime
import re
from collections.abc import Iterable

from django.db.models import Q, QuerySet
from kante.types import Info

from core.scoping import get_for_org
from entity import models
from entity.logic import (
    admits,
    current_events,
    descendant_ids,
    roles_of,
)

KEY = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

# --- rules ----------------------------------------------------------------------------------


def check_rule(info: Info, rule: dict, what: str) -> None:
    """Refuse a rule naming a protocol, role, parameter, attribute, kind or entity that does not exist."""
    from entity import blinding

    view = blinding.view_of(info)
    _check_has(info, rule.get("has") or [], what, view.attribute_keys)
    if not rule.get("protocol"):
        if not rule.get("has"):
            raise ValueError(f"{what}: a rule names a protocol, attributes, or both")
        events = ("role", "where", "with", "after", "before")
        if any(rule.get(name) for name in events):
            raise ValueError(
                f"{what}: a role, values, partners and times are of a protocol's events; name the protocol"
            )
        return
    protocol = get_for_org(models.Protocol, info, pk=rule["protocol"])
    if str(protocol.pk) in view.protocols:
        raise ValueError(
            f"{what}: you are blind to the groups '{protocol.name}' decides"
        )
    roles = roles_of(protocol.roles)
    if rule.get("role") and rule["role"] not in roles:
        raise ValueError(
            f"{what}: '{protocol.name}' has no role `{rule['role']}`; it has {sorted(roles)}"
        )
    picked = [roles[rule["role"]]] if rule.get("role") else roles.values()
    declared = {
        spec["key"]: spec.get("type")
        for spec in [
            *protocol.parameters,
            *(p for role in picked for p in role.get("parameters") or []),
        ]
    }
    for condition in rule.get("where") or []:
        if condition["parameter"] not in declared:
            raise ValueError(
                f"{what}: '{protocol.name}' records no parameter `{condition['parameter']}`; it has {sorted(declared)}"
            )
        condition["equals"] = _typed(
            condition["equals"], declared[condition["parameter"]], what
        )
    with_ = rule.get("with") or {}
    if with_.get("kind"):
        if not models.EntityKind.objects.filter(
            organization=protocol.organization, key=with_["kind"]
        ).exists():
            raise ValueError(f"{what}: there is no kind `{with_['kind']}`")
    if with_.get("entity"):
        get_for_org(models.Entity, info, pk=with_["entity"])


def _check_has(
    info: Info, conditions: list[dict], what: str, blind: frozenset[str]
) -> None:
    """Each attribute some kind declares, not one the user is blind to; its value typed as stored."""
    for condition in conditions:
        key = condition["attribute"]
        if key in blind:
            raise ValueError(f"{what}: you are blind to `{key}`")
        spec = next(
            (
                a
                for kind in models.EntityKind.objects.filter(
                    organization_id=info.context.request.organization.id,
                    attributes__contains=[{"key": key}],
                ).only("attributes")
                for a in kind.attributes
                if a["key"] == key
            ),
            None,
        )
        if spec is None:
            raise ValueError(f"{what}: no kind declares the attribute `{key}`")
        condition["equals"] = _typed(condition["equals"], spec["type"], what)


def _typed(value: object, type_: str | None, what: str) -> object:
    """A rule's value as events store it, so `"2"` finds the 2 a FLOAT parameter holds."""
    if not isinstance(value, str):
        return value
    try:
        match type_:
            case "INT":
                return int(value)
            case "FLOAT":
                return float(value)
            case "BOOL":
                return {"true": True, "false": False}[value.strip().lower()]
            case "DATE":
                return datetime.date.fromisoformat(value).isoformat()
    except (ValueError, KeyError):
        raise ValueError(
            f"{what}: `{value}` is not a {(type_ or 'value').lower()}"
        ) from None
    return value


def _when(value: object) -> datetime.datetime | None:
    if value is None or isinstance(value, datetime.datetime):
        return value
    return datetime.datetime.fromisoformat(str(value))


def matching(organization: int, rule: dict) -> set[int]:
    """The entities a rule picks (not their parts): those in a current event it describes, holding its `has`."""
    holding = Q()
    for condition in rule.get("has") or []:
        holding &= Q(attributes__contains={condition["attribute"]: condition["equals"]})
    if not rule.get("protocol"):
        return set(
            models.Entity.objects.filter(
                holding, organization_id=organization
            ).values_list("pk", flat=True)
        )
    events: QuerySet = current_events(
        models.ProtocolEvent.objects.filter(
            organization_id=organization, protocol_id=rule["protocol"]
        )
    )
    if (after := _when(rule.get("after"))) is not None:
        events = events.filter(start__gte=after)
    if (before := _when(rule.get("before"))) is not None:
        events = events.filter(start__lte=before)
    participations = models.Participant.objects.filter(event__in=events)
    for condition in rule.get("where") or []:
        value = {condition["parameter"]: condition["equals"]}
        participations = participations.filter(
            Q(event__parameters__contains=value) | Q(parameters__contains=value)
        )
    with_ = rule.get("with") or {}
    if with_:
        # Another participant of the same event: a lot, or any reagent of a kind.
        other = Q(entity_id=with_["entity"]) if with_.get("entity") else Q()
        if with_.get("kind"):
            other &= Q(entity__kind__key=with_["kind"])
        partners = models.Participant.objects.filter(other, event__in=events)
        participations = participations.filter(
            event__in=partners.values("event")
        ).exclude(pk__in=partners.values("pk"))
    if rule.get("role"):
        participations = participations.filter(role=rule["role"])
    if rule.get("has"):
        participations = participations.filter(
            entity__in=models.Entity.objects.filter(holding)
        )
    return set(participations.values_list("entity_id", flat=True))


# --- layout ---------------------------------------------------------------------------------


def _kind(info: Info, key: str) -> models.EntityKind:
    """An existing kind: a design names kinds, it never makes one."""
    kind = models.EntityKind.objects.filter(
        organization_id=info.context.request.organization.id, key=key
    ).first()
    if kind is None:
        raise ValueError(f"There is no kind `{key}`")
    return kind


def _overlap(info: Info, a: dict, b: dict) -> bool:
    """Whether some entity could fill both slots."""
    if not (a.get("kinds") or a.get("categories")) or not (
        b.get("kinds") or b.get("categories")
    ):
        return True
    if set(a.get("kinds") or []) & set(b.get("kinds") or []):
        return True
    if set(a.get("categories") or []) & set(b.get("categories") or []):
        return True
    for kinds, categories in (
        (a.get("kinds") or [], b.get("categories") or []),
        (b.get("kinds") or [], a.get("categories") or []),
    ):
        if any(_kind(info, key).category in categories for key in kinds):
            return True
    return False


def check_layout(info: Info, layout: list[dict]) -> None:
    """Keys once each, max at least min, slots that never admit the same entity, rules that hold."""
    keys = [slot["key"] for slot in layout]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Each slot key is declared once: {keys}")
    for slot in layout:
        if not KEY.match(slot["key"]):
            raise ValueError(
                f"A slot key is a word (letters, digits, _): not `{slot['key']}`"
            )
        for key in slot.get("kinds") or []:
            _kind(info, key)
        if slot.get("max") is not None and slot["max"] < (slot.get("min") or 0):
            raise ValueError(
                f"Slot `{slot['key']}` holds at most {slot['max']} but at least {slot['min']}"
            )
        if slot.get("include"):
            check_rule(info, slot["include"], f"Slot `{slot['key']}`")
    for i, a in enumerate(layout):
        for b in layout[i + 1 :]:
            if _overlap(info, a, b):
                raise ValueError(
                    f"Slots `{a['key']}` and `{b['key']}` could take the same entity; give each its own kinds"
                )


def slot_of(layout: list[dict], kind: models.EntityKind) -> dict | None:
    return next((slot for slot in layout if admits(slot, kind)), None)


def takes(layout: list[dict]) -> str:
    """What a layout admits, in words."""
    return "; ".join(
        f"{slot.get('label') or slot['key']}: "
        + (
            " or ".join(
                [
                    *(slot.get("kinds") or []),
                    *(c.lower() for c in slot.get("categories") or []),
                ]
            )
            or "anything"
        )
        for slot in layout
    )


@dataclasses.dataclass
class Slot:
    spec: dict
    #: Its members, added by hand or (`included`) joined by its rule.
    members: list[int]
    included: set[int]


def slots(project: models.Project) -> list[Slot]:
    """Each slot with its top-level members: those added that it admits, and those its rule brings in."""
    layout: list[dict] = project.layout or []
    added = list(project.entities.select_related("kind"))
    out = []
    for spec in layout:
        mine = [e.pk for e in added if slot_of(layout, e.kind) is spec]
        included: set[int] = set()
        if spec.get("include"):
            found = models.Entity.objects.filter(
                pk__in=matching(project.organization_id, spec["include"])  # pyright: ignore[reportAttributeAccessIssue]
            ).select_related("kind")
            included = {e.pk for e in found if admits(spec, e.kind)} - set(mine)
        out.append(
            Slot(spec=spec, members=[*mine, *sorted(included)], included=included)
        )
    return out


def included_ids(project: models.Project) -> set[int]:
    """The members its slots' rules bring in."""
    if not any(slot.get("include") for slot in project.layout or []):
        return set()
    return {pk for slot in slots(project) for pk in slot.included}


def check_additions(
    project: models.Project,
    entities: Iterable[models.Entity],
    codes: dict[int, str] | None = None,
) -> None:
    """Refuse an entity no slot admits, or one a full slot would have to take."""
    layout: list[dict] = project.layout or []
    if not layout:
        return
    counts = {slot.spec["key"]: len(slot.members) for slot in slots(project)}
    present = set(project.entities.values_list("pk", flat=True))
    for entity in entities:
        if entity.pk in present:
            continue
        slot = slot_of(layout, entity.kind)
        if slot is None:
            raise ValueError(
                f"'{project.name}' has no slot for the {entity.kind.key} '{(codes or {}).get(entity.pk, entity.name)}'; it takes {takes(layout)}"
            )
        counts[slot["key"]] += 1
        if slot.get("max") is not None and counts[slot["key"]] > slot["max"]:
            low = slot.get("min") or 0
            raise ValueError(
                f"Slot `{slot.get('label') or slot['key']}` of '{project.name}' is full: it holds {low}..{slot['max']}"
            )


def check_members_fit(project: models.Project, layout: list[dict]) -> None:
    """Refuse a layout the members added by hand no longer fit."""
    if not layout:
        return
    misfits = [
        f"{e.name} ({e.kind.key})"
        for e in project.entities.select_related("kind")
        if slot_of(layout, e.kind) is None
    ]
    if misfits:
        raise ValueError(
            f"No slot would take {', '.join(misfits)}: take them out of the project first, or add a slot"
        )


# --- blinding --------------------------------------------------------------------------------


def check_blind_attributes(info: Info, specs: list[dict]) -> None:
    """Each kind once, and only attributes it declares."""
    seen: set[str] = set()
    for spec in specs:
        kind = _kind(info, spec["kind"])
        if kind.key in seen:
            raise ValueError(f"The kind {kind.key} is blinded once")
        seen.add(kind.key)
        declared = {a["key"] for a in kind.attributes}
        unknown = sorted(set(spec["attributes"]) - declared)
        if unknown or not spec["attributes"]:
            raise ValueError(
                f"{kind.key} declares no attribute {', '.join(unknown) or '(none named)'}; it has {sorted(declared)}"
            )


def check_blind_to(info: Info, specs: list[dict]) -> None:
    """Each protocol once, and only roles it has."""
    seen: set[str] = set()
    for spec in specs:
        protocol = get_for_org(models.Protocol, info, pk=spec["protocol"])
        if str(protocol.pk) in seen:
            raise ValueError(f"'{protocol.name}' is blinded once")
        seen.add(str(protocol.pk))
        roles = roles_of(protocol.roles)
        unknown = [r for r in spec.get("roles") or [] if r not in roles]
        if unknown:
            raise ValueError(
                f"'{protocol.name}' has no role {unknown}; it has {sorted(roles)}"
            )


# --- groups ---------------------------------------------------------------------------------


def check_groups(info: Info, groups: list[dict], layout: list[dict]) -> None:
    keys = [group["key"] for group in groups]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Each group key is declared once: {keys}")
    slots_ = {slot["key"] for slot in layout}
    for group in groups:
        if not KEY.match(group["key"]):
            raise ValueError(
                f"A group key is a word (letters, digits, _): not `{group['key']}`"
            )
        if group.get("slot") and group["slot"] not in slots_:
            raise ValueError(
                f"Group `{group['key']}` sorts slot `{group['slot']}`, which the layout lacks"
            )
        check_rule(info, group["rule"], f"Group `{group['key']}`")


@dataclasses.dataclass
class Allocation:
    entity: int
    groups: list[str]


def subjects(project: models.Project, slot: str | None) -> list[int]:
    """What a group sorts: a slot's members, the first slot's by default, every member without a layout."""
    found = slots(project)
    if found:
        chosen = next((s for s in found if s.spec["key"] == slot), found[0])
        return chosen.members
    return list(project.entities.values_list("pk", flat=True))


def group_members(project: models.Project) -> dict[str, set[int]]:
    """Each group's subjects: those a matching event involved, or whatever they are part of did."""
    out = {}
    for group in project.groups or []:
        # An event on a mouse puts its slices in the mouse's group too.
        touched = descendant_ids(matching(project.organization_id, group["rule"]))  # pyright: ignore[reportAttributeAccessIssue]
        out[group["key"]] = {
            pk for pk in subjects(project, group.get("slot")) if pk in touched
        }
    return out


def allocation(project: models.Project) -> list[Allocation]:
    """Every subject of the groups, with the groups it fell in: one, none or (a conflict) several."""
    members = group_members(project)
    seen: list[int] = []
    for group in project.groups or []:
        for pk in subjects(project, group.get("slot")):
            if pk not in seen:
                seen.append(pk)
    return [
        Allocation(entity=pk, groups=[key for key, ids in members.items() if pk in ids])
        for pk in seen
    ]
