"""What a hub knows of an entity or an event without asking: its kind, its protocol."""

from entity import models


def entity_descriptors(entity: models.Entity) -> dict[str, str]:
    return {"@mikro/entity_kind": entity.kind.key}


def event_descriptors(event: models.Event) -> dict[str, str]:
    known = {"@mikro/event_category": str(event.category)}
    if event.protocol is not None:
        known["@mikro/protocol"] = event.protocol.name
    return known
