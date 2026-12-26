"""What an anchor said of how it was recorded goes to where that is said now.

Headers of files (``omeMetadata``, ``acquisitionMetadata``) go to the files, where there is one
to go to; the times a dataset was acquired at go to its recording. The states of microscopes and
scanners are not translated: a dataset with one that names an instrument needs a recording first
(``stateRecording``, in the release before this one).
"""

from django.db import migrations

_STATES = ("OptikitState", "RigState", "MrState", "CtState", "EmState")


def refuse_unsaid(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """Stop when dropping a state would drop the only word on what recorded a dataset."""
    unsaid: set[int] = set()
    for name in _STATES:
        states = (
            apps.get_model("core", name)
            .objects.filter(
                anchor__dataset__isnull=False,
                anchor__dataset__recording__instrument__isnull=True,
            )
            .values_list("anchor__dataset_id", "state__instrument")
        )
        unsaid.update(pk for pk, instrument in states if instrument)
    if unsaid:
        named = ", ".join(str(pk) for pk in sorted(unsaid)[:20])
        raise RuntimeError(
            f"{len(unsaid)} array datasets say what recorded them only at an anchor: {named}"
            f"{', ...' if len(unsaid) > 20 else ''}. Go back to the release before this one and state "
            "their recording with `stateRecording`, or delete those anchors' states."
        )


def drop_state_instruments(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """Delete the instruments only a state named: the recordings have their own. One somebody named or put in a setup stays."""
    refs: dict[int, set[str]] = {}
    for name in _STATES:
        states = apps.get_model("core", name).objects.values_list(
            "anchor__organization_id", "state__instrument"
        )
        for organization, instrument in states:
            if instrument:
                refs.setdefault(organization, set()).add(instrument)
    unused = apps.get_model("core", "Instrument").objects.filter(
        recordings__isnull=True, setup__isnull=True, name__isnull=True
    )
    for organization, named in refs.items():
        unused.filter(organization_id=organization, ref__in=named).delete()


def _documents(apps):  # noqa: ANN001, ANN202 -- historical models
    """Every header at an anchor, with its format; the source's own over the OME one."""
    for row in apps.get_model("core", "AcquisitionMetadata").objects.select_related(
        "anchor__dataset"
    ):
        yield row.anchor, row.format, row.metadata
    for row in apps.get_model("core", "OmeMetadata").objects.select_related(
        "anchor__dataset"
    ):
        # `format` is what several converters wrote into the document itself.
        said = row.metadata.get("format") if isinstance(row.metadata, dict) else None
        yield row.anchor, said if isinstance(said, str) else "ome", row.metadata


def headers_to_files(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """One header per part of a file: the newest dataset's. One a file has already stays."""
    FileMetadata = apps.get_model("core", "FileMetadata")
    FileLink = apps.get_model("core", "FileLink")
    found = {}
    homeless = []
    for anchor, format, metadata in _documents(apps):
        dataset = anchor.dataset
        if not metadata:
            continue
        # Two sources, and the header does not say which of them it is of.
        links = (
            []
            if dataset is None
            else list(
                FileLink.objects.filter(dataset_id=dataset.pk, direction="SOURCE")[:2]
            )
        )
        if len(links) != 1:
            homeless.append(anchor.pk)
            continue
        key = (links[0].file_id, links[0].series_identifier)
        if key in found and found[key].read_at >= dataset.created_at:
            continue
        found[key] = FileMetadata(
            file_id=key[0],
            series_identifier=key[1],
            format=format,
            metadata=metadata,
            read_at=dataset.created_at,
            organization_id=dataset.organization_id,
            creator_id=dataset.creator_id,
            creator_client_id=dataset.creator_client_id,
            created_through_id=dataset.created_through_id,
            created_through_by_id=dataset.created_through_by_id,
        )
    FileMetadata.objects.bulk_create(found.values(), ignore_conflicts=True)
    if homeless:
        print(
            f"\n    Dropped the headers of {len(homeless)} anchors with no one source file: {homeless}"
        )


def times_to_recordings(apps, schema_editor) -> None:  # noqa: ANN001 -- the migration signature
    """The span its anchors gave a dataset, where its recording says no time. A computed dataset has no recording."""
    Recording = apps.get_model("core", "Recording")
    ArrayDataset = apps.get_model("core", "ArrayDataset")
    spans = {}
    for pk, start, end in (
        apps.get_model("core", "AcquisitionWindow")
        .objects.filter(anchor__dataset__key="root")
        .values_list("anchor__dataset_id", "start", "end")
    ):
        first, last = spans.get(pk, (start, end))
        spans[pk] = (min(first, start), max(last, end))
    for pk, (start, end) in spans.items():
        recording, _ = Recording.objects.get_or_create(dataset_id=pk)
        if recording.started_at is None:
            recording.started_at, recording.ended_at = start, end
            recording.save(update_fields=["started_at", "ended_at"])
            ArrayDataset.objects.filter(pk=pk).update(
                acquisition_start=start, acquisition_end=end
            )


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0070_quantity_distance"),
        # Its earlier migrations read the models that go.
        ("entity", "0070_kind_encodes"),
    ]

    operations = [
        migrations.RunPython(refuse_unsaid, migrations.RunPython.noop),
        migrations.RunPython(drop_state_instruments, migrations.RunPython.noop),
        migrations.RunPython(headers_to_files, migrations.RunPython.noop),
        migrations.RunPython(times_to_recordings, migrations.RunPython.noop),
    ]
