import kante
import strawberry
from django.db.models import Q, QuerySet
from kante.types import Info
from strawberry import auto
from strawberry_django.filters import FilterLookup

from atlas import logic, models
from core import models as core_models
from core.filters import REQUIRES_DESCRIPTION, CreatedWithAppFilterMixin, IdsFilterMixin
from core.logic import descriptor_filter
from core.logic.descriptor_filter import DescriptorConstraintInput
from core.scoping import get_for_org


@strawberry.input(description="A structure and how deep below it")
class BelowInput:
    structure: strawberry.ID
    depth: int = logic.MAX_TREE_DEPTH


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

    @kante.filter_field(description="Search by name (case-insensitive substring)")
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}name__icontains": value})

    @kante.filter_field(description="Only atlases over this frame")
    def frame(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}frame_id": value})

    @kante.filter_field(description="Only atlases of this species (an entity kind)")
    def species(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}species_id": value})


@kante.filter_type(models.AtlasStructure)
class AtlasStructureFilter(IdsFilterMixin):
    id: auto

    @kante.filter_field(description="Only structures of this atlas")
    def atlas(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}atlas_id": value})

    @kante.filter_field(
        description="Search acronym and name (case-insensitive substring)"
    )
    def search(self, info: Info, value: str, prefix: str) -> Q:
        return Q(**{f"{prefix}acronym__icontains": value}) | Q(
            **{f"{prefix}name__icontains": value}
        )

    @kante.filter_field(description="Only these structure indices")
    def indices(self, info: Info, value: list[int], prefix: str) -> Q:
        return Q(**{f"{prefix}index__in": value})

    @kante.filter_field(description="Only roots (true) or only non-roots (false)")
    def roots(self, info: Info, value: bool, prefix: str) -> Q:
        return Q(**{f"{prefix}parent__isnull": value})

    @kante.filter_field(description="Only the direct children of this structure")
    def parent(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        return Q(**{f"{prefix}parent_id": value})

    @kante.filter_field(
        description="Only the structures below this one, transitively (not itself)"
    )
    def below(self, info: Info, value: BelowInput, prefix: str) -> Q:
        ids = logic.structure_tree([int(value.structure)], down=True, depth=value.depth)
        return Q(**{f"{prefix}id__in": ids - {int(value.structure)}})

    @kante.filter_field(
        description="Only the structures this dataset is claimed within"
    )
    def claimed_by(self, info: Info, value: strawberry.ID, prefix: str) -> Q:
        data = get_for_org(core_models.ArrayDataset, info, pk=value)
        system = data.coordinate_system_id
        found = logic.claimed_structures([] if system is None else [system])
        return Q(**{f"{prefix}id__in": [structure.pk for structure in found]})
