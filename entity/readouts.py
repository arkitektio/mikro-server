"""A project's readout: the measures each member is read by, and the table they make.

A readout is versioned (`ProjectReadout`, append-only) and holds rules, never values: every read
works the values out from what is recorded now. A measure reads one source on the row entity's
feature:

- ``SCALAR`` -- scalars of a key that MEASURE the feature, and those derived or judged (one hop)
  from a shape that MARKS it: a pipeline measuring the AIS path's length is about the AIS without
  saying so. ``accepts`` widens one column to several variants (``ais_suite/n_clusters`` and
  ``org/cluster_count``, only JUDGED, only one person's), converted to the column's unit;
- ``ATTRIBUTE`` -- the entity's own attribute (of the whole thing: ``general``);
- ``MARKS`` -- how many places are said to be the feature;
- ``TABLE`` -- a column of the table the readout's row *path* ends at: from the data that MEASURES
  the member, down its lineage step by step (as the lineage page walks), then across a mask's key
  to the table it keys. The server only *plans* it (which table, which statement, which unit
  factor); the client reads the Parquet. Its rows are the readout's rows: one table, one row per
  row of each member's table (a member with none keeps one row), member values repeated on each.

A measure ``within`` INSIDE reads, instead of the row's own feature, the places inside the data
the row is of: shapes classified as (or marking) a feature of another kind (an AIS, a Neuron's)
lying on an image of the sample. A shape lies on the image it was traced on, else on the images it
is spatially inside; one on data of several things counts for none of them, with a warning.

A user blind to the project reads it *coded*: its members by code and in code order, without
groups, and without any column reading what the blinding hides (a blinded attribute, a protocol
deciding groups or blinded, a path filtered by one); the tables a path ends at go unnamed. The
values themselves stay visible -- measuring blind is the point. Only its owner writes its rules.
"""

import dataclasses
import datetime
import re
import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

import pint
from django.db import transaction
from kante.types import Info

from core import models as core_models
from core.creation import CreationContext
from core.logic import scalar as scalar_logic
from core.scoping import get_for_org
from entity import blinding, design, features, models
from entity.readout_sql import build_aggregate_sql, build_rows_sql
from kanne_server.registry import get_registry
from kanne_server.scalars import (
    ARBITRARY_UNIT,
    normalize_compact_units,
    parse_unit,
)

if TYPE_CHECKING:
    from authentikate.models import Organization

KEY = re.compile(r"^[a-z][a-z0-9_]*$")
AGGREGATES = ("MEAN", "MEDIAN", "MIN", "MAX", "SUM", "COUNT", "LATEST", "ONLY")
NUMERIC = frozenset({"MEAN", "MEDIAN", "MIN", "MAX", "SUM"})
SOURCES = ("SCALAR", "ATTRIBUTE", "MARKS", "TABLE")
WITHIN = ("SELF", "INSIDE")
PICKS = ("ONLY", "FIRST", "LATEST")
#: The most rows one read returns: an export pages through the rest.
MAX_ROWS = 1000

# --- rules ----------------------------------------------------------------------------------


def check_measures(
    info: Info,
    measures: Sequence[dict],
    kinds: Sequence[models.EntityKind],
    what: str,
    *,
    protocols: bool = True,
    path: dict | None = None,
) -> list[dict]:
    """The measures normalized, or ``ValueError`` in prose.

    ``kinds`` are what the rows may be: a measure's feature must be declared by one of them (by
    any, when none is known yet). A kind's own default measures name no protocol. A TABLE
    measure reads the table ``path`` (checked) ends at, so there is none without one.
    """
    view = blinding.view_of(info)
    seen: set[str] = set()
    out = []
    for raw in measures:
        key = (raw.get("key") or "").strip()
        if not KEY.match(key):
            raise ValueError(
                f"{what}: a measure's key is lower-case letters, digits and `_` (`ais_length`), not {key!r}"
            )
        if key in seen:
            raise ValueError(f"{what}: two measures are called `{key}`")
        seen.add(key)
        name = f"{what}, measure `{key}`"
        source = raw.get("source") or {}
        type_ = source.get("type")
        if type_ not in SOURCES:
            raise ValueError(f"{name}: a source is one of {', '.join(SOURCES)}")
        source_key = (source.get("key") or "").strip() or None
        accepts = (
            _check_accepts(source.get("accepts"), name) if type_ == "SCALAR" else None
        )
        if accepts:
            source_key = accepts[0]["key"]
        if type_ == "SCALAR" and not (
            source_key and scalar_logic.KEY.match(source_key)
        ):
            raise ValueError(
                f"{name}: a scalar source names the scalars' key, `<namespace>/<name>` (`ais_suite/ais_length`)"
            )
        if type_ == "ATTRIBUTE" and not source_key:
            raise ValueError(f"{name}: name the attribute it reads")
        if type_ == "TABLE" and not source_key:
            raise ValueError(
                f"{name}: a table source names the column it reads, as the table spells it (`length_um`)"
            )
        own = raw.get("path")
        if own is not None and type_ not in ("SCALAR", "TABLE"):
            raise ValueError(
                f"{name}: only a scalar or a table column lies down a path"
            )
        if own is not None and raw.get("protocol"):
            raise ValueError(f"{name}: name the protocol on its path")
        if type_ == "TABLE" and path is None and own is None:
            raise ValueError(
                f"{name}: a table column lies down a path: give it one, or the rows one"
            )
        if type_ == "TABLE" and raw.get("protocol"):
            raise ValueError(
                f"{name}: a table column follows a path; name the protocol on the path"
            )
        if type_ == "MARKS":
            source_key = None
        feature = (
            (own or {}).get("feature") or raw.get("feature") or features.GENERAL
        ).strip()
        if type_ == "ATTRIBUTE" and feature != features.GENERAL:
            raise ValueError(
                f"{name}: an attribute is of the whole thing; read it on `general`, not `{feature}`"
            )
        within = raw.get("within") or "SELF"
        if within not in WITHIN:
            raise ValueError(f"{name}: it reads within one of {', '.join(WITHIN)}")
        inside: models.EntityKind | None = None
        if within == "INSIDE":
            if type_ in ("ATTRIBUTE", "TABLE"):
                raise ValueError(
                    f"{name}: inside the data it counts places (MARKS) or reads their scalars (SCALAR), not {type_.lower()}s"
                )
            if raw.get("protocol"):
                raise ValueError(
                    f"{name}: what is marked inside the data follows no measurement's protocol"
                )
            if not raw.get("kind"):
                raise ValueError(
                    f"{name}: say what kind of thing is inside (an AIS is a Neuron's)"
                )
            inside = get_for_org(models.EntityKind, info, pk=raw["kind"])
            if feature not in {f["key"] for f in features.declared(inside)}:
                raise ValueError(
                    f"{name}: {inside.label} declares no feature `{feature}`"
                )
        elif kinds and not any(
            feature in {f["key"] for f in features.declared(kind)} for kind in kinds
        ):
            raise ValueError(
                f"{name}: no kind it reads ({', '.join(k.label for k in kinds)}) declares a feature `{feature}`"
            )
        if type_ in ("ATTRIBUTE", "TABLE") and source_key in view.attribute_keys:
            raise ValueError(f"{name}: you are blind to `{source_key}`")
        if type_ == "ATTRIBUTE" and kinds:
            declared = {a["key"] for kind in kinds for a in kind.attributes or []}
            if source_key not in declared:
                raise ValueError(
                    f"{name}: no kind it reads declares an attribute `{source_key}`; they declare {sorted(declared) or 'none'}"
                )
        own_path = None
        if own is not None:
            if (raw.get("within") or "SELF") != "SELF":
                raise ValueError(
                    f"{name}: a path walks down from the member's own data"
                )
            own_path = check_path(info, {**own, "feature": feature}, kinds, name)
            assert own_path is not None
            if type_ == "TABLE" and own_path.get("pick") is None:
                own_path["pick"] = "ONLY"
            # No steps: scalars about the feature itself, as a measure without a path reads them.
            if type_ == "SCALAR" and not own_path["steps"]:
                raw = {**raw, "protocol": own_path["protocol"]}
                own_path = None
            # The rows' own path: their table's column, read row by row.
            elif type_ == "TABLE" and same_path(own_path, path):
                own_path = None
        protocol = raw.get("protocol") or None
        if protocol is not None:
            if not protocols:
                raise ValueError(
                    f"{name}: a kind's default measure names no protocol; a project's readout does"
                )
            recipe = get_for_org(models.Protocol, info, pk=protocol)
            if str(recipe.pk) in view.protocols:
                raise ValueError(
                    f"{name}: you are blind to what '{recipe.name}' decides"
                )
            protocol = str(recipe.pk)
        unit = raw.get("unit") or None
        if unit is not None:
            if type_ == "MARKS":
                raise ValueError(f"{name}: a count of marks has no unit")
            unit = parse_unit(unit)
        aggregate = raw.get("aggregate") or ("COUNT" if type_ == "MARKS" else "ONLY")
        if aggregate not in AGGREGATES:
            raise ValueError(f"{name}: aggregate is one of {', '.join(AGGREGATES)}")
        if type_ == "MARKS":
            aggregate = "COUNT"
        if type_ == "TABLE" and own_path is None:
            # The rows' table's column is read row by row: its rows are the readout's rows.
            aggregate = "ONLY"
        elif type_ == "TABLE" and aggregate == "LATEST":
            raise ValueError(
                f"{name}: a table's rows have no order to take the latest of"
            )
        range_ = raw.get("range") or None
        if range_ is not None:
            low, high = range_.get("min"), range_.get("max")
            if low is None and high is None:
                range_ = None
            elif low is not None and high is not None and low > high:
                raise ValueError(f"{name}: its plausible range runs from low to high")
            else:
                range_ = {"min": low, "max": high}
        out.append(
            {
                "key": key,
                "label": (raw.get("label") or "").strip() or None,
                "description": (raw.get("description") or "").strip() or None,
                "feature": feature,
                "source": {
                    "type": type_,
                    "key": source_key,
                    **({"accepts": accepts} if accepts else {}),
                },
                "protocol": protocol,
                "unit": unit,
                "aggregate": aggregate,
                "range": range_,
                **({"within": "INSIDE", "kind": str(inside.pk)} if inside else {}),
                **({"path": own_path} if own_path else {}),
            }
        )
    return out


ORIGINS = ("COMPUTED", "JUDGED")


def _check_accepts(raw: object, name: str) -> list[dict] | None:
    """A SCALAR column's variants, normalized: ``{key, origin?, creator?, app?}`` each."""
    if not raw:
        return None
    if not isinstance(raw, list):
        raise ValueError(f"{name}: `accepts` is a list of variants")
    out = []
    for variant in raw:
        key = str((variant or {}).get("key") or "").strip()
        if not scalar_logic.KEY.match(key):
            raise ValueError(
                f"{name}: a variant names a scalar key, `<namespace>/<name>`, not {key!r}"
            )
        origin = variant.get("origin") or None
        if origin is not None and origin not in ORIGINS:
            raise ValueError(
                f"{name}: a variant's origin is one of {', '.join(ORIGINS)}"
            )
        normalized = {
            "key": key,
            "origin": origin,
            "creator": str(variant["creator"]) if variant.get("creator") else None,
            "app": variant.get("app") or None,
        }
        compact = {k: v for k, v in normalized.items() if v is not None}
        if compact in out:
            raise ValueError(f"{name}: variant {key!r} is accepted twice")
        out.append(compact)
    return out


def accepts_of(measure: dict) -> list[dict]:
    """The variants a SCALAR measure reads: its ``accepts``, else its one key."""
    return measure["source"].get("accepts") or [{"key": measure["source"]["key"]}]


@dataclasses.dataclass(frozen=True)
class ScalarFacts:
    """What a variant may ask of a scalar beside its key."""

    key: str
    origin: str
    creator: str | None
    app: str | None


def scalar_facts(pks: Iterable[int]) -> dict[int, ScalarFacts]:
    """Scalar → its key, origin, creator and app, in two queries."""
    pks = set(pks)
    if not pks:
        return {}
    judged = set(
        core_models.ScalarDataset.objects.filter(
            pk__in=pks,
            coordinate_system_id__in=core_models.Transformation.objects.filter(
                origin="JUDGED"
            ).values("input_id"),
        ).values_list("pk", flat=True)
    )
    return {
        pk: ScalarFacts(
            key=key,
            origin="JUDGED" if pk in judged else "COMPUTED",
            creator=str(creator) if creator is not None else None,
            app=app,
        )
        for pk, key, creator, app in core_models.ScalarDataset.objects.filter(
            pk__in=pks
        ).values_list(
            "pk", "key", "creator_id", "creator_client__release__app__identifier"
        )
    }


def accepted(measure: dict, facts: ScalarFacts | None) -> bool:
    """Whether a scalar is one of the variants the measure reads."""
    if facts is None:
        return False
    return any(
        variant["key"] == facts.key
        and variant.get("origin") in (None, facts.origin)
        and variant.get("creator") in (None, facts.creator)
        and variant.get("app") in (None, facts.app)
        for variant in accepts_of(measure)
    )


def same_path(one: dict | None, other: dict | None) -> bool:
    """Whether two paths walk the same way: same feature, protocol and steps."""
    if one is None or other is None:
        return False
    return all(one[k] == other[k] for k in ("feature", "protocol", "steps"))


def check_path(
    info: Info,
    raw: dict | None,
    kinds: Sequence[models.EntityKind],
    what: str,
) -> dict | None:
    """The row path normalized, or ``ValueError`` in prose; None stays None.

    Steps are the lineage page's: every field given must hold of a node further down (or the
    very next hop, when ``direct``). ``kinds`` are what the rows may be, as for measures.
    """
    from core.logic import graph as graph_logic
    from core.logic import lineage

    if raw is None:
        return None
    name = f"{what}, row path"
    feature = (raw.get("feature") or features.GENERAL).strip()
    if kinds and not any(
        feature in {f["key"] for f in features.declared(kind)} for kind in kinds
    ):
        raise ValueError(
            f"{name}: no kind it reads ({', '.join(k.label for k in kinds)}) declares a feature `{feature}`"
        )
    protocol = raw.get("protocol") or None
    if protocol is not None:
        recipe = get_for_org(models.Protocol, info, pk=protocol)
        if str(recipe.pk) in blinding.view_of(info).protocols:
            raise ValueError(f"{name}: you are blind to what '{recipe.name}' decides")
        protocol = str(recipe.pk)
    known = {*graph_logic.MODEL_BY_KEY, *lineage.NON_CONTAINER_MODELS}
    steps = []
    for raw_step in raw.get("steps") or []:
        node_kinds = [str(k) for k in raw_step.get("kinds") or []] or None
        if raw_step.get("origin") not in (None, *ORIGINS):
            raise ValueError(f"{name}: a step's origin is one of {', '.join(ORIGINS)}")
        if node_kinds and not set(node_kinds) <= known:
            raise ValueError(
                f"{name}: a step asks for a kind of data, one of {', '.join(sorted(known))}"
            )
        steps.append(
            {
                "app": (raw_step.get("app") or "").strip() or None,
                "action": (raw_step.get("action") or "").strip() or None,
                "kinds": node_kinds,
                "direct": bool(raw_step.get("direct")),
                # Only when asked: a path saved before them reads as the same path.
                **{k: raw_step[k] for k in ("origin", "key") if raw_step.get(k)},
            }
        )
    if len(steps) > lineage.MAX_STEPS:
        raise ValueError(f"{name}: at most {lineage.MAX_STEPS} steps")
    pick = raw.get("pick") or "ONLY"
    if pick not in PICKS:
        raise ValueError(f"{name}: pick is one of {', '.join(PICKS)}")
    return {
        "feature": feature,
        "protocol": protocol,
        "steps": steps,
        "pick": pick,
    }


def current(project: models.Project) -> models.ProjectReadout | None:
    return models.ProjectReadout.objects.filter(project=project).first()


def slot_kinds(project: models.Project, slot: str | None) -> list[models.EntityKind]:
    """What a readout's rows may be: the slot's kinds, else the kinds of its rows now."""
    layout = project.layout or []
    if slot is not None and slot not in {s["key"] for s in layout}:
        raise ValueError(
            f"The project has no slot `{slot}`; it has {sorted(s['key'] for s in layout) or 'none'}"
        )
    spec = next((s for s in layout if s["key"] == slot), layout[0] if layout else None)
    ids = (spec or {}).get("kinds") or []
    found = models.EntityKind.objects.filter(
        organization_id=project.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
        pk__in=ids,
    )
    if ids:
        return list(found)
    rows = design.subjects(project, slot)
    return list(models.EntityKind.objects.filter(entities__pk__in=rows).distinct())


def set_readout(
    info: Info,
    project: models.Project,
    slot: str | None,
    measures: Sequence[dict],
    path: dict | None = None,
    computed_only: bool = False,
) -> models.ProjectReadout:
    """A new version of the readout, unless it would read as the current one does."""
    if not blinding.is_owner(info, project):
        raise ValueError("Only the project's owner sets its readout")
    if project.pk in blinding.view_of(info).projects:
        raise ValueError("You are blind to this project; its owner sets its readout")
    kinds = slot_kinds(project, slot)
    what = f"Readout of '{project.name}'"
    checked_path = check_path(info, path, kinds, what)
    checked = check_measures(info, measures, kinds, what, path=checked_path)
    with transaction.atomic():
        latest = (
            models.ProjectReadout.objects.select_for_update()
            .filter(project=project)
            .first()
        )
        if (
            latest is not None
            and latest.slot == slot
            and latest.measures == checked
            and latest.path == checked_path
            and latest.computed_only == computed_only
        ):
            return latest
        ctx = CreationContext.from_info(info)
        return models.ProjectReadout.objects.create(
            organization=ctx.organization,
            project=project,
            version=(latest.version + 1) if latest else 1,
            slot=slot,
            measures=checked,
            path=checked_path,
            computed_only=computed_only,
            creator=ctx.user,
        )


# --- values ---------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Value:
    magnitude: float | None = None
    unit: str | None = None
    code: str | None = None
    at: datetime.datetime | None = None
    #: The scalar it is, where it is one.
    scalar: int | None = None
    #: The shape it counts, where it is a mark drawn as one.
    shape: int | None = None


@dataclasses.dataclass(frozen=True)
class Found:
    """A table at the end of a row's path, and the way to it."""

    table: int
    #: The measurement the data was taken in.
    event: int | None
    #: The way down: the measured data first, the table last, `(kind, pk)` each.
    trail: tuple[tuple[str, int], ...]


@dataclasses.dataclass
class PlanColumn:
    """One TABLE measure in a member's plan: result column `v{index}` (and `c{index}`, its text)."""

    measure: str
    column: str
    #: `value * factor` is the value in `unit`.
    factor: float
    unit: str | None


@dataclasses.dataclass
class RowPlan:
    """What a client runs for a member's TABLE columns: `sql` over the table's Parquet (its URL
    bound). One result row per row of the table: `k` its key, then `v{i}`/`c{i}` per column."""

    found: Found
    store: int
    sql: str
    columns: list[PlanColumn]


@dataclasses.dataclass
class CellPlan:
    """(A TABLE column down its own path) What a client runs for one member's value: `sql` over
    the table's Parquet (its URL bound), one result row: `v0` the value, `c0` its text, `n` rows."""

    found: Found
    store: int
    sql: str
    column: str
    #: `v0 * factor` is the value in `unit` (COUNT: 1).
    factor: float
    unit: str | None
    aggregate: str


@dataclasses.dataclass
class Cell:
    measure: str
    value: float | None = None
    unit: str | None = None
    code: str | None = None
    count: int = 0
    warnings: list[str] = dataclasses.field(default_factory=list)
    scalars: list[int] = dataclasses.field(default_factory=list)
    #: (A TABLE column down its own path) What the client runs for its value.
    plan: CellPlan | None = None


@dataclasses.dataclass
class Row:
    entity: int
    groups: list[str]
    cells: list[Cell]
    #: (A path) What the client runs for the TABLE columns; none when no table was chosen.
    plan: RowPlan | None = None
    #: (A path) Every table it ends at, oldest first, the planned one included.
    candidates: list[Found] = dataclasses.field(default_factory=list)
    #: (A path) Why it reads no table, or reads one with doubt.
    warnings: list[str] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class PathOptions:
    """What a step can ask, from what lies below the page's measured data."""

    apps: list[str]
    kinds: list[str]


@dataclasses.dataclass(frozen=True)
class Draft:
    """Rules nobody saved."""

    slot: str | None
    measures: Sequence[dict]
    path: dict | None
    computed_only: bool = False


@dataclasses.dataclass
class Table:
    readout: models.ProjectReadout | None
    total: int
    rows: list[Row]
    #: Whether the reader is blind to the project: members coded, no groups, some columns withheld.
    coded: bool = False
    #: The measures read, in column order: the version's, or the draft's as checked.
    measures: list[dict] = dataclasses.field(default_factory=list)
    #: The row path read, as checked.
    path: dict | None = None
    #: (A draft) What its steps can ask.
    options: PathOptions | None = None


def _protocols(event_ids: Iterable[int]) -> dict[int, str | None]:
    """Each measurement's protocol id."""
    return {
        pk: str(protocol) if protocol else None
        for pk, protocol in models.Event.objects.filter(
            pk__in=set(event_ids)
        ).values_list("pk", "protocol_id")
    }


def _resting(
    organization: "Organization", nodes: Iterable[tuple[str, int]]
) -> set[tuple[str, int]]:
    """Which of these are judged, or were made from something that is."""
    from core.logic import lineage

    found = lineage.judgements(nodes, organization=organization)
    if found.truncated:
        raise ValueError(
            "Too much lies above this data to tell what rests on a judgement: read fewer members at once"
        )
    return found.resting


def _left_out(count: int, what: str) -> str:
    return (
        f"1 {what} left out: it rests on a judgement"
        if count == 1
        else f"{count} {what}s left out: they rest on a judgement"
    )


def _computed_values(
    organization: "Organization", values: dict[tuple[int, str], list[Value]]
) -> dict[tuple[int, str], list[str]]:
    """Drop the values resting on a judgement, in place; what to say of each cell that lost one."""

    def nodes(value: Value) -> list[tuple[str, int]]:
        return [
            *([("scalardataset", value.scalar)] if value.scalar is not None else []),
            *([("annotation", value.shape)] if value.shape is not None else []),
        ]

    resting = _resting(
        organization, {n for held in values.values() for v in held for n in nodes(v)}
    )
    notes = {}
    for key, held in values.items():
        kept = [v for v in held if not resting.intersection(nodes(v))]
        if len(kept) < len(held):
            notes[key] = [_left_out(len(held) - len(kept), "value")]
            values[key] = kept
    return notes


def _newest_scalars(pks: Iterable[int]) -> dict[int, int]:
    """Each scalar → the newest scalar correcting it (itself when none does)."""
    head = {pk: pk for pk in pks}
    frontier = set(head)
    while frontier:
        step = dict(
            core_models.ScalarDataset.objects.filter(
                supersedes_id__in=frontier
            ).values_list("supersedes_id", "pk")
        )
        for start, now in head.items():
            if now in step:
                head[start] = step[now]
        frontier = set(step.values())
    return head


def _feature_scalars(
    organization: int, rows: list[int], feats: set[str]
) -> dict[tuple[int, str], dict[int, int | None]]:
    """`(entity, feature)` → the scalars about it (newest corrections) → the measurement: those
    that MEASURE it, and those one hop below data measuring it or a shape marking it."""
    # (entity, feature) → scalar pk → the event it came with (None: no event, or by lineage)
    found: dict[tuple[int, str], dict[int, int | None]] = defaultdict(dict)
    direct = models.InstanceMention.objects.filter(
        verb="MEASURES",
        entity_id__in=rows,
        feature__in=feats,
        scalar__isnull=False,
    ).values_list("entity_id", "feature", "scalar_id", "event_id")
    for entity, feature, scalar, event in direct:
        found[(entity, feature)][scalar] = event
    # One hop down the lineage, batched: what a scalar was derived from is about the feature when
    # it is a shape that MARKS it, or data a measurement took of it (whose event the scalar keeps).
    # A scalar's derivation edge runs from its own space (`input`) to the source's.
    sources: list[
        tuple[int, str, int, int | None]
    ] = []  # entity, feature, source space, event
    marks = list(
        models.InstanceMention.objects.filter(
            verb="MARKS",
            entity_id__in=rows,
            feature__in=feats,
            annotation__isnull=False,
        ).values_list("entity_id", "feature", "annotation_id")
    )
    shape_spaces: dict[int, set[int]] = defaultdict(set)
    for annotation, space in core_models.DerivationShape.objects.filter(
        annotation_id__in={a for _, _, a in marks}
    ).values_list("annotation_id", "transformation__input_id"):
        shape_spaces[annotation].add(space)
    for entity, feature, annotation in marks:
        sources += [
            (entity, feature, -space, None) for space in shape_spaces[annotation]
        ]
    measured = models.InstanceMention.objects.filter(
        verb="MEASURES",
        entity_id__in=rows,
        feature__in=feats,
        anchor__isnull=False,
    ).values_list(
        "entity_id",
        "feature",
        "event_id",
        "anchor__dataset__coordinate_system_id",
        "anchor__table__coordinate_system_id",
        "anchor__sparse__coordinate_system_id",
    )
    for entity, feature, event, *spaces in measured:
        sources += [(entity, feature, space, event) for space in spaces if space]
    # A shape's edge names the scalar's own space directly (negative above); data's, its output.
    outputs = {space for _, _, space, _ in sources if space > 0}
    inputs_of: dict[int, set[int]] = defaultdict(set)
    for space, target in core_models.Transformation.objects.filter(
        output_id__in=outputs
    ).values_list("input_id", "output_id"):
        inputs_of[target].add(space)
    by_space: dict[int, list[int]] = defaultdict(list)
    wanted_spaces = {-s for _, _, s, _ in sources if s < 0} | {
        i for ins in inputs_of.values() for i in ins
    }
    for pk, space in core_models.ScalarDataset.objects.filter(
        organization_id=organization,
        coordinate_system_id__in=wanted_spaces,
    ).values_list("pk", "coordinate_system_id"):
        by_space[space].append(pk)
    for entity, feature, space, event in sources:
        for own in [-space] if space < 0 else inputs_of.get(space, ()):
            for scalar in by_space.get(own, ()):
                found[(entity, feature)].setdefault(scalar, event)
    # A link names the scalar as it was; it reads as its newest correction.
    newest = _newest_scalars({pk for held in found.values() for pk in held})
    for key, held in list(found.items()):
        found[key] = {newest[pk]: event for pk, event in held.items()}
    return found


def _scalar_values(
    organization: int, rows: list[int], measures: list[dict]
) -> dict[tuple[int, str], list[Value]]:
    """`(entity, measure key)` → the scalars it reads: those that MEASURE the feature, and those
    derived from a shape that MARKS it."""
    wanted = [
        m for m in measures if m["source"]["type"] == "SCALAR" and not m.get("path")
    ]
    if not wanted or not rows:
        return {}
    found = _feature_scalars(organization, rows, {m["feature"] for m in wanted})
    events = _protocols({e for held in found.values() for e in held.values() if e})
    scalars = {
        s.pk: s
        for s in core_models.ScalarDataset.objects.filter(
            pk__in={pk for held in found.values() for pk in held}
        ).only("pk", "key", "magnitude", "unit", "code", "created_at")
    }
    facts = scalar_facts(scalars)
    out: dict[tuple[int, str], list[Value]] = {}
    for measure in wanted:
        for entity in rows:
            values = []
            for pk, event in found.get((entity, measure["feature"]), {}).items():
                scalar = scalars[pk]
                if not accepted(measure, facts.get(pk)):
                    continue
                protocol = events[event] if event else None
                if measure["protocol"] and protocol != measure["protocol"]:
                    continue
                values.append(
                    Value(
                        magnitude=scalar.magnitude,
                        unit=scalar.unit,
                        code=scalar.code,
                        at=scalar.created_at,
                        scalar=pk,
                    )
                )
            out[(entity, measure["key"])] = values
    return out


def _inside(measure: dict) -> bool:
    return measure.get("within") == "INSIDE"


def _shapes_under(info: Info, annotations: set[int]) -> dict[int, set[int]]:
    """Each shape → the things the image it lies on is of: the images it was judged on, else every
    image it lies inside (decided spatially, as `relatedTo: INSIDE` does)."""
    from core import enums as core_enums
    from core.logic import space_graph

    shapes = (
        core_models.Annotation.objects.filter(pk__in=annotations)
        .select_related("collection__coordinate_system")
        .prefetch_related("collection__coordinate_system__axes")
    )
    images: dict[int, set[int]] = defaultdict(set)
    judged: dict[int, set[int]] = defaultdict(set)
    for shape_pk, dataset_pk in core_models.ArrayLens.objects.filter(
        judged_links__child_id__in=annotations
    ).values_list("judged_links__child_id", "dataset_id"):
        judged[shape_pk].add(dataset_pk)
    for shape in shapes:
        if judged.get(shape.pk):
            images[shape.pk] |= judged[shape.pk]
            continue
        under = space_graph.lenses_related_to(
            info, shape, core_enums.AnnotationLensRelation.INSIDE
        )
        images[shape.pk] |= set(
            core_models.ArrayLens.objects.filter(under).values_list(
                "dataset_id", flat=True
            )
        )
    of_image: dict[int, set[int]] = defaultdict(set)
    for image, entity in models.InstanceMention.objects.filter(
        verb="MEASURES",
        anchor__dataset_id__in={i for held in images.values() for i in held},
    ).values_list("anchor__dataset_id", "entity_id"):
        of_image[image].add(entity)
    return {
        shape: {entity for image in held for entity in of_image[image]}
        for shape, held in images.items()
    }


def _shape_scalars(organization: int, annotations: set[int]) -> dict[int, list[int]]:
    """Each shape → the scalars derived from it (one hop), as their newest corrections."""
    spaces: dict[int, set[int]] = defaultdict(set)
    for annotation, space in core_models.DerivationShape.objects.filter(
        annotation_id__in=annotations
    ).values_list("annotation_id", "transformation__input_id"):
        spaces[annotation].add(space)
    by_space: dict[int, list[int]] = defaultdict(list)
    for pk, space in core_models.ScalarDataset.objects.filter(
        organization_id=organization,
        coordinate_system_id__in={s for held in spaces.values() for s in held},
    ).values_list("pk", "coordinate_system_id"):
        by_space[space].append(pk)
    found = {a: [pk for s in held for pk in by_space[s]] for a, held in spaces.items()}
    newest = _newest_scalars({pk for held in found.values() for pk in held})
    return {a: [newest[pk] for pk in held] for a, held in found.items()}


def _marked_shapes(organization: int, kind: str, feature: str) -> set[int]:
    """The shapes that are a `kind`'s `feature`: classified as one, or marking one."""
    classified = models.ClassMention.objects.filter(
        organization_id=organization,
        verb="CLASSIFIES",
        kind_id=kind,
        feature=feature,
        annotation__isnull=False,
    ).values_list("annotation_id", flat=True)
    marked = models.InstanceMention.objects.filter(
        organization_id=organization,
        verb="MARKS",
        entity__kind_id=kind,
        feature=feature,
        annotation__isnull=False,
    ).values_list("annotation_id", flat=True)
    return set(classified) | set(marked)


def _inside_values(
    info: Info, organization: int, rows: list[int], measures: list[dict]
) -> tuple[dict[tuple[int, str], list[Value]], dict[tuple[int, str], list[str]]]:
    """`(entity, measure key)` → what INSIDE measures find on the data the entity is of, and the
    warnings for shapes that lie on data of several things."""
    wanted = [m for m in measures if _inside(m)]
    values: dict[tuple[int, str], list[Value]] = {}
    warnings: dict[tuple[int, str], list[str]] = {}
    if not wanted or not rows:
        return values, warnings
    shapes_of = {
        (kind, feature): _marked_shapes(organization, kind, feature)
        for kind, feature in {(m["kind"], m["feature"]) for m in wanted}
    }
    every = {a for held in shapes_of.values() for a in held}
    under = _shapes_under(info, every)
    wanted_rows = set(rows)
    scalars = (
        _shape_scalars(organization, every)
        if any(m["source"]["type"] == "SCALAR" for m in wanted)
        else {}
    )
    held = {
        s.pk: s
        for s in core_models.ScalarDataset.objects.filter(
            pk__in={pk for pks in scalars.values() for pk in pks}
        ).only("pk", "key", "magnitude", "unit", "code", "created_at")
    }
    facts = scalar_facts(held)
    for measure in wanted:
        found: dict[int, list[Value]] = defaultdict(list)
        shared: dict[int, int] = defaultdict(int)
        for shape in shapes_of[(measure["kind"], measure["feature"])]:
            things = under.get(shape, set())
            if len(things) > 1:
                for thing in things & wanted_rows:
                    shared[thing] += 1
                continue
            if not things or not (things & wanted_rows):
                continue
            (thing,) = things
            if measure["source"]["type"] == "MARKS":
                found[thing].append(Value(shape=shape))
                continue
            for pk in scalars.get(shape, []):
                scalar = held[pk]
                if accepted(measure, facts.get(pk)):
                    found[thing].append(
                        Value(
                            magnitude=scalar.magnitude,
                            unit=scalar.unit,
                            code=scalar.code,
                            at=scalar.created_at,
                            scalar=pk,
                        )
                    )
        for row in rows:
            values[(row, measure["key"])] = found.get(row, [])
            if shared.get(row):
                warnings[(row, measure["key"])] = [
                    f"{shared[row]} left out: they lie on data of several things; say which the image is of"
                ]
    return values, warnings


def _attribute_value(entity: models.Entity, key: str) -> Value | None:
    value = (entity.attributes or {}).get(key)
    if value is None:
        return None
    if isinstance(value, bool):
        return Value(code="true" if value else "false")
    if isinstance(value, (int, float)):
        spec = next((a for a in entity.kind.attributes or [] if a["key"] == key), {})
        return Value(magnitude=float(value), unit=spec.get("unit") or None)
    return Value(code=str(value))


def _quantity(value: Value, unit: str | None, ureg: pint.UnitRegistry) -> float:
    """`value`'s magnitude in `unit`; ``ValueError`` in prose when it cannot be."""
    assert value.magnitude is not None
    if unit is None or value.unit == unit:
        return value.magnitude
    if value.unit is None:
        raise ValueError(f"{value.magnitude:g} has no unit to give in {unit}")
    if ARBITRARY_UNIT in (value.unit, unit):
        raise ValueError(f"{value.magnitude:g} {value.unit} cannot be given in {unit}")
    try:
        return float(
            ureg.Quantity(value.magnitude, normalize_compact_units(value.unit))
            .to(normalize_compact_units(unit))
            .magnitude
        )
    except pint.DimensionalityError as error:
        raise ValueError(
            f"{value.magnitude:g} {value.unit} is not of the kind of quantity {unit} is"
        ) from error


def cell(measure: dict, values: list[Value]) -> Cell:
    """One measure's value of what was found, with what is wrong with it said, not thrown."""
    aggregate = measure["aggregate"]
    out = Cell(
        measure=measure["key"],
        count=len(values),
        scalars=[v.scalar for v in values if v.scalar is not None],
    )
    if aggregate == "COUNT":
        out.value = float(len(values))
        return out
    if not values:
        return out
    if aggregate == "ONLY" and len(values) > 1:
        out.warnings.append(
            f"{len(values)} values where it takes one: correct or retract all but one, or aggregate"
        )
        return out
    ureg = get_registry()
    if aggregate in ("ONLY", "LATEST"):
        picked = max(
            values,
            key=lambda v: v.at or datetime.datetime.min.replace(tzinfo=datetime.UTC),
        )
        if picked.code is not None:
            out.code = picked.code
            return out
        try:
            out.value = _quantity(picked, measure["unit"], ureg)
            out.unit = measure["unit"] or picked.unit
        except ValueError as error:
            out.warnings.append(str(error))
            return out
    else:
        quantities = [v for v in values if v.magnitude is not None]
        if len(quantities) < len(values):
            out.warnings.append(
                f"{len(values) - len(quantities)} codes left out: a {aggregate.lower()} is of quantities"
            )
        unit = measure["unit"] or next(
            (v.unit for v in sorted(quantities, key=lambda v: v.scalar or 0)), None
        )
        numbers = []
        for value in quantities:
            try:
                numbers.append(_quantity(value, unit, ureg))
            except ValueError as error:
                out.warnings.append(str(error))
        if not numbers:
            return out
        out.unit = unit
        out.value = {
            "MEAN": statistics.fmean,
            "MEDIAN": statistics.median,
            "MIN": min,
            "MAX": max,
            "SUM": sum,
        }[aggregate](numbers)
    range_ = measure.get("range")
    if range_ and out.value is not None:
        low, high = range_.get("min"), range_.get("max")
        if (low is not None and out.value < low) or (
            high is not None and out.value > high
        ):
            out.warnings.append(
                f"{out.value:g} is outside the plausible {'' if low is None else f'{low:g}'}…{'' if high is None else f'{high:g}'}"
            )
    return out


# --- table plans ----------------------------------------------------------------------------


def keyed_tables(datasets: set[int]) -> dict[int, list[int]]:
    """Each dataset → the tables its labels key (a dereference FIELD edge from its grid), never lineage."""
    from core.logic import graph as graph_logic

    # Several datasets may live on one grid (tiles of one stage): a key on it keys each.
    on_grid: dict[int, set[int]] = defaultdict(set)
    for grid, pk in core_models.ArrayDataset.objects.filter(
        pk__in=datasets
    ).values_list("coordinate_system_id", "pk"):
        on_grid[grid].add(pk)
    spaces: dict[int, set[int]] = defaultdict(set)
    for grid, space in core_models.Transformation.objects.filter(
        graph_logic.dereference_q(),
        graph_logic.field_part_q(),
        input_id__in=on_grid,
    ).values_list("input_id", "output_id"):
        for dataset in on_grid[grid]:
            spaces[dataset].add(space)
    table_of_space = dict(
        core_models.TableDataset.objects.filter(
            coordinate_system_id__in={s for held in spaces.values() for s in held}
        ).values_list("coordinate_system_id", "pk")
    )
    return {
        dataset: sorted(table_of_space[s] for s in held if s in table_of_space)
        for dataset, held in spaces.items()
    }


def _keying_datasets(tables: set[int]) -> dict[int, set[int]]:
    """Each table → the datasets whose labels key it: :func:`keyed_tables`, the other way."""
    from core.logic import graph as graph_logic

    table_of_space = dict(
        core_models.TableDataset.objects.filter(pk__in=tables).values_list(
            "coordinate_system_id", "pk"
        )
    )
    tables_on: dict[int, set[int]] = defaultdict(set)
    for grid, space in core_models.Transformation.objects.filter(
        graph_logic.dereference_q(),
        graph_logic.field_part_q(),
        output_id__in=table_of_space,
    ).values_list("input_id", "output_id"):
        tables_on[grid].add(table_of_space[space])
    out: dict[int, set[int]] = defaultdict(set)
    for grid, pk in core_models.ArrayDataset.objects.filter(
        coordinate_system_id__in=tables_on
    ).values_list("coordinate_system_id", "pk"):
        for table in tables_on[grid]:
            out[table].add(pk)
    return out


def _computed_tables(
    organization: "Organization",
    found: dict[int, list[Found]],
    notes: dict[int, list[str]],
) -> None:
    """Drop the tables resting on a judgement -- themselves, the way to them or a mask keying them -- in place."""
    keying = _keying_datasets({f.table for held in found.values() for f in held})

    def nodes(f: Found) -> set[tuple[str, int]]:
        return {
            ("tabledataset", f.table),
            *f.trail,
            *(("dataset", pk) for pk in keying.get(f.table, ())),
        }

    resting = _resting(
        organization, {n for held in found.values() for f in held for n in nodes(f)}
    )
    for row, held in found.items():
        kept = [f for f in held if not resting & nodes(f)]
        if len(kept) < len(held):
            notes[row].append(_left_out(len(held) - len(kept), "table"))
            found[row] = kept


def _measured_roots(
    rows: list[int], path: dict
) -> dict[int, list[tuple[int | None, tuple[str, int]]]]:
    """Each row → `(event, root)` for the data that MEASURES its path's feature (of its protocol)."""
    measured = list(
        models.InstanceMention.objects.filter(
            verb="MEASURES",
            entity_id__in=rows,
            feature=path["feature"],
            anchor__isnull=False,
        ).values_list("entity_id", "event_id", "anchor__dataset_id", "anchor__table_id")
    )
    protocols = (
        _protocols({e for _, e, _, _ in measured if e}) if path["protocol"] else {}
    )
    out: dict[int, list[tuple[int | None, tuple[str, int]]]] = defaultdict(list)
    for entity, event, dataset, table in measured:
        if path["protocol"] and (
            event is None or protocols.get(event) != path["protocol"]
        ):
            continue
        root = ("dataset", dataset) if dataset else ("tabledataset", table)
        if (event, root) not in out[entity]:
            out[entity].append((event, root))
    return out


def _path_tables(
    organization: "Organization",
    rows: list[int],
    path: dict,
    computed_only: bool = False,
) -> tuple[dict[int, list[Found]], dict[int, list[str]], set[int]]:
    """Each row → every table its path ends at, why a row may be missing some, and the rows with measured data.

    The path's steps walk the lineage from each measured root (:func:`lineage.path_matches`);
    a table matched is an end, and so is every table a matched dataset's labels key -- the
    hop the lineage never takes, so the path's last step can be the mask. A last step asking
    for a table crosses that hop too: from what the step before it matched, to the tables
    keyed there that it asks for (by app, key or origin; a keyed table matches no action).
    """
    from core.logic import lineage

    last = path["steps"][-1] if path["steps"] else None
    table_step = bool(last and last["kinds"] and "tabledataset" in last["kinds"])
    steps = _lineage_steps(path)
    roots = _measured_roots(rows, path)
    # Where keys are crossed from: the whole path's matches, or (a table step) the matches
    # of the steps before it, whose keyed tables the last step then asks of.
    keying = steps[:-1] if table_step else steps
    walked: dict[tuple[str, int], lineage.PathMatches] = {}
    lineage_ends: dict[tuple[str, int], lineage.PathMatches] = {}
    for held in roots.values():
        for _, root in held:
            if root not in walked:
                walked[root] = lineage.path_matches(
                    root, keying, organization=organization
                )
                lineage_ends[root] = (
                    lineage.path_matches(root, steps, organization=organization)
                    if table_step
                    else walked[root]
                )
    keyed = keyed_tables(
        {
            pk
            for matches in walked.values()
            for kind, pk in matches.trails
            if kind == "dataset"
        }
    )
    if (
        table_step
        and last
        and any(last.get(k) for k in ("app", "action", "key", "origin"))
    ):
        asked = core_models.TableDataset.objects.filter(
            pk__in={t for held in keyed.values() for t in held}
        )
        if last["action"]:
            asked = asked.none()
        if last["app"]:
            asked = asked.filter(creator_client__release__app__identifier=last["app"])
        if last.get("key"):
            asked = asked.filter(key=last["key"])
        allowed = set(asked.values_list("pk", flat=True))
        if last.get("origin"):
            judged = {
                pk
                for _, pk in lineage.judged_among(
                    (("tabledataset", t) for t in allowed), organization=organization
                )
            }
            allowed = judged if last["origin"] == "JUDGED" else allowed - judged
        keyed = {d: [t for t in held if t in allowed] for d, held in keyed.items()}
    found: dict[int, list[Found]] = {}
    notes: dict[int, list[str]] = defaultdict(list)
    for row in rows:
        ends: dict[int, Found] = {}
        for event, root in roots.get(row, []):
            matches = walked[root]
            if matches.truncated or lineage_ends[root].truncated:
                notes[row].append(
                    "Its data has more below than was walked: a table may be missing"
                )
            for (kind, pk), trail in lineage_ends[root].trails.items():
                if kind == "tabledataset":
                    ends.setdefault(pk, Found(pk, event, tuple(trail)))
            for (kind, pk), trail in matches.trails.items():
                if kind == "dataset":
                    for table in keyed.get(pk, []):
                        ends.setdefault(
                            table,
                            Found(table, event, (*trail, ("tabledataset", table))),
                        )
        found[row] = list(ends.values())
    if computed_only:
        _computed_tables(organization, found, notes)
    return found, notes, set(roots)


def path_options(
    organization: "Organization", rows: list[int], path: dict | None
) -> PathOptions:
    """The apps and kinds below the rows' measured data: what a step can usefully ask."""
    from core.logic import lineage

    start = path or {"feature": features.GENERAL, "protocol": None}
    roots = sorted(
        {root for held in _measured_roots(rows, start).values() for _, root in held}
    )
    walked = lineage.descendants(
        roots,
        organization=organization,
        down=lineage.MAX_DEPTH,
        limit=lineage.MAX_LIMIT,
        fanout=lineage.MAX_FANOUT,
    )
    nodes = [node for d in walked for node in d.nodes]
    apps = {node.app for node in nodes if node.app}
    kinds = {node.kind for node in nodes}
    datasets = {pk for _, pk in roots if _ == "dataset"} | {
        node.pk for node in nodes if node.kind == "dataset"
    }
    if any(keyed_tables(datasets).values()):
        kinds.add("tabledataset")
    return PathOptions(apps=sorted(apps), kinds=sorted(kinds))


def _unit_factor(column_unit: str | None, unit: str | None) -> float:
    """How a column's values become `unit`; ``ValueError`` in prose when they cannot."""
    if unit is None or column_unit == unit:
        return 1.0
    if column_unit is None:
        raise ValueError(f"the column declares no unit to give in {unit}")
    if ARBITRARY_UNIT in (column_unit, unit):
        raise ValueError(f"{column_unit} cannot be given in {unit}")
    ureg = get_registry()
    try:
        source, target = (
            normalize_compact_units(column_unit),
            normalize_compact_units(unit),
        )
        zero = ureg.Quantity(0.0, source).to(target).magnitude
        factor = ureg.Quantity(1.0, source).to(target).magnitude
    except pint.errors.PintError as error:
        raise ValueError(
            f"{column_unit} is not of the kind of quantity {unit} is"
        ) from error
    if zero != 0:
        raise ValueError(f"{column_unit} to {unit} is no plain factor")
    return float(factor)


def _tables_info(
    tables: set[int],
) -> tuple[dict[int, dict], dict[int, dict[str, str | None]], dict[int, str]]:
    """The tables' name, age and store; each one's columns → unit; each one's INDEX column."""
    info_of = {
        row["pk"]: row
        for row in core_models.TableDataset.objects.filter(pk__in=tables).values(
            "pk", "name", "created_at", "store_id"
        )
    }
    columns: dict[int, dict[str, str | None]] = defaultdict(dict)
    keys: dict[int, str] = {}
    for table, column, unit, axis in (
        core_models.Column.objects.filter(table_id__in=tables)
        .order_by("order")
        .values_list("table_id", "name", "unit", "axis_type")
    ):
        columns[table][column] = unit
        if axis == "INDEX":
            keys.setdefault(table, column)
    return info_of, columns, keys


def _choose(
    found: list[Found],
    info_of: dict[int, dict],
    notes: list[str],
    measured: bool,
    path: dict,
) -> tuple[list[Found], Found | None, list[str]]:
    """The tables a member's path ends at, oldest first; the one it reads; why none, or doubt."""
    candidates = sorted(found, key=lambda f: (info_of[f.table]["created_at"], f.table))
    warnings = list(dict.fromkeys(notes))
    if not candidates:
        warnings.append(
            "The path finds no table under its data"
            if measured
            else f"No data measures its {path['feature']}"
        )
        return candidates, None, warnings
    if len(candidates) > 1 and path["pick"] == "ONLY":
        warnings.append(
            f"The path ends at {len(candidates)} tables and reads only one: narrow a step, or read the newest or oldest"
        )
        return candidates, None, warnings
    return candidates, candidates[-1 if path["pick"] == "LATEST" else 0], warnings


def _lineage_steps(path: dict) -> list:
    from core.logic import lineage

    return [
        lineage.PathStep(
            app=step["app"],
            action=step["action"],
            kinds=tuple(step["kinds"]) if step["kinds"] else None,
            direct=step["direct"],
            origin=step.get("origin"),
            key=step.get("key"),
        )
        for step in path["steps"]
    ]


def _path_scalars(
    organization: "Organization", rows: list[int], path: dict
) -> dict[int, dict[int, int | None]]:
    """Each row → the scalars its path ends at (as their newest corrections) → the measurement."""
    from core.logic import lineage

    steps = _lineage_steps(path)
    roots = _measured_roots(rows, path)
    walked: dict[tuple[str, int], lineage.PathMatches] = {}
    out: dict[int, dict[int, int | None]] = defaultdict(dict)
    for row, held in roots.items():
        for event, root in held:
            if root not in walked:
                walked[root] = lineage.path_matches(
                    root, steps, organization=organization
                )
            for kind, pk in walked[root].trails:
                if kind == "scalardataset":
                    out[row].setdefault(pk, event)
    newest = _newest_scalars({pk for held in out.values() for pk in held})
    return {
        row: {newest[pk]: event for pk, event in held.items()}
        for row, held in out.items()
    }


def _down_path_values(
    organization: "Organization", rows: list[int], measures: list[dict]
) -> dict[tuple[int, str], list[Value]]:
    """`(entity, measure key)` → the scalars of its key that a SCALAR measure's path ends at."""
    wanted = [m for m in measures if m["source"]["type"] == "SCALAR" and m.get("path")]
    out: dict[tuple[int, str], list[Value]] = {}
    for measure in wanted:
        found = _path_scalars(organization, rows, measure["path"])
        candidates = {pk for held in found.values() for pk in held}
        facts = scalar_facts(candidates)
        scalars = {
            s.pk: s
            for s in core_models.ScalarDataset.objects.filter(
                pk__in={pk for pk in candidates if accepted(measure, facts.get(pk))},
            ).only("pk", "magnitude", "unit", "code", "created_at")
        }
        for row in rows:
            out[(row, measure["key"])] = [
                Value(
                    magnitude=scalars[pk].magnitude,
                    unit=scalars[pk].unit,
                    code=scalars[pk].code,
                    at=scalars[pk].created_at,
                    scalar=pk,
                )
                for pk in found.get(row, {})
                if pk in scalars
            ]
    return out


#: Members a column's value picker looks at: enough to see what lies there.
OPTION_MEMBERS = 200


@dataclasses.dataclass
class ValueOption:
    """A value found where a path ends: a scalar key, or a table's column."""

    source: str
    key: str
    unit: str | None
    #: How many of the members looked at have it.
    members: int
    low: float | None = None
    high: float | None = None
    #: (SCALAR) COMPUTED or JUDGED: one option per key, unit and origin.
    origin: str | None = None


@dataclasses.dataclass
class ValueOptions:
    options: PathOptions
    values: list[ValueOption]
    #: How many members were looked at.
    looked_at: int


def value_options(
    info: Info,
    project: models.Project,
    slot: str | None,
    raw_path: dict,
    computed_only: bool = False,
) -> ValueOptions:
    """What a column down `raw_path` can read for the slot's members: the scalars and table
    columns found where it ends, and what its next step can ask."""
    if project.pk in blinding.view_of(info).projects:
        raise ValueError(
            f"You are blind to '{project.name}'; its owner writes its rules"
        )
    path = check_path(
        info, raw_path, slot_kinds(project, slot), f"A column of '{project.name}'"
    )
    assert path is not None
    page = sorted(design.subjects(project, slot))[:OPTION_MEMBERS]
    organization = project.organization
    values: dict[tuple[str, ...], ValueOption] = {}
    if path["steps"]:
        scalars = _path_scalars(organization, page, path)
    else:
        about = _feature_scalars(organization.pk, page, {path["feature"]})  # pyright: ignore[reportAttributeAccessIssue]
        events = _protocols({e for held in about.values() for e in held.values() if e})
        scalars = {
            row: {
                pk: event
                for pk, event in about.get((row, path["feature"]), {}).items()
                if not path["protocol"]
                or (event and events.get(event) == path["protocol"])
            }
            for row in page
        }
    rows_of: dict[int, set[int]] = defaultdict(set)
    for row, held in scalars.items():
        for pk in held:
            rows_of[pk].add(row)
    if computed_only:
        for _, pk in _resting(organization, {("scalardataset", pk) for pk in rows_of}):
            del rows_of[pk]
    members_of: dict[tuple[str, ...], set[int]] = defaultdict(set)
    facts = scalar_facts(rows_of)
    for pk, key, magnitude, unit in core_models.ScalarDataset.objects.filter(
        pk__in=rows_of
    ).values_list("pk", "key", "magnitude", "unit"):
        origin = facts[pk].origin
        variant = ("SCALAR", key, unit or "", origin)
        option = values.setdefault(
            variant,
            ValueOption(source="SCALAR", key=key, unit=unit, members=0, origin=origin),
        )
        members_of[variant] |= rows_of[pk]
        if magnitude is not None:
            option.low = magnitude if option.low is None else min(option.low, magnitude)
            option.high = (
                magnitude if option.high is None else max(option.high, magnitude)
            )
    found, _, _ = _path_tables(organization, page, path, computed_only)
    _, columns, _ = _tables_info({f.table for held in found.values() for f in held})
    for row, held in found.items():
        for f in held:
            for name, unit in columns[f.table].items():
                values.setdefault(
                    ("TABLE", name),
                    ValueOption(source="TABLE", key=name, unit=unit, members=0),
                )
                members_of[("TABLE", name)].add(row)
    for option_key, members in members_of.items():
        values[option_key].members = len(members)
    return ValueOptions(
        options=path_options(organization, page, path),
        values=sorted(values.values(), key=lambda v: (-v.members, v.source, v.key)),
        looked_at=len(page),
    )


def inside_options(
    info: Info,
    project: models.Project,
    slot: str | None,
    kind: str,
    feature: str,
    computed_only: bool = False,
) -> ValueOptions:
    """What a column inside the members' data can read: the scalars of the shapes that are a
    `kind`'s `feature` on data of one member, and how many such shapes (MARKS)."""
    if project.pk in blinding.view_of(info).projects:
        raise ValueError(
            f"You are blind to '{project.name}'; its owner writes its rules"
        )
    inside = get_for_org(models.EntityKind, info, pk=kind)
    if feature not in {f["key"] for f in features.declared(inside)}:
        raise ValueError(f"{inside.label} declares no feature `{feature}`")
    page = sorted(design.subjects(project, slot))[:OPTION_MEMBERS]
    organization = project.organization_id  # pyright: ignore[reportAttributeAccessIssue]
    shapes = _marked_shapes(organization, str(inside.pk), feature)
    if computed_only:
        shapes -= {
            pk
            for _, pk in _resting(
                project.organization, {("annotation", pk) for pk in shapes}
            )
        }
    rows = set(page)
    # A shape on data of several things is no one's: left out, as the cells leave it out.
    on = {
        shape: next(iter(things))
        for shape, things in _shapes_under(info, shapes).items()
        if len(things) == 1 and things <= rows
    }
    values: dict[tuple[str, ...], ValueOption] = {}
    members_of: dict[tuple[str, ...], set[int]] = defaultdict(set)
    if on:
        values[("MARKS",)] = ValueOption(
            source="MARKS", key="", unit=None, members=len(set(on.values()))
        )
    scalars = _shape_scalars(organization, set(on))
    if computed_only:
        resting = _resting(
            project.organization,
            {("scalardataset", pk) for pks in scalars.values() for pk in pks},
        )
        scalars = {
            shape: [pk for pk in pks if ("scalardataset", pk) not in resting]
            for shape, pks in scalars.items()
        }
    held = dict(
        (pk, (key, magnitude, unit))
        for pk, key, magnitude, unit in core_models.ScalarDataset.objects.filter(
            pk__in={pk for pks in scalars.values() for pk in pks}
        ).values_list("pk", "key", "magnitude", "unit")
    )
    facts = scalar_facts(held)
    for shape, pks in scalars.items():
        for pk in pks:
            key, magnitude, unit = held[pk]
            origin = facts[pk].origin
            variant = ("SCALAR", key, unit or "", origin)
            option = values.setdefault(
                variant,
                ValueOption(
                    source="SCALAR", key=key, unit=unit, members=0, origin=origin
                ),
            )
            members_of[variant].add(on[shape])
            if magnitude is not None:
                option.low = (
                    magnitude if option.low is None else min(option.low, magnitude)
                )
                option.high = (
                    magnitude if option.high is None else max(option.high, magnitude)
                )
    for variant, members in members_of.items():
        values[variant].members = len(members)
    return ValueOptions(
        options=PathOptions(apps=[], kinds=[]),
        values=sorted(values.values(), key=lambda v: (-v.members, v.source, v.key)),
        looked_at=len(page),
    )


def cell_plans(
    organization: "Organization",
    rows: list[int],
    measures: list[dict],
    computed_only: bool = False,
) -> dict[tuple[int, str], tuple[CellPlan | None, list[str]]]:
    """`(entity, measure key)` → what the client runs for a TABLE column down its own path, and why
    there is nothing to run or it is in doubt."""
    out: dict[tuple[int, str], tuple[CellPlan | None, list[str]]] = {}
    for measure in measures:
        path = measure.get("path")
        if measure["source"]["type"] != "TABLE" or not path:
            continue
        found, notes, measured = _path_tables(organization, rows, path, computed_only)
        info_of, columns, _ = _tables_info(
            {f.table for held in found.values() for f in held}
        )
        column, aggregate = measure["source"]["key"], measure["aggregate"]
        for row in rows:
            _, chosen, warnings = _choose(
                found.get(row, []), info_of, notes.get(row, []), row in measured, path
            )
            out[(row, measure["key"])] = (None, warnings)
            if chosen is None:
                continue
            held = columns[chosen.table]
            if column not in held:
                out[(row, measure["key"])] = (
                    None,
                    [*warnings, f"Its table has no column `{column}`"],
                )
                continue
            count = aggregate == "COUNT"
            try:
                factor = 1.0 if count else _unit_factor(held[column], measure["unit"])
            except ValueError as error:
                out[(row, measure["key"])] = (None, [*warnings, f"`{column}`: {error}"])
                continue
            out[(row, measure["key"])] = (
                CellPlan(
                    found=chosen,
                    store=info_of[chosen.table]["store_id"],
                    sql=build_aggregate_sql(column, aggregate),
                    column=column,
                    factor=factor,
                    unit=None if count else measure["unit"] or held[column],
                    aggregate=aggregate,
                ),
                warnings,
            )
    return out


def row_plans(
    info: Info,
    project: models.Project,
    rows: list[int],
    measures: list[dict],
    path: dict,
    computed_only: bool = False,
) -> dict[int, tuple[RowPlan | None, list[Found], list[str], dict[str, list[str]]]]:
    """Each row → its plan, the tables its path ends at, its warnings, and each TABLE column's own."""
    wanted = [
        m for m in measures if m["source"]["type"] == "TABLE" and not m.get("path")
    ]
    found, notes, measured = _path_tables(
        project.organization, rows, path, computed_only
    )
    info_of, columns, keys = _tables_info(
        {f.table for held in found.values() for f in held}
    )

    out = {}
    for row in rows:
        candidates, chosen, warnings = _choose(
            found.get(row, []), info_of, notes.get(row, []), row in measured, path
        )
        per_column: dict[str, list[str]] = {}
        out[row] = (None, candidates, warnings, per_column)
        if chosen is None:
            continue
        held = columns[chosen.table]
        planned = []
        for measure in wanted:
            column = measure["source"]["key"]
            if column not in held:
                per_column[measure["key"]] = [f"Its table has no column `{column}`"]
                continue
            try:
                factor = _unit_factor(held[column], measure["unit"])
            except ValueError as error:
                per_column[measure["key"]] = [f"`{column}`: {error}"]
                continue
            planned.append(
                PlanColumn(
                    measure=measure["key"],
                    column=column,
                    factor=factor,
                    unit=measure["unit"] or held[column],
                )
            )
        plan = RowPlan(
            found=chosen,
            store=info_of[chosen.table]["store_id"],
            sql=build_rows_sql([c.column for c in planned], keys.get(chosen.table)),
            columns=planned,
        )
        out[row] = (plan, candidates, warnings, per_column)
    return out


def table(
    info: Info,
    project: models.Project,
    version: int | None = None,
    offset: int = 0,
    limit: int = 200,
    after: int | None = None,
    draft: Draft | None = None,
) -> Table:
    """The readout's rows by entity id, `limit` of them from `offset` or (steady while members
    come and go, as an export pages) from the first after the entity `after`.

    `draft` reads rules nobody saved: checked as `set_readout` would,
    stored nowhere (`Table.readout` stays None), with what its path's steps can ask."""
    readout = (
        models.ProjectReadout.objects.filter(project=project, version=version).first()
        if version is not None
        else current(project)
    )
    if version is not None and readout is None:
        raise ValueError(f"'{project.name}' has no readout version {version}")
    slot = readout.slot if readout else None
    measures: list[dict] = readout.measures if readout else []
    path: dict | None = readout.path if readout else None
    computed_only = readout.computed_only if readout else False
    view = blinding.view_of(info)
    coded = project.pk in view.projects
    if draft is not None:
        if coded:
            raise ValueError(
                f"You are blind to '{project.name}'; its owner writes its rules"
            )
        slot = draft.slot
        kinds = slot_kinds(project, slot)
        what = f"Draft readout of '{project.name}'"
        path = check_path(info, draft.path, kinds, what)
        measures = check_measures(info, draft.measures, kinds, what, path=path)
        computed_only = draft.computed_only
        readout = None
    every = sorted(design.subjects(project, slot))
    if coded:
        # By code, never by id: ids follow the order members were made, which may be the groups'.
        codes = blinding.assign_codes(project, every)
        every.sort(key=lambda pk: (len(codes[pk]), codes[pk]))
    if after is None:
        rest = every[max(offset, 0) :]
    elif coded:
        rest = every[every.index(after) + 1 :] if after in every else []
    else:
        rest = [pk for pk in every if pk > after]
    page = rest[: max(0, min(limit, MAX_ROWS))]
    withheld = _withheld(view, measures, path) if coded else {}
    if path and coded and path.get("protocol") in view.protocols:
        path = None
    groups = {} if coded else design.group_members(project)
    read = [m for m in measures if m["key"] not in withheld]
    own = [m for m in read if not _inside(m)]
    scalar_values = _scalar_values(project.organization_id, page, own)  # pyright: ignore[reportAttributeAccessIssue]
    inside_values, inside_warnings = _inside_values(
        info,
        project.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
        page,
        read,
    )
    marks: dict[tuple[int, str], list[Value]] = defaultdict(list)
    if any(m["source"]["type"] == "MARKS" for m in own):
        for entity, feature, shape in models.InstanceMention.objects.filter(
            verb="MARKS", entity_id__in=page
        ).values_list("entity_id", "feature", "annotation_id"):
            marks[(entity, feature)].append(Value(shape=shape))
    planned = row_plans(info, project, page, own, path, computed_only) if path else {}
    down_values = _down_path_values(project.organization, page, own)
    down_plans = cell_plans(project.organization, page, own, computed_only)
    # By measure key, but marks: by feature.
    left_out: dict[tuple[int, str], list[str]] = {}
    marks_left_out: dict[tuple[int, str], list[str]] = {}
    if computed_only:
        for values in (scalar_values, inside_values, down_values):
            left_out |= _computed_values(project.organization, values)
        marks_left_out = _computed_values(project.organization, marks)
    entities = models.Entity.objects.select_related("kind").in_bulk(page)
    rows = []
    for pk in page:
        cells = []
        for measure in measures:
            type_ = measure["source"]["type"]
            if measure["key"] in withheld:
                cells.append(
                    Cell(measure=measure["key"], warnings=[withheld[measure["key"]]])
                )
                continue
            if _inside(measure):
                made = cell(measure, inside_values.get((pk, measure["key"]), []))
                made.warnings += inside_warnings.get((pk, measure["key"]), [])
                made.warnings += left_out.get((pk, measure["key"]), [])
                cells.append(made)
                continue
            if type_ == "TABLE" and measure.get("path"):
                plan, warnings = down_plans.get((pk, measure["key"]), (None, []))
                cells.append(
                    Cell(measure=measure["key"], warnings=list(warnings), plan=plan)
                )
                continue
            if type_ == "TABLE":
                cells.append(
                    Cell(
                        measure=measure["key"],
                        warnings=planned[pk][3].get(measure["key"], [])
                        if pk in planned
                        else [
                            "The rows have no path to a table: give them one on the table page"
                        ],
                    )
                )
                continue
            if type_ == "SCALAR" and measure.get("path"):
                values = down_values.get((pk, measure["key"]), [])
            elif type_ == "SCALAR":
                values = scalar_values.get((pk, measure["key"]), [])
            elif type_ == "ATTRIBUTE":
                found = _attribute_value(entities[pk], measure["source"]["key"])
                values = [found] if found else []
            else:
                values = marks[(pk, measure["feature"])]
            made = cell(measure, values)
            made.warnings += (
                marks_left_out.get((pk, measure["feature"]), [])
                if type_ == "MARKS"
                else left_out.get((pk, measure["key"]), [])
            )
            cells.append(made)
        plan, candidates, warnings, _ = planned.get(pk, (None, [], [], {}))
        rows.append(
            Row(
                entity=pk,
                groups=[key for key, ids in groups.items() if pk in ids],
                cells=cells,
                plan=plan,
                candidates=candidates,
                warnings=warnings,
            )
        )
    return Table(
        readout=readout,
        total=len(every),
        coded=coded,
        rows=rows,
        measures=measures,
        path=path,
        options=path_options(project.organization, page, path)
        if draft is not None
        else None,
    )


def _withheld(
    view: "blinding.View", measures: list[dict], path: dict | None
) -> dict[str, str]:
    """Measure key → why a blind reader gets no column: it reads what the blinding hides."""
    out = {}
    path_hidden = bool(path and path.get("protocol") in view.protocols)
    for measure in measures:
        type_, key = measure["source"]["type"], measure["source"]["key"]
        if type_ in ("ATTRIBUTE", "TABLE") and key in view.attribute_keys:
            out[measure["key"]] = f"Withheld: you are blind to `{key}`"
        elif (measure.get("path") or {}).get("protocol") in view.protocols:
            out[measure["key"]] = (
                "Withheld: its path follows a protocol you are blind to"
            )
        elif type_ == "SCALAR" and measure.get("protocol") in view.protocols:
            out[measure["key"]] = "Withheld: it reads a protocol you are blind to"
        elif type_ == "TABLE" and path_hidden and not measure.get("path"):
            out[measure["key"]] = (
                "Withheld: the rows' path follows a protocol you are blind to"
            )
    return out


def record_export(
    info: Info,
    readout: models.ProjectReadout,
    table: "core_models.TableDataset",
    rows: int,
) -> models.ReadoutExport:
    """Say a table is what `readout` read: refused to anyone blind to its project."""
    project = readout.project
    if project.pk in blinding.view_of(info).projects:
        raise ValueError(
            f"You are blind to '{project.name}'; its readout is not yours to export"
        )
    if models.ReadoutExport.objects.filter(table=table).exists():
        raise ValueError(f"Table '{table.name}' is already a readout's export")
    ctx = CreationContext.from_info(info)
    return models.ReadoutExport.objects.create(
        organization=ctx.organization,
        readout=readout,
        table=table,
        rows=rows,
        creator=ctx.user,
    )
