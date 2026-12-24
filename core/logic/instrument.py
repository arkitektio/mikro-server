"""Instruments by content, and the states that name them."""

from datetime import datetime
from typing import TypeVar

from authentikate.models import Organization
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import Max, Min, Q, QuerySet

from core import enums, models
from core.logic import light_path as light_path_logic
from devicekit.models import (
    DeviceGraphModel,
    InstrumentStateModel,
    device_instrument_ref,
)
from emkit import hardware as em_hardware
from lightpath.objects.models import LightpathGraphModel, instrument_ref
from mrkit import hardware as mr_hardware
from optikit.inputs import OptikitStateInputModel
from optikit.models import OptikitStateModel
from recordkit.instrument import is_stored

Modality = enums.InstrumentModality

#: The spoke whose states name an instrument of each modality.
STATE_BY_MODALITY = {
    Modality.OPTICAL: models.OptikitState,
    Modality.MR: models.MrState,
    Modality.CT: models.CtState,
    Modality.EM: models.EmState,
    Modality.RIG: models.RigState,
}


def ensure_instrument(
    organization: Organization,
    graph: LightpathGraphModel,
    creator: AbstractBaseUser | None = None,
) -> models.Instrument:
    """The stored optical instrument with this content: the existing one, or a new one."""
    with transaction.atomic():
        instrument, created = models.Instrument.objects.get_or_create(
            organization=organization,
            ref=instrument_ref(graph),
            defaults={
                "graph": graph.model_dump(mode="json"),
                "modality": Modality.OPTICAL.value,
                "creator": creator,
            },
        )
        if created:
            index_parts(instrument, graph)
    return instrument


def index_parts(instrument: models.Instrument, graph: LightpathGraphModel) -> None:
    """Every keyed element as a part of this instrument; a key first seen makes the part.

    A key already seen as another kind is refused: one key is one piece of hardware.
    """
    for element in graph.elements:
        if not element.part_key:
            continue
        kind = element.kind.value
        part, _ = models.Part.objects.get_or_create(
            organization_id=instrument.organization_id,
            app="",
            scope="",
            key=element.part_key,
            defaults={
                "kind": kind,
                "label": element.label,
                "manufacturer": element.manufacturer,
                "model": element.model,
                "serial_number": element.serial_number,
            },
        )
        if part.kind != kind:
            raise ValueError(
                f"Part {part.key} is a {part.kind}, but element {element.id!r} keys it as a {kind}"
            )
        part.instruments.add(instrument)


def standing_for(part: models.Part) -> models.Part:
    """The part this one stands for: the one it was merged into, else itself."""
    return part.alias or part


def merge_parts(into: models.Part, parts: list[models.Part]) -> models.Part:
    """Make `parts` aliases of `into`; theirs follow. Keys, graphs and refs stay."""
    into = standing_for(into)
    with transaction.atomic():
        for part in parts:
            if part.pk == into.pk:
                continue
            part.aliases.update(alias=into)
            part.alias = into
            part.save(update_fields=["alias"])
    return into


def part_instruments(part: models.Part) -> QuerySet:
    """The instruments with this part, or any part merged into it."""
    part = standing_for(part)
    return models.Instrument.objects.filter(
        Q(parts=part) | Q(parts__alias=part)
    ).distinct()


def part_dataset_ids(part: models.Part) -> QuerySet:
    """The ids of the array datasets recorded with this part, as a subquery."""
    named_by = models.OptikitState.objects.filter(
        anchor__organization_id=part.organization_id,
        anchor__dataset__isnull=False,
        state__instrument__in=list(
            part_instruments(part).values_list("ref", flat=True)
        ),
    ).values("anchor__dataset_id")
    part = standing_for(part)
    recorded = light_path_logic.recorded_with(
        (Q(parts=part) | Q(parts__alias=part)) & Q(organization_id=part.organization_id)
    )
    return models.ArrayDataset.objects.filter(
        Q(id__in=named_by) | Q(id__in=recorded)
    ).values("id")


def ensure_device_instrument(
    organization: Organization,
    modality: Modality,
    graph: DeviceGraphModel,
    creator: AbstractBaseUser | None = None,
) -> models.Instrument:
    """The stored MR, CT, EM or rig instrument with this content: the existing one, or a new one."""
    if modality == Modality.OPTICAL:
        raise ValueError(
            "An optical instrument is a light path: store it with `ensureInstrument`."
        )
    instrument, _ = models.Instrument.objects.get_or_create(
        organization=organization,
        ref=device_instrument_ref(modality.value, graph),
        defaults={
            "graph": graph.model_dump(mode="json"),
            "modality": modality.value,
            "creator": creator,
        },
    )
    return instrument


def device_graph(modality: Modality, graph: dict) -> DeviceGraphModel:
    """A stored graph as its modality's own model: typed parts where the kit has them."""
    if modality == Modality.MR:
        return mr_hardware.device_graph(graph)
    if modality == Modality.EM:
        return em_hardware.device_graph(graph)
    return DeviceGraphModel(**graph)


def _stored(organization: Organization, modality: Modality, ref: str) -> dict:
    instrument = models.Instrument.objects.filter(
        organization=organization, ref=ref
    ).first()
    if instrument is None:
        raise ValueError(
            f"No instrument {ref} is stored. Store it first, or send it inline as `instrumentGraph`."
        )
    if instrument.modality != modality.value:
        raise ValueError(
            f"Instrument {ref} is {instrument.modality}, but a {modality.value} state names it."
        )
    if is_stored(instrument.graph):
        raise ValueError(
            f"Instrument {ref} is one that datasets are `recordedWith`: how it was set is said in their `recording`, not in a state."
        )
    return instrument.graph


def resolve_state(
    organization: Organization,
    state: OptikitStateInputModel,
    creator: AbstractBaseUser | None = None,
) -> OptikitStateModel:
    """The state to store: its instrument stored and named by ref, its entries checked."""
    data = state.model_dump(exclude={"instrument_graph", "light_path"})
    if state.light_path is not None:
        instrument, configs = light_path_logic.store_path(
            organization, state.light_path, creator
        )
        data |= {
            "instrument": instrument.ref,
            "path_config": configs,
            "stated": state.light_path.stated,
        }
        return OptikitStateModel(**data)
    if state.instrument_graph is not None:
        data["instrument"] = ensure_instrument(
            organization, state.instrument_graph.to_graph(), creator
        ).ref
    resolved = OptikitStateModel(**data)
    if resolved.instrument is None:
        return resolved
    graph = _stored(organization, Modality.OPTICAL, resolved.instrument)
    if light_path_logic.KEY in graph:
        if resolved.elements or resolved.beams:
            raise ValueError(
                f"Instrument {resolved.instrument} is a light path: send the state's `lightPath`, with each element's `config` on it."
            )
        light_path_logic.checked(graph, resolved)
        return resolved
    return resolved.against(LightpathGraphModel(**graph))


S = TypeVar("S", bound=InstrumentStateModel)


def resolve_device_state(
    organization: Organization,
    modality: Modality,
    state: InstrumentStateModel,
    stored: type[S],
    creator: AbstractBaseUser | None = None,
) -> S:
    """An MR, CT, EM or rig state to store: its instrument stored and named by ref, its components checked."""
    data = state.model_dump(exclude={"instrument_graph", "hardware"})
    inline = getattr(state, "hardware", None) or getattr(
        state, "instrument_graph", None
    )
    if inline is not None:
        data["instrument"] = ensure_device_instrument(
            organization, modality, inline, creator
        ).ref
    resolved = stored(**data)
    if resolved.instrument is None:
        return resolved
    graph = _stored(organization, modality, resolved.instrument)
    return resolved.against(device_graph(modality, graph))


def acquired_dataset_ids(instrument: models.Instrument) -> QuerySet:
    """The ids of the array datasets recorded with this instrument, or with a state naming it, as a subquery."""
    if is_stored(instrument.graph):
        return light_path_logic.recorded_with(Q(pk=instrument.pk))
    spoke = STATE_BY_MODALITY[Modality(instrument.modality)]
    return spoke.objects.filter(
        anchor__organization_id=instrument.organization_id,
        anchor__dataset__isnull=False,
        state__instrument=instrument.ref,
    ).values("anchor__dataset_id")


def setups_of_datasets(dataset_ids: list[int], organization_id: int) -> set[int]:
    """The setups a state at an anchor of these datasets names, by revision or by part."""
    refs: dict[tuple[int, datetime | None], set[str]] = {}
    for spoke in STATE_BY_MODALITY.values():
        rows = spoke.objects.filter(
            anchor__organization_id=organization_id,
            anchor__dataset_id__in=dataset_ids,
        ).values_list(
            "anchor__dataset_id",
            "anchor__dataset__acquisition_start",
            "state__instrument",
        )
        for dataset, taken, ref in rows:
            if ref:
                refs.setdefault((dataset, taken), set()).add(ref)
    setups = set(
        models.Instrument.objects.filter(
            organization_id=organization_id,
            ref__in=set().union(*refs.values()),
            setup__isnull=False,
        ).values_list("setup_id", flat=True)
    )
    for (_, taken), named in refs.items():
        setups |= light_path_logic.part_setups(
            Q(instruments__ref__in=named), taken, organization_id
        )
    for instrument, setup, taken in models.Recording.objects.filter(
        dataset__organization_id=organization_id,
        dataset_id__in=dataset_ids,
        instrument__isnull=False,
    ).values_list(
        "instrument_id", "instrument__setup_id", "dataset__acquisition_start"
    ):
        setups |= {setup} - {None}
        setups |= light_path_logic.part_setups(
            Q(instruments=instrument), taken, organization_id
        )
    return setups


def setup_datasets(setup: models.Setup) -> Q:
    """The array datasets acquired on any revision of this setup, or with a part while it was there."""
    q = Q(pk__in=[])
    for instrument in setup.instruments.all():
        q |= Q(id__in=acquired_dataset_ids(instrument))
    for held in light_path_logic.setup_parts(setup):
        q |= light_path_logic.taken_with(held) & light_path_logic.in_time(held)
    return q


def undated_datasets(setup: models.Setup) -> Q:
    """Taken with one of its parts, but nobody says when: they may be another setup's."""
    q = Q(pk__in=[])
    for held in light_path_logic.setup_parts(setup):
        if held.since is not None or held.until is not None:
            q |= light_path_logic.taken_with(held)
    return q & Q(acquisition_start__isnull=True) & ~setup_datasets(setup)


def in_use(instrument: models.Instrument) -> tuple[datetime | None, datetime | None]:
    """When its datasets were first and last acquired; nulls when none says."""
    span = models.ArrayDataset.objects.filter(
        id__in=acquired_dataset_ids(instrument)
    ).aggregate(first=Min("acquisition_start"), last=Max("acquisition_end"))
    return span["first"], span["last"]


def revisions(setup: models.Setup) -> list[models.Instrument]:
    """Its instruments in order of first use; one never used goes by when it was stored."""
    return sorted(
        setup.instruments.all(),
        key=lambda instrument: in_use(instrument)[0] or instrument.created_at,
    )
