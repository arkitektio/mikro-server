"""A shape's ``index``: its id within its collection, which is what a key reads.

Positive, unique per collection, and never handed out twice by the server: the collection
keeps a high-water mark, so deleting the newest shape does not free its index for the next.
A caller may ask for one (an ROI's number in the tool it came from); asking for a freed one
is allowed, since only the caller can know nothing still refers to it.
"""

from collections.abc import Sequence

from core import models


def allocate(
    collection: "models.AnnotationCollection", requested: Sequence[int | None]
) -> list[int]:
    """The index of each new shape, in order: the requested one, or the next above the mark.

    Call inside the transaction that inserts the shapes: the collection row is locked until
    it ends, so two concurrent draws cannot take the same index.
    """
    locked = models.AnnotationCollection.objects.select_for_update().get(
        pk=collection.pk
    )
    explicit = [index for index in requested if index is not None]
    if any(index <= 0 for index in explicit):
        raise ValueError("A shape's index is positive: 0 is a label map's background")
    if len(set(explicit)) != len(explicit):
        raise ValueError("Two shapes in one draw ask for the same index")
    taken = sorted(
        models.Annotation.objects.filter(
            collection=locked, index__in=explicit
        ).values_list("index", flat=True)
    )
    if taken:
        raise ValueError(
            f"Index {', '.join(map(str, taken))} is already a shape's in '{locked.name}'"
        )

    mark = max([locked.index_high_water, *explicit])
    indices = []
    for index in requested:
        if index is None:
            mark += 1
            index = mark
        indices.append(index)

    # A plain UPDATE: no history row and no signal per draw.
    models.AnnotationCollection.objects.filter(pk=locked.pk).update(
        index_high_water=mark
    )
    return indices
