"""Stored inferred labels stay what labelling computes, whichever input changes.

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
from entity import inferred_labels, labelling, models
from tests import seed
from tests.test_channel_labelling import (
    CLASS,
    ENTITY,
    INSTANCE,
    _stained_stack,
    kind,
    lit,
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
        want, have = (
            inferred_labels.labels_of(computed),
            inferred_labels.stored(dataset.pk),
        )
        held = models.DatasetLabelling.objects.filter(dataset=dataset).first()
        kinds_ok = held is None or sorted(held.kinds) == sorted(computed.kinds)
        if want != have or not kinds_ok:
            found[dataset.name] = (have, want)
    return found


def _shown(dataset: core_models.ArrayDataset) -> list[tuple[int | None, str, str]]:
    """The stored facts, readably: (channel, role, kind key)."""
    return sorted(
        (f.anchor.coordinates.get("c"), f.role, f.kind.key)
        for f in models.InferredLabel.objects.filter(
            labelling__dataset=dataset
        ).select_related("kind", "anchor")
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


async def _detects(
    ctx: HttpContext, dataset: core_models.ArrayDataset, key: str
) -> None:
    """Somebody says the first channel detects this."""
    anchor = await core_models.CoordinateAnchor.objects.aget(
        dataset=dataset, coordinates={"c": 0}
    )
    dye = await models.EntityKind.objects.aget(key=key)
    source = {"anchor": str(anchor.pk)}
    said = {"verb": "DETECTS", "kind": str(dye.pk), "source": source}
    await run(ctx, CLASS, {"input": said})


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
    await lit(ctx, measured, (488, 500, 550))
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

    # So does a recording that says when it was.
    taken = datetime.datetime(2026, 10, 1, tzinfo=datetime.UTC)
    recording = await core_models.Recording.objects.aget(dataset=stack)
    recording.started_at = recording.ended_at = taken
    await recording.asave()
    await oracle.holds("a recording")
    assert (0, "SHOWS", "MAP2") not in await shown(stack)
    recording.started_at = recording.ended_at = None
    await recording.asave()
    await oracle.holds("nobody says when any more")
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

    # The staining deleted: nothing put AF488 on the sample any more, though c0 has its light.
    staining = await models.Event.objects.aget(category="PROCEDURE")
    await run(ctx, DELETE_EVENT, {"id": str(staining.pk)})
    await oracle.holds("a deleted event")
    assert not {f for f in await shown(stack) if f[:2] == (0, "SHOWS")}

    # A name says nothing; a person does.
    other = await _channel_dataset(ctx, "unlinked", ["DAPI"])
    await oracle.holds("an unlinked dataset")
    assert await shown(other) == []
    await _detects(ctx, other, "DAPI")
    await oracle.holds("a person's word")
    assert (0, "FLUOROPHORE", "DAPI") in await shown(other)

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
    await lit(ctx, reporter, (514, 520, 560), sold="argon-514")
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

    # Its laser turns out to be another one, and back; and YFP's spectrum is measured.
    laser = await core_models.Part.objects.aget(key="argon-514")
    sold_as = laser.nominal
    laser.nominal = {"wavelength": "640 nm"}
    await laser.asave()
    await oracle.holds("what a laser is sold as")
    assert (0, "FLUOROPHORE", "YFP") not in await shown(reporter)
    laser.nominal = sold_as
    await laser.asave()
    await oracle.holds("the laser back")
    far = [{"wavelength": f"{nm} nm", "value": 1} for nm in (700, 800)]
    glow = {"excitation": "514 nm", "emission": "527 nm"}
    for curve, sees in ((far, False), ([], True)):
        said = {
            "id": yfp,
            "behaviours": [{"fluoresces": {**glow, "emissionCurve": curve}}],
        }
        await run(ctx, UPDATE_KIND, {"input": said})
        await oracle.holds("a measured spectrum")
        assert ((0, "FLUOROPHORE", "YFP") in await shown(reporter)) is sees

    # A slice measured before anyone said what it was cut from: put under the mouse, it shows the mouse.
    loose = {"kindKey": "Slice", "name": "Slice 10"}
    late_slice = (await run(ctx, ENTITY, {"input": loose}))["createEntity"]["id"]
    late = await seed.create_array_dataset(ctx, "late reporter", shapes=[[1, 8, 8]])
    l_c0 = await core_models.CoordinateAnchor.objects.acreate(
        dataset=late, organization=org, coordinates={"c": 0}
    )
    await lit(ctx, late, (514, 520, 560))
    measures = {"entity": late_slice, "source": {"anchor": str(l_c0.pk)}}
    await run(ctx, INSTANCE, {"input": {"verb": "MEASURES", **measures}})
    await oracle.holds("a slice of nothing measured")
    assert (0, "SHOWS", "Mouse") not in await shown(late)
    await run(ctx, SET_PART_OF, {"input": {"entity": late_slice, "partOf": mouse}})
    await oracle.holds("the slice put under the mouse")
    assert (0, "SHOWS", "Mouse") in await shown(late)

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
    assert (0, "SHOWS", "Mouse") not in await shown(reporter)

    # A dataset deleted takes its facts with it.
    await run(
        ctx,
        "mutation D($id: ID!) { deleteArrayDataset(input: {id: $id}) }",
        {"id": str(other.pk)},
    )
    assert not await models.InferredLabel.objects.filter(
        labelling__dataset_id=other.pk
    ).aexists()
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
    await lit(ctx, reporter, (514, 520, 560))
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
    c1 = await core_models.CoordinateAnchor.objects.aget(
        dataset=stack, coordinates={"c": 1}
    )
    await models.InferredLabel.objects.acreate(
        labelling=held,
        anchor=c1,
        role="SHOWS",
        kind=gfap,
        evidence="NAME",
    )
    await sync_to_async(call_command)("relabel_datasets")
    assert (1, "SHOWS", "GFAP") in await shown(stack), "missing only: left alone"
    await sync_to_async(call_command)("relabel_datasets", "--all")
    assert (1, "SHOWS", "GFAP") not in await shown(stack)
    assert await sync_to_async(inferred_labels.refresh)([stack.pk]) == 0


async def test_a_channel_nobody_described_gets_its_anchor_with_its_label(
    authenticated_context: HttpContext,
) -> None:
    """Also when its anchor is deleted: one is made again, once, for what its light still says."""
    stack, _ = await _stained_stack(authenticated_context)
    c0 = core_models.CoordinateAnchor.objects.filter(
        dataset=stack, coordinates={"c": 0}
    )
    old = await c0.aget()
    await old.adelete()
    assert (await c0.aget()).pk != old.pk
    assert (0, "SHOWS", "MAP2") in await shown(stack)
    await Oracle(authenticated_context).holds("a deleted anchor")


def test_two_refreshers_of_one_dataset_take_turns(
    authenticated_context: HttpContext,
) -> None:
    """Both wait on the dataset's row; the second reads what the first committed and writes nothing."""
    from asgiref.sync import async_to_sync

    from tests.test_storage_races import _race

    ctx = authenticated_context
    async_to_sync(kind)(ctx, "DAPI", "REAGENT", glows=("358 nm", "461 nm"))
    dataset = async_to_sync(_channel_dataset)(ctx, "racy", ["one"])
    async_to_sync(_detects)(ctx, dataset, "DAPI")
    models.DatasetLabelling.objects.filter(dataset=dataset).delete()

    def hold() -> None:
        list(core_models.ArrayDataset.objects.select_for_update().filter(pk=dataset.pk))

    def refresh() -> object:
        return inferred_labels.refresh([dataset.pk])

    results = _race(hold, refresh, refresh)
    assert sorted(results) == [0, 1], results  # pyright: ignore[reportArgumentType]
    assert _shown(dataset) == [(0, "FLUOROPHORE", "DAPI")]
    assert models.DatasetLabelling.objects.filter(dataset=dataset).count() == 1
