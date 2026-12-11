from collections.abc import Callable
from typing import TypeVar

from django.db.models import Model, QuerySet
from graphql import OperationType
from kante.types import Info

M = TypeVar("M", bound=Model)
T = TypeVar("T")


# Factor out pagination logic into a separate function
def paginate_querysets(
    *querysets: QuerySet[M],
    offset: int = 0,
    limit: int = 100,
) -> list[M]:
    items: list[M] = []
    remaining_limit = limit  # How many more items we need to fetch
    current_offset = offset  # Start at the initial offset

    # Loop through each queryset
    for qs in querysets:
        qs_count = qs.count()  # Get the total number of items in the current queryset

        # If the current offset is greater than the queryset size, skip this queryset
        if current_offset >= qs_count:
            current_offset -= qs_count
            continue

        # Calculate how many items to fetch from this queryset
        qs_items = qs[current_offset : current_offset + remaining_limit]
        current_offset = (
            0  # After processing the first queryset, reset offset for the next one
        )

        # Append the fetched items to the results
        items.extend(qs_items)

        # Update the remaining limit after fetching from this queryset
        remaining_limit -= len(qs_items)

        # If we've filled the required limit, break the loop
        if remaining_limit <= 0:
            break

    # Return the paginated items and the total count
    return items


def paginate_list(items: list[T], offset: int = 0, limit: int | None = None) -> list[T]:
    """Offset/limit over a list that is not a queryset.

    The sibling of :func:`paginate_querysets` for the computed queries -- the options a picker
    is offered are derived from a graph walk and a schema walk, not selected from a table, so
    there is no queryset to slice in the database. Small by construction: the walk is bounded by
    the fact component and by the join depth, which is what makes paging in Python honest here
    rather than a scalability claim it cannot keep.
    """
    sliced = items[offset:] if offset else list(items)
    if isinstance(limit, int) and limit >= 0:
        sliced = sliced[:limit]
    return sliced


def per_request(info: Info, key: str, make: Callable[[], T]) -> T:
    """``make()`` once per query, kept in kante's ``_loaders`` store (fresh per websocket message too).

    A mutation always makes it afresh: a later mutation of the same document may have changed it.
    """
    loaders = getattr(info.context, "_loaders", None)
    operation = getattr(info, "operation", None)  # none outside an operation
    if loaders is None or getattr(operation, "operation", None) != OperationType.QUERY:
        return make()
    if key not in loaders:
        loaders[key] = make()
    return loaders[key]
