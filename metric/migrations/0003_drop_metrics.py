from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("metric", "0002_made_columns"),
    ]

    operations = [
        migrations.DeleteModel(name="Metric"),
        migrations.DeleteModel(name="MetricTarget"),
    ]
