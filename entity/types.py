import datetime
from typing import cast

import kante
import strawberry
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON

from core import types as core_types
from core.types._shared import DESCRIPTORS_DESCRIPTION, OrgScoped, resolve_descriptors
from core.types.auth import Client, Task, User
from core.types.lineage import MeasuredNode
from entity import enums, filters, logic, models, order


@kante.django_type(
    models.EntityKind,
    filters=filters.EntityKindFilter,
    pagination=True,
    ordering=order.EntityKindOrder,
    description="A kind of thing (Animal, Cell, Nucleus, MAP2). Flat: kinds have no parents",
)
class EntityKind(OrgScoped):
    id: auto
    key: str
    label: str
    description: str | None
    category: enums.KindCategory
    created_at: datetime.datetime
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Its class mentions: channels showing it, shapes and mask labels classified as one"
    )
    def mentions(
        self, info: Info, verb: enums.ClassVerb | None = None
    ) -> list["ClassMention"]:
        mentions = self.mentions.all()
        return list(mentions.filter(verb=verb.value) if verb else mentions)


@kante.django_type(
    models.Entity,
    filters=filters.EntityFilter,
    pagination=True,
    ordering=order.EntityOrder,
    description="One thing in the world: an animal, a slice, a cell, a reagent lot. Data mentions it; protocol events happen to it",
)
class Entity(OrgScoped):
    id: auto
    name: str
    description: str | None
    reference: str | None
    created_at: datetime.datetime
    kind: EntityKind
    part_of: "Entity | None" = kante.django_field(
        description="The one thing this is part of"
    )
    parts: list["Entity"] = kante.django_field(
        description="The things directly part of this one"
    )
    frame: core_types.CoordinateSystem | None = kante.django_field(
        description="The thing's own frame, if it has one"
    )
    creator: User | None
    creator_client: Client | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    projects: list["Project"] = kante.django_field(
        description="The projects it was added to (not those it is in through what it is part of)"
    )

    @kante.django_field(
        description="The data mentioning it: MEASURES (about it) and MARKS (where it is)"
    )
    def mentions(
        self, info: Info, verb: enums.InstanceVerb | None = None
    ) -> list["InstanceMention"]:
        mentions = self.mentions.all()
        return list(mentions.filter(verb=verb.value) if verb else mentions)

    @kante.django_field(
        description="Its protocol events in time order, current versions only; `inherited` adds those of what it is part of"
    )
    def history(self, info: Info, inherited: bool = True) -> list["Participant"]:
        entity = cast(models.Entity, self)
        return cast("list[Participant]", logic.history(entity, inherited=inherited))

    @kante.django_field(
        description="Its measurements in time order, current records only; `inherited` adds those of what it is part of, `parts` those of what it is made of"
    )
    def measurements(
        self, info: Info, inherited: bool = True, parts: bool = False
    ) -> list["MeasurementEvent"]:
        entity = cast(models.Entity, self)
        ids = {entity.pk}
        if inherited:
            ids |= logic.ancestor_ids([entity.pk])
        if parts:
            ids |= logic.descendant_ids([entity.pk])
        heads = models.MeasurementEvent.objects.filter(
            pk__in=logic.measurement_ids_of(ids)
        ).order_by("start", "pk")
        return cast("list[MeasurementEvent]", list(heads))

    @kante.django_field(
        description="Days from the latest event of this protocol (any version) it or what it is part of underwent, to `at` (default now). Null if none"
    )
    def days_since(
        self, info: Info, protocol: strawberry.ID, at: datetime.datetime | None = None
    ) -> float | None:
        entity = cast(models.Entity, self)
        proto = models.Protocol.objects.get(
            pk=protocol, organization=entity.organization
        )
        return logic.days_since(
            entity.pk, proto, at or datetime.datetime.now(tz=datetime.UTC)
        )

    @kante.django_field(
        description="Scalars about it: measuring it, or computed one hop from data that measures or marks it"
    )
    def scalars(
        self, info: Info, key: str | None = None
    ) -> list[core_types.ScalarDataset]:
        from core import models as core_models

        entity = cast(models.Entity, self)
        scalars = core_models.ScalarDataset.objects.filter(
            pk__in=logic.scalar_ids_about([entity.pk], entity.organization.pk),
            organization=entity.organization,
        )
        return cast(
            list[core_types.ScalarDataset],
            list(scalars.filter(key=key) if key else scalars),
        )

    @kante.django_field(
        description="What was measured from the data pointing at it (MEASURED derivation edges), and from what was made from that data. Walked on every read, nothing stored; the first 100 pieces of data count"
    )
    def measured(self, info: Info) -> list[MeasuredNode]:
        from core.logic import measured as measured_logic

        ids = [cast(models.Entity, self).pk]
        found = measured_logic.measured_from(
            logic.mentioned_data(ids), organization=info.context.request.organization
        )
        # One row per value: listed under the nearest of the data, already first.
        seen: set[tuple[str, int]] = set()
        return [
            MeasuredNode.of(entry)
            for entry in found
            if (key := (entry.node.kind, entry.node.pk)) not in seen
            and not seen.add(key)
        ]


@kante.django_type(
    models.InstanceMention,
    filters=filters.InstanceMentionFilter,
    pagination=True,
    description="Data pointing at one thing: MEASURES (an anchor or a scalar is about it) or MARKS (a shape or an instance-mask label shows where it is)",
)
class InstanceMention(OrgScoped):
    id: auto
    verb: enums.InstanceVerb
    entity: Entity
    anchor: core_types.CoordinateAnchor | None
    annotation: core_types.Annotation | None
    segmentation: core_types.CoordinateAnchor | None = kante.django_field(
        description="The anchor carrying the mask; `label` is the value"
    )
    label: int | None
    scalar: core_types.ScalarDataset | None
    region: EntityKind | None = kante.django_field(
        description="(MEASURES) Where in the entity the data was taken: a REGION kind"
    )
    created_at: datetime.datetime

    @kante.django_field(
        description="(MEASURES) The measurement that acquired the data, as last corrected; null when retracted or never recorded"
    )
    def measurement(self, info: Info) -> "MeasurementEvent | None":
        event = cast(models.InstanceMention, self).event
        if event is None:
            return None
        head = logic.measurement_head(event)
        return None if head.retracts else cast("MeasurementEvent", head)

    @kante.django_field(
        description="When the measured data was taken: its measurement, else the anchor's acquisition window, else its dataset's start"
    )
    def acquired_at(self, info: Info) -> datetime.datetime | None:
        return logic.acquired_at(cast(models.InstanceMention, self))

    @kante.django_field(
        description="Days from the latest event of this protocol its entity (or what it is part of) underwent, to when this data was taken. Null if either is unknown"
    )
    def days_since(self, info: Info, protocol: strawberry.ID) -> float | None:
        mention = cast(models.InstanceMention, self)
        at = logic.acquired_at(mention)
        if at is None:
            return None
        proto = models.Protocol.objects.get(
            pk=protocol, organization=mention.organization
        )
        return logic.days_since(mention.entity.pk, proto, at)


@kante.django_type(
    models.ClassMention,
    filters=filters.ClassMentionFilter,
    pagination=True,
    description="Data pointing at a kind: LABELS (a channel shows it) or CLASSIFIES (a shape or a semantic-mask label is one of it)",
)
class ClassMention(OrgScoped):
    id: auto
    verb: enums.ClassVerb
    kind: EntityKind
    anchor: core_types.CoordinateAnchor | None
    annotation: core_types.Annotation | None
    segmentation: core_types.CoordinateAnchor | None
    label: int | None
    created_at: datetime.datetime


@strawberry.type(description="A role a protocol's events fill")
class ProtocolRole:
    key: str
    direction: enums.RoleDirection
    kinds: list[str]
    categories: list[enums.KindCategory]
    min: int
    max: int | None


@strawberry.type(description="A parameter a protocol's events (or participants) carry")
class ProtocolParameter:
    key: str
    type: enums.ParameterType
    unit: str | None


def _parameters(specs: list[dict]) -> list[ProtocolParameter]:
    return [
        ProtocolParameter(
            key=s["key"], type=enums.ParameterType(s["type"]), unit=s.get("unit")
        )
        for s in specs
    ]


def _roles(specs: list[dict]) -> list[ProtocolRole]:
    return [
        ProtocolRole(
            key=r["key"],
            direction=enums.RoleDirection(r["direction"]),
            kinds=r.get("kinds") or [],
            categories=[enums.KindCategory(c) for c in r.get("categories") or []],
            min=r.get("min") or 0,
            max=r.get("max"),
        )
        for r in specs
    ]


@strawberry.type(
    description="A protocol as it read after one save: what an event that pinned it followed"
)
class ProtocolVersion:
    id: strawberry.ID = strawberry.field(description="The history row's id")
    number: int = strawberry.field(
        description="1 for the protocol as made, then one up per save"
    )
    date: datetime.datetime
    change: str | None = strawberry.field(description="What the editor said changed")
    user: User | None
    client: Client | None
    task: Task | None
    name: str
    description: str | None
    document: JSON | None
    action: str | None
    roles: list[ProtocolRole]
    parameters: list[ProtocolParameter]
    participant_parameters: list[ProtocolParameter]

    @classmethod
    def of(cls, row: object, number: int) -> "ProtocolVersion":
        r: object = row
        return cls(
            id=strawberry.ID(str(r.history_id)),  # type: ignore[attr-defined]
            number=number,
            date=r.history_date,  # type: ignore[attr-defined]
            change=r.history_change_reason,  # type: ignore[attr-defined]
            user=r.history_user,  # type: ignore[attr-defined]
            client=r.client,  # type: ignore[attr-defined]
            task=r.task,  # type: ignore[attr-defined]
            name=r.name,  # type: ignore[attr-defined]
            description=r.description,  # type: ignore[attr-defined]
            document=r.document,  # type: ignore[attr-defined]
            action=r.action,  # type: ignore[attr-defined]
            roles=_roles(r.roles),  # type: ignore[attr-defined]
            parameters=_parameters(r.parameters),  # type: ignore[attr-defined]
            participant_parameters=_parameters(r.participant_parameters),  # type: ignore[attr-defined]
        )


def _pinned(
    row: object | None, protocol: models.Protocol | None
) -> ProtocolVersion | None:
    """The version an event pinned (the current one for records made before pins)."""
    if protocol is None:
        return None
    if row is None:
        row = logic.current_version(protocol)
    return ProtocolVersion.of(row, logic.version_number(row))


@kante.django_type(
    models.Protocol,
    filters=filters.ProtocolFilter,
    pagination=True,
    ordering=order.ProtocolOrder,
    description="A procedure: the roles its events fill, the parameters they carry, its written steps. Edited in place: every save is a version, and each event pins the version it followed",
)
class Protocol(OrgScoped):
    id: auto
    name: str
    description: str | None
    document: JSON | None = kante.django_field(
        description="The written procedure: a rich-text document (Plate nodes); `description` holds its text"
    )
    action: str | None
    created_at: datetime.datetime
    creator: User | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(description="The roles its events fill")
    def roles(self, info: Info) -> list[ProtocolRole]:
        return _roles(self.roles)

    @kante.django_field(description="The parameters each event carries")
    def parameters(self, info: Info) -> list[ProtocolParameter]:
        return _parameters(self.parameters)

    @kante.django_field(description="The parameters each participant carries")
    def participant_parameters(self, info: Info) -> list[ProtocolParameter]:
        return _parameters(self.participant_parameters)

    events: list["ProtocolEvent"] = kante.django_field(
        description="Its events, every version followed"
    )

    @kante.django_field(
        description="Every version, newest first: who changed what, when"
    )
    def versions(self, info: Info) -> list[ProtocolVersion]:
        rows = list(
            cast(models.Protocol, self)
            .provenance_entries.select_related("history_user", "client", "task")  # pyright: ignore[reportAttributeAccessIssue]
            .order_by("history_date", "history_id")
        )
        return [ProtocolVersion.of(row, n) for n, row in enumerate(rows, 1)][::-1]

    @kante.django_field(
        description="Its current version: what an event recorded now follows"
    )
    def version(self, info: Info) -> ProtocolVersion:
        row = logic.current_version(cast(models.Protocol, self))
        return ProtocolVersion.of(row, logic.version_number(row))


@kante.django_type(
    models.ProtocolEvent,
    filters=filters.ProtocolEventFilter,
    pagination=True,
    ordering=order.ProtocolEventOrder,
    description="One time a protocol was done. Immutable: a correction or a retraction supersedes it",
)
class ProtocolEvent(OrgScoped):
    id: auto
    protocol: Protocol

    @kante.django_field(
        description="The version of its protocol it followed, pinned when it was recorded"
    )
    def protocol_version(self, info: Info) -> ProtocolVersion:
        event = cast(models.ProtocolEvent, self)
        return cast(ProtocolVersion, _pinned(event.protocol_version, event.protocol))

    start: datetime.datetime
    end: datetime.datetime | None
    note: str | None
    retracts: bool
    created_at: datetime.datetime
    supersedes: "ProtocolEvent | None"
    superseded_by: list["ProtocolEvent"]
    participants: list["Participant"]
    creator: User | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Its parameter values, keyed as the protocol declares them"
    )
    def parameters(self, info: Info) -> JSON:
        return self.parameters


@kante.django_type(models.Participant, description="An entity in a role of an event")
class Participant(OrgScoped):
    id: auto
    event: ProtocolEvent
    entity: Entity
    role: str

    @kante.django_field(description="Its own parameter values (a reagent's volume)")
    def parameters(self, info: Info) -> JSON:
        return self.parameters


@kante.django_type(
    models.Project,
    filters=filters.ProjectFilter,
    pagination=True,
    ordering=order.ProjectOrder,
    description="One piece of work, such as a study: the entities added to it, and everything they are made of",
)
class Project(OrgScoped):
    id: auto
    name: str
    description: str | None
    created_at: datetime.datetime
    creator: User | None
    entities: list[Entity] = kante.django_field(
        description="Its members, as added; `entities(filters: {project})` lists them with their parts"
    )

    @kante.django_field(description="Whether you pinned it to your home")
    def pinned(self, info: Info) -> bool:
        return (
            cast(models.Project, self)
            .pinned_by.filter(id=info.context.request.user.id)
            .exists()
        )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="How many entities it covers: its members, and (`inherited`) their parts"
    )
    def entity_count(self, info: Info, inherited: bool = True) -> int:
        return len(logic.project_entity_ids(cast(models.Project, self), inherited))

    @kante.django_field(
        description="Scalars about its entities and their parts: measuring them, or computed one hop from data that does"
    )
    def scalars(
        self, info: Info, key: str | None = None
    ) -> list[core_types.ScalarDataset]:
        from core import models as core_models

        project = cast(models.Project, self)
        org = project.organization.pk
        ids = logic.scalar_ids_about(logic.project_entity_ids(project), org)
        scalars = core_models.ScalarDataset.objects.filter(
            pk__in=ids, organization__pk=org
        )
        return cast(
            list[core_types.ScalarDataset],
            list(scalars.filter(key=key) if key else scalars),
        )

    @kante.django_field(
        description="What was measured from the data pointing at its entities and their parts (MEASURED derivation edges), and from what was made from that data. Walked on every read, nothing stored; the first 100 pieces of data count"
    )
    def measured(self, info: Info) -> list[MeasuredNode]:
        from core.logic import measured as measured_logic

        ids = logic.project_entity_ids(cast(models.Project, self))
        found = measured_logic.measured_from(
            logic.mentioned_data(ids), organization=info.context.request.organization
        )
        # One row per value: listed under the nearest of the data, already first.
        seen: set[tuple[str, int]] = set()
        return [
            MeasuredNode.of(entry)
            for entry in found
            if (key := (entry.node.kind, entry.node.pk)) not in seen
            and not seen.add(key)
        ]


@kante.django_type(
    models.MeasurementEvent,
    filters=filters.MeasurementEventFilter,
    pagination=True,
    ordering=order.MeasurementEventOrder,
    description="One time data was acquired: when, following which protocol. Its MEASURES mentions say of what and where. Immutable: a correction or a retraction supersedes it",
)
class MeasurementEvent(OrgScoped):
    id: auto
    name: str | None
    protocol: Protocol | None

    @kante.django_field(
        description="The version of its protocol it followed, pinned when it was recorded"
    )
    def protocol_version(self, info: Info) -> ProtocolVersion | None:
        event = cast(models.MeasurementEvent, self)
        return _pinned(event.protocol_version, event.protocol)

    start: datetime.datetime
    end: datetime.datetime | None
    note: str | None
    retracts: bool
    created_at: datetime.datetime
    supersedes: "MeasurementEvent | None"
    superseded_by: list["MeasurementEvent"]
    creator: User | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Its parameter values, keyed as its protocol declares them"
    )
    def parameters(self, info: Info) -> JSON:
        return self.parameters

    @kante.django_field(
        description="The data it acquired, of what and where: the MEASURES mentions of every record of this measurement"
    )
    def measured(self, info: Info) -> list[InstanceMention]:
        chain = logic.measurement_chain(cast(models.MeasurementEvent, self))
        mentions = models.InstanceMention.objects.filter(event_id__in=chain)
        return cast(list[InstanceMention], list(mentions))
