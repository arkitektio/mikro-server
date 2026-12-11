"""ORDERABLE: a vendor's offer (vendor, catalogue number, pack size, shop page) on a kind."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('entity', '0038_protocol_event_start_optional'),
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
            name='catalog_number',
            field=models.CharField(blank=True, help_text="ORDERABLE: the vendor's catalogue number", max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='kindbehaviour',
            name='order_url',
            field=models.URLField(blank=True, help_text='ORDERABLE: its shop page', max_length=2000, null=True),
        ),
        migrations.AddField(
            model_name='kindbehaviour',
            name='pack_size',
            field=models.CharField(blank=True, help_text='ORDERABLE: what one order brings: `100 µl`, `5 x 1 mg`', max_length=200, null=True),
        ),
        migrations.AddField(
            model_name='kindbehaviour',
            name='vendor',
            field=models.CharField(blank=True, help_text='ORDERABLE: who sells it', max_length=200, null=True),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(('type', 'ORDERABLE'), models.Q(('catalog_number__isnull', True), ('order_url__isnull', True), ('pack_size__isnull', True), ('vendor__isnull', True)), _connector='OR'), name='only_orderable_names_an_offer'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('type', 'ORDERABLE'), _negated=True), models.Q(('attribute__isnull', True), ('emission__isnull', True), ('excitation__isnull', True), ('expires_on__isnull', True), ('relation__isnull', True), ('target__isnull', True), ('vendor__isnull', False)), _connector='OR'), name='orderable_names_a_vendor'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.CheckConstraint(condition=models.Q(models.Q(('attribute__isnull', True), models.Q(('target__isnull', True), ('type', 'RELATES'), _negated=True)), models.Q(('absorbance__isnull', True), ('emission__isnull', True), ('excitation__isnull', True), ('expires_on__isnull', True), ('stain_vector__isnull', True), ('target__isnull', True), ('vendor__isnull', True)), _connector='OR'), name='each_ones_own_marks_a_column'),
        ),
        migrations.AddConstraint(
            model_name='kindbehaviour',
            constraint=models.UniqueConstraint(condition=models.Q(('attribute__isnull', True), models.Q(('target__isnull', True), ('type', 'RELATES'), _negated=True)), fields=('kind', 'type', 'target', 'excitation', 'emission', 'expires_on', 'relation', 'absorbance', 'stain_vector', 'vendor', 'catalog_number', 'pack_size'), name='one_behaviour_each', nulls_distinct=False),
        ),
    ]
