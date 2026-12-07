import re

import django.db.models.deletion
import django_choices_field.fields
from django.db import migrations, models

import entity.enums


def _key_of(label):
    """Orkestrator's kindKeyOf: "Chicken IgG" -> "ChickenIgG"."""
    words = [w for w in re.split(r"[^A-Za-z0-9]+", label) if w]
    return re.sub(r"^[0-9]+", "", "".join(w[0].upper() + w[1:] for w in words))


def to_bonds(apps, schema_editor):
    """fluorophore -> BEARS it. host -> BEARS `<Species> IgG`; a targets some kind is raised in -> BINDS that IgG; any other targets -> BINDS it."""
    EntityKind = apps.get_model("entity", "EntityKind")
    KindBond = apps.get_model("entity", "KindBond")
    hosts = set(EntityKind.objects.exclude(host=None).values_list("host_id", flat=True))
    iggs = {}

    def igg(species_id):
        if species_id not in iggs:
            species = EntityKind.objects.get(pk=species_id)
            label = f"{species.label} IgG"
            iggs[species_id], _ = EntityKind.objects.get_or_create(
                organization_id=species.organization_id,
                key=_key_of(label),
                defaults={"label": label},
            )
        return iggs[species_id].pk

    bonds = []
    for kind in EntityKind.objects.exclude(
        targets=None, host=None, fluorophore=None
    ).iterator():
        if kind.fluorophore_id is not None:
            bonds.append((kind.pk, kind.fluorophore_id, "BEARS"))
        if kind.host_id is not None:
            bonds.append((kind.pk, igg(kind.host_id), "BEARS"))
        if kind.targets_id is not None:
            target = (
                igg(kind.targets_id) if kind.targets_id in hosts else kind.targets_id
            )
            bonds.append((kind.pk, target, "BINDS"))
    KindBond.objects.bulk_create(
        [KindBond(subject_id=s, object_id=o, verb=v) for s, o, v in bonds if s != o],
        ignore_conflicts=True,
    )


class Migration(migrations.Migration):
    dependencies = [
        ("entity", "0009_project_design"),
    ]

    operations = [
        migrations.CreateModel(
            name="KindBond",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "verb",
                    django_choices_field.fields.TextChoicesField(
                        choices=[
                            (
                                "BINDS",
                                "Binds it by affinity: an antibody its antigen, DAPI DNA, streptavidin biotin",
                            ),
                            (
                                "BEARS",
                                "Bears it covalently: a conjugate its dye, an antibody its species' IgG",
                            ),
                        ],
                        choices_enum=entity.enums.BondVerbChoices,
                        max_length=5,
                    ),
                ),
                (
                    "object",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="bonded_by",
                        to="entity.entitykind",
                    ),
                ),
                (
                    "subject",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="bonds",
                        to="entity.entitykind",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        fields=("subject", "object", "verb"), name="one_bond_per_verb"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("subject", models.F("object")), _negated=True
                        ),
                        name="bond_not_to_itself",
                    ),
                ],
            },
        ),
        migrations.RunPython(to_bonds, migrations.RunPython.noop),
        migrations.RemoveField(model_name="entitykind", name="targets"),
        migrations.RemoveField(model_name="entitykind", name="host"),
        migrations.RemoveField(model_name="entitykind", name="fluorophore"),
    ]
