import datetime

import kante
import strawberry
import strawberry_django
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone
from kante.types import Info
from strawberry import auto
from strawberry_django.filters import FilterLookup

from core import filters as core_filters
from core import models as core_models
from core.filters import (
    REQUIRES_DESCRIPTION,
    CreatedWithAppFilterMixin,
    IdsFilterMixin,
    OwnedFilterMixin,
    PinnedFilterMixin,
)
from core.logic import descriptor_filter
from core.logic.descriptor_filter import DescriptorConstraintInput
from core.scoping import for_org, get_for_org
from entity import ancestry, enums, identities, logic, models, storage
from entity import carries as carrying
from entity import measuring as measurements
from entity import tags as kind_tags
from entity.identity_types import IdentitySearchInput
from entity.inputs import KindIdentifierInput


@strawberry.input(description="Entities that underwent a protocol (any version of it)")
class UnderwentInput:
    protocol: strawberry.ID | None = strawberry.field(
        default=None, description="The protocol, any version; omitted, any event"
    )
    role: str | None = None
    after: datetime.datetime | None = strawberry.field(
        default=None, description="Only events that started at or after this"
    )
    before: datetime.datetime | None = strawberry.field(
        default=None, description="Only events that started before this (strictly)"
    )
    applied: "EntityFilter | None" = strawberry.field(
        default=None,
        description="Only events that took in (an IN role) an entity matching this: a lot of a kind carrying Alexa 488",
    )
    inherited: bool = strawberry.field(
        default=True,
        description="Count what an entity is part of: a cell was injected because its mouse was",
    )


def matching(info: Info, given: "EntityFilter") -> QuerySet:
    """The ids of the request's entities a nested entity filter admits: a subquery for the outer statement."""
    rows = strawberry_django.filters.apply(given, for_org(models.Entity, info), info)
    return rows.values("pk")


@strawberry.input(
    description="What a channel shows or detects: kinds (their ids), on one channel"
)
class ChannelInput:
    shows: strawberry.ID | None = strawberry.field(
        default=None, description="A kind it shows: MAP2, the nuclei"
    )
    fluorophore: strawberry.ID | None = strawberry.field(
        default=None,
        description="A fluorophore or stain it detects: AF488, hematoxylin",
    )
    evidence: list[enums.ChannelEvidence] | None = strawberry.field(
        default=None,
        description="Only facts from these: DERIVED from the records, ASSERTED, NAME",
    )


@strawberry.input(
    description="What a stretch of DNA or RNA is to encode, at least one of: both are of the same one"
)
class EncodedInput:
    product: strawberry.ID | None = strawberry.field(
        default=None,
        description="The kind made from it, or carried by what is made from it: GFP finds a fusion protein's too",
    )
    promoter: strawberry.ID | None = strawberry.field(
        default=None, description="The promoter in front of it"
    )

    def ids(self) -> tuple[int | None, int | None]:
        if not self.product and not self.promoter:
            raise ValueError("Say what it encodes, under which promoter, or both")
        return (
            int(self.product) if self.product else None,
            int(self.promoter) if self.promoter else None,
        )


@strawberry.input(description="An entity and how deep below it")
class PartOfInput:
    entity: strawberry.ID
    depth: int = logic.MAX_TREE_DEPTH


@strawberry.input(
    description="What a protocol role admits: entities of these kinds, of kinds in these categories, or of kinds carrying these tags. None given, anything"
)
class AdmittedByInput:
    kinds: list[strawberry.ID] | None = None
    categories: list[enums.KindCategory] | None = None
    tags: list[str] | None = None


@strawberry.input(
    description="A storage, and whether what is in the storages below it counts"
)
class StoredInInput:
    storage: strawberry.ID
    deep: bool = strawberry.field(
        default=False,
        description="Through its racks and boxes: everything in Freezer −80 #2",
    )
    inherited: bool = strawberry.field(
        default=True,
        description="Where it is, is where the nearest of it and what it is part of that is placed is: a cell is where its slide is",
    )


@strawberry.input(description="The subjects one group of a project sorted in")
class InGroupInput:
    project: strawberry.ID
    group: str


@strawberry.input(description="Entities holding this attribute value")
class HasAttributeInput:
    attribute: str
    equals: strawberry.scalars.JSON


@strawberry.input(description="The entities of a project")
class InProjectInput:
    project: strawberry.ID
    inherited: bool = strawberry.field(
        default=True,
        description="Count what its members are made of: a mouse's slices and cells",
    )


def get_for_org_ids(info: Info, ids: list[strawberry.ID]) -> list[int]:
    """The ids of these entities that are the organization's."""
    return list(
        for_org(models.Entity, info).filter(pk__in=ids).values_list("pk", flat=True)
    )


@kante.filter_type(models.EntityKind)
class EntityKindFilter(IdsFilterMixin, OwnedFilterMixin, PinnedFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.EntityKind, queryset, value, prefix)

    id: auto
    key: FilterLookup[str] | None

    @kante.filter_field(
        description="Only kinds with at least one entity this entity filter admits: kinds measured last month are `{measuredAfter: ...}`"
    )
    def having(self, info: Info, value: "EntityFilter", prefix: str) -> Q:
        return Q(**{f"{prefix}pk__in": matching(info, value).values("kind_id")})

    @kante.filter_field(
        description="true: only kinds with an entity measured, itself or through a part; false: only kinds never measured. A window is `having: {measuredAfter, measuredBefore}`"
    )
    def measured(self, info: Info, value: bool, prefix: str) -> Q:
        found = measurements.kind_measured_q(info, prefix)
        return found if value else ~found

    @kante.filter_field(description="Search key and label (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}key__icontains": value}) | Q(
            **{f"{prefix}label__icontains": value}
        )

    @kante.filter_field(description="Only kinds of these categories")
    def category(self, info: Info, value: list[enums.KindCategory], prefix: str) -> Q:
        return Q(**{f"{prefix}category__in": [c.value for c in value]})

    @kante.filter_field(
        description="Only kinds carrying this kind (its id): it, or bearing it through any chain of BEARS -- every conjugate with Alexa 488 on it"
    )
    def carries(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}pk__in": carrying.kinds(int(value))})

    @kante.filter_field(
        description="Only kinds that are, or bear, DNA or RNA encoding this: every Cre line, all that CamKII drives"
    )
    def encodes(self, info: Info, value: EncodedInput, prefix: str) -> Q:
        return Q(**{f"{prefix}pk__in": carrying.encoding_kinds(*value.ids())})

    @kante.filter_field(description="Only kinds carrying one of these tags")
    def tags(self, info: Info, value: list[str], prefix: str) -> Q:
        return Q(**{f"{prefix}tags__overlap": kind_tags.normalized(value)})

    @kante.filter_field(
        description="Only kinds that fluoresce (or, false, that do not): what a channel can detect"
    )
    def fluorophore(self, info: Info, value: bool, prefix: str) -> Q:
        glowing = models.KindBehaviour.objects.filter(type="FLUORESCES")
        q = Q(**{f"{prefix}pk__in": glowing.values("kind_id")})
        return q if value else ~q

    @kante.filter_field(
        description="Only kinds that stain (or, false, that do not): what transmitted light shows"
    )
    def stain(self, info: Info, value: bool, prefix: str) -> Q:
        absorbing = models.KindBehaviour.objects.filter(type="STAINS")
        q = Q(**{f"{prefix}pk__in": absorbing.values("kind_id")})
        return q if value else ~q

    @kante.filter_field(
        description="Only kinds that can be ordered (or, false, that cannot): what has a vendor's offer"
    )
    def orderable(self, info: Info, value: bool, prefix: str) -> Q:
        offered = models.KindBehaviour.objects.filter(type="ORDERABLE")
        q = Q(**{f"{prefix}pk__in": offered.values("kind_id")})
        return q if value else ~q

    @kante.filter_field(
        description="Only kinds naming this database entry (PubChem CID, UniProt accession, ...)"
    )
    def identifier(self, info: Info, value: KindIdentifierInput, prefix: str) -> Q:
        return Q(
            **{
                f"{prefix}identifiers__source": value.source.value,
                f"{prefix}identifiers__accession": value.accession.strip(),
            }
        )


@kante.filter_type(models.Entity)
class EntityFilter(CreatedWithAppFilterMixin, IdsFilterMixin, OwnedFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Entity, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None
    reference: FilterLookup[str] | None

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        from entity import blinding

        # A coded entity is found by its code, never by the name it hides.
        codes = blinding.view_of(info).codes
        if not codes:
            return Q(**{f"{prefix}name__icontains": value})
        hits = [pk for pk, code in codes.items() if value.lower() in code.lower()]
        return (
            Q(**{f"{prefix}name__icontains": value})
            & ~Q(**{f"{prefix}pk__in": list(codes)})
        ) | Q(**{f"{prefix}pk__in": hits})

    @kante.filter_field(
        description="Only people by who they are (a custodian, where identities are stored; logged)"
    )
    def identity(self, info: Info, value: IdentitySearchInput, prefix: str) -> Q:
        identifier = (
            (value.identifier.issuer, str(value.identifier.value))
            if value.identifier
            else None
        )
        return identities.matching(info, value.name, identifier, prefix)

    @kante.filter_field(
        description="Only entities a role admitting this can take: what recording an event offers for it"
    )
    def admitted_by(self, info: Info, value: AdmittedByInput, prefix: str) -> Q:
        q = Q()
        if value.kinds:
            q |= Q(**{f"{prefix}kind_id__in": [str(k) for k in value.kinds]})
        if value.categories:
            q |= Q(
                **{f"{prefix}kind__category__in": [c.value for c in value.categories]}
            )
        if value.tags:
            q |= Q(**{f"{prefix}kind__tags__overlap": kind_tags.normalized(value.tags)})
        return q

    @kante.filter_field(
        description="Only entities in this storage now; with `deep`, also those in the storages below it"
    )
    def stored_in(self, info: Info, value: StoredInInput, prefix: str) -> Q:
        where = get_for_org(models.Storage, info, pk=value.storage)
        return storage.stored_in_q(prefix, where, value.deep, value.inherited)

    @kante.filter_field(
        description="True: only entities stored somewhere now. False: only those nobody has put away"
    )
    def stored(self, info: Info, value: bool, prefix: str) -> Q:
        return storage.stored_q(prefix, value)

    @kante.filter_field(
        description="True: only entities measured, themselves or a part of them (a mouse whose slice was imaged). False: only those never measured"
    )
    def measured(self, info: Info, value: bool, prefix: str) -> Q:
        q = measurements.measured_q(info, prefix)
        return q if value else ~q

    @kante.filter_field(
        description="Only entities measured (themselves or a part) by a measurement that started at or after this; with `measuredBefore`, inside both"
    )
    def measured_after(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        before = getattr(self, "measured_before", None) or None  # UNSET is falsy
        return measurements.measured_q(info, prefix, after=value, before=before)

    @kante.filter_field(
        description="Only entities measured (themselves or a part) by a measurement that started at or before this"
    )
    def measured_before(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        if getattr(self, "measured_after", None):
            return Q()  # `measuredAfter` asks for the window
        return measurements.measured_q(info, prefix, before=value)

    @kante.filter_field(
        description="True: only entities that took part in an event (any role; a lot applied, a mouse perfused). False: only those that never did"
    )
    def used(self, info: Info, value: bool, prefix: str) -> Q:
        q = measurements.used_q(info, prefix)
        return q if value else ~q

    @kante.filter_field(
        description="Only entities that took part in an event started at or after this (active lots: the last 90 days); with `usedBefore`, inside both"
    )
    def used_after(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        before = getattr(self, "used_before", None) or None  # UNSET is falsy
        return measurements.used_q(info, prefix, after=value, before=before)

    @kante.filter_field(
        description="Only entities that took part in an event started at or before this"
    )
    def used_before(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        if getattr(self, "used_after", None):
            return Q()  # `usedAfter` asks for the window
        return measurements.used_q(info, prefix, before=value)

    @kante.filter_field(description="Only the subjects a project's group sorted in")
    def in_group(self, info: Info, value: InGroupInput, prefix: str) -> Q:
        from entity import blinding, design

        project = get_for_org(models.Project, info, pk=value.project)
        if project.pk in blinding.view_of(info).projects:
            raise ValueError("You are blind to this project's groups")
        members = design.group_members(project)
        if value.group not in members:
            raise ValueError(f"'{project.name}' has no group `{value.group}`")
        return Q(**{f"{prefix}pk__in": members[value.group]})

    @kante.filter_field(
        description="Only entities holding each of these attribute values"
    )
    def has(self, info: Info, value: list[HasAttributeInput], prefix: str) -> Q:
        from entity import blinding

        blind = blinding.view_of(info).attribute_keys
        q = Q()
        for condition in value:
            if condition.attribute in blind:
                raise ValueError(f"You are blind to `{condition.attribute}`")
            q &= Q(
                **{
                    f"{prefix}attributes__contains": {
                        condition.attribute: condition.equals
                    }
                }
            )
        return q

    @kante.filter_field(
        description="Only entities expiring on or before this date (their kind EXPIRES, on one day or each its own): the lots to use up or reorder"
    )
    def expires_before(self, info: Info, value: datetime.date, prefix: str) -> Q:
        return logic.expiring_q(info.context.request.organization, value, prefix)

    @kante.filter_field(
        description="Only entities bearing this kind (its id), as their kind does or each its own: the mice with a YFP reporter"
    )
    def bears(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        from entity import blinding

        organization = info.context.request.organization
        q = Q(
            **{
                f"{prefix}kind__behaviours__type": "BEARS",
                f"{prefix}kind__behaviours__target_id": value,
            }
        )
        hidden = carrying.blinded_bearers(
            blinding.view_of(info).attributes, organization
        )
        for kind, column in logic.marked_columns("BEARS", organization).items():
            q |= Q(
                **{
                    f"{prefix}kind_id": kind,
                    f"{prefix}attributes__{column}__contains": [str(value)],
                }
            ) & ~Q(**{f"{prefix}pk__in": hidden})
        return q

    @kante.filter_field(
        description="Only entities carrying this kind (its id): of it, or bearing it through any chain of BEARS, as their kind does or each its own -- the lots that put Alexa 488 on a slice. A column you are blind to counts for nothing"
    )
    def carries(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        from entity import blinding

        hidden = carrying.blinded_bearers(
            blinding.view_of(info).attributes, info.context.request.organization
        )
        return Q(**{f"{prefix}kind_id__in": carrying.kinds(int(value))}) | Q(
            **{f"{prefix}pk__in": carrying.own(int(value), hidden)}
        )

    @kante.filter_field(
        description="Only entities that are, or bear, DNA or RNA encoding this, as their kind does or each its own: the mice with a Cre under CamKII. What it needs is not looked at. A column you are blind to counts for nothing"
    )
    def encodes(self, info: Info, value: EncodedInput, prefix: str) -> Q:
        from entity import blinding

        hidden = carrying.blinded_bearers(
            blinding.view_of(info).attributes, info.context.request.organization
        )
        product, promoter = value.ids()
        return Q(
            **{f"{prefix}kind_id__in": carrying.encoding_kinds(product, promoter)}
        ) | Q(**{f"{prefix}pk__in": carrying.encoding_own(product, promoter, hidden)})

    @kante.filter_field(description="Only entities of this kind (its id)")
    def kind(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}kind_id": value})

    @kante.filter_field(
        description="Only entities of one of these kinds (their ids); empty, any"
    )
    def kinds(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}kind_id__in": value}) if value else Q()

    @kante.filter_field(description="Only entities of this kind (its key)")
    def kind_key(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}kind__key": value})

    @kante.filter_field(
        description="Only entities of one of these kinds (their ids), or part of one that is, transitively: a cell of a brain slice counts as the slice's, the slice as its mouse's. Empty, any"
    )
    def within_kinds(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        if not value:
            return Q()
        within = models.EntityAncestry.objects.filter(
            ancestor__kind_id__in=value
        ).values("descendant_id")
        return Q(**{f"{prefix}id__in": within})

    @kante.filter_field(
        description="Only these entities (their ids) or their parts, transitively: a mouse and its slices and their cells. Empty, any"
    )
    def within_entities(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        if not value:
            return Q()
        within = models.EntityAncestry.objects.filter(ancestor_id__in=value).values(
            "descendant_id"
        )
        return Q(**{f"{prefix}id__in": within})

    @kante.filter_field(description="Only entities whose kind is of these categories")
    def category(self, info: Info, value: list[enums.KindCategory], prefix: str) -> Q:
        return Q(**{f"{prefix}kind__category__in": [c.value for c in value]})

    @kante.filter_field(
        description="Only what was made from these entities (their ids), event after event: the slices of a mouse's brain, the slides they went onto, a pair's grandchildren. Not the entities themselves"
    )
    def descended_from(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        roots = get_for_org_ids(info, value)
        return Q(**{f"{prefix}id__in": list(logic.made_closure(roots, up=False))})

    @kante.filter_field(
        description="Only what these entities (their ids) were made from, event after event: a slide's sections, their brains, the mice. Not the entities themselves"
    )
    def ancestors_of(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        roots = get_for_org_ids(info, value)
        return Q(**{f"{prefix}id__in": list(logic.made_closure(roots, up=True))})

    @kante.filter_field(
        description="Only the parts of this entity, transitively (not the entity itself)"
    )
    def part_of(self, info: Info, value: PartOfInput, prefix: str) -> Q:
        parts = ancestry.descendants(
            [int(value.entity)], depth=value.depth, itself=False
        )
        return Q(**{f"{prefix}id__in": parts})

    @kante.filter_field(
        description="True: only entities part of a SPECIMEN, at any depth; false: only those part of none (with `category: [STRUCTURE]`, the structures nobody said a sample of)"
    )
    def in_sample(self, info: Info, value: bool, prefix: str) -> Q:
        sampled = models.EntityAncestry.objects.filter(
            depth__gte=1,
            ancestor__kind__category=enums.KindCategoryChoices.SPECIMEN.value,
        ).values("descendant_id")
        inside = Q(**{f"{prefix}id__in": sampled})
        return inside if value else ~inside

    @kante.filter_field(description="Only the entities of a project")
    def project(self, info: Info, value: InProjectInput, prefix: str) -> Q:
        project = get_for_org(models.Project, info, pk=value.project)
        ids = logic.project_entity_ids(project, value.inherited)
        return Q(**{f"{prefix}id__in": ids})

    @kante.filter_field(description="Only entities that underwent a protocol")
    def underwent(self, info: Info, value: UnderwentInput, prefix: str) -> Q:
        ids = logic.underwent_entity_ids(
            info,
            protocol=str(value.protocol) if value.protocol else None,
            role=value.role,
            after=value.after,
            before=value.before,
            applied=matching(info, value.applied) if value.applied else None,
            inherited=value.inherited,
        )
        return Q(**{f"{prefix}id__in": ids})

    @kante.filter_field(
        description="Only entities measured by data of this array dataset (any of its anchors)"
    )
    def measured_in(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        mentions = models.InstanceMention.objects.filter(
            verb=enums.InstanceVerbChoices.MEASURES, anchor__dataset_id=value
        )
        return Q(**{f"{prefix}id__in": mentions.values("entity_id")})

    @kante.filter_field(
        description="Only entities marked by a shape of this annotation collection"
    )
    def marked_in(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        mentions = models.InstanceMention.objects.filter(
            annotation__collection_id=value
        )
        return Q(**{f"{prefix}id__in": mentions.values("entity_id")})


@kante.filter_type(models.InstanceMention)
class InstanceMentionFilter(IdsFilterMixin):
    id: auto

    @kante.filter_field(description="Only mentions saying this")
    def verb(self, info: Info, value: enums.InstanceVerb, prefix: str) -> Q:
        return Q(**{f"{prefix}verb": value.value})

    @kante.filter_field(description="Only mentions of this entity")
    def entity(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}entity_id": value})

    @kante.filter_field(
        description="Only links to this feature (`general`, `soma`, `ais.start`)"
    )
    def feature(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}feature": value})

    @kante.filter_field(
        description="Only mentions of this entity or anything it is made of: all data of Mouse 7, its slices and cells"
    )
    def within(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}entity_id__in": ancestry.descendants([int(value)])})

    @kante.filter_field(description="Only data acquired by this measurement")
    def measurement(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        event = get_for_org(models.Event, info, pk=value)
        return Q(**{f"{prefix}event_id": event.pk})

    @kante.filter_field(description="Only mentions of entities of this kind (its key)")
    def kind_key(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}entity__kind__key": value})

    @kante.filter_field(
        description="Only mentions from this array dataset: its anchors and its mask labels"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__dataset_id": value}) | Q(
            **{f"{prefix}segmentation__dataset_id": value}
        )

    @kante.filter_field(
        description="Only mentions from shapes of this annotation collection"
    )
    def annotation_collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}annotation__collection_id": value})

    @kante.filter_field(description="Only mentions from this shape")
    def annotation(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}annotation_id": value})

    @kante.filter_field(description="Only mentions from this anchor")
    def anchor(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor_id": value})

    @kante.filter_field(description="Only mentions from anchors of this table dataset")
    def table_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__table_id": value})

    @kante.filter_field(description="Only mentions from anchors of this sparse dataset")
    def sparse_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__sparse_id": value})

    @kante.filter_field(description="Only mentions from this scalar")
    def scalar(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}scalar_id": value})

    @kante.filter_field(
        description="Only mentions of a project's entities and their parts"
    )
    def project(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        project = get_for_org(models.Project, info, pk=value)
        return Q(**{f"{prefix}entity_id__in": logic.project_entity_ids(project)})

    @kante.filter_field(
        description="Only mentions of entities that underwent a protocol"
    )
    def underwent(self, info: Info, value: UnderwentInput, prefix: str) -> Q:
        ids = logic.underwent_entity_ids(
            info,
            protocol=str(value.protocol) if value.protocol else None,
            role=value.role,
            after=value.after,
            before=value.before,
            applied=matching(info, value.applied) if value.applied else None,
            inherited=value.inherited,
        )
        return Q(**{f"{prefix}entity_id__in": ids})


@kante.filter_type(models.ClassMention)
class ClassMentionFilter(IdsFilterMixin):
    id: auto

    @kante.filter_field(description="Only mentions saying this")
    def verb(self, info: Info, value: enums.ClassVerb, prefix: str) -> Q:
        return Q(**{f"{prefix}verb": value.value})

    @kante.filter_field(description="Only mentions of this kind (its id)")
    def kind(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}kind_id": value})

    @kante.filter_field(description="Only mentions of this kind (its key)")
    def kind_key(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}kind__key": value})

    @kante.filter_field(
        description="Only links to this feature of the kind (`general`, `soma`)"
    )
    def feature(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}feature": value})

    @kante.filter_field(
        description="Only mentions from this array dataset: its anchors and its mask labels"
    )
    def dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__dataset_id": value}) | Q(
            **{f"{prefix}segmentation__dataset_id": value}
        )

    @kante.filter_field(
        description="Only mentions from shapes of this annotation collection"
    )
    def annotation_collection(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}annotation__collection_id": value})

    @kante.filter_field(description="Only mentions from this shape")
    def annotation(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}annotation_id": value})

    @kante.filter_field(description="Only mentions from this anchor")
    def anchor(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor_id": value})

    @kante.filter_field(description="Only mentions from anchors of this table dataset")
    def table_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__table_id": value})

    @kante.filter_field(description="Only mentions from anchors of this sparse dataset")
    def sparse_dataset(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}anchor__sparse_id": value})


@kante.filter_type(models.Protocol)
class ProtocolFilter(IdsFilterMixin, OwnedFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Protocol, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(
        description="Only protocols with a role admitting kinds of this category (REAGENT: those using reagents)"
    )
    def uses(self, info: Info, value: enums.KindCategory, prefix: str) -> Q:
        return Q(**{f"{prefix}roles__contains": [{"categories": [value.value]}]})

    @kante.filter_field(
        description='Only protocols whose current version has a role naming this kind ("Used in" on a kind\'s page); the implicit `applied` role names none'
    )
    def kind(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}roles__contains": [{"kinds": [str(value)]}]})

    @kante.filter_field(
        description="Only protocols this entity can take part in: a declared role (IN or THROUGH) admits its kind; the implicit `applied` role counts for REAGENT kinds"
    )
    def playable_by(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}id__in": logic.playable_protocol_ids(info, str(value))})

    @kante.filter_field(
        description="Only protocols this setup meets the setup need of: named in it, or of a category it names (case-insensitive), or any setup"
    )
    def runs_on(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        setup = get_for_org(core_models.Setup, info, pk=value)
        return Q(**{f"{prefix}id__in": logic.protocols_running_on(info, setup)})


@kante.filter_type(models.PlannedEvent)
class PlannedEventFilter(IdsFilterMixin):
    id: auto
    series: auto

    @kante.filter_field(description="Only plans still running at or after this time")
    def from_(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}end__gte": value}) | Q(
            **{f"{prefix}end__isnull": True, f"{prefix}start__gte": value}
        )

    @kante.filter_field(description="Only plans starting before this time")
    def to(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}start__lt": value})

    @kante.filter_field(description="Only plans in these states")
    def status(self, info: Info, value: list[enums.PlanStatus], prefix: str) -> Q:
        return Q(**{f"{prefix}status__in": [s.value for s in value]})

    @kante.filter_field(description="Only plans of these categories")
    def category(self, info: Info, value: list[enums.EventCategory], prefix: str) -> Q:
        return Q(**{f"{prefix}category__in": [c.value for c in value]})

    @kante.filter_field(description="Only plans assigned to these users")
    def assignees(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}assignee_id__in": value})

    @kante.filter_field(description="Only plans booked on these setups")
    def setups(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}setup_id__in": value})

    @kante.filter_field(description="Only plans of these projects")
    def projects(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}project_id__in": value})

    @kante.filter_field(description="Only plans following these protocols")
    def protocols(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}protocol_id__in": value})

    @kante.filter_field(
        description="true: only plans still to book a setup for (open, its protocol runs on a setup, none booked); false: the others"
    )
    def needs_setup(self, info: Info, value: bool, prefix: str) -> Q:
        from entity import planning

        found = planning.needs_setup_q(prefix)
        return found if value else ~found

    @kante.filter_field(description="Only plans involving one of these entities")
    def entities(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        plans = models.PlannedParticipant.objects.filter(entity_id__in=value)
        return Q(**{f"{prefix}pk__in": plans.values("plan_id")})

    @kante.filter_field(
        description="true: only plans still to do whose time is past; false: the others"
    )
    def overdue(self, info: Info, value: bool, prefix: str) -> Q:
        from entity import planning

        late = planning.overdue_q(timezone.now(), prefix)
        return late if value else ~late


@kante.filter_type(models.Event)
class EventFilter(IdsFilterMixin, OwnedFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Event, queryset, value, prefix)

    id: auto

    @kante.filter_field(description="Only events of these categories")
    def category(self, info: Info, value: list[enums.EventCategory], prefix: str) -> Q:
        return Q(**{f"{prefix}category__in": [c.value for c in value]})

    @kante.filter_field(description="Only events on one of these setups (their ids)")
    def setups(self, info: Info, value: list[strawberry.ID], prefix: str) -> Q:
        return Q(**{f"{prefix}setup_id__in": value})

    @kante.filter_field(
        description="Only events on a setup of this category: 'vibratome', 'confocal'"
    )
    def setup_category(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}setup__category__iexact": value})

    @kante.filter_field(
        description="Search its name and its protocol's (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value}) | Q(
            **{f"{prefix}protocol__name__icontains": value}
        )

    @kante.filter_field(description="Only events that started at or after this")
    def after(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}start__gte": value})

    @kante.filter_field(description="Only events that started at or before this")
    def before(self, info: Info, value: datetime.datetime, prefix: str) -> Q:
        return Q(**{f"{prefix}start__lte": value})

    @kante.filter_field(
        description="Only events an entity of this kind took part in, known or not, in any role (a kind's recent uses: with `ordering: [{start: DESC}]`)"
    )
    def kind(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        taking = measurements.participations(info).filter(logic.of_kind_q(value))
        return Q(**{f"{prefix}pk__in": taking.values("event_id")})

    @kante.filter_field(
        description="Only events of this protocol, whichever version they followed"
    )
    def protocol(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}protocol_id": value})

    @kante.filter_field(
        description="Only events that followed this version (a `ProtocolVersion` id)"
    )
    def protocol_version(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}protocol_version_id": value})

    @kante.filter_field(
        description="Only events this entity took part in, and measurements of it or anything it is made of"
    )
    def entity(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        measured = logic.measurement_ids_of(logic.descendant_ids([int(value)]))
        return Q(**{f"{prefix}participants__entity_id": value}) | Q(
            **{f"{prefix}id__in": measured}
        )

    @kante.filter_field(
        description="Only events of a project's entities, their parts, and what its members are part of; and measurements of its entities and their parts"
    )
    def project(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        project = get_for_org(models.Project, info, pk=value)
        measured = logic.measurement_ids_of(logic.project_entity_ids(project))
        return Q(**{f"{prefix}id__in": logic.project_event_ids(project)}) | Q(
            **{f"{prefix}id__in": measured}
        )


@kante.filter_type(models.Project)
class ProjectFilter(IdsFilterMixin, OwnedFilterMixin, PinnedFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Project, queryset, value, prefix)

    id: auto
    name: FilterLookup[str] | None

    @kante.filter_field(
        description="Archived projects (true) or active ones (false). Lists leave archived ones out unless asked"
    )
    def archived(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}archive__isnull": not value})

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(
        description="Only projects holding this entity: as a member, or through what it is part of"
    )
    def entity(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        holding = models.Project.objects.filter(
            entities__in=ancestry.ancestors([int(value)])
        )
        return Q(**{f"{prefix}id__in": holding.values("id")})


@kante.filter_type(models.RelationType)
class RelationTypeFilter(IdsFilterMixin, OwnedFilterMixin):
    id: auto

    @kante.filter_field(
        description="Search label and inverse label (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}label__icontains": value}) | Q(
            **{f"{prefix}inverse_label__icontains": value}
        )

    @kante.filter_field(
        description="Only types that may point to this kind: those naming it, and those pointing to any"
    )
    def points_to(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}targets": value}) | Q(
            **{f"{prefix}targets__isnull": True}
        )


@kante.filter_type(models.Relation)
class RelationFilter(IdsFilterMixin, OwnedFilterMixin):
    id: auto

    @kante.filter_field(description="Only relations of this type")
    def type(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}type_id": value})

    @kante.filter_field(description="Only relations this entity is at either end of")
    def entity(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}source_id": value}) | Q(**{f"{prefix}target_id": value})

    @kante.filter_field(description="Only relations from this entity")
    def source(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}source_id": value})

    @kante.filter_field(description="Only relations to this entity")
    def target(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}target_id": value})


@kante.filter_type(models.StorageType)
class StorageTypeFilter(IdsFilterMixin, OwnedFilterMixin):
    id: auto

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})


@kante.filter_type(models.Storage)
class StorageFilter(IdsFilterMixin, OwnedFilterMixin):
    id: auto

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(description="Only the storages directly in this one")
    def parent(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}parent_id": value})

    @kante.filter_field(
        description="True: only the tops of the tree (in no other storage). False: only those in one"
    )
    def root(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}parent__isnull": value})

    @kante.filter_field(description="Only storages made from this type")
    def type(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}type_id": value})

    @kante.filter_field(
        description="True: only storages with slots. False: only places without (shelves, drawers, rooms)"
    )
    def has_layout(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}rows__isnull": not value})

    @kante.filter_field(
        description="True: only storages that can take one more thing (a free slot, or no layout to fill). With `hasLayout`, the boxes with a free slot"
    )
    def has_space(self, info: Info, value: bool, prefix: str) -> Q:
        return storage.has_space_q(prefix, value)

    @kante.filter_field(
        description="Only storages under this one, at any depth (itself left out)"
    )
    def within(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        root = get_for_org(models.Storage, info, pk=value)
        return Q(**{f"{prefix}pk__in": storage.subtree(root.pk)}) & ~Q(
            **{f"{prefix}pk": root.pk}
        )


@kante.filter_type(models.Placement)
class PlacementFilter(IdsFilterMixin, OwnedFilterMixin):
    id: auto

    @kante.filter_field(description="Only this entity's placements: its history")
    def entity(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}entity_id": value})

    @kante.filter_field(
        description="Only placements in this storage, past ones included unless `current`"
    )
    def storage(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}storage_id": value})

    @kante.filter_field(
        description="True: only where things are now. False: only the history"
    )
    def current(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}removed_at__isnull": value})

    @kante.filter_field(
        description="Only placements made as part of this protocol event"
    )
    def event(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}event_id": value}) | Q(
            **{f"{prefix}removal_event_id": value}
        )


@kante.filter_type(core_models.ArrayDataset, name="MeasuredArrayDatasetFilter")
class MeasuredArrayDatasetFilter(core_filters.ArrayDatasetFilter):
    """An array dataset filter that also asks about the things a dataset measures: the entity app's, so core stays unaware of it."""

    @kante.filter_field(
        description="Only datasets measuring (a MEASURES mention on any of their anchors) an entity matching this: what it was the image of"
    )
    def about(self, info: Info, value: EntityFilter, prefix: str) -> Q:
        return Q(**{f"{prefix}pk__in": measuring(info, value)})

    @kante.filter_field(
        description="Only datasets with a channel known to show `shows` and/or to detect `fluorophore` (both on one channel), with one of `evidence` if given. Read from the stored labelling; a fact resting on a column you are blind to is not shown"
    )
    def channel(self, info: Info, value: ChannelInput, prefix: str) -> Q:
        return Q(**{f"{prefix}pk__in": showing(info, value)})


def measuring(info: Info, value: EntityFilter) -> QuerySet:
    """The ids of the datasets measuring (a MEASURES mention on an anchor) an entity ``value`` admits: a subquery."""
    return models.InstanceMention.objects.filter(
        verb=enums.InstanceVerbChoices.MEASURES,
        anchor__isnull=False,
        entity_id__in=matching(info, value),
    ).values("anchor__dataset_id")


def showing(info: Info, value: ChannelInput) -> QuerySet:
    """The ids of the datasets with a channel ``value`` describes, from the stored labelling,
    hiding a fact that rests on a column the viewer is blind to: a subquery."""
    from entity import blinding

    hidden = carrying.blinded_bearers(
        blinding.view_of(info).attributes,
        info.context.request.organization,
        ("BEARS", "BINDS", "FLUORESCES", "STAINS"),
    )
    facts = models.ChannelFact.objects.exclude(relied_on__overlap=hidden)
    if value.evidence:
        facts = facts.filter(evidence__in=[e.value for e in value.evidence])
    role = enums.ChannelFactRoleChoices
    wanted = [
        (role.SHOWS, value.shows),
        (role.FLUOROPHORE, value.fluorophore),
    ]
    wanted = [(r, k) for r, k in wanted if k is not None]
    if not wanted:
        raise ValueError("Say what the channel shows or detects")
    (first_role, first_kind), *rest = wanted
    found = facts.filter(role=first_role, kind_id=first_kind)
    for other_role, other_kind in rest:
        # The same channel: an index, or the one channel of a dataset without `c`.
        found = found.filter(
            Exists(
                facts.filter(
                    Q(channel=OuterRef("channel")) | Q(channel__isnull=True),
                    dataset_id=OuterRef("dataset_id"),
                    role=other_role,
                    kind_id=other_kind,
                )
            )
        )
    return found.values("dataset_id")
