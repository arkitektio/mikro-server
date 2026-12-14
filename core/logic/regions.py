"""Region-bounded transformations (RFC-14): a map that holds only inside a boundary.

A boundary is an annotation (a drawn area) or one label of a mask. It is stored in the edge's
`selector` as ``{"region": {"annotation": pk}}`` or ``{"region": {"mask": pk, "label": n}}``,
so every reader of scoped edges treats it as one: a walk crosses it only when the query says
it stands inside (``within``), and a layer placed only through one reads CONDITIONAL.
"""

import math

from django.db.models import Q

from core import enums, models

#: Shapes that enclose an area; a line or a point bounds nothing.
AREA_KINDS = frozenset(
    {
        enums.AnnotationKindChoices.POLYGON.value,
        enums.AnnotationKindChoices.RECTANGLE.value,
        enums.AnnotationKindChoices.CIRCLE.value,
        enums.AnnotationKindChoices.ELLIPSE.value,
        enums.AnnotationKindChoices.CUBE.value,
        enums.AnnotationKindChoices.SPHERE.value,
        enums.AnnotationKindChoices.ELLIPSOID.value,
    }
)
_BOXES = frozenset(
    {
        enums.AnnotationKindChoices.CUBE.value,
        enums.AnnotationKindChoices.SPHERE.value,
        enums.AnnotationKindChoices.ELLIPSOID.value,
    }
)
_ROUND = frozenset(
    {
        enums.AnnotationKindChoices.CIRCLE.value,
        enums.AnnotationKindChoices.ELLIPSE.value,
    }
)

#: How far a boundary may sit from the edge's input frame, in WITHIN edges.
_MAX_HOPS = 8


def region_of(selector: dict | None) -> dict | None:
    """The region a selector bounds its edge by, or None for an index selector or none."""
    return selector.get("region") if selector else None


def pin_key(region: dict) -> str:
    """The `at` key a query stands inside this region by (see `pins`)."""
    if "annotation" in region:
        return f"@annotation:{region['annotation']}"
    return f"@mask:{region['mask']}"


def pin_value(region: dict) -> int:
    return 1 if "annotation" in region else int(region["label"])


def pins(within: list[dict] | None) -> dict[str, int]:
    """`within` regions as `at` entries: one per annotation, one label per mask."""
    return {pin_key(region): pin_value(region) for region in within or []}


def admits(region: dict, at: dict[str, int] | None) -> bool:
    return bool(at) and at.get(pin_key(region)) == pin_value(region)


def _system_of(region: dict) -> models.CoordinateSystem:
    if "annotation" in region:
        annotation = models.Annotation.objects.select_related(
            "collection__coordinate_system"
        ).get(pk=region["annotation"])
        if annotation.kind not in AREA_KINDS:
            raise ValueError(
                f"Annotation {annotation.pk} is a {annotation.kind}, which encloses no area: a boundary is a polygon, rectangle, circle, ellipse, cube, sphere or ellipsoid"
            )
        return annotation.collection.coordinate_system
    label = region.get("label")
    if not isinstance(label, int) or isinstance(label, bool) or label < 1:
        raise ValueError(
            f"A mask boundary names one label, a positive whole number (0 is background), not {label!r}"
        )
    mask = models.ArrayDataset.objects.select_related("coordinate_system").get(
        pk=region["mask"]
    )
    return mask.coordinate_system


def _within_reaches(start: int, target: int) -> bool:
    """Whether WITHIN edges join two systems: the boundary is drawn on this specimen's data."""
    seen, frontier = {start}, {start}
    for _ in range(_MAX_HOPS):
        if target in seen:
            return True
        edges = models.Transformation.objects.filter(
            Q(input_id__in=frontier) | Q(output_id__in=frontier),
            frame_relation=enums.FrameRelationChoices.WITHIN.value,
        ).values_list("input_id", "output_id")
        frontier = {node for pair in edges for node in pair} - seen
        if not frontier:
            break
        seen |= frontier
    return target in seen


def _bounded_rivals(
    input_system: models.CoordinateSystem, output_system: models.CoordinateSystem
) -> list[dict]:
    return [
        selector["region"]
        for selector in models.Transformation.objects.filter(
            input=input_system, output=output_system, selector__has_key="region"
        ).values_list("selector", flat=True)
    ]


def assert_unbounded(
    input_system: models.CoordinateSystem, output_system: models.CoordinateSystem
) -> None:
    """Rule 1, from the unbounded side: no edge holding everywhere beside bounded ones."""
    if models.Transformation.objects.filter(
        input=input_system, output=output_system, selector__has_key="region"
    ).exists():
        raise ValueError(
            f"'{input_system.name}' already reaches '{output_system.name}' by region-bounded transformations; one that holds everywhere would contradict them"
        )


def assert_region(
    region: dict,
    input_system: models.CoordinateSystem,
    output_system: models.CoordinateSystem,
) -> None:
    """Rules 1-3 for a new bounded edge: alone in its kind, inside the input frame, no overlap."""
    if set(region) not in ({"annotation"}, {"mask", "label"}):
        raise ValueError(
            "A region is {'annotation': <id>} or {'mask': <id>, 'label': <n>} and takes no other keys"
        )
    if models.Transformation.objects.filter(
        input=input_system, output=output_system, selector__isnull=True
    ).exists():
        raise ValueError(
            f"'{input_system.name}' already reaches '{output_system.name}' by a transformation that holds everywhere; delete it before bounding maps by region"
        )

    system = _system_of(region)
    if system.pk != input_system.pk and not _within_reaches(system.pk, input_system.pk):
        raise ValueError(
            f"The boundary is drawn in '{system.name}', which no WITHIN edges join to '{input_system.name}': a boundary must lie in the frame it bounds"
        )

    rivals = _bounded_rivals(input_system, output_system)
    if not rivals:
        return
    kinds = {"annotation" if "annotation" in r else f"mask:{r['mask']}" for r in rivals}
    own = "annotation" if "annotation" in region else f"mask:{region['mask']}"
    if kinds != {own}:
        raise ValueError(
            f"Bounded transformations from '{input_system.name}' into '{output_system.name}' take their boundaries from one source (one mask, or annotations): this one mixes them"
        )
    if "mask" in region:
        if any(r["label"] == region["label"] for r in rivals):
            raise ValueError(
                f"Label {region['label']} of that mask already bounds a transformation into '{output_system.name}'"
            )
        return
    _assert_disjoint(
        region["annotation"], [r["annotation"] for r in rivals], output_system
    )


def _assert_disjoint(
    pk: int, others: list[int], output_system: models.CoordinateSystem
) -> None:
    shapes = {
        a.pk: a
        for a in models.Annotation.objects.filter(pk__in=[pk, *others]).only(
            "pk", "kind", "vectors", "collection_id"
        )
    }
    new = shapes[pk]
    for other in (shapes[o] for o in others if o in shapes):
        if other.pk == pk:
            raise ValueError(
                f"Annotation {pk} already bounds a transformation into '{output_system.name}'"
            )
        if other.collection_id != new.collection_id:
            raise ValueError(
                f"Bounded transformations into '{output_system.name}' take their boundaries from one annotation collection"
            )
        if _overlap(new, other):
            raise ValueError(
                f"Annotation {pk} overlaps annotation {other.pk}, which already bounds a transformation into '{output_system.name}': a point would have two maps"
            )


def _box(vectors: list) -> tuple[list[float], list[float]]:
    return (
        [min(v[i] for v in vectors) for i in range(len(vectors[0]))],
        [max(v[i] for v in vectors) for i in range(len(vectors[0]))],
    )


def _outline(annotation: models.Annotation) -> list[tuple[float, float]]:
    """The shape's outline on its last two components (y, x)."""
    vectors = [v[-2:] for v in annotation.vectors]
    if annotation.kind == enums.AnnotationKindChoices.RECTANGLE.value:
        (y0, x0), (y1, x1) = _box(vectors)
        return [(y0, x0), (y0, x1), (y1, x1), (y1, x0)]
    if annotation.kind in _ROUND:
        (y0, x0), (y1, x1) = _box(vectors)
        cy, cx, ry, rx = (y0 + y1) / 2, (x0 + x1) / 2, (y1 - y0) / 2, (x1 - x0) / 2
        return [
            (cy + ry * math.sin(t), cx + rx * math.cos(t))
            for t in (2 * math.pi * i / 48 for i in range(48))
        ]
    return [(float(v[0]), float(v[1])) for v in vectors]


def _overlap(a: models.Annotation, b: models.Annotation) -> bool:
    if not a.vectors or not b.vectors:
        return False
    if a.kind in _BOXES or b.kind in _BOXES:
        (amin, amax), (bmin, bmax) = _box(a.vectors), _box(b.vectors)
        return all(
            lo1 < hi2 and lo2 < hi1
            for lo1, hi1, lo2, hi2 in zip(amin, amax, bmin, bmax, strict=False)
        )
    p, q = _outline(a), _outline(b)
    (pmin, pmax), (qmin, qmax) = _box(p), _box(q)
    if any(pmax[i] <= qmin[i] or qmax[i] <= pmin[i] for i in range(2)):
        return False
    return (
        any(_crosses(s, t) for s in _sides(p) for t in _sides(q))
        or _inside(_centroid(p), q)
        or _inside(_centroid(q), p)
    )


def _centroid(ring: list[tuple[float, float]]) -> tuple[float, float]:
    return (sum(y for y, _ in ring) / len(ring), sum(x for _, x in ring) / len(ring))


def _sides(
    ring: list[tuple[float, float]],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    return list(zip(ring, ring[1:] + ring[:1], strict=True))


def _turn(
    a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]
) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _crosses(s: tuple, t: tuple) -> bool:
    """Proper crossing only: sections that merely touch along a cut do not overlap."""
    d1, d2 = _turn(t[0], t[1], s[0]), _turn(t[0], t[1], s[1])
    d3, d4 = _turn(s[0], s[1], t[0]), _turn(s[0], s[1], t[1])
    return d1 * d2 < 0 and d3 * d4 < 0


def _inside(point: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    y, x = point
    inside = False
    for (y0, x0), (y1, x1) in _sides(ring):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            inside = not inside
    return inside
