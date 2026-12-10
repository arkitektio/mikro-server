"""What a home page lists, kept to data about something: ``measuredRoots``.

``roots`` is core's and knows nothing of entities; this hands it the array datasets the
entity filters admit as one lazy subquery, so the whole page is still one statement.
"""

import strawberry
from kante.types import Info
from strawberry_django.pagination import OffsetPaginationInput

from core import models as core_models
from core.queries.lineage import root_nodes
from core.types.lineage import LineageNodeKind, RootFilter, RootNode
from entity.filters import ChannelInput, EntityFilter, measuring, showing


@strawberry.input(
    description="What narrows `measuredRoots`: `roots`' filter, and what the data is about. A field left out does not narrow"
)
class MeasuredRootFilter(RootFilter):
    about: EntityFilter | None = strawberry.field(
        default=None,
        description="Only data measuring an entity matching this, as `measuredArrayDatasets`' `about` reads it. A file is judged by the series converted out of it, and matches only when one series meets this with `spec` and the acquisition window; kinds that are not array data drop out",
    )
    channel: ChannelInput | None = strawberry.field(
        default=None,
        description="Only data with a channel known to show `shows` and/or detect `fluorophore`, as `measuredArrayDatasets`' `channel` reads it. A file is judged by the series converted out of it, like `about`",
    )


def measured_roots(
    info: Info,
    kinds: list[LineageNodeKind] | None = None,
    pagination: OffsetPaginationInput | None = None,
    filters: MeasuredRootFilter | None = None,
) -> list[RootNode]:
    """``roots``, kept to the array datasets ``about`` and ``channel`` admit (a file by its series)."""
    datasets = None
    if filters is not None and (
        filters.about is not None or filters.channel is not None
    ):
        datasets = core_models.ArrayDataset.objects.all()
        if filters.about is not None:
            datasets = datasets.filter(pk__in=measuring(info, filters.about))
        if filters.channel is not None:
            datasets = datasets.filter(pk__in=showing(info, filters.channel))
    return root_nodes(info, kinds, pagination, filters, datasets)
