"""GraphQL type of a scalar dataset (RFC-13)."""

import datetime
from typing import cast

import kante
from kante.types import Info
from strawberry import auto
from strawberry.scalars import JSON

from core import enums, filters, models
from core.logic import graph as graph_logic
from core.types._shared import DESCRIPTORS_DESCRIPTION, OrgScoped, resolve_descriptors
from core.types.auth import Client, Task, User
from core.types.coords import CoordinateSystem, Transformation


@kante.django_type(
    models.ScalarDataset,
    filters=filters.ScalarDatasetFilter,
    pagination=True,
    description="One value about one thing: a quantity (magnitude + unit) or a code, in a space of its own with no axes. `derivedFrom` names what it was computed from. Immutable: a correction supersedes it",
)
class ScalarDataset(OrgScoped):
    id: auto
    name: str
    key: str = kante.django_field(
        description="What was measured, namespaced by who measured it: `ais_suite/ais_length`, or `org/cluster_count` for what people enter"
    )
    magnitude: float | None = kante.django_field(
        description="(quantity) The number, in `unit`"
    )
    unit: str | None = kante.django_field(
        description="(quantity) The unit of `magnitude`, as pint reads it"
    )
    code: str | None = kante.django_field(
        description="(code) An opaque category a process emitted"
    )
    supersedes: "ScalarDataset | None" = kante.django_field(
        description="The scalar this one corrects"
    )
    superseded_by: list["ScalarDataset"] = kante.django_field(
        description="The corrections of this scalar; empty for a current one"
    )
    coordinate_system: CoordinateSystem | None = kante.django_field(
        description="Its own space, with no axes: what its derivation edges set out from"
    )
    created_at: datetime.datetime
    creator: User | None = kante.django_field(description="The user who recorded it")
    creator_client: Client | None = kante.django_field(
        description="The client (one login of an app) it was recorded through"
    )
    created_through: Task | None = kante.django_field(
        description="The task it was recorded through, if any"
    )
    assigner: User | None = kante.django_field(
        field_name="created_through_by",
        description="Who assigned the task it was recorded through, if any",
    )
    descriptors: JSON = kante.django_field(
        resolver=resolve_descriptors,
        only=["stored_descriptors"],
        description=DESCRIPTORS_DESCRIPTION,
    )

    @kante.django_field(
        description="The edges to what it was computed from, in declared order; all UNMAPPABLE. Empty for a value derived from nothing"
    )
    def derived_from(self, info: Info) -> list[Transformation]:
        system = getattr(self, "coordinate_system", None)
        edges = graph_logic.collection_derivation_edges(system) if system else []
        return cast(list[Transformation], edges)

    @kante.django_field(
        description="JUDGED when a person said it (`judgedFrom`), COMPUTED otherwise"
    )
    def origin(self, info: Info) -> enums.Origin:
        system = getattr(self, "coordinate_system", None)
        edges = graph_logic.collection_derivation_edges(system) if system else []
        judged = any(edge.origin == enums.OriginChoices.JUDGED.value for edge in edges)
        return enums.Origin.JUDGED if judged else enums.Origin.COMPUTED
