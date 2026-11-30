from .settings import *  # noqa
from .settings import DATABASES, AUTHENTIKATE, DATALAYER
import logging
import os

# There is no STS to assume a role against under unit tests, and a grant that cannot be scoped
# now refuses rather than quietly returning this service's permanent key. Tests that exercise a
# grant care about its *shape*, not its credentials, so let them have the unscoped one --
# `test_datalayer_grants` covers the scoping itself with a stubbed STS client.
DATALAYER = {**DATALAYER, "allow_unscoped_fallback": True}

# The test stack publishes postgres on an *ephemeral* host port, so there is no port
# to hardcode here: docker picks one per run, and `tests/conftest.py`'s
# `django_db_modify_db_settings` overwrites PORT below with what it picked, before
# pytest-django creates the test database. This value is only the fallback for
# running a `manage.py` command against a stack you started by hand -- set
# MIKRO_TEST_DB_PORT to whatever `docker compose port db 5432` reports for it.
DATABASES["default"] = {
    "ENGINE": "django.db.backends.postgresql",
    "NAME": "testdb",
    "USER": "test",
    "PASSWORD": "test",
    "HOST": "localhost",
    "PORT": os.environ.get("MIKRO_TEST_DB_PORT", "5555"),
}


# Django forces DEBUG=False under the test runner, and authentikate 3.0 refuses static
# tokens when DEBUG is False. These are deliberate test fixtures, so opt in explicitly.
#: What a test token is unless it says otherwise: mikro's admin, through an app granted all of mikro.
ADMIN_WITH_EVERY_SCOPE = {"roles": ["mikro_admin"], "scope": "openid mikro_all"}

AUTHENTIKATE = {
    **AUTHENTIKATE,
    "allow_static_tokens_in_production": True,
    # This service instance, as konstruktor renders it. A guest's collaborations are listed by
    # key, one across the hub, and no longer under it (tests/test_sharing.py).
    "audience": "1",
    "static_tokens": {
        name: {**ADMIN_WITH_EVERY_SCOPE, **token}
        for name, token in {
            "test": {"sub": "1"},
            # A user in a different organization, for cross-tenant scoping tests.
            "othertest": {"sub": "9", "org": "other_org"},
            # The SAME user as "test", acting in the other organization: a user who belongs to
            # two orgs must only ever see the rows of the org they are acting in.
            "test-other-org": {"sub": "1", "org": "other_org"},
            # A non-admin user in the SAME organization, for delete-ownership tests: an
            # editor passes the write gate but is not mikro's admin, so the creator/assignee
            # guard actually applies to them.
            "bottest": {"sub": "2", "roles": ["mikro_editor"]},
            # An editor: writes data and requests upload grants, but is not mikro's admin.
            "editortest": {"sub": "3", "roles": ["mikro_editor"]},
            # In the org, but holding no role that may write or upload.
            "viewertest": {"sub": "4", "roles": []},
            # The user of "test" calling through a different app: app-scoped space references
            # (tests/test_coordinate_system_api.py) are namespaced by the app, not the user.
            "otherapptest": {
                "sub": "1",
                "client_id": "other_app_client",
                "client_app": "other_app",
            },
            # The same user through a token naming no release, so its client belongs to no app.
            "noapptest": {"sub": "1", "client_id": "bare_client", "client_release": ""},
            # An app granted only what it reads, for the scope tests (tests/test_scopes.py).
            "readertest": {"sub": "1", "scope": "openid mikro_read"},
        }.items()
    },
}


# Disable migrations for faster tests
class DisableMigrations:
    """Disable migrations during testing for faster test execution."""

    def __contains__(self, item: str) -> bool:
        """Check if item is in migration modules."""
        return True

    def __getitem__(self, item: str) -> None:
        """Get migration module for item."""
        return None


MIGRATION_MODULES = DisableMigrations()

# Disable logging during tests to reduce noise
logging.disable(logging.CRITICAL)

# Enable database access from async code in tests
DATABASE_ROUTERS = []

# Use in-memory channel layer for tests instead of Redis
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}

# Graphs per request: a test's writes inside a rolled-back transaction never commit, so they
# would never retire a shared graph. `test_graph_cache.py` turns it on.
MIKRO_GRAPH_CACHE = False
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "graph": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
}
