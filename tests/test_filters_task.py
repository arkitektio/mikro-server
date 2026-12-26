"""Filters on the tasks query: created window, assigner, parent and search."""

import datetime

import pytest
from kante.context import HttpContext
from koherent.models import Task

from core import models
from mikro_server.schema import schema

QUERY = """
    query Tasks($filters: TaskFilter) {
        tasks(filters: $filters) { taskId }
    }
"""


async def _seed_task(ctx: HttpContext, task_id: str, **overrides: object) -> Task:
    fields = dict(
        task_id=task_id,
        root_task_id=task_id,
        assigner=ctx.request.user,
        assigner_sub=ctx.request.user.sub,
        caller_sub=ctx.request.user.sub,
        agent_sub=ctx.request.user.sub,
        agent_client_id="mikroscope-app",
        issuer="rekuest",
        token_id=f"jti-{task_id}",
        args_hash="sha256-deadbeef",
        args_hash_algorithm="v1",
        organization=ctx.request.organization,
    )
    fields.update(overrides)
    return await Task.objects.acreate(**fields)


async def _query_task_ids(ctx: HttpContext, filters: dict) -> set[str]:
    result = await schema.execute(
        QUERY, context_value=ctx, variable_values={"filters": filters}
    )
    assert not result.errors, result.errors
    return {t["taskId"] for t in result.data["tasks"]}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_tasks_filter_by_created_window(
    db: None, authenticated_context: HttpContext
) -> None:
    """createdBefore/createdAfter bound the task list by creation time."""
    early = await _seed_task(authenticated_context, "early")
    await _seed_task(authenticated_context, "late")
    # created_at is auto_now_add; move one row firmly into the past.
    cutoff = early.created_at - datetime.timedelta(days=1)
    await Task.objects.filter(pk=early.pk).aupdate(
        created_at=cutoff - datetime.timedelta(days=1)
    )

    assert await _query_task_ids(
        authenticated_context, {"createdBefore": cutoff.isoformat()}
    ) == {"early"}
    assert await _query_task_ids(
        authenticated_context, {"createdAfter": cutoff.isoformat()}
    ) == {"late"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_tasks_filter_by_assigner(
    db: None, authenticated_context: HttpContext
) -> None:
    """assigner (sub) and assignerId (database ID) both narrow to the assigning user."""
    await _seed_task(authenticated_context, "mine")
    await _seed_task(
        authenticated_context, "nobodys", assigner=None, assigner_sub="ghost"
    )

    user = authenticated_context.request.user
    assert await _query_task_ids(authenticated_context, {"assigner": user.sub}) == {
        "mine"
    }
    assert await _query_task_ids(
        authenticated_context, {"assignerId": str(user.id)}
    ) == {"mine"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_tasks_filter_by_parent_task_id(
    db: None, authenticated_context: HttpContext
) -> None:
    """parentTaskId (FilterLookup) matches the parent task id string."""
    await _seed_task(authenticated_context, "child", parent_task_id="root-task")
    await _seed_task(authenticated_context, "orphan")

    assert await _query_task_ids(
        authenticated_context, {"parentTaskId": {"exact": "root-task"}}
    ) == {"child"}


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_tasks_search_matches_task_id_or_agent_client_id(
    db: None, authenticated_context: HttpContext
) -> None:
    """search matches case-insensitively on either the task id or the executing agent client id."""
    await _seed_task(
        authenticated_context, "Deconvolution-Run", agent_client_id="other"
    )
    await _seed_task(
        authenticated_context, "plain", agent_client_id="SegmentationSuite"
    )

    assert await _query_task_ids(
        authenticated_context, {"search": "deconvolution"}
    ) == {"Deconvolution-Run"}
    assert await _query_task_ids(authenticated_context, {"search": "segmentation"}) == {
        "plain"
    }
    assert (
        await _query_task_ids(authenticated_context, {"search": "no-such-thing"})
        == set()
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_filter_by_what_was_called(
    db: None, authenticated_context: HttpContext
) -> None:
    """Tasks, and what they made, are found by the action and the args it ran with."""
    calls: dict[str, tuple[str, dict[str, object] | None]] = {
        "low": ("Segment Cells", {"flow": 0.2, "a__b": "x"}),
        "high": ("Segment Cells", {"flow": 0.8, "contains": [1, 2]}),
        "empty": ("Segment Cells", {"flow": None}),
        "missing": ("Segment Cells", {}),
        "switch": ("Segment Cells", {"flow": True}),
        "text": ("Segment Cells", {"flow": "0.2"}),
        "unknown": ("Segment Cells", None),
        "other": ("Blur", {"flow": 0.2}),
    }
    for name, (action, args) in calls.items():
        task = await _seed_task(
            authenticated_context,
            name,
            action_name=action,
            action_hash=f"sha-{action}",
            args=args,
        )
        await models.Folder.objects.acreate(
            name=name,
            organization=authenticated_context.request.organization,
            creator=authenticated_context.request.user,
            membership=authenticated_context.request.membership,
            created_through=task,
        )

    async def found(**call: object) -> set[str]:
        tasks = await _query_task_ids(authenticated_context, {"call": call})
        result = await schema.execute(
            """
            query Made($filters: FolderFilter) {
                folders(filters: $filters) { name createdThrough { args actionName } }
            }
            """,
            context_value=authenticated_context,
            variable_values={"filters": {"madeBy": call}},
        )
        assert not result.errors, result.errors
        assert result.data
        folders = result.data["folders"]
        assert {f["name"] for f in folders} == tasks
        for folder in folders:
            action, args = calls[folder["name"]]
            assert folder["createdThrough"] == {"args": args, "actionName": action}
        return tasks

    async def with_arg(key: str, **condition: object) -> set[str]:
        return await found(action="Segment Cells", args=[{"key": key, **condition}])

    assert await found(action="Blur") == {"other"}
    assert await found(actionHash="sha-Segment Cells") == set(calls) - {"other"}
    assert await with_arg("flow", equals=0.2) == {"low"}
    assert await with_arg("flow", equals="0.2") == {"text"}
    assert await with_arg("flow", equals=True) == {"switch"}
    assert await with_arg("flow", equals=None) == {"empty", "missing"}
    assert await with_arg("flow", max=0.4) == {"low"}
    assert await with_arg("flow", min=0.4) == {"high"}
    assert await with_arg("flow", min=0.1, max=0.9) == {"low", "high"}
    # Keys that would mean something else in a Django path.
    assert await with_arg("a__b", equals="x") == {"low"}
    assert await with_arg("contains", equals=[1, 2]) == {"high"}
