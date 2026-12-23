import django_choices_field.fields
from django.db import migrations

import core.enums

FIELD = {
    "blank": True,
    "null": True,
    "choices_enum": core.enums.SourceCompressionChoices,
    "help_text": "What compression had done to its values before it came here. Null means nobody said. A root's: data computed here is what its sources are",
}


class Migration(migrations.Migration):
    dependencies = [("core", "0061_em_state")]

    operations = [
        migrations.AddField(
            model_name=name,
            name="source_compression",
            field=django_choices_field.fields.TextChoicesField(**FIELD),
        )
        for name in ("arraydataset", "historicalarraydataset")
    ]
