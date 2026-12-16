"""Recording scalars: one, many, or deleting one. No update: a correction supersedes."""

from typing import cast

import kante
import strawberry
from kante.types import Info
from pydantic import BaseModel, Field

from core import models, types
from core.input_unions import prose_errors
from core.inputs.coords import DerivedFromInput, DerivedFromSpec
from core.logic import deletion as deletion_logic
from core.logic import scalar as scalar_logic
from core.mutations._generic import assert_app_may_judge, make_delete, self_owner


class ScalarInputModel(BaseModel):
    key: str
    magnitude: float | None = None
    unit: str | None = None
    code: str | None = None
    name: str | None = None
    supersedes: str | None = None
    derived_from: list[DerivedFromSpec] | None = None
    judged_from: list[DerivedFromSpec] | None = None
    provenance_metadata: dict | None = None

    def spec(self) -> scalar_logic.ScalarSpec:
        return scalar_logic.ScalarSpec(
            key=self.key,
            magnitude=self.magnitude,
            unit=self.unit,
            code=self.code,
            name=self.name,
            supersedes=self.supersedes,
            derived_from=self.derived_from or [],
            judged_from=self.judged_from,
            provenance_metadata=self.provenance_metadata,
        )


@prose_errors
@kante.pydantic_input(
    ScalarInputModel,
    description="One value: a quantity (magnitude and unit) or a code, exactly one, and what it was computed from",
)
class ScalarInput:
    key: str = strawberry.field(
        description="What was measured, namespaced by who measured it: an app's (`ais_suite/ais_length`), or `org/` for what people enter (`org/cluster_count`)"
    )
    magnitude: float | None = strawberry.field(
        default=None, description="(quantity) The number, in `unit`"
    )
    unit: str | None = strawberry.field(
        default=None,
        description="(quantity) Its unit, one pint reads (`µm`, `s`, `dimensionless` for a count)",
    )
    code: str | None = strawberry.field(
        default=None, description="(code) An opaque category a process emitted"
    )
    name: str | None = strawberry.field(
        default=None, description="What to call it; its key when omitted"
    )
    supersedes: strawberry.ID | None = strawberry.field(
        default=None,
        description="The scalar this one corrects (same key). The corrected one stays while its correction does",
    )
    derived_from: list[DerivedFromInput] | None = strawberry.field(
        default=None,
        description="What it was computed from: a dataset, a lens, a collection or one shape. No `transform`: a scalar's space has no axes, so each edge is UNMAPPABLE",
    )
    judged_from: list[DerivedFromInput] | None = strawberry.field(
        default=None,
        description="Instead of `derivedFrom`: what a person looked at to say it -- the shape, and the lens (channel) they judged it on. Same edges, origin JUDGED",
    )


class CreateScalarDatasetsInputModel(BaseModel):
    scalars: list[ScalarInputModel] = Field(max_length=scalar_logic.MAX_BATCH)


@prose_errors
@kante.pydantic_input(
    CreateScalarDatasetsInputModel,
    description=f"Many scalars in one transaction, at most {scalar_logic.MAX_BATCH}",
)
class CreateScalarDatasetsInput:
    scalars: list[ScalarInput] = strawberry.field(description="The values to record")


def _judged_allowed(
    info: Info, specs: list[scalar_logic.ScalarSpec]
) -> list[scalar_logic.ScalarSpec]:
    for spec in specs:
        assert_app_may_judge(info, spec.origin)
    return specs


def create_scalar_dataset(info: Info, input: ScalarInput) -> types.ScalarDataset:
    (scalar,) = scalar_logic.create_scalars(
        info, _judged_allowed(info, [input.to_pydantic().spec()])
    )
    return cast(types.ScalarDataset, scalar)


def create_scalar_datasets(
    info: Info, input: CreateScalarDatasetsInput
) -> list[types.ScalarDataset]:
    return cast(
        list[types.ScalarDataset],
        scalar_logic.create_scalars(
            info,
            _judged_allowed(
                info, [scalar.spec() for scalar in input.to_pydantic().scalars]
            ),
        ),
    )


class DeleteScalarDatasetInputModel(BaseModel):
    id: str
    cascade: bool = False


@kante.pydantic_input(DeleteScalarDatasetInputModel, description="The scalar to delete")
class DeleteScalarDatasetInput:
    id: strawberry.ID = strawberry.field(description="The scalar to delete")
    cascade: bool = strawberry.field(
        default=False, description=deletion_logic.CASCADE_DESCRIPTION
    )


delete_scalar_dataset = make_delete(
    models.ScalarDataset,
    DeleteScalarDatasetInput,
    owner=self_owner,
    lineage_kind="scalardataset",
)
