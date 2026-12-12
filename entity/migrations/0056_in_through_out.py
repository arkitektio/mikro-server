"""ACTED_ON → THROUGH, APPLIED → IN; protocols made from the obvious; existing events linked by it.

A heuristic, to be checked: an OUT role is made from every declared IN and THROUGH role, a THROUGH
role from every IN role and the implicit `applied`. An occurrence's OUT participants are made from
its THROUGH ones (a litter from its parents).
"""

from django.db import migrations

RENAMED = {"ACTED_ON": "THROUGH", "APPLIED": "IN"}
IMPLICIT = "applied"


def _roles(roles: list | None) -> list:
    """The roles renamed, each OUT and THROUGH role given a default `made_from` unless it has one."""
    roles = [
        {**r, "direction": RENAMED.get(r.get("direction"), r.get("direction"))}
        for r in roles or []
    ]
    declared = {r["key"]: r["direction"] for r in roles}
    for role in roles:
        if role.get("made_from"):
            continue
        if role["direction"] == "OUT":
            sources = [k for k, d in declared.items() if d in ("IN", "THROUGH")]
        elif role["direction"] == "THROUGH":
            sources = [k for k, d in declared.items() if d == "IN"]
            if IMPLICIT not in declared:
                sources.append(IMPLICIT)
        else:
            continue
        sources = [k for k in sources if k != role["key"]]
        if sources:
            role["made_from"] = sources
    return roles


def forward(apps, schema_editor) -> None:  # noqa: ANN001 -- a RunPython callable
    Protocol = apps.get_model("entity", "Protocol")
    HistoricalProtocol = apps.get_model("entity", "HistoricalProtocol")
    Participant = apps.get_model("entity", "Participant")
    Event = apps.get_model("entity", "Event")
    Source = apps.get_model("entity", "ParticipantSource")

    for model in (Protocol, HistoricalProtocol):
        for row in model.objects.all().iterator():
            roles = _roles(row.roles)
            if roles != row.roles:
                model.objects.filter(pk=row.pk).update(roles=roles)
    for old, new in RENAMED.items():
        Participant.objects.filter(direction=old).update(direction=new)

    links = []
    events = (
        Event.objects.filter(participants__isnull=False)
        .distinct()
        .values_list("pk", "protocol_id", "protocol_version__roles", "protocol__roles")
    )
    for pk, protocol, pinned, current in events.iterator():
        rows = list(
            Participant.objects.filter(event_id=pk).values_list(
                "pk", "organization_id", "role", "direction"
            )
        )
        by_role: dict[str, list[int]] = {}
        for p, _, role, _ in rows:
            by_role.setdefault(role, []).append(p)
        declared = {
            r["key"]: r for r in (pinned if pinned is not None else current) or []
        }
        for p, organization, role, direction in rows:
            if protocol is not None:
                made_from = (declared.get(role) or {}).get("made_from") or []
                if role == IMPLICIT or (role not in declared and direction != "OUT"):
                    made_from = []
                sources = [s for key in made_from for s in by_role.get(key, [])]
            elif direction == "OUT":
                sources = [s for s, _, _, d in rows if d == "THROUGH"]
            else:
                sources = []
            links += [
                Source(organization_id=organization, participant_id=p, source_id=s)
                for s in dict.fromkeys(sources)
                if s != p
            ]
    Source.objects.bulk_create(links, batch_size=1000)


class Migration(migrations.Migration):
    dependencies = [("entity", "0055_participant_sources")]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
