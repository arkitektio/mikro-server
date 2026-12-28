__all__ = [
    "lineage",
    "derived_lineage",
    "descendants",
    "measured",
    "roots",
    "root_nodes",
    "created_with_apps",
    "lineage_step_options",
    "derived_pairs",
    "derivation_keys",
]

from typing import TYPE_CHECKING, cast

import strawberry
import strawberry_django
from kante.types import Info
from strawberry_django.pagination import OffsetPaginationInput

from core import enums, models, scalars
from core.filters import ArrayDatasetFilter, axes_filtered, recorded_ids
from core.logic import derivation_key
from core.logic import lineage as lineage_logic
from core.logic import measured as measured_logic
from core.logic.organization import organization_row
from core.scoping import for_org, get_for_org

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from core.types.array_dataset import ArrayDataset, ArrayLens

from core.types.lineage import (
    CreatingAction,
    CreatingApp,
    DerivationKeyUse,
    DerivedPair,
    DescendantNode,
    Descendants,
    Lineage,
    LineageAction,
    LineageApp,
    LineageAxis,
    LineageEdge,
    LineageEdgeKind,
    LineageJudgedRole,
    LineageLens,
    LineageNode,
    LineageNodeKind,
    LineageRootInput,
    LineageSlice,
    LineageStepInput,
    LineageStepOptions,
    MeasuredNode,
    RootFilter,
    RootNode,
)


def lineage(
    info: Info,
    start: LineageRootInput,
    up: int = 1,
    down: int = 3,
    limit: int = 300,
    fanout: int = 50,
    judged_shapes: bool = False,
) -> Lineage:
    """The directed lineage around one container or file; see :func:`core.logic.lineage.lineage`.

    The argument is `start`, not `root`: strawberry reserves a resolver parameter named `root`
    for the parent value and silently drops it from the schema.
    """
    kind = LineageNodeKind(start.kind).value
    instance = get_for_org(lineage_logic.model_of(kind), info, id=start.id)

    result = lineage_logic.lineage(
        (kind, instance.pk),
        organization=organization_row(info.context.request.organization),
        up=up,
        down=down,
        limit=limit,
        fanout=fanout,
        judged=judged_shapes,
    )
    return _lineage_answer(f"{kind}:{instance.pk}", result)


def derived_lineage(
    info: Info,
    start: LineageRootInput,
    steps: list[LineageStepInput] | None = None,
    depth: int = 8,
    limit: int = 300,
    fanout: int = 50,
    judged_shapes: bool = False,
) -> Lineage:
    """What was made from one container or file along a path; see :func:`core.logic.lineage.derived`."""
    kind = LineageNodeKind(start.kind).value
    instance = get_for_org(lineage_logic.model_of(kind), info, id=start.id)
    result = lineage_logic.derived(
        (kind, instance.pk),
        list(_path(steps)),
        organization=organization_row(info.context.request.organization),
        depth=depth,
        limit=limit,
        fanout=fanout,
        judged=judged_shapes,
    )
    return _lineage_answer(f"{kind}:{instance.pk}", result)


def _path(
    steps: list[LineageStepInput] | None,
) -> tuple[lineage_logic.PathStep, ...]:
    """A path's steps as the walk takes them."""
    return tuple(
        lineage_logic.PathStep(
            app=step.app or None,
            action=step.action or None,
            kinds=tuple(LineageNodeKind(kind).value for kind in step.kinds)
            if step.kinds
            else None,
            direct=step.direct,
            key=step.key or None,
            origin=step.origin.value if step.origin else None,
        )
        for step in steps or []
    )


def _lineage_answer(root: str, result: lineage_logic.Lineage) -> Lineage:
    """A walk's graph as the API draws it."""
    return Lineage(
        root=strawberry.ID(root),
        nodes=[
            LineageNode(
                key=node.key,
                kind=LineageNodeKind(node.kind),
                id=str(node.pk),
                name=node.name,
                derivation_key=node.derivation_key,
                default_scene_id=node.default_scene_id,
                depth=node.depth,
                created_at=node.created_at,
                task_id=node.task_id,
                has_more_up=node.has_more_up,
                has_more_down=node.has_more_down,
                lenses=[
                    LineageLens(
                        id=str(lens.pk),
                        label=lens.label,
                        whole=lens.whole,
                        shape=lens.shape,
                        slices=[
                            LineageSlice(
                                axis=entry["axis"],
                                start=entry["start"],
                                stop=entry["stop"],
                                step=entry.get("step") or 1,
                            )
                            for entry in lens.slices
                        ],
                    )
                    for lens in node.lenses
                ],
                lens_count=node.lens_count,
                axes=[
                    LineageAxis(
                        name=axis.name,
                        type=enums.AxisType(axis.type),
                        size=axis.size,
                        chunk=axis.chunk,
                    )
                    for axis in node.axes
                ],
                dtype=node.dtype,
                levels=node.levels,
                app=LineageApp(
                    identifier=node.app,
                    version=node.app_version,
                    client_id=strawberry.ID(node.client_id),
                )
                if node.client_id
                else None,
                creator=strawberry.ID(node.creator)
                if node.creator is not None
                else None,
                steps=node.steps,
                origin=enums.Origin(node.origin) if node.origin else None,
                rests_on_judged=node.rests_on_judged,
            )
            for node in result.nodes
        ],
        edges=[
            LineageEdge(
                key=edge.key,
                kind=LineageEdgeKind(edge.kind),
                source=f"{edge.parent[0]}:{edge.parent[1]}",
                target=f"{edge.child[0]}:{edge.child[1]}",
                task_id=edge.task_id,
                transformation_kind=enums.TransformKind(edge.transformation_kind)
                if edge.transformation_kind
                else None,
                value_relation=enums.ValueRelation(edge.value_relation)
                if edge.value_relation
                else None,
                annotation_id=edge.annotation_id,
                label=edge.label,
                annotation_relation=enums.AnnotationRelation(edge.annotation_relation)
                if edge.annotation_relation
                else None,
                origin=enums.Origin(edge.origin) if edge.origin else None,
                role=edge.role,
                shape_count=edge.shape_count,
                judged_roles=[
                    LineageJudgedRole(role=role, app=app, shape_count=count)
                    for role, app, count in edge.judged_roles
                ],
                primary=edge.primary,
                source_lens=str(edge.source_lens) if edge.source_lens else None,
                action=LineageAction(
                    id=strawberry.ID(edge.action_id)
                    if edge.action_id is not None
                    else None,
                    hash=edge.action_hash,
                    name=edge.action_name,
                )
                if edge.action_hash
                else None,
            )
            for edge in result.edges
        ],
        truncated=result.truncated,
    )


def descendants(
    info: Info,
    starts: list[LineageRootInput],
    down: int = 3,
    limit: int = 500,
    fanout: int = 20,
) -> list[Descendants]:
    """What was made from each of many roots; see :func:`core.logic.lineage.descendants`."""
    roots = [(LineageNodeKind(start.kind).value, start.id) for start in starts]
    result = lineage_logic.descendants(
        roots,
        organization=organization_row(info.context.request.organization),
        down=down,
        limit=limit,
        fanout=fanout,
    )
    return [
        Descendants(
            root=f"{entry.root[0]}:{entry.root[1]}",
            nodes=[
                DescendantNode(
                    key=node.key,
                    kind=LineageNodeKind(node.kind),
                    id=str(node.pk),
                    name=node.name,
                    depth=node.depth,
                    parent="{}:{}".format(
                        *entry.parents.get((node.kind, node.pk), entry.root)
                    ),
                )
                for node in entry.nodes
            ],
            more=entry.more,
        )
        for entry in result
    ]


def measured(
    info: Info,
    starts: list[LineageRootInput],
    via_derived: bool = True,
    down: int = 4,
) -> list[MeasuredNode]:
    """What was measured from each start; see :func:`core.logic.measured.measured_from`."""
    return [
        MeasuredNode.of(entry)
        for entry in measured_logic.measured_from(
            [(LineageNodeKind(start.kind).value, int(start.id)) for start in starts],
            organization=info.context.request.organization,
            via_derived=via_derived,
            down=down,
        )
    ]


def roots(
    info: Info,
    kinds: list[LineageNodeKind] | None = None,
    pagination: OffsetPaginationInput | None = None,
    filters: RootFilter | None = None,
) -> list[RootNode]:
    """The newest parentless data; see :func:`core.logic.lineage.roots`."""
    return root_nodes(info, kinds, pagination, filters)


def root_nodes(
    info: Info,
    kinds: list[LineageNodeKind] | None,
    pagination: OffsetPaginationInput | None,
    filters: RootFilter | None,
    datasets: "QuerySet[models.ArrayDataset] | None" = None,
) -> list[RootNode]:
    """:func:`roots`, kept to ``datasets`` when given: the array datasets another app decided
    on, as a lazy queryset (a file by one of its series), see ``RootFilter.datasets``."""
    offset = (
        pagination.offset if pagination and isinstance(pagination.offset, int) else 0
    )
    limit = (
        pagination.limit
        if pagination and isinstance(pagination.limit, int) and pagination.limit > 0
        else 20
    )
    if filters and filters.axes:
        shaped, matched = axes_filtered(models.ArrayDataset.objects.all(), filters.axes)
        shaped = shaped.filter(matched)
        datasets = (
            shaped if datasets is None else shaped.filter(pk__in=datasets.values("pk"))
        )
    tables = None
    if filters and filters.read:
        # A table has a recording too, but answers nothing else that is asked of the datasets.
        if datasets is None:
            tables = models.TableDataset.objects.filter(
                pk__in=recorded_ids(filters.read, "table")
            )
        recorded = models.ArrayDataset.objects.filter(
            pk__in=recorded_ids(filters.read, "dataset")
        )
        datasets = (
            recorded
            if datasets is None
            else recorded.filter(pk__in=datasets.values("pk"))
        )
    result = lineage_logic.roots(
        organization=organization_row(info.context.request.organization),
        kinds=[LineageNodeKind(kind).value for kind in kinds] if kinds else None,
        offset=offset,
        limit=limit,
        filters=lineage_logic.RootFilter(
            owner=filters.owner,
            collaboration=str(filters.collaboration)
            if filters.collaboration is not None
            else None,
            created_after=filters.created_after,
            created_before=filters.created_before,
            acquired_after=filters.acquired_after,
            acquired_before=filters.acquired_before,
            spec=tuple(spec.value for spec in filters.spec) if filters.spec else None,
            search=filters.search.strip() or None if filters.search else None,
            app=filters.app or None,
            datasets=datasets,
            tables=tables,
            derived=_path(filters.derived) or None,
        )
        if filters
        else lineage_logic.RootFilter(datasets=datasets),
    )
    return [
        RootNode(
            key=node.key,
            kind=LineageNodeKind(node.kind),
            id=str(node.pk),
            name=node.name,
            created_at=node.created_at,
        )
        for node in result
    ]


def created_with_apps(
    info: Info, kind: LineageNodeKind | None = None
) -> list[CreatingApp]:
    """The apps the organization's data was made with; see :func:`core.logic.lineage.created_with_apps`."""
    return [
        CreatingApp(identifier=identifier, count=count)
        for identifier, count in lineage_logic.created_with_apps(
            organization_row(info.context.request.organization),
            LineageNodeKind(kind).value if kind else None,
        )
    ]


def lineage_step_options(info: Info) -> LineageStepOptions:
    """What a path step can ask here; see :func:`core.logic.lineage.path_step_options`."""
    apps, actions = lineage_logic.path_step_options(
        organization_row(info.context.request.organization)
    )
    return LineageStepOptions(
        apps=[
            CreatingApp(identifier=identifier, count=count)
            for identifier, count in apps
        ],
        actions=[
            CreatingAction(hash=action, name=name, count=count)
            for action, name, count in actions
        ],
    )


def derived_pairs(
    info: Info,
    sources: ArrayDatasetFilter,
    steps: list[ArrayDatasetFilter],
    pick: enums.DerivedPick = enums.DerivedPick.ALL,
) -> list[DerivedPair]:
    """Pairs of a source and what was made from it, one direct hop per step; see :func:`core.logic.lineage.derived_pairs`."""

    def admitted(given: ArrayDatasetFilter) -> list[int]:
        rows = strawberry_django.filters.apply(
            given, for_org(models.ArrayDataset, info), info
        )
        return list(rows.values_list("pk", flat=True).distinct())

    if not steps:
        raise ValueError("`derivedPairs` needs at least one step")
    walked = lineage_logic.derived_pairs(
        admitted(sources),
        [admitted(step) for step in steps],
        organization=organization_row(info.context.request.organization),
    )
    # One pair per (source, derived), with every first edge a way down took.
    first: dict[tuple[int, int], set[int]] = {}
    for source, derived, via in walked:
        first.setdefault((source, derived), set()).update(
            [via] if via is not None else []
        )

    datasets = models.ArrayDataset.objects.in_bulk(
        {pk for pair in first for pk in pair}
    )
    by_source: dict[int, list[int]] = {}
    for source, derived in first:
        by_source.setdefault(source, []).append(derived)
    if pick == enums.DerivedPick.ONLY:
        several = sorted(pk for pk, found in by_source.items() if len(found) > 1)
        if several:
            raise ValueError(
                f"`pick: ONLY`, but sources {several} have several matches: narrow the last step"
            )
    elif pick != enums.DerivedPick.ALL:
        for source, found in by_source.items():
            found.sort(key=lambda pk: (datasets[pk].created_at, pk))
            by_source[source] = [
                found[-1] if pick == enums.DerivedPick.LATEST else found[0]
            ]

    kept = [(s, d) for s, found in sorted(by_source.items()) for d in sorted(found)]
    lenses = _source_lenses({pair: first[pair] for pair in kept})
    return [
        # The rows themselves: strawberry resolves each field's type off them.
        DerivedPair(
            source=cast("ArrayDataset", datasets[source]),
            derived=cast("ArrayDataset", datasets[derived]),
            source_lens=cast("ArrayLens | None", lenses.get((source, derived))),
        )
        for source, derived in kept
    ]


def _source_lenses(
    edges: dict[tuple[int, int], set[int]],
) -> dict[tuple[int, int], models.ArrayLens]:
    """The lens of each source a pair's first edges land in, a cut one (a channel, a crop) over the whole.

    The whole lens loses because an edge naming shapes (`labelledBy`) may land in the grid too.
    """
    outputs = dict(
        models.Transformation.objects.filter(
            pk__in={via for vias in edges.values() for via in vias}
        ).values_list("pk", "output_id")
    )
    lenses = models.ArrayLens.objects.filter(
        coordinate_system_id__in=set(outputs.values()),
        dataset_id__in={source for source, _ in edges},
    ).order_by("pk")
    by_space: dict[tuple[int, int], models.ArrayLens] = {}
    for lens in lenses:
        by_space.setdefault((lens.dataset_id, lens.coordinate_system_id), lens)
    found = {}
    for (source, derived), vias in edges.items():
        landed = [
            lens
            for via in sorted(vias)
            if (lens := by_space.get((source, outputs.get(via, -1)))) is not None
        ]
        if landed:
            found[(source, derived)] = min(
                landed, key=lambda lens: (not lens.slices, lens.pk)
            )
    return found


def derivation_keys(
    info: Info, app: str | None = None, release: str | None = None
) -> list[DerivationKeyUse]:
    """The keys apps created derived data with; see :func:`core.logic.derivation_key.vocabulary`."""
    return [
        DerivationKeyUse(
            app=use.app,
            release=use.release,
            key=scalars.DerivationKey(use.key),
            kinds=list(use.kinds),
            actions=list(use.actions),
            count=use.count,
        )
        for use in derivation_key.vocabulary(info, app=app, release=release)
    ]
