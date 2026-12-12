"""Every event made before its category was a descriptor says it now (a save would; these were copied or renamed)."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("entity", "0049_measurements_dropped")]

    operations = [
        migrations.RunSQL(
            "UPDATE entity_event SET stored_descriptors = "
            "COALESCE(stored_descriptors, '{}'::jsonb) || jsonb_build_object('@mikro/event_category', category)",
            migrations.RunSQL.noop,
        )
    ]
