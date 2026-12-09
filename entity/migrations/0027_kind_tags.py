"""Kinds carry tags (`antibody`, `virus`): a protocol role can admit every kind carrying one."""

import django.contrib.postgres.fields
import django.contrib.postgres.indexes
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("entity", "0026_relations")]

    operations = [
        migrations.AddField(
            model_name="entitykind",
            name="tags",
            field=django.contrib.postgres.fields.ArrayField(
                base_field=models.CharField(max_length=64),
                blank=True,
                default=list,
                help_text="The words it is filed under (`antibody`, `virus`): a protocol role can admit every kind carrying one",
                size=None,
            ),
        ),
        migrations.AddIndex(
            model_name="entitykind",
            index=django.contrib.postgres.indexes.GinIndex(
                fields=["tags"], name="entity_kind_tags_gin"
            ),
        ),
    ]
