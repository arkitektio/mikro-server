from typing import Any, cast

import strawberry
from arkitekt_spec import vouch as spec
from authentikate.models import Organization
from django.db import transaction
from kante.types import Info
from strawberry.scalars import JSON

from core import enums, models
from core.base_models import SliceInputModel
from core.creation import CreationContext
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import derivation_key, vouch
from core.logic import lineage as walks
from core.logic.organization import organization_row
from core.queries.vouch import roots_of
from core.scoping import get_for_org
from core.types.lineage import LineageRootInput
from core.types.vouch import (
    ImportedEntry,
    ImportOutcome,
    ImportReport,
    LineageExport,
    LineageImport,
    TrustedHub,
)

from .array_dataset import (
    CreateDatasetInputModel,
    CreateDerivedDatasetInputModel,
    _create_array_dataset,  # pyright: ignore[reportPrivateUsage]
)


@strawberry.input(description="What to sign: the lineage of some roots")
class ExportLineageInput:
    roots: list[LineageRootInput] = strawberry.field(
        description="The nodes to export, with everything they were made from"
    )
    down: int = strawberry.field(
        default=walks.MAX_DEPTH,
        description="How many hops of what was made from them to include",
    )
    up: int | None = strawberry.field(
        default=None,
        description="Ancestors more than this many hops above a root go out as stubs: named by digest, not disclosed. Null discloses all",
    )


def export_lineage(info: Info, input: ExportLineageInput) -> LineageExport:
    exported = vouch.export(
        roots_of(info, input.roots),
        organization=organization_row(info.context.request.organization),
        down=input.down,
        up=input.up,
    )
    return cast("LineageExport", exported)


@strawberry.input(
    description="A hub to believe: its id and its keys, as its coord publishes them"
)
class TrustHubInput:
    hub: str = strawberry.field(description="The hub's id, as its exports name it")
    name: str = strawberry.field(description="What to call it")
    keys: JSON = strawberry.field(
        description="Its keys as a JWKS (`{keys: [...]}`), fetched from the hub itself, not from a bundle"
    )


def trust_hub(info: Info, input: TrustHubInput) -> TrustedHub:
    """Pin a hub's keys, replacing those pinned for it before."""
    keys = cast("dict[str, Any]", input.keys)
    if not spec.ed25519_verifiers(keys):
        raise ValueError("No Ed25519 key in these keys")
    hub, _ = models.TrustedHub.objects.update_or_create(
        organization=organization_row(info.context.request.organization),
        hub=input.hub,
        defaults={"name": input.name, "keys": keys},
    )
    return cast("TrustedHub", hub)


def untrust_hub(info: Info, id: strawberry.ID) -> strawberry.ID:
    get_for_org(models.TrustedHub, info, id=id).delete()
    return id


@strawberry.input(
    description="Bytes uploaded for a bundle: which store holds which payload"
)
class ImportStoreInput:
    payload: str = strawberry.field(
        description="A byte digest a node of the bundle names (`<algorithm>:<hex>`)"
    )
    store: strawberry.ID = strawberry.field(
        description="The store uploaded for it. Its own digest must be this one"
    )


@strawberry.input(
    description="A signed bundle to take in, and the bytes uploaded for it"
)
class CommitImportInput:
    envelope: JSON = strawberry.field(
        description="The bundle's DSSE envelope (its `lineage.dsse.json`)"
    )
    stores: list[ImportStoreInput] = strawberry.field(
        default_factory=list,
        description="The stores holding the bytes of the nodes to make. A node whose bytes are not supplied is skipped",
    )


def commit_import(info: Info, input: CommitImportInput) -> ImportReport:
    """Make what a trusted bundle states and this organization does not hold yet.

    Only array datasets of one level, made from nothing or from other array datasets, for
    now: everything else is skipped with its reason. A node made here must come out with the
    digest that was signed, or nothing is imported.
    """
    organization = organization_row(info.context.request.organization)
    envelope = cast("dict[str, Any]", input.envelope)
    plan = vouch.plan_import(envelope, organization=organization)
    signed = plan.manifest
    supplied = {given.payload: str(given.store) for given in input.stores}

    with transaction.atomic():
        bundle, _ = models.LineageImport.objects.get_or_create(
            organization=organization,
            digest=signed.digest(),
            defaults={
                "hub": plan.hub,
                "issuer": signed.issuer.model_dump(mode="json"),
                "keyid": plan.signer,
                "envelope": envelope,
            },
        )
        #: Where each node of the bundle is here, by its signed digest.
        local: dict[str, tuple[str, int]] = {}
        made: dict[str, spec.Node] = {}
        reports: dict[str, ImportedEntry] = {}
        waiting = list(zip(plan.entries, signed.entries, strict=True))
        listed = {entry.digest for entry in signed.entries}
        while waiting:
            ready = [
                pair
                for pair in waiting
                if pair[1].node is None
                or all(
                    parent.digest in reports or parent.digest not in listed
                    for parent in pair[1].node.parents
                )
            ]
            if not ready:
                raise spec.VouchError("The bundle's nodes name each other in a circle")
            for planned, entry in ready:
                report = ImportedEntry(
                    digest=entry.digest,
                    outcome=ImportOutcome.SKIPPED,
                    node=None,
                    name=planned.name,
                    reason=None,
                )
                reports[entry.digest] = report
                if entry.node is None:
                    report.outcome = ImportOutcome.STUB
                elif planned.state == vouch.HELD:
                    kind, pk = min(
                        (key.split(":")[0], int(key.split(":")[1]))
                        for key in planned.held
                    )
                    local[entry.digest] = (kind, pk)
                    report.outcome = ImportOutcome.HELD
                    report.node = strawberry.ID(f"{kind}:{pk}")
                else:
                    try:
                        with transaction.atomic():
                            pk = _make(info, planned, entry.node, local, supplied)
                    except vouch.NotImportable as error:
                        report.reason = str(error)
                        continue
                    local[entry.digest] = ("dataset", pk)
                    made[entry.digest] = entry.node
                    report.outcome = ImportOutcome.CREATED
                    report.node = strawberry.ID(f"dataset:{pk}")
            waiting = [pair for pair in waiting if pair[1].digest not in reports]

        models.Attestation.objects.bulk_create(
            models.Attestation(
                organization=organization,
                node_kind=local[digest][0],
                node_pk=local[digest][1],
                digest=digest,
                statement=node.statement(),
                lineage_import=bundle,
                creator=info.context.request.user,
            )
            for digest, node in made.items()
        )
        _assert_as_signed(organization, local, made)

    return ImportReport(
        bundle=cast("LineageImport", bundle),
        entries=[reports[entry.digest] for entry in signed.entries],
    )


def _make(
    info: Info,
    planned: vouch.PlannedEntry,
    node: spec.Node,
    local: dict[str, tuple[str, int]],
    supplied: dict[str, str],
) -> int:
    """Create the array dataset a signed node states, on the store supplied for its bytes."""
    if planned.kind != "dataset":
        raise vouch.NotImportable(
            f"A {planned.kind or node.kind} is not importable yet"
        )
    if set(node.payloads) != {"level-0"}:
        raise vouch.NotImportable("A pyramid is not importable yet")
    payload = node.payloads["level-0"]
    if payload not in supplied:
        raise vouch.NotImportable("Its bytes were not supplied")
    store = get_for_org(models.ZarrStore, info, id=supplied[payload])
    if f"{store.digest_algorithm}:{store.digest}" != payload:
        raise vouch.NotImportable(
            "The store supplied for it holds other bytes, or is not hashed yet"
        )

    ctx = CreationContext.from_info(info)
    sources: list[dict[str, Any]] = []
    origins: set[str] = set()
    for parent in node.parents:
        at = local.get(parent.digest)
        if at is None:
            raise vouch.NotImportable("What it was made from is not here")
        said = parent.edge
        if at[0] != "dataset" or said.get("kind") != "DERIVATION":
            raise vouch.NotImportable(
                f"A {said.get('kind')} step from a {at[0]} is not importable yet"
            )
        lens = coordinate_system_logic.create_lens(
            models.ArrayDataset.objects.get(pk=at[1]),
            [SliceInputModel(**part) for part in said.get("slices") or []],
            ctx,
        )
        origins.add(said.get("origin") or enums.OriginChoices.COMPUTED.value)
        sources.append(
            {
                "kind": "LENS",
                "lens": str(lens.pk),
                "transform": vouch.transform_input(said.get("map")),
                "role": said.get("role"),
                "value_relation": said.get("values"),
            }
        )
    if len(origins) > 1:
        raise vouch.NotImportable("It is both computed and judged")
    # A source that claims no geometry may not come first.
    sources.sort(key=lambda source: source["transform"]["kind"] == "UNMAPPABLE")

    fields = node.fields
    shared = {
        "data": str(store.pk),
        "axes": [
            {"name": axis["name"], "type": axis["type"]} for axis in fields["axes"]
        ],
    }
    try:
        if not sources:
            root = CreateDatasetInputModel.model_validate(
                {**shared, "name": planned.name or "Imported"}
            )
            dataset = _create_array_dataset(
                info, root, name=root.name, key=fields.get("key", derivation_key.ROOT)
            )
        else:
            judged = origins == {enums.OriginChoices.JUDGED.value}
            derived = CreateDerivedDatasetInputModel.model_validate(
                {
                    **shared,
                    "key": fields["key"],
                    "judged_from" if judged else "derived_from": sources,
                }
            )
            dataset = _create_array_dataset(
                info,
                derived,
                name=planned.name
                or derivation_key.derived_name(info, derived.key, derived.derived_from),
                derived_from=derived.derived_from,
                key=derived.key,
                origin=derived.origin,
            )
    except (ValueError, KeyError) as error:
        raise vouch.NotImportable(f"It cannot be made here: {error}") from error
    return cast("models.ArrayDataset", dataset).pk


def _assert_as_signed(
    organization: Organization,
    local: dict[str, tuple[str, int]],
    made: dict[str, spec.Node],
) -> None:
    """Every node made must state what was signed: same fields, bytes, parents and steps."""
    if not made:
        return
    built = vouch.manifest(
        [local[digest] for digest in made], organization=organization, down=0
    )
    here = {(node.kind, node.pk): node for node in built.nodes}
    digests = {
        node.digest: digest
        for digest, key in local.items()
        if (node := here.get(key)) is not None and node.digest
    }
    for digest, node in made.items():
        if vouch.restated(here[local[digest]], node, digests) != digest:
            kind, pk = local[digest]
            raise spec.VouchError(
                f"{kind}:{pk} did not come out as it was signed. Nothing was imported"
            )
