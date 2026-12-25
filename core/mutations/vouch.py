import dataclasses
import datetime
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
from core.logic import instrument as instrument_logic
from core.logic import light_path as light_path_logic
from core.logic import lineage as walks
from core.logic import recording as recording_logic
from core.logic.organization import organization_row, user_row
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
from lightpath.objects.models import LightpathGraphModel
from recordkit.blocks import stored_block
from recordkit.claims import Claim
from recordkit.instrument import RecordedWith, is_stored

from .array_dataset import (
    CoordinateAnchorInputModel,
    CreateDatasetInputModel,
    CreateDerivedDatasetInputModel,
    _create_array_dataset,  # pyright: ignore[reportPrivateUsage]
    _get_or_create_anchor,  # pyright: ignore[reportPrivateUsage]
    _write_anchor_spokes,  # pyright: ignore[reportPrivateUsage]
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

    Array datasets made from nothing or from other array datasets, with the pyramid levels,
    anchors, recordings and instruments stated for them, for now: everything else is skipped with its
    reason. A node made here must come out with the digest that was signed, or nothing is imported.
    """
    organization = organization_row(info.context.request.organization)
    envelope = cast("dict[str, Any]", input.envelope)

    with transaction.atomic():
        # Planned under the lock: a second import of the bundle sees what the first made.
        vouch.lock(organization)
        plan = vouch.plan_import(envelope, organization=organization)
        signed = plan.manifest
        taking = _Import(
            info=info,
            signed=signed,
            supplied={given.payload: str(given.store) for given in input.stores},
        )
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
        planned = {entry.digest: entry for entry in plan.entries}
        reports: dict[str, ImportedEntry] = {}
        for entry in vouch.parents_first(signed):
            what = planned[entry.digest]
            report = ImportedEntry(
                digest=entry.digest,
                outcome=ImportOutcome.SKIPPED,
                node=None,
                name=what.name,
                reason=None,
            )
            reports[entry.digest] = report
            if entry.node is None:
                report.outcome = ImportOutcome.STUB
                continue
            if what.state == vouch.HELD:
                taking.local[entry.digest] = min(
                    (key.split(":")[0], int(key.split(":")[1])) for key in what.held
                )
                report.outcome = ImportOutcome.HELD
            else:
                # A level is made with its dataset, so it may be here already.
                if entry.digest not in taking.local:
                    try:
                        with transaction.atomic():
                            taking.make(what.kind, entry.digest, entry.node)
                    except vouch.NotImportable as error:
                        report.reason = str(error)
                        continue
                report.outcome = ImportOutcome.CREATED
            kind, pk = taking.local[entry.digest]
            report.node = strawberry.ID(f"{kind}:{pk}")

        models.Attestation.objects.bulk_create(
            models.Attestation(
                organization=organization,
                node_kind=taking.local[digest][0],
                node_pk=taking.local[digest][1],
                digest=digest,
                statement=node.statement(),
                lineage_import=bundle,
                creator=info.context.request.user,
            )
            for digest, node in taking.made.items()
        )
        _assert_as_signed(organization, taking.local, taking.made)

    return ImportReport(
        bundle=cast("LineageImport", bundle),
        entries=[reports[entry.digest] for entry in signed.entries],
    )


@dataclasses.dataclass
class _Import:
    """One import under way: where each node of the bundle is here, and what this import made."""

    info: Info
    signed: spec.Manifest
    #: The store uploaded for each payload digest.
    supplied: dict[str, str]
    #: Where each node of the bundle is here, by its signed digest.
    local: dict[str, tuple[str, int]] = dataclasses.field(default_factory=dict)
    made: dict[str, spec.Node] = dataclasses.field(default_factory=dict)

    def make(self, kind: str | None, digest: str, node: spec.Node) -> None:
        if kind == "dataset":
            self._dataset(digest, node)
        elif kind == vouch.INSTRUMENT:
            self._instrument(digest, node)
        elif kind == vouch.ANCHOR:
            self._anchor(digest, node)
        elif kind == vouch.RECORDING:
            self._recording(digest, node)
        elif kind == vouch.LEVEL:
            raise vouch.NotImportable(
                "A level is made with its dataset: that was already here, or the level's bytes were not supplied"
            )
        else:
            raise vouch.NotImportable(f"A {kind or node.kind} is not importable yet")

    def _took(self, kind: str, pk: int, digest: str, node: spec.Node) -> None:
        self.local[digest] = (kind, pk)
        self.made[digest] = node

    def _store(self, payload: str) -> models.ZarrStore:
        """The store supplied for a payload, if its own digest is that payload."""
        if payload not in self.supplied:
            raise vouch.NotImportable("Its bytes were not supplied")
        store = get_for_org(models.ZarrStore, self.info, id=self.supplied[payload])
        if f"{store.digest_algorithm}:{store.digest}" != payload:
            raise vouch.NotImportable(
                "The store supplied for it holds other bytes, or is not hashed yet"
            )
        return store

    def _levels(self, digest: str) -> list[tuple[str, spec.Node, dict[str, Any]]]:
        """The levels stated for a dataset whose bytes were supplied, each as a scale input."""
        found: list[tuple[str, spec.Node, dict[str, Any]]] = []
        for entry in self.signed.entries:
            node = entry.node
            if node is None or node.kind != vouch.EXTRAS[vouch.LEVEL]:
                continue
            edge = next((p.edge for p in node.parents if p.digest == digest), None)
            payload = node.payloads.get("store")
            if edge is None or payload not in self.supplied:
                continue
            said = {
                "level": node.fields["level"],
                "array": str(self._store(payload or "").pk),
                "scale_method": edge.get("method"),
                **vouch.level_stated(edge.get("map")),
            }
            found.append((entry.digest, node, said))
        return found

    def _dataset(self, digest: str, node: spec.Node) -> None:
        """Create the array dataset a signed node states, on the store supplied for its bytes."""
        info = self.info
        if set(node.payloads) != {"level-0"}:
            raise vouch.NotImportable(
                "It was signed before levels were nodes of their own"
            )
        store = self._store(node.payloads["level-0"])
        levels = self._levels(digest)

        ctx = CreationContext.from_info(info)
        stated: list[tuple[bool, dict[str, Any]]] = []
        origins: set[str] = set()
        for parent in node.parents:
            at = self.local.get(parent.digest)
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
            stated.append(
                (
                    not said.get("primary"),
                    {
                        "kind": "LENS",
                        "lens": str(lens.pk),
                        "transform": vouch.transform_input(said.get("map")),
                        "role": said.get("role"),
                        "value_relation": said.get("values"),
                    },
                )
            )
        if len(origins) > 1:
            raise vouch.NotImportable("It is both computed and judged")
        # The primary source first: it files and names the result.
        stated.sort(key=lambda source: source[0])
        sources = [source for _, source in stated]

        fields = node.fields
        name = self._name(digest)
        shared = {
            "data": str(store.pk),
            "scales": [said for _, _, said in levels],
            "axes": [
                {"name": axis["name"], "type": axis["type"]} for axis in fields["axes"]
            ],
        }
        try:
            if not sources:
                root = CreateDatasetInputModel.model_validate(
                    {**shared, "name": name or "Imported"}
                )
                dataset = _create_array_dataset(
                    info,
                    root,
                    name=root.name,
                    key=fields.get("key", derivation_key.ROOT),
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
                    name=name
                    or derivation_key.derived_name(
                        info, derived.key, derived.derived_from
                    ),
                    derived_from=derived.derived_from,
                    key=derived.key,
                    origin=derived.origin,
                )
        except (ValueError, KeyError) as error:
            raise vouch.NotImportable(f"It cannot be made here: {error}") from error
        pk = cast("models.ArrayDataset", dataset).pk
        self._took("dataset", pk, digest, node)
        arrays = dict(
            models.DataArray.objects.filter(dataset_id=pk).values_list("level", "id")
        )
        for level_digest, level, said in levels:
            self._took(vouch.LEVEL, arrays[said["level"]], level_digest, level)

    def _labels(self, digest: str) -> dict[str, Any]:
        return next(e for e in self.signed.entries if e.digest == digest).labels

    def _name(self, digest: str) -> str | None:
        name = self._labels(digest).get("name")
        return name if isinstance(name, str) else None

    def _instrument(self, digest: str, node: spec.Node) -> None:
        """Store an instrument by its content: its ref must be the one that was signed."""
        info = self.info
        organization = organization_row(info.context.request.organization)
        creator = user_row(info.context.request.user)
        fields = node.fields
        try:
            modality = enums.InstrumentModality(fields["modality"])
            light_path_logic.import_parts(
                organization, self._labels(digest).get("parts") or []
            )
            if is_stored(fields["graph"]):
                instrument = light_path_logic.import_instrument(
                    organization, fields["graph"], creator
                )
            elif modality == enums.InstrumentModality.OPTICAL:
                graph = fields["graph"]
                if light_path_logic.KEY in graph:
                    instrument = light_path_logic.import_content(
                        organization, graph, creator
                    )
                else:
                    instrument = instrument_logic.ensure_instrument(
                        organization, LightpathGraphModel(**graph), creator
                    )
            else:
                instrument = instrument_logic.ensure_device_instrument(
                    organization,
                    modality,
                    instrument_logic.device_graph(modality, fields["graph"]),
                    creator,
                )
        except (ValueError, KeyError) as error:
            raise vouch.NotImportable(f"It cannot be made here: {error}") from error
        if instrument.ref != fields.get("ref"):
            raise vouch.NotImportable("Its content does not come out as its ref here")
        self._took(vouch.INSTRUMENT, instrument.pk, digest, node)

    def _anchor(self, digest: str, node: spec.Node) -> None:
        """Pin the recorded facts a signed anchor states onto a dataset this import made."""
        owner = next((p for p in node.parents if p.edge.get("kind") == "ANCHOR"), None)
        at = self.local.get(owner.digest) if owner else None
        if owner is None or at is None:
            raise vouch.NotImportable("What it describes is not here")
        if owner.digest not in self.made or at[0] != "dataset":
            raise vouch.NotImportable(
                "What it describes was already here: its metadata is left as it is"
            )
        if any(parent.digest not in self.local for parent in node.parents):
            raise vouch.NotImportable("An instrument it names is not here")

        fields = dict(node.fields)
        coordinates = fields.pop("coordinates", None) or {}
        said: dict[str, Any] = {
            "axis_anchors": [
                {"axis": axis, "value": value} for axis, value in coordinates.items()
            ]
        }
        for name, value in fields.items():
            if name not in vouch.SPOKES:
                raise vouch.NotImportable(f"It states {name}, which is not known here")
            said[name] = vouch.SPOKES[name][2](value)
        dataset = models.ArrayDataset.objects.get(pk=at[1])
        try:
            model = CoordinateAnchorInputModel.model_validate(said)
            anchor = _get_or_create_anchor(dataset, model.axis_anchors)
            _write_anchor_spokes(
                anchor, model, axis_specs=dataset.axis_specs, imported=True
            )
        except ValueError as error:
            raise vouch.NotImportable(f"It cannot be made here: {error}") from error
        for name in vouch.STATES:
            if name in fields:
                # Checked above, kept as signed: a state from an older release lacks the
                # fields this one would fill in.
                rows = vouch.SPOKES[name][0]._default_manager.filter(anchor=anchor)
                rows.update(state=fields[name])
        self._took(vouch.ANCHOR, anchor.pk, digest, node)

    def _recording(self, digest: str, node: spec.Node) -> None:
        """Say how a dataset this import made was recorded, as it was signed."""
        steps = {
            parent.edge.get("name") or parent.edge.get("kind"): parent.digest
            for parent in node.parents
        }
        owner = steps.pop("RECORDING", "")
        at = self.local.get(owner)
        if at is None:
            raise vouch.NotImportable("What was recorded is not here")
        if owner not in self.made or at[0] != "dataset":
            raise vouch.NotImportable(
                "What was recorded was already here: what is said of it is left as it is"
            )
        if any(parent not in self.local for parent in steps.values()):
            raise vouch.NotImportable(
                "Its instrument, or a dataset it reads values from, is not here"
            )
        here = {name: str(self.local[parent][1]) for name, parent in steps.items()}
        instrument = here.pop("INSTRUMENT", None)
        dataset = models.ArrayDataset.objects.get(pk=at[1])
        try:
            said = {
                name: vouch.with_lookups(node.fields[name], here.__getitem__)
                for name in ("root", "stated")
                if name in node.fields
            }
            times = {
                name: datetime.datetime.fromisoformat(node.fields[name])
                for name in ("started_at", "ended_at")
                if name in node.fields
            }
            recording_logic.record(
                dataset.organization,
                dataset,
                recorded_with=RecordedWith(instrument=instrument)
                if instrument
                else None,
                recording=stored_block(said["root"]) if "root" in said else None,
                stated=[Claim.model_validate(claim) for claim in said["stated"]]
                if "stated" in said
                else None,
                **times,
            )
        except (ValueError, KeyError) as error:
            raise vouch.NotImportable(f"It cannot be made here: {error}") from error
        rows = models.Recording.objects.filter(dataset=dataset)
        # Checked above, kept as signed, as an anchor's states are.
        rows.update(**said)
        self._took(vouch.RECORDING, rows.get().pk, digest, node)


def _assert_as_signed(
    organization: Organization,
    local: dict[str, tuple[str, int]],
    made: dict[str, spec.Node],
) -> None:
    """Every node made must state what was signed: same fields, bytes, parents and steps."""
    roots = [local[digest] for digest in made if local[digest][0] == "dataset"]
    if not roots:
        return
    built = vouch.manifest(roots, organization=organization, down=0, by_key=True)
    stated = {(node.kind, node.pk): node.statement for node in built.nodes}
    here = {digest: {f"{kind}:{pk}"} for digest, (kind, pk) in local.items()}
    for digest, node in made.items():
        # An instrument no anchor made here names is not listed: its ref was its check.
        if local[digest][0] == vouch.INSTRUMENT and local[digest] not in stated:
            continue
        statement = stated.get(local[digest])
        if statement is None or not vouch.says_the_same(statement, node, here):
            kind, pk = local[digest]
            raise spec.VouchError(
                f"{kind}:{pk} did not come out as it was signed. Nothing was imported"
            )
