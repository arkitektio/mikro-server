"""Behaviours different for each entity mark a column: values move into the entities' attributes.

An EXPIRES kind marks a DATE column `expires_on`, and each entity's expiry
moves into it (its history too). A CARRIES kind becomes BEARS, different for
each entity: it marks a KINDS column `bears`, and each entity's carried kinds
move into it. A kind already holding a column of that key in another type
gets the key with a number after it.
"""

from django.db import migrations


def _column(kind, key: str, type_: str) -> str:
    taken = {a["key"]: a for a in [*kind.attributes, *kind.archived_attributes]}
    name, n = key, 2
    while name in taken and taken[name]["type"] != type_:
        name, n = f"{key}_{n}", n + 1
    if name not in {a["key"] for a in kind.attributes}:
        kind.archived_attributes = [a for a in kind.archived_attributes if a["key"] != name]
        kind.attributes = [*kind.attributes, {"key": name, "type": type_}]
        kind.save(update_fields=["attributes", "archived_attributes"])
    return name


def forward(apps, schema_editor):
    KindBehaviour = apps.get_model("entity", "KindBehaviour")
    Entity = apps.get_model("entity", "Entity")
    HistoricalEntity = apps.get_model("entity", "HistoricalEntity")
    CarriedKind = apps.get_model("entity", "CarriedKind")
    for row in KindBehaviour.objects.filter(type="EXPIRES", attribute=None, expires_on=None):
        key = _column(row.kind, "expires_on", "DATE")
        row.attribute = key
        row.save(update_fields=["attribute"])
        for model in (Entity, HistoricalEntity):
            for entity in model.objects.filter(kind_id=row.kind_id).exclude(expires_on=None):
                entity.attributes = {**(entity.attributes or {}), key: entity.expires_on.isoformat()}
                model.objects.filter(pk=entity.pk).update(attributes=entity.attributes)
    # CARRIES is no longer a choice the model takes: its rows are read and rewritten in SQL only.
    EntityKind = apps.get_model("entity", "EntityKind")
    table = KindBehaviour._meta.db_table
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(f"SELECT id, kind_id FROM {table} WHERE type = 'CARRIES'")
        carrying = cursor.fetchall()
    for pk, kind_id in carrying:
        key = _column(EntityKind.objects.get(pk=kind_id), "bears", "KINDS")
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {table} SET type = 'BEARS', attribute = %s WHERE id = %s",
                [key, pk],
            )
        carried: dict[int, list[str]] = {}
        for entity_id, borne in CarriedKind.objects.filter(entity__kind_id=kind_id).values_list("entity_id", "kind_id"):
            carried.setdefault(entity_id, []).append(str(borne))
        for entity in Entity.objects.filter(pk__in=carried):
            entity.attributes = {**(entity.attributes or {}), key: sorted(carried[entity.pk], key=int)}
            Entity.objects.filter(pk=entity.pk).update(attributes=entity.attributes)


def backward(apps, schema_editor):
    KindBehaviour = apps.get_model("entity", "KindBehaviour")
    Entity = apps.get_model("entity", "Entity")
    CarriedKind = apps.get_model("entity", "CarriedKind")
    for row in KindBehaviour.objects.filter(type="EXPIRES").exclude(attribute=None):
        for entity in Entity.objects.filter(kind_id=row.kind_id, attributes__has_key=row.attribute):
            Entity.objects.filter(pk=entity.pk).update(expires_on=entity.attributes[row.attribute])
        row.attribute = None
        row.save(update_fields=["attribute"])
    for row in KindBehaviour.objects.filter(type="BEARS").exclude(attribute=None):
        for entity in Entity.objects.filter(kind_id=row.kind_id, attributes__has_key=row.attribute):
            CarriedKind.objects.bulk_create(
                [CarriedKind(entity=entity, kind_id=int(k)) for k in entity.attributes[row.attribute]],
                ignore_conflicts=True,
            )
        with schema_editor.connection.cursor() as cursor:
            cursor.execute(
                f"UPDATE {KindBehaviour._meta.db_table} SET type = 'CARRIES', attribute = NULL WHERE id = %s",
                [row.pk],
            )
    KindBehaviour.objects.exclude(attribute=None).delete()


class Migration(migrations.Migration):
    dependencies = [("entity", "0023_behaviour_scope")]

    operations = [migrations.RunPython(forward, backward)]
