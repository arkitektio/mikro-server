"""The lineage manifest: every node of a walk as a vouch statement with its digest (RFC-16).

Nothing is stored and nothing is signed here. A node's digest covers its parents' digests, so
the walk always climbs to the roots, whatever is asked for downwards.

A dataset's identity is its level-0 bytes and how it was made. A pyramid level, an anchor with
its recorded metadata and a recording are nodes of their own, made from the dataset: each can be
added or made again without the dataset, or anything made from it, changing digest. The
instrument a recording or a recorded state names is a node too, and so is a dataset a recording
reads values from. What an instrument's parts are sold as can be corrected later, so it goes
beside the instrument, signed but not in its digest.

Not in a statement yet: placements (registrations), an edge that maps through another array,
table columns, histograms and display (computed or chosen, not recorded), position labels and
phasor calibrations. Drawing collections and shapes grow, so they wait for pinned revisions.
"""

import dataclasses
import datetime
import json
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any

from arkitekt_datalayer.models import DatalayerStore
from arkitekt_service import trust
from arkitekt_spec import vouch
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from koherent.models import Task

from core import models
from core.logic import light_path as light_path_logic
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

#: Nodes no lineage walk reaches: a manifest adds them under the containers it lists.
LEVEL, ANCHOR, INSTRUMENT, RECORDING = "level", "anchor", "instrument", "recording"
EXTRAS: dict[str, str] = {
    LEVEL: "@mikro/arraylevel",
    ANCHOR: "@mikro/anchor",
    INSTRUMENT: "@mikro/instrument",
    RECORDING: "@mikro/recording",
}

#: The column of a recording naming what it is of, by that one's kind.
RECORDED: dict[str, str] = {"dataset": "dataset_id", "tabledataset": "table_id"}

#: The column of an anchor naming its container, by the container's kind.
ANCHORED: dict[str, str] = {
    "dataset": "dataset_id",
    "tabledataset": "table_id",
    "sparsedataset": "sparse_id",
}


def _as_given(value: object) -> object:
    return value


#: The anchor spokes that are recorded facts: (model, what its row states, that as a create input).
SPOKES: dict[str, tuple[type["Model"], Callable[[Any], Any], Callable[[Any], Any]]] = {
    "microscope": (models.OptikitState, lambda row: row.state, _as_given),
    "rig": (models.RigState, lambda row: row.state, _as_given),
    "mr": (models.MrState, lambda row: row.state, _as_given),
    "ct": (models.CtState, lambda row: row.state, _as_given),
    "em": (models.EmState, lambda row: row.state, _as_given),
    "acquisition_metadata": (
        models.AcquisitionMetadata,
        lambda row: row.metadata,
        lambda said: {"metadata_string": json.dumps(said)},
    ),
    "ome_metadata": (
        models.OmeMetadata,
        lambda row: row.metadata,
        lambda said: {"metadata_string": json.dumps(said)},
    ),
    "label": (models.ChannelLabel, lambda row: row.label, lambda said: {"label": said}),
    "meaning": (
        models.ValueMeaning,
        lambda row: {"quantity": row.quantity, "unit": row.unit},
        _as_given,
    ),
    "segmentation": (
        models.Segmentation,
        lambda row: row.kind,
        lambda said: {"kind": said},
    ),
    "acquisition_window": (
        models.AcquisitionWindow,
        lambda row: {"start": row.start.isoformat(), "end": row.end.isoformat()},
        _as_given,
    ),
}

#: The spokes whose state may name an instrument by ref.
STATES = ("microscope", "rig", "mr", "ct", "em")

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
    #: Whether what was made from it names it by its local key, not its digest.
    by_key: bool = False
    #: What else is signed with it and never part of its digest, beside its name.
    labels: dict[str, Any] = dataclasses.field(default_factory=dict)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.pk}"

    @property
    def reference(self) -> str | None:
        """What a statement resting on it names it by."""
        return self.key if self.by_key else self.digest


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
    by_key: bool = False,
) -> Manifest:
    """Every node below ``roots`` for ``down`` hops and everything above them, parents first.

    ``by_key``: parents are named by local node key and only the direct ones are read, so a
    root's statement does not wait for digests above it. For comparing, never for signing.
    """
    nodes, edges = _closure(
        roots, organization=organization, down=down, climb=not by_key
    )
    _look_up(nodes, edges, organization=organization, climb=not by_key)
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
            by_key=by_key,
        )
        several = sum(edge.kind == "DERIVATION" for edge in parents[key]) > 1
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
        owed = [edge.parent for edge in parents[key] if not out[edge.parent].reference]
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
                        digest=out[edge.parent].reference or "",
                        edge=_edge(edge, nodes[edge.parent], maps, several=several),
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
        roots=[f"{kind}:{pk}" for kind, pk in roots],
        nodes=[*out.values(), *_extras(out, organization)],
    )


def _state(
    entry: ManifestNode,
    *,
    fields: dict[str, Any],
    payloads: dict[str, str] | None = None,
    parents: Iterable[tuple[ManifestNode, dict[str, Any]]],
) -> ManifestNode:
    """Give an added node its statement, unless something it rests on has no digest."""
    over = list(parents)
    if any(not parent.reference for parent, _ in over):
        entry.problems.append("A parent has no digest")
        return entry
    try:
        node = vouch.Node(
            kind=EXTRAS[entry.kind],
            fields=fields,
            payloads=payloads or {},
            parents=tuple(
                vouch.Parent(digest=parent.reference or "", edge=edge)
                for parent, edge in over
            ),
        )
        entry.statement = node.statement()
        entry.digest = node.digest()
    except vouch.CanonicalError as error:
        entry.problems.append(str(error))
    return entry


def _extras(
    out: dict[tuple[str, int], ManifestNode], organization: "Organization"
) -> list[ManifestNode]:
    """The levels, anchors and recordings of the containers listed, and the instruments those name."""
    instruments, anchors = _anchors(out, organization)
    recordings = _recordings(out, instruments)
    return [*_levels(out), *instruments.values(), *anchors, *recordings]


def _levels(out: dict[tuple[str, int], ManifestNode]) -> list[ManifestNode]:
    """Every level above 0: its bytes, made from its dataset by a method and a map."""
    owners = {pk: node for (kind, pk), node in out.items() if kind == "dataset"}
    arrays: Any = (
        models.DataArray.objects.filter(dataset_id__in=owners)
        .exclude(level=0)
        .select_related("store", "dataset")
        .order_by("dataset_id", "level")
    )
    arrays = list(arrays)
    maps = {
        (row["input_id"], row["output_id"]): {
            name: row[name] for name in ("kind", "params", "steps") if row[name]
        }
        for row in models.Transformation.objects.filter(
            input_id__in=[array.coordinate_system_id for array in arrays]
        ).values("input_id", "output_id", "kind", "params", "steps")
    }
    added: list[ManifestNode] = []
    for array in arrays:
        owner = owners[array.dataset_id]
        entry = ManifestNode(
            kind=LEVEL,
            pk=array.pk,
            name=f"{owner.name}/{array.level}",
            depth=owner.depth,
            parents=[(owner.kind, owner.pk)],
            by_key=owner.by_key,
        )
        added.append(entry)
        payload, entry.problems = _payload(array.store)
        if payload is None:
            continue
        edge = {
            "kind": "LEVEL",
            "method": array.scale_method,
            "map": maps.get(
                (array.coordinate_system_id, array.dataset.coordinate_system_id)
            ),
        }
        _state(
            entry,
            fields={"level": array.level, "shape": array.shape},
            payloads={"store": payload},
            parents=[(owner, {k: v for k, v in edge.items() if v is not None})],
        )
    return added


def _anchors(
    out: dict[tuple[str, int], ManifestNode], organization: "Organization"
) -> tuple[dict[str, ManifestNode], list[ManifestNode]]:
    """The instruments recorded facts name, by ref, and every anchor holding such a fact, under its container."""
    owners: dict[int, ManifestNode] = {}
    for kind, column in ANCHORED.items():
        pks = [pk for (held, pk) in out if held == kind]
        for row in models.CoordinateAnchor.objects.filter(
            **{f"{column}__in": pks}
        ).values("id", column):
            owners[row["id"]] = out[(kind, row[column])]
    said: dict[int, dict[str, Any]] = {}
    for name, (model, read, _) in SPOKES.items():
        rows: Any = model._default_manager.filter(anchor_id__in=owners)
        for row in rows:
            said.setdefault(row.anchor_id, {})[name] = read(row)

    refs = {
        spokes[name]["instrument"]
        for spokes in said.values()
        for name in STATES
        if isinstance(spokes.get(name), dict) and spokes[name].get("instrument")
    }
    instruments: dict[str, ManifestNode] = {}
    for instrument in models.Instrument.objects.filter(
        organization=organization, ref__in=refs
    ):
        instruments[instrument.ref] = _instrument(
            instrument,
            # As near as the nearest thing recorded on it, or a cut would hide it from that.
            depth=max(
                owners[pk].depth
                for pk, spokes in said.items()
                if any(
                    isinstance(state := spokes.get(name), dict)
                    and state.get("instrument") == instrument.ref
                    for name in STATES
                )
            ),
            by_key=any(owner.by_key for owner in owners.values()),
        )

    coordinates = dict(
        models.CoordinateAnchor.objects.filter(pk__in=said).values_list(
            "id", "coordinates"
        )
    )
    anchors: list[ManifestNode] = []
    for pk in sorted(said):
        owner = owners[pk]
        entry = ManifestNode(
            kind=ANCHOR,
            pk=pk,
            name=owner.name,
            depth=owner.depth,
            parents=[(owner.kind, owner.pk)],
            by_key=owner.by_key,
        )
        anchors.append(entry)
        over: list[tuple[ManifestNode, dict[str, Any]]] = [(owner, {"kind": "ANCHOR"})]
        for name in STATES:
            state = said[pk].get(name)
            ref = state.get("instrument") if isinstance(state, dict) else None
            if not ref:
                continue
            if ref not in instruments:
                entry.problems.append(f"Its instrument {ref} is not stored")
                continue
            named = instruments[ref]
            entry.parents.append((INSTRUMENT, named.pk))
            over.append((named, {"kind": "INSTRUMENT", "spoke": name}))
        if not entry.problems:
            _state(
                entry,
                fields={"coordinates": coordinates.get(pk) or {}, **said[pk]},
                parents=over,
            )
    return instruments, anchors


def _instrument(
    instrument: models.Instrument, *, depth: int, by_key: bool
) -> ManifestNode:
    """An instrument by its content, with what its parts are sold as beside it."""
    parts = light_path_logic.stated_parts(instrument)
    entry = ManifestNode(
        kind=INSTRUMENT,
        pk=instrument.pk,
        name=instrument.name or instrument.ref,
        depth=depth,
        by_key=by_key,
        labels={"parts": parts} if parts else {},
    )
    return _state(
        entry,
        fields={
            "ref": instrument.ref,
            "modality": instrument.modality,
            "graph": instrument.graph,
        },
        parents=[],
    )


def _recordings(
    out: dict[tuple[str, int], ManifestNode], instruments: dict[str, ManifestNode]
) -> list[ManifestNode]:
    """How each container listed was recorded. An instrument not there yet is put with the others."""
    found: list[ManifestNode] = []
    for row in _of_recordings(models.Recording.objects, "", out).select_related(
        "instrument"
    ):
        owner = next(
            out[(kind, getattr(row, column))]
            for kind, column in RECORDED.items()
            if getattr(row, column) is not None
        )
        entry = ManifestNode(
            kind=RECORDING,
            pk=row.pk,
            name=owner.name,
            depth=owner.depth,
            parents=[(owner.kind, owner.pk)],
            by_key=owner.by_key,
        )
        found.append(entry)
        over: list[tuple[ManifestNode, dict[str, Any]]] = [
            (owner, {"kind": "RECORDING"})
        ]
        if row.instrument is not None:
            named = instruments.get(row.instrument.ref) or _instrument(
                row.instrument, depth=owner.depth, by_key=owner.by_key
            )
            named.depth = max(named.depth, owner.depth)
            instruments[row.instrument.ref] = named
            entry.parents.append((INSTRUMENT, named.pk))
            over.append((named, {"kind": "INSTRUMENT"}))
        names: dict[str, str] = {}

        def name(dataset: str, names: dict[str, str] = names) -> str:
            return names.setdefault(dataset, f"lookup-{len(names)}")

        fields = {
            "root": with_lookups(row.root, name),
            "stated": with_lookups(row.stated, name),
            "started_at": _moment(row.started_at),
            "ended_at": _moment(row.ended_at),
        }
        for dataset, called in names.items():
            held = out.get(("dataset", int(dataset)))
            if held is None:
                entry.problems.append(
                    f"It reads values from a dataset not here: {dataset}"
                )
                continue
            entry.parents.append(("dataset", held.pk))
            over.append((held, {"kind": "LOOKUP", "name": called}))
        if not entry.problems:
            _state(
                entry,
                fields={said: value for said, value in fields.items() if value},
                parents=over,
            )
    return found


def _moment(moment: datetime.datetime | None) -> str | None:
    return moment and moment.astimezone(datetime.UTC).isoformat()


def with_lookups(said: Any, name: Callable[[str], str]) -> Any:  # noqa: ANN401 -- a JSON tree
    """A stored block or claim with the dataset of each LOOKUP written as ``name`` gives it.

    A local id means nothing elsewhere, and a digest would not compare with one: a statement
    calls it `lookup-0`, and the step to the dataset of that name says which it is.
    """
    if isinstance(said, list):
        return [with_lookups(one, name) for one in said]
    if not isinstance(said, dict):
        return said
    # In a fixed order, or the names would hang on how the database keeps its keys.
    told = {key: with_lookups(said[key], name) for key in sorted(said)}
    if said.get("kind") == "LOOKUP" and "dataset" in said:
        told["dataset"] = name(str(said["dataset"]))
    return told


def _of_recordings(rows: Any, path: str, nodes: Iterable[tuple[str, int]]) -> Any:  # noqa: ANN401 -- a queryset
    """The rows whose recording (at ``path``) is of one of these nodes."""
    pks: dict[str, list[int]] = {kind: [] for kind in RECORDED}
    for kind, pk in nodes:
        if kind in pks:
            pks[kind].append(pk)
    wanted = Q()
    for kind, column in RECORDED.items():
        wanted |= Q(**{f"{path}{column}__in": pks[kind]})
    return rows.filter(wanted).order_by("pk")


def _look_up(
    nodes: dict[tuple[str, int], walks.LineageNode],
    edges: dict[str, walks.LineageEdge],
    *,
    organization: "Organization",
    climb: bool,
) -> None:
    """Add the datasets the recordings read values from, each a hop above what was recorded."""
    asked: set[tuple[str, int]] = set()
    while pending := nodes.keys() - asked:
        asked |= pending
        rows = _of_recordings(models.RecordingLookup.objects, "recording__", pending)
        for *of, dataset in rows.values_list(
            *(f"recording__{column}" for column in RECORDED.values()), "dataset_id"
        ):
            if ("dataset", dataset) in nodes:
                continue
            owner = next(
                (kind, pk) for kind, pk in zip(RECORDED, of, strict=True) if pk
            )
            found, links = _closure(
                [("dataset", dataset)], organization=organization, down=0, climb=climb
            )
            for key, node in found.items():
                if key not in nodes:
                    node.depth += nodes[owner].depth - 1
                    nodes[key] = node
            edges.update(links)


def _closure(
    roots: list[tuple[str, int]],
    *,
    organization: "Organization",
    down: int,
    climb: bool = True,
) -> tuple[dict[tuple[str, int], walks.LineageNode], dict[str, walks.LineageEdge]]:
    """The walks from every root, then (``climb``) upwards from every node a walk left with parents unseen."""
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
                up=walks.MAX_DEPTH if climb else 1,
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
            if climb and node.has_more_up and key not in climbed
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
                # A dataset is its level 0: a level above it is a node of its own.
                if held is None or (kind == "dataset" and part.level != 0):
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
    *,
    several: bool,
) -> dict[str, Any]:
    """What this step says: its kind, origin and role, its map, and the part of the parent it read.

    Of ``several`` sources it says which came first: that one files and names the result, and
    parents are signed in digest order.
    """
    lens = next((lens for lens in parent.lenses if lens.pk == edge.source_lens), None)
    said = {
        "kind": edge.kind,
        "origin": edge.origin,
        "role": edge.role,
        "values": edge.value_relation,
        "map": maps.get(edge.via_id) if edge.via == walks.VIA_TRANSFORMATION else None,
        "slices": lens.slices if lens is not None and not lens.whole else None,
        "primary": True if several and edge.primary else None,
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


def lock(organization: "Organization") -> None:
    """One export or import at a time per organization, until the transaction ends."""
    # NO KEY: rows made meanwhile still take their foreign key to the organization.
    type(organization)._default_manager.select_for_update(no_key=True).get(
        pk=organization.pk
    )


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
    # Two rows that state the same (one step run twice, to the same bytes) are one entry.
    listed: dict[str, vouch.Entry] = {}
    for node in built.nodes:
        digest = node.digest or ""
        if digest in listed and listed[digest].node is not None:
            continue
        listed[digest] = (
            vouch.Entry(digest=digest)
            if up is not None and node.depth < -up
            else vouch.Entry(
                digest=digest,
                node=vouch.Node.model_validate(node.statement),
                labels={**({"name": node.name} if node.name else {}), **node.labels},
            )
        )
    entries = tuple(listed.values())
    with transaction.atomic():
        lock(organization)
        last = (
            models.LineageExport.objects.filter(organization=organization)
            .order_by("-sequence")
            .first()
        )
        signed = vouch.Manifest(
            issuer=issuer(organization),
            created_at=datetime.datetime.now(datetime.UTC).isoformat(
                timespec="seconds"
            ),
            roots=tuple(dict.fromkeys(digests[root] for root in roots)),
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

    A root is held where a local node of its kind has its bytes. A derived node has to be the
    same step too, from parents held here: an empty mask of one image is not that of another.
    So a node below a stub is held only if an import made it. Nothing is matched by name.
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
    kinds = {identifier: kind for kind, identifier in (IDENTIFIERS | EXTRAS).items()}
    known = _known(signed, organization)
    candidates: dict[str, set[str]] = {}
    for entry in signed.entries:
        bytes_here: set[str] | None = None
        for payload in entry.node.payloads.values() if entry.node else ():
            here = {
                key
                for key in holders.get(payload, ())
                if entry.node and key.split(":")[0] == kinds.get(entry.node.kind)
            }
            bytes_here = here if bytes_here is None else bytes_here & here
        candidates[entry.digest] = bytes_here or set()
    statements = _statements(
        {
            key
            for entry in signed.entries
            if entry.node and is_derived(entry.node)
            for key in candidates[entry.digest]
        },
        organization,
    )
    levels = {
        f"{LEVEL}:{pk}": (f"dataset:{dataset}", level)
        for pk, dataset, level in models.DataArray.objects.filter(
            pk__in=[
                int(key.split(":")[1])
                for keys in candidates.values()
                for key in keys
                if key.startswith(f"{LEVEL}:")
            ]
        ).values_list("id", "dataset_id", "level")
    }

    held: dict[str, set[str]] = {}
    for entry in parents_first(signed):
        node = entry.node
        if node is None:
            continue
        found = candidates[entry.digest]
        if kinds.get(node.kind) == LEVEL:
            owners = {
                key for parent in node.parents for key in held.get(parent.digest, ())
            }
            found = {
                key
                for key in found
                if key in levels
                and levels[key][0] in owners
                and levels[key][1] == node.fields.get("level")
            }
        elif is_derived(node):
            found = {
                key
                for key in found
                if key in statements and says_the_same(statements[key], node, held)
            }
        # What an import made of this very digest wins over what merely says the same.
        held[entry.digest] = known.get(entry.digest) or found

    entries: list[PlannedEntry] = []
    for entry in signed.entries:
        if entry.node is None:
            entries.append(PlannedEntry(digest=entry.digest, state=STUB))
            continue
        name = entry.labels.get("name")
        entries.append(
            PlannedEntry(
                digest=entry.digest,
                state=HELD if held[entry.digest] else NEW,
                kind=kinds.get(entry.node.kind),
                name=name if isinstance(name, str) else None,
                held=sorted(held[entry.digest]),
            )
        )
    return ImportPlan(manifest=signed, signer=signer, hub=hub, entries=entries)


def is_derived(node: vouch.Node) -> bool:
    """Whether it was made from other data here, not merely read out of a file."""
    return any(parent.edge.get("kind") == "DERIVATION" for parent in node.parents)


def parents_first(signed: vouch.Manifest) -> list[vouch.Entry]:
    """The bundle's entries, each after those it names."""
    order: list[vouch.Entry] = []
    done: set[str] = set()
    waiting = list(signed.entries)
    while waiting:
        ready = [
            entry
            for entry in waiting
            if entry.node is None
            or all(parent.digest in done for parent in entry.node.parents)
        ]
        if not ready:
            raise vouch.VouchError("The bundle's nodes name each other in a circle")
        order.extend(ready)
        done.update(entry.digest for entry in ready)
        waiting = [entry for entry in waiting if entry.digest not in done]
    return order


def _statements(
    keys: set[str], organization: "Organization"
) -> dict[str, dict[str, Any]]:
    """What local nodes state, their parents named by local key."""
    if not keys:
        return {}
    roots = [(key.split(":")[0], int(key.split(":")[1])) for key in sorted(keys)]
    built = manifest(roots, organization=organization, down=0, by_key=True)
    return {node.key: node.statement for node in built.nodes if node.statement}


def says_the_same(
    local: dict[str, Any], signed: vouch.Node, here: Mapping[str, set[str]]
) -> bool:
    """Whether a local statement (parents by key) is the signed one: same fields, bytes and steps.

    ``here``: which local nodes each signed digest is. The task is not compared, nor the file
    a node was read from: that is how it arrived.
    """
    told = signed.statement()
    if any(
        vouch.canonical(local.get(name)) != vouch.canonical(told.get(name))
        for name in ("kind", "version", "fields", "payloads")
    ):
        return False
    steps = [
        (parent["digest"], vouch.canonical(parent["edge"]))
        for parent in local["parents"]
        if parent["edge"].get("kind") != "INGEST"
    ]
    for parent in signed.parents:
        if parent.edge.get("kind") == "INGEST":
            continue
        edge = vouch.canonical(parent.edge)
        step = next(
            (s for s in steps if s[1] == edge and s[0] in here.get(parent.digest, ())),
            None,
        )
        if step is None:
            return False
        steps.remove(step)
    return not steps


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
                if kind == "dataset" and part.level != 0:
                    note(LEVEL, part.pk, part.store)
                else:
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


#: What an import can attest and find again, by node kind.
IMPORTED: dict[str, type["Model"]] = {
    "dataset": models.ArrayDataset,
    LEVEL: models.DataArray,
    ANCHOR: models.CoordinateAnchor,
    INSTRUMENT: models.Instrument,
    RECORDING: models.Recording,
}


def _known(signed: vouch.Manifest, organization: "Organization") -> dict[str, set[str]]:
    """Nodes held without bytes to go by: an instrument by its content ref, and what an earlier import made of this very digest."""
    out: dict[str, set[str]] = {}
    refs = {
        entry.node.fields.get("ref"): entry.digest
        for entry in signed.entries
        if entry.node and entry.node.kind == EXTRAS[INSTRUMENT]
    }
    for pk, ref in models.Instrument.objects.filter(
        organization=organization, ref__in=[ref for ref in refs if ref]
    ).values_list("id", "ref"):
        out.setdefault(refs[ref], set()).add(f"{INSTRUMENT}:{pk}")

    attested: dict[str, list[tuple[str, int]]] = {}
    for digest, kind, pk in models.Attestation.objects.filter(
        organization=organization,
        digest__in=[entry.digest for entry in signed.entries],
    ).values_list("digest", "node_kind", "node_pk"):
        attested.setdefault(kind, []).append((digest, pk))
    for kind, found in attested.items():
        model = IMPORTED.get(kind)
        if model is None:
            continue
        alive = set(
            model._default_manager.filter(pk__in=[pk for _, pk in found]).values_list(
                "pk", flat=True
            )
        )
        for digest, pk in found:
            if pk in alive:
                out.setdefault(digest, set()).add(f"{kind}:{pk}")
    return out


def level_stated(stated: dict[str, Any] | None) -> dict[str, Any]:
    """A signed level map as the scale and translation that write it again."""
    steps = [stated] if stated and stated.get("kind") == "SCALE" else []
    if stated and stated.get("kind") == "SEQUENCE":
        steps = stated.get("steps") or []
    found = {
        step.get("kind"): (step.get("params") or {}).get(str(step.get("kind")).lower())
        for step in steps
    }
    scale = found.get("SCALE")
    if scale is None or set(found) - {"SCALE", "TRANSLATION"}:
        raise NotImportable("Its level map is not importable yet")
    return {
        "scale": scale,
        "translation": found.get("TRANSLATION") or [0.0] * len(scale),
    }
