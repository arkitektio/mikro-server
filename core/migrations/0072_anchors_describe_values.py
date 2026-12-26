"""An anchor says what values are: the spokes that said how they were recorded are gone."""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("core", "0071_recorded_facts_leave_the_anchor")]

    operations = [
        migrations.DeleteModel(name=name)
        for name in (
            "AcquisitionMetadata",
            "AcquisitionWindow",
            "CtState",
            "EmState",
            "MrState",
            "OmeMetadata",
            "OptikitState",
            "RigState",
        )
    ]
