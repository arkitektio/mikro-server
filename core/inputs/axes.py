"""What an array dataset's axes must look like: ``ArrayDatasetFilter.axes`` and ``RootFilter.axes``."""

import strawberry

from core import enums


@strawberry.input(description="A range of whole numbers: every bound given holds")
class IntRangeInput:
    exact: int | None = None
    gt: int | None = None
    gte: int | None = None
    lt: int | None = None
    lte: int | None = None


@strawberry.input(
    description="An axis a dataset must have (of its intrinsic system): its type or name, how many positions it has, and how many such axes"
)
class AxisConstraintInput:
    type: enums.AxisType | None = strawberry.field(
        default=None, description="Its type: SPACE, TIME, CHANNEL..."
    )
    name: str | None = strawberry.field(
        default=None, description="Its name, ignoring case: 'z', 'c'"
    )
    size: IntRangeInput | None = strawberry.field(
        default=None,
        description="How many positions it has at full resolution: {gte: 512} for at least 512 pixels, {gt: 1} for more than one plane",
    )
    count: IntRangeInput | None = strawberry.field(
        default=None,
        description="How many of its axes match; left out, at least one. {gte: 3} for three such, {exact: 0} for none",
    )
