"""What each channel of a dataset shows, computed from the records (RFC-13 labelling).

Nothing here is stored. A channel's fluorophore comes from an asserted DETECTS, else its
name, else its spectrum against the fluorophores the sample's events put there; the kinds
it shows follow from the reagents that carried that fluorophore. A stored LABELS answers
only where nothing derives one, and a disagreement is reported, never resolved.
"""

import dataclasses
import datetime
from collections import defaultdict

from kante.types import Info
from pydantic import ValidationError

from core import models as core_models
from core.logic.channels import normalize
from core.scoping import get_for_org
from entity import enums, logic, models
from optikit.models import ChannelSpectrumModel, OptikitStateModel

#: How far a recorded wavelength may sit from a peak (pm): the Imaris converter's 25 nm.
TOLERANCE = 25_000

ASSERTED, NAME, SPECTRUM, DERIVED = (
    enums.ChannelEvidence.ASSERTED,
    enums.ChannelEvidence.NAME,
    enums.ChannelEvidence.SPECTRUM,
    enums.ChannelEvidence.DERIVED,
)


@dataclasses.dataclass
class Detected:
    kind: models.EntityKind
    source: enums.ChannelEvidence


@dataclasses.dataclass
class Shown:
    kind: models.EntityKind
    source: enums.ChannelEvidence
    via: models.EntityKind | None = None
    events: list[models.ProtocolEvent] = dataclasses.field(default_factory=list)
    asserted: bool = False


@dataclasses.dataclass
class Channel:
    index: int | None
    anchor: core_models.CoordinateAnchor | None
    name: str | None
    spectrum: ChannelSpectrumModel | None
    fluorophores: list[Detected] = dataclasses.field(default_factory=list)
    candidates: list[models.EntityKind] = dataclasses.field(default_factory=list)
    shows: list[Shown] = dataclasses.field(default_factory=list)
    conflict: str | None = None


@dataclasses.dataclass
class Labelling:
    channels: list[Channel]
    entities: list[models.Entity]
    acquired_at: datetime.datetime | None


@dataclasses.dataclass(frozen=True)
class _Pair:
    fluorophore: int
    target: int
    events: frozenset[int]


def fluorophore_of(kind: models.EntityKind) -> models.EntityKind | None:
    """What a kind makes glow: its fluorophore, or itself when it has an emission peak (DAPI)."""
    if kind.fluorophore_id is not None:
        return kind.fluorophore
    return kind if kind.emission_peak is not None else None


def _pairs(kinds: dict[int, tuple[models.EntityKind, set[int]]]) -> set[_Pair]:
    """Fluorophore -> target pairs. A secondary (targets a primary's host) passes on that primary's target."""
    hosts: dict[int, list[tuple[models.EntityKind, set[int]]]] = defaultdict(list)
    for kind, events in kinds.values():
        if kind.host_id is not None and kind.targets_id is not None:
            hosts[kind.host_id].append((kind, events))
    pairs = set()
    for kind, events in kinds.values():
        glow = fluorophore_of(kind)
        if glow is None or kind.targets_id is None:
            continue
        primaries = hosts.get(kind.targets_id)
        if primaries:
            for primary, primary_events in primaries:
                pairs.add(
                    _Pair(
                        glow.pk, primary.targets_id, frozenset(events | primary_events)
                    )
                )
        else:
            pairs.add(_Pair(glow.pk, kind.targets_id, frozenset(events)))
    return pairs


def _fits(kind: models.EntityKind, spectrum: ChannelSpectrumModel | None) -> bool:
    """Every recorded wavelength agrees with the fluorophore's peaks; at least one is recorded."""
    if spectrum is None:
        return False
    checks = []
    if spectrum.excitation is not None and kind.excitation_peak is not None:
        checks.append(abs(spectrum.excitation - kind.excitation_peak) <= TOLERANCE)
    if spectrum.emission is not None and kind.emission_peak is not None:
        checks.append(abs(spectrum.emission - kind.emission_peak) <= TOLERANCE)
    if spectrum.detection is not None and kind.emission_peak is not None:
        band = spectrum.detection
        checks.append(band.min <= kind.emission_peak <= band.max)
    return bool(checks) and all(checks)


def _named(kind: models.EntityKind, name: str | None) -> bool:
    said = normalize(name)
    return bool(said) and any(
        word and word in said for word in (normalize(kind.key), normalize(kind.label))
    )


def _spectrum(
    anchor: core_models.CoordinateAnchor | None,
) -> ChannelSpectrumModel | None:
    spoke = getattr(anchor, "microscope", None) if anchor is not None else None
    if spoke is None:
        return None
    try:
        return OptikitStateModel(**spoke.state).channel
    except ValidationError:
        return (
            None  # a state written before the model changed says nothing about spectra
        )


def _channels(dataset: core_models.ArrayDataset) -> list[Channel]:
    """One per index of the `c` axis (anchors exist only once something was said), or the whole dataset."""
    anchors = core_models.CoordinateAnchor.objects.filter(
        dataset=dataset
    ).select_related("channel_label", "microscope")
    by_coordinates = {
        tuple(sorted(a.coordinates.items())): a
        for a in anchors
        if set(a.coordinates) <= {"c"}
    }
    names = dataset.axis_names
    count = dataset.shape_list[names.index("c")] if "c" in names else None
    keys = (
        [((("c", i),), i) for i in range(count)] if count is not None else [((), None)]
    )
    channels = []
    for key, index in keys:
        anchor = by_coordinates.get(key)
        label = getattr(anchor, "channel_label", None) if anchor is not None else None
        channels.append(
            Channel(index, anchor, label.label if label else None, _spectrum(anchor))
        )
    return channels


def _assign(
    channels: list[Channel],
    candidates: dict[int, models.EntityKind],
    known: list[models.EntityKind],
) -> None:
    """Name first (the sample's fluorophores, else any ``known`` one), then spectrum; a spectral match counts only one-to-one."""
    for channel in [c for c in channels if not c.fluorophores]:
        named = [k for k in candidates.values() if _named(k, channel.name)]
        if not named:
            named = [k for k in known if _named(k, channel.name)]
        if len(named) == 1:
            channel.fluorophores.append(Detected(named[0], NAME))
    taken = {d.kind.pk for c in channels for d in c.fluorophores}
    undecided = [c for c in channels if not c.fluorophores]
    free = [k for pk, k in candidates.items() if pk not in taken]
    fits = {id(c): [k for k in free if _fits(k, c.spectrum)] for c in undecided}
    for channel in undecided:
        mine = fits[id(channel)]
        if len(mine) == 1 and sum(mine[0] in fits[id(c)] for c in undecided) == 1:
            channel.fluorophores.append(Detected(mine[0], SPECTRUM))
        else:
            channel.candidates = mine or list(candidates.values())


def channel_labelling(info: Info, dataset_id: str) -> Labelling:
    dataset = get_for_org(core_models.ArrayDataset, info, pk=dataset_id)
    channels = _channels(dataset)

    measures = models.InstanceMention.objects.filter(
        verb="MEASURES", anchor__dataset=dataset
    ).select_related("entity", "event", "anchor__dataset")
    entities = {m.entity_id: m.entity for m in measures}
    times = [t for t in (logic.acquired_at(m) for m in measures) if t is not None]
    acquired = max(times) if times else None

    context = logic.ancestor_ids(entities)
    events = logic.current_events(
        models.ProtocolEvent.objects.filter(
            organization_id=dataset.organization_id,
            participants__entity_id__in=context,
        )
    ).distinct()
    if acquired is not None:
        events = events.filter(start__lte=acquired)
    event_by_id = {e.pk: e for e in events}
    kinds: dict[int, tuple[models.EntityKind, set[int]]] = {}
    for participant in models.Participant.objects.filter(
        event_id__in=event_by_id
    ).select_related(
        "entity__kind__fluorophore", "entity__kind__targets", "entity__kind__host"
    ):
        kind = participant.entity.kind
        kinds.setdefault(kind.pk, (kind, set()))[1].add(participant.event_id)
    # A reporter line glows by itself (Thy1-YFP mouse): it shows its own kind.
    reporters = {
        e.kind.pk: e.kind
        for e in models.Entity.objects.filter(
            pk__in=context, kind__fluorophore__isnull=False
        ).select_related("kind__fluorophore")
    }

    asserted = models.ClassMention.objects.filter(
        anchor__in=[c.anchor for c in channels if c.anchor is not None],
        verb__in=["DETECTS", "LABELS"],
    ).select_related("kind__targets", "kind__fluorophore")
    said: dict[int, list[models.ClassMention]] = defaultdict(list)
    for mention in asserted:
        said[mention.anchor_id].append(mention)

    pairs = _pairs(kinds)
    pairs |= {_Pair(k.fluorophore_id, k.pk, frozenset()) for k in reporters.values()}
    kind_by_id = {k.pk: k for k, _ in kinds.values()} | reporters
    for pair in pairs:
        for pk in (pair.fluorophore, pair.target):
            if pk not in kind_by_id:
                kind_by_id[pk] = models.EntityKind.objects.get(pk=pk)

    for channel in channels:
        for mention in said.get(channel.anchor.pk if channel.anchor else -1, []):
            if mention.verb == "DETECTS":
                channel.fluorophores.append(Detected(mention.kind, ASSERTED))
    known = list(
        models.EntityKind.objects.filter(
            organization_id=dataset.organization_id, emission_peak__isnull=False
        ).select_related("targets")
    )
    _assign(channels, {p.fluorophore: kind_by_id[p.fluorophore] for p in pairs}, known)
    # A dye that binds something itself (DAPI -> DNA) needs no event.
    for channel in channels:
        for detected in channel.fluorophores:
            glow = detected.kind
            if glow.targets_id is not None:
                pairs.add(_Pair(glow.pk, glow.targets_id, frozenset()))
                kind_by_id.setdefault(glow.pk, glow)
                kind_by_id.setdefault(glow.targets_id, glow.targets)

    for channel in channels:
        derived: dict[int, Shown] = {}
        for detected in channel.fluorophores:
            for pair in pairs:
                if pair.fluorophore != detected.kind.pk:
                    continue
                shown = derived.setdefault(
                    pair.target, Shown(kind_by_id[pair.target], DERIVED, detected.kind)
                )
                shown.events = sorted(
                    {
                        *shown.events,
                        *(event_by_id[e] for e in pair.events if e in event_by_id),
                    },
                    key=lambda e: e.start,
                )
        labels = [
            m.kind
            for m in said.get(channel.anchor.pk if channel.anchor else -1, [])
            if m.verb == "LABELS"
        ]
        if derived:
            for kind in labels:
                if kind.pk in derived:
                    derived[kind.pk].asserted = True
            stray = [k.key for k in labels if k.pk not in derived]
            if stray:
                channel.conflict = (
                    f"Said to show {', '.join(stray)}, but the records say "
                    f"{', '.join(s.kind.key for s in derived.values())}"
                )
            channel.shows = list(derived.values())
        else:
            channel.shows = [Shown(kind, ASSERTED, asserted=True) for kind in labels]
    return Labelling(channels, list(entities.values()), acquired)
