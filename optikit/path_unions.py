"""The members of a light path's flat inputs, published so a client gets tagged unions.

No field refers to them. Which fields a member has, and which it needs, is read off its
strict model in `optikit.path`; types and descriptions off the flat input it belongs to.
"""

from core.input_unions import union_member_input
from optikit import inputs, path

#: Referenced by no field, so the schema must be told of them.
light_path_union_types: list[type] = [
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
