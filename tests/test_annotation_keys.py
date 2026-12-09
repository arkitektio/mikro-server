"""An annotation collection keys a table: a shape's index is the id, as a mask's pixel value is."""

import pytest
from asgiref.sync import sync_to_async
from kante.context import HttpContext
from strawberry.types import ExecutionResult

from core import models
from mikro_server.schema import schema
from tests import seed

CREATE_COLLECTION = """
mutation Create($input: CreateAnnotationCollectionInput!) {
  createAnnotationCollection(input: $input) { id coordinateSystem { id } }
}
"""

DRAW = """
mutation Draw($input: CreateAnnotationsInput!) {
  createAnnotations(input: $input) { id index }
}
"""

CREATE_TABLE = """
mutation Create($input: CreateTableDatasetInput!) {
  createTableDataset(input: $input) { id }
}
"""

PLANS = """
query Plans($system: ID!, $tables: [ID!]) {
  attributePlans(system: $system, tables: $tables) {
    sample {
      __typename consumes produces
      ... on AnnotationSample { collection { id } }
    }
    hops { table { id } }
  }
}
"""

SQUARE = [[0.0, 0.0], [0.0, 4.0], [4.0, 4.0], [4.0, 0.0]]


async def _collection(ctx: HttpContext) -> dict:
    result = await schema.execute(
        CREATE_COLLECTION,
        context_value=ctx,
        variable_values={
            "input": {
                "name": "ROIs",
                "axes": [
                    {"name": "y", "type": "SPACE"},
                    {"name": "x", "type": "SPACE"},
                ],
            }
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    return result.data["createAnnotationCollection"]


async def _draw(
    ctx: HttpContext, collection: str, indices: list[int | None]
) -> ExecutionResult:
    result = await schema.execute(
        DRAW,
        context_value=ctx,
        variable_values={
            "input": {
                "collection": collection,
                "annotations": [
                    {"kind": "POLYGON", "vectors": SQUARE, "filled": True}
                    | ({} if index is None else {"index": index})
                    for index in indices
                ],
            }
        },
    )
    return result


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_an_index_is_never_handed_out_twice(
    authenticated_context: HttpContext,
) -> None:
    """A requested index raises the mark; a deleted newest shape does not free its index."""
    ctx = authenticated_context
    collection = (await _collection(ctx))["id"]

    drawn = await _draw(ctx, collection, [5, None, None])
    assert not drawn.errors, drawn.errors
    assert drawn.data is not None
    assert [a["index"] for a in drawn.data["createAnnotations"]] == [5, 6, 7]

    newest = drawn.data["createAnnotations"][-1]["id"]
    await sync_to_async(models.Annotation.objects.filter(pk=newest).delete)()
    again = await _draw(ctx, collection, [None])
    assert again.data is not None, again.errors
    assert [a["index"] for a in again.data["createAnnotations"]] == [8]

    taken = await _draw(ctx, collection, [5])
    assert taken.errors and "already a shape's" in str(taken.errors[0])


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_collection_keys_a_table_by_its_shapes(
    authenticated_context: HttpContext,
) -> None:
    """The plan's id comes from the picked shape; `tables` keeps only the named landings."""
    ctx = authenticated_context
    collection = await _collection(ctx)
    system = collection["coordinateSystem"]["id"]

    result = await schema.execute(
        CREATE_TABLE,
        context_value=ctx,
        variable_values={
            "input": await seed.table_input(
                ctx,
                "cells",
                [
                    {
                        "name": "roi",
                        "dtype": "BIGINT",
                        "role": "COORDINATE",
                        "axisType": "INDEX",
                    },
                    {"name": "peak_dff", "dtype": "DOUBLE", "role": "ATTRIBUTE"},
                ],
                identified_by={
                    "roi": [
                        {
                            "kind": "ANNOTATION_COLLECTION",
                            "annotationCollection": collection["id"],
                        }
                    ]
                },
            )
        },
    )
    assert not result.errors, result.errors
    assert result.data is not None
    table = result.data["createTableDataset"]["id"]

    plans = await schema.execute(
        PLANS, context_value=ctx, variable_values={"system": system}
    )
    assert not plans.errors, plans.errors
    assert plans.data is not None
    (plan,) = plans.data["attributePlans"]
    assert plan["sample"]["__typename"] == "AnnotationSample"
    assert plan["sample"]["collection"]["id"] == collection["id"]
    assert (plan["sample"]["consumes"], plan["sample"]["produces"]) == (
        ["y", "x"],
        ["roi"],
    )
    assert plan["hops"][0]["table"]["id"] == table

    options = await schema.execute(
        "query O($id: ID!) { annotationColorByOptions(annotationCollection: $id) { column { name } } }",
        context_value=ctx,
        variable_values={"id": collection["id"]},
    )
    assert not options.errors, options.errors
    assert options.data is not None
    assert "peak_dff" in [
        o["column"]["name"] for o in options.data["annotationColorByOptions"]
    ]

    none = await schema.execute(
        PLANS, context_value=ctx, variable_values={"system": system, "tables": ["0"]}
    )
    assert none.data is not None, none.errors
    assert none.data["attributePlans"] == []
