"""Fill `EntityAncestry` from `part_of` for the entities made before it existed. Alone, as a data step."""

from django.db import migrations

BACKFILL = """
WITH RECURSIVE up(descendant, ancestor, depth) AS (
    SELECT id, id, 0 FROM entity_entity
    UNION ALL
    SELECT up.descendant, e.part_of_id, up.depth + 1 FROM entity_entity e
    JOIN up ON e.id = up.ancestor
    WHERE e.part_of_id IS NOT NULL AND up.depth < 32
)
INSERT INTO entity_entityancestry (ancestor_id, descendant_id, depth)
SELECT ancestor, descendant, depth FROM up
ON CONFLICT (descendant_id, ancestor_id) DO NOTHING
"""


class Migration(migrations.Migration):
    dependencies = [("entity", "0029_entity_ancestry")]

    operations = [migrations.RunSQL(BACKFILL, migrations.RunSQL.noop)]
