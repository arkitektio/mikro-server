"""The members of a light path's flat inputs, published so a client gets tagged unions.

No field refers to them. Which fields a member has, and which it needs, is read off its
strict model in `optikit.path`; types and descriptions off the flat input it belongs to.
"""

from types import NoneType
from typing import Any, get_args

from pydantic import BaseModel

from core.input_unions import input_reading, union_member_input
from optikit import inputs, path

#: The inputs of what a piece is sold as and was set to, by their strict models.
PUBLISHED: dict[type[BaseModel], Any] = {}


def _elements() -> list[type]:
    """One member per element kind, each with the nominal values and settings of its own."""
    parts: dict[type[BaseModel], Any] = PUBLISHED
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
                parts[own] = input_reading(
                    flat,
                    own,
                    f"{own.__name__}Input",
                    f"What {kind} {what}. Published for codegen; the wire type is the flat {flat.__name__}",
                )
            typed[field] = parts[own] | None
        if "holds" in model.model_fields:
            typed["holds"] = made["SAMPLE"] | None
        made[kind] = union_member_input(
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
        union_member_input(
            "StatedValueInput",
            inputs.StatedValueInput,
            model,
            f"{model.__name__}Input",
            model.model_fields["kind"].default.value,
        )
        for model in (path.StatedPixelSize, path.StatedPinhole)
    ),
    *(
        union_member_input(
            "OpticalCurveInput", inputs.OpticalCurveInput, model, name, kind.value
        )
        for model, name, kind in (
            (path.BandCurve, "BandCurveInput", path.CurveKind.BANDS),
            (path.EdgeCurve, "LongPassCurveInput", path.CurveKind.LONG_PASS),
            (path.EdgeCurve, "ShortPassCurveInput", path.CurveKind.SHORT_PASS),
            (path.TableCurve, "TableCurveInput", path.CurveKind.TABLE),
        )
    ),
]
