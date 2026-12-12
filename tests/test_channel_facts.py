"""Stored channel facts stay what labelling computes, whichever input changes.

The oracle: after every write, through the writer a client uses, each dataset's stored facts
equal a fresh computation for nobody in particular. Every step changes what some channel
shows or detects, so a writer whose receiver is missing leaves a dataset behind and fails
here -- a filter test alone would not notice.
"""

import datetime

import pytest
from asgiref.sync import sync_to_async
from django.core.management import call_command
from kante.context import HttpContext

from core import models as core_models
from entity import channel_facts, labelling, models
from tests import seed
from tests.test_channel_labelling import (
    CLASS,
    ENTITY,
    INSTANCE,
    _stained_stack,
    kind,
    run,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.asyncio]

UPDATE_KIND = "mutation U($input: UpdateEntityKindInput!) { updateEntityKind(input: $input) { id } }"
UPDATE_ENTITY = (
    "mutation U($input: UpdateEntityInput!) { updateEntity(input: $input) { id } }"
)
SET_PART_OF = "mutation S($input: SetPartOfInput!) { setPartOf(input: $input) { id } }"
DELETE_INSTANCE = "mutation D($id: ID!) { deleteInstanceMention(input: {id: $id}) }"
MEASURE = "mutation M($input: RecordEventInput!) { recordEvent(input: $input) { id } }"
MOVE = "mutation M($input: UpdateEventInput!) { updateEvent(input: $input) { id } }"
DELETE_EVENT = "mutation D($id: ID!) { deleteEvent(input: {id: $id}) }"
ATTACH = "mutation A($input: CreateCoordinateAnchorInput!) { createCoordinateAnchor(input: $input) { id } }"
FIND = "query F($filters: MeasuredArrayDatasetFilter) { measuredArrayDatasets(filters: $filters) { name } }"
DESIGN = (
    "mutation D($input: DesignProjectInput!) { designProject(input: $input) { id } }"
)


def _drift(organization_id: int) -> dict[str, tuple[list, list]]:
    """Each dataset whose stored facts are not what labelling computes: name → (stored, computed)."""
    found = {}
    for dataset in core_models.ArrayDataset.objects.filter(
        organization_id=organization_id
    ):
        computed = labelling.compute(dataset)
        want, have = channel_facts.facts_of(computed), channel_facts.stored(dataset.pk)
        held = models.DatasetLabelling.objects.filter(dataset=dataset).first()
        kinds_ok = held is None or sorted(held.kinds) == sorted(computed.kinds)
        if want != have or not kinds_ok:
            found[dataset.name] = (have, want)
    return found


def _shown(dataset: core_models.ArrayDataset) -> list[tuple[int | None, str, str]]:
    """The stored facts, readably: (channel, role, kind key)."""
    return sorted(
        (f.channel, f.role, f.kind.key)
        for f in models.ChannelFact.objects.filter(dataset=dataset).select_related(
            "kind"
        )
    )


class Oracle:
    def __init__(self, ctx: HttpContext) -> None:
        self.org = ctx.request.organization.pk  # pyright: ignore[reportAttributeAccessIssue]

    async def holds(self, step: str) -> None:
        drift = await sync_to_async(_drift)(self.org)
        assert not drift, f"after {step}: {drift}"


async def shown(dataset: core_models.ArrayDataset) -> list[tuple[int | None, str, str]]:
    return await sync_to_async(_shown)(dataset)


async def _channel_dataset(
    ctx: HttpContext, name: str, labels: list[str]
) -> core_models.ArrayDataset:
    dataset = await seed.create_array_dataset(ctx, name, shapes=[[len(labels), 8, 8]])
    for index, label in enumerate(labels):
        await run(
            ctx,
            ATTACH,
            {
                "input": {
                    "dataset": str(dataset.pk),
                    "anchor": {
                        "axisAnchors": [{"axis": "c", "value": index}],
                        "label": {"label": label},
                    },
                }
            },
        )
    return dataset


async def test_every_writer_keeps_the_stored_facts_what_labelling_computes(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    org = ctx.request.organization
    oracle = Oracle(ctx)
    stack, parts = await _stained_stack(ctx)
    await oracle.holds("the stained stack")
    assert (0, "SHOWS", "MAP2") in await shown(stack)

    # A measurement record sets when the data was taken: corrected to before the staining, the stain is gone.
    slice_ = await models.Entity.objects.aget(name="Slice 3")
    measured = await seed.create_array_dataset(ctx, "measured", shapes=[[1, 8, 8]])
    m_c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=measured, organization=org, coordinates={"c": 0}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=m_c0, state={"channel": {"excitation": 488_000, "emission": 520_000}}
    )
    record = {
        "category": "MEASUREMENT",
        "start": "2026-12-01T09:00:00Z",
        "measured": [{"source": {"anchor": str(m_c0.pk)}, "entity": str(slice_.pk)}],
    }
    first = (await run(ctx, MEASURE, {"input": record}))["recordEvent"]["id"]
    await oracle.holds("a measurement")
    assert (0, "SHOWS", "MAP2") in await shown(measured)
    await run(ctx, MOVE, {"input": {"id": first, "start": "2026-10-01T09:00:00Z"}})
    await oracle.holds("a measurement moved in time")
    assert (0, "SHOWS", "MAP2") not in await shown(measured)

    # An acquisition window on the anchor the slice is measured at does the same.
    whole = await core_models.CoordinateAnchor.objects.aget(
        dataset=stack, coordinates={}
    )
    taken = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    window = await core_models.AcquisitionWindow.objects.acreate(
        anchor=whole, start=taken, end=taken
    )
    await oracle.holds("an acquisition window")
    assert (0, "SHOWS", "MAP2") not in await shown(stack)
    await window.adelete()
    await oracle.holds("the window removed")
    assert (0, "SHOWS", "MAP2") in await shown(stack)

    # Said of a channel: c1 detects AF488 too.
    c1 = await core_models.CoordinateAnchor.objects.aget(
        dataset=stack, coordinates={"c": 1}
    )
    af488 = await models.EntityKind.objects.aget(key="AF488")
    said = {"verb": "DETECTS", "kind": str(af488.pk), "source": {"anchor": str(c1.pk)}}
    await run(ctx, CLASS, {"input": said})
    await oracle.holds("a DETECTS mention")
    assert (1, "FLUOROPHORE", "AF488") in await shown(stack)

    # A kind's behaviours: the primary no longer binds MAP2.
    primary = await models.EntityKind.objects.aget(key="AntiMAP2")
    igg = await models.EntityKind.objects.aget(key="ChickenIgG")
    await run(
        ctx,
        UPDATE_KIND,
        {"input": {"id": str(primary.pk), "behaviours": [{"bears": str(igg.pk)}]}},
    )
    await oracle.holds("a kind's behaviours")
    assert (0, "SHOWS", "MAP2") not in await shown(stack)

    # The staining deleted: AF488 is no longer in the sample, so c0's spectrum finds nothing.
    staining = await models.Event.objects.aget(category="PROCEDURE")
    await run(ctx, DELETE_EVENT, {"id": str(staining.pk)})
    await oracle.holds("a deleted event")
    assert (0, "FLUOROPHORE", "AF488") not in await shown(stack)

    # Named like a kind: a kind's label, and a kind that starts to fluoresce.
    other = await _channel_dataset(ctx, "unlinked", ["Nuclear stain", "mCherry"])
    await oracle.holds("an unlinked dataset")
    dapi = await models.EntityKind.objects.aget(key="DAPI")
    await run(
        ctx, UPDATE_KIND, {"input": {"id": str(dapi.pk), "label": "Nuclear stain"}}
    )
    await oracle.holds("a kind's label")
    assert (0, "FLUOROPHORE", "DAPI") in await shown(other)
    await kind(ctx, "mCherry", "STRUCTURE", glows=("587 nm", "610 nm"))
    await oracle.holds("a new fluorophore")
    assert (1, "FLUOROPHORE", "mCherry") in await shown(other)

    # What one entity does of its own: Mouse 7 bears YFP, so its slice's channel detects it.
    yfp = await kind(ctx, "YFP", "STRUCTURE", glows=("514 nm", "527 nm"))
    mouse_kind = await kind(ctx, "Mouse", "SPECIMEN")
    mouse = (
        await run(ctx, ENTITY, {"input": {"kindKey": "Mouse", "name": "Mouse 7"}})
    )["createEntity"]["id"]
    part = {"kindKey": "Slice", "name": "Slice 9", "partOf": mouse}
    reporter_slice = (await run(ctx, ENTITY, {"input": part}))["createEntity"]["id"]
    reporter = await seed.create_array_dataset(ctx, "reporter", shapes=[[1, 8, 8]])
    r_c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=reporter, organization=org, coordinates={"c": 0}
    )
    spectrum = await core_models.OptikitState.objects.acreate(
        anchor=r_c0, state={"channel": {"excitation": 514_000, "emission": 527_000}}
    )
    mention = (
        await run(
            ctx,
            INSTANCE,
            {
                "input": {
                    "verb": "MEASURES",
                    "entity": reporter_slice,
                    "source": {"anchor": str(r_c0.pk)},
                }
            },
        )
    )["createInstanceMention"]["id"]
    await oracle.holds("a reporter mouse")
    await kind(ctx, "Mouse", "SPECIMEN", behaviours=[{"each": {"type": "BEARS"}}])
    await run(
        ctx, UPDATE_ENTITY, {"input": {"id": mouse, "attributes": {"bears": [yfp]}}}
    )
    await oracle.holds("an entity's own column")
    assert (0, "FLUOROPHORE", "YFP") in await shown(reporter)
    assert (0, "SHOWS", "Mouse") in await shown(reporter)

    # Its spectrum moved off YFP, and back.
    spectrum.state = {"channel": {"excitation": 650_000, "emission": 670_000}}
    await spectrum.asave()
    await oracle.holds("a spectrum")
    assert (0, "FLUOROPHORE", "YFP") not in await shown(reporter)
    spectrum.state = {"channel": {"excitation": 514_000, "emission": 527_000}}
    await spectrum.asave()
    await oracle.holds("the spectrum back")

    # A slice measured before anyone said what it was cut from: put under the mouse, it shows YFP.
    loose = {"kindKey": "Slice", "name": "Slice 10"}
    late_slice = (await run(ctx, ENTITY, {"input": loose}))["createEntity"]["id"]
    late = await seed.create_array_dataset(ctx, "late reporter", shapes=[[1, 8, 8]])
    l_c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=late, organization=org, coordinates={"c": 0}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=l_c0, state={"channel": {"excitation": 514_000, "emission": 527_000}}
    )
    measures = {"entity": late_slice, "source": {"anchor": str(l_c0.pk)}}
    await run(ctx, INSTANCE, {"input": {"verb": "MEASURES", **measures}})
    await oracle.holds("a slice of nothing measured")
    assert (0, "FLUOROPHORE", "YFP") not in await shown(late)
    await run(ctx, SET_PART_OF, {"input": {"entity": late_slice, "partOf": mouse}})
    await oracle.holds("the slice put under the mouse")
    assert (0, "FLUOROPHORE", "YFP") in await shown(late)

    # Who sees what: blind to the mouse's column, the reporter channel is not found for you.
    design = {
        "name": "Reporter study",
        "entities": [mouse],
        "blindAttributes": [{"kind": mouse_kind, "attributes": ["bears"]}],
        "blind": ["2"],
    }
    await run(ctx, DESIGN, {"input": design})
    asked = {"channel": {"fluorophore": yfp}}
    found = (await run(ctx, FIND, {"filters": asked}))["measuredArrayDatasets"]
    assert sorted(d["name"] for d in found) == ["late reporter", "reporter"]

    # The measurement gone, nothing labels the reporter.
    await run(ctx, DELETE_INSTANCE, {"id": mention})
    await oracle.holds("a deleted mention")
    assert (0, "FLUOROPHORE", "YFP") not in await shown(reporter)

    # A dataset deleted takes its facts with it.
    await run(
        ctx,
        "mutation D($id: ID!) { deleteArrayDataset(input: {id: $id}) }",
        {"id": str(other.pk)},
    )
    assert not await models.ChannelFact.objects.filter(dataset_id=other.pk).aexists()
    await oracle.holds("a deleted dataset")
    _ = parts


async def test_a_column_you_are_blind_to_hides_what_rests_on_it(
    authenticated_context: HttpContext, bot_context: HttpContext
) -> None:
    ctx = authenticated_context
    yfp = await kind(ctx, "YFP", "STRUCTURE", glows=("514 nm", "527 nm"))
    mouse_kind = await kind(
        ctx, "Mouse", "SPECIMEN", behaviours=[{"each": {"type": "BEARS"}}]
    )
    await kind(ctx, "Slice", category="SPECIMEN")
    made = {"kindKey": "Mouse", "name": "Mouse 7", "attributes": {"bears": [yfp]}}
    mouse = (await run(ctx, ENTITY, {"input": made}))["createEntity"]["id"]
    part = {"kindKey": "Slice", "name": "Slice 9", "partOf": mouse}
    slice_ = (await run(ctx, ENTITY, {"input": part}))["createEntity"]["id"]
    reporter = await seed.create_array_dataset(ctx, "reporter", shapes=[[1, 8, 8]])
    c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=reporter, organization=ctx.request.organization, coordinates={"c": 0}
    )
    await core_models.OptikitState.objects.acreate(
        anchor=c0, state={"channel": {"excitation": 514_000, "emission": 527_000}}
    )
    measures = {"verb": "MEASURES", "entity": slice_, "source": {"anchor": str(c0.pk)}}
    await run(ctx, INSTANCE, {"input": measures})
    design = {
        "name": "Reporter study",
        "entities": [mouse],
        "blindAttributes": [{"kind": mouse_kind, "attributes": ["bears"]}],
        "blind": ["2"],
    }
    await run(ctx, DESIGN, {"input": design})

    for asked in ({"fluorophore": yfp}, {"shows": mouse_kind}):
        filters = {"channel": asked}
        mine = (await run(ctx, FIND, {"filters": filters}))["measuredArrayDatasets"]
        theirs = (await run(bot_context, FIND, {"filters": filters}))[
            "measuredArrayDatasets"
        ]
        assert mine == [{"name": "reporter"}]
        assert theirs == [], "the reporter rests on a column the bot is blind to"


async def test_the_relabel_job_fills_what_was_never_computed_and_repairs_drift(
    authenticated_context: HttpContext,
) -> None:
    ctx = authenticated_context
    stack, _ = await _stained_stack(ctx)
    # What a build without the table leaves behind, and a fact nothing implies.
    await models.DatasetLabelling.objects.all().adelete()
    assert await shown(stack) == []
    await sync_to_async(call_command)("relabel_datasets")
    assert (0, "SHOWS", "MAP2") in await shown(stack)

    held = await models.DatasetLabelling.objects.aget(dataset=stack)
    gfap = await models.EntityKind.objects.aget(key="GFAP")
    await models.ChannelFact.objects.acreate(
        labelling=held,
        dataset=stack,
        channel=1,
        role="SHOWS",
        kind=gfap,
        evidence="NAME",
    )
    await sync_to_async(call_command)("relabel_datasets")
    assert (1, "SHOWS", "GFAP") in await shown(stack), "missing only: left alone"
    await sync_to_async(call_command)("relabel_datasets", "--all")
    assert (1, "SHOWS", "GFAP") not in await shown(stack)
    assert await sync_to_async(channel_facts.refresh)([stack.pk]) == 0


def test_two_refreshers_of_one_dataset_take_turns(
    authenticated_context: HttpContext,
) -> None:
    """Both wait on the dataset's row; the second reads what the first committed and writes nothing."""
    from asgiref.sync import async_to_sync

    from tests.test_storage_races import _race

    ctx = authenticated_context
    async_to_sync(kind)(ctx, "DAPI", "REAGENT", glows=("358 nm", "461 nm"))
    dataset = async_to_sync(_channel_dataset)(ctx, "racy", ["DAPI"])
    models.DatasetLabelling.objects.filter(dataset=dataset).delete()

    def hold() -> None:
        list(core_models.ArrayDataset.objects.select_for_update().filter(pk=dataset.pk))

    def refresh() -> object:
        return channel_facts.refresh([dataset.pk])

    results = _race(hold, refresh, refresh)
    assert sorted(results) == [0, 1], results  # pyright: ignore[reportArgumentType]
    assert _shown(dataset) == [(0, "FLUOROPHORE", "DAPI")]
    assert models.DatasetLabelling.objects.filter(dataset=dataset).count() == 1
