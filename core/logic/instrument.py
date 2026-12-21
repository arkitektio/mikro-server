"""Instruments by content, and the states that name them."""

from datetime import datetime
from typing import TypeVar

from authentikate.models import Organization
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import Max, Min, Q, QuerySet

from core import enums, models
from devicekit.models import (
    DeviceGraphModel,
    InstrumentStateModel,
    device_instrument_ref,
)
from lightpath.objects.models import LightpathGraphModel, instrument_ref
from mrkit import hardware as mr_hardware
from optikit.inputs import OptikitStateInputModel
from optikit.models import OptikitStateModel

Modality = enums.InstrumentModality

#: The spoke whose states name an instrument of each modality.
STATE_BY_MODALITY = {
    Modality.OPTICAL: models.OptikitState,
    Modality.MR: models.MrState,
    Modality.CT: models.CtState,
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
    """The ids of the array datasets acquired on an instrument with this part, as a subquery."""
    return models.OptikitState.objects.filter(
        anchor__organization_id=part.organization_id,
        anchor__dataset__isnull=False,
        state__instrument__in=list(
            part_instruments(part).values_list("ref", flat=True)
        ),
    ).values("anchor__dataset_id")


def ensure_device_instrument(
    organization: Organization,
    modality: Modality,
    graph: DeviceGraphModel,
    creator: AbstractBaseUser | None = None,
) -> models.Instrument:
    """The stored MR, CT or rig instrument with this content: the existing one, or a new one."""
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
    return instrument.graph


def instrument_graph(organization: Organization, ref: str) -> LightpathGraphModel:
    """The optical instrument a state names; it must have been stored first."""
    return LightpathGraphModel(**_stored(organization, Modality.OPTICAL, ref))


def resolve_state(
    organization: Organization,
    state: OptikitStateInputModel,
    creator: AbstractBaseUser | None = None,
) -> OptikitStateModel:
    """The state to store: its instrument stored and named by ref, its entries checked."""
    data = state.model_dump(exclude={"instrument_graph"})
    if state.instrument_graph is not None:
        data["instrument"] = ensure_instrument(
            organization, state.instrument_graph.to_graph(), creator
        ).ref
    resolved = OptikitStateModel(**data)
    if resolved.instrument is None:
        return resolved
    return resolved.against(instrument_graph(organization, resolved.instrument))


S = TypeVar("S", bound=InstrumentStateModel)


def resolve_device_state(
    organization: Organization,
    modality: Modality,
    state: InstrumentStateModel,
    stored: type[S],
    creator: AbstractBaseUser | None = None,
) -> S:
    """An MR, CT or rig state to store: its instrument stored and named by ref, its components checked."""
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
    """The ids of the array datasets with a state naming this instrument, as a subquery."""
    spoke = STATE_BY_MODALITY[Modality(instrument.modality)]
    return spoke.objects.filter(
        anchor__organization_id=instrument.organization_id,
        anchor__dataset__isnull=False,
        state__instrument=instrument.ref,
    ).values("anchor__dataset_id")


def setups_of_datasets(dataset_ids: list[int], organization_id: int) -> set[int]:
    """The setups whose revisions a state at an anchor of these datasets names."""
    refs: set[str] = set()
    for spoke in STATE_BY_MODALITY.values():
        refs.update(
            ref
            for ref in spoke.objects.filter(
                anchor__organization_id=organization_id,
                anchor__dataset_id__in=dataset_ids,
            ).values_list("state__instrument", flat=True)
            if ref
        )
    return set(
        models.Instrument.objects.filter(
            organization_id=organization_id, ref__in=refs, setup__isnull=False
        ).values_list("setup_id", flat=True)
    )


def setup_datasets(setup: models.Setup) -> Q:
    """The array datasets acquired on any revision of this setup."""
    q = Q(pk__in=[])
    for instrument in setup.instruments.all():
        q |= Q(id__in=acquired_dataset_ids(instrument))
    return q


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
