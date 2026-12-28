"""What each channel of a dataset shows, computed from the records (RFC-13 labelling).

Nothing here is stored. A channel's fluorophore comes from an asserted DETECTS, else from its
recorded light: the one on the sample its laser excites and its filters let through
(`entity.spectra`), never from its name; one not clear stays undecided among those it could be. A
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

from core import models as core_models
from core.logic.channels import is_transmitted, normalize, rgb_components
from core.logic.scene import declared_rgb
from core.scoping import get_for_org
from entity import blinding, channel_light, enums, logic, models, spectra

ASSERTED, SPECTRUM, NAME, TRANSMITTED, DERIVED = (
    enums.ChannelEvidence.ASSERTED,
    enums.ChannelEvidence.SPECTRUM,
    enums.ChannelEvidence.NAME,
    enums.ChannelEvidence.TRANSMITTED,
    enums.ChannelEvidence.DERIVED,
)


@dataclasses.dataclass(frozen=True)
class State:
    key: str
    label: str
    description: str | None = None

    @classmethod
    def of(cls, kind: models.EntityKind, key: str | None) -> "State | None":
        said = next((s for s in kind.states if s["key"] == key), None)
        if said is None:
            return None
        return cls(
            said["key"], said.get("label") or said["key"], said.get("description")
        )


@dataclasses.dataclass
class Detected:
    kind: models.EntityKind
    source: enums.ChannelEvidence
    #: (NAME) The key or label of it the channel's name spells.
    matched: str | None = None
    #: On the sample: applied to it, or borne by it or by what was.
    on_sample: bool = True
    #: (SPECTRUM) How well the channel's light fits it.
    reason: str | None = None
    #: (SPECTRUM) The state of it the channel sees, where it has several and one is clear.
    state: State | None = None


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
    transmitted: bool = False
    fluorophores: list[Detected] = dataclasses.field(default_factory=list)
    candidates: list[models.EntityKind] = dataclasses.field(default_factory=list)
    shows: list[Shown] = dataclasses.field(default_factory=list)
    conflict: str | None = None


@dataclasses.dataclass
class Dye:
    """A fluorophore or stain on the sample: which participations put it on, which entities have it by themselves."""

    kind: models.EntityKind
    #: ``(event id, role)``: a viewer may be blind to one.
    applied: set[tuple[int, str]]
    carriers: set[int]
    events: list[models.Event] = dataclasses.field(default_factory=list)
    carried_by: list[models.Entity] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class Labelling:
    channels: list[Channel]
    entities: list[models.Entity]
    acquired_at: datetime.datetime | None
    dyes: list[Dye] = dataclasses.field(default_factory=list)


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
    """An organization's kind behaviours: bonds both ways, each fluorophore's spectra and each stain's absorbance."""

    binds: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    bears: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    borne_by: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    #: DNA or RNA → what is made from it.
    makes: dict[int, set[int]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    #: kind → its spectra, one per FLUORESCES.
    glows: dict[int, list[spectra.Spectrum]] = dataclasses.field(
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
        excitation_curve: list[list[float]] | None = None,
        emission_curve: list[list[float]] | None = None,
        state: str | None = None,
    ) -> None:
        if type_ == "FLUORESCES":
            self.glows[kind].append(
                spectra.Spectrum.of(
                    excitation, emission, excitation_curve, emission_curve, state
                )
            )
        elif type_ == "STAINS":
            self.stains[kind].append((absorbance, vector))
        elif type_ == "BINDS":
            self.binds[kind].add(target)  # type: ignore[arg-type]
        elif type_ == "BEARS":
            self.bears[kind].add(target)  # type: ignore[arg-type]
            self.borne_by[target].add(kind)  # type: ignore[index]
        elif type_ == "ENCODES":
            self.makes[kind].add(target)  # type: ignore[arg-type]

    def within(self, kinds: set[int]) -> set[int]:
        """These kinds and all that is in them: what they bear, what is made from them, and so on."""
        found: set[int] = set()
        left = list(kinds)
        while left:
            kind = left.pop()
            if kind not in found:
                found.add(kind)
                left += [*self.bears.get(kind, ()), *self.makes.get(kind, ())]
        return found

    @classmethod
    def of(cls, organization_id: int) -> "Behaviours":
        found = cls()
        # Those different for each entity are read off the entities a sample holds.
        for row in (
            models.KindBehaviour.objects.filter(
                kind__organization_id=organization_id, attribute__isnull=True
            )
            .filter(type__in=["FLUORESCES", "STAINS", "BINDS", "BEARS", "ENCODES"])
            .values_list(
                "kind_id",
                "type",
                "target_id",
                "excitation",
                "emission",
                "absorbance",
                "stain_vector",
                "excitation_curve",
                "emission_curve",
                "state",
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


def _channels(dataset: core_models.ArrayDataset) -> list[Channel]:
    """One per index of the `c` axis (anchors exist only once something was said), or the whole dataset."""
    anchors = core_models.CoordinateAnchor.objects.filter(
        dataset=dataset
    ).select_related("channel_label")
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
        channels.append(Channel(index, anchor, name, is_transmitted(name)))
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
    dataset: core_models.ArrayDataset,
    channels: list[Channel],
    on_sample: dict[int, models.EntityKind],
    glows: dict[int, list[spectra.Spectrum]],
) -> None:
    """Which of the sample's fluorophores each channel's light shows; where that is not clear, those it could be."""
    dyes = {pk: glows[pk] for pk in on_sample if pk in glows}
    if not dyes or all(c.fluorophores for c in channels):
        return  # the recording is read only when it decides something
    said = {
        place: {d.kind.pk for d in c.fluorophores}
        for place, c in enumerate(channels)
        if c.fluorophores
    }
    lights = channel_light.of(dataset, [c.index for c in channels])
    for channel, found in zip(channels, spectra.match(lights, dyes, said), strict=True):
        if found.shows is not None:
            kind = on_sample[found.shows.dye]
            channel.fluorophores.append(
                Detected(
                    kind,
                    SPECTRUM,
                    reason=found.shows.reason,
                    state=State.of(kind, found.shows.state),
                )
            )
        # A dye possible in two states is one candidate.
        channel.candidates = [
            on_sample[dye] for dye in dict.fromkeys(f.dye for f in found.candidates)
        ]


def channel_labelling(info: Info, dataset_id: str) -> Labelling:
    """As the viewer may see it: a column they are blind to says nothing (a blinded reporter stays hidden)."""
    dataset = get_for_org(core_models.ArrayDataset, info, pk=dataset_id)
    found = compute(
        dataset, lambda entity, values: blinding.visible(info, entity, values)
    ).labelling
    found.dyes = _seen(found.dyes, blinding.view_of(info))
    return found


def _seen(dyes: list[Dye], view: blinding.View) -> list[Dye]:
    """The dyes with their events and carriers, without what the viewer is blind to."""
    events = models.Event.objects.in_bulk(
        {e for dye in dyes for e, role in dye.applied if view.shows(e, role)}
    )
    carriers = models.Entity.objects.in_bulk({c for dye in dyes for c in dye.carriers})
    for dye in dyes:
        dye.events = sorted(
            {
                events[e]
                for e, role in dye.applied
                if e in events and view.shows(e, role)
            },
            key=lambda e: (e.start is None, e.start or e.created_at),
        )
        dye.carried_by = [carriers[c] for c in sorted(dye.carriers) if c in carriers]
    # Put on by nothing the viewer may see, and in nothing else: not theirs to know of.
    return [dye for dye in dyes if dye.events or dye.carried_by or not dye.applied]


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
    context |= logic.made_closure(context, up=True, reagents=False)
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
    applied_as: dict[int, set[tuple[int, str]]] = defaultdict(set)
    applied_entities: set[int] = set()
    for entity_id, known, unknown, event_id, role in (
        models.Participant.objects.filter(event_id__in=event_by_id)
        .exclude(entity_id__in=context)
        .values_list("entity_id", "entity__kind_id", "kind_id", "event_id", "role")
    ):
        if role in applied_roles.get(event_id, ()):
            applied[known or unknown].add(event_id)
            applied_as[known or unknown].add((event_id, role))
            if entity_id is not None:
                applied_entities.add(entity_id)
    kind_of = dict(
        models.Entity.objects.filter(pk__in=context).values_list("pk", "kind_id")
    )
    sample = set(kind_of.values())
    # Made from one no one knows (a slice of some YFP mouse): its kind still says what is in it.
    sample |= set(
        models.ParticipantSource.objects.filter(
            participant__entity_id__in=context,
            source__direction="THROUGH",
            source__kind__isnull=False,
        ).values_list("source__kind_id", flat=True)
    )
    bonds = Behaviours.of(dataset.organization_id)
    # What each kind has whoever it is, before what single entities do is added to their kinds.
    everyones = {kind: bonds.within({kind}) for kind in sample}
    colours = set(bonds.glows) | set(bonds.stains)
    # What an entity does of its own (Mouse 7 bears YFP) its kind does, for this sample: the sample's
    # entities and those applied to it, as the viewer may see them (a blinded reporter stays hidden).
    own = [
        Own(*row)
        for row in logic.own_values(
            models.Entity.objects.filter(pk__in=set(context) | applied_entities), view
        )
    ]
    of_own: dict[int, set[int]] = defaultdict(set)
    for entity_id, kind_id, type_, value in (dataclasses.astuple(o) for o in own):
        if type_ in ("FLUORESCES", "STAINS"):
            of_own[entity_id].add(kind_id)
        elif type_ == "BEARS":
            of_own[entity_id] |= {int(target) for target in value}  # type: ignore[union-attr]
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
    # The sample's fluorophores and stains: the kinds applied or in it, and what is in those.
    present = bonds.within(set(applied) | sample)
    on_sample = {
        k.pk: k
        for k in models.EntityKind.objects.filter(
            organization_id=dataset.organization_id,
            pk__in=present & (set(bonds.glows) | set(bonds.stains)),
        )
    }
    has = {
        entity: (everyones[kind] & colours) | bonds.within(of_own.get(entity, set()))
        for entity, kind in kind_of.items()
    }
    put_on = {kind: bonds.within({kind}) for kind in applied_as}
    dyes = [
        Dye(
            kind,
            {
                how
                for by, ways in applied_as.items()
                if pk in put_on[by]
                for how in ways
            },
            {entity for entity, held in has.items() if pk in held},
        )
        for pk, kind in sorted(on_sample.items(), key=lambda item: item[1].label)
    ]
    lit = [c for c in channels if not c.transmitted]
    _assign(dataset, lit, on_sample, bonds.glows)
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
    labelling = Labelling(channels, list(entities.values()), acquired, dyes)
    # Every kind a behaviour of which could change this: what was put on and is in the sample,
    # what they bear, every fluorophore in question, and every kind a walk went through.
    kinds = present | wanted | {k.pk for c in channels for k in c.candidates}
    kinds |= {d.kind.pk for c in channels for d in c.fluorophores}
    kinds |= {s.kind.pk for c in channels for s in c.shows}
    return Computed(labelling, kinds, own)
