"""Filter tests for the multi-dimensional data system queries
(ArrayDataset, Scene, Layer, Lens, Annotation)."""

from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from asgiref.sync import sync_to_async
from django.core.management import call_command
from kante.context import HttpContext

from core import enums
from core.creation import CreationContext
from core.models import (
    Annotation,
    AnnotationCollection,
    ArrayDataset,
    ArrayLens,
    CoordinateSystem,
    Layer,
    Scene,
    Transformation,
)
from mikro_server.schema import schema
from tests import seed
from tests.seed import create_other_user

# Ordered by type -- time, then channel, then space -- which RFC-5 requires.
_TCZYX = [
    seed.axis("t", enums.AxisType.TIME),
    seed.axis("c", enums.AxisType.CHANNEL),
    seed.axis("z", enums.AxisType.SPACE),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

# A lambda stack: a SPECTRUM axis ranks with channel, so it sorts before space.
_LZYX = [
    seed.axis("l", enums.AxisType.SPECTRUM),
    seed.axis("z", enums.AxisType.SPACE),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

# A line profile: one spatial axis.
_X = [seed.axis("x", enums.AxisType.SPACE)]

# No spatial extent: a single INDEX axis. Its spec is [SCALAR, INDEXED] -- distinct from
# a headless dataset, whose spec is the empty list.
_INDEX = [seed.axis("i", enums.AxisType.INDEX)]


async def execute(ctx: HttpContext, query: str, filters: dict) -> dict:
    result = await schema.execute(
        query, context_value=ctx, variable_values={"filters": filters}
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def create_array_dataset(
    ctx: HttpContext, name: str, **kwargs: object
) -> ArrayDataset:
    creator = kwargs.pop("creator", None)
    dataset = await seed.create_array_dataset(
        ctx, name, shapes=[[1, 1, 1, 100, 100]], axes=_TCZYX
    )
    if creator is not None or kwargs:
        for field, value in {
            **kwargs,
            **({"creator": creator} if creator is not None else {}),
        }.items():
            setattr(dataset, field, value)
        await dataset.asave()
    return dataset


async def create_lens(dataset: ArrayDataset, slices: list | None = None) -> ArrayLens:
    """The whole lens the dataset has from creation, or the lens making `slices`."""
    from core.base_models import SliceInputModel
    from core.logic import coordinate_system as coordinate_system_logic

    ctx = CreationContext(
        user=dataset.creator,
        organization=dataset.organization,
        membership=None,
        task=None,
    )
    return await sync_to_async(coordinate_system_logic.create_lens)(
        dataset, [SliceInputModel(**entry) for entry in slices or []], ctx
    )


async def create_scene(ctx: HttpContext, name: str, **kwargs: object) -> Scene:
    # Scene.world is non-null: create a bare shared world the same way the seed helper does.
    from core.models import CoordinateSystem

    world = await CoordinateSystem.objects.acreate(
        name=f"{name}/world", organization=ctx.request.organization
    )
    return await Scene.objects.acreate(
        name=name, world=world, organization=ctx.request.organization, **kwargs
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_filters(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    other = await create_other_user(ctx)
    await create_array_dataset(ctx, "Acquisition", description="raw stack")
    await create_array_dataset(ctx, "Processed", creator=other)

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { id name }
        }
    """

    data = await execute(ctx, query, {"search": "acq"})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Acquisition"}

    data = await execute(ctx, query, {"owner": "2"})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Processed"}

    data = await execute(ctx, query, {"description": {"iContains": "raw"}})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Acquisition"}


async def _seed_spec_datasets(ctx: HttpContext) -> None:
    """One dataset per shape of interest, named for what it is."""
    await seed.create_array_dataset(
        ctx, "Stack", shapes=[[5, 3, 4, 100, 100]], axes=_TCZYX
    )
    await seed.create_array_dataset(
        ctx, "Plane", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )
    await seed.create_array_dataset(ctx, "Bare", shapes=[[64, 64]], axes=seed.YX_AXES)
    await seed.create_array_dataset(ctx, "Lambda", shapes=[[8, 4, 64, 64]], axes=_LZYX)
    await seed.create_array_dataset(ctx, "Profile", shapes=[[64]], axes=_X)
    await seed.create_array_dataset(ctx, "Point", shapes=[[10]], axes=_INDEX)


_SPEC_QUERY = """
    query List($filters: ArrayDatasetFilter) {
        arrayDatasets(filters: $filters) { name spec }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_spec_field(
    db: None, authenticated_context: HttpContext
) -> None:
    """The field reports every spec that holds, spatial member first."""
    ctx = authenticated_context
    await _seed_spec_datasets(ctx)

    data = await execute(ctx, _SPEC_QUERY, {})
    specs = {d["name"]: d["spec"] for d in data["arrayDatasets"]}

    assert specs["Stack"] == ["VOLUME", "TIMESERIES", "MULTICHANNEL"]
    assert specs["Plane"] == ["IMAGE", "MULTICHANNEL"]
    assert specs["Bare"] == ["IMAGE"]
    assert specs["Lambda"] == ["VOLUME", "SPECTRAL"]
    assert specs["Profile"] == ["PROFILE", "TRACE"]
    assert specs["Point"] == ["SCALAR", "INDEXED"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_spec_filter(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    await _seed_spec_datasets(ctx)

    async def names(filters: dict) -> set[str]:
        data = await execute(ctx, _SPEC_QUERY, filters)
        return {d["name"] for d in data["arrayDatasets"]}

    # A spatial member is a count of SPACE axes, so it partitions the datasets.
    assert await names({"spec": ["VOLUME"]}) == {"Stack", "Lambda"}
    assert await names({"spec": ["IMAGE"]}) == {"Plane", "Bare"}
    assert await names({"spec": ["PROFILE"]}) == {"Profile"}
    assert await names({"spec": ["SCALAR"]}) == {"Point"}
    assert await names({"spec": ["HYPERVOLUME"]}) == set()

    # Modifiers stack on top of a spatial member.
    assert await names({"spec": ["VOLUME", "TIMESERIES"]}) == {"Stack"}
    assert await names({"spec": ["VOLUME", "SPECTRAL"]}) == {"Lambda"}
    assert await names({"spec": ["MULTICHANNEL"]}) == {"Stack", "Plane"}

    # Two modifiers must both hold. Naively ANDing the Qs would ask one axis row to
    # be TIME *and* CHANNEL at once and match nothing -- this is the regression test
    # for that, so it must find the dataset that carries both.
    assert await names({"spec": ["TIMESERIES", "MULTICHANNEL"]}) == {"Stack"}
    assert await names({"spec": ["TIMESERIES", "SPECTRAL"]}) == set()

    # Only one spatial member can hold, so asking for two is answerable and empty.
    assert await names({"spec": ["IMAGE", "VOLUME"]}) == set()

    # An empty list constrains nothing.
    assert await names({"spec": []}) == {
        "Stack",
        "Plane",
        "Bare",
        "Lambda",
        "Profile",
        "Point",
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_spec_filter_ignores_datasets_without_an_intrinsic_system(
    db: None, authenticated_context: HttpContext
) -> None:
    """A dataset whose axes are unknown answers to no spatial spec -- least of all SCALAR.

    Its `stored_spec` is the empty list (nothing materialized it), so the `spec` field
    reports nothing and `@>` containment of any non-empty request excludes it. This is
    what keeps it distinct from a genuine SCALAR dataset (a no-SPACE-axis one, like
    Point), whose `stored_spec` is `["SCALAR", "INDEXED"]`.
    """
    ctx = authenticated_context
    await _seed_spec_datasets(ctx)
    await ArrayDataset.objects.acreate(
        name="Headless", organization=ctx.request.organization
    )

    data = await execute(ctx, _SPEC_QUERY, {})
    assert {d["name"]: d["spec"] for d in data["arrayDatasets"]}["Headless"] == []

    # SCALAR finds the real no-SPACE-axis dataset, never the headless one.
    names = {
        d["name"]
        for d in (await execute(ctx, _SPEC_QUERY, {"spec": ["SCALAR"]}))[
            "arrayDatasets"
        ]
    }
    assert names == {"Point"}
    assert "Headless" not in names


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_spec_is_materialized_at_creation(
    db: None, authenticated_context: HttpContext
) -> None:
    """The spec is written onto the column when the axes are, not derived on read.

    Asserts both faces of the contract: the raw `stored_spec` strings on the row, and the
    `spec` property coercing them back to enum members. Re-reads from the DB so the check
    does not lean on the in-memory instance the writer happened to touch.
    """
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(
        ctx, "Stack", shapes=[[5, 3, 4, 100, 100]], axes=_TCZYX
    )

    fresh = await ArrayDataset.objects.aget(pk=dataset.pk)
    assert fresh.stored_spec == ["VOLUME", "TIMESERIES", "MULTICHANNEL"]
    assert fresh.spec == [
        enums.ArrayDatasetSpec.VOLUME,
        enums.ArrayDatasetSpec.TIMESERIES,
        enums.ArrayDatasetSpec.MULTICHANNEL,
    ]


_FLIM = [
    seed.axis("tau", enums.AxisType.MICROTIME),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]

# A field over a plane: the value axis enumerates the components of each pixel's vector.
_FLOW = [
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
    seed.axis("d", enums.AxisType.DISPLACEMENT),
]
_LOOKUP = [
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
    seed.axis("p", enums.AxisType.COORDINATE),
]

# One crop per object: the leading axis enumerates them.
_CROPS = [
    seed.axis("i", enums.AxisType.INDEX),
    seed.axis("y", enums.AxisType.SPACE),
    seed.axis("x", enums.AxisType.SPACE),
]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_axis_of_one_position_does_not_count_towards_the_spec(
    db: None, authenticated_context: HttpContext
) -> None:
    """A spec says what the data is: a stack of one plane is an image, and one frame is no timelapse.

    Each dataset below declares an axis its shape gives a single position along. The axis
    is still there -- `hasAxisTypes` finds it -- but it is not what the dataset *is*.
    """
    ctx = authenticated_context
    zyx = [
        seed.axis("z", enums.AxisType.SPACE),
        seed.axis("y", enums.AxisType.SPACE),
        seed.axis("x", enums.AxisType.SPACE),
    ]
    await seed.create_array_dataset(ctx, "OnePlane", shapes=[[1, 13, 23]], axes=zyx)
    await seed.create_array_dataset(ctx, "OneLine", shapes=[[1, 1, 23]], axes=zyx)
    await seed.create_array_dataset(ctx, "OneVoxel", shapes=[[1, 1, 1]], axes=zyx)
    await seed.create_array_dataset(
        ctx, "OneFrame", shapes=[[1, 1, 1, 100, 100]], axes=_TCZYX
    )
    await seed.create_array_dataset(ctx, "OneBin", shapes=[[1, 4, 64, 64]], axes=_LZYX)
    await seed.create_array_dataset(ctx, "OneGate", shapes=[[1, 64, 64]], axes=_FLIM)
    await seed.create_array_dataset(ctx, "Lifetime", shapes=[[256, 64, 64]], axes=_FLIM)
    await seed.create_array_dataset(
        ctx, "Timelapse", shapes=[[5, 3, 4, 100, 100]], axes=_TCZYX
    )

    data = await execute(ctx, _SPEC_QUERY, {})
    specs = {d["name"]: d["spec"] for d in data["arrayDatasets"]}
    assert specs == {
        "OnePlane": ["IMAGE"],
        "OneLine": ["PROFILE", "TRACE"],
        "OneVoxel": ["SCALAR"],
        "OneFrame": ["IMAGE"],
        "OneBin": ["VOLUME"],
        "OneGate": ["IMAGE"],
        "Lifetime": ["IMAGE", "FLIM"],
        "Timelapse": ["VOLUME", "TIMESERIES", "MULTICHANNEL"],
    }

    async def names(filters: dict) -> set[str]:
        return {
            d["name"]
            for d in (await execute(ctx, _SPEC_QUERY, filters))["arrayDatasets"]
        }

    # The filter follows the field: a one-plane stack is found as an image, never as a volume.
    assert await names({"spec": ["VOLUME"]}) == {"OneBin", "Timelapse"}
    assert await names({"spec": ["IMAGE"]}) == {
        "OnePlane",
        "OneFrame",
        "OneGate",
        "Lifetime",
    }
    assert await names({"spec": ["TIMESERIES"]}) == {"Timelapse"}
    assert await names({"spec": ["MULTICHANNEL"]}) == {"Timelapse"}
    assert await names({"spec": ["SPECTRAL"]}) == set()
    assert await names({"spec": ["FLIM"]}) == {"Lifetime"}

    # Whether the axis is *declared* is still askable, and is a different question.
    assert await names({"hasAxisTypes": ["TIME"]}) == {"OneFrame", "Timelapse"}
    assert await names({"hasAxisTypes": ["SPECTRUM"]}) == {"OneBin"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_axes_that_are_not_acquired_denote_a_spec_too(
    db: None, authenticated_context: HttpContext
) -> None:
    """A field and a per-object stack are found by what they are, under the same extent rule."""
    ctx = authenticated_context
    await seed.create_array_dataset(ctx, "Flow", shapes=[[64, 64, 2]], axes=_FLOW)
    await seed.create_array_dataset(ctx, "Lookup", shapes=[[64, 64, 2]], axes=_LOOKUP)
    await seed.create_array_dataset(ctx, "Crops", shapes=[[10, 32, 32]], axes=_CROPS)
    await seed.create_array_dataset(
        ctx, "OneComponent", shapes=[[64, 64, 1]], axes=_FLOW
    )
    await seed.create_array_dataset(ctx, "OneObject", shapes=[[1, 32, 32]], axes=_CROPS)
    await seed.create_array_dataset(ctx, "Plain", shapes=[[64, 64]], axes=seed.YX_AXES)

    data = await execute(ctx, _SPEC_QUERY, {})
    assert {d["name"]: d["spec"] for d in data["arrayDatasets"]} == {
        "Flow": ["IMAGE", "DISPLACEMENT_FIELD"],
        "Lookup": ["IMAGE", "COORDINATE_FIELD"],
        "Crops": ["IMAGE", "INDEXED"],
        "OneComponent": ["IMAGE"],
        "OneObject": ["IMAGE"],
        "Plain": ["IMAGE"],
    }

    async def names(filters: dict) -> set[str]:
        return {
            d["name"]
            for d in (await execute(ctx, _SPEC_QUERY, filters))["arrayDatasets"]
        }

    assert await names({"spec": ["DISPLACEMENT_FIELD"]}) == {"Flow"}
    assert await names({"spec": ["COORDINATE_FIELD"]}) == {"Lookup"}
    assert await names({"spec": ["INDEXED"]}) == {"Crops"}
    assert await names({"spec": ["IMAGE", "INDEXED"]}) == {"Crops"}
    assert await names({"spec": ["DISPLACEMENT_FIELD", "COORDINATE_FIELD"]}) == set()

    # Declared is the other question, as for a single plane.
    assert await names({"hasAxisTypes": ["DISPLACEMENT"]}) == {"Flow", "OneComponent"}
    assert await names({"hasAxisTypes": ["INDEX"]}) == {"Crops", "OneObject"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_dataset_that_is_a_curve_along_one_measured_axis_is_a_trace(
    db: None, authenticated_context: HttpContext
) -> None:
    """One measured axis with extent, at most one enumerating axis beside it: whatever is measured."""
    ctx = authenticated_context
    space, time, channel, index = (
        enums.AxisType.SPACE,
        enums.AxisType.TIME,
        enums.AxisType.CHANNEL,
        enums.AxisType.INDEX,
    )

    async def make(
        name: str, axes: list[tuple[str, enums.AxisType]], shape: list[int]
    ) -> None:
        await seed.create_array_dataset(
            ctx,
            name,
            shapes=[shape],
            axes=[seed.axis(axis_name, axis_type) for axis_name, axis_type in axes],
        )

    await make("Decay", [("tau", enums.AxisType.MICROTIME)], [256])
    await make("Spectrum", [("l", enums.AxisType.SPECTRUM)], [128])
    await make("Recording", [("t", time)], [1000])
    await make("ChannelTraces", [("c", channel), ("t", time)], [3, 1000])
    await make("ObjectTraces", [("i", index), ("t", time)], [10, 1000])
    # An image stored around a curve is still the curve: the single positions do not count.
    await make("PointScan", [("t", time), ("y", space), ("x", space)], [1000, 1, 1])
    # Two measured axes are a surface, and two enumerating ones are more than a line each.
    await make("Kymograph", [("t", time), ("x", space)], [100, 64])
    await make("Grid", [("i", index), ("c", channel), ("t", time)], [10, 3, 1000])
    # A vector per sample is not a height per sample.
    await make("Track", [("t", time), ("p", enums.AxisType.COORDINATE)], [1000, 2])
    # Nothing measured to read along.
    await make("PerObject", [("i", index)], [10])

    data = await execute(ctx, _SPEC_QUERY, {})
    assert {d["name"]: d["spec"] for d in data["arrayDatasets"]} == {
        "Decay": ["SCALAR", "FLIM", "TRACE"],
        "Spectrum": ["SCALAR", "SPECTRAL", "TRACE"],
        "Recording": ["SCALAR", "TIMESERIES", "TRACE"],
        "ChannelTraces": ["SCALAR", "TIMESERIES", "MULTICHANNEL", "TRACE"],
        "ObjectTraces": ["SCALAR", "TIMESERIES", "INDEXED", "TRACE"],
        "PointScan": ["SCALAR", "TIMESERIES", "TRACE"],
        "Kymograph": ["PROFILE", "TIMESERIES"],
        "Grid": ["SCALAR", "TIMESERIES", "MULTICHANNEL", "INDEXED"],
        "Track": ["SCALAR", "TIMESERIES", "COORDINATE_FIELD"],
        "PerObject": ["SCALAR", "INDEXED"],
    }

    async def names(filters: dict) -> set[str]:
        return {
            d["name"]
            for d in (await execute(ctx, _SPEC_QUERY, filters))["arrayDatasets"]
        }

    assert await names({"spec": ["TRACE"]}) == {
        "Decay",
        "Spectrum",
        "Recording",
        "ChannelTraces",
        "ObjectTraces",
        "PointScan",
    }
    assert await names({"spec": ["TRACE", "TIMESERIES"]}) == {
        "Recording",
        "ChannelTraces",
        "ObjectTraces",
        "PointScan",
    }
    assert await names({"spec": ["TRACE", "FLIM"]}) == {"Decay"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_stored_spec_this_build_does_not_know_is_left_out(
    db: None, authenticated_context: HttpContext
) -> None:
    """A rolled-back release reads rows a newer one wrote: an unknown member is not an error."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(
        ctx, "Newer", shapes=[[64, 64]], axes=seed.YX_AXES
    )
    await ArrayDataset.objects.filter(pk=dataset.pk).aupdate(
        stored_spec=["IMAGE", "NOT_YET_NAMED"]
    )

    data = await execute(ctx, _SPEC_QUERY, {})
    assert data["arrayDatasets"] == [{"name": "Newer", "spec": ["IMAGE"]}]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_the_spec_of_a_created_dataset_is_read_off_its_stores_shape(
    db: None, authenticated_context: HttpContext
) -> None:
    """Through the real mutation: the extents come from the store, not from anything the caller says."""
    ctx = authenticated_context
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key="one-plane",
        bucket="zarr",
        shape=[1, 13, 23],
        chunks=[1, 13, 23],
        version="3",
        dtype="uint8",
        populated=True,
    )

    # fill_info() reads zarr metadata from S3; stub it so the pre-set shape stays intact.
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        result = await schema.execute(
            "mutation M($input: CreateArrayDatasetInput!) { createArrayDataset(input: $input) { id spec } }",
            context_value=ctx,
            variable_values={
                "input": {
                    "name": "OnePlane",
                    "data": str(store.id),
                    "scales": [],
                    "axes": [
                        {"name": "z", "type": "SPACE"},
                        {"name": "y", "type": "SPACE"},
                        {"name": "x", "type": "SPACE"},
                    ],
                }
            },
        )
    assert not result.errors, result.errors
    assert result.data["createArrayDataset"]["spec"] == ["IMAGE"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_datasets_stored_under_the_old_rule_are_corrected_by_the_job(
    db: None, authenticated_context: HttpContext
) -> None:
    """A row that says VOLUME for a single plane is rewritten; one with nothing to read extents from is left."""
    ctx = authenticated_context
    zyx = [
        seed.axis("z", enums.AxisType.SPACE),
        seed.axis("y", enums.AxisType.SPACE),
        seed.axis("x", enums.AxisType.SPACE),
    ]
    stale = await seed.create_array_dataset(
        ctx, "OnePlane", shapes=[[1, 13, 23]], axes=zyx
    )
    right = await seed.create_array_dataset(
        ctx, "Stack", shapes=[[4, 13, 23]], axes=zyx
    )
    await ArrayDataset.objects.filter(pk=stale.pk).aupdate(stored_spec=["VOLUME"])
    headless = await ArrayDataset.objects.acreate(
        name="Headless", organization=ctx.request.organization, stored_spec=["VOLUME"]
    )
    # Written before an INDEX axis named a spec.
    crops = await seed.create_array_dataset(
        ctx, "Crops", shapes=[[10, 32, 32]], axes=_CROPS
    )
    await ArrayDataset.objects.filter(pk=crops.pk).aupdate(stored_spec=["IMAGE"])

    await sync_to_async(call_command)("respec_datasets")
    # Any job is safe to run again.
    await sync_to_async(call_command)("respec_datasets")

    assert (await ArrayDataset.objects.aget(pk=stale.pk)).stored_spec == ["IMAGE"]
    assert (await ArrayDataset.objects.aget(pk=right.pk)).stored_spec == ["VOLUME"]
    assert (await ArrayDataset.objects.aget(pk=crops.pk)).stored_spec == [
        "IMAGE",
        "INDEXED",
    ]
    assert (await ArrayDataset.objects.aget(pk=headless.pk)).stored_spec == [
        "VOLUME"
    ], "no shape to read, so nothing is claimed about it"


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_spec_filter_composes_under_and_or(
    db: None, authenticated_context: HttpContext
) -> None:
    """`AND`/`OR` recurse with the same prefix onto one queryset, and the two filters must
    still compose correctly there.

    `spec` reads the materialized `stored_spec` column, so it composes trivially -- each
    branch is an independent `@>` containment Q. `has_axis_types` still annotates, and an
    alias that named only its prefix would collide: Django keeps the first annotation and
    drops the second, while the second branch's Q reads the alias anyway and silently tests
    the first branch's expression. That returns wrong rows rather than raising, which is why
    these assert membership and not just "no error".
    """
    ctx = authenticated_context
    await _seed_spec_datasets(ctx)

    async def names(filters: dict) -> set[str]:
        data = await execute(ctx, _SPEC_QUERY, filters)
        return {d["name"] for d in data["arrayDatasets"]}

    # Two different modifier sets: distinct expressions, so distinct aliases.
    assert await names({"spec": ["MULTICHANNEL"], "AND": {"spec": ["TIMESERIES"]}}) == {
        "Stack"
    }
    assert await names(
        {"hasAxisTypes": ["SPACE"], "AND": {"hasAxisTypes": ["CHANNEL"]}}
    ) == {"Plane", "Stack"}
    # The same expression twice: one shared annotation, and the answer is unchanged.
    assert await names({"spec": ["IMAGE"], "AND": {"spec": ["IMAGE"]}}) == {
        "Bare",
        "Plane",
    }
    assert await names({"spec": ["IMAGE"], "AND": {"spec": ["VOLUME"]}}) == set()
    assert await names({"spec": ["IMAGE"], "OR": {"spec": ["PROFILE"]}}) == {
        "Bare",
        "Plane",
        "Profile",
    }
    # The two filters side by side annotate the same queryset too.
    assert await names({"spec": ["MULTICHANNEL"], "hasAxisTypes": ["TIME"]}) == {
        "Stack"
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_has_axis_types_filter(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    await _seed_spec_datasets(ctx)

    async def names(filters: dict) -> set[str]:
        data = await execute(ctx, _SPEC_QUERY, filters)
        return {d["name"] for d in data["arrayDatasets"]}

    assert await names({"hasAxisTypes": ["TIME"]}) == {"Stack"}
    assert await names({"hasAxisTypes": ["SPECTRUM"]}) == {"Lambda"}
    # All-of, again the same-relation AND case.
    assert await names({"hasAxisTypes": ["TIME", "CHANNEL"]}) == {"Stack"}
    assert await names({"hasAxisTypes": ["CHANNEL", "SPECTRUM"]}) == set()
    assert await names({"hasAxisTypes": ["SPACE"]}) == {
        "Stack",
        "Plane",
        "Bare",
        "Lambda",
        "Profile",
    }
    assert await names({"hasAxisTypes": []}) == {
        "Stack",
        "Plane",
        "Bare",
        "Lambda",
        "Profile",
        "Point",
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_multiscale_filter(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    await seed.create_array_dataset(
        ctx,
        "Pyramid",
        shapes=[[3, 64, 64], [3, 32, 32], [3, 16, 16]],
        axes=seed.SIMPLE_AXES,
    )
    await seed.create_array_dataset(
        ctx, "Flat", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name multiscale }
        }
    """
    data = await execute(ctx, query, {"multiscale": True})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Pyramid"}

    data = await execute(ctx, query, {"multiscale": False})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Flat"}

    # The filter must say what the field says, for every dataset.
    data = await execute(ctx, query, {})
    assert {d["name"]: d["multiscale"] for d in data["arrayDatasets"]} == {
        "Pyramid": True,
        "Flat": False,
    }


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_has_physical_space_filter(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    calibrated = await seed.create_array_dataset(
        ctx, "Calibrated", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )
    await seed.create_array_dataset(
        ctx, "Pixels", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )
    await seed.create_physical_space(
        ctx,
        calibrated,
        axes=[
            seed.physical_axis("c", enums.AxisType.CHANNEL, "a.u."),
            seed.physical_axis("y", enums.AxisType.SPACE, "micrometer"),
            seed.physical_axis("x", enums.AxisType.SPACE, "micrometer"),
        ],
        scale=[1.0, 0.5, 0.5],
    )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name }
        }
    """
    data = await execute(ctx, query, {"hasPhysicalSpace": True})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Calibrated"}

    data = await execute(ctx, query, {"hasPhysicalSpace": False})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Pixels"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_has_physical_space_filter_does_not_duplicate_on_several_spaces(
    db: None, authenticated_context: HttpContext
) -> None:
    """A dataset carries stage space, specimen space, a refined edge -- and is still one row."""
    ctx = authenticated_context
    dataset = await seed.create_array_dataset(
        ctx, "Multi", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )
    axes = [
        seed.physical_axis("c", enums.AxisType.CHANNEL, "a.u."),
        seed.physical_axis("y", enums.AxisType.SPACE, "micrometer"),
        seed.physical_axis("x", enums.AxisType.SPACE, "micrometer"),
    ]
    await seed.create_physical_space(
        ctx, dataset, axes=axes, scale=[1.0, 0.5, 0.5], name="stage"
    )
    await seed.create_physical_space(
        ctx, dataset, axes=axes, scale=[1.0, 0.2, 0.2], name="specimen"
    )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name }
        }
    """
    data = await execute(ctx, query, {"hasPhysicalSpace": True})
    assert [d["name"] for d in data["arrayDatasets"]] == ["Multi"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_scene_filter(
    db: None, authenticated_context: HttpContext
) -> None:
    """`scene` is what is staged, and it reaches the dataset through its lenses' layers."""
    ctx = authenticated_context
    staged = await create_array_dataset(ctx, "Staged")
    await create_array_dataset(ctx, "Unstaged")
    scene = await create_scene(ctx, "Composition")
    lens = await create_lens(staged)
    await Layer.objects.acreate(
        scene=scene,
        kind=enums.LayerKindChoices.IMAGE.value,
        lens=lens,
        blending=enums.BlendingChoices.NORMAL.value,
    )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name }
        }
    """
    data = await execute(ctx, query, {"scene": str(scene.id)})
    assert {d["name"] for d in data["arrayDatasets"]} == {"Staged"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_scene_filter_does_not_duplicate_on_several_layers(
    db: None, authenticated_context: HttpContext
) -> None:
    """Two lenses of one dataset staged in one scene: two layers, still one dataset."""
    ctx = authenticated_context
    staged = await create_array_dataset(ctx, "Staged")
    scene = await create_scene(ctx, "Composition")
    for slices in ([], [{"axis": "y", "start": 8, "stop": 40}]):
        lens = await create_lens(staged, slices=slices)
        await Layer.objects.acreate(
            scene=scene,
            kind=enums.LayerKindChoices.IMAGE.value,
            lens=lens,
            blending=enums.BlendingChoices.NORMAL.value,
        )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name }
        }
    """
    data = await execute(ctx, query, {"scene": str(scene.id)})
    assert [d["name"] for d in data["arrayDatasets"]] == ["Staged"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_array_dataset_filters_combine_over_multiplying_joins(
    db: None, authenticated_context: HttpContext
) -> None:
    """The counting filters must survive the joins the others add.

    `hasPhysicalSpace` and `scene` each join a to-many relation and call `.distinct()`, while
    `spec`, `hasAxisTypes` and `multiscale` count over their own. Combine them and every
    join multiplies the rows the counts see -- which is what `distinct=True` inside each
    Count is for. This dataset has two physical spaces, two staged layers and two pyramid
    levels, so a count that missed it would be off by a factor, not by one.
    """
    ctx = authenticated_context
    calibrated_axes = [
        seed.physical_axis("c", enums.AxisType.CHANNEL, "a.u."),
        seed.physical_axis("y", enums.AxisType.SPACE, "micrometer"),
        seed.physical_axis("x", enums.AxisType.SPACE, "micrometer"),
    ]
    rich = await seed.create_array_dataset(
        ctx, "Rich", shapes=[[3, 64, 64], [3, 32, 32]], axes=seed.SIMPLE_AXES
    )
    await seed.create_physical_space(
        ctx, rich, axes=calibrated_axes, scale=[1.0, 0.5, 0.5], name="stage"
    )
    await seed.create_physical_space(
        ctx, rich, axes=calibrated_axes, scale=[1.0, 0.2, 0.2], name="specimen"
    )
    scene = await create_scene(ctx, "Composition")
    for slices in ([], [{"axis": "y", "start": 8, "stop": 40}]):
        lens = await create_lens(rich, slices=slices)
        await Layer.objects.acreate(
            scene=scene,
            kind=enums.LayerKindChoices.IMAGE.value,
            lens=lens,
            blending=enums.BlendingChoices.NORMAL.value,
        )
    await seed.create_array_dataset(
        ctx, "Plain", shapes=[[3, 64, 64]], axes=seed.SIMPLE_AXES
    )

    query = """
        query List($filters: ArrayDatasetFilter) {
            arrayDatasets(filters: $filters) { name }
        }
    """

    async def names(filters: dict) -> list[str]:
        data = await execute(ctx, query, filters)
        return [d["name"] for d in data["arrayDatasets"]]

    assert await names({"spec": ["IMAGE"], "hasPhysicalSpace": True}) == ["Rich"]
    assert await names({"spec": ["IMAGE"], "scene": str(scene.id)}) == ["Rich"]
    assert await names({"multiscale": True, "hasPhysicalSpace": True}) == ["Rich"]
    assert await names(
        {"hasAxisTypes": ["CHANNEL", "SPACE"], "scene": str(scene.id)}
    ) == ["Rich"]
    assert await names(
        {
            "spec": ["IMAGE", "MULTICHANNEL"],
            "hasPhysicalSpace": True,
            "scene": str(scene.id),
            "multiscale": True,
        }
    ) == ["Rich"]
    # The spatial count is still a count, not a row tally inflated by the joins.
    assert await names({"spec": ["VOLUME"], "hasPhysicalSpace": True}) == []
    assert sorted(await names({"spec": ["IMAGE"]})) == ["Plain", "Rich"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_scene_filters(db: None, authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    await create_scene(ctx, "RootScene")
    await create_scene(ctx, "SubScene")

    query = """
        query List($filters: SceneFilter) {
            scenes(filters: $filters) { id name }
        }
    """

    data = await execute(ctx, query, {"search": "sub"})
    assert {s["name"] for s in data["scenes"]} == {"SubScene"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_layer_filters(db: None, authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    array_dataset = await create_array_dataset(ctx, "ADS")
    lens_a = await create_lens(array_dataset)
    lens_b = await create_lens(
        array_dataset, slices=[{"axis": "y", "start": 8, "stop": 40}]
    )
    scene_a = await create_scene(ctx, "SceneA")
    scene_b = await create_scene(ctx, "SceneB")

    additive = await Layer.objects.acreate(
        scene=scene_a,
        kind=enums.LayerKindChoices.IMAGE.value,
        lens=lens_a,
        blending=enums.BlendingChoices.ADDITIVE.value,
    )
    overlaid = await Layer.objects.acreate(
        scene=scene_b,
        kind=enums.LayerKindChoices.IMAGE.value,
        lens=lens_b,
        blending=enums.BlendingChoices.NORMAL.value,
    )

    query = """
        query List($filters: LayerFilter) {
            layers(filters: $filters) { id }
        }
    """

    data = await execute(ctx, query, {"blending": "NORMAL"})
    assert {layer["id"] for layer in data["layers"]} == {str(overlaid.id)}

    data = await execute(ctx, query, {"scene": str(scene_b.id)})
    assert {layer["id"] for layer in data["layers"]} == {str(overlaid.id)}

    data = await execute(ctx, query, {"lens": str(lens_a.id)})
    assert {layer["id"] for layer in data["layers"]} == {str(additive.id)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_lens_filter_by_dataset(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    ds_a = await create_array_dataset(ctx, "A")
    ds_b = await create_array_dataset(ctx, "B")
    lens_a = await create_lens(ds_a)
    await create_lens(ds_b)

    query = """
        query List($filters: LensFilter) {
            lenses(filters: $filters) { id }
        }
    """
    data = await execute(ctx, query, {"dataset": str(ds_a.id)})
    assert {lens["id"] for lens in data["lenses"]} == {str(lens_a.id)}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_annotation_filters(db: None, authenticated_context: HttpContext) -> None:
    ctx = authenticated_context
    ds_a = await create_array_dataset(ctx, "A")
    ds_b = await create_array_dataset(ctx, "B")

    def seed_collection(name: str, dataset: ArrayDataset) -> AnnotationCollection:
        # An annotation lives in its collection's own system; the `dataset` filter
        # resolves through the collection's derivation edge, so the fixture authors one.
        system = CoordinateSystem.objects.create(
            name=f"{name}/drawing", organization=ctx.request.organization
        )
        collection = AnnotationCollection.objects.create(
            name=name, coordinate_system=system, organization=ctx.request.organization
        )
        Transformation.objects.create(
            kind=enums.TransformKindChoices.IDENTITY.value,
            input=system,
            output=dataset.intrinsic_coordinate_system,
            organization=ctx.request.organization,
        )
        return collection

    collection_a = await sync_to_async(seed_collection)("CollA", ds_a)
    collection_b = await sync_to_async(seed_collection)("CollB", ds_b)
    system_b = await sync_to_async(lambda: collection_b.coordinate_system)()
    await Annotation.objects.acreate(
        collection=collection_a,
        name="LeftRect",
        vectors=[[0.0, 0.0, 0.0], [0.0, 10.0, 10.0]],
        kind=enums.AnnotationKindChoices.RECTANGLE.value,
    )
    await Annotation.objects.acreate(
        collection=collection_b,
        name="RightPoly",
        vectors=[[0.0, 100.0, 100.0], [0.0, 200.0, 200.0]],
        kind=enums.AnnotationKindChoices.POLYGON.value,
    )

    query = """
        query List($filters: AnnotationFilter) {
            annotations(filters: $filters) { id name }
        }
    """

    data = await execute(ctx, query, {"kind": "RECTANGLE"})
    assert {r["name"] for r in data["annotations"]} == {"LeftRect"}

    # `dataset` still filters, now through the collection's derivation edge.
    data = await execute(ctx, query, {"dataset": str(ds_a.id)})
    assert {r["name"] for r in data["annotations"]} == {"LeftRect"}

    data = await execute(ctx, query, {"coordinateSystem": str(system_b.id)})
    assert {r["name"] for r in data["annotations"]} == {"RightPoly"}

    data = await execute(ctx, query, {"collection": str(collection_b.id)})
    assert {r["name"] for r in data["annotations"]} == {"RightPoly"}

    data = await execute(ctx, query, {"search": "poly"})
    assert {r["name"] for r in data["annotations"]} == {"RightPoly"}


_ROOTS_QUERY = """
    query Roots($filters: RootFilter) {
        roots(filters: $filters, pagination: {limit: 50}) { name }
    }
"""


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_axes_say_which_axes_and_how_big(
    db: None, authenticated_context: HttpContext
) -> None:
    """`axes` asks for axes by type or name, sized in a range, and how many: datasets and roots alike."""
    ctx = authenticated_context
    zyx = [
        seed.axis("z", enums.AxisType.SPACE),
        seed.axis("y", enums.AxisType.SPACE),
        seed.axis("x", enums.AxisType.SPACE),
    ]
    await seed.create_array_dataset(
        ctx, "Stack", shapes=[[5, 3, 40, 600, 700]], axes=_TCZYX
    )
    await seed.create_array_dataset(ctx, "Plane", shapes=[[1, 512, 256]], axes=zyx)
    await seed.create_array_dataset(ctx, "Small", shapes=[[1, 64, 64]], axes=zyx)

    async def names(axes: list[dict]) -> set[str]:
        data = await execute(ctx, _SPEC_QUERY, {"axes": axes})
        return {d["name"] for d in data["arrayDatasets"]}

    big = {"type": "SPACE", "size": {"gte": 512}}
    assert await names([big]) == {"Stack", "Plane"}
    assert await names([{**big, "count": {"gte": 2}}]) == {"Stack"}
    assert await names([{"type": "TIME", "count": {"exact": 0}}]) == {"Plane", "Small"}
    assert await names([{"name": "C", "size": {"exact": 3}}]) == {"Stack"}
    assert await names([big, {"type": "TIME", "count": {"exact": 0}}]) == {"Plane"}

    roots = await execute(ctx, _ROOTS_QUERY, {"axes": [{**big, "count": {"gte": 2}}]})
    assert {r["name"] for r in roots["roots"]} == {"Stack"}
