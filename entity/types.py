import dataclasses
import datetime
from collections import defaultdict
from enum import Enum
from typing import TYPE_CHECKING, Annotated, Any, cast

import kante
import strawberry
from arkitekt_datalayer.types import MediaStore
from arkitekt_service.rich_text import KursivLike
from asgiref.sync import sync_to_async
from django.db.models import Prefetch, Q, QuerySet
from django.utils import timezone
from kante.types import Info
from kursiv import document as kursiv_document
from strawberry import auto
from strawberry.scalars import JSON

from core import enums as core_enums
from core import models as core_models
from core import types as core_types
from core.creation import app_identifier_of
from core.logic import lineage as lineage_logic
from core.logic.descriptor_filter import DescriptorOperator
from core.logic.organization import organization_row
from core.scoping import for_org, get_for_org
from core.types._shared import DESCRIPTORS_DESCRIPTION, OrgScoped, resolve_descriptors
from core.types.auth import Archive, Client, Task, User
from core.types.lineage import LineageNodeKind, MeasuredNode
from core.utils import per_request
from entity import (
    availability,
    blinding,
    design,
    enums,
    features,
    filters,
    frames,
    identities,
    labelling,
    logic,
    lookups,
    measuring,
    models,
    order,
    planning,
    readouts,
    relations,
    stock,
    storage,
)
from entity.identity_types import Identity, identity_of
from entity.inputs import (
    COMPUTED_ONLY_DESCRIPTION,
    ReadoutDraftInput,
    ReadoutInsideInput,
    ReadoutPathInput,
    measures_of,
    path_of,
)
from kanne_server import scalars as kanne_scalars
from optikit.path_types import CurvePoint

if TYPE_CHECKING:
    from entity import subjects


@strawberry.type(description="A kind's entry in a public database")
class KindIdentifier:
    source: enums.KindSource
    accession: str = strawberry.field(
        description="The entry: a PubChem CID, a UniProt accession, an FPbase slug, an RRID number"
    )

    @strawberry.field(description="The entry's page")
    def url(self) -> str:
        return lookups.url_of(self.source, self.accession)


@strawberry.type(
    description="A declared value: a protocol's or role's parameter, a kind's attribute"
)
class Parameter:
    key: str
    type: enums.ParameterType
    label: str | None = strawberry.field(
        description="What a form shows; the key when null", default=None
    )
    description: str | None = strawberry.field(
        description="What it means and how it is measured", default=None
    )
    unit: str | None = None
    choices: list["Choice"] | None = strawberry.field(
        description="A CHOICE's choices, in order", default=None
    )
    min: float | None = strawberry.field(
        description="A FLOAT's or INT's lowest value", default=None
    )
    max: float | None = strawberry.field(
        description="A FLOAT's or INT's highest value", default=None
    )


@strawberry.type(
    description="One choice of a CHOICE: its value is what is stored, its label what is shown"
)
class Choice:
    value: str
    label: str | None = None
    description: str | None = None


def _parameters(specs: list[dict]) -> list[Parameter]:
    return [
        Parameter(
            key=s["key"],
            type=enums.ParameterType(s["type"]),
            label=s.get("label"),
            description=s.get("description"),
            unit=s.get("unit"),
            choices=[
                Choice(
                    value=c["value"],
                    label=c.get("label"),
                    description=c.get("description"),
                )
                for c in s["choices"]
            ]
            if s.get("choices")
            else None,
            min=s.get("min"),
            max=s.get("max"),
        )
        for s in specs
    ]


@strawberry.type(
    description="One constraint a linkable's descriptors meet, as a rekuest port states its `requires`"
)
class FeatureRequirement:
    key: str
    operator: DescriptorOperator
    value: JSON | None


@strawberry.type(
    description="What may be a feature: a structure (`@mikro/annotation`), and what its descriptors must say"
)
class FeatureLinkable:
    identifier: str
    requires: list[FeatureRequirement]


@strawberry.type(
    description="A named part of a kind a link points at: `general` (the whole thing), `soma`, `ais.start`"
)
class KindFeature:
    key: str = strawberry.field(description="Dotted under its parent: `ais.start`")
    label: str | None
    description: str | None = strawberry.field(
        description="What it is, for whoever links something to it: its definition"
    )
    cardinality: enums.FeatureCardinality = strawberry.field(
        description="How many places may be one entity's feature"
    )
    linkables: list[FeatureLinkable] = strawberry.field(
        description="What may be it; empty takes anything. Data about the feature needs none of these"
    )
    symbol: "KindSymbol | None" = strawberry.field(
        default=None, description="What it is drawn as; null: drawn by its name"
    )
    when: "FeatureWhen | None" = strawberry.field(
        default=None,
        description="Where it is offered: its conditions, as a suggestion or a rule; null, everywhere",
    )
    suggested: bool = strawberry.field(
        default=False,
        description="In `kindFeatures(markableIn:)`: its `when` holds for the sample there",
    )
    of_kind: strawberry.Private[models.EntityKind | None] = None

    @strawberry.field(description="The kind declaring it")
    def kind(self) -> "EntityKind | None":
        return cast("EntityKind | None", self.of_kind)

    @strawberry.field(description="The feature it is part of, by key")
    def parent(self) -> str | None:
        return self.key.rpartition(".")[0] or None

    @strawberry.field(description="Whether it is the implicit whole thing")
    def general(self) -> bool:
        return self.key == features.GENERAL


@strawberry.type(
    description="One condition: the thing underwent the protocol (any version), or is part of one that did, in an event applying one of the kinds"
)
class FeatureCondition:
    protocol_id: strawberry.Private[int | None]
    kind_ids: strawberry.Private[list[int]]

    @strawberry.field(description="The protocol; null, any procedure")
    def protocol(self, info: Info) -> "Protocol | None":
        if self.protocol_id is None:
            return None
        found = models.Protocol.objects.filter(pk=self.protocol_id).first()
        return cast("Protocol | None", found)

    @strawberry.field(
        description="Reagent kinds the event applied, any of them; empty, any"
    )
    def applied_kinds(self, info: Info) -> list["EntityKind"]:
        return cast(
            list["EntityKind"],
            list(models.EntityKind.objects.filter(pk__in=self.kind_ids)),
        )


@strawberry.type(description="When a feature is offered: its conditions, OR'd")
class FeatureWhen:
    mode: enums.RuleMode = strawberry.field(
        description="SUGGESTION: offered first where it holds. RULE: only there, and refused elsewhere"
    )
    conditions: list[FeatureCondition]


def _feature_when(stored: dict | None) -> FeatureWhen | None:
    if not stored:
        return None
    return FeatureWhen(
        mode=enums.RuleMode(stored["mode"]),
        conditions=[
            FeatureCondition(
                protocol_id=c.get("protocol"), kind_ids=c.get("kinds") or []
            )
            for c in stored.get("conditions") or []
        ],
    )


def _feature_symbol(stored: dict | None) -> "KindSymbol | None":
    if not stored:
        return None
    return KindSymbol(
        source=stored["source"], hash=stored["hash"], component_tree=stored["tree"]
    )


def kind_features(kind: models.EntityKind) -> list[KindFeature]:
    return [
        KindFeature(
            key=f["key"],
            label=f.get("label"),
            description=f.get("description"),
            cardinality=enums.FeatureCardinality(f.get("cardinality") or "MANY"),
            linkables=[
                FeatureLinkable(
                    identifier=linkable["identifier"],
                    requires=[
                        FeatureRequirement(
                            key=r["key"],
                            operator=DescriptorOperator(r["operator"]),
                            value=r.get("value"),
                        )
                        for r in linkable.get("requires") or []
                    ],
                )
                for linkable in f.get("linkables") or []
            ],
            symbol=_feature_symbol(f.get("symbol")),
            when=_feature_when(f.get("when")),
            of_kind=kind,
        )
        for f in features.declared(kind)
    ]


def _expiries(info: Info) -> tuple[dict[int, str], dict[int, datetime.date]]:
    """The organization's expiry columns and days by kind, once per request."""
    org = info.context.request.organization
    return per_request(
        info,
        "_mikro_expiries",
        lambda: (logic.marked_columns("EXPIRES", org), logic.kind_expiries(org)),
    )


def _storage_path(info: Info, row: models.Storage) -> list[models.Storage]:
    """``storage.path`` from the organization's tree, loaded once per request: a page of rows costs two queries, not two each."""
    parents, rows = per_request(info, "_mikro_storage_tree", lambda: _storage_tree(row))
    ids, at = [], row.pk
    while at is not None and len(ids) <= storage.MAX_DEPTH:
        ids.append(at)
        at = parents.get(at)
    ids.reverse()
    if not row.get_deferred_fields():
        rows.setdefault(row.pk, row)
    if missing := [i for i in ids if i not in rows]:
        rows.update(models.Storage.objects.in_bulk(missing))
    return [rows[i] for i in ids if i in rows]


def _storage_tree(
    row: models.Storage,
) -> tuple[dict[int, int | None], dict[int, models.Storage]]:
    """Every storage's parent in ``row``'s organization, and the storages that hold storages."""
    parents = dict(
        models.Storage.objects.filter(organization_id=row.organization_id).values_list(  # pyright: ignore[reportAttributeAccessIssue]
            "id", "parent_id"
        )
    )
    holders = {p for p in parents.values() if p is not None}
    return parents, models.Storage.objects.in_bulk(holders)


def _bonded(kind: object, verb: str) -> list:
    rows = models.KindBehaviour.objects.filter(
        kind=kind, type=verb, attribute__isnull=True
    )
    return [b.target for b in rows.select_related("target").order_by("target__key")]


@strawberry.type(description="How something is kept: its temperature and a note")
class StorageConditions:
    temperature: float | None = strawberry.field(description="In °C")
    note: str | None = strawberry.field(
        description="`keep dark`, `upright`, `protected from light`"
    )


@strawberry.type(
    description="A vendor's offer: who sells it, under which number, in which pack"
)
class Offer:
    vendor: str
    catalog_number: str | None = strawberry.field(
        description="The vendor's catalogue number"
    )
    pack_size: str | None = strawberry.field(
        description="What one order brings: `100 µl`, `5 x 1 mg`"
    )
    url: str | None = strawberry.field(description="Its shop page")


def _curve(points: list[list[float]] | None) -> list[CurvePoint] | None:
    if points is None:
        return None
    return [
        CurvePoint(wavelength=cast(kanne_scalars.Length, round(at)), value=value)
        for at, value in points
    ]


def _offer(r: models.KindBehaviour) -> Offer | None:
    if r.vendor is None:
        return None
    return Offer(
        vendor=r.vendor,
        catalog_number=r.catalog_number,
        pack_size=r.pack_size,
        url=r.order_url,
    )


def _conditions(
    temperature: float | None, note: str | None
) -> StorageConditions | None:
    if temperature is None and note is None:
        return None
    return StorageConditions(temperature=temperature, note=note)


@strawberry.type(
    description="A state a kind's molecules can be in (Dendra2: green, red); one it does not fluoresce in is dark"
)
class KindState:
    key: str
    label: str
    description: str | None = strawberry.field(
        default=None, description="How it gets there and back, in words"
    )


@strawberry.type(
    description="One thing a kind does: FLUORESCES (its peaks), STAINS (its absorbance, stain vector), BINDS, BEARS or ENCODES a `target` kind, EXPIRES (on a day), STORABLE (how kept), ORDERABLE (an `offer`); the same for every one of its entities, or different for each, when `attribute` names the column holding each one's own"
)
class KindBehaviour:
    id: strawberry.ID
    type: enums.BehaviourType
    attribute: str | None = strawberry.field(
        description="Different for each entity: the column holding each one's own (its peaks, its stain, the kinds it binds or bears, its expiry day)"
    )
    expires_on: datetime.date | None = strawberry.field(
        description="EXPIRES, the same for every one: the day they expire"
    )

    per_entity: bool = strawberry.field(
        description="Whether it is different for each of the kind's entities: `attribute` names the column, or (RELATES) each one has relations of its own"
    )
    relation: "RelationType | None" = strawberry.field(
        description="RELATES: the relation type; with a `target` every one relates to that kind"
    )

    target: "EntityKind | None" = strawberry.field(
        description="BINDS, BEARS, ENCODES: the kind it binds, bears or encodes"
    )
    promoter: "EntityKind | None" = strawberry.field(
        description="ENCODES: the promoter built in front of it; null, not known or that of the gene it was put into"
    )
    needs: list["EntityKind"] = strawberry.field(
        description="ENCODES: the kinds it was built to need, all of them, before anything is made (Cre, tamoxifen)"
    )
    excitation: kanne_scalars.Length | None = strawberry.field(
        description="FLUORESCES: its excitation peak"
    )
    emission: kanne_scalars.Length | None = strawberry.field(
        description="FLUORESCES: its emission peak"
    )
    excitation_curve: list[CurvePoint] | None = strawberry.field(
        default=None,
        description="FLUORESCES: how well each wavelength excites it, the best 1; null, only its peak is known",
    )
    emission_curve: list[CurvePoint] | None = strawberry.field(
        default=None,
        description="FLUORESCES: how much it gives off at each wavelength, the most 1; null, only its peak is known",
    )
    state: str | None = strawberry.field(
        default=None,
        description="FLUORESCES: the kind's state it does so in, by key; null, always",
    )
    absorbance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="STAINS: its absorbance peak"
    )
    stain_vector: list[float] | None = strawberry.field(
        default=None,
        description="STAINS: its reference RGB optical density, unit length",
    )
    storage_conditions: StorageConditions | None = strawberry.field(
        default=None,
        description="STORABLE: how every one is kept; where each one is, is its `placement`",
    )
    offer: Offer | None = strawberry.field(
        default=None, description="ORDERABLE: the vendor's offer"
    )
    pseudonym_template: str | None = strawberry.field(
        default=None,
        description="IDENTIFIABLE: how the server names its entities (`sub-{n:03}`, `{codename}`)",
    )
    barcode_symbology: enums.BarcodeSymbology | None = strawberry.field(
        default=None,
        description="BARCODED: how the code on each one's label is drawn; what it says is each one's `reference`, without its `barcode:`",
    )


@strawberry.type(description="What a kind or a protocol is drawn as: a LOGO blok")
class KindSymbol:
    source: str = strawberry.field(description="The blok in BSX")
    hash: str = strawberry.field(
        description="`sha256:` of what it draws: keep a drawing under it"
    )
    component_tree: JSON = strawberry.field(
        description="The blok parsed: a list of roots, as `Blok.componentTree`"
    )


@kante.django_type(
    models.EntityKind,
    filters=filters.EntityKindFilter,
    pagination=True,
    ordering=order.EntityKindOrder,
    description="A kind of thing (Animal, Cell, Nucleus, MAP2). Flat: kinds have no parents",
)
class EntityKind(OrgScoped):
    id: auto
    key: str
    label: str
    description: str | None
    category: enums.KindCategory

    @kante.django_field(
        description="What it is called where there is no room (`αNeuN`, `AF488`), as someone typed it; its label where no one did",
        only=["short_label", "label"],
    )
    def short_label(self, info: Info) -> str:
        kind = cast(models.EntityKind, self)
        return kind.short_label or kind.label

    @kante.django_field(
        description="Whether data may MEASURE its entities: a SPECIMEN. Others are MARKED in their specimen's data",
        only=["category"],
    )
    def measurable(self, info: Info) -> bool:
        return measuring.measurable(cast(models.EntityKind, self))

    @kante.django_field(
        annotate={"_entity_count": lambda info: measuring.entity_count_expression()},
        description="How many entities of it there are (trashed ones not counted)",
    )
    def entity_count(self, info: Info) -> int:
        kind = cast(models.EntityKind, self)
        found = getattr(kind, "_entity_count", None)
        return (
            found
            if found is not None
            else models.Entity.objects.filter(kind=kind).count()
        )

    @kante.django_field(
        annotate={
            "_last_measured": lambda info: measuring.kind_last_measured_expression(info)
        },
        description="When one of its entities, or a part of one, was last measured (the measurement's start); null when never",
    )
    def last_measured(self, info: Info) -> datetime.datetime | None:
        kind = cast(models.EntityKind, self)
        if hasattr(kind, "_last_measured"):
            return kind._last_measured  # pyright: ignore[reportAttributeAccessIssue]
        return (
            models.EntityKind.objects.filter(pk=kind.pk)
            .annotate(last=measuring.kind_last_measured_expression(info))
            .values_list("last", flat=True)
            .first()
        )

    tags: list[str] = kante.django_field(
        description="The words it is filed under (`antibody`, `virus`): a protocol role can admit every kind carrying one"
    )
    created_at: datetime.datetime
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(description="Whether you pinned it to your home")
    def pinned(self, root: models.EntityKind, info: Info) -> bool:
        return root.pinned_by.filter(id=info.context.request.user.id).exists()

    @kante.django_field(
        description="The structure kinds its things may hold, as declared (walked through them when offering features)"
    )
    def contains(self, root: models.EntityKind, info: Info) -> list["EntityKind"]:
        return cast(list["EntityKind"], list(root.contains.order_by("label", "pk")))

    @kante.django_field(
        description="Open proposals that its things hold another kind, newest first: a curator accepts or declines each"
    )
    def proposed_contains(
        self, root: models.EntityKind, info: Info
    ) -> list["KindContainsProposal"]:
        return cast(
            list["KindContainsProposal"],
            list(
                root.contains_proposals.filter(  # pyright: ignore[reportAttributeAccessIssue]
                    status=enums.ProposalStatusChoices.OPEN.value
                ).select_related("contains", "proposed_by")
            ),
        )

    @kante.django_field(
        description="SUGGESTION: what it contains is offered first. RULE: nothing else may be part of its things",
        only=["contains_mode"],
    )
    def contains_mode(self, root: models.EntityKind, info: Info) -> enums.RuleMode:
        return enums.RuleMode(root.contains_mode)

    @kante.django_field(
        description="What it is drawn as; null: drawn by its name or category",
        only=["symbol", "symbol_tree", "symbol_hash"],
    )
    def symbol(self, root: models.EntityKind, info: Info) -> KindSymbol | None:
        if not root.symbol:
            return None
        return KindSymbol(
            source=root.symbol,
            hash=cast(str, root.symbol_hash),
            component_tree=root.symbol_tree,
        )

    @kante.django_field(
        description="The states its molecules can be in; what it does may depend on them (`behaviours.state`)",
        only=["states"],
    )
    def states(self, root: models.EntityKind, info: Info) -> list[KindState]:
        return [
            KindState(
                key=s["key"],
                label=s.get("label") or s["key"],
                description=s.get("description"),
            )
            for s in root.states
        ]

    @kante.django_field(
        description="What it does: fluoresces, stains, binds a kind, bears a kind (channel labelling walks these); expires, carries (fields of its entities)"
    )
    def behaviours(self, info: Info) -> list[KindBehaviour]:
        rows = models.KindBehaviour.objects.filter(kind=self).select_related(
            "target", "relation", "promoter"
        )
        needed = models.EntityKind.objects.in_bulk(
            {pk for r in rows for pk in r.needs or []}
        )
        return [
            KindBehaviour(
                id=strawberry.ID(str(r.pk)),
                type=enums.BehaviourType(r.type),
                target=cast("EntityKind | None", r.target),
                promoter=cast("EntityKind | None", r.promoter),
                needs=cast(
                    'list["EntityKind"]',
                    [needed[pk] for pk in r.needs or [] if pk in needed],
                ),
                excitation=r.excitation,
                emission=r.emission,
                excitation_curve=_curve(r.excitation_curve),
                emission_curve=_curve(r.emission_curve),
                state=r.state,
                absorbance=r.absorbance,
                stain_vector=r.stain_vector,
                expires_on=r.expires_on,
                attribute=r.attribute,
                relation=cast("RelationType | None", r.relation),
                per_entity=r.each,
                storage_conditions=_conditions(r.storage_temperature, r.storage_note),
                offer=_offer(r),
                pseudonym_template=r.pseudonym_template,
                barcode_symbology=(
                    enums.BarcodeSymbology(r.barcode_symbology)
                    if r.barcode_symbology
                    else None
                ),
            )
            for r in rows.order_by("type", "target__key", "emission", "vendor")
        ]

    @kante.django_field(
        description="What it binds by affinity (its BINDS behaviours): an antigen, a species' IgG, DNA"
    )
    def binds(self, info: Info) -> list["EntityKind"]:
        return _bonded(self, "BINDS")

    @kante.django_field(
        description="What it bears covalently (its BEARS behaviours): a conjugate's dye, an antibody's IgG"
    )
    def bears(self, info: Info) -> list["EntityKind"]:
        return _bonded(self, "BEARS")

    @kante.django_field(
        description="What is made from it, a stretch of DNA or RNA (its ENCODES behaviours): its proteins, its RNAs"
    )
    def encodes(self, info: Info) -> list["EntityKind"]:
        return _bonded(self, "ENCODES")

    smiles: str | None = kante.django_field(
        description="Its structure as SMILES, for a small molecule; formula and weight follow from it"
    )

    @kante.django_field(
        description="Its entries in public databases: PubChem, UniProt, FPbase, Antibody Registry"
    )
    def identifiers(self, info: Info) -> list[KindIdentifier]:
        rows = models.KindIdentifier.objects.filter(kind=self).order_by("source")
        return [
            KindIdentifier(source=enums.KindSource(r.source), accession=r.accession)
            for r in rows
        ]

    @kante.django_field(description="Whether it fluoresces: a channel can detect it")
    def fluoresces(self, info: Info) -> bool:
        return logic.fluoresces(cast(models.EntityKind, self))

    @kante.django_field(
        description="Whether it stains: a transmitted-light channel shows it"
    )
    def stains(self, info: Info) -> bool:
        return logic.stains(cast(models.EntityKind, self))

    @kante.django_field(
        only=["attributes"], description="What its entities record: genotype, sex"
    )
    def attributes(self, info: Info) -> list[Parameter]:
        return _parameters(cast(models.EntityKind, self).attributes)

    @kante.django_field(
        only=["archived_attributes"],
        description="Columns taken away: hidden, their values kept on its entities; declared again, restored. An admin deletes one for good",
    )
    def archived_attributes(self, info: Info) -> list[Parameter]:
        return _parameters(cast(models.EntityKind, self).archived_attributes)

    @kante.django_field(
        description="Relations its entities keep of types it no longer relates by: hidden, kept; related by again, shown. An admin deletes them for good"
    )
    def archived_relations(self, info: Info) -> list["ArchivedRelation"]:
        return [
            ArchivedRelation(type=cast("RelationType", t), count=n)
            for t, n in relations.archived(cast(models.EntityKind, self))
        ]

    @kante.django_field(
        only=["measures"],
        description="Its default measures: what a project's readout of it starts from",
    )
    def measures(self, info: Info) -> list["ReadoutMeasure"]:
        return [
            ReadoutMeasure.of(m) for m in cast(models.EntityKind, self).measures or []
        ]

    @kante.django_field(
        only=["features"],
        description="Its features, `general` (the whole thing) first: the parts a link names, `soma`, `ais.start`",
    )
    def features(self, info: Info) -> list[KindFeature]:
        return kind_features(cast(models.EntityKind, self))

    @kante.django_field(
        description="Its class mentions: channels showing it, shapes and mask labels classified as one"
    )
    def mentions(
        self,
        info: Info,
        verb: enums.ClassVerb | None = None,
        feature: str | None = None,
    ) -> list["ClassMention"]:
        mentions = self.mentions.all()
        if verb:
            mentions = mentions.filter(verb=verb.value)
        if feature is not None:
            mentions = mentions.filter(feature=feature)
        return list(mentions)


#: Where `Entity.placement` finds its prefetched answer on a page of entities.
_CURRENT_PLACEMENT_ATTR = "_prefetched_current_placement"
_CURRENT_PLACEMENT_PREFETCH = lambda info: Prefetch(  # noqa: E731
    "placements",
    queryset=models.Placement.objects.filter(removed_at__isnull=True).select_related(
        "storage", "creator"
    ),
    to_attr=_CURRENT_PLACEMENT_ATTR,
)

#: Where `Entity.sample` and `Entity.subject` find what it is in, nearest first, on a page of entities.
_SAMPLED_IN_ATTR = "_prefetched_sampled_in"
_SAMPLED_IN_PREFETCH = lambda info: Prefetch(  # noqa: E731
    "ancestor_links",
    queryset=models.EntityAncestry.objects.filter(depth__gte=1)
    .select_related("ancestor__kind")
    .order_by("depth"),
    to_attr=_SAMPLED_IN_ATTR,
)


def _nearest_in(entity: models.Entity, category: str) -> models.Entity | None:
    """The nearest thing ``entity`` is part of whose kind is of ``category``."""
    links = getattr(entity, _SAMPLED_IN_ATTR, None)
    if links is None:
        links = (
            models.EntityAncestry.objects.filter(
                descendant=entity, depth__gte=1, ancestor__kind__category=category
            )
            .select_related("ancestor__kind")
            .order_by("depth")[:1]
        )
    return next(
        (link.ancestor for link in links if link.ancestor.kind.category == category),
        None,
    )


def _outermost(entity: models.Entity) -> models.Entity | None:
    """The outermost thing ``entity`` is part of."""
    links = getattr(entity, _SAMPLED_IN_ATTR, None)
    if links is None:
        links = models.EntityAncestry.objects.filter(
            descendant=entity, depth__gte=1
        ).order_by("depth")
        links = list(links.select_related("ancestor"))
    return links[-1].ancestor if links else None


@kante.django_type(
    models.Entity,
    filters=filters.EntityFilter,
    pagination=True,
    ordering=order.EntityOrder,
    description="One thing in the world: an animal, a slice, a cell, a reagent lot. Data mentions it; protocol events happen to it",
)
class Entity(OrgScoped):
    id: auto

    @kante.django_field(
        only=["name"],
        description="Its name; its code (S-07) for a user blind to a project it is in",
    )
    def name(self, info: Info) -> str:
        entity = cast(models.Entity, self)
        code = blinding.view_of(info).codes.get(entity.pk)
        return code if code is not None else entity.name

    @kante.django_field(only=["reference"], description="Withheld while blind")
    def reference(self, info: Info) -> str | None:
        entity = cast(models.Entity, self)
        coded = entity.pk in blinding.view_of(info).codes
        return None if coded else entity.reference

    @kante.django_field(
        description="Who it is: an IDENTIFIABLE entity's, where the server stores identities, for a custodian (logged); null otherwise"
    )
    def identity(self, info: Info) -> Identity | None:
        entity = cast(models.Entity, self)
        found = identities.reveal(info, entity)
        return identity_of(found) if found is not None else None

    @kante.django_field(
        description="Whether you see it by code: you are blind to a project it is in"
    )
    def blinded(self, info: Info) -> bool:
        return cast(models.Entity, self).pk in blinding.view_of(info).codes

    @kante.django_field(
        only=["attributes"],
        description="Its values of what its kind declares; those you are blind to left out",
    )
    def attributes(self, info: Info) -> JSON:
        entity = cast(models.Entity, self)
        return cast(JSON, blinding.visible(info, entity.pk, entity.attributes))

    @kante.django_field(
        only=["attributes", "kind_id"],
        description="When it expires: its own day (the column its kind marks), else its kind's; null when its kind does not expire or you are blind to it",
    )
    def expires_on(self, info: Info) -> datetime.date | None:
        entity = cast(models.Entity, self)
        columns, days = _expiries(info)
        kind = entity.kind_id  # pyright: ignore[reportAttributeAccessIssue]
        own = blinding.visible(info, entity.pk, entity.attributes or {}).get(
            columns.get(kind, "")
        )
        if own:
            return datetime.date.fromisoformat(own)
        hidden = blinding.view_of(info).attributes.get(entity.pk) or ()
        return None if columns.get(kind) in hidden else days.get(kind)

    @kante.django_field(
        annotate={
            "_last_measured": lambda info: measuring.last_measured_expression(info)
        },
        description="When it, or a part of it, was last measured (the measurement's start); null when never",
    )
    def last_measured(self, info: Info) -> datetime.datetime | None:
        entity = cast(models.Entity, self)
        if hasattr(entity, "_last_measured"):
            return entity._last_measured  # pyright: ignore[reportAttributeAccessIssue]
        return (
            models.Entity.objects.filter(pk=entity.pk)
            .annotate(last=measuring.last_measured_expression(info))
            .values_list("last", flat=True)
            .first()
        )

    @kante.django_field(
        annotate={"_last_used": lambda info: measuring.last_used_expression(info)},
        description="When it last took part in an event (the event's start); null when never",
    )
    def last_used(self, info: Info) -> datetime.datetime | None:
        entity = cast(models.Entity, self)
        if hasattr(entity, "_last_used"):
            return entity._last_used  # pyright: ignore[reportAttributeAccessIssue]
        return (
            models.Entity.objects.filter(pk=entity.pk)
            .annotate(last=measuring.last_used_expression(info))
            .values_list("last", flat=True)
            .first()
        )

    @kante.django_field(
        description="The attributes you are blind to: kept from you by a project it is in"
    )
    def withheld_attributes(self, info: Info) -> list[str]:
        entity = cast(models.Entity, self)
        return sorted(blinding.view_of(info).attributes.get(entity.pk, ()))

    @kante.django_field(
        description="Each change of its attributes, oldest first: who set what, when"
    )
    def attribute_history(self, info: Info) -> list["AttributeChange"]:
        entity = cast(models.Entity, self)
        rows = entity.provenance_entries.select_related("history_user").order_by(  # pyright: ignore[reportAttributeAccessIssue]
            "history_date", "history_id"
        )
        out, last = [], {}
        for row in rows:
            values = blinding.visible(info, entity.pk, row.attributes or {})
            if values != last:
                out.append(
                    AttributeChange(
                        date=row.history_date,
                        user=row.history_user,
                        attributes=cast(JSON, values),
                    )
                )
                last = values
        return out

    created_at: datetime.datetime
    kind: EntityKind
    part_of: "Entity | None" = kante.django_field(
        description="The one thing this is part of"
    )
    parts: list["Entity"] = kante.django_field(
        description="The things directly part of this one"
    )
    frame: core_types.CoordinateSystem | None = kante.django_field(
        description="A specimen's main frame: what its other frames align to"
    )
    frames: list["SpecimenFrame"] = kante.django_field(
        description="A specimen's frames, one per time it was measured; a structure's or reagent's: none"
    )
    creator: User | None
    creator_client: Client | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    projects: list["Project"] = kante.django_field(
        description="The projects it was added to (not those it is in through what it is part of)"
    )

    @kante.django_field(
        prefetch_related=[_CURRENT_PLACEMENT_PREFETCH],
        description="Where it is now; null when it is not stored anywhere",
    )
    def placement(self, info: Info) -> "Placement | None":
        entity = cast(models.Entity, self)
        found = getattr(entity, _CURRENT_PLACEMENT_ATTR, None)
        if found is not None:
            return cast("Placement | None", found[0] if found else None)
        return cast("Placement | None", storage.current_placement(entity))

    @kante.django_field(
        prefetch_related=[_SAMPLED_IN_PREFETCH],
        description="The nearest thing it is part of that is a SPECIMEN: the slice a cell lies in; null when none",
    )
    def sample(self, info: Info) -> "Entity | None":
        return cast(
            "Entity | None",
            _nearest_in(
                cast(models.Entity, self), enums.KindCategoryChoices.SPECIMEN.value
            ),
        )

    @kante.django_field(
        prefetch_related=[_SAMPLED_IN_PREFETCH],
        description="The outermost thing it is part of: the animal a slice was cut from; null when none",
    )
    def subject(self, info: Info) -> "Entity | None":
        return cast("Entity | None", _outermost(cast(models.Entity, self)))

    @kante.django_field(
        description="Where it has been: its placements, newest first, the current one included"
    )
    def placements(self, info: Info) -> list["Placement"]:
        rows = models.Placement.objects.filter(entity=cast(models.Entity, self))
        return cast(
            list["Placement"],
            list(rows.select_related("storage").order_by("-placed_at", "-pk")),
        )

    @kante.django_field(
        description="Its relations, either end: those from it read by their label, those to it by their inverse. Archived ones are left out"
    )
    def relations(self, info: Info) -> list["Relation"]:
        entity = cast(models.Entity, self)
        rows = relations.shown_relations(
            models.Relation.objects.filter(Q(source=entity) | Q(target=entity))
        ).select_related("type", "source", "target")
        return cast(list["Relation"], list(rows.order_by("type__label", "created_at")))

    @kante.django_field(
        description="The data mentioning it: MEASURES (about it) and MARKS (where it is)"
    )
    def mentions(
        self,
        info: Info,
        verb: enums.InstanceVerb | None = None,
        feature: str | None = None,
    ) -> list["InstanceMention"]:
        mentions = self.mentions.all()
        if verb:
            mentions = mentions.filter(verb=verb.value)
        if feature is not None:
            mentions = mentions.filter(feature=feature)
        return list(mentions)

    @kante.django_field(
        description="Each feature its kind declares, `general` first, with the places that are it (MARKS) and the data about it (MEASURES)"
    )
    def features(self, info: Info) -> list["EntityFeature"]:
        entity = cast(models.Entity, self)
        by_feature: dict[str, list[models.InstanceMention]] = {}
        mentions = models.InstanceMention.objects.filter(entity=entity)
        for mention in mentions.order_by("created_at"):
            by_feature.setdefault(mention.feature, []).append(mention)
        return [
            EntityFeature(
                feature=feature,
                marks=[
                    cast("InstanceMention", m)
                    for m in by_feature.get(feature.key, [])
                    if m.verb == enums.InstanceVerbChoices.MARKS.value
                ],
                measures=[
                    cast("InstanceMention", m)
                    for m in by_feature.get(feature.key, [])
                    if m.verb == enums.InstanceVerbChoices.MEASURES.value
                ],
            )
            for feature in kind_features(entity.kind)
        ]

    @kante.django_field(
        description="The entities it was made from, one event's hop: a slice's brain, a pup's parents, a slide's sections and medium"
    )
    def made_from(self, info: Info) -> list["Entity"]:
        return cast(
            "list[Entity]",
            logic.made_links(
                cast(models.Entity, self), blinding.view_of(info), up=True
            ),
        )

    @kante.django_field(
        description="The entities made from it, one event's hop: a brain's slices, a pair's pups, a slide its sections are on"
    )
    def made_into(self, info: Info) -> list["Entity"]:
        return cast(
            "list[Entity]",
            logic.made_links(
                cast(models.Entity, self), blinding.view_of(info), up=False
            ),
        )

    @kante.django_field(
        description="(a QUANTIFIED kind) how much is probably left: its last stock check, else its starting amount, less the uses recorded since; null, it is not counted"
    )
    def stock(self, info: Info) -> "Stock | None":
        found = stock.stock_of(cast(models.Entity, self))
        return None if found is None else Stock.of(found)

    @kante.django_field(description="Its stock checks, newest first")
    def stock_checks(self, info: Info) -> list["StockCheck"]:
        rows = cast(models.Entity, self).stock_checks.order_by("-at", "-pk")  # pyright: ignore[reportAttributeAccessIssue]
        return cast("list[StockCheck]", list(rows))

    @kante.django_field(
        description="What is planned for it, still to do, soonest first: the next thing to happen to it"
    )
    def planned(self, info: Info) -> list["PlannedEvent"]:
        rows = PlannedEvent.visible(info).filter(
            participants__entity=cast(models.Entity, self),
            status=planning.PLANNED,
        )
        return cast("list[PlannedEvent]", list(rows.distinct().order_by("start")))

    @kante.django_field(
        description="Its participations in procedures and occurrences, in time order; `inherited` adds those of what it is part of"
    )
    def history(self, info: Info, inherited: bool = True) -> list["Participant"]:
        entity = cast(models.Entity, self)
        view = blinding.view_of(info)
        return cast(
            "list[Participant]",
            [
                p
                for p in logic.history(entity, inherited=inherited)
                if view.shows(p.event_id, p.role)  # pyright: ignore[reportAttributeAccessIssue]
            ],
        )

    @kante.django_field(
        description="Its measurements in time order, current records only; `inherited` adds those of what it is part of, `parts` those of what it is made of"
    )
    def measurements(
        self, info: Info, inherited: bool = True, parts: bool = False
    ) -> list["Event"]:
        entity = cast(models.Entity, self)
        ids = {entity.pk}
        if inherited:
            ids |= logic.ancestor_ids([entity.pk])
        if parts:
            ids |= logic.descendant_ids([entity.pk])
        heads = models.Event.objects.filter(
            pk__in=logic.measurement_ids_of(ids)
        ).order_by("start", "pk")
        return cast("list[Event]", list(heads))

    @kante.django_field(
        description="Scalars about it: measuring it, or computed one hop from data that measures or marks it"
    )
    def scalars(
        self, info: Info, key: str | None = None
    ) -> list[core_types.ScalarDataset]:
        from core import models as core_models

        entity = cast(models.Entity, self)
        scalars = core_models.ScalarDataset.objects.filter(
            pk__in=logic.scalar_ids_about([entity.pk], entity.organization.pk),
            organization=entity.organization,
        )
        return cast(
            list[core_types.ScalarDataset],
            list(scalars.filter(key=key) if key else scalars),
        )

    @kante.django_field(
        description="What was measured from the data pointing at it (MEASURED derivation edges), and from what was made from that data. Walked on every read, nothing stored; the first 100 pieces of data count"
    )
    def measured(self, info: Info) -> list[MeasuredNode]:
        from core.logic import measured as measured_logic

        ids = [cast(models.Entity, self).pk]
        found = measured_logic.measured_from(
            logic.mentioned_data(ids), organization=info.context.request.organization
        )
        # One row per value: listed under the nearest of the data, already first.
        seen: set[tuple[str, int]] = set()
        return [
            MeasuredNode.of(entry)
            for entry in found
            if (key := (entry.node.kind, entry.node.pk)) not in seen
            and not seen.add(key)
        ]


@strawberry.type(description="An entity's attributes as one save left them")
class AttributeChange:
    date: datetime.datetime
    user: User | None
    attributes: JSON


@kante.django_type(
    models.InstanceMention,
    filters=filters.InstanceMentionFilter,
    pagination=True,
    description="Data pointing at one thing: MEASURES (an anchor or a scalar is about it) or MARKS (a shape or an instance-mask label shows where it is)",
)
class InstanceMention(OrgScoped):
    id: auto
    verb: enums.InstanceVerb
    entity: Entity
    anchor: core_types.CoordinateAnchor | None
    annotation: core_types.Annotation | None
    segmentation: core_types.CoordinateAnchor | None = kante.django_field(
        description="The anchor carrying the mask; `label` is the value"
    )
    label: int | None
    scalar: core_types.ScalarDataset | None
    feature: str = kante.django_field(
        description="Which feature of the entity: `general` (the whole thing), `soma`, `ais.start`"
    )
    created_at: datetime.datetime

    @kante.django_field(
        description="The measurement that acquired the data: (MEASURES) its own; (MARKS) that of the data under the shape or mask label (the images a shape OVERLAPS), the latest when several. Null when never recorded"
    )
    async def measurement(self, info: Info) -> "Event | None":
        mention = cast(models.InstanceMention, self)
        if mention.verb == enums.InstanceVerbChoices.MARKS.value:
            under = await _under(info, mention)
            return cast("Event | None", under.measurement)
        if mention.event_id is None or models.InstanceMention.event.is_cached(mention):  # pyright: ignore[reportAttributeAccessIssue]
            return cast("Event | None", mention.event)
        return cast("Event | None", await sync_to_async(lambda: mention.event)())

    @kante.django_field(
        description="When the data was taken: (MEASURES) its measurement, else when its recording says the anchor was read; (MARKS) the same for the data under it, the latest when several"
    )
    async def acquired_at(self, info: Info) -> datetime.datetime | None:
        mention = cast(models.InstanceMention, self)
        if mention.verb == enums.InstanceVerbChoices.MARKS.value:
            return (await _under(info, mention)).acquired_at
        return await sync_to_async(logic.acquired_at)(mention)

    @kante.django_field(
        description="(MARKS) The images under it: those a shape OVERLAPS, a mask label's own dataset. Empty for MEASURES"
    )
    async def over(self, info: Info) -> list[core_types.ArrayDataset]:
        mention = cast(models.InstanceMention, self)
        if mention.verb != enums.InstanceVerbChoices.MARKS.value:
            return []
        under = await _under(info, mention)
        return cast(list[core_types.ArrayDataset], under.datasets)


async def _under(info: Info, mention: models.InstanceMention) -> "subjects.Under":
    """What a MARKS lies on, batched over every mark the request resolves."""
    from entity import subjects

    return await subjects.under_mark_loader(info).load(mention.pk)


@kante.django_type(
    models.ClassMention,
    filters=filters.ClassMentionFilter,
    pagination=True,
    description="Data pointing at a kind: LABELS (a channel shows it) or CLASSIFIES (a shape or a semantic-mask label is one of it)",
)
class ClassMention(OrgScoped):
    id: auto
    verb: enums.ClassVerb
    kind: EntityKind
    anchor: core_types.CoordinateAnchor | None
    annotation: core_types.Annotation | None
    segmentation: core_types.CoordinateAnchor | None
    label: int | None
    feature: str = kante.django_field(
        description="Which feature of the kind: `general` (one of it), `soma` (a soma of one)"
    )
    created_at: datetime.datetime


@strawberry.type(
    description="One feature of an entity: the places that are it, and the data about it"
)
class EntityFeature:
    feature: KindFeature
    marks: list[InstanceMention] = strawberry.field(
        description="The shapes and mask labels that are it"
    )
    measures: list[InstanceMention] = strawberry.field(
        description="The data said to be about it"
    )


@strawberry.type(description="A role a protocol's events fill")
class ProtocolRole:
    key: str
    direction: enums.RoleDirection
    kinds: list["EntityKind"] = strawberry.field(
        description="The kinds it admits; with `categories` empty, any"
    )
    categories: list[enums.KindCategory]
    tags: list[str] = strawberry.field(
        description="Kind tags it admits besides `kinds`: `antibody` takes an entity of any kind tagged so"
    )
    min: int
    max: int | None
    parameters: list[Parameter] = strawberry.field(
        description="What each of its participants carries (a volume)"
    )
    implicit: bool = strawberry.field(
        default=False,
        description="Every protocol has it without declaring it: `applied`, what was applied, of any kind",
    )
    made_from: list[str] = strawberry.field(
        default_factory=list,
        description="(OUT, THROUGH) the roles it is made from, by key",
    )
    allow_unknown: bool = strawberry.field(
        default=False,
        description="Whether a participant may be only a kind, no one knowing which it was",
    )


def _roles(specs: list[dict]) -> list[ProtocolRole]:
    """The declared roles, then the implicit `applied` unless one is declared."""
    roles = logic.roles_of(specs).values()
    known = logic.kinds_by_id(k for r in roles for k in r.get("kinds") or [])
    return [
        ProtocolRole(
            key=r["key"],
            direction=enums.RoleDirection(r["direction"]),
            kinds=cast(
                "list[EntityKind]",
                [known[k] for k in r.get("kinds") or [] if k in known],
            ),
            categories=[enums.KindCategory(c) for c in r.get("categories") or []],
            tags=list(r.get("tags") or []),
            min=r.get("min") or 0,
            max=r.get("max"),
            parameters=_parameters(r.get("parameters") or []),
            implicit=r is logic.IMPLICIT_ROLE,
            made_from=list(r.get("made_from") or []),
            allow_unknown=bool(r.get("allow_unknown")),
        )
        for r in roles
    ]


def _minutes(duration: datetime.timedelta | None) -> float | None:
    return None if duration is None else duration.total_seconds() / 60


def _setup_need(need: dict | None) -> "SetupNeed | None":
    if need is None:
        return None
    return SetupNeed(
        categories=need.get("categories") or [], setup_ids=need.get("setups") or []
    )


@strawberry.type(
    description="A thing (a rekuest agent of kind THING) a plan of a protocol binds, and its design, shown when binding"
)
class ThingSlot:
    key: str
    label: str | None = None
    description: str | None = None
    model: str | None = strawberry.field(
        default=None, description="How it looks: a 3D model's 'sha256:' ref"
    )
    print: str | None = strawberry.field(
        default=None, description="What to print it from"
    )
    vendor: str | None = None
    part: str | None = None


@strawberry.type(
    description="The setup a protocol runs on: any one of `setups`, or a setup of one of `categories`; both empty, any setup"
)
class SetupNeed:
    categories: list[str] = strawberry.field(description="Setup categories it runs on")
    setup_ids: strawberry.Private[list[str]]

    @strawberry.field(description="The setups it names")
    async def setups(self, info: Info) -> list[core_types.Setup]:
        def named() -> list[core_types.Setup]:
            rows = for_org(core_models.Setup, info).filter(pk__in=self.setup_ids)
            return cast("list[core_types.Setup]", list(rows))

        return await sync_to_async(named)()


@strawberry.type(
    description="A protocol as it read after one save: what an event that pinned it followed"
)
class ProtocolVersion:
    id: strawberry.ID = strawberry.field(description="The history row's id")
    number: int = strawberry.field(
        description="1 for the protocol as made, then one up per save"
    )
    date: datetime.datetime
    change: str | None = strawberry.field(description="What the editor said changed")
    user: User | None
    client: Client | None
    task: Task | None
    name: str
    description: str | None
    document: KursivLike | None
    action: str | None
    roles: list[ProtocolRole]
    parameters: list[Parameter]
    setup_need: SetupNeed | None = strawberry.field(description="The setup it ran on")
    duration_minutes: float | None = strawberry.field(description="How long it took")
    protocol_id: strawberry.Private[int]

    @strawberry.field(
        description="The pictures its document shows (`media` of its `img` nodes), in order"
    )
    async def media(self, info: Info) -> list[MediaStore]:
        ids = kursiv_document.media(self.document)
        if not ids:
            return []
        # Through the protocol's links, not the stores' own scope: whoever reads the protocol sees its pictures.
        links = models.ProtocolMedia.objects.filter(
            protocol_id=self.protocol_id, store_id__in=ids
        ).select_related("store")
        found = {str(link.store_id): link.store async for link in links}
        return [cast(MediaStore, found[i]) for i in ids if i in found]

    @classmethod
    def of(cls, row: object, number: int) -> "ProtocolVersion":
        r: object = row
        return cls(
            id=strawberry.ID(str(r.history_id)),  # type: ignore[attr-defined]
            protocol_id=r.id,  # type: ignore[attr-defined]
            number=number,
            date=r.history_date,  # type: ignore[attr-defined]
            change=r.history_change_reason,  # type: ignore[attr-defined]
            user=r.history_user,  # type: ignore[attr-defined]
            client=r.client,  # type: ignore[attr-defined]
            task=r.task,  # type: ignore[attr-defined]
            name=r.name,  # type: ignore[attr-defined]
            description=r.description,  # type: ignore[attr-defined]
            document=r.document,  # type: ignore[attr-defined]
            action=r.action,  # type: ignore[attr-defined]
            roles=_roles(r.roles),  # type: ignore[attr-defined]
            parameters=_parameters(r.parameters),  # type: ignore[attr-defined]
            setup_need=_setup_need(r.setup_need),  # type: ignore[attr-defined]
            duration_minutes=_minutes(r.duration),  # type: ignore[attr-defined]
        )


def _pinned(
    row: object | None, protocol: models.Protocol | None
) -> ProtocolVersion | None:
    """The version an event pinned (the current one for records made before pins)."""
    if protocol is None:
        return None
    if row is None:
        row = logic.current_version(protocol)
    return ProtocolVersion.of(row, logic.version_number(row))


@kante.django_type(
    models.Protocol,
    filters=filters.ProtocolFilter,
    pagination=True,
    ordering=order.ProtocolOrder,
    description="A procedure: the roles its events fill, the parameters they carry, its written steps. Edited in place: every save is a version, and each event pins the version it followed",
)
class Protocol(OrgScoped):
    id: auto
    name: str
    description: str | None

    @kante.django_field(
        description="What it is drawn as, as a kind is; null: drawn by its name",
        only=["symbol", "symbol_tree", "symbol_hash"],
    )
    def symbol(self, root: models.Protocol, info: Info) -> KindSymbol | None:
        if not root.symbol:
            return None
        return KindSymbol(
            source=root.symbol,
            hash=cast(str, root.symbol_hash),
            component_tree=root.symbol_tree,
        )

    document: KursivLike | None = kante.django_field(
        description="The written procedure: a rich-text document (Plate nodes); `description` holds its text"
    )
    action: str | None
    created_at: datetime.datetime
    creator: User | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(description="The roles its events fill")
    def roles(self, info: Info) -> list[ProtocolRole]:
        return _roles(self.roles)

    @kante.django_field(description="The parameters each event carries")
    def parameters(self, info: Info) -> list[Parameter]:
        return _parameters(self.parameters)

    @kante.django_field(
        description="The setup it runs on: a plan of it books one of these. Null: it needs none"
    )
    def setup_need(self, info: Info) -> SetupNeed | None:
        return _setup_need(cast(models.Protocol, self).setup_need)

    @kante.django_field(
        description="The things (rekuest agents of kind THING) a plan of it binds, each with its design"
    )
    def thing_slots(self, info: Info) -> list[ThingSlot]:
        keys = ThingSlot.__annotations__
        return [
            ThingSlot(**{k: v for k, v in slot.items() if k in keys})
            for slot in cast(models.Protocol, self).thing_slots or []
        ]

    @kante.django_field(description="How long it takes: what a plan of it books")
    def duration_minutes(self, info: Info) -> float | None:
        return _minutes(cast(models.Protocol, self).duration)

    @kante.django_field(
        description="The setups it can be planned on: those its setup need admits. Empty when it needs none"
    )
    def suitable_setups(self, info: Info) -> list[core_types.Setup]:
        rows = logic.suitable_setups(info, cast(models.Protocol, self).setup_need)
        return cast("list[core_types.Setup]", list(rows))

    @kante.django_field(
        description="Every picture any of its versions showed: kept while the protocol is"
    )
    def media(self, info: Info) -> list[MediaStore]:
        links = cast(models.Protocol, self).media_links.select_related("store")  # pyright: ignore[reportAttributeAccessIssue]
        return [
            cast(MediaStore, link.store) for link in links.order_by("created_at", "id")
        ]

    events: list["Event"] = kante.django_field(
        description="Its events (procedures and measurements), every version followed"
    )

    @kante.django_field(
        description="Every version, newest first: who changed what, when"
    )
    def versions(self, info: Info) -> list[ProtocolVersion]:
        rows = list(
            cast(models.Protocol, self)
            .provenance_entries.select_related("history_user", "client", "task")  # pyright: ignore[reportAttributeAccessIssue]
            .order_by("history_date", "history_id")
        )
        return [ProtocolVersion.of(row, n) for n, row in enumerate(rows, 1)][::-1]

    @kante.django_field(
        description="Its current version: what an event recorded now follows"
    )
    def version(self, info: Info) -> ProtocolVersion:
        row = logic.current_version(cast(models.Protocol, self))
        return ProtocolVersion.of(row, logic.version_number(row))


@strawberry.type(
    description="An event or a measurement as it read after one save: who saved what, when"
)
class EventVersion:
    date: datetime.datetime
    change: enums.ChangeKind
    user: User | None
    client: Client | None
    task: Task | None
    revision: int
    start: datetime.datetime | None
    end: datetime.datetime | None
    note: str | None
    parameters: JSON

    @classmethod
    def of(cls, row: Any, parameters: object) -> "EventVersion":  # noqa: ANN401 -- a history row: simple_history builds its model at runtime
        return cls(
            date=row.history_date,
            change=enums.HISTORY_TYPES[row.history_type],
            user=row.history_user,
            client=row.client,
            task=row.task,
            revision=row.revision,
            start=row.start,
            end=row.end,
            note=row.note,
            parameters=cast(JSON, parameters),
        )


@strawberry.type(
    description="One participant added to an event, changed, or taken off it"
)
class ParticipantChange:
    date: datetime.datetime
    change: enums.ChangeKind
    user: User | None
    client: Client | None
    task: Task | None
    role: str
    entity: "Entity | None" = strawberry.field(
        description="Null once the entity is deleted, and where no one knew which it was"
    )
    kind: "EntityKind | None" = strawberry.field(
        description="What an unknown one was; null with an entity"
    )
    parameters: JSON


def _versions(
    record: models.Event,
    info: Info,
    withheld: bool = False,
) -> list[EventVersion]:
    rows = record.provenance_entries.select_related(  # pyright: ignore[reportAttributeAccessIssue]
        "history_user", "client", "task"
    ).order_by("history_date", "history_id")
    return [EventVersion.of(row, {} if withheld else row.parameters) for row in rows]


@kante.django_type(
    models.Event,
    filters=filters.EventFilter,
    pagination=True,
    ordering=order.EventOrder,
    description="One thing that happened: a protocol done (PROCEDURE, with its participants), data acquired (MEASUREMENT, its `measured` data), or something no one did (OCCURRENCE: a birth, a death). Edited in place: `versions` and `participantChanges` keep what it was",
)
class Event(OrgScoped):
    id: auto
    category: enums.EventCategory
    name: str | None = kante.django_field(
        description="What it was: Head CT, Death; null, its protocol's name"
    )
    protocol: Protocol | None = kante.django_field(
        description="The recipe it followed: a procedure always has one, an occurrence never"
    )
    setup: core_types.Setup | None = kante.django_field(
        description="The machine it happened on: the vibratome, the confocal"
    )

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info, **kwargs: object) -> QuerySet:
        # Blind users never read the events that sorted the groups.
        scoped = super().get_queryset(queryset, info, **kwargs)
        return scoped.exclude(pk__in=blinding.view_of(info).hidden_events)

    @kante.django_field(
        description="The version of its protocol it followed, pinned when it was recorded",
        select_related=["protocol_version", "protocol"],
    )
    def protocol_version(self, info: Info) -> ProtocolVersion | None:
        event = cast(models.Event, self)
        return _pinned(event.protocol_version, event.protocol)

    start: datetime.datetime | None = kante.django_field(
        description="When it began; null when no one knows"
    )
    end: datetime.datetime | None
    note: str | None
    revision: int = kante.django_field(
        description="One up per edit: send it with an edit, which is refused if it moved"
    )
    created_at: datetime.datetime

    @kante.django_field(
        description="Every version, oldest first: who saved what, when; parameters empty for a user blind to what was used"
    )
    def versions(self, info: Info) -> list[EventVersion]:
        event = cast(models.Event, self)
        return _versions(event, info, event.pk in blinding.view_of(info).withheld)

    @kante.django_field(
        description="Each participant added, changed or taken off, oldest first; withheld roles left out for a user blind to them"
    )
    def participant_changes(self, info: Info) -> list[ParticipantChange]:
        event = cast(models.Event, self)
        view = blinding.view_of(info)
        rows = [
            row
            for row in models.Participant.provenance.filter(event_id=event.pk)  # pyright: ignore[reportAttributeAccessIssue]
            .select_related("history_user", "client", "task")
            .order_by("history_date", "history_id")
            if view.shows(event.pk, row.role)
        ]
        entities = models.Entity.objects.in_bulk(
            {row.entity_id for row in rows if row.entity_id is not None}
        )
        kinds = models.EntityKind.objects.in_bulk(
            {row.kind_id for row in rows if row.kind_id is not None}
        )
        return [
            ParticipantChange(
                date=row.history_date,
                change=enums.HISTORY_TYPES[row.history_type],
                user=row.history_user,
                client=row.client,
                task=row.task,
                role=row.role,
                entity=cast("Entity | None", entities.get(row.entity_id)),
                kind=cast("EntityKind | None", kinds.get(row.kind_id)),
                parameters=cast(JSON, row.parameters),
            )
            for row in rows
        ]

    @kante.django_field(
        description="Who took part, in which role (never in a measurement); IN roles withheld from a user blind to what was used",
        prefetch_related=[
            Prefetch(
                "participants",
                queryset=models.Participant.objects.select_related(
                    "entity__kind", "kind"
                ),
            )
        ],
    )
    def participants(self, info: Info) -> list["Participant"]:
        event = cast(models.Event, self)
        view = blinding.view_of(info)
        return cast(
            "list[Participant]",
            [
                p
                for p in event.participants.all()  # pyright: ignore[reportAttributeAccessIssue]
                if view.shows(event.pk, p.role)
            ],
        )

    @kante.django_field(
        description="(MEASUREMENT) The data it acquired, of what and where: its MEASURES mentions",
        prefetch_related=["measured"],
    )
    def measured(self, info: Info) -> list[InstanceMention]:
        mentions = cast(models.Event, self).measured.all()  # pyright: ignore[reportAttributeAccessIssue]
        return cast(list[InstanceMention], list(mentions))

    creator: User | None
    created_through: Task | None
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Its parameter values, keyed as the protocol declares them; empty for a user blind to what was used"
    )
    def parameters(self, info: Info) -> JSON:
        event = cast(models.Event, self)
        withheld = event.pk in blinding.view_of(info).withheld
        return cast(JSON, {} if withheld else event.parameters)

    @kante.django_field(
        description="Whether you see it without what was used: you are blind to its protocol in a project"
    )
    def withheld(self, info: Info) -> bool:
        return cast(models.Event, self).pk in blinding.view_of(info).withheld


@strawberry.type(
    description="An estimate, not a count: what a counted entity probably has left"
)
class Stock:
    unit: str = strawberry.field(description="What its kind counts in")
    amount: float | None = strawberry.field(
        description="What it had at `since`: its last check, else its starting amount; null, never said"
    )
    since: datetime.datetime
    since_check: bool = strawberry.field(
        description="Whether `amount` is a stock check's, not its starting amount"
    )
    used: float = strawberry.field(description="What the uses since say they took")
    uses: int = strawberry.field(description="Its uses since, in events")
    uncounted_uses: int = strawberry.field(
        description="Uses that said no amount: the estimate leaves them out"
    )
    leftover: float | None = strawberry.field(
        description="`amount` less `used`; null, no amount to start from"
    )
    probably_empty: bool = strawberry.field(
        description="Whether the leftover is gone: check it, it may be wrong"
    )

    @classmethod
    def of(cls, found: stock.Stock) -> "Stock":
        left = found.leftover
        return cls(
            unit=found.unit,
            amount=found.amount,
            since=found.since,
            since_check=found.since_check,
            used=found.used,
            uses=found.uses,
            uncounted_uses=found.uncounted_uses,
            leftover=left,
            probably_empty=left is not None and left <= 0,
        )


@kante.django_type(
    models.StockCheck,
    description="How much of a counted entity someone found there, and when: later uses draw from it",
)
class StockCheck(OrgScoped):
    id: auto
    entity: Entity
    amount: float = kante.django_field(description="In its kind's unit")
    at: datetime.datetime
    note: str | None
    creator: User | None
    created_at: datetime.datetime


@kante.django_type(
    models.KindContainsProposal,
    description="Someone's word that a kind's things hold another kind: a curator accepts (the kind then contains it) or declines",
)
class KindContainsProposal(OrgScoped):
    id: auto
    kind: EntityKind
    contains: EntityKind
    status: enums.ProposalStatus
    annotation: core_types.Annotation | None = kante.django_field(
        description="The shape it was seen in"
    )
    note: str | None
    proposed_by: User | None
    decided_by: User | None
    created_at: datetime.datetime
    decided_at: datetime.datetime | None


@kante.django_type(
    models.PlannedParticipant,
    description="What a plan will involve: an entity, or a count of a kind still to be made",
)
class PlannedParticipant(OrgScoped):
    id: auto
    role: str
    entity: Entity | None = kante.django_field(description="One that exists")
    kind: EntityKind | None = kante.django_field(
        description="Of what still to be made: 4 slices"
    )
    count: int


@kante.django_type(
    models.PlannedEvent,
    filters=filters.PlannedEventFilter,
    pagination=True,
    ordering=order.PlannedEventOrder,
    description="An event still to happen, on the lab calendar. Recording an event with `plan` does it",
)
class PlannedEvent(OrgScoped):
    id: auto
    category: enums.EventCategory
    status: enums.PlanStatus
    name: str | None
    protocol: Protocol | None
    start: datetime.datetime
    end: datetime.datetime | None
    parameters: JSON = kante.django_field(
        description="Values its event will start from"
    )
    setup: core_types.Setup | None = kante.django_field(
        description="The machine it is booked on"
    )
    assignee: User | None = kante.django_field(description="Who will do it")
    project: "Project | None"
    note: str | None
    reason: str | None = kante.django_field(
        description="Why it was skipped or cancelled"
    )
    event: Event | None = kante.django_field(description="The event that did it")
    after_event: Event | None = kante.django_field(
        description="The event it follows: it starts `offsetDays` after"
    )
    series: strawberry.ID | None = kante.django_field(
        description="Shared by the plans of one repeat"
    )
    participants: list[PlannedParticipant]
    created_at: datetime.datetime

    @staticmethod
    def visible(info: Info) -> QuerySet:
        """An org's plans, without those of protocols the user is blind to."""
        hidden = blinding.view_of(info).protocols
        return for_org(models.PlannedEvent, info).exclude(protocol_id__in=hidden)

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info, **kwargs: object) -> QuerySet:
        hidden = blinding.view_of(info).protocols
        scoped = super().get_queryset(queryset, info, **kwargs)
        return scoped.exclude(protocol_id__in=hidden)

    @kante.django_field(
        description="The plan it follows: it starts `offsetDays` after that one (its event, once done); null for a user blind to its protocol"
    )
    def after_plan(self, info: Info) -> "PlannedEvent | None":
        before = cast(models.PlannedEvent, self).after_plan_id  # pyright: ignore[reportAttributeAccessIssue]
        if before is None:
            return None
        return cast(
            "PlannedEvent | None", PlannedEvent.visible(info).filter(pk=before).first()
        )

    @kante.django_field(description="Days after what it follows it starts")
    def offset_days(self, info: Info) -> float | None:
        offset = cast(models.PlannedEvent, self).offset
        return None if offset is None else offset.total_seconds() / 86400

    @kante.django_field(description="Still to do, and its time is past")
    def overdue(self, info: Info) -> bool:
        return planning.overdue(cast(models.PlannedEvent, self), timezone.now())

    @kante.django_field(
        description="Other open plans booked on its setup at an overlapping time (one without an end books its protocol's duration, else an hour): a warning, not a refusal"
    )
    def conflicts(self, info: Info) -> list["PlannedEvent"]:
        rows = planning.conflicts(cast(models.PlannedEvent, self))
        hidden = blinding.view_of(info).protocols
        return cast("list[PlannedEvent]", list(rows.exclude(protocol_id__in=hidden)))

    @kante.django_field(
        description="Its setup's blocks while it is booked (maintenance, another facility's booking): a warning, not a refusal",
        graphql_type=list[core_types.SetupBlock],
    )
    def blocked_by(self, info: Info) -> list[core_models.SetupBlock]:
        return planning.blocked_by(cast(models.PlannedEvent, self))

    @kante.django_field(
        description="Booked on its setup at a time the setup is not open: a warning, not a refusal"
    )
    def outside_hours(self, info: Info) -> bool:
        return availability.outside_hours(cast(models.PlannedEvent, self))

    @kante.django_field(
        description="Still to do, its protocol runs on a setup, and none is booked yet"
    )
    def needs_setup(self, info: Info) -> bool:
        return planning.needs_setup(cast(models.PlannedEvent, self))

    @kante.django_field(description="The open plans that follow it")
    def followers(self, info: Info) -> list["PlannedEvent"]:
        rows = PlannedEvent.visible(info).filter(
            after_plan=cast(models.PlannedEvent, self)
        )
        return cast("list[PlannedEvent]", list(rows))


@strawberry.type(description="A stretch of time")
class TimeWindow:
    start: datetime.datetime
    end: datetime.datetime


@strawberry.enum(
    description="What keeps a setup busy: a PLAN booked on it, an EVENT recorded on it, or a BLOCK"
)
class BusyKind(Enum):
    PLAN = "PLAN"
    EVENT = "EVENT"
    BLOCK = "BLOCK"


@strawberry.type(description="A time a setup is taken, and by what")
class BusyTime:
    start: datetime.datetime
    end: datetime.datetime = strawberry.field(
        description="Its end; one without, its protocol's duration (else an hour) later"
    )
    kind: BusyKind
    plan: PlannedEvent | None = strawberry.field(description="(PLAN) the plan")
    event: Event | None = strawberry.field(description="(EVENT) the event")
    block: core_types.SetupBlock | None = strawberry.field(
        description="(BLOCK) the block"
    )
    hidden: bool = strawberry.field(
        description="A plan or event of a protocol hidden from you: taken, not said by what"
    )


@strawberry.type(
    description="A setup's calendar between two times: when it is open, what takes it, what is left"
)
class SetupSchedule:
    setup: core_types.Setup
    open: list[TimeWindow] = strawberry.field(
        description="When it is open: its weekly hours on its own clock; all of it without hours"
    )
    busy: list[BusyTime] = strawberry.field(description="What takes it, soonest first")
    free: list[TimeWindow] = strawberry.field(
        description="Open and not taken: where a plan fits, each window at least the asked minimum"
    )


def setup_schedule(
    info: Info,
    setup: strawberry.ID,
    start: datetime.datetime,
    end: datetime.datetime,
    minimum_minutes: float | None = None,
) -> SetupSchedule:
    availability.bounded(start, end)
    row = get_for_org(core_models.Setup, info, pk=setup)
    hidden = blinding.view_of(info).protocols
    windows = availability.open_windows(row, start, end)
    taken = availability.busy(row, start, end)
    minimum = datetime.timedelta(minutes=minimum_minutes) if minimum_minutes else None

    def shown(b: availability.Busy) -> BusyTime:
        made = b.plan or b.event
        secret = made is not None and made.protocol_id in hidden  # pyright: ignore[reportAttributeAccessIssue]
        kind = (
            BusyKind.PLAN if b.plan else BusyKind.EVENT if b.event else BusyKind.BLOCK
        )
        return BusyTime(
            start=b.start,
            end=b.end,
            kind=kind,
            plan=None if secret else cast("PlannedEvent | None", b.plan),
            event=None if secret else cast("Event | None", b.event),
            block=cast("core_types.SetupBlock | None", b.block),
            hidden=secret,
        )

    return SetupSchedule(
        setup=cast(core_types.Setup, row),
        open=[TimeWindow(start=lo, end=hi) for lo, hi in windows],
        busy=[shown(b) for b in taken],
        free=[
            TimeWindow(start=lo, end=hi)
            for lo, hi in availability.free(windows, taken, minimum)
        ],
    )


@strawberry.type(description="Who or what a schedule step involves")
class ScheduleStepParticipant:
    role: str
    subject: bool = strawberry.field(
        description="The entity the schedule is applied to"
    )
    kind: strawberry.ID | None = strawberry.field(
        description="Else a kind still to be made, `count` of it"
    )
    count: int


@strawberry.type(
    description="One step of a schedule: a plan, timed after an earlier step or the anchor"
)
class ScheduleStep:
    key: str
    category: enums.EventCategory
    protocol: strawberry.ID | None
    name: str | None
    after: str | None = strawberry.field(
        description="The step it follows; null, the anchor (the start, or the event the entity was made by)"
    )
    offset_days: float
    setup: strawberry.ID | None
    parameters: JSON
    participants: list[ScheduleStepParticipant]


@kante.django_type(
    models.ScheduleTemplate,
    description="A reusable experiment timeline: `applySchedule` makes it each entity's chain of plans",
)
class ScheduleTemplate(OrgScoped):
    id: auto
    name: str
    description: str | None
    created_at: datetime.datetime

    @kante.django_field(description="Its steps, in order")
    def steps(self, info: Info) -> list[ScheduleStep]:
        return [
            ScheduleStep(
                key=s["key"],
                category=enums.EventCategory(s.get("category") or "PROCEDURE"),
                protocol=s.get("protocol"),
                name=s.get("name"),
                after=s.get("after"),
                offset_days=s.get("offset_days") or 0,
                setup=s.get("setup"),
                parameters=cast(JSON, s.get("parameters") or {}),
                participants=[
                    ScheduleStepParticipant(
                        role=p["role"],
                        subject=bool(p.get("subject")),
                        kind=p.get("kind"),
                        count=p.get("count") or 1,
                    )
                    for p in s.get("participants") or []
                ],
            )
            for s in cast(models.ScheduleTemplate, self).steps
        ]


@kante.django_type(models.Participant, description="An entity in a role of an event")
class Participant(OrgScoped):
    id: auto
    event: Event
    entity: Entity | None = kante.django_field(
        description="Null when no one knows which it was: its `kind` says what"
    )
    role: str

    @kante.django_field(
        description="What it was: its entity's kind, or an unknown one's",
        select_related=["entity__kind", "kind"],
    )
    def kind(self, info: Info) -> EntityKind:
        participant = cast(models.Participant, self)
        known = participant.entity
        return cast(EntityKind, known.kind if known else participant.kind)

    amount: float | None = kante.django_field(
        description="(a QUANTIFIED kind) how much it used, in its kind's unit; null, not counted"
    )

    @kante.django_field(
        description="How it took part: IN, THROUGH or OUT (made by the event)",
        only=["direction"],
    )
    def direction(self, info: Info) -> enums.RoleDirection | None:
        stored = cast(models.Participant, self).direction
        return enums.RoleDirection(stored) if stored else None

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info, **kwargs: object) -> QuerySet:
        view = blinding.view_of(info)
        scoped = super().get_queryset(queryset, info, **kwargs)
        return scoped.exclude(event_id__in=view.hidden_events).exclude(
            blinding.withheld_q(view)
        )

    @kante.django_field(
        description="Its own parameter values (a reagent's volume); empty for a user blind to what was used"
    )
    def parameters(self, info: Info) -> JSON:
        participant = cast(models.Participant, self)
        withheld = participant.event_id in blinding.view_of(info).withheld  # pyright: ignore[reportAttributeAccessIssue]
        return cast(JSON, {} if withheld else participant.parameters)

    @kante.django_field(
        description="(OUT, THROUGH) the participants of its event it was made from: a slice's brain, a pup's parents"
    )
    def made_from(self, info: Info) -> list["Participant"]:
        rows = cast(models.Participant, self).sources.select_related("source")  # pyright: ignore[reportAttributeAccessIssue]
        view = blinding.view_of(info)
        return cast(
            "list[Participant]",
            [r.source for r in rows if view.shows(r.source.event_id, r.source.role)],
        )

    @kante.django_field(
        description="The participants of its event made from it: a brain's slices, the parents' pups"
    )
    def made_into(self, info: Info) -> list["Participant"]:
        rows = cast(models.Participant, self).made.select_related("participant")  # pyright: ignore[reportAttributeAccessIssue]
        view = blinding.view_of(info)
        return cast(
            "list[Participant]",
            [
                r.participant
                for r in rows
                if view.shows(r.participant.event_id, r.participant.role)
            ],
        )


@strawberry.type(
    description="A parameter an event rule needs: this value, on the event or the participant"
)
class RuleCondition:
    parameter: str
    equals: JSON


@strawberry.type(description="An attribute a rule's entities hold: this value")
class AttributeCondition:
    attribute: str
    equals: JSON


@strawberry.type(
    description="Whom a rule picks: who took part in a protocol's events (in a role, with a value, alongside a kind or an entity, in a time window), and who holds `has`"
)
class EventRule:
    protocol: strawberry.ID | None = strawberry.field(
        description="Null: the rule picks by `has` alone"
    )
    role: str | None
    where: list[RuleCondition]
    has: list[AttributeCondition] = strawberry.field(
        description="Attributes its entities hold: genotype = KO"
    )
    with_kind: "EntityKind | None" = strawberry.field(
        description="Another participant of that event is of this kind (a reagent's)"
    )
    with_entity: strawberry.ID | None = strawberry.field(
        description="Another participant of that event is this entity (a lot)"
    )
    after: datetime.datetime | None
    before: datetime.datetime | None

    @classmethod
    def of(cls, rule: dict) -> "EventRule":
        with_ = rule.get("with") or {}
        return cls(
            protocol=strawberry.ID(str(rule["protocol"]))
            if rule.get("protocol")
            else None,
            role=rule.get("role"),
            where=[
                RuleCondition(parameter=c["parameter"], equals=c["equals"])
                for c in rule.get("where") or []
            ],
            has=[
                AttributeCondition(attribute=c["attribute"], equals=c["equals"])
                for c in rule.get("has") or []
            ],
            with_kind=cast(
                "EntityKind | None",
                logic.kinds_by_id([with_["kind"]]).get(str(with_["kind"]))
                if with_.get("kind")
                else None,
            ),
            with_entity=strawberry.ID(str(with_["entity"]))
            if with_.get("entity")
            else None,
            after=design._when(rule.get("after")),
            before=design._when(rule.get("before")),
        )


@strawberry.type(
    description="A slot of a project's layout: which kinds go in, how many, and whom a rule brings in"
)
class ProjectSlot:
    key: str
    label: str | None
    kinds: list["EntityKind"] = strawberry.field(
        description="The kinds that go in; with `categories` empty, any"
    )
    categories: list[enums.KindCategory]
    min: int
    max: int | None
    include: EventRule | None = strawberry.field(
        description="Who joins by rule, without being added"
    )
    members: list["Entity"] = strawberry.field(
        description="Its members: added, then joined by rule"
    )
    included: list[strawberry.ID] = strawberry.field(
        description="Which of them joined by rule"
    )


@strawberry.type(
    description="An experimental group: the subjects a recorded event sorted into it"
)
class ProjectGroup:
    key: str
    label: str | None
    slot: str | None = strawberry.field(
        description="The slot whose members it sorts; the first if unset"
    )
    rule: EventRule
    members: list["Entity"]


@strawberry.type(description="One subject of the groups and the groups it fell in")
class GroupAllocation:
    entity: "Entity"
    groups: list[str]
    status: enums.AllocationStatus


@strawberry.type(
    description="A protocol blinded users are kept from: USED hides its values and what was applied (and `roles`), ALL its events"
)
class BlindTo:
    protocol: Protocol
    hide: enums.BlindHide
    roles: list[str]


@strawberry.type(
    description="Attributes of a kind blinded users are kept from, on the project's members and their parts"
)
class BlindAttributes:
    kind: EntityKind
    attributes: list[str]


@strawberry.type(
    description="A measure's plausible range: a value outside it is warned of"
)
class ReadoutRange:
    min: float | None
    max: float | None


@strawberry.type(description="One scalar variant a SCALAR column accepts")
class ReadoutScalarVariant:
    key: str
    origin: core_enums.Origin | None
    creator: strawberry.ID | None
    app: str | None


@strawberry.type(
    description="One measure of a readout (or a kind's default): what it reads, on which feature, and how it makes one value"
)
class ReadoutMeasure:
    key: str
    label: str | None
    description: str | None
    feature: str
    source: enums.ReadoutSource
    source_key: str | None = strawberry.field(
        description="The scalars' key (`ais_suite/ais_length`) or the attribute's"
    )
    accepts: list[ReadoutScalarVariant] = strawberry.field(
        description="(SCALAR) The variants it reads: `sourceKey` alone unless it accepts several"
    )
    protocol: strawberry.ID | None = strawberry.field(
        description="Only data recorded by a measurement following it"
    )
    unit: str | None
    aggregate: enums.ReadoutAggregate
    range: ReadoutRange | None
    within: enums.ReadoutWithin = strawberry.field(
        description="SELF: the row's own feature; INSIDE: places inside the data the row is of"
    )
    kind: strawberry.ID | None = strawberry.field(
        description="Within INSIDE: the kind whose feature the places are"
    )
    path: "ReadoutPath | None" = strawberry.field(
        description="(SCALAR, TABLE) Where its value lies, down from the data measuring its feature; none: about the feature itself, or (TABLE) the rows' table, row by row"
    )

    @classmethod
    def of(cls, spec: dict) -> "ReadoutMeasure":
        range_ = spec.get("range")
        return cls(
            key=spec["key"],
            label=spec.get("label"),
            description=spec.get("description"),
            feature=spec.get("feature") or features.GENERAL,
            source=enums.ReadoutSource(spec["source"]["type"]),
            source_key=spec["source"].get("key"),
            accepts=[
                ReadoutScalarVariant(
                    key=v["key"],
                    origin=core_enums.Origin(v["origin"]) if v.get("origin") else None,
                    creator=strawberry.ID(v["creator"]) if v.get("creator") else None,
                    app=v.get("app"),
                )
                for v in (spec["source"].get("accepts") or [])
            ],
            protocol=strawberry.ID(spec["protocol"]) if spec.get("protocol") else None,
            unit=spec.get("unit"),
            aggregate=enums.ReadoutAggregate(spec["aggregate"]),
            range=ReadoutRange(min=range_.get("min"), max=range_.get("max"))
            if range_
            else None,
            within=enums.ReadoutWithin(spec.get("within") or "SELF"),
            kind=strawberry.ID(spec["kind"]) if spec.get("kind") else None,
            path=ReadoutPath.of(spec.get("path")),
        )


@strawberry.type(
    description="One step of a readout's row path: what a node further down must be (the lineage page's steps)"
)
class ReadoutPathStep:
    app: str | None
    action: str | None = strawberry.field(description="An action's hash")
    kinds: list[LineageNodeKind] | None
    direct: bool = strawberry.field(description="The very next hop only")
    origin: core_enums.Origin | None = strawberry.field(
        description="Only COMPUTED or only JUDGED"
    )
    key: str | None = strawberry.field(description="What its app called the output")


@strawberry.type(
    description="A readout's rows as a path: from the data measuring each member's feature, down its lineage, to the table its TABLE columns read"
)
class ReadoutPath:
    feature: str
    protocol: strawberry.ID | None
    steps: list[ReadoutPathStep]
    pick: enums.ReadoutPick

    @classmethod
    def of(cls, spec: dict | None) -> "ReadoutPath | None":
        if spec is None:
            return None
        return cls(
            feature=spec["feature"],
            protocol=strawberry.ID(spec["protocol"]) if spec.get("protocol") else None,
            steps=[
                ReadoutPathStep(
                    app=step["app"],
                    action=step["action"],
                    kinds=[LineageNodeKind(k) for k in step["kinds"]]
                    if step["kinds"]
                    else None,
                    direct=step["direct"],
                    origin=core_enums.Origin(step["origin"])
                    if step.get("origin")
                    else None,
                    key=step.get("key"),
                )
                for step in spec["steps"]
            ],
            pick=enums.ReadoutPick(spec["pick"]),
        )


@strawberry.type(
    description="One version of a project's readout: its rows (a slot's members) and its measures. Values are read, never stored"
)
class ProjectReadout:
    id: strawberry.ID
    version: int
    slot: str | None
    measures: list[ReadoutMeasure]
    path: ReadoutPath | None
    computed_only: bool = strawberry.field(description=COMPUTED_ONLY_DESCRIPTION)
    creator: User | None
    created_at: datetime.datetime

    @classmethod
    def of(cls, row: models.ProjectReadout) -> "ProjectReadout":
        return cls(
            id=strawberry.ID(str(row.pk)),
            version=row.version,
            slot=row.slot,
            measures=[ReadoutMeasure.of(m) for m in row.measures],
            path=ReadoutPath.of(row.path),
            computed_only=row.computed_only,
            creator=cast("User | None", row.creator),
            created_at=row.created_at,
        )


@kante.django_type(
    models.ReadoutExport,
    description="A readout written out as a table: which version, of how many members, into which table",
)
class ReadoutExport:
    id: auto
    rows: int
    created_at: datetime.datetime
    creator: User | None
    table: core_types.TableDataset

    @kante.django_field(description="The version it read")
    def readout(self, info: Info) -> ProjectReadout:
        return ProjectReadout.of(cast(models.ReadoutExport, self).readout)


@strawberry.type(description="One node on the way down a row's path")
class ReadoutTrailNode:
    kind: LineageNodeKind
    id: strawberry.ID
    name: str
    judged: bool = strawberry.field(description="Whether a person judged it")


@strawberry.type(
    description="A table a row's path ends at, and the way to it: the measured data first, the table last"
)
class ReadoutCandidate:
    id: strawberry.ID = strawberry.field(description="The table's id")
    name: str = strawberry.field(
        description="The table's name; to a reader blind to the project, `Table n`"
    )
    app: str | None = strawberry.field(
        description="The app it was made with; none to a blind reader"
    )
    version: str | None = strawberry.field(description="That app's release")
    created_at: datetime.datetime
    table: core_types.TableDataset | None = strawberry.field(
        description="The table itself; none to a reader blind to the project"
    )
    event: "Event | None" = strawberry.field(
        description="The measurement the data was taken in; none to a blind reader"
    )
    trail: list[ReadoutTrailNode] = strawberry.field(
        description="The way down, the measured data first; unnamed to a blind reader"
    )


@strawberry.type(
    description="One TABLE column in a member's plan: result columns `v{index}` (DOUBLE) and `c{index}` (its text)"
)
class ReadoutPlanColumn:
    measure: str = strawberry.field(description="The measure's key")
    column: str = strawberry.field(description="The table's column")
    factor: float = strawberry.field(description="`v * factor` is the value in `unit`")
    unit: str | None


@strawberry.type(
    description="What a client runs for a member's TABLE columns: `sql` over the table's Parquet, its URL the one parameter. One result row per row of the table -- `k` its key, then `v{i}`, `c{i}` -- and each is a row of the readout, the member's own values repeated"
)
class ReadoutRowPlan:
    found: ReadoutCandidate
    store: strawberry.ID = strawberry.field(
        description="The table's Parquet store, for an access grant"
    )
    sql: str
    columns: list[ReadoutPlanColumn]


@strawberry.type(
    description="What a row path's step can usefully ask: the apps and kinds below the page's measured data"
)
class ReadoutPathOptions:
    apps: list[str]
    kinds: list[LineageNodeKind]


@strawberry.type(
    description="What a client runs for one member's TABLE column down its own path: `sql` over the table's Parquet, its URL the one parameter; one result row, `v0` the value (`v0 * factor` in `unit`), `c0` its text, `n` the rows read"
)
class ReadoutCellPlan:
    found: ReadoutCandidate
    store: strawberry.ID
    sql: str
    column: str
    factor: float
    unit: str | None
    aggregate: enums.ReadoutAggregate


@strawberry.type(
    description="A value found where a column's path ends: a scalar key, or a column of a table"
)
class ReadoutValueOption:
    source: enums.ReadoutSource = strawberry.field(description="SCALAR or TABLE")
    key: str = strawberry.field(description="The scalars' key, or the column's name")
    unit: str | None
    members: int = strawberry.field(description="How many members looked at have it")
    low: float | None = strawberry.field(description="(SCALAR) The least found")
    high: float | None = strawberry.field(description="(SCALAR) The most found")
    origin: core_enums.Origin | None = strawberry.field(
        default=None,
        description="(SCALAR) COMPUTED or JUDGED: one option per key, unit and origin",
    )


@strawberry.type(
    description="What a column down a path can read, and where it can go next"
)
class ReadoutValues:
    options: ReadoutPathOptions
    values: list[ReadoutValueOption]
    looked_at: int = strawberry.field(description="How many members were looked at")


def readout_values(
    info: Info,
    project: strawberry.ID,
    path: ReadoutPathInput | None = None,
    inside: ReadoutInsideInput | None = None,
    slot: str | None = None,
    computed_only: bool = False,
) -> ReadoutValues:
    found = get_for_org(models.Project, info, pk=project)
    if (path is None) == (inside is None):
        raise ValueError("Ask what lies down a path, or inside the data: one of them")
    got = (
        readouts.inside_options(
            info, found, slot, str(inside.kind), inside.feature, computed_only
        )
        if inside is not None
        else readouts.value_options(
            info, found, slot, path_of(path) or {}, computed_only
        )
    )
    return ReadoutValues(
        options=ReadoutPathOptions(
            apps=got.options.apps,
            kinds=[LineageNodeKind(k) for k in got.options.kinds],
        ),
        values=[
            ReadoutValueOption(
                source=enums.ReadoutSource(v.source),
                key=v.key,
                unit=v.unit,
                members=v.members,
                low=v.low,
                high=v.high,
                origin=core_enums.Origin(v.origin) if v.origin else None,
            )
            for v in got.values
        ],
        looked_at=got.looked_at,
    )


@strawberry.type(
    description="One measure's value for one row, with what is wrong with it"
)
class ReadoutCell:
    measure: str = strawberry.field(description="The measure's key")
    value: float | None = strawberry.field(description="Its number, in `unit`")
    unit: str | None
    code: str | None = strawberry.field(description="Its code, where it is one")
    count: int = strawberry.field(description="How many values were found")
    warnings: list[str] = strawberry.field(
        description="Why it has no value or one to doubt: several where it takes one, a unit that does not convert, outside the plausible range"
    )
    scalars: list[strawberry.ID] = strawberry.field(
        description="The scalars it was made of"
    )
    plan: "ReadoutCellPlan | None" = strawberry.field(
        default=None,
        description="(A TABLE column down its own path) What the client runs for its value",
    )


@strawberry.type(
    description="One member of a readout and its values; a TABLE cell stays empty until the client runs the row's plan"
)
class ReadoutRow:
    entity: "Entity"
    groups: list[str] = strawberry.field(description="The groups it fell in")
    cells: list[ReadoutCell]
    plan: ReadoutRowPlan | None = strawberry.field(
        description="(A path) What the client runs for the TABLE columns"
    )
    candidates: list[ReadoutCandidate] = strawberry.field(
        description="(A path) Every table its path ends at, oldest first, the planned one included"
    )
    warnings: list[str] = strawberry.field(
        description="(A path) Why it reads no table, or one to doubt"
    )


@strawberry.type(
    description="A project's readout read now: one row per member, one cell per measure. Paged by entity id, as an export reads it"
)
class ReadoutTable:
    readout: ProjectReadout | None = strawberry.field(
        description="The version read; none when the project has no readout yet, or a draft was read"
    )
    measures: list[ReadoutMeasure] = strawberry.field(
        description="The measures read, in column order: the version's, or the draft's as checked"
    )
    path: ReadoutPath | None = strawberry.field(description="The row path read")
    options: ReadoutPathOptions | None = strawberry.field(
        description="(A draft) What its path's steps can ask"
    )
    total: int = strawberry.field(description="How many members it reads in all")
    coded: bool = strawberry.field(
        description="Whether you are blind to the project: its members come coded and in code order, without groups, and columns reading what the blinding hides come withheld; the values stay"
    )
    rows: list[ReadoutRow]


def readout_table(
    info: Info,
    project: strawberry.ID,
    version: int | None = None,
    offset: int = 0,
    limit: int = 200,
    after: Annotated[
        strawberry.ID | None,
        strawberry.argument(
            description="Start after this entity: steady paging while members come and go"
        ),
    ] = None,
    draft: Annotated[
        ReadoutDraftInput | None,
        strawberry.argument(
            description="Read these rules instead of a saved version: checked as setProjectReadout would, stored nowhere"
        ),
    ] = None,
) -> ReadoutTable:
    found = readouts.table(
        info,
        get_for_org(models.Project, info, pk=project),
        version,
        offset,
        limit,
        int(after) if after is not None else None,
        draft=readouts.Draft(
            draft.slot,
            measures_of(draft.measures),
            path_of(draft.path),
            draft.computed_only,
        )
        if draft is not None
        else None,
    )
    entities = models.Entity.objects.in_bulk([row.entity for row in found.rows])
    founds = [
        *(f for row in found.rows for f in row.candidates),
        *(c.plan.found for row in found.rows for c in row.cells if c.plan),
    ]
    tables = core_models.TableDataset.objects.select_related(
        "creator_client__release__app"
    ).in_bulk({f.table for f in founds})
    events = models.Event.objects.in_bulk({f.event for f in founds if f.event})
    by_kind: dict[str, set[int]] = defaultdict(set)
    for f in founds:
        for kind, pk in f.trail:
            by_kind[kind].add(pk)
    names: dict[tuple[str, int], str] = {}
    for kind, pks in by_kind.items():
        for pk, name in (
            lineage_logic.model_of(kind)
            .objects.filter(pk__in=pks)
            .values_list("pk", "name")
        ):
            names[(kind, pk)] = name or ""

    judged = lineage_logic.judged_among(
        (node for f in founds for node in f.trail),
        organization=organization_row(info.context.request.organization),
    )

    coded = found.coded
    numbers: dict[int, int] = {}

    def candidate(f: readouts.Found) -> ReadoutCandidate:
        table = tables[f.table]
        release = getattr(table.creator_client, "release", None)
        app = app_identifier_of(table.creator_client)
        number = numbers.setdefault(f.table, len(numbers) + 1)
        return ReadoutCandidate(
            id=strawberry.ID(str(f.table)),
            name=f"Table {number}" if coded else table.name,
            app=None if coded else app,
            version=None if coded else getattr(release, "version", None),
            created_at=table.created_at,
            table=None if coded else cast(core_types.TableDataset, table),
            event=None
            if coded or f.event not in events
            else cast("Event", events[f.event]),
            trail=[
                ReadoutTrailNode(
                    kind=LineageNodeKind(kind),
                    id=strawberry.ID(str(pk)),
                    name="" if coded else names.get((kind, pk), ""),
                    judged=(kind, pk) in judged,
                )
                for kind, pk in f.trail
            ],
        )

    def plan(p: readouts.RowPlan | None) -> ReadoutRowPlan | None:
        if p is None:
            return None
        return ReadoutRowPlan(
            found=candidate(p.found),
            store=strawberry.ID(str(p.store)),
            sql=p.sql,
            columns=[
                ReadoutPlanColumn(
                    measure=c.measure,
                    column=c.column,
                    factor=c.factor,
                    unit=c.unit,
                )
                for c in p.columns
            ],
        )

    return ReadoutTable(
        measures=[ReadoutMeasure.of(m) for m in found.measures],
        path=ReadoutPath.of(found.path),
        options=ReadoutPathOptions(
            apps=found.options.apps,
            kinds=[LineageNodeKind(k) for k in found.options.kinds],
        )
        if found.options
        else None,
        readout=ProjectReadout.of(found.readout) if found.readout else None,
        total=found.total,
        coded=found.coded,
        rows=[
            ReadoutRow(
                entity=cast("Entity", entities[row.entity]),
                groups=row.groups,
                cells=[
                    ReadoutCell(
                        measure=c.measure,
                        value=c.value,
                        unit=c.unit,
                        code=c.code,
                        count=c.count,
                        warnings=c.warnings,
                        scalars=[strawberry.ID(str(pk)) for pk in c.scalars],
                        plan=ReadoutCellPlan(
                            found=candidate(c.plan.found),
                            store=strawberry.ID(str(c.plan.store)),
                            sql=c.plan.sql,
                            column=c.plan.column,
                            factor=c.plan.factor,
                            unit=c.plan.unit,
                            aggregate=enums.ReadoutAggregate(c.plan.aggregate),
                        )
                        if c.plan
                        else None,
                    )
                    for c in row.cells
                ],
                plan=plan(row.plan),
                candidates=[candidate(f) for f in row.candidates],
                warnings=row.warnings,
            )
            for row in found.rows
        ],
    )


@strawberry.type(
    description="Data about a project's members whose name holds a word of its condition: rename it before a blinded user reads it"
)
class BlindingLeak:
    kind: LineageNodeKind
    id: strawberry.ID
    name: str
    word: str = strawberry.field(description="The word of the condition it holds")
    why: str = strawberry.field(
        description="Where that word comes from: a group's name, what decides it, what a blinded protocol recorded"
    )


def blinding_leaks(info: Info, project: strawberry.ID) -> list[BlindingLeak]:
    found = get_for_org(models.Project, info, pk=project)
    if not blinding.is_owner(info, found):
        raise ValueError("Only the project's owner audits what its names give away")
    return [
        BlindingLeak(
            kind=LineageNodeKind(leak.kind),
            id=strawberry.ID(str(leak.pk)),
            name=leak.name,
            word=leak.word,
            why=leak.why,
        )
        for leak in blinding.leaks(found)
    ]


@strawberry.type(
    description="One user kept blind to a project: since when, until when, by whom"
)
class ProjectBlinding:
    id: strawberry.ID
    sub: strawberry.ID = strawberry.field(description="The blinded user's lok sub")
    blinded_at: datetime.datetime
    blinded_by: User | None
    unblinded_at: datetime.datetime | None
    unblinded_by: User | None


def _slot_type(
    slot: "design.Slot",
    entities: dict[int, models.Entity],
    kinds: dict[str, models.EntityKind],
) -> ProjectSlot:
    spec = slot.spec
    return ProjectSlot(
        key=spec["key"],
        label=spec.get("label"),
        kinds=cast(
            "list[EntityKind]",
            [kinds[k] for k in spec.get("kinds") or [] if k in kinds],
        ),
        categories=[enums.KindCategory(c) for c in spec.get("categories") or []],
        min=spec.get("min") or 0,
        max=spec.get("max"),
        include=EventRule.of(spec["include"]) if spec.get("include") else None,
        members=cast(
            "list[Entity]", [entities[pk] for pk in slot.members if pk in entities]
        ),
        included=[strawberry.ID(str(pk)) for pk in sorted(slot.included)],
    )


@kante.django_type(
    models.Project,
    filters=filters.ProjectFilter,
    pagination=True,
    ordering=order.ProjectOrder,
    description="One piece of work, such as a study: the entities added to it, and everything they are made of",
)
class Project(OrgScoped):
    id: auto
    name: str
    description: str | None
    created_at: datetime.datetime
    creator: User | None
    archive: Archive | None = kante.django_field(
        description="The archiving holding it: who archived it, when and why. Null while it is active"
    )
    entities: list[Entity] = kante.django_field(
        description="Its members, as added; `entities(filters: {project})` lists them with their parts"
    )

    @kante.django_field(description="Whether you pinned it to your home")
    def pinned(self, info: Info) -> bool:
        return (
            cast(models.Project, self)
            .pinned_by.filter(id=info.context.request.user.id)
            .exists()
        )

    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="Its layout: the slots that decide what may be in it, with their members"
    )
    def layout(self, info: Info) -> list[ProjectSlot]:
        project = cast(models.Project, self)
        found = design.slots(project)
        ids = {pk for slot in found for pk in slot.members}
        entities = {e.pk: e for e in models.Entity.objects.filter(pk__in=ids)}
        kinds = logic.kinds_by_id(
            k for slot in found for k in slot.spec.get("kinds") or []
        )
        return [_slot_type(slot, entities, kinds) for slot in found]

    @kante.django_field(
        description="Its experimental groups, decided by recorded events; empty for a user blind to it"
    )
    def groups(self, info: Info) -> list[ProjectGroup]:
        project = cast(models.Project, self)
        if project.pk in blinding.view_of(info).projects:
            return []
        members = design.group_members(project)
        ids = {pk for found in members.values() for pk in found}
        entities = {e.pk: e for e in models.Entity.objects.filter(pk__in=ids)}
        return [
            ProjectGroup(
                key=group["key"],
                label=group.get("label"),
                slot=group.get("slot"),
                rule=EventRule.of(group["rule"]),
                members=cast(
                    "list[Entity]",
                    [
                        entities[pk]
                        for pk in sorted(members[group["key"]])
                        if pk in entities
                    ],
                ),
            )
            for group in project.groups or []
        ]

    @kante.django_field(
        description="Every subject of the groups: ASSIGNED to one, UNASSIGNED, or in CONFLICT between several; empty for a user blind to it"
    )
    def allocation(self, info: Info) -> list[GroupAllocation]:
        project = cast(models.Project, self)
        if project.pk in blinding.view_of(info).projects or not project.groups:
            return []
        found = design.allocation(project)
        entities = {
            e.pk: e
            for e in models.Entity.objects.filter(pk__in=[a.entity for a in found])
        }
        return [
            GroupAllocation(
                entity=cast("Entity", entities[a.entity]),
                groups=a.groups,
                status=enums.AllocationStatus.ASSIGNED
                if len(a.groups) == 1
                else enums.AllocationStatus.UNASSIGNED
                if not a.groups
                else enums.AllocationStatus.CONFLICT,
            )
            for a in found
            if a.entity in entities
        ]

    @kante.django_field(
        description="Whether you are blind to it: you see its members by code, and not its groups"
    )
    def blinded(self, info: Info) -> bool:
        return cast(models.Project, self).pk in blinding.view_of(info).projects

    @kante.django_field(description="What its blinded users are kept from")
    def blind_to(self, info: Info) -> list[BlindTo]:
        specs = cast(models.Project, self).blind_to or []
        protocols = models.Protocol.objects.in_bulk([int(s["protocol"]) for s in specs])
        return [
            BlindTo(
                protocol=cast(Protocol, protocols[int(s["protocol"])]),
                hide=enums.BlindHide(s.get("hide", "USED")),
                roles=s.get("roles") or [],
            )
            for s in specs
            if int(s["protocol"]) in protocols
        ]

    @kante.django_field(description="The attributes its blinded users are kept from")
    def blind_attributes(self, info: Info) -> list[BlindAttributes]:
        specs = cast(models.Project, self).blind_attributes or []
        kinds = logic.kinds_by_id(s["kind"] for s in specs)
        return [
            BlindAttributes(
                kind=cast(EntityKind, kinds[s["kind"]]), attributes=s["attributes"]
            )
            for s in specs
            if s["kind"] in kinds
        ]

    code_names: bool = kante.django_field(
        description="Whether its blinded users see its members by code"
    )

    @kante.django_field(
        description="Whether you own it: only its owner blinds and unblinds"
    )
    def owned(self, info: Info) -> bool:
        return blinding.is_owner(info, cast(models.Project, self))

    @kante.django_field(
        description="Its current readout: the measures its members are read by; `readoutTable` reads them"
    )
    def readout(self, info: Info) -> ProjectReadout | None:
        found = readouts.current(cast(models.Project, self))
        return ProjectReadout.of(found) if found else None

    @kante.django_field(description="Its readout written out as tables, newest first")
    def readout_exports(self, info: Info) -> list[ReadoutExport]:
        project = cast(models.Project, self)
        # An export holds names and groups: none to a reader blind to the project.
        if project.pk in blinding.view_of(info).projects:
            return []
        return cast(
            "list[ReadoutExport]",
            list(
                models.ReadoutExport.objects.filter(
                    readout__project=cast(models.Project, self)
                ).select_related("readout", "table", "creator")
            ),
        )

    @kante.django_field(description="Every version of its readout, newest first")
    def readouts(self, info: Info) -> list[ProjectReadout]:
        return [
            ProjectReadout.of(row)
            for row in models.ProjectReadout.objects.filter(
                project=cast(models.Project, self)
            ).select_related("creator")
        ]

    @kante.django_field(
        description="Who was kept blind to it, and when that was lifted; for its owner, else only your own"
    )
    def blindings(self, info: Info) -> list[ProjectBlinding]:
        project = cast(models.Project, self)
        rows = models.ProjectBlinding.objects.filter(project=project).select_related(
            "blinded_by", "unblinded_by"
        )
        if not blinding.is_owner(info, project):
            rows = rows.filter(sub=getattr(info.context.request.user, "sub", None))
        return [
            ProjectBlinding(
                id=strawberry.ID(str(row.pk)),
                sub=strawberry.ID(row.sub),
                blinded_at=row.blinded_at,
                blinded_by=cast("User | None", row.blinded_by),
                unblinded_at=row.unblinded_at,
                unblinded_by=cast("User | None", row.unblinded_by),
            )
            for row in rows
        ]

    @kante.django_field(
        description="How many entities it covers: its members, and (`inherited`) their parts"
    )
    def entity_count(self, info: Info, inherited: bool = True) -> int:
        return len(logic.project_entity_ids(cast(models.Project, self), inherited))

    @kante.django_field(
        description="Scalars about its entities and their parts: measuring them, or computed one hop from data that does"
    )
    def scalars(
        self, info: Info, key: str | None = None
    ) -> list[core_types.ScalarDataset]:
        from core import models as core_models

        project = cast(models.Project, self)
        org = project.organization.pk
        ids = logic.scalar_ids_about(logic.project_entity_ids(project), org)
        scalars = core_models.ScalarDataset.objects.filter(
            pk__in=ids, organization__pk=org
        )
        return cast(
            list[core_types.ScalarDataset],
            list(scalars.filter(key=key) if key else scalars),
        )

    @kante.django_field(
        description="What was measured from the data pointing at its entities and their parts (MEASURED derivation edges), and from what was made from that data. Walked on every read, nothing stored; the first 100 pieces of data count"
    )
    def measured(self, info: Info) -> list[MeasuredNode]:
        from core.logic import measured as measured_logic

        ids = logic.project_entity_ids(cast(models.Project, self))
        found = measured_logic.measured_from(
            logic.mentioned_data(ids), organization=info.context.request.organization
        )
        # One row per value: listed under the nearest of the data, already first.
        seen: set[tuple[str, int]] = set()
        return [
            MeasuredNode.of(entry)
            for entry in found
            if (key := (entry.node.kind, entry.node.pk)) not in seen
            and not seen.add(key)
        ]


# --- channel labelling (computed, never stored) ---------------------------------------------


@strawberry.type(
    description="A fluorophore or stain a channel detects, and how that is known"
)
class DetectedFluorophore:
    kind: EntityKind
    source: enums.ChannelEvidence
    matched: str | None = strawberry.field(
        default=None,
        description="(NAME) The key or label of the stain a transmitted-light channel's name spells, on whole words",
    )
    on_sample: bool = strawberry.field(
        default=True,
        description="Whether it is on the sample (applied, or borne by it or by what was)",
    )
    reason: str | None = strawberry.field(
        default=None,
        description="(SPECTRUM) How well the channel's light excites it, and how much of its glow is let through",
    )
    state: KindState | None = strawberry.field(
        default=None,
        description="(SPECTRUM) The state of it the channel sees; null, it has none or it is not clear which",
    )


@strawberry.type(description="A kind a channel shows, and how that is known")
class ShownKind:
    kind: EntityKind
    source: enums.ChannelEvidence
    via: EntityKind | None = strawberry.field(
        description="The fluorophore or stain it shows through"
    )
    path: list[EntityKind] = strawberry.field(
        description="From the fluorophore or stain to the kind: it, then each reagent in the chain"
    )
    events: list[Event] = strawberry.field(
        description="The events that put it there, oldest first"
    )
    asserted: bool = strawberry.field(
        description="A stored LABELS says so too (redundant when DERIVED)"
    )


@strawberry.type(description="One channel: what it detects and what it shows")
class ChannelReading:
    index: int | None = strawberry.field(
        description="Its index on the `c` axis; null for a dataset without one"
    )
    anchor: core_types.CoordinateAnchor | None = strawberry.field(
        description="Its anchor, once anything was said about it"
    )
    name: str | None = strawberry.field(description="Its recorded label")
    transmitted: bool = strawberry.field(
        description="Transmitted light (named brightfield, DIC, ..., or a component of the dataset's RGB picture): it detects stains, not fluorophores"
    )
    fluorophores: list[DetectedFluorophore] = strawberry.field(
        description="What it detects: fluorophores; on a transmitted-light channel, stains"
    )
    candidates: list[EntityKind] = strawberry.field(
        description="Undecided: the fluorophores on the sample its light could show, the best first. Settle with a DETECTS mention"
    )
    shows: list[ShownKind]
    conflict: str | None = strawberry.field(
        description="A stored LABELS the records contradict"
    )


@strawberry.type(
    description="A fluorophore or stain on the sample when it was imaged, and how it got there"
)
class SampleDye:
    kind: EntityKind
    events: list[Event] = strawberry.field(
        description="The events that put it on, by itself or in a reagent, oldest first"
    )
    carried_by: list[Entity] = strawberry.field(
        description="What has it without anyone putting it on: the sample, what it is part of, or what that was made from (a mouse whose cells make YFP)"
    )


@strawberry.type(
    description="What each channel of a dataset shows, computed from the records"
)
class ChannelLabelling:
    channels: list[ChannelReading]
    entities: list[Entity] = strawberry.field(description="What the dataset measures")
    acquired_at: datetime.datetime | None = strawberry.field(
        description="When it was acquired; null means unknown, so every event counted"
    )
    dyes: list[SampleDye] = strawberry.field(
        description="Every fluorophore and stain on the sample then, whether a channel shows it or not. Empty: none is on record"
    )


def channel_labelling(info: Info, dataset: strawberry.ID) -> ChannelLabelling:
    """What each channel of a dataset shows: its fluorophore, and where its bonds lead."""
    return cast(ChannelLabelling, labelling.channel_labelling(info, dataset))


# --- public database lookups ----------------------------------------------------------------


@strawberry.type(
    description="An entry found in a public database: what a kind could be named by, and the facts it brings"
)
class KindCandidate:
    source: enums.KindSource
    accession: str
    label: str
    description: str | None
    url: str
    smiles: str | None = strawberry.field(description="PubChem: its structure")
    formula: str | None = strawberry.field(description="PubChem: its molecular formula")
    molecular_weight: float | None = strawberry.field(
        description="PubChem: its molecular weight (g/mol)"
    )
    excitation_peak: kanne_scalars.Length | None = strawberry.field(
        description="FPbase: its excitation peak"
    )
    emission_peak: kanne_scalars.Length | None = strawberry.field(
        description="FPbase: its emission peak"
    )
    organism: str | None = strawberry.field(description="UniProt: the organism")
    host: str | None = strawberry.field(
        description="Antibody Registry: the species it was raised in"
    )
    target: str | None = strawberry.field(description="Antibody Registry: its target")
    conjugate: str | None = strawberry.field(
        description="Antibody Registry: what it is conjugated to"
    )


async def lookup_kinds(
    info: Info, database: enums.KindSource, search: str, limit: int = 8
) -> list[KindCandidate]:
    """Search a public database for entries to name a kind by. Nothing is stored."""
    # Not `source`: the auth extension's resolver takes that name itself.
    found = await lookups.lookup(database, search, limit)
    return [
        KindCandidate(**dataclasses.asdict(c), url=c.url)  # pyright: ignore[reportCallIssue]
        for c in found
    ]


@kante.django_type(
    models.RelationType,
    filters=filters.RelationTypeFilter,
    pagination=True,
    description="A curated way one entity relates to another: `Synapses onto` (read back `Receives synapses from`), `Littermate of` (the same both ways). Kinds take it up as a RELATES behaviour",
)
class RelationType(OrgScoped):
    id: auto
    label: str
    inverse_label: str | None = kante.django_field(
        description="How the target reads it; null, it reads the same both ways"
    )
    description: str | None
    created_at: datetime.datetime
    creator: User | None
    targets: list[EntityKind] = kante.django_field(
        description="The kinds it may point to; none, any"
    )

    @kante.django_field(
        only=["inverse_label"], description="Whether it reads the same both ways"
    )
    def symmetric(self, info: Info) -> bool:
        return cast(models.RelationType, self).inverse_label is None


@kante.django_type(
    models.Relation,
    filters=filters.RelationFilter,
    pagination=True,
    description="One entity related to another by a relation type, at a feature of each if named. Hidden (kept) while its source's kind no longer relates that way",
)
class Relation(OrgScoped):
    id: auto
    type: RelationType
    source: "Entity"
    target: "Entity"
    source_feature: str | None = kante.django_field(
        description="The source's feature it starts at; null, the whole thing"
    )
    target_feature: str | None = kante.django_field(
        description="The target's feature it ends at; null, the whole thing"
    )
    event: Event | None = kante.django_field(
        description="The event that shows it; null, it is asserted"
    )
    created_at: datetime.datetime
    creator: User | None

    @classmethod
    def get_queryset(cls, queryset: QuerySet, info: Info, **kwargs: object) -> QuerySet:
        return relations.shown_relations(super().get_queryset(queryset, info, **kwargs))


@strawberry.type(
    description="Relations a kind's entities keep of a type the kind no longer relates by"
)
class ArchivedRelation:
    type: RelationType
    count: int = strawberry.field(description="How many its entities keep")


# --- storage ---------------------------------------------------------------------------------


@strawberry.type(
    description="A slot of a storage with a layout: zero-based indices, and its `label` written in the storage's labelling (C4)"
)
class Slot:
    row: int
    column: int
    level: int | None = strawberry.field(description="Null in a layout without levels")
    label: str = strawberry.field(description="As the storage writes it: C4, 31, 4,3")


def _slot(row: models.Storage | None, slot: storage.Slot | None) -> Slot | None:
    if row is None or slot is None:
        return None
    label = storage.label_in(row, slot)
    if label is None:
        return None
    return Slot(row=slot[0], column=slot[1], level=slot[2], label=label)


@strawberry.type(description="The slots of a storage: rows × columns (× levels)")
class StorageLayout:
    rows: int
    columns: int
    levels: int | None = strawberry.field(description="For a stack: z; null, one level")
    labelling: enums.SlotLabelling
    capacity: int = strawberry.field(description="rows × columns × levels")


def _layout(row: models.Storage | models.StorageType) -> StorageLayout | None:
    layout = storage.layout_of(row)
    if layout is None:
        return None
    return StorageLayout(
        rows=layout.rows,
        columns=layout.columns,
        levels=layout.levels,
        labelling=enums.SlotLabelling(layout.labelling),
        capacity=layout.capacity,
    )


@kante.django_type(
    models.StorageType,
    filters=filters.StorageTypeFilter,
    pagination=True,
    description="A template for storage (`9×9 cryobox`, `5-shelf rack`): a storage made from it copies its layout and conditions",
)
class StorageType(OrgScoped):
    id: auto
    name: str
    description: str | None
    created_at: datetime.datetime
    creator: User | None

    @kante.django_field(
        only=["rows", "columns", "levels", "labelling"],
        description="Its slots; null for a place without (a shelf, a drawer)",
    )
    def layout(self, info: Info) -> StorageLayout | None:
        return _layout(cast(models.StorageType, self))

    @kante.django_field(
        only=["temperature", "conditions_note"],
        description="How what is in it is kept",
    )
    def conditions(self, info: Info) -> StorageConditions | None:
        row = cast(models.StorageType, self)
        return _conditions(row.temperature, row.conditions_note)


@kante.django_type(
    models.Storage,
    filters=filters.StorageFilter,
    pagination=True,
    ordering=order.StorageOrder,
    description="Where things are kept: a room, a freezer, a rack, a box. A tree; one with a layout has slots (C4). Never an entity: nothing measures it",
)
class Storage(OrgScoped):
    id: auto
    name: str
    description: str | None
    created_at: datetime.datetime
    creator: User | None
    parent: "Storage | None" = kante.django_field(
        description="The storage it is in: a box's rack"
    )
    children: list["Storage"] = kante.django_field(
        description="The storages directly in it"
    )
    type: StorageType | None = kante.django_field(
        description="The template it was made from; its layout and conditions were copied, and are its own since"
    )

    @kante.django_field(
        only=["parent_row", "parent_column", "parent_level", "parent_id"],
        select_related=["parent"],
        description="Where in its parent it sits, when the parent has a layout (rack position 3); null otherwise",
    )
    def parent_slot(self, info: Info) -> Slot | None:
        row = cast(models.Storage, self)
        return _slot(row.parent, storage.parent_slot(row))

    @kante.django_field(
        only=["rows", "columns", "levels", "labelling"],
        description="Its slots; null for a place without (a shelf, a drawer, a room)",
    )
    def layout(self, info: Info) -> StorageLayout | None:
        return _layout(cast(models.Storage, self))

    @kante.django_field(
        only=["temperature", "conditions_note"],
        description="How what is in it is kept",
    )
    def conditions(self, info: Info) -> StorageConditions | None:
        row = cast(models.Storage, self)
        return _conditions(row.temperature, row.conditions_note)

    @kante.django_field(
        description="The chain from the top of the tree down to it, itself last: Freezer −80 #2 › Rack 3 › Box 12"
    )
    def path(self, info: Info) -> list["Storage"]:
        return cast(list["Storage"], _storage_path(info, cast(models.Storage, self)))

    @kante.django_field(
        description="What is in it now, newest first; with `deep`, also what is in the storages below it"
    )
    def contents(self, info: Info, deep: bool = False) -> list["Placement"]:
        rows = storage.contents(cast(models.Storage, self), deep=deep)
        return cast(
            list["Placement"],
            list(
                rows.select_related("storage", "entity").order_by("-placed_at", "-pk")
            ),
        )

    @kante.django_field(
        annotate={"_occupied": lambda info: storage.occupied_expression()},
        description="What it holds directly, things and storages: the 34 of `34 / 81`",
    )
    def occupied(self, info: Info) -> int:
        row = cast(models.Storage, self)
        found = getattr(row, "_occupied", None)
        return int(found) if found is not None else storage.occupied(row)

    @kante.django_field(
        only=["rows", "columns", "levels", "labelling"],
        description="How many slots it has: rows × columns × levels; null without a layout",
    )
    def capacity(self, info: Info) -> int | None:
        layout = storage.layout_of(cast(models.Storage, self))
        return layout.capacity if layout is not None else None

    @kante.django_field(
        description="Every slot of its layout, row by row (level by level), with what is in it: for drawing a box. Empty without a layout"
    )
    def slots(self, info: Info) -> list["SlotState"]:
        row = cast(models.Storage, self)
        return [
            SlotState(
                slot=Slot(
                    row=s.slot[0], column=s.slot[1], level=s.slot[2], label=s.label
                ),
                placement=cast("Placement | None", s.placement),
                storage=cast("Storage | None", s.storage),
            )
            for s in storage.slots(row)
        ]


@strawberry.type(
    description="One slot of a storage, and what is in it: a placement, a storage or nothing"
)
class SlotState:
    slot: Slot
    placement: "Placement | None" = strawberry.field(
        description="The entity in it, if any"
    )
    storage: "Storage | None" = strawberry.field(
        description="The storage in it (a box in a rack), if any"
    )


@kante.django_type(
    models.Placement,
    filters=filters.PlacementFilter,
    pagination=True,
    ordering=order.PlacementOrder,
    description="An entity in a storage, from when it was placed until it was removed or moved. Closed ones are its history",
)
class Placement(OrgScoped):
    id: auto
    entity: Entity
    storage: Storage
    note: str | None = kante.django_field(description="Said when it was put there")
    placed_at: datetime.datetime
    removed_at: datetime.datetime | None = kante.django_field(
        description="When it was taken out or moved on; null while it is there"
    )
    removed_by: User | None = kante.django_field(
        description="Who took it out or moved it on"
    )
    removal_note: str | None = kante.django_field(
        description="Said when it was taken out: used up, thrown away"
    )
    event: Event | None = kante.django_field(
        description="The event that put it there, if it was part of one"
    )
    removal_event: Event | None = kante.django_field(
        description="The event that took it out or moved it on, if any"
    )
    creator_client: Client | None
    created_through: Task | None

    @kante.django_field(
        only=["creator_id"], select_related=["creator"], description="Who put it there"
    )
    def placed_by(self, info: Info) -> User | None:
        return cast("User | None", cast(models.Placement, self).creator)

    @kante.django_field(only=["removed_at"], description="Whether it is there now")
    def current(self, info: Info) -> bool:
        return cast(models.Placement, self).removed_at is None

    @kante.django_field(
        only=["slot_row", "slot_column", "slot_level", "storage_id"],
        select_related=["storage"],
        description="Its slot, labelled as its storage labels slots; null in a place without a layout",
    )
    def slot(self, info: Info) -> Slot | None:
        row = cast(models.Placement, self)
        return _slot(row.storage, storage.placement_slot(row))


@kante.django_type(
    models.SpecimenFrame,
    description="A specimen at one time, in 3D: a frame its data of that event is placed in",
)
class SpecimenFrame(OrgScoped):
    id: auto
    entity: Entity
    frame: core_types.CoordinateSystem
    event: Event | None = kante.django_field(
        description="When: the session it was measured at"
    )
    created_at: datetime.datetime

    @kante.django_field(description="It is its specimen's main frame")
    def main(self, root: models.SpecimenFrame, info: Info) -> bool:
        return root.entity.frame_id == root.frame_id

    @kante.django_field(
        description="An edge path joins it to the main frame through the specimen's own frames"
    )
    def aligned(self, root: models.SpecimenFrame, info: Info) -> bool:
        return root.frame_id in frames.aligned(root.entity)
