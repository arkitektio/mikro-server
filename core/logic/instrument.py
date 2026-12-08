"""Instruments by content, and the states that name them."""

from authentikate.models import Organization
from django.contrib.auth.models import AbstractBaseUser
from django.db.models import QuerySet

from core import models
from lightpath.objects.models import LightpathGraphModel, instrument_ref
from optikit.inputs import OptikitStateInputModel
from optikit.models import OptikitStateModel


def ensure_instrument(
    organization: Organization,
    graph: LightpathGraphModel,
    creator: AbstractBaseUser | None = None,
) -> models.Instrument:
    """The stored instrument with this content: the existing one, or a new one."""
    instrument, _ = models.Instrument.objects.get_or_create(
        organization=organization,
        ref=instrument_ref(graph),
        defaults={"graph": graph.model_dump(mode="json"), "creator": creator},
    )
    return instrument


def instrument_graph(organization: Organization, ref: str) -> LightpathGraphModel:
    """The instrument a state names; it must have been stored first."""
    instrument = models.Instrument.objects.filter(
        organization=organization, ref=ref
    ).first()
    if instrument is None:
        raise ValueError(
            f"No instrument {ref} is stored. Store it first (`ensureInstrument`), or send it inline as `instrumentGraph`."
        )
    return LightpathGraphModel(**instrument.graph)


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


def acquired_dataset_ids(instrument: models.Instrument) -> QuerySet:
    """The ids of the array datasets with a state naming this instrument, as a subquery."""
    return models.OptikitState.objects.filter(
        anchor__organization_id=instrument.organization_id,
        anchor__dataset__isnull=False,
        state__instrument=instrument.ref,
    ).values("anchor__dataset_id")
