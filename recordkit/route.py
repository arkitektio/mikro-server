"""Where the light went at one position: worked out from what was set, stored nowhere.

A dataset's `recordedWith` has every way the light could go. What was set leaves some of
them: a source was off, a changer had another filter in the beam, another detector recorded.
"""

from collections.abc import Mapping

from pydantic import TypeAdapter

from optikit.path import (
    Changer,
    Element,
    LightPathModel,
    LightRole,
    PathEdgeModel,
    PathElementKind,
    PathVia,
    Sample,
    Stage,
    StatedPinhole,
    all_held_by,
)
from recordkit.settings import Settled

_ELEMENT = TypeAdapter(Element)
_SOURCES = (PathElementKind.LASER, PathElementKind.LAMP)
_DETECTORS = (PathElementKind.CCD, PathElementKind.DETECTOR)

#: Light on its way: where it is, and what it can be for. None: not known yet.
_Light = tuple[str, frozenset[LightRole] | None]


def detectors(path: LightPathModel) -> frozenset[str]:
    """The ids of the detectors a path has."""
    return frozenset(e.id for e in path.walk() if e.kind in _DETECTORS)


def _set(element: Element, settled: Mapping[str, Settled]) -> Element:
    """An element as it was set, and what it held."""
    own = settled.get(element.id, Settled())
    data = element.model_dump(mode="json", exclude_none=True)
    if own.config:
        data["config"] = own.config
    if isinstance(element, Changer) and element.slots is not None:
        del data["slots"]
        held = {slot.name: slot.holds for slot in element.slots}
        if own.slot is not None:
            data["slot"] = own.slot
            active = held.get(own.slot)
            data["empty"] = active is None
            if active is not None:
                data["active"] = _set(active, settled).model_dump(mode="json")
    elif isinstance(element, Changer) and element.active is not None:
        data["active"] = _set(element.active, settled).model_dump(mode="json")
    elif isinstance(element, Stage) and element.holds is not None:
        data["holds"] = _set(element.holds, settled).model_dump(mode="json")
    return _ELEMENT.validate_python(data)


def _acting(element: Element) -> Element:
    while isinstance(element, Changer) and element.active is not None:
        element = element.active
    return element


def _dark(element: Element, settled: Mapping[str, Settled]) -> bool:
    """Whether a source gave no light."""
    own = settled.get(element.id)
    if own is None:
        return False
    if own.on is False or own.in_beam is False:
        return True
    config = getattr(element, "config", None)
    return config is not None and (config.power == 0 or config.intensity == 0)


def _without(
    name: str, kind: PathElementKind, edges: list[PathEdgeModel]
) -> list[PathEdgeModel]:
    """The edges once an element is taken out: light goes straight on through its place.

    What it turned aside is gone with it, so a mirror leaves nothing.
    """
    into = [edge for edge in edges if edge.target == name]
    onward = [
        edge
        for edge in edges
        if edge.source == name
        and edge.via is not PathVia.REFLECTED
        and kind is not PathElementKind.MIRROR
    ]
    kept = [edge for edge in edges if name not in (edge.source, edge.target)]
    for one in into:
        for other in onward:
            both = [role for role in one.roles if role in other.roles]
            if one.roles and other.roles and not both:
                continue
            if one.source == other.target:
                continue  # straight back to where it came from
            roles = both or one.roles or other.roles
            kept.append(
                PathEdgeModel(
                    source=one.source,
                    target=other.target,
                    roles=roles,
                    photons=other.photons or one.photons,
                    via=one.via,
                )
            )
    return kept


def _lit(
    path: LightPathModel, sources: list[str], ends: frozenset[str]
) -> list[PathEdgeModel]:
    """The edges light from these sources took on its way to one of these detectors.

    Light keeps its role until the sample, which may send on light of any other.
    """
    samples = {e.id for e in path.elements if isinstance(_acting(e), (Stage, Sample))}
    leaving: dict[str, list[PathEdgeModel]] = {}
    for edge in path.edges:
        leaving.setdefault(edge.source, []).append(edge)

    start: list[_Light] = [(source, None) for source in sources]
    seen = set(start)
    came: dict[_Light, list[tuple[_Light, PathEdgeModel]]] = {}
    while start:
        light = start.pop()
        at, roles = light
        for edge in leaving.get(at, ()):
            carried = frozenset(edge.roles) or None
            if roles is not None and carried is not None:
                carried = roles & carried
                if not carried:
                    continue
            onward: _Light = (
                edge.target,
                None if edge.target in samples else carried or roles,
            )
            came.setdefault(onward, []).append((light, edge))
            if onward not in seen:
                seen.add(onward)
                start.append(onward)

    back = [light for light in seen if light[0] in ends]
    met, took = set(back), set()
    while back:
        for light, edge in came.get(back.pop(), ()):
            took.add(id(edge))
            if light not in met:
                met.add(light)
                back.append(light)
    return [edge for edge in path.edges if id(edge) in took]


def _for(
    roles: Mapping[str, LightRole], elements: list[Element], edges: list[PathEdgeModel]
) -> list[PathEdgeModel]:
    """The edges, those leaving a source marked with what its light was for."""
    of = {
        top.id: roles[held.id]
        for top in elements
        for held in _with_held(top)
        if held.id in roles
    }
    return [
        edge.model_copy(update={"roles": [of[edge.source]]})
        if edge.source in of and not edge.roles
        else edge
        for edge in edges
    ]


def path_at(
    recorded: LightPathModel,
    settled: Mapping[str, Settled],
    detector: str | None,
    roles: Mapping[str, LightRole] | None = None,
) -> LightPathModel | None:
    """The light path of one position: what the light met, each piece as it was set.

    Where nothing says which way the light went, everything that could have been in it stays.
    `roles` are what a source's light was for, where its edges do not say. A `detector` that is
    not in the path sees no light, an electrode: light goes as far as the sample then. None:
    nothing was used there.
    """
    elements = [_set(element, settled) for element in recorded.elements]
    edges = list(recorded.edges)
    out: set[str] = set()
    for element in elements:
        acting = _acting(element)
        gone = any(
            name in settled and settled[name].in_beam is False
            for name in {element.id, acting.id}
        )
        if acting.kind in _SOURCES and _dark(acting, settled):
            out.add(element.id)
            edges = [e for e in edges if element.id not in (e.source, e.target)]
        elif gone:
            out.add(element.id)
            edges = _without(element.id, acting.kind, edges)
        elif acting.id in settled and settled[acting.id].open is False:
            edges = [e for e in edges if e.source != element.id]
    elements = [element for element in elements if element.id not in out]
    if not elements:
        return None
    possible = LightPathModel(
        identifiers=recorded.identifiers, elements=elements, edges=edges
    )

    holder = {held.id: top.id for top in elements for held in _with_held(top)}
    seeing = {detector} if detector is not None else detectors(possible)
    if detector is not None and not any(one.id == detector for one in recorded.walk()):
        seeing = {e.id for e in elements if isinstance(_acting(e), (Stage, Sample))}
    ends = frozenset(holder[name] for name in seeing if name in holder)
    lit = _lit(possible, [e.id for e in elements if _acting(e).kind in _SOURCES], ends)
    if lit:
        on_the_way = {end for edge in lit for end in (edge.source, edge.target)}
        elements = [element for element in elements if element.id in on_the_way]
        edges = lit
    elif detector is not None:
        others = detectors(possible) - {detector}
        elements = [e for e in elements if _acting(e).id not in others]
        if not elements:
            return None
        kept = {element.id for element in elements}
        edges = [e for e in edges if e.source in kept and e.target in kept]
    there = {held.id for top in elements for held in _with_held(top)}
    return LightPathModel(
        identifiers=recorded.identifiers,
        elements=elements,
        edges=_for(roles or {}, elements, edges),
        stated=[
            stated
            for stated in recorded.stated
            if (
                stated.pinhole if isinstance(stated, StatedPinhole) else stated.detector
            )
            in there
        ],
    )


def _with_held(element: Element) -> list[Element]:
    found = [element]
    for held in all_held_by(element):
        found += _with_held(held)
    return found
