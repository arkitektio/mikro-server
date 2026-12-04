"""A folder's name is unique among its siblings; at the top level, per organization."""

import pytest
from kante.context import HttpContext

from core.models import Folder
from mikro_server.schema import schema
from tests.seed import create_folder

CREATE = "mutation ($name: String!, $parent: ID) { createFolder(input: {name: $name, parent: $parent}) { id } }"
ENSURE = "mutation ($name: String!, $parent: ID) { ensureFolder(input: {name: $name, parent: $parent}) { id } }"
RENAME = "mutation ($id: ID!, $name: String!) { updateFolder(input: {id: $id, name: $name}) { id name } }"
MOVE = "mutation ($selfs: [ID!]!, $other: ID!) { putFoldersInFolder(input: {selfs: $selfs, other: $other}) { id } }"
RELEASE = "mutation ($selfs: [ID!]!, $other: ID!) { releaseFoldersFromFolder(input: {selfs: $selfs, other: $other}) { id } }"


async def _run(
    ctx: HttpContext, query: str, **variables: object
) -> tuple[dict | None, str | None]:
    result = await schema.execute(query, context_value=ctx, variable_values=variables)
    message = result.errors[0].message if result.errors else None
    return result.data, message


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_taken_top_level_name_is_refused_in_a_sentence(
    db: None, authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    await create_folder(bot_context, "Experiment")

    _, error = await _run(authenticated_context, CREATE, name="Experiment")

    assert error == (
        "A folder named 'Experiment' is already at the top level. "
        "Folder names are unique within their parent: choose another name."
    )
    assert await Folder.objects.filter(name="Experiment").acount() == 1


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_name_is_unique_among_siblings_only(
    db: None, authenticated_context: HttpContext
) -> None:
    one = await create_folder(authenticated_context, "One")
    two = await create_folder(authenticated_context, "Two")
    await create_folder(authenticated_context, "day1", parent=one)

    _, refused = await _run(
        authenticated_context, CREATE, name="day1", parent=str(one.pk)
    )
    assert refused is not None and "already in 'One'" in refused

    # The same name under another parent, or at the top level, is another folder.
    _, error = await _run(
        authenticated_context, CREATE, name="day1", parent=str(two.pk)
    )
    assert error is None
    _, error = await _run(authenticated_context, CREATE, name="day1")
    assert error is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_other_organizations_have_their_own_top_level(
    db: None, authenticated_context: HttpContext, other_org_context: HttpContext
) -> None:
    await create_folder(other_org_context, "Experiment")

    _, error = await _run(authenticated_context, CREATE, name="Experiment")
    assert error is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_every_member_keeps_a_default_folder_called_default(
    db: None, authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    await create_folder(authenticated_context, "Default", is_default=True)
    await create_folder(bot_context, "Default", is_default=True)

    # And a plain folder may still take the name beside them.
    _, error = await _run(authenticated_context, CREATE, name="Default")
    assert error is None
    assert (
        await Folder.objects.filter(name="Default", parent__isnull=True).acount() == 3
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_ensure_returns_a_colleagues_folder(
    db: None, authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    theirs = await create_folder(bot_context, "Shared")
    child = await create_folder(bot_context, "day1", parent=theirs)

    data, error = await _run(authenticated_context, ENSURE, name="Shared")
    assert error is None and data is not None
    assert data["ensureFolder"]["id"] == str(theirs.pk)

    data, error = await _run(
        authenticated_context, ENSURE, name="day1", parent=str(theirs.pk)
    )
    assert error is None and data is not None
    assert data["ensureFolder"]["id"] == str(child.pk)

    data, error = await _run(
        authenticated_context, ENSURE, name="day2", parent=str(theirs.pk)
    )
    assert error is None and data is not None
    assert await Folder.objects.filter(parent=theirs).acount() == 2


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_ensure_does_not_pick_a_default_folder(
    db: None, authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    default = await create_folder(bot_context, "Default", is_default=True)

    data, error = await _run(authenticated_context, ENSURE, name="Default")
    assert error is None and data is not None
    assert data["ensureFolder"]["id"] != str(default.pk)


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_renaming_onto_a_sibling_is_refused_and_onto_itself_is_not(
    db: None, authenticated_context: HttpContext
) -> None:
    await create_folder(authenticated_context, "Taken")
    folder = await create_folder(authenticated_context, "Mine")

    _, refused = await _run(
        authenticated_context, RENAME, id=str(folder.pk), name="Taken"
    )
    assert refused is not None and "already at the top level" in refused
    await folder.arefresh_from_db()
    assert folder.name == "Mine"

    _, error = await _run(authenticated_context, RENAME, id=str(folder.pk), name="Mine")
    assert error is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_move_onto_a_taken_name_moves_nothing(
    db: None, authenticated_context: HttpContext
) -> None:
    target = await create_folder(authenticated_context, "Target")
    await create_folder(authenticated_context, "day1", parent=target)
    free = await create_folder(authenticated_context, "day2")
    clash = await create_folder(authenticated_context, "day1")

    _, refused = await _run(
        authenticated_context,
        MOVE,
        selfs=[str(free.pk), str(clash.pk)],
        other=str(target.pk),
    )
    assert refused is not None and "already in 'Target'" in refused
    assert await Folder.objects.filter(pk=free.pk, parent__isnull=True).aexists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_moving_two_of_one_name_together_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    target = await create_folder(authenticated_context, "Target")
    a = await create_folder(authenticated_context, "A")
    b = await create_folder(authenticated_context, "B")
    first = await create_folder(authenticated_context, "Same", parent=a)
    second = await create_folder(authenticated_context, "Same", parent=b)

    _, refused = await _run(
        authenticated_context,
        MOVE,
        selfs=[str(first.pk), str(second.pk)],
        other=str(target.pk),
    )
    assert (
        refused is not None and "Two of the folders to move are named 'Same'" in refused
    )
    assert not await Folder.objects.filter(parent=target).aexists()


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_releasing_to_a_taken_top_level_name_is_refused(
    db: None, authenticated_context: HttpContext
) -> None:
    await create_folder(authenticated_context, "Raw")
    holder = await create_folder(authenticated_context, "Holder")
    nested = await create_folder(authenticated_context, "Raw", parent=holder)

    _, refused = await _run(
        authenticated_context, RELEASE, selfs=[str(nested.pk)], other=str(holder.pk)
    )
    assert refused is not None and "already at the top level" in refused
    assert await Folder.objects.filter(pk=nested.pk, parent=holder).aexists()
