from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0054_orkestrator_traced_on'),
    ]

    operations = [
        migrations.AddField(
            model_name='transformation',
            name='role',
            field=models.CharField(blank=True, help_text='On a derivation edge: the part the source played, in the words of the app that says so (`traced_on`, `corrected`). Nothing here acts on it. Null when unsaid', max_length=100, null=True),
        ),
    ]
