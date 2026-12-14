"""Typed, fully-documented configuration schema for the **mikro** service.

Owned by this service. Values resolve (highest precedence first) from init
kwargs, environment variables (nested via ``__`` — e.g. ``POSTGRES__PASSWORD``),
then the YAML file (``config.yaml`` where the service runs by default; override with
``ARKITEKT_CONFIG_FILE``). Secret fields have **no default**: loading fails fast
with a ``ValidationError`` if they are not supplied via config or environment.
"""

from arkitekt_datalayer.configuration import (
    DatalayerBucket,
    DatalayerSettings,
    KulissePolicySettings,
)
from arkitekt_service.server import settings as shared
from arkitekt_service.server.settings import (
    DjangoSettings,
    InstanceSettings,
    PostgresSettings,
    ServiceSettings,
)
from authentikate.base_models import AuthentikateSettings
from pydantic import BaseModel, ByteSize, Field, SecretStr, model_validator


class RedisSettings(shared.RedisSettings):
    """Redis connection (channel layer / cache)."""

    channel_prefix: str = Field(
        default="mikro",
        description="Key prefix for the channels_redis channel layer. Must be unique per service: every service on a shared redis used to send under the same prefix, so identically-named groups (e.g. \"files\") delivered one service's events to another's subscribers.",
    )


def _fixture_policy() -> KulissePolicySettings:
    """Fixtures are CAD exports -- a stage, a dish, a holder -- far larger than a device model."""
    return KulissePolicySettings(
        max_size=ByteSize(2 * 1024**3),
        max_json=ByteSize(64 * 1024**2),
        max_nodes=100_000,
        max_triangles=100_000_000,
    )


class MikroDatalayerSettings(DatalayerSettings):
    """The datalayer block, with the four buckets mikro cannot run without."""

    kulisse_policy: KulissePolicySettings = Field(
        default_factory=_fixture_policy,
        description="The limits a fixture's model is held to when its upload is finished. Larger than the package default: fixtures are CAD exports.",
    )

    session_name: str = Field(
        default="mikro",
        description="Prefix of every STS session mikro assumes, so an object store's audit log names it.",
    )
    media: DatalayerBucket = Field(
        description="Bucket for media / general file storage. Required for this service."
    )
    zarr: DatalayerBucket = Field(
        description="Bucket for Zarr arrays and sparse matrices. Required for this service."
    )
    parquet: DatalayerBucket = Field(
        description="Bucket for Parquet tables. Required for this service."
    )
    bigfile: DatalayerBucket = Field(
        description="Bucket for large binary files (BigFileStore). Required for this service."
    )


class EmbeddingsSettings(BaseModel):
    """Semantic search: a model2vec static model embeds name + description into pgvector columns.

    Every value has a default, so the block may be omitted. The model itself is not a setting:
    it is fixed by the release, and the image carries its weights.
    """

    enabled: bool = Field(
        default=True,
        description="Embed rows on save and give `search` a semantic leg. Off: `search` is lexical-only and the embedding columns stay NULL.",
    )
    distance_threshold: float = Field(
        default=0.55,
        description="Cosine distance (0 identical, 1 unrelated) above which a row no longer counts as a semantic `search` hit.",
    )


class IdentitySettings(BaseModel):
    """Whether this server stores who IDENTIFIABLE entities are. Off, it is pseudonymised: names,
    addresses and patient identifiers cannot be stored at all."""

    enabled: bool = Field(
        default=False,
        description="Store identities (names, birth dates, addresses, patient identifiers). Off: pseudonyms only. Turning it off while identities are stored stops the server until `manage.py purge_identities`.",
    )
    keys: list[SecretStr] = Field(
        default_factory=list,
        description="Fernet keys (`Fernet.generate_key()`): the first encrypts, all decrypt (rotation). Required when enabled; kept outside the database and its dumps.",
    )
    index_key: SecretStr | None = Field(
        default=None,
        description="Key of the hashes identities are searched by (whole words, identifiers). Required when enabled; never rotated without reindexing.",
    )

    @model_validator(mode="after")
    def _keyed(self) -> "IdentitySettings":
        if self.enabled and (not self.keys or self.index_key is None):
            raise ValueError(
                "identities.enabled needs identities.keys and identities.index_key"
            )
        return self


class RekuestHookSettings(BaseModel):
    """How this process reaches the hub's rekuest: as a service (``rekuest_service``) and as a hook agent (``rekuest_hook``)."""

    rekuest_url: str = Field(
        default="http://rekuest:80/rekuest",
        description="rekuest's base URL on the internal network; runs are reported to its `agi/http/<agent>` intake.",
    )
    service: str = Field(
        default="mikro",
        description="The name rekuest knows this process by: its `rekuest.services[].name` (signals are sent as it) and its `rekuest.hook_agents[].name`.",
    )
    max_skew: int = Field(
        default=30,
        description="Clock skew (seconds) tolerated on a signed request; tokens themselves live 60 s.",
    )


class Settings(ServiceSettings):
    """Top-level, validated configuration for the mikro service."""

    django: DjangoSettings = Field(description="Core Django settings.")
    postgres: PostgresSettings = Field(description="PostgreSQL connection.")
    redis: RedisSettings = Field(description="Redis connection.")
    authentikate: AuthentikateSettings = Field(
        description="Token-verification config (authentikate)."
    )
    datalayer: MikroDatalayerSettings = Field(
        description="S3 storage connection and buckets."
    )
    owners_can_archive: bool = Field(
        default=True,
        description="Whether a project's owner may archive and unarchive it. Curators and admins always may.",
    )
    identities: IdentitySettings = Field(
        default_factory=IdentitySettings,
        description="Whether who IDENTIFIABLE entities are may be stored (off: pseudonymised).",
    )
    embeddings: EmbeddingsSettings = Field(
        default_factory=EmbeddingsSettings,
        description="Semantic search: whether it is on, and its threshold.",
    )
    rekuest_hook: RekuestHookSettings | None = Field(
        default=None,
        description="How this process reaches the hub's rekuest: as a service (structures, signals) and as a hook agent.",
    )
    instance: InstanceSettings | None = Field(
        default=None,
        description="This instance's key and the hub trust bundle (signed requests to and from rekuest, no shared secrets).",
    )
