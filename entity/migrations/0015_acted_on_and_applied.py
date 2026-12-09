"""IN splits in two: a role whose admitted kinds are all reagents is APPLIED, any other ACTED_ON.

The same rule `logic.inferred_direction` applies to a role declared without a direction, and the
implicit `reagent` role is APPLIED. History rows are rewritten too: an event reads the roles of
the version it pinned, and those must parse.
"""

from django.db import migrations

REAGENT = "REAGENT"


def _split(role: dict, categories_of: dict[str, str]) -> dict:
    if role.get("direction", "IN") != "IN":
        return role
    admitted = [
        *(role.get("categories") or []),
        *(categories_of.get(key, "OTHER") for key in role.get("kinds") or []),
    ]
    reagent = role.get("key") == "reagent" or (
        bool(admitted) and all(c == REAGENT for c in admitted)
    )
    return {**role, "direction": "APPLIED" if reagent else "ACTED_ON"}


def _join(role: dict, _categories_of: dict[str, str]) -> dict:
    if role.get("direction") in ("ACTED_ON", "APPLIED"):
        return {**role, "direction": "IN"}
    return role


def _rewrite(apps, change) -> None:
    kinds = apps.get_model("entity", "EntityKind")
    categories: dict[int, dict[str, str]] = {}
    for org, key, category in kinds.objects.values_list(
        "organization_id", "key", "category"
    ):
        categories.setdefault(org, {})[key] = category
    for name in ("Protocol", "HistoricalProtocol"):
        model = apps.get_model("entity", name)
        for pk, org, roles in model.objects.values_list(
            "pk", "organization_id", "roles"
        ):
            rewritten = [change(r, categories.get(org, {})) for r in roles or []]
            if rewritten != roles:
                model.objects.filter(pk=pk).update(roles=rewritten)


def split_in(apps, schema_editor) -> None:
    _rewrite(apps, _split)


def join_in(apps, schema_editor) -> None:
    _rewrite(apps, _join)


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0014_role_directions"),
    ]

    operations = [
        migrations.RunPython(split_in, join_in),
    ]
