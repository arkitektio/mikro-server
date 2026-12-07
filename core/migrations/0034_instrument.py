"""Light paths become instruments stored by content, and states that name them.

Each anchor's graph becomes an instrument with authored ids (kind and label, ports by
name), and the anchor's optikit state names it with every element engaged. What was
behaviour on the graph -- laser power, detector gain, pinhole diameter, shutter, angles,
edge beams -- moves into that state.
"""

import re

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

#: Element fields that were behaviour, and the state slot each moves to (None: a setting).
_MOVED = {
    ("LASER", "power"): "power",
    ("DETECTOR", "gain"): "gain",
    ("DETECTOR", "amplifier_gain_db"): None,
    ("SHUTTER", "gain"): None,
    ("SHUTTER", "is_open"): "open",
    ("PINHOLE", "diameter"): "diameter",
    ("APERTURE", "diameter"): "diameter",
    ("POLARIZER", "angle_deg"): "angle",
    ("WAVEPLATE", "angle_deg"): "angle",
}
_BEHAVIOUR = {"power", "gain", "amplifier_gain_db", "is_open", "diameter"}


def _unique(base: str, taken: set[str]) -> str:
    name, n = base, 1
    while name in taken:
        n += 1
        name = f"{base}-{n}"
    taken.add(name)
    return name


def convert(old: dict) -> tuple[dict, list[dict], list[dict]]:
    """An old graph as an instrument graph, its element states, and its beams."""
    ids: dict[str, str] = {}
    ports: dict[tuple[str, str], str] = {}
    taken: set[str] = set()
    elements, states = [], []
    for element in old.get("elements", []):
        kind = element["kind"]
        slug = re.sub(r"[^a-z0-9]+", "-", f"{kind}-{element['label']}".lower()).strip(
            "-"
        )
        new_id = ids[element["id"]] = _unique(slug or kind.lower(), taken)
        state: dict = {"element": new_id, "engaged": True, "settings": []}
        dropped = _BEHAVIOUR | (
            {"angle_deg"} if kind in ("POLARIZER", "WAVEPLATE") else set()
        )
        new = {k: v for k, v in element.items() if k not in dropped}
        for (moved_kind, field), slot in _MOVED.items():
            value = element.get(field)
            if moved_kind != kind or value is None:
                continue
            if slot == "angle":
                state["angle"] = f"{value} degree"
            elif slot is None:
                state["settings"].append({"name": field, "number": float(value)})
            else:
                state[slot] = value
        new["id"] = new_id
        port_names: set[str] = set()
        new["ports"] = []
        for port in element.get("ports", []):
            name = _unique(port["name"], port_names)
            ports[(element["id"], port["id"])] = name
            new["ports"].append({**port, "id": name})
        elements.append(new)
        states.append(state)
    edges, beams, edge_ids = [], [], set()
    for edge in old.get("edges", []):
        source, target = (
            ids.get(edge["source_element_id"]),
            ids.get(edge["target_element_id"]),
        )
        source_port = ports.get((edge["source_element_id"], edge["source_port_id"]))
        target_port = ports.get((edge["target_element_id"], edge["target_port_id"]))
        if None in (source, target, source_port, target_port):
            continue  # an edge to nothing never drew
        edge_id = _unique(f"{source}:{source_port}->{target}:{target_port}", edge_ids)
        beam = {k: v for k, v in (edge.get("beam") or {}).items() if v is not None}
        if beam:
            beams.append({"edge": edge_id, **beam})
        rest = {k: v for k, v in edge.items() if k != "beam"}
        edges.append(
            {
                **rest,
                "id": edge_id,
                "source_element_id": source,
                "source_port_id": source_port,
                "target_element_id": target,
                "target_port_id": target_port,
            }
        )
    return {"elements": elements, "edges": edges, "groups": []}, states, beams


def forward(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    from lightpath.objects.models import LightpathGraphModel, instrument_ref
    from optikit.models import OptikitStateModel

    LightPath = apps.get_model("core", "LightPath")
    OptikitState = apps.get_model("core", "OptikitState")
    Instrument = apps.get_model("core", "Instrument")
    for light_path in LightPath.objects.select_related("anchor"):
        graph, states, beams = convert(light_path.graph or {})
        model = LightpathGraphModel(**graph)
        ref = instrument_ref(model)
        Instrument.objects.get_or_create(
            organization_id=light_path.anchor.organization_id,
            ref=ref,
            defaults={"graph": model.model_dump(mode="json")},
        )
        spoke, _ = OptikitState.objects.get_or_create(
            anchor_id=light_path.anchor_id, defaults={"state": {}}
        )
        state = {
            **(spoke.state or {}),
            "instrument": ref,
            "elements": states,
            "beams": beams,
        }
        spoke.state = OptikitStateModel(**state).against(model).model_dump()
        spoke.save(update_fields=["state"])


class Migration(migrations.Migration):
    dependencies = [
        ("authentikate", "0008_organization_identifier"),
        ("core", "0033_scalar_dataset"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Instrument",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "ref",
                    models.CharField(
                        help_text="`sha256:` and the hex digest of the instrument's canonical JSON",
                        max_length=71,
                    ),
                ),
                (
                    "graph",
                    models.JSONField(
                        help_text="The instrument's elements, edges and groups"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        auto_now_add=True,
                        help_text="When this instrument was first stored",
                    ),
                ),
                (
                    "creator",
                    models.ForeignKey(
                        blank=True,
                        help_text="The user that first stored this instrument",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        help_text="The organization this instrument belongs to",
                        on_delete=django.db.models.deletion.CASCADE,
                        to="authentikate.organization",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "ref"),
                        name="unique_instrument_ref_per_org",
                    )
                ],
            },
        ),
        migrations.RunPython(forward, migrations.RunPython.noop),
        migrations.DeleteModel(name="LightPath"),
    ]
