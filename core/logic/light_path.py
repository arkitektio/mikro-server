"""Light paths in the database: stored once by content, their identifiers as parts."""

import re
from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from arkitekt_spec.blok.bsx import parse_bsx
from authentikate.vars import get_client
from django.db import transaction
from django.db.models import Count, Q, QuerySet

from core import enums, models
from core.creation import app_identifier_of
from devicekit.known import written_over
from optikit.flat import flat_graph
from optikit.imaging import ImagingModel, imaging
from optikit.path import (
    Changer,
    IdentifierModel,
    LightPathModel,
    OpticsModel,
    PartScope,
    join,
    path_ref,
    said,
    split,
)
from recordkit import instrument as recorded
from recordkit.instrument import InstrumentModel
from recordkit.parts import NOMINAL_BY_PART_KIND, Kind, part_kind

if TYPE_CHECKING:
    from authentikate.models import Organization
    from django.contrib.auth.models import AbstractBaseUser

    from lightpath.objects.models import LightpathGraphModel
    from optikit.models import OptikitStateModel

#: `Instrument.graph` of a light path; an instrument stored as a graph has no such key.
KEY = "light_path"

#: Part fields holding several facts, each entered and overwritten on its own.
GROUPS = ("nominal", "optics")


def caller() -> tuple[str, str | None]:
    """The app this request came through, and its release."""
    client = get_client()
    release = getattr(getattr(client, "release", None), "version", None)
    return app_identifier_of(client) or "", release  # pyright: ignore[reportArgumentType]


# ---- Parts ----


def _older(release: str | None, than: str | None) -> bool:
    def number(version: str | None) -> list[int]:
        return [int(n) for n in re.findall(r"\d+", version or "")[:3]]

    return bool(number(than)) and number(release) < number(than)


def describe_part(part: models.Part, facts: dict[str, Any], *, pin: bool) -> bool:
    """Write what is said of a part; True when it changed.

    `pin` is a person's word: those fields are no longer the app's to write. Facts left
    out, or None, stay as they are.
    """
    pinned = set(part.pinned)
    changed = False
    for name, value in facts.items():
        if value is None:
            continue
        if name in GROUPS:
            fresh = {
                key: item
                for key, item in value.items()
                if pin or f"{name}.{key}" not in pinned
            }
            own = fresh.keys() - {"basis"}
            pinned |= {f"{name}.{key}" for key in own} if pin else set()
            value = written_over(getattr(part, name) or {}, fresh, own if pin else ())
        elif pin:
            pinned.add(name)
        elif name in pinned:
            continue
        if getattr(part, name) != value:
            setattr(part, name, value)
            changed = True
    if set(part.pinned) != pinned:
        part.pinned = sorted(pinned)
        changed = True
    return changed


def ensure_part(
    organization: "Organization",
    identifier: IdentifierModel,
    kind: str,
    label: str | None = None,
    facts: dict[str, Any] | None = None,
    release: str | None = None,
) -> models.Part:
    """An app's part by its key: made, or updated with what the app now says of it.

    A release older than the one that described it last changes nothing.
    """
    said_now = {name: v for name, v in (facts or {}).items() if v is not None}
    first = {"label": label or identifier.value, "release": release, **said_now}
    with transaction.atomic():
        part, created = models.Part.objects.select_for_update().get_or_create(
            organization=organization,
            app=identifier.app,
            scope=identifier.scope.value,
            key=identifier.value,
            defaults={"kind": kind, **first},
        )
        if part.kind != kind:
            raise ValueError(
                f"Part {part.key!r} is a {part.kind}, but is named as a {kind}: one key is one piece of hardware."
            )
        if created or not said_now or _older(release, part.release):
            return part
        sold_as = part.nominal
        if describe_part(part, said_now, pin=False):
            part.release = release or part.release
            part.save()
            sold_otherwise(part, sold_as)
    return part


def sold_otherwise(part: models.Part, before: dict[str, Any] | None) -> None:
    """What was recorded with a part is searched by what it is sold as: keep that true."""
    from core.logic import recording_search  # which reads instruments with what is here

    if part.nominal != before:
        recording_search.refresh_nominal([part])


def standing(part: models.Part) -> models.Part:
    """The part this one stands for."""
    return part.alias or part


Parts = dict[tuple[str, str, str], models.Part]


def parts_of(instrument: models.Instrument) -> Parts:
    """The parts an instrument names, by app, scope and key."""
    return {
        (part.app, part.scope, part.key): part
        for part in instrument.parts.select_related("alias")  # pyright: ignore[reportAttributeAccessIssue]
    }


_NEAREST = (PartScope.UNIT, PartScope.PRODUCT, PartScope.SCHEMATIC)


def named(parts: Parts, identifiers: Iterable[IdentifierModel]) -> list[models.Part]:
    """The parts these identifiers name, the most specific first."""
    ordered = sorted(identifiers, key=lambda i: _NEAREST.index(i.scope))
    found = [parts.get((i.app, i.scope.value, i.value)) for i in ordered]
    return [part for part in found if part is not None]


def _part_kind(element: Any) -> str:  # noqa: ANN401 -- of an instrument or a light path
    """The kind the part of an element has."""
    return (
        part_kind(element.kind)
        if isinstance(element.kind, Kind)
        else element.kind.value
    )


def fill(element: Any, parts: Parts) -> None:  # noqa: ANN401 -- of an instrument or a light path
    """Complete an element's nominal values from its parts; a part wins over the file, but for what it only assumes."""
    member = NOMINAL_BY_PART_KIND.get(_part_kind(element))
    if member is None or "nominal" not in type(element).model_fields:
        return
    if member is None:
        return
    known: dict[str, Any] = {}
    if element.nominal is not None:
        known = element.nominal.model_dump(mode="json", exclude_none=True)
    for part in reversed(named(parts, element.identifiers)):
        for source in (part.alias, part) if part.alias else (part,):
            certain = {
                name.removeprefix("nominal.")
                for name in source.pinned
                if name.startswith("nominal.")
            }
            known = written_over(known, source.nominal or {}, certain)
    element.nominal = member.model_validate(known) if known else None


def check_facts(kind: str, facts: dict[str, Any]) -> dict[str, Any]:
    """What is said of a part, checked against its kind, in the spelling it is stored in."""
    checked = dict(facts)
    if facts.get("nominal") is not None:
        member = NOMINAL_BY_PART_KIND.get(kind)
        if member is None:
            raise ValueError(f"A {kind} has no nominal values.")
        checked["nominal"] = member.model_validate(said(facts["nominal"])).model_dump(
            mode="json", exclude_none=True
        )
    if facts.get("optics") is not None:
        checked["optics"] = OpticsModel.model_validate(
            said(facts["optics"])
        ).model_dump(mode="json", exclude_unset=True, exclude_none=True)
    if facts.get("view"):
        parse_bsx(facts["view"])
    return checked


# ---- Storing and reading ----

#: What a maker calls a part, kept with it too.
_MADE_BY = ("manufacturer", "model")


def register_parts[Whole: (LightPathModel, InstrumentModel)](
    organization: "Organization", path: Whole
) -> tuple[Whole, list[models.Part]]:
    """The parts a path or an instrument names, made or updated, and it without what they now hold."""
    app, release = caller()
    path = path.model_copy(deep=True)
    parts: list[models.Part] = []
    for identifier in path.identifiers:
        identifier.app = identifier.app or app
        whole = identifier.scope != PartScope.SCHEMATIC
        parts.append(
            ensure_part(organization, identifier, "BODY" if whole else "SCHEMATIC")
        )
    for element in path.walk():
        nominal = getattr(element, "nominal", None)
        for identifier in element.identifiers:
            identifier.app = identifier.app or app
        holder = next(
            (
                identifier
                for scope in (PartScope.PRODUCT, PartScope.UNIT)
                for identifier in element.identifiers
                if identifier.scope == scope
            ),
            None,
        )
        for identifier in element.identifiers:
            facts: dict[str, Any] = {}
            if identifier is holder:
                facts = {name: getattr(element, name, None) for name in _MADE_BY}
                if nominal is not None:
                    facts["nominal"] = nominal.model_dump(
                        mode="json", exclude_none=True
                    )
            if identifier.scope == PartScope.UNIT:
                facts["serial_number"] = getattr(element, "serial_number", None)
            parts.append(
                ensure_part(
                    organization,
                    identifier,
                    _part_kind(element),
                    element.label,
                    facts,
                    release,
                )
            )
        if holder is not None and nominal is not None:
            element.nominal = None  # pyright: ignore[reportAttributeAccessIssue]
    return path, parts


def store_path(
    organization: "Organization",
    path: LightPathModel,
    creator: "AbstractBaseUser | None" = None,
) -> tuple[models.Instrument, dict[str, dict]]:
    """The instrument holding this path's content, and how its elements were set."""
    turning = [e.id for e in path.walk() if getattr(e, "slots", None) is not None]
    if turning:
        raise ValueError(
            f"Changer {turning[0]!r} has `slots`, which only a dataset's `recordedWith` takes: here, say its `slot` and what was `active`."
        )
    with transaction.atomic():
        path, parts = register_parts(organization, path)
        content, configs = split(path)
        instrument = store_content(organization, content, creator)
        instrument.parts.add(*parts)  # pyright: ignore[reportAttributeAccessIssue]
    return instrument, configs


def store_content(
    organization: "Organization",
    content: LightPathModel,
    creator: "AbstractBaseUser | None" = None,
) -> models.Instrument:
    """The instrument with this content: the existing one, or a new one."""
    instrument, _ = models.Instrument.objects.get_or_create(
        organization=organization,
        ref=path_ref(content),
        defaults={
            "graph": {KEY: content.model_dump(mode="json", exclude_none=True)},
            "modality": enums.InstrumentModality.OPTICAL.value,
            "creator": creator,
        },
    )
    return instrument


#: What is kept of a part beside its key, as an export says it.
_KEPT = ("kind", "label", "manufacturer", "model", "serial_number", "nominal", "optics")


def stated_parts(instrument: models.Instrument) -> list[dict[str, Any]]:
    """The parts an instrument names, each with what is known of it: what its content leaves to them."""
    stated: list[dict[str, Any]] = []
    for part in sorted(
        parts_of(instrument).values(), key=lambda one: (one.app, one.scope, one.key)
    ):
        said_of = {name: getattr(part, name) for name in _KEPT}
        if part.alias is not None:
            # Merged into another: read as `fill` does, its own word before that one's.
            for name in _KEPT:
                said_of[name] = said_of[name] or getattr(part.alias, name)
            for name in GROUPS:
                said_of[name] = written_over(
                    getattr(part.alias, name) or {},
                    getattr(part, name) or {},
                    {
                        pin.partition(".")[2]
                        for pin in part.pinned
                        if pin.startswith(f"{name}.")
                    },
                )
        stated.append(
            {
                "app": part.app,
                "scope": part.scope,
                "key": part.key,
                **{name: value for name, value in said_of.items() if value},
            }
        )
    return stated


def import_parts(organization: "Organization", stated: list[dict[str, Any]]) -> None:
    """Make the parts an export states that are not known here. One that is stays as it is."""
    for one in stated:
        key = {"app": one["app"], "scope": one["scope"], "key": one["key"]}
        if models.Part.objects.filter(organization=organization, **key).exists():
            continue
        facts = {name: one[name] for name in _KEPT[2:] if one.get(name)}
        models.Part.objects.create(
            organization=organization,
            **key,
            kind=one["kind"],
            label=one.get("label") or one["key"],
            **check_facts(one["kind"], facts),
        )


def import_instrument(
    organization: "Organization",
    graph: dict,
    creator: "AbstractBaseUser | None" = None,
) -> models.Instrument:
    """Store a signed instrument as it is: its identifiers keep the app that issued them."""
    content = recorded.stored_instrument(graph)
    row, _ = models.Instrument.objects.get_or_create(
        organization=organization,
        ref=recorded.instrument_ref(content),
        defaults={
            "graph": {recorded.KEY: graph[recorded.KEY]},
            "modality": _modality(content).value,
            "creator": creator,
        },
    )
    _name_parts(organization, row, content)
    return row


def _name_parts(
    organization: "Organization",
    instrument: models.Instrument,
    content: LightPathModel | InstrumentModel,
) -> None:
    """Put down the parts a content names, by the app each of its identifiers is of."""
    held = [
        (i, "SCHEMATIC" if i.scope == PartScope.SCHEMATIC else "BODY", None)
        for i in content.identifiers
    ] + [(i, _part_kind(e), e.label) for e in content.walk() for i in e.identifiers]
    for identifier, kind, label in held:
        instrument.parts.add(ensure_part(organization, identifier, kind, label))  # pyright: ignore[reportAttributeAccessIssue]


def import_content(
    organization: "Organization",
    graph: dict,
    creator: "AbstractBaseUser | None" = None,
) -> models.Instrument:
    """Store a signed path as it is: its identifiers keep the app that issued them."""
    content = LightPathModel.model_validate(graph[KEY])
    instrument = store_content(organization, content, creator)
    _name_parts(organization, instrument, content)
    return instrument


def checked(graph: dict, state: "OptikitStateModel") -> LightPathModel:
    """A stored path as a state set it; refuses settings its elements do not have."""
    path = LightPathModel.model_validate(graph[KEY])
    configs = state.path_config or {}
    stray = set(configs) - {element.id for element in path.walk()}
    if stray:
        raise ValueError(
            f"The state sets {sorted(stray)}, which its light path does not have."
        )
    return LightPathModel.model_validate(
        join(path, configs, state.stated).model_dump(mode="json")
    )


def is_path(instrument: models.Instrument) -> bool:
    """Whether an instrument was stored as a light path."""
    return KEY in (instrument.graph or {})


def store_instrument(
    organization: "Organization",
    instrument: InstrumentModel,
    creator: "AbstractBaseUser | None" = None,
    name: str | None = None,
) -> models.Instrument:
    """The stored instrument with these parts: the existing one, which keeps its name, or a new one."""
    with transaction.atomic():
        content, parts = register_parts(organization, instrument)
        row, created = models.Instrument.objects.get_or_create(
            organization=organization,
            ref=recorded.instrument_ref(content),
            defaults={
                "graph": {
                    recorded.KEY: content.model_dump(mode="json", exclude_none=True)
                },
                "modality": _modality(content).value,
                "creator": creator,
                "name": name,
            },
        )
        if not created and name and not row.name:
            row.name = name
            row.save(update_fields=["name"])
        row.parts.add(*parts)  # pyright: ignore[reportAttributeAccessIssue]
    return row


def _modality(instrument: InstrumentModel) -> enums.InstrumentModality:
    """Which sort of machine its parts make; OTHER when they make several, or none."""
    found = {
        modality
        for modality, kinds in _MAKING.items()
        if kinds & {element.is_a for element in instrument.elements}
    }
    if not found and recorded.light_path(instrument) is not None:
        return enums.InstrumentModality.OPTICAL
    return found.pop() if len(found) == 1 else enums.InstrumentModality.OTHER


#: Which parts only one sort of machine has.
_MAKING: dict[enums.InstrumentModality, frozenset[Kind]] = {
    enums.InstrumentModality.OPTICAL: recorded.FOR_LIGHT,
    enums.InstrumentModality.EM: frozenset(
        {
            Kind.ELECTRON_SOURCE,
            Kind.ELECTRON_LENS,
            Kind.CORRECTOR,
            Kind.MONOCHROMATOR,
            Kind.ENERGY_FILTER,
            Kind.ION_COLUMN,
        }
    ),
    enums.InstrumentModality.CT: frozenset({Kind.XRAY_TUBE, Kind.GANTRY}),
    enums.InstrumentModality.MR: frozenset(
        {Kind.MAGNET, Kind.GRADIENT, Kind.COIL, Kind.SHIM}
    ),
    enums.InstrumentModality.RIG: frozenset(
        {Kind.ELECTRODE, Kind.HEADSTAGE, Kind.AMPLIFIER, Kind.STIMULATOR}
    ),
}


def read_instrument(row: models.Instrument) -> InstrumentModel:
    """A stored instrument, with what its parts are sold as."""
    instrument = recorded.stored_instrument(row.graph)
    parts = parts_of(row)
    for element in instrument.elements:
        fill(element, parts)
    return instrument


def read_path(
    instrument: models.Instrument, state: "OptikitStateModel | None" = None
) -> LightPathModel | None:
    """A stored path, with a state's settings and what its parts are sold as."""
    if recorded.is_stored(instrument.graph):
        return recorded.light_path(read_instrument(instrument))
    if not is_path(instrument):
        return None
    path = LightPathModel.model_validate(instrument.graph[KEY])
    if state is not None:
        path = join(path, state.path_config or {}, state.stated)
    parts = parts_of(instrument)
    for element in path.walk():
        fill(element, parts)
    return path


def graph_of(
    instrument: models.Instrument, path: LightPathModel | None = None
) -> "LightpathGraphModel":
    """A light path as the graph instruments had before."""
    parts = parts_of(instrument)

    def facts(identifiers: list[IdentifierModel]) -> dict[str, Any]:
        known: dict[str, Any] = {}
        for part in reversed(named(parts, identifiers)):
            for name in (
                "manufacturer",
                "model",
                "serial_number",
                "asset",
                "asset_pose",
            ):
                known[name] = getattr(standing(part), name) or known.get(name)
        return known

    read = path or read_path(instrument)
    if read is None:
        raise ValueError(f"Instrument {instrument.ref} is not a light path")
    return flat_graph(read, facts)


def imaged(
    dataset: models.ArrayDataset | None, path: LightPathModel
) -> list[ImagingModel]:
    """What each detector of a path saw, held against the image's own scale."""
    return imaging(path, _pixel(dataset) if dataset is not None else None)


def _pixel(dataset: models.ArrayDataset) -> float | None:
    """The dataset's pixel along x, in the unit `quantities.Length` counts in."""
    from core.logic import coordinate_system, graph
    from core.logic.coords import unit_factor
    from kanne_server.scalars import Length, canonical_base_unit

    lens = coordinate_system.whole_lens(dataset)
    scales = graph.lens_calibrations(lens)  # pyright: ignore[reportArgumentType]
    unit = canonical_base_unit(Length.reference_unit, Length.scale)
    for scale in scales:
        if not scale.canonical:
            continue
        for size in scale.sizes:
            if size.axis == "x" and (factor := unit_factor(size.unit, unit)):
                return size.size * factor
    return None


# ---- Setups: a search over parts, each for a time ----


def _joined(part: models.Part) -> Q:
    stands = standing(part)
    return Q(parts=stands) | Q(parts__alias=stands)


def recorded_with(which: Q) -> QuerySet:
    """The ids of the array datasets recorded with one of these instruments, as a subquery."""
    return models.Recording.objects.filter(
        instrument__in=models.Instrument.objects.filter(which), dataset__isnull=False
    ).values("dataset_id")


def taken_with(held: models.SetupPart) -> Q:
    """The array datasets acquired with a setup's part, while it was there."""
    organization_id = held.setup.organization_id  # pyright: ignore[reportAttributeAccessIssue]
    refs = models.Instrument.objects.filter(
        _joined(held.part), organization_id=organization_id
    ).values_list("ref", flat=True)
    named_by = models.OptikitState.objects.filter(
        anchor__organization_id=organization_id,
        anchor__dataset__isnull=False,
        state__instrument__in=list(refs),
    ).values("anchor__dataset_id")
    return Q(id__in=named_by) | Q(
        id__in=recorded_with(_joined(held.part) & Q(organization_id=organization_id))
    )


def in_time(held: models.SetupPart) -> Q:
    """Acquired while the part was there. A dataset with no date is in no bounded time."""
    q = Q()
    if held.since is not None:
        q &= Q(acquisition_start__gte=held.since)
    if held.until is not None:
        q &= Q(acquisition_start__lt=held.until)
    return q


def setup_parts(setup: models.Setup) -> list[models.SetupPart]:
    """A setup's parts, the longest there first."""
    rows = setup.parts.select_related("part__alias", "setup")  # pyright: ignore[reportAttributeAccessIssue]
    return sorted(rows, key=lambda r: (r.since is not None, r.since, r.pk))


def part_setups(named_by: Q, taken: datetime | None, organization_id: int) -> set[int]:
    """The setups with one of the parts `named_by` finds, at the time a dataset was taken."""
    parts = models.Part.objects.filter(named_by, organization_id=organization_id)
    stands = {part.alias_id or part.pk for part in parts}  # pyright: ignore[reportAttributeAccessIssue]
    rows = models.SetupPart.objects.filter(
        Q(part__in=stands) | Q(part__alias__in=stands),
        setup__organization_id=organization_id,
    )
    return {
        row.setup_id
        for row in rows
        if (row.since is None or (taken is not None and taken >= row.since))
        and (row.until is None or (taken is not None and taken < row.until))
    }


# ---- What else was seen in a changer ----


def alternatives(
    instrument: models.Instrument, changer: Changer
) -> list[tuple[Changer, int]]:
    """What the same changer had in the beam in other images, and in how many.

    The same one: the same id or its own unit, on a body with the same unit identifier.
    Seen, not installed: nobody recorded the slots that were never used.
    """
    bodies = [
        part.alias_id or part.pk  # pyright: ignore[reportAttributeAccessIssue]
        for part in instrument.parts.filter(kind="BODY", scope=PartScope.UNIT.value)  # pyright: ignore[reportAttributeAccessIssue]
    ]
    if not bodies:
        return []
    seen: dict[str, tuple[Changer, int]] = {}
    others = models.Instrument.objects.filter(
        Q(parts__in=bodies) | Q(parts__alias__in=bodies),
        organization_id=instrument.organization_id,
    ).distinct()
    counts = dict(
        models.OptikitState.objects.filter(
            anchor__organization_id=instrument.organization_id,
            state__instrument__in=list(others.values_list("ref", flat=True)),
        )
        .values_list("state__instrument")
        .annotate(Count("anchor__dataset", distinct=True))
    )
    for other in others.order_by("pk"):
        path = read_path(other)
        for element in path.walk() if path else ():
            if not isinstance(element, Changer) or element.id != changer.id:
                continue
            if element.active is None and not element.empty:
                continue
            key = f"{element.slot}:{_same(element)}"
            held, count = seen.get(key, (element, 0))
            seen[key] = (held, count + counts.get(other.ref, 0))
    return sorted(seen.values(), key=lambda row: (row[0].slot or "", -row[1]))


def _same(changer: Changer) -> str:
    active = changer.active
    if active is None:
        return ""
    ids = sorted(f"{i.app}:{i.scope.value}:{i.value}" for i in active.identifiers)
    return "|".join(ids) or active.label or active.id
