"""The light of one channel, off its recording: what lit it, and what reached the detector."""

from collections.abc import Iterable, Sequence

from core import models as core_models
from core.logic import light_path, recording
from entity.spectra import NM, Band, Light, Lit, overlap
from optikit.path import (
    Filter,
    Lamp,
    Laser,
    LightPathModel,
    LightRole,
    Sample,
    Stage,
    held_by,
)
from recordkit.reading import HeldRelation, Readout

#: Light for something else than being seen: it empties, switches or bleaches.
_NOT_TO_SEE = {
    LightRole.DEPLETION,
    LightRole.ACTIVATION,
    LightRole.MANIPULATION,
    LightRole.FOCUS,
    LightRole.REFERENCE,
}


def of(
    dataset: core_models.ArrayDataset, channels: Iterable[int | None]
) -> list[Light | None]:
    """The light of each channel (None: the dataset has no ``c``); None where the recording does not say."""
    channels = list(channels)
    row = getattr(dataset, "recording", None)
    if row is None or row.instrument is None:
        return [None] * len(channels)
    path = light_path.read_path(row.instrument)
    if path is None:
        return [None] * len(channels)
    return [_channel(row, path, channel) for channel in channels]


def _channel(
    row: core_models.Recording, path: LightPathModel, channel: int | None
) -> Light | None:
    try:
        placed, reads = recording.readouts_at(
            row, {} if channel is None else {"c": channel}
        )
    except ValueError:
        return None  # a position the recording does not know of
    lit: dict[str, Lit] = {}
    seen: list[Band] = []
    for read in reads:
        met = recording.lit_path(path, placed, read)
        if met is None:
            continue
        own_lit, own_seen = _light(met, read)
        lit |= {one.name: one for one in own_lit}
        seen += [band for band in own_seen if band not in seen]
    return Light(tuple(lit.values()), tuple(seen)) if lit or seen else None


def _light(path: LightPathModel, read: Readout) -> tuple[list[Lit], list[Band]]:
    stations = {element.id: _acting(element) for element in path.elements}
    samples = [k for k, e in stations.items() if isinstance(e, (Stage, Sample))]
    # After the sample: a mirror passed both ways is there too, a filter of the lamp is not.
    after: set[str] = set()
    queue = list(samples)
    while queue:
        at = queue.pop()
        for edge in path.edges:
            if edge.source == at and edge.target not in after:
                after.add(edge.target)
                queue.append(edge.target)

    sources = {k: e for k, e in stations.items() if isinstance(e, (Laser, Lamp))}
    giving = [one for one in read.held if one.gives_light]
    on = {one.part for one in giving if one.in_effect} or {
        one.part for one in giving if one.relation is HeldRelation.BEFORE
    }
    shone = {k: e for k, e in sources.items() if e.id in on}
    if not shone and len(sources) == 1:
        shone = sources  # several of which nobody said which one shone say nothing
    photons = max(
        [edge.photons or 1 for edge in path.edges if edge.target in samples],
        default=1,
    )
    lit = []
    for station, source in shone.items():
        roles = {
            LightRole(one.role.value)
            for one in giving
            if one.part == source.id and one.role is not None
        } or {r for e in path.edges if e.source == station for r in e.roles}
        if roles and roles <= _NOT_TO_SEE:
            continue
        bands: list[Band] = []
        if isinstance(source, Lamp):
            bands = _through(e for k, e in stations.items() if k not in after)
        nm = None if bands else _wavelength(source)
        if nm is None and not bands:
            continue
        sort = "laser" if isinstance(source, Laser) else "lamp"
        name = f"{nm:g} nm {sort}" if nm is not None else f"{bands[0].said()} {sort}"
        lit.append(Lit(name, nm, tuple(bands), photons))
    return lit, _through(e for k, e in stations.items() if k in after)


def _acting(element: object) -> object:
    """What acts at a station: what a changer had in the beam."""
    while not isinstance(element, (Stage, Sample)):
        held = held_by(element)
        if held is None:
            break
        element = held
    return element


def _wavelength(source: Laser | Lamp) -> float | None:
    for said in (source.config, source.nominal):
        if said is not None and said.wavelength is not None:
            return said.wavelength / NM
    return None


def _through(elements: Iterable[object]) -> list[Band]:
    """What light of these filters all let through; none: none of them says, or they contradict."""
    left: Sequence[Band] | None = None
    for element in elements:
        if not isinstance(element, Filter):
            continue
        said = (
            [element.config.band]
            if element.config is not None and element.config.band is not None
            else (element.nominal.bands or [] if element.nominal is not None else [])
        )
        bands = [Band(b.min / NM, b.max / NM) for b in said]
        if bands:
            left = bands if left is None else overlap(left, bands)
    return list(left or [])
