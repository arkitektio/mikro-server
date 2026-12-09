"""Designing a project (layout, groups, members, who is blind) in one go, previewing it, and (un)blinding."""

import dataclasses
import datetime
from typing import cast

import strawberry
from django.db import transaction
from kante.types import Info

from core.creation import CreationContext
from core.scoping import get_for_org
from entity import blinding, design, enums, logic, models, types


@strawberry.input(
    description="A value an event rule needs, on the event or on the participant"
)
class RuleConditionInput:
    parameter: str
    equals: strawberry.scalars.JSON


@strawberry.input(description="An attribute the picked entities hold: this value")
class AttributeConditionInput:
    attribute: str
    equals: strawberry.scalars.JSON


@strawberry.input(
    description="Whom: who took part in a protocol's events (in a role, with values, alongside a kind or an entity, in a time window), and who holds `has`; a protocol, `has`, or both"
)
class EventRuleInput:
    protocol: strawberry.ID | None = None
    role: str | None = None
    where: list[RuleConditionInput] | None = None
    has: list[AttributeConditionInput] | None = strawberry.field(
        default=None, description="Attributes they hold: genotype = KO"
    )
    with_kind: strawberry.ID | None = strawberry.field(
        default=None,
        description="Another participant is of this kind (its id): a reagent's",
    )
    with_entity: strawberry.ID | None = strawberry.field(
        default=None, description="Another participant is this entity (a lot)"
    )
    after: datetime.datetime | None = None
    before: datetime.datetime | None = None


@strawberry.input(
    description="A slot: which kinds go in and how many; `include` brings in whom a rule picks"
)
class ProjectSlotInput:
    key: str
    label: str | None = None
    kinds: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="The kinds (their ids) that go in; with `categories` empty, any",
    )
    categories: list[enums.KindCategory] | None = None
    min: int = 0
    max: int | None = None
    include: EventRuleInput | None = None


@strawberry.input(description="A group: the subjects a recorded event sorts into it")
class ProjectGroupInput:
    key: str
    label: str | None = None
    slot: str | None = strawberry.field(
        default=None, description="The slot whose members it sorts; the first if unset"
    )
    rule: EventRuleInput


@strawberry.input(
    description="A protocol blinded users are kept from: USED hides its values and what was applied (and `roles`), ALL its events"
)
class BlindToInput:
    protocol: strawberry.ID
    hide: enums.BlindHide = enums.BlindHide.USED
    roles: list[str] | None = strawberry.field(
        default=None, description="Roles withheld besides the APPLIED ones (USED)"
    )


@strawberry.input(
    description="Attributes of a kind blinded users are kept from, on the members and their parts"
)
class BlindAttributesInput:
    kind: strawberry.ID = strawberry.field(description="The kind (its id)")
    attributes: list[str]


@strawberry.input(
    description="A project's design: unset fields keep what it has; `id` unset makes a new project"
)
class DesignProjectInput:
    id: strawberry.ID | None = None
    name: str | None = None
    description: str | None = None
    layout: list[ProjectSlotInput] | None = None
    groups: list[ProjectGroupInput] | None = None
    blind_to: list[BlindToInput] | None = strawberry.field(
        default=None, description="What blinded users are kept from"
    )
    blind_attributes: list[BlindAttributesInput] | None = strawberry.field(
        default=None, description="Attributes blinded users are kept from"
    )
    code_names: bool | None = strawberry.field(
        default=None, description="Whether blinded users see members by code"
    )
    entities: list[strawberry.ID] | None = strawberry.field(
        default=None, description="Members to add; each must fit a slot with room"
    )
    blind: list[strawberry.ID] | None = strawberry.field(
        default=None, description="Lok subs of users to keep blind to its groups"
    )


def _rule(rule: EventRuleInput) -> dict:
    out: dict = {"protocol": str(rule.protocol)} if rule.protocol else {}
    if rule.has:
        out["has"] = [{"attribute": c.attribute, "equals": c.equals} for c in rule.has]
    if rule.role:
        out["role"] = rule.role
    if rule.where:
        out["where"] = [
            {"parameter": c.parameter, "equals": c.equals} for c in rule.where
        ]
    with_ = {
        k: v
        for k, v in (
            ("kind", rule.with_kind and str(rule.with_kind)),
            ("entity", rule.with_entity and str(rule.with_entity)),
        )
        if v
    }
    if with_:
        out["with"] = with_
    for name in ("after", "before"):
        if (when := getattr(rule, name)) is not None:
            out[name] = when.isoformat()
    return out


def _slot(slot: ProjectSlotInput) -> dict:
    return {
        "key": slot.key,
        "label": slot.label,
        "kinds": [str(k) for k in slot.kinds or []],
        "categories": [c.value for c in slot.categories or []],
        "min": slot.min,
        "max": slot.max,
        **({"include": _rule(slot.include)} if slot.include else {}),
    }


def _group(group: ProjectGroupInput) -> dict:
    return {
        "key": group.key,
        "label": group.label,
        **({"slot": group.slot} if group.slot else {}),
        "rule": _rule(group.rule),
    }


def _design(info: Info, input: DesignProjectInput) -> models.Project:
    if input.id is None:
        if not input.name:
            raise ValueError("A new project needs a name")
        ctx = CreationContext.from_info(info)
        project = models.Project.objects.create(
            organization=ctx.organization,
            name=input.name,
            description=input.description,
            creator=ctx.user,
        )
    else:
        project = get_for_org(models.Project, info, pk=input.id)
        redesigns = any(
            v is not None
            for v in (
                input.layout,
                input.groups,
                input.blind_to,
                input.blind_attributes,
                input.code_names,
            )
        )
        if redesigns and not blinding.is_owner(info, project):
            raise ValueError(
                "Only the project's owner changes its layout, groups and blinding"
            )
        if project.pk in blinding.view_of(info).projects:
            raise ValueError("You are blind to this project; its owner designs it")
        if input.name is not None:
            project.name = input.name
        if input.description is not None:
            project.description = input.description
    layout = (
        [_slot(s) for s in input.layout] if input.layout is not None else project.layout
    )
    groups = (
        [_group(g) for g in input.groups]
        if input.groups is not None
        else project.groups
    )
    design.check_layout(info, layout)
    design.check_members_fit(project, layout)
    design.check_groups(info, groups, layout)
    if input.blind_to is not None:
        project.blind_to = [
            {
                "protocol": str(b.protocol),
                "hide": b.hide.value,
                "roles": b.roles or [],
            }
            for b in input.blind_to
        ]
        design.check_blind_to(info, project.blind_to)
    if input.blind_attributes is not None:
        project.blind_attributes = [
            {"kind": str(b.kind), "attributes": list(dict.fromkeys(b.attributes))}
            for b in input.blind_attributes
        ]
        design.check_blind_attributes(info, project.blind_attributes)
    if input.code_names is not None:
        project.code_names = input.code_names
    project.layout, project.groups = layout, groups
    project.save()
    if input.entities:
        logic.change_members(
            info, str(project.pk), list(map(str, input.entities)), add=True
        )
    if input.blind:
        blinding.blind(info, project, list(map(str, input.blind)))
    return project


def design_project(info: Info, input: DesignProjectInput) -> types.Project:
    with transaction.atomic():
        return cast(types.Project, _design(info, input))


@strawberry.type(description="A slot as the design would fill it")
class SlotPreview:
    key: str
    label: str | None
    count: int
    min: int
    max: int | None
    included: int = strawberry.field(description="How many its rule brings in")


@strawberry.type(description="A group as the recorded events would fill it")
class GroupPreview:
    key: str
    label: str | None
    count: int


@strawberry.type(
    description="What a design would do, worked out and thrown away: nothing is saved"
)
class ProjectDesignPreview:
    slots: list[SlotPreview]
    groups: list[GroupPreview]
    unassigned: int
    conflicts: int
    error: str | None = strawberry.field(
        description="Why it would be refused, if it would"
    )


def preview_project_design(
    info: Info, input: DesignProjectInput
) -> ProjectDesignPreview:
    """Run the design in a transaction that is always rolled back."""
    with transaction.atomic():
        try:
            project = _design(info, dataclasses.replace(input, blind=None))
        except (ValueError, LookupError) as error:
            transaction.set_rollback(True)
            return ProjectDesignPreview(
                slots=[], groups=[], unassigned=0, conflicts=0, error=str(error)
            )
        slots = design.slots(project)
        members = design.group_members(project)
        allocation = design.allocation(project) if project.groups else []
        result = ProjectDesignPreview(
            slots=[
                SlotPreview(
                    key=s.spec["key"],
                    label=s.spec.get("label"),
                    count=len(s.members),
                    min=s.spec.get("min") or 0,
                    max=s.spec.get("max"),
                    included=len(s.included),
                )
                for s in slots
            ],
            groups=[
                GroupPreview(
                    key=g["key"], label=g.get("label"), count=len(members[g["key"]])
                )
                for g in project.groups or []
            ],
            unassigned=sum(1 for a in allocation if not a.groups),
            conflicts=sum(1 for a in allocation if len(a.groups) > 1),
            error=None,
        )
        transaction.set_rollback(True)
        return result


@strawberry.input(
    description="Users to keep blind to a project's groups, or (unblinding, none named) everyone"
)
class ProjectBlindInput:
    project: strawberry.ID
    subs: list[strawberry.ID] | None = None


def blind_project(info: Info, input: ProjectBlindInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.project)
    if not input.subs:
        raise ValueError("Name the users to keep blind")
    blinding.blind(info, project, list(map(str, input.subs)))
    return cast(types.Project, project)


def unblind_project(info: Info, input: ProjectBlindInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.project)
    blinding.unblind(info, project, list(map(str, input.subs)) if input.subs else None)
    return cast(types.Project, project)
