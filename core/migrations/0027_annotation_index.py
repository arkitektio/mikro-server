"""A shape's index in its collection, the collection's high-water mark, and an annotation layer's colourings.

Existing shapes are numbered 1..n per collection in pk order (the order they were drawn), and
each mark is set to its collection's count.
"""

from django.db import migrations, models

INDEX_HELP = "The shape's index in its collection: positive, unique there, never handed out twice. What a table keyed by the collection reads"
MARK_HELP = "The highest index this collection has handed out. The next unrequested shape takes the one above, so a deleted shape's index is not reused"
COLOR_BYS_HELP = "(annotation) The colourings this layer offers, in the order a picker should show them. Each colours shapes by a column of a table this collection keys. Empty means each shape takes its own stroke and fill"

NUMBER_SHAPES = """
UPDATE core_annotation AS a SET "index" = n.rn
FROM (
    SELECT id, row_number() OVER (PARTITION BY collection_id ORDER BY id) AS rn
    FROM core_annotation
) AS n
WHERE a.id = n.id;
UPDATE core_annotationcollection AS c SET index_high_water = COALESCE(
    (SELECT max(a."index") FROM core_annotation AS a WHERE a.collection_id = c.id), 0
);
"""


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0026_task_reverse_names"),
    ]

    operations = [
        migrations.AddField(
            model_name="annotation",
            name="index",
            field=models.PositiveIntegerField(
                blank=True, help_text=INDEX_HELP, null=True
            ),
        ),
        migrations.AddField(
            model_name="historicalannotation",
            name="index",
            field=models.PositiveIntegerField(
                blank=True, help_text=INDEX_HELP, null=True
            ),
        ),
        migrations.AddField(
            model_name="annotationcollection",
            name="index_high_water",
            field=models.PositiveIntegerField(default=0, help_text=MARK_HELP),
        ),
        migrations.AddField(
            model_name="historicalannotationcollection",
            name="index_high_water",
            field=models.PositiveIntegerField(default=0, help_text=MARK_HELP),
        ),
        migrations.AddField(
            model_name="layer",
            name="annotation_color_bys",
            field=models.JSONField(blank=True, default=list, help_text=COLOR_BYS_HELP),
        ),
        migrations.RunSQL(NUMBER_SHAPES, reverse_sql=migrations.RunSQL.noop),
        migrations.AddConstraint(
            model_name="annotation",
            constraint=models.UniqueConstraint(
                fields=("collection", "index"), name="annotation_index_per_collection"
            ),
        ),
    ]
