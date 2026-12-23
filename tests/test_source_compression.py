"""What compression had done to a dataset's values before it came here: said, or read off a JPEG."""

import pytest
from kante.context import HttpContext

from core import models
from mikro_server.schema import schema
from tests import seed

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

KEY = "@mikro/source_compression"
SAY = """
mutation S($input: UpdateArrayDatasetInput!) {
  updateArrayDataset(input: $input) { name sourceCompression }
}
"""
READ = """
query R($id: ID!) {
  arrayDataset(id: $id) { sourceCompression descriptors lenses { descriptors } }
}
"""
SAID = "query F($said: SourceCompression!) { arrayDatasets(filters: {sourceCompression: $said}) { id } }"
LINK = "mutation L($input: LinkFileInput!) { linkFile(input: $input) { id } }"


async def run(ctx: HttpContext, query: str, variables: dict) -> dict:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


async def dataset_of(ctx: HttpContext, name: str) -> models.ArrayDataset:
    return await seed.create_array_dataset(ctx, name, shapes=[[3, 64, 64]])


async def link(ctx: HttpContext, dataset: models.ArrayDataset, name: str) -> None:
    folder = await seed.create_folder(ctx, name)
    file = await seed.create_file(ctx, name, folder)
    sources = {"dataset": str(dataset.pk), "sourceFiles": [{"file": str(file.pk)}]}
    await run(ctx, LINK, {"input": sources})


async def said(ctx: HttpContext, dataset: models.ArrayDataset) -> str | None:
    """What it answers, checked to be what its descriptors and its lenses' say too."""
    read = (await run(ctx, READ, {"id": str(dataset.pk)}))["arrayDataset"]
    for described in (read, *read["lenses"]):
        assert described["descriptors"].get(KEY) == read["sourceCompression"]
        assert (KEY in described["descriptors"]) == bool(read["sourceCompression"])
    return read["sourceCompression"]


async def test_it_is_unknown_until_said_and_found_by_it(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    scan, other = await dataset_of(ctx, "scan"), await dataset_of(ctx, "other")
    await seed.create_lens(ctx, scan, slices=[{"axis": "x", "start": 0, "stop": 8}])
    assert await said(ctx, scan) is None

    lossy = {"id": str(scan.pk), "sourceCompression": "LOSSY"}
    changed = (await run(ctx, SAY, {"input": lossy}))["updateArrayDataset"]
    assert changed == {"name": "scan", "sourceCompression": "LOSSY"}
    assert await said(ctx, scan) == "LOSSY"

    # A rename leaves it as it is.
    await run(ctx, SAY, {"input": {"id": str(scan.pk), "name": "slide"}})
    assert await said(ctx, scan) == "LOSSY"

    found = await run(ctx, SAID, {"said": "LOSSY"})
    assert found["arrayDatasets"] == [{"id": str(scan.pk)}]
    # Nobody said anything of the other: it is not called lossless.
    assert (await run(ctx, SAID, {"said": "LOSSLESS"}))["arrayDatasets"] == []
    assert await said(ctx, other) is None


async def test_a_jpeg_it_was_read_from_says_lossy_unless_told_otherwise(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    photo, picture, told = [
        await dataset_of(ctx, name) for name in ("photo", "picture", "told")
    ]
    await link(ctx, photo, "IMG_0042.JPG")
    assert await said(ctx, photo) == "LOSSY"

    # A slide or a TIFF may be either: nothing is guessed.
    await link(ctx, picture, "slide.svs")
    assert await said(ctx, picture) is None

    await run(
        ctx, SAY, {"input": {"id": str(told.pk), "sourceCompression": "LOSSLESS"}}
    )
    await link(ctx, told, "lossless.jpg")
    assert await said(ctx, told) == "LOSSLESS"


async def test_computed_data_is_what_its_source_is(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    mask = await dataset_of(ctx, "mask")
    await models.ArrayDataset.objects.filter(pk=mask.pk).aupdate(key="mask")
    result = await schema.execute(
        SAY,
        context_value=ctx,
        variable_values={"input": {"id": str(mask.pk), "sourceCompression": "LOSSY"}},
    )
    assert result.errors and "computed from" in str(result.errors[0])
