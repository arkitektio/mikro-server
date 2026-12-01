"""How values are drawn by default: the `DefaultDisplay` spoke's input, at ingest and after."""

import kante
import strawberry
from pydantic import BaseModel, field_validator, model_validator

from core import enums
from core.inputs.validators import (
    assert_contrast_limits,
    assert_rgba,
    assert_white_balance,
    tint_colormap,
)


class DefaultDisplayInputModel(BaseModel):
    colormap: enums.ColorMap | None = None
    color: list[int] | None = None
    clim_min: float | None = None
    clim_max: float | None = None
    gamma: float | None = None
    rgb: list[int] | None = None
    white_balance: list[float] | None = None

    @field_validator("color")
    @classmethod
    def _color_is_rgba(cls, color: list[int] | None) -> list[int] | None:
        if color is not None:
            assert_rgba(color, field="color", maximum=255)
        return color

    @model_validator(mode="after")
    def _a_display(self) -> "DefaultDisplayInputModel":
        assert_contrast_limits(self.clim_min, self.clim_max)
        if (self.clim_min is None) != (self.clim_max is None):
            raise ValueError(
                "Give both contrast limits or neither: one bound beside a default other is no window."
            )
        if self.gamma is not None and self.gamma <= 0:
            raise ValueError(f"Gamma must be positive, got {self.gamma}.")
        if self.rgb is not None:
            if len(self.rgb) != 3 or len(set(self.rgb)) != 3 or min(self.rgb) < 0:
                raise ValueError(
                    f"`rgb` names three different channel positions, red, green and blue; got {self.rgb}."
                )
            if (
                self.colormap is not None
                or self.color is not None
                or self.gamma is not None
            ):
                raise ValueError(
                    "An RGB display takes its colours from the mapping: give `rgb` without `colormap`, `color` or `gamma`."
                )
        elif self.white_balance is not None:
            raise ValueError(
                "`whiteBalance` balances an RGB picture: give it with `rgb`."
            )
        assert_white_balance(self.white_balance)
        self.colormap = tint_colormap(self.colormap, self.color)
        return self

    def fields(self) -> dict:
        """The spoke's columns."""
        return {
            "colormap": self.colormap.value if self.colormap is not None else None,
            "color": self.color,
            "clim_min": self.clim_min,
            "clim_max": self.clim_max,
            "gamma": self.gamma,
            "rgb": self.rgb,
            "white_balance": self.white_balance,
        }


@kante.pydantic_input(
    DefaultDisplayInputModel,
    description="How the values at an anchor's coordinates are drawn unless a layer says otherwise. Every field is optional; what is left out falls through to the data it was derived from, then to the defaults",
)
class DefaultDisplayInput:
    colormap: enums.ColorMap | None = strawberry.field(
        default=None,
        description="The colormap. Set either this or `color`, not both",
    )
    color: list[int] | None = strawberry.field(
        default=None,
        description="A solid RGBA tint instead of a colormap, four components 0..255",
    )
    clim_min: float | None = strawberry.field(
        default=None, description="Lower contrast limit, given with `climMax`"
    )
    clim_max: float | None = strawberry.field(
        default=None, description="Upper contrast limit, given with `climMin`"
    )
    gamma: float | None = strawberry.field(
        default=None, description="Gamma correction, positive"
    )
    rgb: list[int] | None = strawberry.field(
        default=None,
        description="The channel positions drawn as red, green and blue of one picture. On the dataset-wide anchor only, without `colormap`, `color` or `gamma`",
    )
    white_balance: list[float] | None = strawberry.field(
        default=None, description="With `rgb`: per-component gains, red, green, blue"
    )
