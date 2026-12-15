"""A project's readout: the measures each member is read by, and the table they make.

A readout is versioned (`ProjectReadout`, append-only) and holds rules, never values: every read
works the values out from what is recorded now. A measure reads one source on the row entity's
feature:

- ``SCALAR`` -- scalars of a key that MEASURE the feature, and those derived (one hop) from a shape
  that MARKS it: a pipeline measuring the AIS path's length is about the AIS without saying so;
- ``ATTRIBUTE`` -- the entity's own attribute (of the whole thing: ``general``);
- ``MARKS`` -- how many places are said to be the feature;
- ``TABLE`` -- a column of a table under the data that MEASURES the row (made from it, or keyed
  by a mask made from it), found by the measure's ``find`` rule. The server only *plans* it
  (which table, which statement, which unit factor); the client reads the Parquet and fills it.

A measure ``within`` INSIDE reads, instead of the row's own feature, the places inside the data
the row is of: shapes classified as (or marking) a feature of another kind (an AIS, a Neuron's)
lying on an image of the sample. A shape lies on the image it was traced on, else on the images it
is spatially inside; one on data of several things counts for none of them, with a warning.

A blinded user reads no values: the readout is what the blinding protects.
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
from entity.readout_sql import build_readout_sql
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
#: How many hops below the measured data a TABLE measure looks for tables.
TABLE_DEPTH = 4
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
) -> list[dict]:
    """The measures normalized, or ``ValueError`` in prose.

    ``kinds`` are what the rows may be: a measure's feature must be declared by one of them (by
    any, when none is known yet). A kind's own default measures name no protocol.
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
        if type_ != "TABLE" and any(raw.get(k) for k in ("find", "pick", "rows")):
            raise ValueError(
                f"{name}: only a TABLE source finds tables, picks or filters rows"
            )
        if type_ == "MARKS":
            source_key = None
        feature = (raw.get("feature") or features.GENERAL).strip()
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
        if type_ == "ATTRIBUTE" and kinds:
            declared = {a["key"] for kind in kinds for a in kind.attributes or []}
            if source_key not in declared:
                raise ValueError(
                    f"{name}: no kind it reads declares an attribute `{source_key}`; they declare {sorted(declared) or 'none'}"
                )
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
        if type_ == "TABLE" and aggregate == "LATEST":
            raise ValueError(
                f"{name}: a table's rows have no order; pick the table with `pick: LATEST` instead"
            )
        if type_ == "TABLE" and aggregate == "COUNT":
            unit = None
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
                "source": {"type": type_, "key": source_key},
                "protocol": protocol,
                "unit": unit,
                "aggregate": aggregate,
                "range": range_,
                **({"within": "INSIDE", "kind": str(inside.pk)} if inside else {}),
                **(_table_rule(info, name, raw) if type_ == "TABLE" else {}),
            }
        )
    return out


def _table_rule(info: Info, name: str, raw: dict) -> dict:
    """A TABLE measure's `find`, `pick` and `rows`, normalized; ``ValueError`` in prose."""
    find = raw.get("find") or {}
    made_with = find.get("made_with") or find.get("madeWith") or None
    if made_with is not None:
        app = (made_with.get("app") or "").strip()
        if not app:
            raise ValueError(f"{name}: `madeWith` names the app's identifier")
        made_with = {
            "app": app,
            "version": (made_with.get("version") or "").strip() or None,
        }
    classifies = find.get("classifies") or None
    if classifies is not None:
        kind = get_for_org(models.EntityKind, info, pk=classifies.get("kind"))
        feature = (classifies.get("feature") or features.GENERAL).strip()
        if feature not in {f["key"] for f in features.declared(kind)}:
            raise ValueError(f"{name}: {kind.label} declares no feature `{feature}`")
        classifies = {"kind": str(kind.pk), "feature": feature}
    measurement = find.get("measurement")
    if measurement is not None and (
        not isinstance(measurement, int) or measurement < 1
    ):
        raise ValueError(
            f"{name}: `measurement` counts from 1 (the row's first measurement)"
        )
    pick = raw.get("pick") or "ONLY"
    if pick not in PICKS:
        raise ValueError(f"{name}: pick is one of {', '.join(PICKS)}")
    rows = []
    for row in raw.get("rows") or []:
        column = (row.get("column") or "").strip()
        if not column or row.get("equals") is None:
            raise ValueError(
                f"{name}: a row filter names a column and the value it equals"
            )
        rows.append({"column": column, "equals": str(row["equals"])})
    return {
        "find": {
            "made_with": made_with,
            "name": (find.get("name") or "").strip() or None,
            "classifies": classifies,
            "measurement": measurement,
        },
        "pick": pick,
        "rows": rows,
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
    info: Info, project: models.Project, slot: str | None, measures: Sequence[dict]
) -> models.ProjectReadout:
    """A new version of the readout, unless it would read as the current one does."""
    if not blinding.is_owner(info, project):
        raise ValueError("Only the project's owner sets its readout")
    if project.pk in blinding.view_of(info).projects:
        raise ValueError("You are blind to this project; its owner sets its readout")
    checked = check_measures(
        info, measures, slot_kinds(project, slot), f"Readout of '{project.name}'"
    )
    with transaction.atomic():
        latest = (
            models.ProjectReadout.objects.select_for_update()
            .filter(project=project)
            .first()
        )
        if latest is not None and latest.slot == slot and latest.measures == checked:
            return latest
        ctx = CreationContext.from_info(info)
        return models.ProjectReadout.objects.create(
            organization=ctx.organization,
            project=project,
            version=(latest.version + 1) if latest else 1,
            slot=slot,
            measures=checked,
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


@dataclasses.dataclass(frozen=True)
class Found:
    """A table under a row's data, and how it was reached."""

    table: int
    #: The measurement the data was taken in.
    event: int | None
    #: The measured image the walk started from (none when the table itself was measured).
    image: int | None
    #: The mask whose labels key the table, when it was reached through one.
    mask: int | None


@dataclasses.dataclass
class Plan:
    """What a client runs to fill a TABLE cell: `sql` over the table's Parquet."""

    found: Found
    store: int
    column: str
    sql: str
    #: Bound after the Parquet URL, in order.
    params: list[str]
    #: `value * factor` is the cell's value in `unit` (COUNT: 1).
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
    #: (TABLE) What the client runs; the value fields stay empty until it does.
    plan: Plan | None = None
    #: (TABLE) Every table the rule matched, the planned one included.
    candidates: list[Found] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Row:
    entity: int
    groups: list[str]
    cells: list[Cell]


@dataclasses.dataclass
class Table:
    readout: models.ProjectReadout | None
    total: int
    withheld: bool
    rows: list[Row]
    #: The measures read, in column order: the version's, or the draft's as checked.
    measures: list[dict] = dataclasses.field(default_factory=list)


def _protocols(event_ids: Iterable[int]) -> dict[int, str | None]:
    """Each measurement's protocol id."""
    return {
        pk: str(protocol) if protocol else None
        for pk, protocol in models.Event.objects.filter(
            pk__in=set(event_ids)
        ).values_list("pk", "protocol_id")
    }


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


def _scalar_values(
    organization: int, rows: list[int], measures: list[dict]
) -> dict[tuple[int, str], list[Value]]:
    """`(entity, measure key)` → the scalars it reads: those that MEASURE the feature, and those
    derived from a shape that MARKS it."""
    wanted = [m for m in measures if m["source"]["type"] == "SCALAR"]
    if not wanted or not rows:
        return {}
    feats = {m["feature"] for m in wanted}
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
    events = _protocols({e for held in found.values() for e in held.values() if e})
    scalars = {
        s.pk: s
        for s in core_models.ScalarDataset.objects.filter(
            pk__in={pk for held in found.values() for pk in held}
        ).only("pk", "key", "magnitude", "unit", "code", "created_at")
    }
    out: dict[tuple[int, str], list[Value]] = {}
    for measure in wanted:
        for entity in rows:
            values = []
            for pk, event in found.get((entity, measure["feature"]), {}).items():
                scalar = scalars[pk]
                if scalar.key != measure["source"]["key"]:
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
    """Each shape → the things the image it lies on is of: the one it was traced on, else every
    image it lies inside (decided spatially, as `relatedTo: INSIDE` does)."""
    from core import enums as core_enums
    from core.logic import space_graph

    shapes = (
        core_models.Annotation.objects.filter(pk__in=annotations)
        .select_related("collection__coordinate_system")
        .prefetch_related("collection__coordinate_system__axes")
    )
    images: dict[int, set[int]] = defaultdict(set)
    traced = dict(
        core_models.ArrayLens.objects.filter(
            pk__in={s.traced_on_id for s in shapes if s.traced_on_id}
        ).values_list("pk", "dataset_id")
    )
    for shape in shapes:
        if shape.traced_on_id in traced:
            images[shape.pk].add(traced[shape.traced_on_id])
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
    shapes_of: dict[tuple[str, str], set[int]] = {}
    for kind, feature in {(m["kind"], m["feature"]) for m in wanted}:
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
        shapes_of[(kind, feature)] = set(classified) | set(marked)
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
                found[thing].append(Value())
                continue
            for pk in scalars.get(shape, []):
                scalar = held[pk]
                if scalar.key == measure["source"]["key"]:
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


def _tables_under(
    organization: "Organization", rows: list[int]
) -> tuple[dict[int, list[Found]], set[int]]:
    """Each row → every table under the data that MEASURES it, and the rows whose walk was cut short.

    Down the lineage from the measured data, then across the keys: a measurement table is
    keyed by a mask (a FIELD edge, never lineage), so it is found through each mask reached.
    """
    from core.logic import graph as graph_logic
    from core.logic import lineage

    measured = list(
        models.InstanceMention.objects.filter(
            verb="MEASURES", entity_id__in=rows, anchor__isnull=False
        ).values_list("entity_id", "event_id", "anchor__dataset_id", "anchor__table_id")
    )
    roots = {("dataset", d) for _, _, d, _ in measured if d} | {
        ("tabledataset", t) for _, _, _, t in measured if t
    }
    walked = lineage.descendants(
        sorted(roots),
        organization=organization,
        down=TABLE_DEPTH,
        limit=lineage.MAX_LIMIT,
        fanout=lineage.MAX_FANOUT,
    )
    below: dict[tuple[str, int], list[tuple[str, int]]] = {
        d.root: [(n.kind, n.pk) for n in d.nodes] for d in walked
    }
    cut = {d.root for d in walked if d.more}
    masks = {pk for kind, pk in roots if kind == "dataset"} | {
        pk for nodes in below.values() for kind, pk in nodes if kind == "dataset"
    }
    # Several datasets may live on one grid (tiles of one stage): a key on it keys each.
    on_grid: dict[int, set[int]] = defaultdict(set)
    for grid, pk in core_models.ArrayDataset.objects.filter(pk__in=masks).values_list(
        "coordinate_system_id", "pk"
    ):
        on_grid[grid].add(pk)
    keyed_spaces: dict[int, set[int]] = defaultdict(set)
    for grid, space in core_models.Transformation.objects.filter(
        graph_logic.dereference_q(),
        graph_logic.field_part_q(),
        input_id__in=on_grid,
    ).values_list("input_id", "output_id"):
        for mask in on_grid[grid]:
            keyed_spaces[mask].add(space)
    table_of_space = dict(
        core_models.TableDataset.objects.filter(
            coordinate_system_id__in={s for held in keyed_spaces.values() for s in held}
        ).values_list("coordinate_system_id", "pk")
    )
    keyed = {
        mask: [table_of_space[s] for s in spaces if s in table_of_space]
        for mask, spaces in keyed_spaces.items()
    }

    found: dict[int, dict[int, Found]] = defaultdict(dict)
    short: set[int] = set()
    for entity, event, dataset, table in measured:
        root = ("dataset", dataset) if dataset else ("tabledataset", table)
        if root in cut:
            short.add(entity)
        image = dataset or None
        # Derived data first: on a shared grid the key is the mask's, not the image's.
        reached = [*below.get(root, []), root]
        held = found[entity]
        for kind, pk in reached:
            if kind == "tabledataset":
                held.setdefault(
                    pk, Found(table=pk, event=event, image=image, mask=None)
                )
            elif kind == "dataset":
                for keyed_table in keyed.get(pk, []):
                    held.setdefault(
                        keyed_table,
                        Found(table=keyed_table, event=event, image=image, mask=pk),
                    )
    return {entity: list(held.values()) for entity, held in found.items()}, short


def _ordinals(rows: list[int]) -> dict[int, dict[int, int]]:
    """Each row → its measurements, numbered from 1 by when they started (unstarted last)."""
    pairs = set(
        models.InstanceMention.objects.filter(
            verb="MEASURES", entity_id__in=rows, event__isnull=False
        ).values_list("entity_id", "event_id")
    )
    starts = dict(
        models.Event.objects.filter(pk__in={e for _, e in pairs}).values_list(
            "pk", "start"
        )
    )
    events: dict[int, list[int]] = defaultdict(list)
    for entity, event in pairs:
        events[entity].append(event)
    return {
        entity: {
            event: n
            for n, event in enumerate(
                sorted(held, key=lambda e: (starts[e] is None, starts[e] or 0, e)),
                start=1,
            )
        }
        for entity, held in events.items()
    }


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


def table_cells(
    info: Info,
    project: models.Project,
    rows: list[int],
    measures: list[dict],
) -> dict[tuple[int, str], Cell]:
    """`(row, measure key)` → each TABLE measure's cell: its plan and candidates, or why it has none."""
    wanted = [m for m in measures if m["source"]["type"] == "TABLE"]
    if not wanted or not rows:
        return {}
    tables, short = _tables_under(project.organization, rows)
    ordinals = _ordinals(rows) if any(m["find"]["measurement"] for m in wanted) else {}
    every = {f.table for held in tables.values() for f in held}
    info_of = {
        row["pk"]: row
        for row in core_models.TableDataset.objects.filter(pk__in=every).values(
            "pk",
            "name",
            "created_at",
            "store_id",
            "creator_client__release__app__identifier",
            "creator_client__release__version",
        )
    }
    columns: dict[int, dict[str, str | None]] = defaultdict(dict)
    for table, column, unit in core_models.Column.objects.filter(
        table_id__in=every
    ).values_list("table_id", "name", "unit"):
        columns[table][column] = unit
    protocols = _protocols(
        {f.event for held in tables.values() for f in held if f.event}
    )
    masks = {f.mask for held in tables.values() for f in held if f.mask}
    marked: dict[tuple[str, str], set[int]] = {}
    for kind, feature in {
        (m["find"]["classifies"]["kind"], m["find"]["classifies"]["feature"])
        for m in wanted
        if m["find"]["classifies"]
    }:
        classified = models.ClassMention.objects.filter(
            verb="CLASSIFIES",
            kind_id=kind,
            feature=feature,
            segmentation__dataset_id__in=masks,
        ).values_list("segmentation__dataset_id", flat=True)
        marking = models.InstanceMention.objects.filter(
            verb="MARKS",
            entity__kind_id=kind,
            feature=feature,
            segmentation__dataset_id__in=masks,
        ).values_list("segmentation__dataset_id", flat=True)
        marked[(kind, feature)] = set(classified) | set(marking)

    out: dict[tuple[int, str], Cell] = {}
    for measure in wanted:
        find, column = measure["find"], measure["source"]["key"]
        filters = [r["column"] for r in measure["rows"]]
        for row in rows:
            cell = Cell(measure=measure["key"])
            out[(row, measure["key"])] = cell
            held = tables.get(row, [])
            if row in short:
                cell.warnings.append(
                    "Its data has more below than was walked: a table may be missing"
                )
            matched = []
            for f in held:
                table = info_of[f.table]
                if measure["protocol"] and (
                    f.event is None or protocols.get(f.event) != measure["protocol"]
                ):
                    continue
                if find["measurement"] and (
                    f.event is None
                    or ordinals.get(row, {}).get(f.event) != find["measurement"]
                ):
                    continue
                made = find["made_with"]
                if made and (
                    table["creator_client__release__app__identifier"] != made["app"]
                    or (
                        made["version"]
                        and table["creator_client__release__version"] != made["version"]
                    )
                ):
                    continue
                if find["name"] and table["name"] != find["name"]:
                    continue
                classifies = find["classifies"]
                if (
                    classifies
                    and f.mask
                    not in marked[(classifies["kind"], classifies["feature"])]
                ):
                    continue
                if column not in columns[f.table] or any(
                    c not in columns[f.table] for c in filters
                ):
                    continue
                matched.append(f)
            cell.candidates = sorted(
                matched, key=lambda f: info_of[f.table]["created_at"]
            )
            if not matched:
                cell.warnings.append(
                    f"No table under its data matches ({len(held)} looked at)"
                    if held
                    else "No data measures it"
                )
                continue
            if len(matched) > 1 and measure["pick"] == "ONLY":
                cell.warnings.append(
                    f"{len(matched)} tables match and it reads ONLY one: narrow the rule, or pick FIRST or LATEST"
                )
                continue
            chosen = cell.candidates[-1 if measure["pick"] == "LATEST" else 0]
            try:
                factor = (
                    1.0
                    if measure["aggregate"] == "COUNT"
                    else _unit_factor(columns[chosen.table][column], measure["unit"])
                )
            except ValueError as error:
                cell.warnings.append(f"`{column}`: {error}")
                continue
            cell.plan = Plan(
                found=chosen,
                store=info_of[chosen.table]["store_id"],
                column=column,
                sql=build_readout_sql(column, measure["aggregate"], filters),
                params=[r["equals"] for r in measure["rows"]],
                factor=factor,
                unit=None
                if measure["aggregate"] == "COUNT"
                else measure["unit"] or columns[chosen.table][column],
                aggregate=measure["aggregate"],
            )
    return out


def table(
    info: Info,
    project: models.Project,
    version: int | None = None,
    offset: int = 0,
    limit: int = 200,
    after: int | None = None,
    draft: tuple[str | None, Sequence[dict]] | None = None,
) -> Table:
    """The readout's rows by entity id, `limit` of them from `offset` or (steady while members
    come and go, as an export pages) from the first after the entity `after`.

    `draft` = `(slot, measures)` reads rules nobody saved: checked as `set_readout` would,
    stored nowhere (`Table.readout` stays None)."""
    readout = (
        models.ProjectReadout.objects.filter(project=project, version=version).first()
        if version is not None
        else current(project)
    )
    if version is not None and readout is None:
        raise ValueError(f"'{project.name}' has no readout version {version}")
    slot = readout.slot if readout else None
    checked: list[dict] = []
    if draft is not None:
        slot = draft[0]
        checked = check_measures(
            info,
            draft[1],
            slot_kinds(project, slot),
            f"Draft readout of '{project.name}'",
        )
        readout = None
    every = sorted(design.subjects(project, slot))
    rest = (
        [pk for pk in every if pk > after]
        if after is not None
        else every[max(offset, 0) :]
    )
    page = rest[: max(0, min(limit, MAX_ROWS))]
    if project.pk in blinding.view_of(info).projects:
        return Table(
            readout=readout,
            total=len(every),
            withheld=True,
            rows=[Row(entity=pk, groups=[], cells=[]) for pk in page],
            measures=checked
            if draft is not None
            else readout.measures
            if readout
            else [],
        )
    measures: list[dict] = (
        checked if draft is not None else readout.measures if readout else []
    )
    groups = design.group_members(project)
    own = [m for m in measures if not _inside(m)]
    scalar_values = _scalar_values(project.organization_id, page, own)  # pyright: ignore[reportAttributeAccessIssue]
    inside_values, inside_warnings = _inside_values(
        info,
        project.organization_id,  # pyright: ignore[reportAttributeAccessIssue]
        page,
        measures,
    )
    marks: dict[tuple[int, str], int] = defaultdict(int)
    if any(m["source"]["type"] == "MARKS" for m in own):
        for entity, feature in models.InstanceMention.objects.filter(
            verb="MARKS", entity_id__in=page
        ).values_list("entity_id", "feature"):
            marks[(entity, feature)] += 1
    planned = table_cells(info, project, page, own)
    entities = models.Entity.objects.select_related("kind").in_bulk(page)
    rows = []
    for pk in page:
        cells = []
        for measure in measures:
            type_ = measure["source"]["type"]
            if _inside(measure):
                made = cell(measure, inside_values.get((pk, measure["key"]), []))
                made.warnings += inside_warnings.get((pk, measure["key"]), [])
                cells.append(made)
                continue
            if type_ == "TABLE":
                cells.append(planned[(pk, measure["key"])])
                continue
            if type_ == "SCALAR":
                values = scalar_values.get((pk, measure["key"]), [])
            elif type_ == "ATTRIBUTE":
                found = _attribute_value(entities[pk], measure["source"]["key"])
                values = [found] if found else []
            else:
                values = [Value()] * marks[(pk, measure["feature"])]
            cells.append(cell(measure, values))
        rows.append(
            Row(
                entity=pk,
                groups=[key for key, ids in groups.items() if pk in ids],
                cells=cells,
            )
        )
    return Table(
        readout=readout, total=len(every), withheld=False, rows=rows, measures=measures
    )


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
