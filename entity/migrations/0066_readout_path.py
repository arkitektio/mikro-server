from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0065_protocol_setup_need"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectreadout",
            name="path",
            field=models.JSONField(
                blank=True,
                help_text="The row path: `{feature, protocol?, steps: [{app?, action?, kinds?, direct}], grain, pick}` -- from the data measuring each member down its lineage to the table TABLE columns read; null for none",
                null=True,
            ),
        ),
    ]
