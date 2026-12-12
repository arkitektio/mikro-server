"""Fill 0024's columns from what was already recorded: each row's creation history entry ("+"),
a whole lens from its container, a layer from its scene. A crop lens stays empty: no record
says which app cut it. Values already set are kept."""

from django.db import migrations

#: Tables with a history, and the columns 0024 gave them beyond the client.
HISTORIED = {
    "annotationcollection": (),
    "annotation": (),
    "arraydataset": (),
    "animation": (),
    "scenesnapshot": (),
    "folder": (),
    "file": (),
    "filelink": (),
    "sparsedataset": (),
    "tabledataset": (),
    "coordinatesystem": ("task",),
    "transformation": ("task",),
    "meshcollection": ("task",),
    "networkcollection": ("task",),
    "fixture": ("task",),
    "scene": ("task", "user"),
    "metaschema": ("task", "user"),
}

#: Lens kind table -> (container column, container table, selection column).
LENSES = {
    "arraylens": ("dataset_id", "arraydataset", "slices"),
    "tablelens": ("table_dataset_id", "tabledataset", "windows"),
    "sparselens": ("sparse_dataset_id", "sparsedataset", "windows"),
    "meshlens": ("mesh_collection_id", "meshcollection", "windows"),
    "networklens": ("network_collection_id", "networkcollection", "windows"),
    "fixturelens": ("fixture_id", "fixture", "windows"),
    "annotationlens": ("annotation_collection_id", "annotationcollection", "windows"),
}


def _from_history(model: str, extra: tuple[str, ...]) -> str:
    sets = ["creator_client_id = COALESCE(t.creator_client_id, s.client_id)"]
    if "task" in extra:
        sets += [
            "created_through_id = COALESCE(t.created_through_id, s.task_id)",
            "created_through_by_id = COALESCE(t.created_through_by_id, s.assigner_id)",
        ]
    if "user" in extra:
        sets.append("creator_id = COALESCE(t.creator_id, s.history_user_id)")
    return f"""
        UPDATE core_{model} AS t SET {", ".join(sets)}
        FROM (
            SELECT DISTINCT ON (h.id) h.id, h.client_id, h.task_id, h.history_user_id, k.assigner_id
            FROM core_historical{model} AS h
            LEFT JOIN koherent_task AS k ON k.id = h.task_id
            WHERE h.history_type = '+'
            ORDER BY h.id, h.history_date
        ) AS s
        WHERE s.id = t.id
    """


def _whole_lens(
    table: str, container: str, container_table: str, selection: str
) -> str:
    return f"""
        UPDATE core_lens AS l SET creator_client_id = c.creator_client_id
        FROM core_{table} AS k JOIN core_{container_table} AS c ON c.id = k.{container}
        WHERE k.lens_ptr_id = l.id AND l.creator_client_id IS NULL
          AND COALESCE(k.{selection}, '[]'::jsonb) = '[]'::jsonb
    """


LAYERS = """
    UPDATE core_layer AS l SET
        creator_client_id = COALESCE(l.creator_client_id, s.creator_client_id),
        creator_id = COALESCE(l.creator_id, s.creator_id),
        created_through_id = COALESCE(l.created_through_id, s.created_through_id),
        created_through_by_id = COALESCE(l.created_through_by_id, s.created_through_by_id)
    FROM core_scene AS s
    WHERE s.id = l.scene_id
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0024_made_columns"),
        ("koherent", "0005_task_action"),
    ]

    operations = [
        *(
            migrations.RunSQL(_from_history(model, extra), migrations.RunSQL.noop)
            for model, extra in HISTORIED.items()
        ),
        *(
            migrations.RunSQL(_whole_lens(table, *spec), migrations.RunSQL.noop)
            for table, spec in LENSES.items()
        ),
        migrations.RunSQL(LAYERS, migrations.RunSQL.noop),
    ]
