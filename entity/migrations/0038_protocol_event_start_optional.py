"""A protocol event's start may be unknown."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('entity', '0037_kind_stains'),
    ]

    operations = [
        migrations.AlterField(
            model_name='protocolevent',
            name='start',
            field=models.DateTimeField(blank=True, help_text='When it began; null when no one knows', null=True),
        ),
    ]
