"""A light path in the shape instruments and their states had before it.

For readers of `graph`, `path` and `state`: nothing here is stored.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from lightpath.enums import ElementKind, ObjectiveImmersion, PortRole
from lightpath.objects.models import (
    ELEMENT_MODEL_BY_KIND,
    LightEdgeModel,
    LightpathGraphModel,
    LightPortModel,
)
from optikit.path import (
    IdentifierModel,
    LightPathModel,
    held_by,
)

#: What a part adds to a flat element: its maker, model, serial number and 3D model.
PartFacts = Callable[[list[IdentifierModel]], dict[str, Any]]


def _innermost(element: Any) -> Any:  # noqa: ANN401 -- any member of `optikit.path.Element`
    held = held_by(element)
    return element if held is None else _innermost(held)


def _nominal(element: Any) -> dict[str, Any]:  # noqa: ANN401 -- as above
    nominal = getattr(element, "nominal", None)
    return {} if nominal is None else dict(nominal)


def _kind(element: Any) -> tuple[ElementKind, dict[str, Any]]:  # noqa: ANN401 -- as above
    """The flat kind an element reads as, and the fields of that kind it fills."""
    said = _nominal(element)
    kind = element.kind.value
    if kind == "LASER":
        config = element.config
        wavelength = (config and config.wavelength) or said.get("wavelength")
        if wavelength is None:  # a flat laser must have one
            return ElementKind.OTHER_SOURCE, {"lamp_type": "laser"}
        return ElementKind.LASER, {"nominal_wavelength": wavelength}
    if kind == "LAMP":
        return ElementKind.LAMP, {"lamp_type": said.get("lamp_type")}
    if kind == "LENS":
        return ElementKind.LENS, {"focal_length": said.get("focal_length")}
    if kind == "OBJECTIVE":
        immersion = (said.get("immersion") or "").upper()
        known = {medium.value.upper(): medium for medium in ObjectiveImmersion}
        return ElementKind.OBJECTIVE, {
            "magnification": said.get("magnification"),
            "numerical_aperture": said.get("numerical_aperture"),
            "working_distance": said.get("working_distance"),
            "immersion_medium": known.get(immersion),
        }
    if kind == "BEAM_SPLITTER":
        reflects = said.get("reflects")
        if reflects is None:
            return ElementKind.BEAM_SPLITTER, {}
        return ElementKind.BEAM_SPLITTER, {
            "r_fraction": reflects,
            "t_fraction": 1 - reflects,
        }
    if kind == "WAVEPLATE":
        return ElementKind.WAVEPLATE, {"retardance": said.get("retardance")}
    if kind == "CCD":
        return ElementKind.CCD, {"pixel_size": said.get("pixel_size")}
    if kind == "CUSTOM":
        return ElementKind.CUSTOM, {"custom_kind": element.custom_kind}
    if kind == "MODULATOR":
        subkind = element.subkind
        return ElementKind.CUSTOM, {"custom_kind": (subkind or element.kind).lower()}
    if kind in ("SCANNER", "STAGE", "CHANGER", "PHASE_PLATE", "DISPERSER"):
        return ElementKind.CUSTOM, {"custom_kind": kind.lower()}
    return ElementKind(kind), {}


def flat_graph(path: LightPathModel, facts: PartFacts) -> LightpathGraphModel:
    """The path as an instrument graph: each changer and stage is what it held."""
    station = {top.id: _innermost(top).id for top in path.elements}
    ports: dict[str, dict[str, LightPortModel]] = {}

    def port(element: str, name: str, role: PortRole) -> str:
        ports.setdefault(element, {})[name] = LightPortModel(
            id=name, name=name, role=role
        )
        return name

    edges = []
    for edge in path.edges:
        source, target = station[edge.source], station[edge.target]
        out = port(
            source, edge.via.value.lower() if edge.via else "out", PortRole.OUTPUT
        )
        into = port(target, "in", PortRole.INPUT)
        edges.append(
            LightEdgeModel(
                id=f"{source}:{out}->{target}:{into}",
                source_element_id=source,
                source_port_id=out,
                target_element_id=target,
                target_port_id=into,
                path_length=edge.distance,
                medium=edge.medium,
                loss_db=None,
            )
        )
    elements = []
    for top in path.elements:
        element = _innermost(top)
        kind, fields = _kind(element)
        known = facts(element.identifiers)
        named = next((i.value for i in element.identifiers), None)
        elements.append(
            ELEMENT_MODEL_BY_KIND[kind](
                id=element.id,
                label=element.label or element.id,
                kind=kind,
                pose=element.pose or top.pose,
                ports=list(ports.get(element.id, {}).values()),
                part_key=named,
                **known,
                **fields,
            )
        )
    return LightpathGraphModel(elements=elements, edges=edges)
