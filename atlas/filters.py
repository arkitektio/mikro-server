import kante
import strawberry
from django.db.models import Q, QuerySet
from kante.types import Info
from strawberry import auto
from strawberry_django.filters import FilterLookup

from atlas import models
from core.filters import REQUIRES_DESCRIPTION, CreatedWithAppFilterMixin, IdsFilterMixin
from core.logic import descriptor_filter
from core.logic.descriptor_filter import DescriptorConstraintInput


@kante.filter_type(models.Atlas)
class AtlasFilter(CreatedWithAppFilterMixin, IdsFilterMixin):
    @kante.filter_field(description=REQUIRES_DESCRIPTION)
    def requires(
        self,
        info: Info,
        queryset: QuerySet,
        value: list[DescriptorConstraintInput],
        prefix: str,
    ) -> tuple[QuerySet, Q]:
        return descriptor_filter.requires(models.Atlas, queryset, value, prefix)

    id: auto
    reference: FilterLookup[str] | None
    key: FilterLookup[str] | None

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(description="Only atlases over this frame")
    def frame(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}frame_id": value})

    @kante.filter_field(description="Only atlases of this species (an entity kind)")
    def species(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}species_id": value})
