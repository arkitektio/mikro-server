"""A CHOICE's choices become `{value, label?, description?}`: `"female"` is `{"value": "female"}`."""

from django.apps.registry import Apps
from django.db import migrations


def _specs(specs: list, to_objects: bool) -> tuple[list, bool]:
    changed = False
    for spec in specs or []:
        choices = spec.get("choices")
        if not choices:
            continue
        if to_objects and isinstance(choices[0], str):
            spec["choices"] = [{"value": c} for c in choices]
            changed = True
        elif not to_objects and isinstance(choices[0], dict):
            spec["choices"] = [c["value"] for c in choices]
            changed = True
    return specs, changed


def _convert(apps: Apps, to_objects: bool) -> None:
    for row in apps.get_model("entity", "EntityKind").objects.all():
        row.attributes, a = _specs(row.attributes, to_objects)
        row.archived_attributes, b = _specs(row.archived_attributes, to_objects)
        if a or b:
            row.save(update_fields=["attributes", "archived_attributes"])
    for name in ("Protocol", "HistoricalProtocol"):
        for row in apps.get_model("entity", name).objects.all():
            row.parameters, changed = _specs(row.parameters, to_objects)
            for role in row.roles or []:
                role["parameters"], c = _specs(role.get("parameters") or [], to_objects)
                changed = changed or c
            if changed:
                type(row).objects.filter(pk=row.pk).update(
                    parameters=row.parameters, roles=row.roles
                )


class Migration(migrations.Migration):
    dependencies = [("entity", "0043_kind_symbol")]

    operations = [
        migrations.RunPython(
            lambda apps, _: _convert(apps, True), lambda apps, _: _convert(apps, False)
        )
    ]
