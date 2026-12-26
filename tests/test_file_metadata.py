"""What a file says of itself is kept with the file, once, and a dataset reaches it through its link."""

import json
from typing import Any

import pytest
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import models
from mikro_server.schema import schema
from tests.seed import create_array_dataset, create_file, create_folder

SET = """
mutation($input: SetFileMetadataInput!) {
  setFileMetadata(input: $input) {
    id seriesIdentifier format metadata creatorClient { id } creator { id } file { id }
  }
}
"""


async def _set(
    ctx: HttpContext, file: models.File, said: object, **more: object
) -> ExecutionResult:
    return await schema.execute(
        SET,
        context_value=ctx,
        variable_values={
            "input": {"file": str(file.pk), "metadataString": json.dumps(said), **more}
        },
    )


def _data(result: ExecutionResult) -> dict[str, Any]:
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_part_is_said_once_and_reached_from_its_dataset(
    db: None, authenticated_context: HttpContext
) -> None:
    ctx = authenticated_context
    file = await create_file(ctx, "slide.lif", await create_folder(ctx, "F"))
    dataset = await create_array_dataset(ctx, "Series 1")
    for series in ("a", "b"):
        await models.FileLink.objects.acreate(
            file=file,
            dataset=dataset,
            direction="SOURCE",
            series_identifier=series,
            organization=ctx.request.organization,
        )

    first = await _set(ctx, file, {"v": 1}, seriesIdentifier="a", format="leica-lif")
    said = _data(first)["setFileMetadata"]
    assert said["metadata"] == {"v": 1} and said["creator"] and said["creatorClient"]
    again = await _set(ctx, file, {"v": 2}, seriesIdentifier="a", format="leica-lif")
    assert _data(again)["setFileMetadata"]["id"] == said["id"]
    whole = await _set(ctx, file, {"all": True})
    assert _data(whole)["setFileMetadata"]["seriesIdentifier"] == ""

    read = await schema.execute(
        """
        query($file: ID!, $dataset: ID!) {
          file(id: $file) { metadata { seriesIdentifier metadata } }
          arrayDataset(id: $dataset) { sourceFiles { seriesIdentifier metadata { metadata } } }
          files(filters: {hasMetadata: true}) { id }
          without: files(filters: {hasMetadata: false}) { id }
        }
        """,
        context_value=ctx,
        variable_values={"file": str(file.pk), "dataset": str(dataset.pk)},
    )
    said_now = _data(read)
    assert said_now["file"]["metadata"] == [
        {"seriesIdentifier": "", "metadata": {"all": True}},
        {"seriesIdentifier": "a", "metadata": {"v": 2}},
    ]
    links = {
        link["seriesIdentifier"]: link["metadata"]
        for link in said_now["arrayDataset"]["sourceFiles"]
    }
    assert links == {"a": {"metadata": {"v": 2}}, "b": None}
    assert said_now["files"] == [{"id": str(file.pk)}] and said_now["without"] == []


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_only_of_ones_own_organization_and_only_an_object(
    db: None,
    authenticated_context: HttpContext,
    same_user_other_org_context: HttpContext,
) -> None:
    folder = await create_folder(authenticated_context, "F")
    file = await create_file(authenticated_context, "a.tif", folder)
    assert (await _set(same_user_other_org_context, file, {"v": 1})).errors
    for nothing in ([1], {}):
        assert (await _set(authenticated_context, file, nothing)).errors
    assert not await models.FileMetadata.objects.aexists()
