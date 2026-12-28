"""Every field that reads an event, a participation, or recorded parameters and attributes has
been looked at for blinding: a new one fails here until it is listed with how it stands.

This proves each was reviewed, not that blinding holds on it; the GAP entries are paths where a
blind reader can reach an event its blinding hides (``hide: ALL``)."""

from graphql import GraphQLInterfaceType, GraphQLObjectType, get_named_type

from mikro_server.schema import schema

#: Guarded where it is resolved: the Event type strips parameters, participants and versions of
#: withheld events, its queryset drops hidden ones, and these resolvers check the view.
GUARDED = "guarded"
#: A declaration or a store's own metadata: what may be recorded, never what was.
DECLARED = "declared"
#: Read only as the writer's answer, or only by the project's owner.
OWN = "own"
#: Measurements only: blinding hides procedures, never measurements.
MEASUREMENT = "measurement"
#: An event reached through a key: the Event type guards its parameters and participants, but a
#: hidden (``ALL``) event is shown, with its name and protocol.
GAP = "gap"

REVIEWED = {
    "AttributeChange.attributes": GUARDED,
    "BlindAttributes.attributes": OWN,
    "BusyTime.event": GAP,
    "Entity.attributes": GUARDED,
    "Entity.history": GUARDED,
    "Entity.measurements": MEASUREMENT,
    "EntityKind.attributes": DECLARED,
    "Event.parameters": GUARDED,
    "Event.participants": GUARDED,
    "EventVersion.parameters": GUARDED,
    "InstanceMention.measurement": MEASUREMENT,
    "KonnektionStore.attributes": DECLARED,
    "LookupStep.attributes": DECLARED,
    "Mutation.recordEvent": OWN,
    "Mutation.updateEvent": OWN,
    "Participant.event": GUARDED,
    "Participant.madeFrom": GUARDED,
    "Participant.madeInto": GUARDED,
    "Participant.parameters": GUARDED,
    "ParticipantChange.parameters": GUARDED,
    "Placement.event": GAP,
    "Placement.removalEvent": GAP,
    "PlannedEvent.afterEvent": GAP,
    "PlannedEvent.event": GAP,
    "PlannedEvent.parameters": GAP,
    "Project.blindings": OWN,
    "Protocol.events": GUARDED,  # through Event.get_queryset, as a related list
    "Protocol.parameters": DECLARED,
    "ProtocolRole.parameters": DECLARED,
    "ProtocolVersion.parameters": DECLARED,
    "Query.event": GUARDED,
    "Query.events": GUARDED,
    "ReadoutCandidate.event": GUARDED,
    "Relation.event": GAP,
    "SampleDye.events": GUARDED,
    "ScheduleStep.parameters": GAP,
    "ShownKind.events": GAP,
    "SpecimenFrame.event": GAP,
    "ZarrStore.attributes": DECLARED,
}

READS = {"Event", "Participant", "ProjectBlinding"}
VALUES = {"parameters", "attributes"}


def test_every_field_reading_what_blinding_hides_was_reviewed() -> None:
    built = schema._schema
    found = {
        f"{name}.{field}"
        for name, type_ in built.type_map.items()
        if not name.startswith("__")
        and isinstance(type_, GraphQLObjectType | GraphQLInterfaceType)
        for field, spec in type_.fields.items()
        if get_named_type(spec.type).name in READS or field in VALUES
    }
    assert found - REVIEWED.keys() == set(), (
        "new fields read events, participations, parameters or attributes: "
        "check them against entity.blinding and list them in REVIEWED"
    )
    assert REVIEWED.keys() - found == set(), "gone from the schema: take them out"
