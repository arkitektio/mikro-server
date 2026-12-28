"""Entities, mentions and protocols (RFC-13): what data is about, and what was done to it.

Points into core; core never imports this app.
"""

from arkitekt_service.comments.fields import Comments
from arkitekt_service.service.described import Described
from authentikate.models import Organization
from django.contrib.auth import get_user_model
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.models import Q
from django_choices_field import TextChoicesField
from koherent.archive import Archivable
from koherent.fields import ProvenanceField
from koherent.trash import Trashable, UniqueLive

from core.made import Made
from entity import enums
from kanne_server.fields import QuantityField


def _desc_gin(name: str) -> GinIndex:
    return GinIndex(
        fields=["stored_descriptors"], name=name, opclasses=["jsonb_path_ops"]
    )


class EntityKind(Trashable, Described, Made):
    """A kind of thing (Animal, Cell, Nucleus, MAP2). Flat: no `is_a`."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    key = models.CharField(
        max_length=200, help_text="One word, unique per organization"
    )
    label = models.CharField(max_length=500)
    short_label = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text="What it is called where there is no room (`αNeuN`); null, its label",
    )
    description = models.TextField(null=True, blank=True)
    category = TextChoicesField(
        choices_enum=enums.KindCategoryChoices,  # pyright: ignore[reportCallIssue]
        help_text="What its entities are: specimens, structures, reagents",
    )
    tags = ArrayField(
        models.CharField(max_length=64),
        default=list,
        blank=True,
        help_text="The words it is filed under (`antibody`, `virus`): a protocol role can admit every kind carrying one",
    )
    smiles = models.TextField(
        null=True,
        blank=True,
        help_text="Its structure as SMILES, for a small molecule (a dye, a drug); formula and weight follow from it",
    )
    attributes = models.JSONField(
        default=list,
        blank=True,
        help_text="What its entities record: `[{key, type, unit, choices}]`, as protocol parameters",
    )
    states = models.JSONField(
        default=list,
        blank=True,
        db_default=models.Value([], output_field=models.JSONField()),
        help_text="The states its molecules can be in: `[{key, label, description}]`; a behaviour may hold in one of them only",
    )
    archived_attributes = models.JSONField(
        default=list,
        blank=True,
        help_text="Columns taken away: their values stay on its entities until an admin deletes them; declared again, restored",
    )
    pinned_by = models.ManyToManyField(
        get_user_model(),
        related_name="pinned_entity_kinds",
        blank=True,
        help_text="The users who pinned it to their home",
    )
    measures = models.JSONField(
        default=list,
        blank=True,
        db_default=models.Value([], output_field=models.JSONField()),
        help_text="Its default measures: `{key, label, feature, source: {type, key}, unit?, aggregate, range?}`; a project's readout starts from them",
    )
    features = models.JSONField(
        default=list,
        blank=True,
        db_default=models.Value([], output_field=models.JSONField()),
        help_text="Its features, the parts a link names: `[{key, label, description, cardinality, linkables: [{identifier, requires}]}]`. `general` (the whole thing) is implicit; declaring it narrows it",
    )
    contains = models.ManyToManyField(
        "self",
        symmetrical=False,
        related_name="contained_in",
        blank=True,
        help_text="The structure kinds its things may hold (a Slice: Hippocampus, Neuron); walked through them, so a Hippocampus's own count",
    )
    contains_mode = models.CharField(
        max_length=10,
        choices=enums.RuleModeChoices.choices,
        default=enums.RuleModeChoices.SUGGESTION,
        db_default="SUGGESTION",
        help_text="SUGGESTION: offered first. RULE: nothing else may be part of its things",
    )
    symbol = models.TextField(
        null=True,
        blank=True,
        help_text="What it is drawn as: a LOGO blok in BSX",
    )
    symbol_tree = models.JSONField(
        null=True, blank=True, help_text="Its symbol parsed: a list of roots"
    )
    symbol_hash = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="`sha256:` of what its symbol draws",
    )
    pseudonym_count = models.PositiveIntegerField(
        default=0,
        db_default=0,
        help_text="IDENTIFIABLE: the pseudonyms issued, only ever counted up (a number is never given twice)",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Trashable.Meta, Described.Meta, Made.Meta):
        ordering = ["key"]
        indexes = [
            _desc_gin("entity_kind_desc_gin"),
            GinIndex(fields=["tags"], name="entity_kind_tags_gin"),
        ]
        constraints = [
            UniqueLive("organization", "key", name="one_entity_kind_per_key"),
            models.CheckConstraint(
                condition=Q(category__in=enums.KindCategoryChoices.values),
                name="a_kind_is_specimen_structure_or_reagent",
            ),
        ]

    def __str__(self) -> str:
        return self.key


#: A behaviour the same for every entity of its kind; one different for each marks a column, and holds nothing else.
#: The same for every entity of the kind. Different for each: a marked column, or (RELATES) no target: each one's relations.
_FOR_KIND = Q(attribute__isnull=True) & ~Q(type="RELATES", target__isnull=True)
EACH = ~_FOR_KIND
_BARE = dict(
    target__isnull=True,
    excitation__isnull=True,
    emission__isnull=True,
    expires_on__isnull=True,
    absorbance__isnull=True,
    stain_vector__isnull=True,
    vendor__isnull=True,
    pseudonym_template__isnull=True,
)
#: Only STAINS says how it absorbs.
_NO_STAIN = Q(absorbance__isnull=True, stain_vector__isnull=True)
#: Only a kind that FLUORESCES has curves.
_NO_CURVE = Q(excitation_curve__isnull=True, emission_curve__isnull=True)
#: Only ENCODES says what it is driven by and needs.
_NO_CODE = Q(promoter__isnull=True, needs__isnull=True)
#: Only ORDERABLE names an offer.
_NO_OFFER = Q(
    vendor__isnull=True,
    catalog_number__isnull=True,
    pack_size__isnull=True,
    order_url__isnull=True,
)


class KindBehaviour(Trashable):
    """What a kind does: fluoresces (its peaks), stains (its absorbance, stain vector), binds a kind, bears a kind; or a field each of its entities gets (expires, carries). The types are fixed in code."""

    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="behaviours"
    )
    type = TextChoicesField(choices_enum=enums.BehaviourTypeChoices)  # pyright: ignore[reportCallIssue]
    target = models.ForeignKey(
        EntityKind,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="targeted_by",
        help_text="BINDS, BEARS, ENCODES: the kind it binds, bears or encodes",
    )
    target_id: int | None
    promoter = models.ForeignKey(
        EntityKind,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="drives",
        help_text="ENCODES: the promoter built in front of it (hSyn, CAG); where it is active is an observation, never this",
    )
    promoter_id: int | None
    needs = ArrayField(
        models.BigIntegerField(),
        null=True,
        blank=True,
        help_text="ENCODES: the ids of the kinds it was built to need before anything is made: Cre, Flp, tamoxifen; sorted",
    )
    excitation = QuantityField(
        base_unit="picometer",
        null=True,
        blank=True,
        help_text="FLUORESCES: its excitation peak",
    )
    emission = QuantityField(
        base_unit="picometer",
        null=True,
        blank=True,
        help_text="FLUORESCES: its emission peak",
    )
    excitation_curve = ArrayField(
        ArrayField(models.FloatField(), size=2),
        null=True,
        blank=True,
        help_text="FLUORESCES: how well each wavelength excites it, as `[pm, value]` rising in wavelength, the best 1; null, only its peak is known",
    )
    emission_curve = ArrayField(
        ArrayField(models.FloatField(), size=2),
        null=True,
        blank=True,
        help_text="FLUORESCES: how much it gives off at each wavelength, as `excitation_curve`",
    )
    state = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="FLUORESCES: the kind's state it does so in; null, always",
    )
    absorbance = QuantityField(
        base_unit="picometer",
        null=True,
        blank=True,
        help_text="STAINS: its absorbance peak",
    )
    stain_vector = ArrayField(
        models.FloatField(),
        size=3,
        null=True,
        blank=True,
        help_text="STAINS: its reference RGB optical density, unit length (Ruifrok and Johnston); a scan's own is the data's",
    )
    expires_on = models.DateField(
        null=True,
        blank=True,
        help_text="EXPIRES, for the whole kind: the day every one of its entities expires",
    )
    attribute = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="Different for each entity: the column holding each one's own value (its peaks, the kinds it binds or bears, its expiry); its target, peaks and date are then unset",
    )
    relation = models.ForeignKey(
        "RelationType",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="behaviours",
        help_text="RELATES: the relation type; with a target the same for every one, without one each entity's own relations",
    )
    relation_id: int | None
    storage_temperature = models.FloatField(
        null=True,
        blank=True,
        help_text="STORABLE: the temperature every one is kept at, in °C",
    )
    storage_note = models.TextField(
        null=True,
        blank=True,
        help_text="STORABLE: how every one is kept: `protected from light`, `upright`",
    )
    vendor = models.CharField(
        max_length=200, null=True, blank=True, help_text="ORDERABLE: who sells it"
    )
    catalog_number = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="ORDERABLE: the vendor's catalogue number",
    )
    pack_size = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="ORDERABLE: what one order brings: `100 µl`, `5 x 1 mg`",
    )
    order_url = models.URLField(
        max_length=2000, null=True, blank=True, help_text="ORDERABLE: its shop page"
    )
    pseudonym_template = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="IDENTIFIABLE: how its entities are named: `sub-{n:03}`, `{codename}`, `{reference}`",
    )
    barcode_symbology = TextChoicesField(
        choices_enum=enums.BarcodeSymbologyChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
        help_text="BARCODED: how the code on each one's label is drawn",
    )

    @property
    def each(self) -> bool:
        """Different for each of the kind's entities."""
        return self.attribute is not None or (
            self.type == "RELATES" and self.target_id is None
        )  # pyright: ignore[reportAttributeAccessIssue]

    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(type="STORABLE")
                | Q(storage_temperature__isnull=True, storage_note__isnull=True),
                name="only_storable_says_how_kept",
            ),
            models.CheckConstraint(
                condition=Q(type="STAINS") | _NO_STAIN, name="only_stains_absorbs"
            ),
            models.CheckConstraint(
                condition=Q(type="FLUORESCES", attribute__isnull=True) | _NO_CURVE,
                name="only_fluoresces_has_curves",
            ),
            models.CheckConstraint(
                condition=Q(type="FLUORESCES", attribute__isnull=True)
                | Q(state__isnull=True),
                name="only_fluoresces_has_a_state",
            ),
            models.CheckConstraint(
                condition=Q(type="ORDERABLE") | _NO_OFFER,
                name="only_orderable_names_an_offer",
            ),
            models.CheckConstraint(
                condition=~Q(type="ORDERABLE")
                | Q(
                    vendor__isnull=False,
                    target__isnull=True,
                    excitation__isnull=True,
                    emission__isnull=True,
                    expires_on__isnull=True,
                    attribute__isnull=True,
                    relation__isnull=True,
                ),
                name="orderable_names_a_vendor",
            ),
            models.CheckConstraint(
                condition=~(Q(type="STAINS") & _FOR_KIND)
                | (
                    Q(target__isnull=True, emission__isnull=True)
                    & Q(excitation__isnull=True, expires_on__isnull=True)
                    & ~Q(absorbance__isnull=True, stain_vector__isnull=True)
                ),
                name="stains_has_absorbance_or_vector",
            ),
            models.CheckConstraint(
                condition=~Q(type="STORABLE")
                | Q(
                    target__isnull=True,
                    excitation__isnull=True,
                    emission__isnull=True,
                    expires_on__isnull=True,
                    attribute__isnull=True,
                    relation__isnull=True,
                ),
                name="storable_says_only_how_kept",
            ),
            models.CheckConstraint(
                condition=Q(
                    type="RELATES",
                    relation__isnull=False,
                    attribute__isnull=True,
                    emission__isnull=True,
                    excitation__isnull=True,
                    expires_on__isnull=True,
                )
                | (~Q(type="RELATES") & Q(relation__isnull=True)),
                name="relates_names_a_relation",
            ),
            models.UniqueConstraint(
                fields=["kind", "relation"],
                condition=Q(type="RELATES", target__isnull=True),
                name="one_each_per_relation",
            ),
            models.CheckConstraint(
                condition=_FOR_KIND | Q(**_BARE), name="each_ones_own_marks_a_column"
            ),
            models.CheckConstraint(
                condition=~(Q(type="FLUORESCES") & _FOR_KIND)
                | Q(
                    emission__isnull=False, target__isnull=True, expires_on__isnull=True
                ),
                name="fluoresces_has_emission",
            ),
            models.CheckConstraint(
                condition=~(Q(type__in=["BINDS", "BEARS"]) & _FOR_KIND)
                | Q(
                    target__isnull=False,
                    emission__isnull=True,
                    excitation__isnull=True,
                    expires_on__isnull=True,
                ),
                name="a_bond_has_a_target",
            ),
            models.CheckConstraint(
                condition=Q(type="ENCODES") | _NO_CODE,
                name="only_encodes_has_a_promoter",
            ),
            models.CheckConstraint(
                condition=~Q(type="ENCODES")
                | Q(
                    target__isnull=False,
                    attribute__isnull=True,
                    emission__isnull=True,
                    excitation__isnull=True,
                    expires_on__isnull=True,
                ),
                name="encodes_names_a_product",
            ),
            models.CheckConstraint(
                condition=~(Q(type="EXPIRES") & _FOR_KIND)
                | Q(
                    expires_on__isnull=False,
                    target__isnull=True,
                    emission__isnull=True,
                    excitation__isnull=True,
                ),
                name="expires_has_a_day",
            ),
            models.CheckConstraint(
                condition=~Q(target=models.F("kind")), name="behaviour_not_to_itself"
            ),
            models.CheckConstraint(
                condition=Q(type="IDENTIFIABLE", pseudonym_template__isnull=False)
                | (~Q(type="IDENTIFIABLE") & Q(pseudonym_template__isnull=True)),
                name="only_identifiable_names_by_template",
            ),
            models.CheckConstraint(
                condition=Q(
                    type="BARCODED",
                    barcode_symbology__isnull=False,
                    attribute__isnull=True,
                )
                | (~Q(type="BARCODED") & Q(barcode_symbology__isnull=True)),
                name="only_barcoded_has_a_symbology",
            ),
            models.UniqueConstraint(
                fields=[
                    "kind",
                    "type",
                    "target",
                    "excitation",
                    "emission",
                    "expires_on",
                    "relation",
                    "absorbance",
                    "stain_vector",
                    "vendor",
                    "catalog_number",
                    "pack_size",
                    "promoter",
                ],
                condition=_FOR_KIND,
                nulls_distinct=False,
                name="one_behaviour_each",
            ),
            models.UniqueConstraint(
                fields=["kind", "type"],
                condition=Q(attribute__isnull=False),
                name="one_column_per_behaviour",
            ),
        ]


class RelationType(Made):
    """A curated way one entity relates to another: Synapses onto, Littermate of. Kinds take it up as a RELATES behaviour."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    label = models.CharField(
        max_length=200, help_text="How the source relates: `Synapses onto`"
    )
    inverse_label = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="How the target reads it: `Receives synapses from`; unset, it reads the same both ways (`Littermate of`)",
    )
    description = models.TextField(null=True, blank=True)
    targets = models.ManyToManyField(
        EntityKind,
        blank=True,
        related_name="relation_types_to",
        help_text="The kinds it may point to; none, any",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["label"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "label"], name="one_relation_type_per_label"
            )
        ]


class Relation(Trashable, Made):
    """One entity related to another by a relation type, at a feature of each if named: Cell 12's AIS synapses onto Cell 40."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    type = models.ForeignKey(
        RelationType, on_delete=models.PROTECT, related_name="relations"
    )
    source = models.ForeignKey(
        "Entity", on_delete=models.CASCADE, related_name="relations_out"
    )
    target = models.ForeignKey(
        "Entity", on_delete=models.CASCADE, related_name="relations_in"
    )
    source_feature = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="The source's feature it starts at; unset, the whole thing",
    )
    target_feature = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="The target's feature it ends at; unset, the whole thing",
    )
    event = models.ForeignKey(
        "Event",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="relations",
        help_text="The event that shows it; unset, it is asserted",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    provenance = ProvenanceField()

    class Meta(Trashable.Meta, Made.Meta):
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(source=models.F("target")), name="relation_not_to_itself"
            ),
            models.UniqueConstraint(
                fields=["type", "source", "target", "source_feature", "target_feature"],
                nulls_distinct=False,
                condition=Q(trash__isnull=True),
                name="one_relation_each",
            ),
        ]


#: A layout is all of rows, columns and labelling, or none of them; levels only with them.
_LAYOUT = Q(rows__isnull=False, columns__isnull=False, labelling__isnull=False) | Q(
    rows__isnull=True, columns__isnull=True, levels__isnull=True, labelling__isnull=True
)
_POSITIVE = Q(rows__isnull=True) | Q(rows__gt=0, columns__gt=0) & (
    Q(levels__isnull=True) | Q(levels__gt=0)
)


def _slot_given(prefix: str) -> Q:
    """A slot is a row and a column, and a level only with them."""
    return Q(**{f"{prefix}_row__isnull": False, f"{prefix}_column__isnull": False}) | Q(
        **{
            f"{prefix}_row__isnull": True,
            f"{prefix}_column__isnull": True,
            f"{prefix}_level__isnull": True,
        }
    )


class StorageType(Made):
    """A template for storage: `9×9 cryobox`, `5-shelf rack`. A storage made from it copies its layout and conditions."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    description = models.TextField(null=True, blank=True)
    rows = models.PositiveIntegerField(null=True, blank=True)
    columns = models.PositiveIntegerField(null=True, blank=True)
    levels = models.PositiveIntegerField(null=True, blank=True)
    labelling = TextChoicesField(
        choices_enum=enums.SlotLabellingChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
    )
    temperature = models.FloatField(null=True, blank=True, help_text="°C")
    conditions_note = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="one_storage_type_per_name"
            ),
            models.CheckConstraint(condition=_LAYOUT, name="storage_type_layout_whole"),
            models.CheckConstraint(
                condition=_POSITIVE, name="storage_type_layout_positive"
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Storage(Made):
    """Where things are kept: a room, a freezer, a rack, a box. A tree; a place with a layout has slots."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    name = models.CharField(max_length=1000)
    description = models.TextField(null=True, blank=True)
    parent = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="children",
        help_text="The storage it is in: a box's rack",
    )
    parent_row = models.PositiveIntegerField(null=True, blank=True)
    parent_column = models.PositiveIntegerField(null=True, blank=True)
    parent_level = models.PositiveIntegerField(null=True, blank=True)
    type = models.ForeignKey(
        StorageType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="storages",
        help_text="The template it was made from; its layout and conditions were copied",
    )
    rows = models.PositiveIntegerField(null=True, blank=True)
    columns = models.PositiveIntegerField(null=True, blank=True)
    levels = models.PositiveIntegerField(null=True, blank=True)
    labelling = TextChoicesField(
        choices_enum=enums.SlotLabellingChoices,  # pyright: ignore[reportCallIssue]
        null=True,
        blank=True,
    )
    temperature = models.FloatField(null=True, blank=True, help_text="°C")
    conditions_note = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Made.Meta):
        ordering = ["name"]
        indexes = [
            models.Index(
                fields=["organization", "parent"], name="storage_org_parent_idx"
            )
        ]
        constraints = [
            models.CheckConstraint(condition=_LAYOUT, name="storage_layout_whole"),
            models.CheckConstraint(condition=_POSITIVE, name="storage_layout_positive"),
            models.CheckConstraint(
                condition=_slot_given("parent"), name="storage_parent_slot_whole"
            ),
            models.CheckConstraint(
                condition=Q(parent_row__isnull=True) | Q(parent__isnull=False),
                name="storage_slot_needs_parent",
            ),
            models.CheckConstraint(
                condition=~Q(parent=models.F("pk")), name="storage_not_in_itself"
            ),
            models.UniqueConstraint(
                fields=["parent", "parent_row", "parent_column", "parent_level"],
                condition=Q(parent_row__isnull=False),
                nulls_distinct=False,
                name="one_storage_per_slot",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Placement(Trashable, Made):
    """An entity in a storage, from when it was placed until it was removed or moved: its history is kept."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    entity = models.ForeignKey(
        "Entity", on_delete=models.CASCADE, related_name="placements"
    )
    storage = models.ForeignKey(
        Storage, on_delete=models.CASCADE, related_name="placements"
    )
    slot_row = models.PositiveIntegerField(null=True, blank=True)
    slot_column = models.PositiveIntegerField(null=True, blank=True)
    slot_level = models.PositiveIntegerField(null=True, blank=True)
    note = models.TextField(null=True, blank=True)
    event = models.ForeignKey(
        "Event",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="placements",
        help_text="The event that moved it there, if it was part of one",
    )
    placed_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True)
    removed_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    removal_note = models.TextField(null=True, blank=True)
    removal_event = models.ForeignKey(
        "Event",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The event that took it out, if it was part of one",
    )

    provenance = ProvenanceField()

    class Meta(Trashable.Meta, Made.Meta):
        ordering = ["-placed_at", "-pk"]
        indexes = [
            models.Index(fields=["entity", "placed_at"], name="placement_entity_idx"),
            models.Index(
                fields=["storage"],
                condition=Q(removed_at__isnull=True),
                name="placement_current_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=_slot_given("slot"), name="placement_slot_whole"
            ),
            models.UniqueConstraint(
                fields=["entity"],
                condition=Q(removed_at__isnull=True),
                name="one_current_placement",
            ),
            models.UniqueConstraint(
                fields=["storage", "slot_row", "slot_column", "slot_level"],
                condition=Q(
                    removed_at__isnull=True, slot_row__isnull=False, trash__isnull=True
                ),
                nulls_distinct=False,
                name="one_entity_per_slot",
            ),
        ]


class KindIdentifier(Trashable):
    """A kind's entry in a public database: PubChem CID 2954 is DAPI."""

    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="identifiers"
    )
    source = TextChoicesField(choices_enum=enums.KindSourceChoices)  # pyright: ignore[reportCallIssue]
    accession = models.CharField(max_length=200)

    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            UniqueLive("kind", "source", "accession", name="one_identifier_per_entry"),
        ]
        indexes = [
            models.Index(
                fields=["source", "accession"], name="kind_identifier_entry_idx"
            )
        ]


class Entity(Trashable, Described, Made):
    """One thing in the world: Mouse 7, Slice 3, Cell 12, AAV lot 2291."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    organization_id: int
    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="entities"
    )
    kind_id: int
    name = models.CharField(max_length=1000)
    part_of = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="parts",
        help_text="The one thing this is part of: a tree",
    )
    part_of_id: int | None
    frame = models.ForeignKey(
        "core.CoordinateSystem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="framed_entities",
        help_text="A specimen's main frame (one of its `frames`): what its other frames align to",
    )
    frame_id: int | None
    reference = models.TextField(
        null=True,
        blank=True,
        help_text="Get-or-create identity: a URI is global per organization, a plain key the calling app's",
    )
    reference_app = models.CharField(max_length=2000, null=True, blank=True)
    attributes = models.JSONField(
        default=dict,
        blank=True,
        help_text="Its values of what its kind declares: `{genotype: 'KO'}`",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Trashable.Meta, Described.Meta, Made.Meta):
        ordering = ["-created_at"]
        indexes = [
            _desc_gin("entity_desc_gin"),
            GinIndex(
                fields=["attributes"],
                name="entity_attributes_gin",
                opclasses=["jsonb_path_ops"],
            ),
            models.Index(fields=["organization", "kind"], name="entity_org_kind_idx"),
        ]
        constraints = [
            # Two, as on CoordinateSystem.reference: NULLs are distinct in a unique index.
            models.UniqueConstraint(
                fields=["organization", "reference"],
                condition=Q(
                    reference__isnull=False,
                    reference_app__isnull=True,
                    trash__isnull=True,
                ),
                name="one_entity_per_global_reference",
            ),
            models.UniqueConstraint(
                fields=["organization", "reference_app", "reference"],
                condition=Q(
                    reference__isnull=False,
                    reference_app__isnull=False,
                    trash__isnull=True,
                ),
                name="one_entity_per_app_reference",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class EntityAncestry(models.Model):
    """One row per entity and each thing it is part of, itself included at depth 0: a `part_of` walk is a join.

    Written when an entity is made; `part_of` is set at most once more, from nothing
    (`setPartOf`), and never moved, so the rows only grow (`ancestry.attach`). Gone with the
    entity by CASCADE; `repair_entity_tables` rebuilds it from `part_of`.
    """

    ancestor = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="descendant_links"
    )
    descendant = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="ancestor_links"
    )
    depth = models.PositiveSmallIntegerField(
        help_text="Hops from the descendant up to the ancestor; 0 for itself"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["descendant", "ancestor"], name="one_ancestry_link"
            )
        ]
        indexes = [
            models.Index(fields=["ancestor", "depth"], name="ancestry_ancestor_idx")
        ]


class DatasetLabelling(models.Model):
    """What a dataset's channels show, as `entity.labelling` computes it for nobody in particular: stored, so a filter reads it in SQL.

    Its inputs change, so their writers refresh it in the same transaction (`entity.inferred_labels`,
    wired in `entity/signals.py`); `relabel_datasets` fills what is missing and repairs drift.
    `kinds` are every kind the computation went through: a kind's behaviours changing refreshes
    the datasets listing it. Internal: no structure, no signal.
    """

    dataset = models.OneToOneField(
        "core.ArrayDataset", on_delete=models.CASCADE, related_name="labelling"
    )
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    kinds = ArrayField(models.BigIntegerField(), default=list)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [GinIndex(fields=["kinds"], name="labelling_kinds_gin")]


class InferredLabel(models.Model):
    """What the values at an anchor detect (FLUOROPHORE) or show (SHOWS), as the records say, with its evidence.

    Never said by anyone: `entity.inferred_labels` writes it, and makes the anchor where there is none.
    """

    labelling = models.ForeignKey(
        DatasetLabelling, on_delete=models.CASCADE, related_name="inferred"
    )
    anchor = models.ForeignKey(
        "core.CoordinateAnchor", on_delete=models.CASCADE, related_name="+"
    )
    role = models.CharField(
        max_length=20, choices=enums.InferredLabelRoleChoices.choices
    )
    kind = models.ForeignKey(EntityKind, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="FLUOROPHORE: the state of the kind it is seen in, where one is clear",
    )
    evidence = models.CharField(max_length=20)
    relied_on = ArrayField(
        models.BigIntegerField(),
        default=list,
        help_text="The entities whose own values (a column) it rests on: hidden from a viewer blind to one",
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["kind", "role", "anchor"], name="inferred_label_kind_idx"
            )
        ]


class ChannelFact(models.Model):
    """Replaced by `InferredLabel`; nothing writes or reads it. Kept for the previous release, dropped with the next major."""

    labelling = models.ForeignKey(
        DatasetLabelling, on_delete=models.CASCADE, related_name="facts"
    )
    dataset = models.ForeignKey(
        "core.ArrayDataset", on_delete=models.CASCADE, related_name="channel_facts"
    )
    channel = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Its index on `c`; null: the dataset has no `c`",
    )
    role = models.CharField(
        max_length=20, choices=enums.InferredLabelRoleChoices.choices
    )
    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="channel_facts"
    )
    evidence = models.CharField(max_length=20)
    relied_on = ArrayField(
        models.BigIntegerField(),
        default=list,
        help_text="The entities whose own values (a column) the fact rests on: hidden from a viewer blind to one",
    )

    class Meta:
        indexes = [
            models.Index(
                fields=["kind", "role", "dataset"], name="channel_fact_kind_idx"
            )
        ]


class Mention(Trashable, Made):
    """Data pointing at a thing or a kind. Exactly one source: an anchor, a shape, a mask label or a scalar."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    anchor = models.ForeignKey(
        "core.CoordinateAnchor",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    anchor_id: int | None
    annotation = models.ForeignKey(
        "core.Annotation",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    annotation_id: int | None
    segmentation = models.ForeignKey(
        "core.CoordinateAnchor",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="The anchor carrying the mask's Segmentation spoke; `label` names the value",
    )
    segmentation_id: int | None
    label = models.BigIntegerField(null=True, blank=True)
    feature = models.CharField(
        max_length=200,
        default=enums.GENERAL_FEATURE,
        db_default=enums.GENERAL_FEATURE,
        help_text="Which feature of the entity or kind: `general` (the whole thing), or one its kind declares (`soma`, `ais.start`)",
    )
    scalar = models.ForeignKey(
        "core.ScalarDataset",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
    )
    scalar_id: int | None
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta(Trashable.Meta, Made.Meta):
        abstract = True

    @staticmethod
    def one_source(name: str) -> models.CheckConstraint:
        anchor = Q(
            anchor__isnull=False,
            annotation__isnull=True,
            segmentation__isnull=True,
            label__isnull=True,
            scalar__isnull=True,
        )
        annotation = Q(
            anchor__isnull=True,
            annotation__isnull=False,
            segmentation__isnull=True,
            label__isnull=True,
            scalar__isnull=True,
        )
        label = Q(
            anchor__isnull=True,
            annotation__isnull=True,
            segmentation__isnull=False,
            label__gt=0,
            scalar__isnull=True,
        )
        scalar = Q(
            anchor__isnull=True,
            annotation__isnull=True,
            segmentation__isnull=True,
            label__isnull=True,
            scalar__isnull=False,
        )
        return models.CheckConstraint(
            condition=anchor | annotation | label | scalar, name=name
        )


class Project(Archivable, Described, Made):
    """One piece of work, such as a study: the entities it covers. Their parts are in it too.

    Archived when the work is done: read-only, out of lists, until unarchived.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    name = models.CharField(max_length=1000)
    description = models.TextField(null=True, blank=True)
    entities = models.ManyToManyField(
        Entity,
        related_name="projects",
        blank=True,
        help_text="Its members, added one by one; what they are made of comes along",
    )
    pinned_by = models.ManyToManyField(
        get_user_model(),
        related_name="pinned_projects",
        blank=True,
        help_text="The users who pinned it to their home",
    )
    layout = models.JSONField(
        default=list,
        blank=True,
        help_text="Its slots: `{key, label, kinds, categories, min, max, include?}`; what may be in it, and what joins by rule",
    )
    groups = models.JSONField(
        default=list,
        blank=True,
        help_text="Its experimental groups: `{key, label, rule, slot?}`, decided by recorded events at query time",
    )
    codes = models.JSONField(
        default=dict,
        blank=True,
        help_text="What a blinded user calls each member: `{entity id: code}`, shuffled at first blinding",
    )
    blind_to = models.JSONField(
        default=list,
        blank=True,
        help_text="What blinded users do not see: `{protocol, hide: USED|ALL, roles}`; USED hides values and reagents, ALL the events",
    )
    blind_attributes = models.JSONField(
        default=list,
        blank=True,
        help_text="Attributes blinded users do not see: `{kind, attributes}`, on its members and their parts",
    )
    code_names = models.BooleanField(
        default=True, help_text="Whether blinded users see its members by code"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Archivable.Meta, Described.Meta, Made.Meta):
        ordering = ["-created_at"]
        indexes = [_desc_gin("project_desc_gin")]

    def __str__(self) -> str:
        return self.name


class ProjectReadout(models.Model):
    """One version of a project's readout: the measures each member is read by. Append-only: the newest
    is current, an export pins the one it read. Values are worked out on every read, never stored here."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="readouts"
    )
    version = models.PositiveIntegerField(help_text="1, 2, …: the newest is current")
    slot = models.CharField(
        max_length=200,
        null=True,
        blank=True,
        help_text="The slot whose members are its rows; the first slot's (or every member) when none",
    )
    measures = models.JSONField(
        default=list,
        help_text="Its columns: `{key, label, feature, source: {type, key}, protocol?, unit?, aggregate, range?}`",
    )
    path = models.JSONField(
        null=True,
        blank=True,
        help_text="The row path: `{feature, protocol?, steps: [{app?, action?, kinds?, direct, origin?, key?}], pick}` -- "
        "from the data measuring each member down its lineage to the table TABLE columns read; null for none",
    )
    computed_only = models.BooleanField(
        default=False,
        db_default=False,
        help_text="Leave out whatever a person judged, and whatever was made from it",
    )
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "version"], name="one_readout_version_per_project"
            )
        ]

    def __str__(self) -> str:
        return f"{self.project} readout v{self.version}"


class ReadoutExport(models.Model):
    """A readout written out as a table: which version, of how many rows, into which table.

    The table's provenance: a project has no space, so this is not a derivation edge.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    readout = models.ForeignKey(
        ProjectReadout,
        on_delete=models.PROTECT,
        related_name="exports",
        help_text="The version it read",
    )
    table = models.OneToOneField(
        "core.TableDataset",
        on_delete=models.CASCADE,
        related_name="readout_export",
        help_text="The table it wrote",
    )
    rows = models.PositiveIntegerField(help_text="How many members it read")
    creator = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.readout} → table {self.table_id}"  # pyright: ignore[reportAttributeAccessIssue]


class ProjectBlinding(models.Model):
    """One user kept blind to a project's groups, from when until when: the audit of who knew what."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    project = models.ForeignKey(
        Project, on_delete=models.CASCADE, related_name="blindings"
    )
    sub = models.CharField(max_length=1000, help_text="The blinded user's lok sub")
    blinded_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
    )
    blinded_at = models.DateTimeField(auto_now_add=True)
    unblinded_by = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    unblinded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-blinded_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["project", "sub"],
                condition=models.Q(unblinded_at__isnull=True),
                name="one_open_blinding_per_user",
            )
        ]


class Event(Described, Made):
    """One thing that happened: a protocol done (PROCEDURE), data acquired (MEASUREMENT), or something no one did (OCCURRENCE). Edited in place; its history keeps every version."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    category = TextChoicesField(
        choices_enum=enums.EventCategoryChoices,  # pyright: ignore[reportCallIssue]
        default=enums.EventCategoryChoices.PROCEDURE,
        help_text="A procedure, a measurement or an occurrence",
    )
    name = models.CharField(
        max_length=1000,
        null=True,
        blank=True,
        help_text="What it was: Head CT, Death; unset, its protocol's name",
    )
    protocol = models.ForeignKey(
        "Protocol",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="events",
        help_text="The recipe it followed (a procedure always does, an occurrence never); its parameters are checked against it",
    )
    protocol_version = models.ForeignKey(
        "entity.HistoricalProtocol",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="The version of the protocol it followed, pinned when recorded",
    )
    setup = models.ForeignKey(
        "core.Setup",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="events",
        help_text="The machine it happened on: a measurement's is its data's, unless no state names one",
    )
    start = models.DateTimeField(
        null=True, blank=True, help_text="When it began; null when no one knows"
    )
    end = models.DateTimeField(null=True, blank=True)
    parameters = models.JSONField(default=dict)
    note = models.TextField(null=True, blank=True)
    revision = models.PositiveIntegerField(
        default=1, help_text="One up per edit: an edit names the revision it read"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Described.Meta, Made.Meta):
        ordering = ["start"]
        indexes = [
            _desc_gin("event_desc_gin"),
            models.Index(fields=["organization", "start"], name="event_start_idx"),
            models.Index(fields=["category", "start"], name="event_category_idx"),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(end__isnull=True) | Q(start__lte=models.F("end")),
                name="an_event_starts_before_it_ends",
            ),
            models.CheckConstraint(
                condition=Q(category__in=enums.EventCategoryChoices.values),
                name="an_event_is_a_procedure_measurement_or_occurrence",
            ),
            models.CheckConstraint(
                condition=~Q(category="PROCEDURE") | Q(protocol__isnull=False),
                name="a_procedure_follows_a_protocol",
            ),
            models.CheckConstraint(
                condition=~Q(category="OCCURRENCE")
                | (Q(protocol__isnull=True) & Q(name__isnull=False)),
                name="an_occurrence_is_named_and_follows_none",
            ),
        ]

    def __str__(self) -> str:
        if self.name:
            return self.name
        if self.protocol_id is not None:  # pyright: ignore[reportAttributeAccessIssue]
            return self.protocol.name  # pyright: ignore[reportOptionalMemberAccess]
        return f"{str(self.category).title()} {self.pk}"


class InstanceMention(Mention):
    """Data about one thing (MEASURES), or where it is (MARKS)."""

    verb = TextChoicesField(choices_enum=enums.InstanceVerbChoices)  # pyright: ignore[reportCallIssue]
    entity = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="mentions"
    )
    entity_id: int
    event = models.ForeignKey(
        Event,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="measured",
        help_text="(MEASURES, always) The measurement that acquired the data",
    )

    provenance = ProvenanceField()

    class Meta(Mention.Meta):
        indexes = [
            models.Index(fields=["entity", "verb"], name="instance_mention_entity_idx"),
            models.Index(
                fields=["entity", "feature"], name="instance_mention_feature_idx"
            ),
        ]
        constraints = [
            Mention.one_source("instance_mention_has_one_source"),
            models.CheckConstraint(
                condition=Q(verb="MEASURES", event__isnull=False)
                | (~Q(verb="MEASURES") & Q(event__isnull=True)),
                name="a_measurement_files_its_data",
            ),
            models.UniqueConstraint(
                fields=["anchor", "entity", "feature"],
                condition=Q(anchor__isnull=False),
                name="one_measure_per_anchor_entity",
            ),
            models.UniqueConstraint(
                fields=["scalar", "entity", "feature"],
                condition=Q(scalar__isnull=False),
                name="one_measure_per_scalar_entity",
            ),
            models.UniqueConstraint(
                fields=["annotation", "feature"],
                condition=Q(annotation__isnull=False, trash__isnull=True),
                name="one_mark_per_annotation",
            ),
            models.UniqueConstraint(
                fields=["segmentation", "label", "feature"],
                condition=Q(segmentation__isnull=False, trash__isnull=True),
                name="one_mark_per_instance_label",
            ),
        ]


class ClassMention(Mention):
    """Data showing a kind (LABELS), one of a kind (CLASSIFIES), or a channel's fluorophore (DETECTS)."""

    verb = TextChoicesField(choices_enum=enums.ClassVerbChoices)  # pyright: ignore[reportCallIssue]
    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="mentions"
    )
    kind_id: int

    provenance = ProvenanceField()

    class Meta(Mention.Meta):
        indexes = [
            models.Index(fields=["kind", "verb"], name="class_mention_kind_idx"),
        ]
        constraints = [
            Mention.one_source("class_mention_has_one_source"),
            models.UniqueConstraint(
                fields=["anchor", "kind", "feature"],
                condition=Q(anchor__isnull=False),
                name="one_label_per_anchor_kind",
            ),
            models.UniqueConstraint(
                fields=["annotation", "feature"],
                condition=Q(annotation__isnull=False, trash__isnull=True),
                name="one_class_per_annotation",
            ),
            models.UniqueConstraint(
                fields=["segmentation", "label", "feature"],
                condition=Q(segmentation__isnull=False, trash__isnull=True),
                name="one_class_per_semantic_label",
            ),
        ]


class Protocol(Described, Made):
    """A procedure: its roles, parameters and written steps. Edited in place: every save is a version (`provenance`), and each event pins the one it followed."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    name = models.CharField(max_length=1000)
    description = models.TextField(
        null=True,
        blank=True,
        help_text="Plain text; the text of `document` when one is given",
    )
    document = models.JSONField(
        null=True,
        blank=True,
        help_text="The written procedure: a rich-text document (Plate nodes)",
    )
    roles = models.JSONField(
        default=list,
        help_text="[{key, direction: IN|THROUGH|OUT, kinds, categories, min, max, parameters, made_from}]; a role's parameters each of its participants carries",
    )
    parameters = models.JSONField(
        default=list, help_text="[{key, type, unit, choices}]"
    )
    setup_need = models.JSONField(
        null=True,
        blank=True,
        help_text="The setup it runs on: {setups: [ids], categories: ['MRI']}, any one of them; both empty, any setup. Null: it needs none",
    )
    thing_slots = models.JSONField(
        default=list,
        blank=True,
        help_text="[{key, label, description, model, print, vendor, part}]: the things (rekuest agents of kind THING) a plan of it binds; the rest is the design shown when binding",
    )
    duration = models.DurationField(
        null=True, blank=True, help_text="How long it takes: what a plan of it books"
    )
    action = models.CharField(
        max_length=2000,
        null=True,
        blank=True,
        help_text="The rekuest action that performs it, if an app does",
    )
    symbol = models.TextField(
        null=True,
        blank=True,
        help_text="What it is drawn as: a LOGO blok in BSX. A look, no version of it",
    )
    symbol_tree = models.JSONField(
        null=True, blank=True, help_text="Its symbol parsed: a list of roots"
    )
    symbol_hash = models.CharField(
        max_length=100,
        null=True,
        blank=True,
        help_text="`sha256:` of what its symbol draws",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # The symbol is how it looks, not what it says: no version of it.
    provenance = ProvenanceField(
        excluded_fields=["symbol", "symbol_tree", "symbol_hash"]
    )

    comments = Comments()

    class Meta(Described.Meta, Made.Meta):
        ordering = ["-created_at"]
        indexes = [_desc_gin("protocol_desc_gin")]

    def __str__(self) -> str:
        return self.name


class ProtocolMedia(models.Model):
    """A picture a protocol's document showed in some version: kept while the protocol is.

    Added the first time a save shows the store and never removed by a later edit, so every
    version (and every event pinned to one) still shows its pictures. It is also what tells the
    datalayer the store is in use: an id inside the document's JSON is invisible to it.
    """

    protocol = models.ForeignKey(
        Protocol, on_delete=models.CASCADE, related_name="media_links"
    )
    store = models.ForeignKey(
        "datalayer.MediaStore", on_delete=models.PROTECT, related_name="protocol_links"
    )
    store_id: int
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["protocol", "store"], name="one_link_per_protocol_picture"
            )
        ]


class Participant(Trashable):
    """An entity in a role of a procedure or an occurrence (never a measurement), with its own parameters (a reagent's volume).

    Without ``entity`` no one knows which it was, only its ``kind`` (a role's `allow_unknown`).
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    event = models.ForeignKey(
        Event, on_delete=models.CASCADE, related_name="participants"
    )
    entity = models.ForeignKey(
        Entity,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="participations",
    )
    kind = models.ForeignKey(
        EntityKind,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="+",
        help_text="What an unknown one was; null with an entity, whose kind says it",
    )
    role = models.CharField(max_length=200)
    direction = models.CharField(
        max_length=20,
        null=True,
        blank=True,
        help_text="How its role takes part (IN, THROUGH, OUT), as the version the event followed declared it: stored, since both are fixed, so a filter reads it in SQL",
    )
    parameters = models.JSONField(default=dict)
    amount = models.FloatField(
        null=True,
        blank=True,
        help_text="(a QUANTIFIED kind) how much it used, in its kind's unit; null, not counted",
    )
    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            UniqueLive("event", "entity", "role", name="one_participation_per_role"),
            models.CheckConstraint(
                condition=Q(entity__isnull=False, kind__isnull=True)
                | Q(entity__isnull=True, kind__isnull=False),
                name="a_participant_is_an_entity_or_a_kind",
            ),
        ]
        indexes = [
            models.Index(
                fields=["direction", "entity"], name="participant_direction_idx"
            )
        ]


class StockCheck(Trashable):
    """How much of a QUANTIFIED entity someone found there, at a time: the baseline its leftover is estimated from."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    entity = models.ForeignKey(
        Entity, on_delete=models.CASCADE, related_name="stock_checks"
    )
    amount = models.FloatField(help_text="What was there, in its kind's unit")
    at = models.DateTimeField(help_text="When it was looked at")
    note = models.TextField(null=True, blank=True)
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Trashable.Meta):
        ordering = ["at", "pk"]


class PlannedEvent(Trashable):
    """An event still to happen: the lab calendar. Never an event: doing it records one, linked back."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    category = TextChoicesField(
        choices_enum=enums.EventCategoryChoices,  # pyright: ignore[reportCallIssue]
        default=enums.EventCategoryChoices.PROCEDURE,
    )
    protocol = models.ForeignKey(
        Protocol,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plans",
        help_text="The recipe it will follow, as it is when done",
    )
    name = models.CharField(max_length=1000, null=True, blank=True)
    start = models.DateTimeField(help_text="When it should begin")
    end = models.DateTimeField(null=True, blank=True)
    parameters = models.JSONField(
        default=dict, help_text="Values the event will start from"
    )
    setup = models.ForeignKey(
        "core.Setup",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plans",
        help_text="The machine it is booked on",
    )
    assignee = models.ForeignKey(
        get_user_model(),
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_plans",
    )
    project = models.ForeignKey(
        Project,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plans",
    )
    note = models.TextField(null=True, blank=True)
    status = TextChoicesField(
        choices_enum=enums.PlanStatusChoices,  # pyright: ignore[reportCallIssue]
        default=enums.PlanStatusChoices.PLANNED,
    )
    reason = models.TextField(
        null=True, blank=True, help_text="Why it was skipped or cancelled"
    )
    event = models.ForeignKey(
        Event,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="plans",
        help_text="The event that did it",
    )
    after_plan = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="followers",
        help_text="The plan it follows: its start is that one's (its event's, once done) plus `offset`",
    )
    after_event = models.ForeignKey(
        Event,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="followers",
        help_text="The event it follows: its start is that one's plus `offset`",
    )
    offset = models.DurationField(null=True, blank=True)
    series = models.UUIDField(
        null=True,
        blank=True,
        db_index=True,
        help_text="Shared by the plans of a repeat",
    )
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    provenance = ProvenanceField()

    comments = Comments()

    class Meta(Trashable.Meta):
        ordering = ["start", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(after_plan__isnull=True) | Q(after_event__isnull=True),
                name="a_plan_follows_one_thing",
            ),
            UniqueLive("event", name="one_plan_per_event"),
        ]


class ScheduleTemplate(Trashable):
    """A reusable experiment timeline: applied to entities, it becomes their chain of plans."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    name = models.CharField(max_length=1000)
    description = models.TextField(null=True, blank=True)
    steps = models.JSONField(
        default=list,
        help_text="[{key, category, protocol, name, after (a step key; null, the anchor), offset_days, setup, parameters, participants: [{role, subject | kind + count}]}]",
    )
    creator = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)
    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            UniqueLive("organization", "name", name="one_schedule_template_per_name")
        ]


class PlannedParticipant(Trashable):
    """What a plan will involve: an entity that exists, or `count` of a kind still to be made."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    plan = models.ForeignKey(
        PlannedEvent, on_delete=models.CASCADE, related_name="participants"
    )
    role = models.CharField(
        max_length=200, help_text="Its role; a planned measurement's targets, `target`"
    )
    entity = models.ForeignKey(
        Entity,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="planned_participations",
    )
    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, null=True, blank=True, related_name="+"
    )
    count = models.PositiveIntegerField(default=1)
    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            models.CheckConstraint(
                condition=Q(entity__isnull=False) | Q(kind__isnull=False),
                name="a_planned_participant_is_an_entity_or_a_kind",
            )
        ]


class ParticipantSource(Trashable):
    """That one participant of an event was made from another of the same event: a slice from its brain, a pup from its parents."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    participant = models.ForeignKey(
        Participant, on_delete=models.CASCADE, related_name="sources"
    )
    source = models.ForeignKey(
        Participant, on_delete=models.CASCADE, related_name="made"
    )
    provenance = ProvenanceField()

    class Meta(Trashable.Meta):
        constraints = [
            UniqueLive("participant", "source", name="one_source_each"),
            models.CheckConstraint(
                condition=~Q(participant=models.F("source")),
                name="a_participant_is_not_made_from_itself",
            ),
        ]


class EntityIdentity(models.Model):
    """Who an IDENTIFIABLE entity is: stored only where `identities.enabled`, encrypted, audited.

    Ciphertext only (`entity.identities`); no history, no trash, no embedding: erased is gone.
    """

    entity = models.OneToOneField(
        Entity, on_delete=models.CASCADE, related_name="identity"
    )
    name = models.TextField(null=True, blank=True)
    birth_date = models.TextField(null=True, blank=True)
    address = models.TextField(null=True, blank=True)
    identifiers = models.TextField(null=True, blank=True)
    name_index = ArrayField(
        models.CharField(max_length=64),
        default=list,
        blank=True,
        help_text="Keyed hashes of its name's words: found by a whole word, never read back",
    )
    identifier_index = ArrayField(
        models.CharField(max_length=64),
        default=list,
        blank=True,
        help_text="Keyed hashes of its identifiers (issuer and value)",
    )
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )

    class Meta:
        indexes = [
            GinIndex(fields=["name_index"], name="entity_identity_name_gin"),
            GinIndex(fields=["identifier_index"], name="entity_identity_ident_gin"),
        ]


class SpecimenFrame(models.Model):
    """A specimen's frame at one time: the thing (`entity`) at its `event`, in 3D.

    A frame belongs to one owner at most: a specimen (here), a setup (`core.SetupFrame`) or
    an atlas. A structure or reagent has none: it is found in a specimen's frame.
    """

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    entity = models.ForeignKey(Entity, on_delete=models.CASCADE, related_name="frames")
    entity_id: int
    frame = models.OneToOneField(
        "core.CoordinateSystem", on_delete=models.CASCADE, related_name="specimen_frame"
    )
    frame_id: int
    event = models.ForeignKey(
        "entity.Event",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="frames",
        help_text="When: the session it was measured at",
    )
    event_id: int | None
    created_at = models.DateTimeField(auto_now_add=True)


class IdentityAccess(models.Model):
    """One look at or change of who someone is: which fields, never their values."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    entity = models.ForeignKey(
        Entity,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="identity_accesses",
    )
    user = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, blank=True
    )
    action = TextChoicesField(choices_enum=enums.IdentityActionChoices)  # pyright: ignore[reportCallIssue]
    fields = ArrayField(models.CharField(max_length=64), default=list, blank=True)
    at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-at"]


class KindContainsProposal(models.Model):
    """Someone's word that a kind's things hold another kind ("a Luminous Dot was found in this slice"): a curator accepts (the kind then contains it) or declines."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    kind = models.ForeignKey(
        EntityKind, on_delete=models.CASCADE, related_name="contains_proposals"
    )
    contains = models.ForeignKey(EntityKind, on_delete=models.CASCADE, related_name="+")
    status = TextChoicesField(
        choices_enum=enums.ProposalStatusChoices,  # pyright: ignore[reportCallIssue]
        default=enums.ProposalStatusChoices.OPEN,
    )
    annotation = models.ForeignKey(
        "core.Annotation",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="The shape it was seen in",
    )
    note = models.TextField(null=True, blank=True)
    proposed_by = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, related_name="+"
    )
    decided_by = models.ForeignKey(
        get_user_model(), on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "contains"],
                condition=Q(status="OPEN"),
                name="one_open_contains_proposal",
            )
        ]
