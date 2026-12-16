"""Mutations for fixtures.

A model is one kulisse store -- a self-contained binary glTF, read and checked when its upload
was finished -- living in a unit-carrying space of its own. Registering it is naming that store
and the axes its vertices are in; the box it occupies was read from the file, never declared. Like a collection it is immutable: a revised drawing is
a new model over a new file.
"""

import kante
import strawberry
from arkitekt_datalayer.models import KulisseStore
from arkitekt_datalayer.scalars import KulisseLike
from django.db import transaction
from kante.types import Info
from pydantic import BaseModel, Field

from core import enums, models, scalars, types
from core.creation import CreationContext
from core.input_unions import prose_errors
from core.inputs.coords import (
    JUDGED_FROM_DESCRIPTION,
    DerivedFromInput,
    DerivedFromSpec,
    DerivedSources,
    PhysicalAxisInput,
    PhysicalAxisInputModel,
)
from core.logic import coordinate_system as coordinate_system_logic
from core.logic import deletion as deletion_logic
from core.logic import derivation_key
from core.logic import folder as folder_logic
from core.logic import graph as graph_logic
from core.mutations._generic import assert_app_may_judge, make_delete, self_owner
from core.scoping import get_for_org


class CreateFixtureInputModel(BaseModel):
    name: str | None = None
    store: str
    axes: list[PhysicalAxisInputModel]
    folder: str | None = None
    derived_from: list[DerivedFromSpec] | None = None
    provenance_metadata: dict | None = None


class CreateDerivedFixtureInputModel(DerivedSources):
    key: str
    store: str
    axes: list[PhysicalAxisInputModel]
    provenance_metadata: dict | None = None


@prose_errors
@kante.pydantic_input(
    CreateFixtureInputModel,
    description="Input for registering a fixture: one binary glTF, in a unit-carrying coordinate system of its own",
)
class CreateFixtureInput:
    """Input for registering a fixture."""

    name: str | None = strawberry.field(
        default=None,
        description="What to call this model. Optional: it is labelled by this or, failing that, by the uploaded file's name",
    )
    store: KulisseLike = strawberry.field(
        description="The model: a kulisse store (one self-contained binary glTF). Request it with `requestKulisseUpload`, write the file, then `finishKulisseUpload`, which reads and checks it"
    )
    axes: list[PhysicalAxisInput] = strawberry.field(
        description=(
            "The three spatial axes of the model's own space, in the order its vertex components are stored, each with the unit the exporter wrote. Required and never defaulted, as a "
            "collection's axes are. glTF stores (x, y, z) and is metres by specification, so `[x, y, z]` in `meter` is the common answer -- and `millimeter` when the exporter scaled, which "
            "CAD exporters often do. The unit is what makes an IDENTITY registration into a micrometre world come out the right size: it converts by the units, with no factor stated twice"
        )
    )
    folder: strawberry.ID | None = strawberry.field(
        default=None,
        description="The folder to file this model in. Organisational only. Defaults to the user's default folder",
    )
    provenance_metadata: scalars.Any | None = strawberry.field(
        default=None,
        description="How this model was produced: the CAD source, the exporter and its settings",
    )


@prose_errors
@kante.pydantic_input(
    CreateDerivedFixtureInputModel,
    description="Input for creating a fixture computed from other data: named `<primary source> › <key>` and filed with its primary source. Otherwise as `CreateFixtureInput`",
)
class CreateDerivedFixtureInput:
    """Input for creating a derived fixture."""

    key: scalars.DerivationKey = strawberry.field(
        description="What your app calls this output: a literal, never built from data"
    )
    derived_from: list[DerivedFromInput] | None = strawberry.field(
        default=None,
        description="What this model was made from: a segmentation it was printed from, say. A coverslip derives from nothing: it is a root, made with `createFixture` and placed by a registration",
    )
    judged_from: list[DerivedFromInput] | None = strawberry.field(
        default=None, description=JUDGED_FROM_DESCRIPTION
    )
    store: KulisseLike = strawberry.field(
        description="The model: a kulisse store (one self-contained binary glTF). Request it with `requestKulisseUpload`, write the file, then `finishKulisseUpload`, which reads and checks it"
    )
    axes: list[PhysicalAxisInput] = strawberry.field(
        description=(
            "The three spatial axes of the model's own space, in the order its vertex components are stored, each with the unit the exporter wrote. Required and never defaulted, as a "
            "collection's axes are. glTF stores (x, y, z) and is metres by specification, so `[x, y, z]` in `meter` is the common answer -- and `millimeter` when the exporter scaled, which "
            "CAD exporters often do. The unit is what makes an IDENTITY registration into a micrometre world come out the right size: it converts by the units, with no factor stated twice"
        )
    )
    provenance_metadata: scalars.Any | None = strawberry.field(
        default=None,
        description="How this model was produced: the CAD source, the exporter and its settings",
    )


def _resolve_kulisse_store(info: Info, store_id: str) -> KulisseStore:
    """The finished kulisse store holding the model: read and checked when its upload was finished."""
    store = get_for_org(KulisseStore, info, id=store_id)
    if not store.populated:
        raise ValueError(
            f"Kulisse store {store.pk} has not been finished, so the model may still be arriving or was refused. Call `finishKulisseUpload` once it is written, then register it."
        )
    return store


def _assert_spatial_axes(axes: list[PhysicalAxisInputModel]) -> None:
    """Refuse anything but three spatial axes: a glTF vertex has exactly three components, all lengths."""
    if len(axes) != 3:
        raise ValueError(
            f"A fixture's space has exactly three axes, one per vertex component, but {len(axes)} were declared. Declare x, y and z in the order the file stores them."
        )
    others = [
        axis.name
        for axis in axes
        if str(getattr(axis.type, "value", axis.type)).upper() != "SPACE"
    ]
    if others:
        raise ValueError(
            f"Every axis of a fixture's space is spatial -- a vertex is a position -- but {others} are not SPACE axes."
        )


def create_fixture(info: Info, input: CreateFixtureInput) -> types.Fixture:
    """Create a root fixture: one no other data was computed into."""
    return _create_fixture(info, input.to_pydantic())


def create_derived_fixture(
    info: Info, input: CreateDerivedFixtureInput
) -> types.Fixture:
    """Create a fixture computed from other data, named by its source and key."""
    derived = input.to_pydantic()
    derivation_key.assert_derived(derived.key, derived.derived_from)
    model = CreateFixtureInputModel(
        name=derivation_key.derived_name(info, derived.key, derived.derived_from),
        **{
            field: getattr(derived, field)
            for field in type(derived).model_fields
            if field not in ("key", "judged_from")
        },
    )
    assert_app_may_judge(info, derived.origin)
    return _create_fixture(info, model, key=derived.key, origin=derived.origin)


def _create_fixture(
    info: Info,
    model: CreateFixtureInputModel,
    key: str = derivation_key.ROOT,
    origin: str = enums.OriginChoices.COMPUTED.value,
) -> types.Fixture:
    """Register a fixture, in a unit-carrying coordinate system of its own.

    Atomic, for `_write_collection`'s reason: the row is written before its axes are checked
    and before its edges are, and a refusal in between must not leave an orphan behind.
    """
    _assert_spatial_axes(model.axes)

    ctx = CreationContext.from_info(info)
    store = _resolve_kulisse_store(info, model.store)

    with transaction.atomic():
        fixture = models.Fixture.objects.create(
            key=key,
            name=model.name,
            store=store,
            bounds=store.bounds,
            provenance_metadata=model.provenance_metadata or {},
            folder=folder_logic.folder_for_new_container(
                info, ctx, model.folder, model.derived_from
            ),
            creator=ctx.user,
            organization=ctx.organization,
        )
        # Unit-carrying, unlike a collection's pixel space: the vertices are lengths already.
        system = models.CoordinateSystem.objects.create(
            name=f"{fixture.label}/model",
            creator=ctx.user,
            organization=ctx.organization,
        )
        graph_logic.create_physical_axes(system, model.axes)
        fixture.coordinate_system = system
        fixture.save(update_fields=["coordinate_system"])
        coordinate_system_logic.write_derivation_edges(
            info,
            name=fixture.label,
            own_system=system,
            derived_from=model.derived_from or [],
            ctx=ctx,
            origin=origin,
        )
        # The lens selecting all of it, from the start: what a layer draws through.
        coordinate_system_logic.whole_lens(fixture)
    return fixture


class DeleteFixtureInputModel(BaseModel):
    id: str = Field(description="The ID of the fixture to delete")
    cascade: bool = Field(default=False, description=deletion_logic.CASCADE_DESCRIPTION)


@kante.pydantic_input(
    DeleteFixtureInputModel, description="Input for deleting a fixture by ID"
)
class DeleteFixtureInput:
    """Input for deleting a fixture by ID."""

    id: strawberry.ID = strawberry.field(description="The ID of the fixture to delete")
    cascade: bool = strawberry.field(
        default=False, description=deletion_logic.CASCADE_DESCRIPTION
    )


delete_fixture = make_delete(
    models.Fixture, DeleteFixtureInput, owner=self_owner, lineage_kind="fixture"
)
