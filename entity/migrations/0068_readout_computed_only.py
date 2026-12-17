from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0067_protocol_thing_slots"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectreadout",
            name="computed_only",
            field=models.BooleanField(
                db_default=False,
                default=False,
                help_text="Leave out whatever a person judged, and whatever was made from it",
            ),
        ),
        migrations.AlterField(
            model_name="projectreadout",
            name="path",
            field=models.JSONField(
                blank=True,
                help_text="The row path: `{feature, protocol?, steps: [{app?, action?, kinds?, direct, origin?, key?}], pick}` -- from the data measuring each member down its lineage to the table TABLE columns read; null for none",
                null=True,
            ),
        ),
    ]
