"""The request's organization and user as the rows they are.

kante hands a resolver the organization as a structural protocol, so it stays independent of
the models a service authenticates with; here authentikate fills it in, always with its
``Organization`` row. Logic that filters or walks by organization takes that row, and a
resolver hands it over through :func:`organization_row`.
"""

from authentikate.models import Organization, User
from kante.context import Organization as RequestOrganization
from kante.context import User as RequestUser


def organization_row(organization: RequestOrganization) -> Organization:
    """The authentikate row behind the request's organization -- or a ``TypeError``."""
    if not isinstance(organization, Organization):
        raise TypeError(
            f"The request's organization is a {type(organization).__name__}, "
            "not an authentikate Organization row"
        )
    return organization


def user_row(user: RequestUser) -> User:
    """The authentikate row behind the request's user -- or a ``TypeError``."""
    if not isinstance(user, User):
        raise TypeError(
            f"The request's user is a {type(user).__name__}, "
            "not an authentikate User row"
        )
    return user
