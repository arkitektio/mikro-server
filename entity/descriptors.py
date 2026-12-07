"""What a hub knows of an entity or an event without asking: its kind, its protocol."""

from entity import models


def entity_descriptors(entity: models.Entity) -> dict[str, str]:
    return {"@mikro/entity_kind": entity.kind.key}


def protocol_event_descriptors(event: models.ProtocolEvent) -> dict[str, str]:
    return {"@mikro/protocol": event.protocol.name}


def measurement_event_descriptors(event: models.MeasurementEvent) -> dict[str, str]:
    return {"@mikro/protocol": event.protocol.name} if event.protocol else {}
