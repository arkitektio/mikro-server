"""The lineage manifest: every node of a walk as a vouch statement with its digest (RFC-16).

Nothing is stored and nothing is signed here. A node's digest covers its parents' digests, so
the walk always climbs to the roots, whatever is asked for downwards.

Not in a statement yet: anchors and their metadata, placements (registrations), an edge
that maps through another array, table columns. Drawing collections and shapes grow, so they wait for pinned revisions.
"""

import dataclasses
import datetime
from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from arkitekt_datalayer.models import DatalayerStore
from arkitekt_service import trust
from arkitekt_spec import vouch
from django.conf import settings
from django.db import transaction
from koherent.models import Task

from core import models
from core.logic import lineage as walks

if TYPE_CHECKING:
    from authentikate.models import Organization
    from django.db.models import Model

#: A node kind's structure identifier, as the statement names it.
IDENTIFIERS: dict[str, str] = {
    "dataset": "@mikro/arraydataset",
    "tabledataset": "@mikro/tabledataset",
    "sparsedataset": "@mikro/sparsedataset",
    "scalardataset": "@mikro/scalardataset",
    "meshcollection": "@mikro/meshcollection",
    "networkcollection": "@mikro/networkcollection",
    "fixture": "@mikro/fixture",
    walks.FILE: "@mikro/file",
}

#: The columns of a kind that never change once it is made. A name is not one of them.
FIELDS: dict[str, tuple[str, ...]] = {
    "dataset": ("key",),
    "tabledataset": ("key", "row_count"),
    "sparsedataset": ("key",),
    "scalardataset": ("key", "magnitude", "unit", "code"),
    "meshcollection": ("key", "grid", "encoding"),
    "networkcollection": ("key", "grid", "encoding"),
    "fixture": ("key", "bounds"),
    walks.FILE: ("size", "content_type"),
}

#: Kinds whose bytes hang off child rows: (child model, its FK to the node, what names a child).
PARTS: dict[str, tuple[type["Model"], str, str]] = {
    "dataset": (models.DataArray, "dataset_id", "level"),
    "sparsedataset": (models.SparseArray, "dataset_id", "indexed_axis"),
}

#: The edge kinds a node is made through. A judged-on edge is what was looked at, not a parent.
PARENT_EDGES = frozenset({"DERIVATION", "INGEST", "EXPORT"})

MAX_ROUNDS = 20


class ExportRefused(ValueError):
    """An export that cannot be signed: the message says what is missing."""


class ManifestError(ValueError):
    """A manifest that cannot be built: the walk was cut, or the lineage has a cycle."""


@dataclasses.dataclass
class ManifestNode:
    kind: str
    pk: int
    name: str
    depth: int
    #: None while a digest it rests on is owed, or its kind has no statement yet.
    digest: str | None = None
    statement: dict[str, Any] | None = None
    parents: list[tuple[str, int]] = dataclasses.field(default_factory=list)
    #: Why it cannot be exported as it stands. Empty when it can.
    problems: list[str] = dataclasses.field(default_factory=list)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.pk}"


@dataclasses.dataclass
class Manifest:
    roots: list[str]
    nodes: list[ManifestNode]

    @property
    def exportable(self) -> bool:
        return all(node.digest and not node.problems for node in self.nodes)


def manifest(
    roots: list[tuple[str, int]],
    *,
    organization: "Organization",
    down: int = walks.MAX_DEPTH,
) -> Manifest:
    """Every node below ``roots`` for ``down`` hops and everything above them, parents first."""
    nodes, edges = _closure(roots, organization=organization, down=down)
    parents: dict[tuple[str, int], list[walks.LineageEdge]] = {key: [] for key in nodes}
    for edge in edges.values():
        if edge.kind in PARENT_EDGES and edge.child in nodes and edge.parent in nodes:
            parents[edge.child].append(edge)

    facts = _facts(nodes)
    maps = _maps(edges.values())
    tasks = _tasks(nodes)
    attested = _attested(nodes, organization)
    out: dict[tuple[str, int], ManifestNode] = {}
    for key in _parents_first(parents):
        node = nodes[key]
        entry = ManifestNode(
            kind=node.kind,
            pk=node.pk,
            name=node.name,
            depth=node.depth,
            parents=[edge.parent for edge in parents[key]],
        )
        out[key] = entry
        fields, payloads, problems = facts.get(key, ({}, {}, ["Not found"]))
        entry.problems.extend(problems)
        if node.kind not in IDENTIFIERS:
            entry.problems.append(f"A {node.kind} has no statement yet")
            continue
        if any(maps.get(edge.via_id) is UNSTATABLE for edge in parents[key]):
            entry.problems.append(
                "It maps through an array, which has no statement yet"
            )
            continue
        owed = [edge.parent for edge in parents[key] if not out[edge.parent].digest]
        if owed or any(value is None for value in payloads.values()):
            if owed:
                entry.problems.append("A parent has no digest")
            continue
        try:
            statement = vouch.Node(
                kind=IDENTIFIERS[node.kind],
                fields=fields,
                payloads={name: value for name, value in payloads.items() if value},
                parents=tuple(
                    vouch.Parent(
                        digest=out[edge.parent].digest or "",
                        edge=_edge(edge, nodes[edge.parent], maps),
                    )
                    for edge in parents[key]
                ),
                task=attested[key] if key in attested else _task(node, tasks),
            )
            entry.statement = statement.statement()
            entry.digest = statement.digest()
        except vouch.CanonicalError as error:
            entry.problems.append(str(error))
    return Manifest(
        roots=[f"{kind}:{pk}" for kind, pk in roots], nodes=list(out.values())
    )


def _closure(
    roots: list[tuple[str, int]], *, organization: "Organization", down: int
) -> tuple[dict[tuple[str, int], walks.LineageNode], dict[str, walks.LineageEdge]]:
    """The walks from every root, then upwards from every node a walk left with parents unseen."""
    nodes: dict[tuple[str, int], walks.LineageNode] = {}
    edges: dict[str, walks.LineageEdge] = {}
    climbed: set[tuple[str, int]] = set()
    pending = [(root, down) for root in roots]
    for _ in range(MAX_ROUNDS):
        if not pending:
            return nodes, edges
        for start, depth in pending:
            climbed.add(start)
            walk = walks.lineage(
                start,
                organization=organization,
                up=walks.MAX_DEPTH,
                down=depth,
                limit=walks.MAX_LIMIT,
                fanout=walks.MAX_FANOUT,
            )
            if walk.truncated:
                raise ManifestError(
                    f"The lineage of {start[0]}:{start[1]} is too large for one manifest"
                )
            for node in walk.nodes:
                held = nodes.setdefault((node.kind, node.pk), node)
                # A later walk saw all of its parents: its word wins.
                if not node.has_more_up:
                    held.has_more_up = False
            for edge in walk.edges:
                edges[edge.key] = edge
        pending = [
            (key, 0)
            for key, node in nodes.items()
            if node.has_more_up and key not in climbed
        ]
    raise ManifestError("The lineage is too deep for one manifest")


def _parents_first(
    parents: dict[tuple[str, int], list[walks.LineageEdge]],
) -> list[tuple[str, int]]:
    order: list[tuple[str, int]] = []
    done: set[tuple[str, int]] = set()
    waiting = sorted(parents)
    while waiting:
        ready = [
            key for key in waiting if all(edge.parent in done for edge in parents[key])
        ]
        if not ready:
            raise ManifestError("The lineage has a cycle")
        order.extend(ready)
        done.update(ready)
        waiting = [key for key in waiting if key not in done]
    return order


def _payload(store: DatalayerStore | None) -> tuple[str | None, list[str]]:
    """A store's byte digest as a statement spells it, and what keeps it from export."""
    if store is None:
        return None, ["It has no store"]
    if not store.digest:
        return None, ["Its bytes are not hashed yet"]
    problems = [] if store.digest_final_at else ["Its digest is not final yet"]
    return f"{store.digest_algorithm}:{store.digest}", problems


def _facts(
    nodes: dict[tuple[str, int], walks.LineageNode],
) -> dict[tuple[str, int], tuple[dict[str, Any], dict[str, str | None], list[str]]]:
    """Per node: its fields, its payload digests (None where owed) and its problems."""
    by_kind: dict[str, list[int]] = {}
    for kind, pk in nodes:
        if kind in IDENTIFIERS:
            by_kind.setdefault(kind, []).append(pk)

    out: dict[
        tuple[str, int], tuple[dict[str, Any], dict[str, str | None], list[str]]
    ] = {}
    for kind, pks in by_kind.items():
        model = walks.model_of(kind)
        has_store = any(field.name == "store" for field in model._meta.fields)
        query = model._default_manager.filter(pk__in=pks)
        rows: Any = query.select_related("store") if has_store else query
        for row in rows:
            fields = {
                name: value
                for name in FIELDS[kind]
                if (value := getattr(row, name)) is not None
            }
            payloads: dict[str, str | None] = {}
            problems: list[str] = []
            if has_store:
                payloads["store"], problems = _payload(row.store)
            out[(kind, row.pk)] = (fields, payloads, problems)

        if kind in PARTS:
            part_model, owner, name = PARTS[kind]
            parts = part_model._default_manager.filter(**{f"{owner}__in": pks})
            ordered: Any = parts.select_related("store").order_by(owner, name)
            for part in ordered:
                held = out.get((kind, getattr(part, owner)))
                if held is None:
                    continue
                digest, problems = _payload(part.store)
                held[1][f"{name}-{getattr(part, name)}"] = digest
                held[2].extend(
                    problem for problem in problems if problem not in held[2]
                )

    for (kind, pk), node in nodes.items():
        if kind == "dataset" and (kind, pk) in out:
            fields = out[(kind, pk)][0]
            fields["dtype"] = node.dtype
            fields["axes"] = [
                {"name": axis.name, "type": axis.type, "size": axis.size}
                for axis in node.axes
            ]
    return out


def _tasks(
    nodes: dict[tuple[str, int], walks.LineageNode],
) -> dict[str, dict[str, Any]]:
    ids = {node.task_id for node in nodes.values() if node.task_id}
    if not ids:
        return {}
    rows = Task.objects.filter(task_id__in=ids).values(
        "task_id", "action_hash", "args_hash"
    )
    return {row["task_id"]: row for row in rows}


def _task(
    node: walks.LineageNode, tasks: dict[str, dict[str, Any]]
) -> vouch.Task | None:
    row = tasks.get(node.task_id or "", {})
    if not (node.app or row):
        return None
    return vouch.Task(
        app=node.app,
        release=node.app_version,
        action_hash=row.get("action_hash") or None,
        args_hash=row.get("args_hash") or None,
    )


def _attested(
    nodes: dict[tuple[str, int], walks.LineageNode], organization: "Organization"
) -> dict[tuple[str, int], vouch.Task | None]:
    """The task of every imported node, as its exporter signed it: the import is not what made it."""
    rows = models.Attestation.objects.filter(
        organization=organization,
        kind=models.Attestation.INSTANCE_EXPORT,
        node_pk__in={pk for _, pk in nodes},
    ).values_list("node_kind", "node_pk", "statement")
    out: dict[tuple[str, int], vouch.Task | None] = {}
    for kind, pk, statement in rows:
        if (kind, pk) in nodes:
            task = (statement or {}).get("task")
            out[(kind, pk)] = vouch.Task.model_validate(task) if task else None
    return out


#: A map whose FIELD part reads another array by its local id.
UNSTATABLE: dict[str, Any] = {}


def _maps(edges: Iterable[walks.LineageEdge]) -> dict[int, dict[str, Any]]:
    """The stored map of every derivation edge, by transformation id."""
    ids = [edge.via_id for edge in edges if edge.via == walks.VIA_TRANSFORMATION]
    rows = models.Transformation.objects.filter(pk__in=ids).values(
        "id", "kind", "input_axes", "output_axes", "params", "parts", "steps"
    )
    out: dict[int, dict[str, Any]] = {}
    for row in rows:
        pk = row.pop("id")
        if any(part.get("field") not in (None, "self") for part in row["parts"] or []):
            out[pk] = UNSTATABLE
        else:
            out[pk] = {name: value for name, value in row.items() if value}
    return out


def _edge(
    edge: walks.LineageEdge,
    parent: walks.LineageNode,
    maps: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    """What this step says: its kind, origin and role, its map, and the part of the parent it read."""
    lens = next((lens for lens in parent.lenses if lens.pk == edge.source_lens), None)
    said = {
        "kind": edge.kind,
        "origin": edge.origin,
        "role": edge.role,
        "values": edge.value_relation,
        "map": maps.get(edge.via_id) if edge.via == walks.VIA_TRANSFORMATION else None,
        "slices": lens.slices if lens is not None and not lens.whole else None,
    }
    return {name: value for name, value in said.items() if value is not None}


def issuer(organization: "Organization") -> vouch.Issuer:
    """Who an export of this instance speaks as."""
    hub = trust.hub_id()
    if hub is None:
        raise ExportRefused(
            "This instance belongs to no hub, so nobody could check its signature"
        )
    conf: Any = getattr(settings, "AUTHENTIKATE", None) or {}
    audience = conf.get("audience") if isinstance(conf, dict) else None
    return vouch.Issuer(
        hub=hub,
        service=audience if audience and audience != "*" else "mikro",
        organization=organization.identifier,
    )


def keys() -> dict[str, Any]:
    """This instance's public key as a JWKS: what a bundle carries until the coord vouches for it."""
    key = trust.instance_key()
    return {"keys": [trust.public_jwk(key)] if key else []}


def export(
    roots: list[tuple[str, int]],
    *,
    organization: "Organization",
    down: int = walks.MAX_DEPTH,
    up: int | None = None,
) -> models.LineageExport:
    """Sign the lineage of ``roots`` and log it. Ancestors more than ``up`` hops up go out as stubs."""
    key = trust.instance_key()
    if key is None:
        raise ExportRefused("This instance has no key to sign with")
    built = manifest(roots, organization=organization, down=down)
    if not built.exportable:
        said = [
            f"{node.key}: {problem}"
            for node in built.nodes
            for problem in node.problems
        ]
        more = f" (and {len(said) - 5} more)" if len(said) > 5 else ""
        raise ExportRefused("Not exportable yet. " + "; ".join(said[:5]) + more)

    digests = {(node.kind, node.pk): node.digest or "" for node in built.nodes}
    entries = tuple(
        vouch.Entry(digest=node.digest or "")
        if up is not None and node.depth < -up
        else vouch.Entry(
            digest=node.digest or "",
            node=vouch.Node.model_validate(node.statement),
            labels={"name": node.name} if node.name else {},
        )
        for node in built.nodes
    )
    with transaction.atomic():
        last = (
            models.LineageExport.objects.select_for_update()
            .filter(organization=organization)
            .order_by("-sequence")
            .first()
        )
        signed = vouch.Manifest(
            issuer=issuer(organization),
            created_at=datetime.datetime.now(datetime.UTC).isoformat(
                timespec="seconds"
            ),
            roots=tuple(digests[root] for root in roots),
            entries=entries,
            previous=last.digest if last else None,
        )
        private: Any = key.private_key  # an Ed25519 key: trust mints no other
        envelope = vouch.seal(signed, keyid=key.thumbprint(), sign=private.sign)
        return models.LineageExport.objects.create(
            organization=organization,
            sequence=(last.sequence if last else 0) + 1,
            digest=signed.digest(),
            previous=signed.previous,
            roots=built.roots,
            node_count=len(entries),
            keyid=key.thumbprint(),
            envelope=envelope.model_dump(mode="json", by_alias=True),
        )


# --- import -------------------------------------------------------------------------------

HELD, NEW, STUB = "HELD", "NEW", "STUB"


@dataclasses.dataclass
class PlannedEntry:
    digest: str
    state: str
    kind: str | None = None
    name: str | None = None
    #: (HELD) The local nodes holding exactly its bytes: where its children would attach.
    held: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class ImportPlan:
    manifest: vouch.Manifest
    signer: str
    hub: models.TrustedHub
    entries: list[PlannedEntry]


def plan_import(
    envelope: dict[str, Any], *, organization: "Organization"
) -> ImportPlan:
    """Check a signed manifest against the hubs the organization pinned, and say what of it is held here.

    A node is held where one local node of its kind has every one of its byte digests. Nothing
    is matched by name, and a node without bytes (a scalar) is never held.
    """
    verifiers: dict[str, vouch.Verify] = {}
    pinned: dict[str, tuple[models.TrustedHub, dict[str, Any]]] = {}
    for hub in models.TrustedHub.objects.filter(organization=organization):
        for jwk in (hub.keys or {}).get("keys", []):
            for keyid, verify in vouch.ed25519_verifiers({"keys": [jwk]}).items():
                verifiers[keyid] = verify
                pinned[keyid] = (hub, jwk)
    signed, signer = vouch.unseal(vouch.Envelope.model_validate(envelope), verifiers)
    hub, jwk = pinned[signer]
    if hub.hub != signed.issuer.hub:
        raise vouch.VouchError(
            f"Signed by a key of {hub.name}, but it speaks for the hub {signed.issuer.hub}"
        )
    if jwk.get("service") not in (None, signed.issuer.service):
        raise vouch.VouchError(
            f"Signed by the key of {jwk['service']}, but it speaks as {signed.issuer.service}"
        )

    holders = _holders(
        {
            payload
            for entry in signed.entries
            if entry.node
            for payload in entry.node.payloads.values()
        },
        organization,
    )
    kinds = {identifier: kind for kind, identifier in IDENTIFIERS.items()}
    entries: list[PlannedEntry] = []
    for entry in signed.entries:
        if entry.node is None:
            entries.append(PlannedEntry(digest=entry.digest, state=STUB))
            continue
        kind = kinds.get(entry.node.kind)
        held: set[str] | None = None
        for payload in entry.node.payloads.values():
            here = {
                key for key in holders.get(payload, ()) if key.split(":")[0] == kind
            }
            held = here if held is None else held & here
        name = entry.labels.get("name")
        entries.append(
            PlannedEntry(
                digest=entry.digest,
                state=HELD if held else NEW,
                kind=kind,
                name=name if isinstance(name, str) else None,
                held=sorted(held or ()),
            )
        )
    return ImportPlan(manifest=signed, signer=signer, hub=hub, entries=entries)


def _holders(payloads: set[str], organization: "Organization") -> dict[str, set[str]]:
    """Which local nodes hold each byte digest (``<algorithm>:<hex>``), by node key."""
    wanted = {payload.partition(":")[2]: payload for payload in payloads}
    out: dict[str, set[str]] = {}

    def note(kind: str, pk: object, store: DatalayerStore) -> None:
        payload = wanted.get(store.digest or "")
        if (
            payload is not None
            and payload == f"{store.digest_algorithm}:{store.digest}"
        ):
            out.setdefault(payload, set()).add(f"{kind}:{pk}")

    for kind in IDENTIFIERS:
        model = walks.model_of(kind)
        if any(field.name == "store" for field in model._meta.fields):
            rows: Any = model._default_manager.filter(
                organization=organization, store__digest__in=wanted
            ).select_related("store")
            for row in rows:
                note(kind, row.pk, row.store)
        if kind in PARTS:
            part_model, owner, _ = PARTS[kind]
            parts: Any = part_model._default_manager.filter(
                **{f"{owner.removesuffix('_id')}__organization": organization},
                store__digest__in=wanted,
            ).select_related("store")
            for part in parts:
                note(kind, getattr(part, owner), part.store)
    return out


class NotImportable(ValueError):
    """One node of a bundle that cannot be made here: the message says why."""


#: The map kinds an import can restate as a create input, with the parameter each carries.
_RESTATED: dict[str, str | None] = {
    "IDENTITY": None,
    "SCALE": "scale",
    "TRANSLATION": "translation",
    "AFFINE": "affine",
    "ROTATION": "affine",
    "UNMAPPABLE": "reason",
}


def transform_input(stated: dict[str, Any] | None) -> dict[str, Any]:
    """A signed map as the transform input that writes it again."""
    if not stated:
        return {"kind": "UNMAPPABLE"}
    kind = stated.get("kind")
    params = stated.get("params") or {}
    if kind == "MAP_AXIS":
        return {
            "kind": kind,
            "input_axes": stated.get("input_axes") or [],
            "output_axes": stated.get("output_axes") or [],
        }
    if not isinstance(kind, str) or kind not in _RESTATED:
        raise NotImportable(f"A {kind} map is not importable yet")
    name = _RESTATED[kind]
    if name is None or params.get(name) is None:
        return {"kind": kind}
    return {"kind": kind, name: params[name]}


def restated(
    local: ManifestNode, signed: vouch.Node, digests: dict[str, str]
) -> str | None:
    """A local node's digest as the bundle would spell it: parents by the bundle's digests, the signed task."""
    if local.statement is None:
        return None
    statement = dict(local.statement)
    statement["parents"] = [
        {**parent, "digest": digests.get(parent["digest"], parent["digest"])}
        for parent in statement.get("parents", [])
    ]
    statement.pop("task", None)
    if signed.task is not None:
        statement["task"] = signed.task.model_dump(exclude_none=True)
    return vouch.Node.model_validate(statement).digest()
