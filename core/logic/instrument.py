"""Instruments by content, and what was recorded with them."""

from datetime import datetime

from authentikate.models import Organization
from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import F, Max, Min, Q, QuerySet

from core import enums, models
from core.logic import light_path as light_path_logic
from devicekit.models import (
    DeviceGraphModel,
    device_instrument_ref,
)
from emkit import hardware as em_hardware
from lightpath.objects.models import LightpathGraphModel, instrument_ref
from mrkit import hardware as mr_hardware

Modality = enums.InstrumentModality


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


def part_setups(part: models.Part) -> QuerySet:
    """Where this part, or any merged into it, is or was: the latest first."""
    part = standing_for(part)
    return (
        models.SetupPart.objects.filter(
            Q(part=part) | Q(part__alias=part),
            setup__organization_id=part.organization_id,
        )
        .select_related("setup", "part")
        .order_by(F("since").desc(nulls_last=True), "-pk")
    )


def part_dataset_ids(part: models.Part) -> QuerySet:
    """The ids of the array datasets recorded with this part, as a subquery."""
    part = standing_for(part)
    return light_path_logic.recorded_with(
        (Q(parts=part) | Q(parts__alias=part)) & Q(organization_id=part.organization_id)
    )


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


def acquired_dataset_ids(instrument: models.Instrument) -> QuerySet:
    """The ids of the array datasets recorded with this instrument, as a subquery."""
    return light_path_logic.recorded_with(Q(pk=instrument.pk))


def setups_of_datasets(dataset_ids: list[int], organization_id: int) -> set[int]:
    """The setups the instruments of these datasets' recordings belong to, by revision or by part."""
    setups: set[int] = set()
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
