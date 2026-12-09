"""The implicit role is `applied` now, not `reagent`: what names it is renamed.

Only where the protocol did not declare a `reagent` role of its own (the declared one keeps its
key): participations, read against the version their event followed, and the event rules and
blinding of projects, read against the protocol as it is.
"""

from django.db import migrations


def _declares(roles: list | None, key: str) -> bool:
    return any(role.get("key") == key for role in roles or [])


def _rename(apps, old: str, new: str) -> None:
    Protocol = apps.get_model("entity", "Protocol")
    ProtocolEvent = apps.get_model("entity", "ProtocolEvent")
    Participant = apps.get_model("entity", "Participant")
    Project = apps.get_model("entity", "Project")

    implicit_events = [
        pk
        for pk, pinned, current in ProtocolEvent.objects.values_list(
            "pk", "protocol_version__roles", "protocol__roles"
        )
        if not _declares(pinned if pinned is not None else current, old)
    ]
    Participant.objects.filter(event_id__in=implicit_events, role=old).update(role=new)

    implicit = {
        str(pk)
        for pk, roles in Protocol.objects.values_list("pk", "roles")
        if not _declares(roles, old)
    }
    for project in Project.objects.all():
        groups = [
            {**g, "rule": {**g["rule"], "role": new}}
            if g.get("rule", {}).get("role") == old
            and str(g["rule"].get("protocol")) in implicit
            else g
            for g in project.groups or []
        ]
        blind_to = [
            {**b, "roles": [new if r == old else r for r in b.get("roles") or []]}
            if str(b.get("protocol")) in implicit
            else b
            for b in project.blind_to or []
        ]
        if groups != (project.groups or []) or blind_to != (project.blind_to or []):
            Project.objects.filter(pk=project.pk).update(
                groups=groups, blind_to=blind_to
            )


def to_applied(apps, schema_editor) -> None:
    _rename(apps, "reagent", "applied")


def to_reagent(apps, schema_editor) -> None:
    _rename(apps, "applied", "reagent")


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0017_entity_field_behaviours"),
    ]

    operations = [
        migrations.RunPython(to_applied, to_reagent),
    ]
