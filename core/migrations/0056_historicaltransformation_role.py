from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0055_transformation_role'),
    ]

    operations = [
        migrations.AddField(
            model_name='historicaltransformation',
            name='role',
            field=models.CharField(blank=True, help_text='On a derivation edge: the part the source played, in the words of the app that says so (`traced_on`, `corrected`). Nothing here acts on it. Null when unsaid', max_length=100, null=True),
        ),
    ]
