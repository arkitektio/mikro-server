"""Stored kind references become kind ids (as strings), not keys.

Protocol roles (and every saved version of them), project slots, the
`with` of slot and group rules, and blinded attributes named kinds by key;
they name them by id now. A key with no kind in its organization fails the
migration: dropping it would widen what a role or slot admits.
"""

from django.db import migrations


def _rules(project):
    for slot in project.layout or []:
        if slot.get("include"):
            yield slot["include"]
    for group in project.groups or []:
        if group.get("rule"):
            yield group["rule"]


def _convert(apps, to_id: bool) -> None:
    EntityKind = apps.get_model("entity", "EntityKind")
    by_key, by_id = {}, {}
    for pk, org, key in EntityKind.objects.values_list("pk", "organization_id", "key"):
        by_key[(org, key)] = str(pk)
        by_id[str(pk)] = key

    def one(org, ref, where):
        ref = str(ref)
        if to_id:
            if ref.isdigit():
                return ref
            if (org, ref) not in by_key:
                raise RuntimeError(f"{where}: no kind `{ref}` in organization {org}")
            return by_key[(org, ref)]
        if not ref.isdigit():
            return ref
        if ref not in by_id:
            raise RuntimeError(f"{where}: no kind {ref}")
        return by_id[ref]

    for model in ("Protocol", "HistoricalProtocol"):
        for row in (
            apps.get_model("entity", model).objects.exclude(roles=None).iterator()
        ):
            roles = row.roles or []
            for role in roles:
                if role.get("kinds"):
                    role["kinds"] = [
                        one(
                            row.organization_id,
                            k,
                            f"{model} {row.pk} role {role.get('key')}",
                        )
                        for k in role["kinds"]
                    ]
            type(row).objects.filter(pk=row.pk).update(roles=roles)

    for project in apps.get_model("entity", "Project").objects.iterator():
        where = f"Project {project.pk}"
        org = project.organization_id
        for slot in project.layout or []:
            if slot.get("kinds"):
                slot["kinds"] = [one(org, k, where) for k in slot["kinds"]]
        for rule in _rules(project):
            with_ = rule.get("with") or {}
            if with_.get("kind"):
                with_["kind"] = one(org, with_["kind"], where)
        for spec in project.blind_attributes or []:
            spec["kind"] = one(org, spec["kind"], where)
        type(project).objects.filter(pk=project.pk).update(
            layout=project.layout,
            groups=project.groups,
            blind_attributes=project.blind_attributes,
        )


def to_ids(apps, schema_editor):
    _convert(apps, to_id=True)


def to_keys(apps, schema_editor):
    _convert(apps, to_id=False)


class Migration(migrations.Migration):
    dependencies = [("entity", "0019_project_readouts")]

    operations = [migrations.RunPython(to_ids, to_keys)]
