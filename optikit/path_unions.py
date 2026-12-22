"""The members of a light path's flat inputs, published so a client gets tagged unions.

No field refers to them. Which fields a member has, and which it needs, is read off its
strict model in `optikit.path`; types and descriptions off the flat input it belongs to.
"""

from types import NoneType
from typing import Any, Union, get_args

import strawberry
from pydantic import BaseModel

from core.input_unions import union_memberships
from optikit import inputs, path


def _reads(
    flat: Any,  # noqa: ANN401 -- a strawberry input
    model: type[BaseModel],
    name: str,
    description: str,
    typed: dict[str, Any] | None = None,
    **member: Any,  # noqa: ANN401 -- the directives of a union's member
) -> type:
    """The part of a flat input one strict model reads; `typed` narrows a field further."""
    annotations: dict[str, Any] = {}
    spec: dict[str, Any] = {"__module__": flat.__module__}
    declared = {f.python_name: f for f in flat.__strawberry_definition__.fields}
    for key, field in model.model_fields.items():
        annotation = (typed or {}).get(key, flat.__annotations__[key])
        told: dict[str, Any] = {"description": declared[key].description}
        if field.is_required():
            given = [a for a in get_args(annotation) if a is not NoneType]
            if NoneType in get_args(annotation):
                annotation = Union[tuple(given)]  # noqa: UP007 -- built, not written
        elif declared[key].default_factory is list:
            told["default_factory"] = list
        else:
            told["default"] = declared[key].default
        annotations[key], spec[key] = annotation, strawberry.field(**told)
    cls = type(name, (), {**spec, "__annotations__": annotations})
    return strawberry.input(cls, name=name, description=description, **member)


def _member(
    union: str,
    flat: Any,  # noqa: ANN401 -- a strawberry input
    model: type[BaseModel],
    name: str,
    kind: str,
    typed: dict[str, Any] | None = None,
) -> type:
    return _reads(
        flat,
        model,
        name,
        f"The fields {kind} reads. Published for codegen; the wire type is the flat {union}",
        typed,
        directives=union_memberships(union, key=kind),
    )


def _elements() -> list[type]:
    """One member per element kind, each with the nominal values and settings of its own."""
    parts: dict[type[BaseModel], Any] = {}
    made: dict[str, type] = {}
    members = get_args(get_args(path.Element)[0])
    # A stage holds a sample, so the sample's comes first.
    for model in sorted(members, key=lambda m: "holds" in m.model_fields):
        kind = model.model_fields["kind"].default.value
        typed: dict[str, Any] = {}
        for field, flat, what in (
            ("nominal", inputs.NominalInput, "is sold as"),
            ("config", inputs.ElementConfigInput, "was set to"),
        ):
            if field not in model.model_fields:
                continue
            (own,) = [
                a
                for a in get_args(model.model_fields[field].annotation)
                if a is not NoneType
            ]
            if own not in parts:
                parts[own] = _reads(
                    flat,
                    own,
                    f"{own.__name__}Input",
                    f"What {kind} {what}. Published for codegen; the wire type is the flat {flat.__name__}",
                )
            typed[field] = parts[own] | None
        if "holds" in model.model_fields:
            typed["holds"] = made["SAMPLE"] | None
        made[kind] = _member(
            "LightPathElementInput",
            inputs.LightPathElementInput,
            model,
            f"Path{model.__name__}Input",
            kind,
            typed,
        )
    return [*parts.values(), *made.values()]


#: Referenced by no field, so the schema must be told of them.
light_path_union_types: list[type] = [
    *_elements(),
    *(
        _member(
            "StatedValueInput",
            inputs.StatedValueInput,
            model,
            f"{model.__name__}Input",
            model.model_fields["kind"].default.value,
        )
        for model in (path.StatedPixelSize, path.StatedPinhole)
    ),
    *(
        _member("OpticalCurveInput", inputs.OpticalCurveInput, model, name, kind.value)
        for model, name, kind in (
            (path.BandCurve, "BandCurveInput", path.CurveKind.BANDS),
            (path.EdgeCurve, "LongPassCurveInput", path.CurveKind.LONG_PASS),
            (path.EdgeCurve, "ShortPassCurveInput", path.CurveKind.SHORT_PASS),
            (path.TableCurve, "TableCurveInput", path.CurveKind.TABLE),
        )
    ),
]
