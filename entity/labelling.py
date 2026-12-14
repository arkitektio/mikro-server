"""What each channel of a dataset shows, computed from the records (RFC-13 labelling).

Nothing here is stored. A channel's fluorophore comes from an asserted DETECTS, else its
name, else its spectrum against the fluorophores the sample's events put there. A
transmitted-light channel detects stains instead: the one it is named after, else every one on the sample. What it shows
is where the kinds' behaviours lead: from the fluorophore to the reagents bearing it, along what each
binds, on to the next applied reagent bearing that, until a kind no applied reagent bears.
A stored LABELS answers only where nothing derives one, and a disagreement is reported,
never resolved.
"""

import dataclasses
import datetime
import re
from collections import defaultdict
from collections.abc import Callable

from django.db.models import Q
from kante.types import Info
from pydantic import ValidationError

from core import models as core_models
from core.logic.channels import is_transmitted, normalize, rgb_components
from core.logic.scene import declared_rgb
from core.scoping import get_for_org
from entity import blinding, enums, logic, models
from optikit.models import ChannelSpectrumModel, OptikitStateModel

#: How far a recorded wavelength may sit from a peak (pm): the Imaris converter's 25 nm.
TOLERANCE = 25_000

ASSERTED, NAME, SPECTRUM, TRANSMITTED, DERIVED = (
    enums.ChannelEvidence.ASSERTED,
    enums.ChannelEvidence.NAME,
    enums.ChannelEvidence.SPECTRUM,
    enums.ChannelEvidence.TRANSMITTED,
    enums.ChannelEvidence.DERIVED,
)


@dataclasses.dataclass
class Detected:
    kind: models.EntityKind
    source: enums.ChannelEvidence
    #: (NAME) The key or label of it the channel's name spells.
    matched: str | None = None
    #: On the sample: applied to it, or borne by it or by what was. A catalogue match is not, and derives nothing.
    on_sample: bool = True


@dataclasses.dataclass
class Shown:
    kind: models.EntityKind
    source: enums.ChannelEvidence
    via: models.EntityKind | None = None
    path: list[models.EntityKind] = dataclasses.field(default_factory=list)
    events: list[models.Event] = dataclasses.field(default_factory=list)
    asserted: bool = False


@dataclasses.dataclass
class Channel:
    index: int | None
    anchor: core_models.CoordinateAnchor | None
    name: str | None
    spectrum: ChannelSpectrumModel | None
    transmitted: bool = False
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
class Own:
    """Something one entity does of its own (a column its kind marks): Mouse 7 bears YFP."""

    entity: int
    kind: int
    type: str
    value: object

    def names(self) -> set[int]:
        """The kinds it names: its own, and what it binds or bears."""
        named = {self.kind}
        if self.type in ("BINDS", "BEARS") and isinstance(self.value, list):
            named |= {int(k) for k in self.value}
        return named


@dataclasses.dataclass
class Computed:
    """A labelling, the kinds it went through, and the own values it used."""

    labelling: Labelling
    kinds: set[int]
    own: list[Own]


View = Callable[[int, dict], dict]


@dataclasses.dataclass(frozen=True)
class _Reach:
    target: int
    path: tuple[int, ...]
    events: frozenset[int]


@dataclasses.dataclass
class Behaviours:
    """An organization's kind behaviours: bonds both ways, each fluorophore's peaks and each stain's absorbance."""

    binds: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    bears: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    borne_by: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    #: kind → its (excitation, emission) peaks, one pair per FLUORESCES.
    peaks: dict[int, list[tuple[int | None, int]]] = dataclasses.field(
        default_factory=lambda: defaultdict(list)
    )
    #: kind → its (absorbance, stain vector), one per STAINS.
    stains: dict[int, list[tuple[int | None, list[float] | None]]] = dataclasses.field(
        default_factory=lambda: defaultdict(list)
    )

    def add(
        self,
        kind: int,
        type_: str,
        target: int | None = None,
        excitation: int | None = None,
        emission: int | None = None,
        absorbance: int | None = None,
        vector: list[float] | None = None,
    ) -> None:
        if type_ == "FLUORESCES":
            self.peaks[kind].append((excitation, emission))  # type: ignore[arg-type]
        elif type_ == "STAINS":
            self.stains[kind].append((absorbance, vector))
        elif type_ == "BINDS":
            self.binds[kind].add(target)  # type: ignore[arg-type]
        elif type_ == "BEARS":
            self.bears[kind].add(target)  # type: ignore[arg-type]
            self.borne_by[target].add(kind)  # type: ignore[index]

    @classmethod
    def of(cls, organization_id: int) -> "Behaviours":
        found = cls()
        # Those different for each entity are read off the entities a sample holds.
        for row in (
            models.KindBehaviour.objects.filter(
                kind__organization_id=organization_id, attribute__isnull=True
            )
            .filter(type__in=["FLUORESCES", "STAINS", "BINDS", "BEARS"])
            .values_list(
                "kind_id",
                "type",
                "target_id",
                "excitation",
                "emission",
                "absorbance",
                "stain_vector",
            )
        ):
            found.add(*row)
        return found


def reaches(
    glow: int, applied: dict[int, set[int]], sample: set[int], bonds: Behaviours
) -> list[_Reach]:
    """Where a fluorophore ends up. Directed: bearer -> what it binds -> the applied reagent bearing that -> ...

    A binding step lands on a kind; an applied reagent bearing it carries the walk on (a primary bears
    the IgG its secondary binds), otherwise that kind is shown. A sample kind bearing the fluorophore
    (a Thy1-YFP mouse) shows itself; a dye binds where it was applied (DAPI -> DNA). Every
    other claim rests on the events that applied its reagents.
    """
    found = [_Reach(s, (glow,), frozenset()) for s in bonds.borne_by[glow] & sample]

    def walk(reagent: int, path: tuple[int, ...], events: frozenset[int]) -> None:
        for epitope in bonds.binds[reagent]:
            holders = [
                r for r in bonds.borne_by[epitope] if r in applied and r not in path
            ]
            for holder in holders:
                walk(holder, (*path, holder), events | applied[holder])
            if not holders:
                found.append(_Reach(epitope, path, events))

    if glow in applied:  # a fluorophore nothing applied binds nothing here
        walk(glow, (glow,), frozenset(applied[glow]))
    for bearer in bonds.borne_by[glow]:
        if bearer in applied:
            walk(bearer, (glow, bearer), frozenset(applied[bearer]))
    return found


def _fits(
    peaks: list[tuple[int | None, int]], spectrum: ChannelSpectrumModel | None
) -> bool:
    """Every recorded wavelength agrees with one of the fluorophore's fluorescences; at least one is recorded."""
    if spectrum is None:
        return False
    for excitation, emission in peaks:
        checks = []
        if spectrum.excitation is not None and excitation is not None:
            checks.append(abs(spectrum.excitation - excitation) <= TOLERANCE)
        if spectrum.emission is not None:
            checks.append(abs(spectrum.emission - emission) <= TOLERANCE)
        if spectrum.detection is not None:
            band = spectrum.detection
            checks.append(band.min <= emission <= band.max)
        if checks and all(checks):
            return True
    return False


def _named(kind: models.EntityKind, name: str | None) -> str | None:
    """The key or label of ``kind`` a channel's name spells, on whole words: "Leica/ECFP" spells ECFP, not "A"."""
    words = re.findall(r"[a-z0-9]+", (name or "").lower())
    spans = {
        "".join(words[i:j])
        for i in range(len(words))
        for j in range(i + 1, len(words) + 1)
    }
    for said in (kind.label, kind.key):
        if said and normalize(said) in spans:
            return said
    return None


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
        name = label.label if label else None
        channels.append(
            Channel(index, anchor, name, _spectrum(anchor), is_transmitted(name))
        )
    # The components of a colour picture (a brightfield slide) are transmitted light too:
    # its declared RGB display, else channels named red, green and blue.
    declared = declared_rgb(dataset) if count is not None else None
    names = {c.index: c.name for c in channels if c.index is not None and c.name}
    named = rgb_components(names, count) if count is not None else None
    picture = set(declared["rgb"] if declared else (named or {}).values())
    for channel in channels:
        channel.transmitted = channel.transmitted or channel.index in picture
    return channels


def _assign(
    channels: list[Channel],
    candidates: dict[int, models.EntityKind],
    known: list[models.EntityKind],
    peaks: dict[int, list[tuple[int | None, int]]],
) -> None:
    """Name first (the sample's fluorophores, else any ``known`` one), then spectrum; a spectral match counts only one-to-one.

    ``candidates`` and ``known`` hold stains too: a deconvolved channel named Hematoxylin detects it by name.
    """
    for channel in [c for c in channels if not c.fluorophores]:
        named = [(k, w) for k in candidates.values() if (w := _named(k, channel.name))]
        on_sample = bool(named)
        if not named:
            named = [(k, w) for k in known if (w := _named(k, channel.name))]
        if len(named) == 1:
            kind, word = named[0]
            channel.fluorophores.append(Detected(kind, NAME, word, on_sample))
    taken = {d.kind.pk for c in channels for d in c.fluorophores}
    undecided = [c for c in channels if not c.fluorophores]
    glowing = [k for pk, k in candidates.items() if pk in peaks]
    free = [k for k in glowing if k.pk not in taken]
    fits = {
        id(c): [k for k in free if _fits(peaks[k.pk], c.spectrum)] for c in undecided
    }
    for channel in undecided:
        mine = fits[id(channel)]
        if len(mine) == 1 and sum(mine[0] in fits[id(c)] for c in undecided) == 1:
            channel.fluorophores.append(Detected(mine[0], SPECTRUM))
        else:
            channel.candidates = mine or glowing


def channel_labelling(info: Info, dataset_id: str) -> Labelling:
    """As the viewer may see it: a column they are blind to says nothing (a blinded reporter stays hidden)."""
    dataset = get_for_org(core_models.ArrayDataset, info, pk=dataset_id)
    return compute(
        dataset, lambda entity, values: blinding.visible(info, entity, values)
    ).labelling


def compute(dataset: core_models.ArrayDataset, view: View | None = None) -> Computed:
    """What each channel shows from the records; ``view`` hides the columns a viewer is blind to (none: everything counts)."""
    channels = _channels(dataset)

    measures = models.InstanceMention.objects.filter(
        verb="MEASURES", anchor__dataset=dataset
    ).select_related("entity", "event", "anchor__dataset")
    entities = {m.entity_id: m.entity for m in measures}
    times = [t for t in (logic.acquired_at(m) for m in measures) if t is not None]
    acquired = max(times) if times else None

    # What was measured, what it is part of, and what those were made from (a slice: its brain).
    context = logic.ancestor_ids(entities)
    context |= logic.made_closure(context, up=True)
    events = models.Event.objects.filter(
        organization_id=dataset.organization_id,
        category=enums.EventCategoryChoices.PROCEDURE.value,
        participants__entity_id__in=context,
    ).distinct()
    if acquired is not None:  # an undated event may have come first: it counts
        events = events.filter(Q(start__lte=acquired) | Q(start__isnull=True))
    event_by_id = {e.pk: e for e in events}
    # What was put onto the sample: its events' IN participants, never the sample itself.
    applied_roles = logic.applied_roles_by_event(event_by_id)
    applied: dict[int, set[int]] = defaultdict(set)
    applied_entities: set[int] = set()
    for entity_id, kind_id, event_id, role in (
        models.Participant.objects.filter(event_id__in=event_by_id)
        .exclude(entity_id__in=context)
        .values_list("entity_id", "entity__kind_id", "event_id", "role")
    ):
        if role in applied_roles.get(event_id, ()):
            applied[kind_id].add(event_id)
            applied_entities.add(entity_id)
    sample = set(
        models.Entity.objects.filter(pk__in=context).values_list("kind_id", flat=True)
    )
    bonds = Behaviours.of(dataset.organization_id)
    # What an entity does of its own (Mouse 7 bears YFP) its kind does, for this sample: the sample's
    # entities and those applied to it, as the viewer may see them (a blinded reporter stays hidden).
    own = [
        Own(*row)
        for row in logic.own_values(
            models.Entity.objects.filter(pk__in=set(context) | applied_entities), view
        )
    ]
    for _, kind_id, type_, value in (dataclasses.astuple(o) for o in own):
        if type_ == "FLUORESCES":
            excitation = value.get("excitation")  # type: ignore[union-attr]
            bonds.add(
                kind_id,
                type_,
                excitation=None if excitation is None else round(excitation * 1000),
                emission=round(value["emission"] * 1000),  # type: ignore[index]
            )
        elif type_ == "STAINS":
            absorbance = value.get("absorbance")  # type: ignore[union-attr]
            bonds.add(
                kind_id,
                type_,
                absorbance=None if absorbance is None else round(absorbance * 1000),
                vector=value.get("vector"),  # type: ignore[union-attr]
            )
        elif type_ in ("BINDS", "BEARS"):
            for target in value:  # type: ignore[union-attr]
                bonds.add(kind_id, type_, int(target))

    asserted = models.ClassMention.objects.filter(
        anchor__in=[c.anchor for c in channels if c.anchor is not None],
        verb__in=["DETECTS", "LABELS"],
    ).select_related("kind")
    said: dict[int, list[models.ClassMention]] = defaultdict(list)
    for mention in asserted:
        if mention.anchor_id is not None:
            said[mention.anchor_id].append(mention)

    for channel in channels:
        for mention in said.get(channel.anchor.pk if channel.anchor else -1, []):
            if mention.verb == "DETECTS":
                channel.fluorophores.append(Detected(mention.kind, ASSERTED))
    known = list(
        models.EntityKind.objects.filter(
            organization_id=dataset.organization_id,
            pk__in=[*bonds.peaks, *bonds.stains],
        )
    )
    # The sample's fluorophores and stains: the kinds applied or in it, and what those bear.
    present = set(applied) | sample
    present |= {b for k in present for b in bonds.bears[k]}
    on_sample = {k.pk: k for k in known if k.pk in present}
    lit = [c for c in channels if not c.transmitted]
    _assign(lit, on_sample, known, bonds.peaks)
    stained = [k for pk, k in on_sample.items() if pk in bonds.stains]
    for channel in [c for c in channels if c.transmitted and not c.fluorophores]:
        named = [(k, w) for k in stained if (w := _named(k, channel.name))]
        channel.fluorophores = [Detected(k, NAME, w) for k, w in named] or [
            Detected(k, TRANSMITTED) for k in stained
        ]

    walks = {
        d.kind.pk: reaches(d.kind.pk, applied, sample, bonds)
        for c in channels
        for d in c.fluorophores
        if d.on_sample
    }
    wanted = {pk for rs in walks.values() for r in rs for pk in (r.target, *r.path)}
    kind_by_id = models.EntityKind.objects.in_bulk(wanted)

    for channel in channels:
        derived: dict[int, Shown] = {}
        for detected in channel.fluorophores:
            for reach in walks.get(detected.kind.pk, []):
                shown = derived.setdefault(
                    reach.target,
                    Shown(
                        kind_by_id[reach.target],
                        DERIVED,
                        detected.kind,
                        [kind_by_id[pk] for pk in reach.path],
                    ),
                )
                shown.events = sorted(
                    {*shown.events, *(event_by_id[e] for e in reach.events)},
                    key=lambda e: (e.start is None, e.start or e.created_at),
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
    labelling = Labelling(channels, list(entities.values()), acquired)
    # Every kind a behaviour of which could change this: what was put on and is in the sample,
    # what they bear, every fluorophore in question, and every kind a walk went through.
    kinds = present | wanted | {k.pk for c in channels for k in c.candidates}
    kinds |= {d.kind.pk for c in channels for d in c.fluorophores}
    kinds |= {s.kind.pk for c in channels for s in c.shows}
    return Computed(labelling, kinds, own)
