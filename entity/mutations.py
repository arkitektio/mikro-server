import datetime
from typing import cast

import kante
import strawberry
from arkitekt_datalayer import storage
from arkitekt_service.rich_text import KursivLike
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone
from kante.types import Info
from pydantic import BaseModel, Field

from core.creation import CreationContext
from core.input_unions import prose_errors
from core.logic.descriptor_filter import DescriptorConstraintInput
from core.mutations._generic import assert_app_may_delete
from core.scoping import for_org, get_for_org
from entity import (
    containment,
    deletion,
    enums,
    features,
    frames,
    identities,
    logic,
    marking,
    measuring,
    models,
    planning,
    readouts,
    relations,
    symbols,
    types,
)
from entity import stock as stock_logic
from entity import tags as kind_tags
from entity.identity_types import (
    BirthDate,
    IdentitySupport,
    PersonalAddress,
    PersonalName,
    PersonIdentifierInput,
)
from entity.inputs import (
    COMPUTED_ONLY_DESCRIPTION,
    KindIdentifierInput,
    ReadoutMeasureInput,
    ReadoutPathInput,
    measures_of,
    path_of,
)
from kanne_server import scalars as kanne_scalars
from optikit.inputs import CurvePointInput

STRUCTURE = enums.KindCategoryChoices.STRUCTURE.value


class ChoiceModel(BaseModel):
    value: str
    label: str | None = None
    description: str | None = None


class ParameterModel(BaseModel):
    key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    type: enums.ParameterType
    label: str | None = None
    description: str | None = None
    unit: str | None = None
    choices: list[ChoiceModel] | None = None
    min: float | None = None
    max: float | None = None


@kante.pydantic_input(
    ChoiceModel,
    description="One choice of a CHOICE: its value is what is stored, its label what is shown",
)
class ChoiceInput:
    value: str
    label: str | None = None
    description: str | None = None


@kante.pydantic_input(
    ParameterModel,
    description="A parameter or attribute (a column): its key, type, how it reads, and what a value may be",
)
class ParameterInput:
    key: str
    type: enums.ParameterType
    label: str | None = strawberry.field(
        default=None, description="What a form shows; the key when left out"
    )
    description: str | None = strawberry.field(
        default=None, description="What it means and how it is measured"
    )
    unit: str | None = strawberry.field(
        default=None, description="A FLOAT's or INT's unit: a number is in it"
    )
    choices: list[ChoiceInput] | None = strawberry.field(
        default=None, description="A CHOICE's choices, in order"
    )
    min: float | None = strawberry.field(
        default=None, description="A FLOAT's or INT's lowest value"
    )
    max: float | None = strawberry.field(
        default=None, description="A FLOAT's or INT's highest value"
    )


class KindStateModel(BaseModel):
    key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$", max_length=200)
    label: str | None = None
    description: str | None = None


@kante.pydantic_input(
    KindStateModel,
    description="A state a kind's molecules can be in: Dendra2 is `green` or `red`",
)
class KindStateInput:
    key: str
    label: str | None = strawberry.field(
        default=None, description="What is shown; the key when left out"
    )
    description: str | None = strawberry.field(
        default=None,
        description="How it gets there and back, in words: 'after 405 nm light, stays'",
    )


def _declared(items: list[ParameterInput] | list[KindStateInput]) -> list[dict]:
    return [
        i.to_pydantic().model_dump(mode="json", exclude_none=True)  # pyright: ignore[reportAttributeAccessIssue]
        for i in items
    ]


# --- kinds and entities ---------------------------------------------------------------------


@strawberry.input(
    description="Its peaks, and its whole spectrum where that was measured: a channel whose light excites it and lets its glow through detects it"
)
class FluorescesInput:
    excitation: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Its excitation peak, e.g. '495 nm'"
    )
    emission: kanne_scalars.Length = strawberry.field(
        description="Its emission peak, e.g. '519 nm'"
    )
    excitation_curve: list[CurvePointInput] | None = strawberry.field(
        default=None,
        description="How well each wavelength excites it, every point that was measured; stored with its best as 1. Left out, the one it has stays; empty, it has none",
    )
    emission_curve: list[CurvePointInput] | None = strawberry.field(
        default=None,
        description="How much it gives off at each wavelength, likewise",
    )
    state: str | None = strawberry.field(
        default=strawberry.UNSET,
        description="The kind's state it does so in, by key. Left out, the one it has at these peaks stays; null, always",
    )


@strawberry.input(
    description="How it absorbs, at least one of: a transmitted-light channel shows it"
)
class StainsInput:
    absorbance: kanne_scalars.Length | None = strawberry.field(
        default=None, description="Its absorbance peak, e.g. '540 nm'"
    )
    vector: list[float] | None = strawberry.field(
        default=None,
        description="Its reference RGB optical density for colour deconvolution, e.g. hematoxylin [0.65, 0.70, 0.29]; stored unit length",
    )


@strawberry.input(
    description="Something each of a kind's entities does differently: the column holding each one's own value; RELATES: each one's relations of a type",
)
class EachOwnInput:
    type: enums.BehaviourType
    attribute: str | None = strawberry.field(
        default=None,
        description="The column it marks: PEAKS for FLUORESCES, STAIN for STAINS, KINDS for BINDS and BEARS, DATE for EXPIRES, FLOAT for QUANTIFIED. Omitted: `peaks`, `stain`, `binds`, `bears`, `expires_on` or `amount`, declared if the kind has none. Not for RELATES",
    )
    unit: str | None = strawberry.field(
        default=None,
        description="QUANTIFIED: what it is counted in (µl, mg, count), when its column has no unit yet",
    )
    relation: strawberry.ID | None = strawberry.field(
        default=None,
        description="RELATES: the relation type each of its entities relates by, to entities of their own",
    )


@strawberry.input(
    description="Every one of a kind relates to a kind, by a relation type"
)
class RelatesInput:
    relation: strawberry.ID = strawberry.field(description="The relation type")
    target: strawberry.ID = strawberry.field(
        description="The kind every one relates to: a Purkinje cell projects to the deep cerebellar nuclei"
    )


@strawberry.input(
    description="What is made from a stretch of DNA or RNA, as it was built. Where it is then made is an observation, and not said here"
)
class EncodesInput:
    product: strawberry.ID = strawberry.field(
        description="The kind made from it: GCaMP6f, Cre, a guide RNA; for a fusion protein a kind that BEARS both of its parts"
    )
    promoter: strawberry.ID | None = strawberry.field(
        default=None,
        description="The kind of promoter in front of it: hSyn, CAG. Left out: not known, or that of the gene it was put into",
    )
    needs: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="The kinds it was built to need, all of them, before anything is made: Cre for a floxed one, tamoxifen",
    )


@strawberry.input(
    description="How every one of a kind is kept: at -20 °C, protected from light. Both may be left out: it is stored, no more said"
)
class StorableInput:
    temperature: float | None = strawberry.field(default=None, description="In °C")
    note: str | None = None


@strawberry.input(
    description="A vendor's offer: who sells it, under which number, in which pack"
)
class OrderableInput:
    vendor: str = strawberry.field(description="Who sells it: Abcam, Thermo Fisher")
    catalog_number: str | None = strawberry.field(
        default=None, description="The vendor's catalogue number"
    )
    pack_size: str | None = strawberry.field(
        default=None, description="What one order brings: `100 µl`, `5 x 1 mg`"
    )
    url: str | None = strawberry.field(default=None, description="Its shop page")


@strawberry.input(description="How the server names a person: its pseudonym template")
class IdentifiableInput:
    template: str | None = strawberry.field(
        default=None,
        description="`sub-{n:03}` (a counter that never repeats), `{codename}` (`quiet heron`) or `{reference}` (its code without the scheme: `epigliom:EPI-017` → `EPI-017`), around any text; default `<kind key>-{n:04}`",
    )


@strawberry.input(description="How the code on each one's label is drawn")
class BarcodedInput:
    symbology: enums.BarcodeSymbology = strawberry.field(
        default=enums.BarcodeSymbology.DATA_MATRIX,
        description="DATA_MATRIX (the smallest: tubes) or QR",
    )


@strawberry.input(
    one_of=True,
    description="One thing a kind does: exactly one of fluoresces, stains, binds, bears, encodes, expires, relates, storable, orderable, identifiable, barcoded (the same for every one of its entities), or each (different for each)",
)
class BehaviourInput:
    fluoresces: FluorescesInput | None = strawberry.UNSET
    stains: StainsInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="It absorbs light: hematoxylin, eosin, DAB",
    )
    binds: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="A kind it binds by affinity: MAP2 for a primary, MouseIgG for an anti-mouse secondary, DNA for DAPI",
    )
    bears: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="A kind it bears covalently: a conjugate's dye, the IgG of the species an antibody was raised in; also the DNA a mouse line, a virus or a plasmid has in it",
    )
    encodes: EncodesInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="It is a stretch of DNA or RNA, and this is made from it (say it again for a second product)",
    )
    expires: datetime.date | None = strawberry.field(
        default=strawberry.UNSET,
        description="The day every one of its entities expires",
    )
    relates: RelatesInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="Every one relates to a kind, by a curated relation type",
    )
    storable: "StorableInput | None" = strawberry.field(
        default=strawberry.UNSET,
        description="Every one is stored, kept like this (-20 °C, protected from light); where each one is, is its placement",
    )
    orderable: OrderableInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="It can be ordered: one vendor's offer (a kind may have several)",
    )
    each: EachOwnInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="Different for each of its entities: a reporter mouse bears its own YFP, each lot expires on its own day, each cell synapses onto cells of its own",
    )
    identifiable: "IdentifiableInput | None" = strawberry.field(
        default=strawberry.UNSET,
        description="Each one is a person (a specimen kind, before its first entity): the server names it by this template",
    )
    barcoded: BarcodedInput | None = strawberry.field(
        default=strawberry.UNSET,
        description="Each one carries a code on its label: a new one gets its own, unless made with a `reference`",
    )


def _points(
    curve: list[CurvePointInput] | None,
) -> list[tuple[float, float]] | None:
    if curve is None:
        return None
    return [(cast(int, p.wavelength), p.value) for p in curve]


def _behaviour(b: BehaviourInput) -> dict:
    if b.fluoresces:
        glow = {
            "type": "FLUORESCES",
            "excitation": b.fluoresces.excitation,
            "emission": b.fluoresces.emission,
            "excitation_curve": _points(b.fluoresces.excitation_curve),
            "emission_curve": _points(b.fluoresces.emission_curve),
        }
        if b.fluoresces.state is not strawberry.UNSET:
            glow["state"] = b.fluoresces.state
        return glow
    if b.stains:
        return {
            "type": "STAINS",
            "absorbance": b.stains.absorbance,
            "stain_vector": b.stains.vector,
        }
    if b.binds:
        return {"type": "BINDS", "target": b.binds}
    if b.bears:
        return {"type": "BEARS", "target": b.bears}
    if b.encodes:
        return {
            "type": "ENCODES",
            "target": b.encodes.product,
            "promoter": b.encodes.promoter,
            "needs": b.encodes.needs,
        }
    if b.expires:
        return {"type": "EXPIRES", "expires_on": b.expires}
    if b.relates:
        return {
            "type": "RELATES",
            "relation": b.relates.relation,
            "target": b.relates.target,
        }
    if b.storable:
        return {
            "type": "STORABLE",
            "storage_temperature": b.storable.temperature,
            "storage_note": b.storable.note,
        }
    if b.orderable:
        return {
            "type": "ORDERABLE",
            "vendor": b.orderable.vendor,
            "catalog_number": b.orderable.catalog_number,
            "pack_size": b.orderable.pack_size,
            "order_url": b.orderable.url,
        }
    if b.identifiable:
        return {"type": "IDENTIFIABLE", "pseudonym_template": b.identifiable.template}
    if b.barcoded:
        return {"type": "BARCODED", "barcode_symbology": b.barcoded.symbology.value}
    if not b.each:
        raise ValueError(
            "Say one thing it does: fluoresces, stains, binds, bears, encodes, expires, relates, storable, orderable, identifiable, barcoded or each"
        )
    return {
        "type": b.each.type.value,
        "each": True,
        "attribute": b.each.attribute,
        "relation": b.each.relation,
        "unit": b.each.unit,
    }


_REAGENT_FIELDS = ("behaviours", "smiles", "identifiers")


def _given(input: object) -> dict:
    """The reagent facts the input names; an explicit null is kept (it clears)."""
    given = {
        name: getattr(input, name)
        for name in _REAGENT_FIELDS
        if getattr(input, name) is not strawberry.UNSET
    }
    if given.get("behaviours"):
        given["behaviours"] = [_behaviour(b) for b in given["behaviours"]]
    return given


_SMILES = "Its structure as SMILES, for a small molecule: DAPI is 'C1=CC(=CC=C1C2=CC3=C(N2)C=C(C=C3)C(=N)N)C(=N)N'"
_IDENTIFIERS = (
    "Its entries in public databases (PubChem, UniProt, FPbase, Antibody Registry)"
)


@strawberry.input(description="A kind, made on first ask")
class EnsureEntityKindInput:
    key: str = strawberry.field(
        description="One word, unique per organization: `Cell`, `PyramidalCell`, `MAP2`"
    )
    label: str | None = None
    short_label: str | None = strawberry.field(
        default=strawberry.UNSET,
        description="What it is called where there is no room (`αNeuN`), at most 64 characters; set if it has none yet",
    )
    description: str | None = None
    category: enums.KindCategory = strawberry.field(
        description="What its entities are; an existing kind of another is refused",
    )
    behaviours: list[BehaviourInput] | None = strawberry.field(
        default=strawberry.UNSET,
        description="What it does (fluoresces, stains, binds, bears, expires, carries); added to what it does",
    )
    smiles: str | None = strawberry.field(default=strawberry.UNSET, description=_SMILES)
    identifiers: list[KindIdentifierInput] | None = strawberry.field(
        default=strawberry.UNSET, description=f"{_IDENTIFIERS}; added to what it has"
    )
    attributes: list[ParameterInput] | None = strawberry.field(
        default=None,
        description="What its entities record (genotype, sex); set if it declares none yet",
    )
    tags: list[str] | None = strawberry.field(
        default=None,
        description="Words it is filed under (`antibody`); added to what it has",
    )
    states: list[KindStateInput] | None = strawberry.field(
        default=None,
        description="The states its molecules can be in; added to what it has. Not of a specimen",
    )


@transaction.atomic
def ensure_entity_kind(info: Info, input: EnsureEntityKindInput) -> types.EntityKind:
    kind = logic.ensure_kind(
        info,
        input.key,
        input.label,
        input.description,
        input.category.value,
    )
    if input.short_label and not kind.short_label:
        logic.set_short_label(kind, input.short_label)
    if input.tags:
        kind_tags.set_tags(kind, input.tags, add=True)
    if input.attributes is not None:
        logic.set_kind_attributes(kind, _declared(input.attributes), fill_only=True)
    if input.states is not None:
        logic.set_kind_states(kind, _declared(input.states), add=True)
        logic.check_states(kind)
    return cast(
        types.EntityKind,
        logic.set_reagent_facts(info, kind, _given(input), fill_only=True),
    )


@strawberry.input(
    description="Relabel, redescribe or recategorize a kind. Its key is fixed"
)
class UpdateEntityKindInput:
    id: strawberry.ID
    label: str | None = None
    short_label: str | None = strawberry.field(
        default=strawberry.UNSET,
        description="What it is called where there is no room (`αNeuN`), at most 64 characters; null clears",
    )
    description: str | None = None
    category: enums.KindCategory | None = None
    behaviours: list[BehaviourInput] | None = strawberry.field(
        default=strawberry.UNSET,
        description="What it does, for every one or each its own (then marking a column); replaces the list, null clears. A fluorophore channels or reagents rely on keeps fluorescing. Taking away one that is each its own leaves its column and values",
    )
    smiles: str | None = strawberry.field(
        default=strawberry.UNSET, description=f"{_SMILES}; null clears"
    )
    identifiers: list[KindIdentifierInput] | None = strawberry.field(
        default=strawberry.UNSET,
        description=f"{_IDENTIFIERS}; replaces the list, null clears",
    )
    attributes: list[ParameterInput] | None = strawberry.field(
        default=None,
        description="What its entities record; replaces the list. A column left out is archived, its values kept; one declared again is restored. A held value keeps its key's type, unit and choice",
    )
    tags: list[str] | None = strawberry.field(
        default=None,
        description="Words it is filed under (`antibody`, `virus`); replaces the list",
    )
    states: list[KindStateInput] | None = strawberry.field(
        default=None,
        description="The states its molecules can be in; replaces the list. One a behaviour holds in stays",
    )
    symbol: str | None = strawberry.field(
        default=strawberry.UNSET,
        description='What it is drawn as: a LOGO blok in BSX (`<Blok kind="agent" context="logo">`); null clears',
    )


@transaction.atomic
def update_entity_kind(info: Info, input: UpdateEntityKindInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.id)
    if input.tags is not None:
        kind_tags.set_tags(kind, input.tags)
    if input.label is not None:
        kind.label = input.label
    if input.description is not None:
        kind.description = input.description
    kind.save(update_fields=["label", "description"])
    if input.short_label is not strawberry.UNSET:
        logic.set_short_label(kind, input.short_label)
    if input.attributes is not None:
        logic.set_kind_attributes(
            kind,
            _declared(input.attributes),
            fill_only=False,
            # Given together, the behaviours may let go of a column: checked once both are set.
            marks_checked=input.behaviours is strawberry.UNSET,
        )
    if input.category is not None:
        measuring.check_recategorized(kind, input.category.value)
        frames.check_recategorized(kind, input.category.value)
        if input.category != enums.KindCategory.SPECIMEN and identities.template_of(
            kind
        ):
            raise ValueError(
                f"{kind.key} is IDENTIFIABLE: only a specimen kind is; drop that first"
            )
        models.EntityKind.objects.filter(pk=kind.pk).update(
            category=input.category.value
        )
        kind.refresh_from_db(fields=["category"])
    if input.symbol is not strawberry.UNSET:
        symbols.set_symbol(kind, input.symbol)
    if input.states is not None:
        logic.set_kind_states(kind, _declared(input.states), add=False)
    logic.set_reagent_facts(info, kind, _given(input), fill_only=False)
    logic.check_marks(kind)
    logic.check_states(kind)
    return cast(types.EntityKind, kind)


@strawberry.input(
    description="An entity; with a `reference`, the one already holding it is returned"
)
class CreateEntityInput:
    name: str | None = strawberry.field(
        default=None,
        description="Its name; none: the kind's next (`Sample 13`). An IDENTIFIABLE kind's are the server's pseudonyms, never given",
    )
    kind: strawberry.ID | None = strawberry.field(
        default=None, description="Its kind, by id"
    )
    kind_key: str | None = strawberry.field(
        default=None, description="Its kind, by key (a new one made as `kindCategory`)"
    )
    kind_category: enums.KindCategory | None = strawberry.field(
        default=None, description="What a kind new by `kindKey` is made as"
    )
    part_of: strawberry.ID | None = strawberry.field(
        default=None, description="The one thing it is part of"
    )
    frame: strawberry.ID | None = strawberry.field(
        default=None, description="Its own coordinate system, if it has one"
    )
    reference: str | None = strawberry.field(
        default=None,
        description="Get-or-create identity: a URI (`mgi:animal/4411`) is global per organization, a plain key your app's. None, of a BARCODED kind: a code of its own",
    )
    attributes: strawberry.scalars.JSON | None = strawberry.field(
        default=None,
        description="Its values of what its kind declares: `{genotype: 'KO'}`",
    )


def create_entity(info: Info, input: CreateEntityInput) -> types.Entity:
    with transaction.atomic():
        entity = logic.create_entity(
            info,
            kind=logic.resolve_kind(
                info,
                id=input.kind,
                key=input.kind_key,
                made_as=input.kind_category.value if input.kind_category else None,
            ),
            name=input.name,
            part_of=input.part_of,
            frame=input.frame,
            reference=input.reference,
            attributes=cast(dict, input.attributes or {}),
        )
    return cast(types.Entity, entity)


@strawberry.input(
    description="Rename an entity, set its frame or attributes (its expiry, what it bears of its own: the columns its kind marks). What it is part of is said once, with `setPartOf`"
)
class UpdateEntityInput:
    id: strawberry.ID
    name: str | None = None
    frame: strawberry.ID | None = None
    attributes: strawberry.scalars.JSON | None = strawberry.field(
        default=None,
        description="Values to set, merged into what it has; a null removes one",
    )


def update_entity(info: Info, input: UpdateEntityInput) -> types.Entity:
    from core import models as core_models
    from entity import blinding

    entity = get_for_org(models.Entity, info, pk=input.id)
    if input.attributes is not None:
        given = cast(dict, input.attributes)
        hidden = sorted(
            blinding.view_of(info).attributes.get(entity.pk, set()) & set(given)
        )
        if hidden:
            raise ValueError(f"You are blind to {', '.join(hidden)} of this entity")
        logic.set_attributes(entity, given)
    if input.name is not None:
        if identities.template_of(entity.kind):
            raise ValueError(
                f"A {entity.kind.key} is named by its pseudonym; who it is goes in `setIdentity`"
            )
        entity.name = input.name
    if input.frame is not None:
        frames.bind(
            entity,
            get_for_org(core_models.CoordinateSystem, info, pk=input.frame),
            main=True,
        )
    entity.save()
    return cast(types.Entity, entity)


@strawberry.input(
    description="Store who an IDENTIFIABLE entity is (a custodian, where the server stores identities); a field left out stays, a null clears it"
)
class SetIdentityInput:
    entity: strawberry.ID
    name: PersonalName | None = strawberry.UNSET
    birth_date: BirthDate | None = strawberry.UNSET
    address: PersonalAddress | None = strawberry.UNSET
    identifiers: list[PersonIdentifierInput] | None = strawberry.field(
        default=strawberry.UNSET,
        description="All of its identifiers: replaces the stored ones",
    )


def set_identity(info: Info, input: SetIdentityInput) -> types.Entity:
    entity = get_for_org(models.Entity, info, pk=input.entity)
    given: dict = {}
    for field in ("name", "address"):
        value = getattr(input, field)
        if value is not strawberry.UNSET:
            given[field] = value
    if input.birth_date is not strawberry.UNSET:
        given["birth_date"] = input.birth_date.isoformat() if input.birth_date else None
    if input.identifiers is not strawberry.UNSET:
        given["identifiers"] = (
            [(i.issuer.strip(), str(i.value)) for i in input.identifiers]
            if input.identifiers
            else None
        )
    with transaction.atomic():
        identities.store(info, entity, given)
    return cast(types.Entity, entity)


@strawberry.input(
    description="Give an entity its code, once: a study code from the clinic's key list (`epigliom:EPI-017`), never a patient number"
)
class SetReferenceInput:
    entity: strawberry.ID
    reference: str = strawberry.field(
        description="A URI (`epigliom:EPI-017`) is global per organization, a plain key your app's"
    )


def set_reference(info: Info, input: SetReferenceInput) -> types.Entity:
    entity = get_for_org(models.Entity, info, pk=input.entity)
    with transaction.atomic():
        logic.set_reference(info, entity, input.reference)
    return cast(types.Entity, entity)


@strawberry.input(
    description="The entities whose labels are wanted: all of BARCODED kinds"
)
class IssueBarcodesInput:
    entities: list[strawberry.ID]


def issue_barcodes(info: Info, input: IssueBarcodesInput) -> list[types.Entity]:
    entities = [get_for_org(models.Entity, info, pk=pk) for pk in input.entities]
    with transaction.atomic():
        # Read again, locked: two asking at once must be told the same code.
        locked = {
            entity.pk: entity
            for entity in models.Entity.objects.select_for_update(of=("self",))
            .select_related("kind")
            .filter(pk__in=[entity.pk for entity in entities])
            .order_by("pk")
        }
        logic.issue_barcodes(list(locked.values()))
    return cast(list[types.Entity], [locked[entity.pk] for entity in entities])


@strawberry.input(
    description="Bind a frame to a specimen: the specimen at that event, in 3D. Its first frame becomes its main one"
)
class BindSpecimenFrameInput:
    entity: strawberry.ID
    frame: strawberry.ID = strawberry.field(description="The coordinate system")
    event: strawberry.ID | None = strawberry.field(
        default=None, description="When: the session it was measured at"
    )
    main: bool = strawberry.field(
        default=False, description="Make it the main frame its other frames align to"
    )


def bind_specimen_frame(
    info: Info, input: BindSpecimenFrameInput
) -> types.SpecimenFrame:
    from core import models as core_models

    entity = get_for_org(models.Entity, info, pk=input.entity)
    frame = get_for_org(core_models.CoordinateSystem, info, pk=input.frame)
    event = get_for_org(models.Event, info, pk=input.event) if input.event else None
    return cast(types.SpecimenFrame, frames.bind(entity, frame, event, input.main))


@strawberry.input(
    description="Unbind a frame from its specimen; a main one passes to its earliest other"
)
class UnbindSpecimenFrameInput:
    frame: strawberry.ID


def unbind_specimen_frame(info: Info, input: UnbindSpecimenFrameInput) -> types.Entity:
    held = models.SpecimenFrame.objects.select_related("entity").get(
        frame_id=input.frame, organization=info.context.request.organization
    )
    frames.unbind(held)
    held.entity.refresh_from_db(fields=["frame"])
    return cast(types.Entity, held.entity)


@strawberry.input(
    description="Forget who an entity is; it and its data stay, pseudonymous"
)
class EraseIdentityInput:
    entity: strawberry.ID


def erase_identity(info: Info, input: EraseIdentityInput) -> types.Entity:
    entity = get_for_org(models.Entity, info, pk=input.entity)
    with transaction.atomic():
        identities.erase(info, entity)
    return cast(types.Entity, entity)


def identity_support(info: Info) -> IdentitySupport:
    return IdentitySupport(
        enabled=identities.enabled(), may_reveal=identities.may_reveal(info)
    )


@strawberry.input(
    description="Say what a thing that is part of nothing is in: a structure marked before anyone said which sample it lies in"
)
class SetPartOfInput:
    entity: strawberry.ID
    part_of: strawberry.ID = strawberry.field(
        description="The one thing it is part of from now on"
    )


def set_part_of(info: Info, input: SetPartOfInput) -> types.Entity:
    with transaction.atomic():
        entity = logic.set_part_of(
            info, entity=str(input.entity), part_of=str(input.part_of)
        )
    return cast(types.Entity, entity)


@strawberry.input(
    description="Delete an archived column of a kind and every value of it; an admin's, deliberately. Their history keeps them"
)
class DeleteKindAttributeInput:
    kind: strawberry.ID
    key: str


def delete_kind_attribute(
    info: Info, input: DeleteKindAttributeInput
) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    with transaction.atomic():
        logic.delete_archived_attribute(kind, input.key)
    return cast(types.EntityKind, kind)


# --- relations ------------------------------------------------------------------------------


@strawberry.input(
    description="A curated way one entity relates to another (curators): `Synapses onto`, read back as `Receives synapses from`"
)
class CreateRelationTypeInput:
    label: str
    inverse_label: str | None = strawberry.field(
        default=None,
        description="How the target reads it; omitted, it reads the same both ways (`Littermate of`)",
    )
    description: str | None = None
    targets: list[strawberry.ID] = strawberry.field(
        default_factory=list, description="The kinds it may point to; none, any"
    )


def create_relation_type(
    info: Info, input: CreateRelationTypeInput
) -> types.RelationType:
    with transaction.atomic():
        made = relations.create_type(
            info,
            label=input.label,
            inverse_label=input.inverse_label,
            description=input.description,
            targets=input.targets,
        )
    return cast(types.RelationType, made)


@strawberry.input(
    description="Relabel a relation type or change what it may point to (curators)"
)
class UpdateRelationTypeInput:
    id: strawberry.ID
    label: str | None = None
    inverse_label: str | None = strawberry.field(
        default=strawberry.UNSET,
        description="Null: it reads the same both ways",
    )
    description: str | None = None
    targets: list[strawberry.ID] | None = None


def update_relation_type(
    info: Info, input: UpdateRelationTypeInput
) -> types.RelationType:
    type_ = get_for_org(models.RelationType, info, pk=input.id)
    given = input.inverse_label is not strawberry.UNSET
    with transaction.atomic():
        relations.update_type(
            info,
            type_,
            label=input.label,
            inverse_label=input.inverse_label if given else None,
            clear_inverse=given and input.inverse_label is None,
            description=input.description,
            targets=input.targets,
        )
    return cast(types.RelationType, type_)


@strawberry.input(
    description="Delete a relation type no kind and no relation uses (curators)"
)
class DeleteRelationTypeInput:
    id: strawberry.ID


def delete_relation_type(info: Info, input: DeleteRelationTypeInput) -> strawberry.ID:
    relations.delete_type(get_for_org(models.RelationType, info, pk=input.id))
    return input.id


@strawberry.input(
    description="Relate one entity to another: its kind must relate by the type, each its own; at a feature of either, if named"
)
class CreateRelationInput:
    type: strawberry.ID
    source: strawberry.ID
    target: strawberry.ID
    source_feature: str | None = strawberry.field(
        default=None,
        description="The source's feature it starts at (its AIS); omitted, the whole thing",
    )
    target_feature: str | None = strawberry.field(
        default=None,
        description="The target's feature it ends at; omitted, the whole thing",
    )
    event: strawberry.ID | None = strawberry.field(
        default=None,
        description="The protocol event that shows it; omitted, it is asserted",
    )


def create_relation(info: Info, input: CreateRelationInput) -> types.Relation:
    made = relations.create(
        info,
        type_id=input.type,
        source_id=input.source,
        target_id=input.target,
        source_feature=input.source_feature,
        target_feature=input.target_feature,
        event_id=input.event,
    )
    return cast(types.Relation, made)


@strawberry.input(description="Delete a relation")
class DeleteRelationInput:
    id: strawberry.ID


def delete_relation(info: Info, input: DeleteRelationInput) -> strawberry.ID:
    relation = get_for_org(models.Relation, info, pk=input.id)
    assert_app_may_delete(info, relation)
    relation.delete()
    return input.id


@strawberry.input(
    description="Delete the relations a kind's entities keep of a type it no longer relates by; an admin's, deliberately"
)
class DeleteKindRelationsInput:
    kind: strawberry.ID
    type: strawberry.ID


def delete_kind_relations(
    info: Info, input: DeleteKindRelationsInput
) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    type_ = get_for_org(models.RelationType, info, pk=input.type)
    with transaction.atomic():
        relations.delete_archived(kind, type_)
    return cast(types.EntityKind, kind)


@strawberry.input(
    description="Trash by id; `cascade` takes its parts, mentions, participations and relations into the same trash"
)
class DeleteEntityInput:
    id: strawberry.ID
    cascade: bool = False


def delete_entity(info: Info, input: DeleteEntityInput) -> strawberry.ID:
    entity = get_for_org(models.Entity, info, pk=input.id)
    deletion.trash_entity(info, entity, cascade=input.cascade)
    return input.id


@strawberry.input(
    description="Trash a kind; `cascade` takes its things (with their parts) and the class mentions of it into the same trash"
)
class DeleteEntityKindInput:
    id: strawberry.ID
    cascade: bool = False


def delete_entity_kind(info: Info, input: DeleteEntityKindInput) -> strawberry.ID:
    kind = get_for_org(models.EntityKind, info, pk=input.id)
    deletion.trash_kind(info, kind, cascade=input.cascade)
    return input.id


# --- mentions -------------------------------------------------------------------------------


@strawberry.input(
    description="What a mention points from: exactly one (`label` goes with `segmentation`)"
)
class MentionSourceInput:
    anchor: strawberry.ID | None = strawberry.field(
        default=None, description="A coordinate anchor: a dataset, or a position in it"
    )
    annotation: strawberry.ID | None = strawberry.field(
        default=None, description="A shape"
    )
    segmentation: strawberry.ID | None = strawberry.field(
        default=None, description="The anchor carrying a mask's Segmentation spoke"
    )
    label: int | None = strawberry.field(
        default=None, description="The mask value (positive)"
    )
    scalar: strawberry.ID | None = strawberry.field(
        default=None, description="A scalar dataset"
    )

    def spec(self) -> logic.SourceSpec:
        return logic.SourceSpec(
            anchor=self.anchor,
            annotation=self.annotation,
            segmentation=self.segmentation,
            label=self.label,
            scalar=self.scalar,
        )


@strawberry.input(
    description="A thing made with its first mention, in the same transaction: a mention refused takes it back"
)
class NewEntityInput:
    kind: strawberry.ID | None = strawberry.field(
        default=None, description="Its kind, by id"
    )
    kind_key: str | None = strawberry.field(
        default=None,
        description="Its kind, by key; a new one is a STRUCTURE for a MARKS, a SPECIMEN for a MEASURES",
    )
    name: str | None = strawberry.field(
        default=None,
        description="Its name; left out, its kind's next (`Neuron 8`), picked with the kind locked so two at once never share one",
    )
    part_of: strawberry.ID | None = strawberry.field(
        default=None,
        description="What it is in; left out, for a MARKS of a kind that is not measured, the sample the data under the source measures (the most specific, nearest one; several are refused, none leaves it in nothing)",
    )


@strawberry.input(
    description="Acquired data of a SPECIMEN (MEASURES: an anchor or a scalar), or where a thing is (MARKS: a shape or an instance-mask label). The thing is `entity`, or one made with it from `newEntity`"
)
class CreateInstanceMentionInput:
    verb: enums.InstanceVerb
    source: MentionSourceInput
    entity: strawberry.ID | None = strawberry.field(
        default=None, description="The thing; or `newEntity`"
    )
    new_entity: NewEntityInput | None = strawberry.field(
        default=None, description="A new thing, made with this mention; or `entity`"
    )
    measurement: strawberry.ID | None = strawberry.field(
        default=None,
        description="(MEASURES) The measurement that acquired the data (default: its other data's, else a new one over the time it was recorded in)",
    )
    start: datetime.datetime | None = strawberry.field(
        default=None,
        description="(MEASURES) When the data was taken, for data whose recording does not say: the start of the new measurement. Refused when the time is known, or a measurement has the data already",
    )
    end: datetime.datetime | None = strawberry.field(
        default=None, description="(MEASURES) Until when, given with `start`"
    )
    feature: str = strawberry.field(
        default="general",
        description="Which feature: `general` (the whole thing), or one the kind declares (`soma`, `ais.start`)",
    )
    place: bool = strawberry.field(
        default=False,
        description="(MARKS) A structure part of nothing yet is placed in the sample the data under the source measures (the nearest, most specific; several are refused). One already placed stays",
    )


def create_instance_mention(
    info: Info, input: CreateInstanceMentionInput
) -> types.InstanceMention:
    if (input.entity is None) == (input.new_entity is None):
        raise ValueError(
            "Name the thing by `entity`, or make it with `newEntity`: exactly one"
        )
    event = (
        get_for_org(models.Event, info, pk=input.measurement)
        if input.measurement
        else None
    )
    with transaction.atomic():
        entity = input.entity
        if input.new_entity is not None:
            made = marking.new_entity(
                info,
                verb=input.verb.value,
                source=input.source.spec(),
                kind=input.new_entity.kind,
                kind_key=input.new_entity.kind_key,
                name=input.new_entity.name,
                part_of=input.new_entity.part_of,
            )
            entity = str(made.pk)
        mention = logic.create_instance_mention(
            info,
            verb=input.verb.value,
            entity=cast(str, entity),
            source=input.source.spec(),
            event=event,
            feature=input.feature,
            taken=(input.start, input.end),
        )
        if input.place and input.verb.value == enums.InstanceVerbChoices.MARKS.value:
            marking.place(info, mention, input.source.spec())
    return cast(types.InstanceMention, mention)


@strawberry.input(
    description="Data showing a kind (LABELS: an anchor) or one of it (CLASSIFIES: a shape or a semantic-mask label)"
)
class CreateClassMentionInput:
    verb: enums.ClassVerb
    source: MentionSourceInput
    kind: strawberry.ID | None = None
    kind_key: str | None = None
    feature: str = strawberry.field(
        default="general",
        description="Which feature: `general` (the whole thing), or one the kind declares (`soma`, `ais.start`)",
    )


def create_class_mention(
    info: Info, input: CreateClassMentionInput
) -> types.ClassMention:
    mention = logic.create_class_mention(
        info,
        verb=input.verb.value,
        kind=logic.resolve_kind(
            info, id=input.kind, key=input.kind_key, made_as=STRUCTURE
        ),
        source=input.source.spec(),
        feature=input.feature,
    )
    return cast(types.ClassMention, mention)


@strawberry.input(description="One mask value and the entity it marks")
class LabelInstanceInput:
    label: int
    entity: strawberry.ID


@strawberry.input(description="One mask value and the kind it classifies")
class LabelClassInput:
    label: int
    kind_key: str


@strawberry.input(description="A whole mask's labels in one call")
class MentionLabelsInput:
    segmentation: strawberry.ID = strawberry.field(
        description="The anchor carrying the mask's Segmentation spoke"
    )
    instances: list[LabelInstanceInput] | None = None
    classes: list[LabelClassInput] | None = None
    feature: str = strawberry.field(
        default="general",
        description="The feature every label is (`general`, `soma`): stated once for the whole mask",
    )


@strawberry.type(description="The mentions a mask's labels made")
class LabelMentions:
    instances: list[types.InstanceMention]
    classes: list[types.ClassMention]


def mention_labels(info: Info, input: MentionLabelsInput) -> LabelMentions:
    marked, classified = logic.mention_labels(
        info,
        segmentation=input.segmentation,
        instances=[(i.label, i.entity) for i in input.instances or []],
        classes=[
            (c.label, logic.resolve_kind(info, key=c.kind_key, made_as=STRUCTURE))
            for c in input.classes or []
        ],
        feature=input.feature,
    )
    return LabelMentions(instances=marked, classes=classified)  # type: ignore[arg-type]


@strawberry.input(
    description="What may be a feature: a structure identifier and, for one of mikro's own, what its descriptors must say"
)
class FeatureLinkableInput:
    identifier: str = strawberry.field(
        description="`@mikro/annotation`, `@mikro/masklabel`, `@mikro/arraydataset`, or another service's (`@elektro/trace`)"
    )
    requires: list[DescriptorConstraintInput] | None = strawberry.field(
        default=None,
        description="What its descriptors must say, as a port's `requires`: `@mikro/annotation_kind` IN [POINT]. Only mikro's own structures take any",
    )


@strawberry.input(
    description="One condition: the thing underwent the protocol (any version), or is part of one that did, in an event applying one of the kinds"
)
class FeatureConditionInput:
    protocol: strawberry.ID | None = strawberry.field(
        default=None, description="The protocol; left out, any procedure"
    )
    applied_kinds: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="Reagent kinds the event applied, any of them (anti-AnkG, anti-βIV-spectrin); left out, any",
    )


@strawberry.input(
    description="When a feature is offered: its conditions, OR'd, as a suggestion or a rule"
)
class FeatureWhenInput:
    conditions: list[FeatureConditionInput]
    mode: enums.RuleMode = strawberry.field(
        default=enums.RuleMode.SUGGESTION,
        description="SUGGESTION: offered first where it holds. RULE: offered only there, and marking it elsewhere is refused",
    )


@strawberry.input(description="One feature a kind declares")
class KindFeatureInput:
    key: str = strawberry.field(
        description="A lowercase word, or dotted under a feature declared before it: `soma`, `ais.start`. `general` narrows the whole thing"
    )
    label: str | None = None
    description: str | None = strawberry.field(
        default=None,
        description="What it is, shown to whoever links something to it: its definition",
    )
    cardinality: enums.FeatureCardinality = strawberry.field(
        default=enums.FeatureCardinality.MANY,
        description="ONE: at most one place is it per entity",
    )
    linkables: list[FeatureLinkableInput] | None = strawberry.field(
        default=None, description="What may be it; none takes anything"
    )
    symbol: str | None = strawberry.field(
        default=None,
        description='What it is drawn as: a logo blok in BSX (`<Blok context="logo">`), as a kind\'s symbol. Left out, it has none',
    )
    when: FeatureWhenInput | None = strawberry.field(
        default=None,
        description="Where it is offered (the AIS: on things immunostained for AnkG); left out, everywhere",
    )


@strawberry.input(
    description="Declare a kind's features, replacing the list. A feature links name stays; the links it holds keep fitting it"
)
class SetKindFeaturesInput:
    kind: strawberry.ID
    features: list[KindFeatureInput]
    measures: list[ReadoutMeasureInput] | None = strawberry.field(
        default=None,
        description="Its default measures, replacing the list: what a project's readout of it starts from. Left out, they stay (and must still read declared features)",
    )


@strawberry.input(
    description="A new version of a project's readout: its rows (a slot's members) and its measures. Its owner only"
)
class SetProjectReadoutInput:
    project: strawberry.ID
    slot: str | None = strawberry.field(
        default=None,
        description="The slot whose members are its rows; the first slot's (or every member) when none",
    )
    measures: list[ReadoutMeasureInput]
    path: ReadoutPathInput | None = strawberry.field(
        default=None,
        description="Its rows as a path down each member's measured data, to the table its TABLE columns read",
    )
    computed_only: bool = strawberry.field(
        default=False, description=COMPUTED_ONLY_DESCRIPTION
    )


def set_project_readout(
    info: Info, input: SetProjectReadoutInput
) -> types.ProjectReadout:
    project = get_for_org(models.Project, info, pk=input.project)
    return types.ProjectReadout.of(
        readouts.set_readout(
            info,
            project,
            input.slot,
            measures_of(input.measures),
            path_of(input.path),
            computed_only=input.computed_only,
        )
    )


@strawberry.input(
    description="Say a table is what a readout read: the version, and how many members. Refused to anyone blind to its project"
)
class RecordReadoutExportInput:
    readout: strawberry.ID = strawberry.field(description="The readout version it read")
    table: strawberry.ID = strawberry.field(description="The table it wrote")
    rows: int = strawberry.field(description="How many members it read")


def record_readout_export(
    info: Info, input: RecordReadoutExportInput
) -> types.ReadoutExport:
    from core import models as core_models

    return cast(
        types.ReadoutExport,
        readouts.record_export(
            info,
            get_for_org(models.ProjectReadout, info, pk=input.readout),
            get_for_org(core_models.TableDataset, info, pk=input.table),
            input.rows,
        ),
    )


def _feature(f: KindFeatureInput) -> dict:
    return {
        "key": f.key,
        "label": f.label,
        "description": f.description,
        "cardinality": f.cardinality.value,
        "linkables": [
            {
                "identifier": linkable.identifier,
                "requires": [
                    {
                        "key": r.key,
                        "operator": r.operator.value,
                        "value": r.value,
                    }
                    for r in linkable.requires or []
                ],
            }
            for linkable in f.linkables or []
        ],
        "symbol": f.symbol,
        "when": (
            {
                "mode": f.when.mode.value,
                "conditions": [
                    {"protocol": c.protocol, "kinds": list(c.applied_kinds or [])}
                    for c in f.when.conditions
                ],
            }
            if f.when is not None
            else None
        ),
    }


@transaction.atomic
def set_kind_features(info: Info, input: SetKindFeaturesInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    features.set_kind_features(kind, [_feature(f) for f in input.features])
    measures = (
        measures_of(input.measures) if input.measures is not None else kind.measures
    )
    kind.measures = readouts.check_measures(
        info, measures or [], [kind], f"Default measures of {kind.key}", protocols=False
    )
    kind.save(update_fields=["measures"])
    return cast(types.EntityKind, kind)


@strawberry.input(
    description="Add one feature to a kind, as whoever links to it may: say what may link to it, usually the place at hand"
)
class AddKindFeatureInput:
    kind: strawberry.ID
    feature: KindFeatureInput


@transaction.atomic
def add_kind_feature(info: Info, input: AddKindFeatureInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    features.add_feature(kind, _feature(input.feature))
    return cast(types.EntityKind, kind)


@strawberry.input(description="Delete a mention by id")
class DeleteMentionInput:
    id: strawberry.ID


def delete_instance_mention(info: Info, input: DeleteMentionInput) -> strawberry.ID:
    mention = get_for_org(models.InstanceMention, info, pk=input.id)
    assert_app_may_delete(info, mention)
    mention.delete()
    return input.id


def delete_class_mention(info: Info, input: DeleteMentionInput) -> strawberry.ID:
    mention = get_for_org(models.ClassMention, info, pk=input.id)
    assert_app_may_delete(info, mention)
    mention.delete()
    return input.id


@strawberry.input(
    description="What a kind's things may hold, and whether that suggests or rules"
)
class SetKindContainsInput:
    kind: strawberry.ID
    contains: list[strawberry.ID] = strawberry.field(
        description="Structure kinds; walked through them, so a Hippocampus listed here brings what it holds"
    )
    mode: enums.RuleMode = strawberry.field(
        default=enums.RuleMode.SUGGESTION,
        description="SUGGESTION: their features are offered first. RULE: nothing else may be part of its things",
    )


@transaction.atomic
def set_kind_contains(info: Info, input: SetKindContainsInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    held = [get_for_org(models.EntityKind, info, pk=pk) for pk in input.contains]
    containment.declare(kind, held, input.mode.value)
    return cast(types.EntityKind, kind)


@strawberry.input(description="One kind a kind's things may hold")
class KindContainsInput:
    kind: strawberry.ID
    contains: strawberry.ID = strawberry.field(description="A structure kind")


@transaction.atomic
def add_kind_contains(info: Info, input: KindContainsInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    containment.add(kind, get_for_org(models.EntityKind, info, pk=input.contains))
    return cast(types.EntityKind, kind)


@transaction.atomic
def remove_kind_contains(info: Info, input: KindContainsInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.kind)
    containment.remove(kind, get_for_org(models.EntityKind, info, pk=input.contains))
    return cast(types.EntityKind, kind)


@strawberry.input(
    description="Say a kind's things hold another kind, for a curator to decide (`acceptKindContainsProposal`)"
)
class ProposeKindContainsInput:
    kind: strawberry.ID
    contains: strawberry.ID = strawberry.field(description="A structure kind")
    annotation: strawberry.ID | None = strawberry.field(
        default=None, description="The shape it was seen in"
    )
    note: str | None = None


@transaction.atomic
def propose_kind_contains(
    info: Info, input: ProposeKindContainsInput
) -> types.KindContainsProposal:
    from core import models as core_models

    return cast(
        types.KindContainsProposal,
        containment.propose(
            get_for_org(models.EntityKind, info, pk=input.kind),
            get_for_org(models.EntityKind, info, pk=input.contains),
            user=info.context.request.user,
            annotation=get_for_org(core_models.Annotation, info, pk=input.annotation)
            if input.annotation
            else None,
            note=input.note,
        ),
    )


@strawberry.input(description="A proposal to decide")
class DecideKindContainsInput:
    id: strawberry.ID


@transaction.atomic
def accept_kind_contains_proposal(
    info: Info, input: DecideKindContainsInput
) -> types.KindContainsProposal:
    proposal = get_for_org(models.KindContainsProposal, info, pk=input.id)
    return cast(
        types.KindContainsProposal,
        containment.decide(proposal, accept=True, user=info.context.request.user),
    )


@transaction.atomic
def decline_kind_contains_proposal(
    info: Info, input: DecideKindContainsInput
) -> types.KindContainsProposal:
    proposal = get_for_org(models.KindContainsProposal, info, pk=input.id)
    return cast(
        types.KindContainsProposal,
        containment.decide(proposal, accept=False, user=info.context.request.user),
    )


def kind_contains_proposals(
    info: Info, status: enums.ProposalStatus | None = enums.ProposalStatus.OPEN
) -> list[types.KindContainsProposal]:
    """Proposals across kinds, newest first: what curators have to decide."""
    found = for_org(models.KindContainsProposal, info).select_related(
        "kind", "contains"
    )
    if status is not None:
        found = found.filter(status=status.value)
    return cast(list[types.KindContainsProposal], list(found))


@strawberry.input(
    description="Re-point an instance mention: its id and who made it stay"
)
class MoveInstanceMentionInput:
    id: strawberry.ID
    entity: strawberry.ID | None = strawberry.field(
        default=None, description="The thing it now is or is about; left out, the same"
    )
    feature: str | None = strawberry.field(
        default=None, description="The feature of it; left out, the same"
    )


@transaction.atomic
def move_instance_mention(
    info: Info, input: MoveInstanceMentionInput
) -> types.InstanceMention:
    mention = get_for_org(models.InstanceMention, info, pk=input.id)
    return cast(
        types.InstanceMention,
        logic.move_instance_mention(
            info, mention=mention, entity=input.entity, feature=input.feature
        ),
    )


@strawberry.input(description="Re-point a class mention: its id and who made it stay")
class MoveClassMentionInput:
    id: strawberry.ID
    kind: strawberry.ID | None = strawberry.field(
        default=None, description="The kind it now shows; left out, the same"
    )
    feature: str | None = strawberry.field(
        default=None, description="The feature of it; left out, the same"
    )


@transaction.atomic
def move_class_mention(info: Info, input: MoveClassMentionInput) -> types.ClassMention:
    mention = get_for_org(models.ClassMention, info, pk=input.id)
    kind = get_for_org(models.EntityKind, info, pk=input.kind) if input.kind else None
    return cast(
        types.ClassMention,
        logic.move_class_mention(
            info, mention=mention, kind=kind, feature=input.feature
        ),
    )


# --- protocols ------------------------------------------------------------------------------


class RoleModel(BaseModel):
    key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    direction: enums.RoleDirection | None = None
    kinds: list[str] | None = None
    categories: list[enums.KindCategory] | None = None
    tags: list[str] | None = None
    min: int = Field(default=0, ge=0)
    max: int | None = Field(default=None, ge=0)
    parameters: list[ParameterModel] | None = None
    made_from: list[str] | None = None
    allow_unknown: bool = False


class SetupNeedModel(BaseModel):
    setups: list[str] | None = None
    categories: list[str] | None = None


class ThingSlotModel(BaseModel):
    key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")
    label: str | None = None
    description: str | None = None
    model: str | None = None
    print: str | None = None
    vendor: str | None = None
    part: str | None = None


class CreateProtocolInputModel(BaseModel):
    name: str
    description: str | None = None
    document: list | None = None
    roles: list[RoleModel] | None = None
    parameters: list[ParameterModel] | None = None
    action: str | None = None
    symbol: str | None = None
    setup_need: SetupNeedModel | None = None
    duration_minutes: float | None = Field(default=None, gt=0)
    thing_slots: list[ThingSlotModel] | None = None


@kante.pydantic_input(
    SetupNeedModel,
    description="The setup a protocol runs on: any one of `setups`, or of a setup of one of `categories`; both empty, any setup",
)
class SetupNeedInput:
    setups: list[strawberry.ID] | None = strawberry.field(
        default=None, description="Setups it runs on"
    )
    categories: list[str] | None = strawberry.field(
        default=None,
        description="Setup categories it runs on, as setups name theirs: 'MRI', 'confocal'",
    )


@kante.pydantic_input(
    ThingSlotModel,
    description="A thing (a rekuest agent of kind THING) a plan of the protocol binds: a key, and its design, shown when binding",
)
class ThingSlotInput:
    key: str = strawberry.field(description="What the plan binds it as")
    label: str | None = strawberry.field(
        default=None, description="Filters pickers: 'vibratome'"
    )
    description: str | None = None
    model: str | None = strawberry.field(
        default=None, description="How it looks: a 3D model's 'sha256:' ref"
    )
    print: str | None = strawberry.field(
        default=None, description="What to print it from"
    )
    vendor: str | None = None
    part: str | None = strawberry.field(
        default=None, description="The vendor's part number"
    )


@kante.pydantic_input(
    RoleModel,
    description="A role events fill: what goes in (IN), what goes through and carries on (THROUGH) or comes out (OUT), of which kinds, how many, and (OUT, THROUGH) made from which roles",
)
class RoleInput:
    key: str
    direction: enums.RoleDirection | None = strawberry.field(
        default=None,
        description="Omitted: IN when everything it admits is a reagent (its categories and its kinds'), THROUGH otherwise",
    )
    kinds: list[strawberry.ID] | None = strawberry.field(
        default=None,
        description="The kinds (their ids) it admits; with `categories` empty, any",
    )
    categories: list[enums.KindCategory] | None = strawberry.field(
        default=None,
        description="Kind categories it admits besides `kinds`: REAGENT takes any reagent",
    )
    tags: list[str] | None = strawberry.field(
        default=None,
        description="Kind tags it admits besides `kinds`: `antibody` takes an entity of any kind tagged so",
    )
    min: int = 0
    max: int | None = None
    parameters: list[ParameterInput] | None = strawberry.field(
        default=None, description="What each of its participants carries (a volume)"
    )
    made_from: list[str] | None = strawberry.field(
        default=None,
        description="(OUT, THROUGH) the roles it is made from, by key: a slice from `brain`, a stained section from `primary` and `secondary`. An IN role no role is made from is a helper (a buffer, an enzyme)",
    )
    allow_unknown: bool = strawberry.field(
        default=False,
        description="(IN, THROUGH) Whether a participant may be only a `kind`, no one knowing which it was: an antibody whose lot was not written down. Turned on, it holds for correcting past events too",
    )


@prose_errors
@kante.pydantic_input(
    CreateProtocolInputModel,
    description="A procedure; change it later with `updateProtocol`",
)
class CreateProtocolInput:
    name: str
    description: str | None = None
    document: KursivLike | None = strawberry.field(
        default=None,
        description="The written procedure (Plate nodes); its text becomes `description`",
    )
    roles: list[RoleInput] | None = None
    parameters: list[ParameterInput] | None = None
    action: str | None = strawberry.field(
        default=None, description="The rekuest action that performs it, if an app does"
    )
    symbol: str | None = strawberry.field(
        default=None,
        description='What it is drawn as: a LOGO blok in BSX (`<Blok context="logo">`), as a kind\'s symbol',
    )
    setup_need: SetupNeedInput | None = strawberry.field(
        default=None,
        description="The setup it runs on: a plan of it books one of these. Omitted: it needs none",
    )
    duration_minutes: float | None = strawberry.field(
        default=None, description="How long it takes: what a plan of it books"
    )
    thing_slots: list[ThingSlotInput] | None = strawberry.field(
        default=None, description="The things a plan of it binds, each with its design"
    )


def create_protocol(info: Info, input: CreateProtocolInput) -> types.Protocol:
    model = input.to_pydantic()
    if model.symbol:
        symbols.parse(model.symbol)  # refused before anything is made
    protocol = logic.create_protocol(
        info,
        name=model.name,
        description=model.description,
        document=model.document,
        roles=[r.model_dump(mode="json", exclude_none=True) for r in model.roles or []],
        parameters=[
            p.model_dump(mode="json", exclude_none=True) for p in model.parameters or []
        ],
        action=model.action,
        setup_need=model.setup_need.model_dump() if model.setup_need else None,
        duration=_minutes(model.duration_minutes),
        thing_slots=[s.model_dump() for s in model.thing_slots or []],
    )
    if model.symbol:
        symbols.set_protocol_symbol(protocol, model.symbol)
    return cast(types.Protocol, protocol)


@strawberry.input(description="Delete a protocol no event cites")
class DeleteProtocolInput:
    id: strawberry.ID


def delete_protocol(info: Info, input: DeleteProtocolInput) -> strawberry.ID:
    protocol = get_for_org(models.Protocol, info, pk=input.id)
    assert_app_may_delete(info, protocol)
    try:
        with transaction.atomic():
            # Its pictures become candidates for the datalayer's purge, which re-checks referrers.
            pictures = storage.stores_orphaned_by(protocol)
            protocol.delete()
            storage.flag_orphaned(pictures)
    except ProtectedError as error:
        raise ValueError(
            f"Events or newer versions still cite '{protocol.name}'"
        ) from error
    return input.id


@strawberry.input(
    description="An entity in a role: an existing one (`entity`), for an OUT role a new one (`kind` or `kindKey`, `name`), or for a role with `allowUnknown` only the `kind` of one no one knows"
)
class ParticipantInput:
    role: str
    id: strawberry.ID | None = strawberry.field(
        default=None,
        description="(editing an event) The participant this is: it keeps its place and history while its `entity` is filled in or taken back to a `kind`. Left out, the one of the same role and entity or kind",
    )
    amount: "AmountInput | None" = strawberry.field(
        default=None,
        description="(a QUANTIFIED kind) how much it used, in any unit of its dimension: 20 µl of a 1 ml stock",
    )
    entity: strawberry.ID | None = None
    parameters: strawberry.scalars.JSON | None = None
    kind: strawberry.ID | None = strawberry.field(
        default=None,
        description="(OUT) a new entity's kind (its id); (IN, THROUGH, `allowUnknown`) what the unknown one was",
    )
    kind_key: str | None = strawberry.field(
        default=None,
        description="(OUT) a new entity's kind by key, made on first ask of the role's one category: for apps; else `kind`",
    )
    name: str | None = None
    part_of: strawberry.ID | None = None
    reference: str | None = None
    key: str | None = strawberry.field(
        default=None,
        description="What `madeFrom` of the other participants names it by; unset, its entity's id. Give one to a new (OUT) participant to name it",
    )
    made_from: list[str] | None = strawberry.field(
        default=None,
        description="(OUT, THROUGH) the participants of this event it was made from, by key, instead of what its role says: the slices of two brains cut at once, the pups of an occurrence",
    )


def _kept[T](value: T, empty: T | None = None) -> T:
    """A field left out of an edit keeps what it was; null is ``empty``."""
    if value is strawberry.UNSET:
        return logic.KEEP
    return cast(T, empty) if value is None else value


def _participant_specs(items: list[ParticipantInput]) -> list[logic.ParticipantSpec]:
    return [
        logic.ParticipantSpec(
            role=p.role,
            id=str(p.id) if p.id is not None else None,
            entity=p.entity,
            parameters=cast(dict[str, object], p.parameters or {}),
            kind=p.kind_key,
            kind_id=str(p.kind) if p.kind is not None else None,
            name=p.name,
            part_of=p.part_of,
            reference=p.reference,
            key=p.key,
            made_from=tuple(p.made_from) if p.made_from is not None else None,
            amount=(p.amount.value, p.amount.unit) if p.amount else None,
        )
        for p in items
    ]


@strawberry.input(
    description="Who or what a plan will involve: an entity that exists, or `count` of a kind still to be made"
)
class PlannedParticipantInput:
    role: str = strawberry.field(
        description="Its role in the protocol; a planned measurement's targets: `target`"
    )
    entity: strawberry.ID | None = None
    kind: strawberry.ID | None = None
    count: int = 1


def _planned(items: list[PlannedParticipantInput]) -> tuple:
    return tuple(
        planning.PlannedParticipantSpec(
            role=p.role,
            entity=p.entity,
            kind=str(p.kind) if p.kind else None,
            count=p.count,
        )
        for p in items
    )


def _days(value: float | None) -> datetime.timedelta | None:
    return None if value is None else datetime.timedelta(days=value)


@strawberry.input(
    description="Plan an event: when (`start`, or `afterPlan` / `afterEvent` + `offsetDays`), what, on which setup, by whom. `everyDays` + `count` plans a repeat"
)
class CreatePlannedEventInput:
    category: enums.EventCategory = enums.EventCategory.PROCEDURE
    protocol: strawberry.ID | None = strawberry.field(
        default=None, description="A procedure's: the recipe it will follow"
    )
    name: str | None = None
    start: datetime.datetime | None = None
    end: datetime.datetime | None = None
    parameters: strawberry.scalars.JSON | None = None
    setup: strawberry.ID | None = None
    assignee: strawberry.ID | None = None
    project: strawberry.ID | None = None
    note: str | None = None
    participants: list[PlannedParticipantInput] | None = None
    after_plan: strawberry.ID | None = None
    after_event: strawberry.ID | None = None
    offset_days: float | None = strawberry.field(
        default=None,
        description="Days after what it follows: P60 is 60 after the birth",
    )
    every_days: float | None = strawberry.field(
        default=None, description="A repeat: days between its plans"
    )
    count: int = strawberry.field(default=1, description="A repeat: how many plans")


def create_planned_event(
    info: Info, input: CreatePlannedEventInput
) -> list[types.PlannedEvent]:
    plans = planning.create_plans(
        info,
        planning.PlanSpec(
            category=input.category.value,
            protocol=input.protocol,
            name=input.name,
            start=input.start,
            end=input.end,
            parameters=cast(dict, input.parameters or {}),
            setup=input.setup,
            assignee=input.assignee,
            project=input.project,
            note=input.note,
            participants=_planned(input.participants or []),
            after_plan=input.after_plan,
            after_event=input.after_event,
            offset=_days(input.offset_days),
        ),
        every=_days(input.every_days),
        count=input.count,
    )
    return cast(list[types.PlannedEvent], plans)


@strawberry.input(
    description="Edit an open plan: what it leaves out stays; moving it moves the plans after it"
)
class UpdatePlannedEventInput:
    id: strawberry.ID
    name: str | None = strawberry.UNSET
    start: datetime.datetime | None = strawberry.UNSET
    end: datetime.datetime | None = strawberry.UNSET
    parameters: strawberry.scalars.JSON | None = strawberry.UNSET
    setup: strawberry.ID | None = strawberry.UNSET
    assignee: strawberry.ID | None = strawberry.UNSET
    note: str | None = strawberry.UNSET
    offset_days: float | None = strawberry.UNSET
    participants: list[PlannedParticipantInput] | None = strawberry.UNSET
    after_plan: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="Follow another plan from now on; null, follow nothing",
    )


def update_planned_event(
    info: Info, input: UpdatePlannedEventInput
) -> types.PlannedEvent:
    with transaction.atomic():
        if input.after_plan is not strawberry.UNSET:
            planning.set_after(info, input.id, input.after_plan)
        plan = planning.update_plan(
            info,
            input.id,
            name=_kept(input.name),
            start=_kept(input.start),
            end=_kept(input.end),
            parameters=cast(dict, _kept(input.parameters, {})),
            setup=_kept(input.setup),
            assignee=_kept(input.assignee),
            note=_kept(input.note),
            offset=logic.KEEP
            if input.offset_days is strawberry.UNSET
            else _days(input.offset_days),
            participants=logic.KEEP
            if input.participants is strawberry.UNSET
            else _planned(input.participants or []),
        )
    return cast(types.PlannedEvent, plan)


@strawberry.input(
    description="Skip or cancel a plan (with why), or open it again. Done is recording its event with `plan`"
)
class SetPlannedEventStatusInput:
    id: strawberry.ID
    status: enums.PlanStatus
    reason: str | None = None


def set_planned_event_status(
    info: Info, input: SetPlannedEventStatusInput
) -> types.PlannedEvent:
    plan = planning.set_status(info, input.id, input.status.value, input.reason)
    return cast(types.PlannedEvent, plan)


@strawberry.input(
    description="Delete a plan; the plans after it keep their times and follow nothing"
)
class DeletePlannedEventInput:
    id: strawberry.ID


def delete_planned_event(info: Info, input: DeletePlannedEventInput) -> strawberry.ID:
    plan = get_for_org(models.PlannedEvent, info, pk=input.id)
    assert_app_may_delete(info, plan)
    planning.delete_plan(info, input.id)
    return input.id


@strawberry.input(
    description="Who or what a step involves: `subject` (the entity the schedule is applied to), or `kind` + `count` still to be made"
)
class ScheduleStepParticipantInput:
    role: str
    subject: bool = False
    kind: strawberry.ID | None = None
    count: int = 1


@strawberry.input(description="One step of a schedule")
class ScheduleStepInput:
    key: str = strawberry.field(description="What later steps' `after` names it by")
    category: enums.EventCategory = enums.EventCategory.PROCEDURE
    protocol: strawberry.ID | None = None
    name: str | None = None
    after: str | None = strawberry.field(
        default=None,
        description="An earlier step's key; null, the anchor (the start, or the event the entity was made by)",
    )
    offset_days: float = strawberry.field(
        default=0, description="Days after what it follows"
    )
    setup: strawberry.ID | None = None
    parameters: strawberry.scalars.JSON | None = None
    participants: list[ScheduleStepParticipantInput] | None = None


def _steps(items: list[ScheduleStepInput]) -> list[dict]:
    return [
        {
            "key": s.key,
            "category": s.category.value,
            "protocol": s.protocol,
            "name": s.name,
            "after": s.after,
            "offset_days": s.offset_days,
            "setup": s.setup,
            "parameters": s.parameters or {},
            "participants": [
                {"role": p.role, "subject": p.subject, "kind": p.kind, "count": p.count}
                for p in s.participants or []
            ],
        }
        for s in items
    ]


@strawberry.input(
    description="A reusable experiment timeline: perfuse at P60, section a day later, image two days after"
)
class CreateScheduleTemplateInput:
    name: str
    description: str | None = None
    steps: list[ScheduleStepInput]


def create_schedule_template(
    info: Info, input: CreateScheduleTemplateInput
) -> types.ScheduleTemplate:
    ctx = CreationContext.from_info(info)
    name = input.name.strip()
    if not name:
        raise ValueError("Name the schedule")
    template = models.ScheduleTemplate.objects.create(
        organization=ctx.organization,
        name=name,
        description=(input.description or "").strip() or None,
        steps=planning.check_steps(info, _steps(input.steps)),
        creator=ctx.user,
    )
    return cast(types.ScheduleTemplate, template)


@strawberry.input(description="Edit a schedule; plans made from it stay as they are")
class UpdateScheduleTemplateInput:
    id: strawberry.ID
    name: str | None = None
    description: str | None = None
    steps: list[ScheduleStepInput] | None = None


def update_schedule_template(
    info: Info, input: UpdateScheduleTemplateInput
) -> types.ScheduleTemplate:
    template = get_for_org(models.ScheduleTemplate, info, pk=input.id)
    if input.name is not None and input.name.strip():
        template.name = input.name.strip()
    if input.description is not None:
        template.description = input.description.strip() or None
    if input.steps is not None:
        template.steps = planning.check_steps(info, _steps(input.steps))
    template.save()
    return cast(types.ScheduleTemplate, template)


@strawberry.input(description="Delete a schedule; plans made from it stay")
class DeleteScheduleTemplateInput:
    id: strawberry.ID


def delete_schedule_template(
    info: Info, input: DeleteScheduleTemplateInput
) -> strawberry.ID:
    template = get_for_org(models.ScheduleTemplate, info, pk=input.id)
    assert_app_may_delete(info, template)
    template.delete()
    return input.id


@strawberry.input(
    description="Plan a schedule for entities: from `start`, or (left out) from the event each was made by, its birth"
)
class ApplyScheduleInput:
    template: strawberry.ID
    entities: list[strawberry.ID]
    start: datetime.datetime | None = None
    assignee: strawberry.ID | None = None
    project: strawberry.ID | None = None


def apply_schedule(info: Info, input: ApplyScheduleInput) -> list[types.PlannedEvent]:
    plans = planning.apply_schedule(
        info,
        input.template,
        list(input.entities),
        start=input.start,
        assignee=input.assignee,
        project=input.project,
    )
    return cast(list[types.PlannedEvent], plans)


@strawberry.input(description="An amount: a number in a unit")
class AmountInput:
    value: float
    unit: str = strawberry.field(description="µl, mg, count")


@strawberry.input(
    description="What someone found of a counted entity: later uses draw from it"
)
class RecordStockCheckInput:
    entity: strawberry.ID
    amount: AmountInput
    at: datetime.datetime | None = strawberry.field(
        default=None, description="When it was looked at; unset, now"
    )
    note: str | None = None


def record_stock_check(info: Info, input: RecordStockCheckInput) -> types.StockCheck:
    entity = get_for_org(models.Entity, info, pk=input.entity)
    check = stock_logic.record_check(
        entity,
        (input.amount.value, input.amount.unit),
        at=input.at or timezone.now(),
        note=input.note,
        creator=CreationContext.from_info(info).user,
    )
    return cast(types.StockCheck, check)


@strawberry.input(description="Delete a stock check: the estimate falls back")
class DeleteStockCheckInput:
    id: strawberry.ID


def delete_stock_check(info: Info, input: DeleteStockCheckInput) -> strawberry.ID:
    check = get_for_org(models.StockCheck, info, pk=input.id)
    assert_app_may_delete(info, check)
    check.delete()
    return input.id


# --- projects -------------------------------------------------------------------------------


@strawberry.input(description="A project, with the entities it starts with")
class CreateProjectInput:
    name: str
    description: str | None = None
    entities: list[strawberry.ID] | None = None


def create_project(info: Info, input: CreateProjectInput) -> types.Project:
    ctx = CreationContext.from_info(info)
    with transaction.atomic():
        project = models.Project.objects.create(
            organization=ctx.organization,
            name=input.name,
            description=input.description,
            creator=ctx.user,
        )
        if input.entities:
            logic.change_members(
                info, str(project.pk), list(map(str, input.entities)), add=True
            )
    return cast(types.Project, project)


@strawberry.input(description="Rename or redescribe a project")
class UpdateProjectInput:
    id: strawberry.ID
    name: str | None = None
    description: str | None = None


def update_project(info: Info, input: UpdateProjectInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.id)
    if input.name is not None:
        project.name = input.name
    if input.description is not None:
        project.description = input.description
    project.save()
    return cast(types.Project, project)


@strawberry.input(description="Entities to add to a project, or take out of it")
class ProjectMembersInput:
    project: strawberry.ID
    entities: list[strawberry.ID]


def add_to_project(info: Info, input: ProjectMembersInput) -> types.Project:
    return cast(
        types.Project,
        logic.change_members(
            info, str(input.project), list(map(str, input.entities)), add=True
        ),
    )


def remove_from_project(info: Info, input: ProjectMembersInput) -> types.Project:
    return cast(
        types.Project,
        logic.change_members(
            info, str(input.project), list(map(str, input.entities)), add=False
        ),
    )


@strawberry.input(description="Pin a project to your home, or unpin it")
class PinProjectInput:
    id: strawberry.ID
    pin: bool = strawberry.field(description="True to pin, false to unpin")


def pin_project(info: Info, input: PinProjectInput) -> types.Project:
    project = get_for_org(models.Project, info, pk=input.id)
    user = info.context.request.user.id
    if input.pin:
        project.pinned_by.add(user)
    else:
        project.pinned_by.remove(user)
    return cast(types.Project, project)


@strawberry.input(description="Pin a kind to your home, or unpin it")
class PinEntityKindInput:
    id: strawberry.ID
    pin: bool = strawberry.field(description="True to pin, false to unpin")


def pin_entity_kind(info: Info, input: PinEntityKindInput) -> types.EntityKind:
    kind = get_for_org(models.EntityKind, info, pk=input.id)
    user = info.context.request.user.id
    if input.pin:
        kind.pinned_by.add(user)
    else:
        kind.pinned_by.remove(user)
    return cast(types.EntityKind, kind)


@strawberry.input(description="Delete a project; its entities stay")
class DeleteProjectInput:
    id: strawberry.ID


def delete_project(info: Info, input: DeleteProjectInput) -> strawberry.ID:
    project = get_for_org(models.Project, info, pk=input.id)
    assert_app_may_delete(info, project)
    project.delete()
    return input.id


class UpdateProtocolInputModel(BaseModel):
    id: str
    name: str | None = None
    description: str | None = None
    document: list | None = None
    roles: list[RoleModel] | None = None
    parameters: list[ParameterModel] | None = None
    action: str | None = None
    change: str | None = None
    symbol: str | None = None
    setup_need: SetupNeedModel | None = None
    needs_no_setup: bool = False
    duration_minutes: float | None = Field(default=None, ge=0)
    thing_slots: list[ThingSlotModel] | None = None


@prose_errors
@kante.pydantic_input(
    UpdateProtocolInputModel,
    description="Edit a protocol: the save is its next version; recorded events keep the version they followed",
)
class UpdateProtocolInput:
    id: strawberry.ID
    name: str | None = None
    description: str | None = None
    document: KursivLike | None = None
    roles: list[RoleInput] | None = None
    parameters: list[ParameterInput] | None = None
    action: str | None = None
    change: str | None = strawberry.field(
        default=None, description="What changed, in a few words: kept with the version"
    )
    symbol: str | None = strawberry.field(
        default=None,
        description='What it is drawn as: a LOGO blok in BSX; "" takes it away. A look, so no new version',
    )
    setup_need: SetupNeedInput | None = strawberry.field(
        default=None, description="The setup it runs on, replacing the one it named"
    )
    needs_no_setup: bool = strawberry.field(
        default=False, description="It runs on no setup: drop its setup need"
    )
    duration_minutes: float | None = strawberry.field(
        default=None, description="How long it takes; 0 drops it"
    )
    thing_slots: list[ThingSlotInput] | None = strawberry.field(
        default=None, description="The things a plan of it binds, replacing its slots"
    )


def _minutes(value: float | None) -> datetime.timedelta | None:
    return None if value is None else datetime.timedelta(minutes=value)


def _setup_edits(
    model: UpdateProtocolInputModel,
) -> tuple[dict | None, datetime.timedelta | None]:
    """The setup need and duration an update changes; ``logic.KEEP`` for what it leaves out."""
    if model.needs_no_setup and model.setup_need is not None:
        raise ValueError("Give a `setupNeed` or `needsNoSetup`, not both")
    setup_need = logic.KEEP
    if model.needs_no_setup:
        setup_need = None
    elif model.setup_need is not None:
        setup_need = model.setup_need.model_dump()
    duration = logic.KEEP
    if model.duration_minutes is not None:
        duration = _minutes(model.duration_minutes or None)
    return setup_need, duration


def update_protocol(info: Info, input: UpdateProtocolInput) -> types.Protocol:
    model = input.to_pydantic()
    setup_need, duration = _setup_edits(model)

    def dumped(items: list | None) -> list[dict] | None:
        return (
            None
            if items is None
            else [i.model_dump(mode="json", exclude_none=True) for i in items]
        )

    protocol = logic.update_protocol(
        info,
        model.id,
        name=model.name,
        description=model.description,
        document=model.document,
        roles=dumped(model.roles),
        parameters=dumped(model.parameters),
        action=model.action,
        change=model.change,
        setup_need=setup_need,
        duration=duration,
        thing_slots=(
            [t.model_dump() for t in model.thing_slots]
            if model.thing_slots is not None
            else None
        ),
    )
    if model.symbol is not None:
        symbols.set_protocol_symbol(protocol, model.symbol or None)
    return cast(types.Protocol, protocol)


# --- measurements ---------------------------------------------------------------------------


@strawberry.input(description="One piece of acquired data, and of what")
class MeasuredInput:
    source: MentionSourceInput = strawberry.field(
        description="The data: an anchor (a dataset, or a channel of it) or a scalar; acquired, never computed"
    )
    entity: strawberry.ID = strawberry.field(
        description="What it was taken of: a SPECIMEN"
    )
    feature: str = strawberry.field(
        default="general",
        description="Which feature of it the data is about: `general` (the whole thing), `soma`",
    )


# --- events ---------------------------------------------------------------------------------


@strawberry.input(
    description="One thing that happened: a procedure (`protocol`, `participants`), a measurement (`measured`), or an occurrence (`name`, `participants`)"
)
class RecordEventInput:
    category: enums.EventCategory = strawberry.field(
        default=enums.EventCategory.PROCEDURE,
        description="PROCEDURE (default), MEASUREMENT or OCCURRENCE",
    )
    protocol: strawberry.ID | None = strawberry.field(
        default=None,
        description="The recipe it followed: required for a procedure, refused for an occurrence; `parameters` are checked against it",
    )
    name: str | None = strawberry.field(
        default=None,
        description="What it was: Head CT, Death (required for an occurrence; else its protocol's name)",
    )
    start: datetime.datetime | None = strawberry.field(
        default=None,
        description="When it began; left out, a measurement spans when its data was recorded, anything else is unknown",
    )
    end: datetime.datetime | None = strawberry.UNSET
    parameters: strawberry.scalars.JSON | None = None
    participants: list[ParticipantInput] | None = strawberry.field(
        default=None,
        description="Who took part (never in a measurement). An occurrence's participants name their own roles: OUT when new (a litter), else THROUGH; what it brought out is made from what went through it unless `madeFrom` says otherwise",
    )
    measured: list[MeasuredInput] | None = strawberry.field(
        default=None, description="(MEASUREMENT) The data it acquired, and of what"
    )
    note: str | None = None
    plan: strawberry.ID | None = strawberry.field(
        default=None,
        description="The plan it does: linked, set DONE, and the plans after it moved to its time",
    )
    setup: strawberry.ID | None = strawberry.field(
        default=None,
        description="The machine it happened on (a setup). Left out, a measurement takes the one its data's instrument is a revision of; another is refused",
    )


def record_event(info: Info, input: RecordEventInput) -> types.Event:
    event = logic.record_event(
        info,
        category=input.category.value,
        protocol=input.protocol,
        name=input.name,
        start=input.start,
        end=_kept(input.end),
        parameters=cast(dict | None, input.parameters),
        participants=_participant_specs(input.participants or []),
        measured=[
            logic.MeasuredSpec(
                source=item.source.spec(),
                entity=str(item.entity),
                feature=item.feature,
            )
            for item in input.measured or []
        ],
        note=input.note,
        setup=input.setup,
        plan=input.plan,
    )
    return cast(types.Event, event)


@strawberry.input(
    description="Edit an event: what it leaves out stays, null clears; `participants` replaces the list; a measurement's data stays filed under it"
)
class UpdateEventInput:
    id: strawberry.ID
    revision: int | None = strawberry.field(
        default=None,
        description="The revision you read: refused if someone edited it since",
    )
    start: datetime.datetime | None = strawberry.UNSET
    end: datetime.datetime | None = strawberry.UNSET
    name: str | None = strawberry.UNSET
    protocol: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="(MEASUREMENT) another recipe, followed as it is today; null, none",
    )
    parameters: strawberry.scalars.JSON | None = strawberry.UNSET
    participants: list[ParticipantInput] | None = strawberry.UNSET
    note: str | None = strawberry.UNSET
    setup: strawberry.ID | None = strawberry.field(
        default=strawberry.UNSET,
        description="The machine it happened on; null, none. A measurement's must be its data's",
    )
    plan: strawberry.ID | None = strawberry.field(
        default=None,
        description="The plan it did, linked afterwards: an uploaded measurement that was planned",
    )


def update_event(info: Info, input: UpdateEventInput) -> types.Event:
    event = logic.update_event(
        info,
        input.id,
        revision=input.revision,
        start=_kept(input.start),
        end=_kept(input.end),
        name=_kept(input.name),
        protocol=_kept(input.protocol),
        parameters=cast(dict, _kept(input.parameters, {})),
        participants=logic.KEEP
        if input.participants is strawberry.UNSET
        else _participant_specs(input.participants or []),
        note=_kept(input.note),
        setup=_kept(input.setup),
        plan=input.plan,
    )
    return cast(types.Event, event)


@strawberry.input(
    description="Delete an event, its participations and the mentions filing data under it; its history keeps it"
)
class DeleteEventInput:
    id: strawberry.ID


def delete_event(info: Info, input: DeleteEventInput) -> strawberry.ID:
    event = get_for_org(models.Event, info, pk=input.id)
    assert_app_may_delete(info, event)
    logic.delete_event(info, input.id)
    return input.id
