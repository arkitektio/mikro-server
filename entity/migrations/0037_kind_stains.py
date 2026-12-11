"""STAINS: a kind's absorbance peak and reference stain vector."""

import django.contrib.postgres.fields
import kanne_server.fields
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('entity', '0036_measurement_constraints'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='kindbehaviour',
            name='each_ones_own_marks_a_column',
        ),
        migrations.RemoveConstraint(
            model_name='kindbehaviour',
            name='one_behaviour_each',
        ),
        migrations.AddField(
            model_name='kindbehaviour',
            name='absorbance',
            field=kanne_server.fields.QuantityField(base_unit='picometer', blank=True, help_text='STAINS: its absorbance peak', null=True),
        ),
        migrations.AddField(
            model_name='kindbehaviour',
            name='stain_vector',
            field=django.contrib.postgres.fields.ArrayField(base_field=models.FloatField(), blank=True, help_text="STAINS: its reference RGB optical density, unit length (Ruifrok and Johnston); a scan's own is the data's", null=True, size=3),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(('type', 'STAINS'), models.Q(('absorbance__isnull', True), ('stain_vector__isnull', True)), _connector='OR'), name='only_stains_absorbs'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('type', 'STAINS'), ('attribute__isnull', True), models.Q(('target__isnull', True), ('type', 'RELATES'), _negated=True), _negated=True), models.Q(('emission__isnull', True), ('target__isnull', True), ('excitation__isnull', True), ('expires_on__isnull', True), models.Q(('absorbance__isnull', True), ('stain_vector__isnull', True), _negated=True)), _connector='OR'), name='stains_has_absorbance_or_vector'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('attribute__isnull', True), models.Q(('target__isnull', True), ('type', 'RELATES'), _negated=True)), models.Q(('absorbance__isnull', True), ('emission__isnull', True), ('excitation__isnull', True), ('expires_on__isnull', True), ('stain_vector__isnull', True), ('target__isnull', True)), _connector='OR'), name='each_ones_own_marks_a_column'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.UniqueConstraint(condition=models.Q(('attribute__isnull', True), models.Q(('target__isnull', True), ('type', 'RELATES'), _negated=True)), fields=('kind', 'type', 'target', 'excitation', 'emission', 'expires_on', 'relation', 'absorbance', 'stain_vector'), name='one_behaviour_each', nulls_distinct=False),
        ),
    ]
