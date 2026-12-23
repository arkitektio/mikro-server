"""mikro announces new array datasets to the hub's rekuest (``arkitekt_service.service``).

The signal goes to a real HTTP server on a local port, standing in for rekuest's intake; what it
receives is checked the way rekuest checks it: the V1 signature over ``signal:mikro``, the body,
and the raw provenance token of the task the dataset was created in.
"""

import asyncio
import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import pytest
from arkitekt_datalayer.models import ZarrStore
from arkitekt_service import trust
from joserfc.jwk import OKPKey
from kante.context import HttpContext
from pytest_django.fixtures import SettingsWrapper

from core.descriptors import array_descriptors
from mikro_server.schema import schema
from tests.test_task_provenance import (
    attach_provenance,
    clear_provenance,
    make_provenance,
)

MIKRO_KEY = OKPKey.generate_key("Ed25519")
REKUEST_KEY = OKPKey.generate_key("Ed25519")
INSTANCE = {
    "PRIVATE_KEY": MIKRO_KEY.as_pem(private=True).decode(),
    "TRUST_JWKS": {
        "keys": [
            {**trust.public_jwk(MIKRO_KEY), "service": "mikro"},
            {**trust.public_jwk(REKUEST_KEY), "service": "rekuest"},
        ]
    },
}


class _Intake:
    """A local HTTP server recording every POST, as rekuest's signal intake would receive it."""

    def __init__(self) -> None:
        self.received: list[dict] = []
        intake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                body = self.rfile.read(int(self.headers["Content-Length"]))
                intake.received.append(
                    {"path": self.path, "headers": dict(self.headers), "body": body}
                )
                self.send_response(202)
                self.end_headers()

            def log_message(self, *args: object) -> None:  # quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def wait(self, count: int = 1, timeout: float = 10) -> list[dict]:
        deadline = time.monotonic() + timeout
        while len(self.received) < count and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.received


def _dataset_created(intake: _Intake) -> dict:
    """The dataset's CREATED signal. Creating one also signals its folder, and the mutation's
    later saves of the row are UPDATEDs — only the CREATED is the one these tests are about."""
    import time

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        for received in intake.received:
            body = json.loads(received["body"])
            if (
                body["identifier"] == "@mikro/arraydataset"
                and body["kind"] == "CREATED"
            ):
                return received
        time.sleep(0.05)
    raise AssertionError(
        f"no @mikro/arraydataset CREATED among {[json.loads(r['body'])['identifier'] for r in intake.received]}"
    )


@pytest.fixture
def intake(settings: SettingsWrapper) -> Iterator[_Intake]:
    server = _Intake()
    settings.REKUEST_SERVICE = {"REKUEST_URL": server.url, "SERVICE": "mikro"}
    settings.INSTANCE = INSTANCE
    yield server
    server.server.shutdown()
    # Closed, not only stopped: a signal still queued for this intake must be refused at once,
    # not hang the one sender thread until its timeout while the next test waits for its own.
    server.server.server_close()


def test_descriptors_follow_the_client_vocabulary() -> None:
    assert array_descriptors(
        ["TIME", "CHANNEL", "SPACE", "SPACE", "SPACE"], [10, 3, 5, 64, 64]
    ) == {
        "@mikro/size": 614400,
        "@mikro/n_space_axes": 3,
        "@mikro/n_time_axes": 1,
        "@mikro/n_channel_axes": 1,
        "@mikro/n_spectrum_axes": 0,
        "@mikro/n_microtime_axes": 0,
        "@mikro/n_channels": 3,
        "@mikro/n_timepoints": 10,
    }
    with pytest.raises(ValueError):
        array_descriptors(["SPACE"], [1, 2])


CREATE = """
    mutation Create($input: CreateArrayDatasetInput!) { createArrayDataset(input: $input) { id } }
"""


async def _create(ctx: HttpContext, name: str) -> str:
    store = await ZarrStore.objects.acreate(
        organization=ctx.request.organization,
        key=name,
        bucket="zarr",
        shape=[2, 32, 32],
        chunks=[2, 32, 32],
        version="3",
        dtype="uint8",
        populated=True,
    )
    with patch("arkitekt_datalayer.models.ZarrStore.fill_info", return_value=None):
        result = await schema.execute(
            CREATE,
            context_value=ctx,
            variable_values={
                "input": {
                    "name": name,
                    "data": str(store.id),
                    "scales": [],
                    "axes": [
                        {"name": "c", "type": "CHANNEL"},
                        {"name": "y", "type": "SPACE"},
                        {"name": "x", "type": "SPACE"},
                    ],
                }
            },
        )
    assert not result.errors, result.errors
    return result.data["createArrayDataset"]["id"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_a_created_dataset_is_signalled_with_its_task_token(
    intake: _Intake, authenticated_context: HttpContext
) -> None:
    attach_provenance(authenticated_context, make_provenance(task_id="57"))
    dataset_id = await _create(authenticated_context, "signalled")
    clear_provenance(authenticated_context)

    received = _dataset_created(intake)
    assert received["path"] == "/agi/signal/mikro"
    # Checked the way rekuest checks it: signed with mikro's instance key, for rekuest, for this path and body.
    verified = trust.verify(
        "POST",
        received["path"],
        received["body"],
        received["headers"]["Authorization"],
        audience="rekuest",
    )
    assert verified.issuer == "mikro"
    body = json.loads(received["body"])
    assert (body["kind"], body["identifier"], body["object"]) == (
        "CREATED",
        "@mikro/arraydataset",
        dataset_id,
    )
    assert body["organization"] == authenticated_context.request.organization.identifier
    assert (
        body["descriptors"]["@mikro/n_channels"] == 2
        and body["descriptors"]["@mikro/n_space_axes"] == 2
    )
    assert (
        body["provenance"] == "raw-provenance-token"
    )  # forwarded untouched; rekuest verifies it


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_without_a_task_the_signal_carries_no_token(
    intake: _Intake, authenticated_context: HttpContext
) -> None:
    await _create(authenticated_context, "untasked")
    received = _dataset_created(intake)
    assert json.loads(received["body"])["provenance"] is None


@pytest.mark.django_db(transaction=True)
@pytest.mark.asyncio
async def test_nothing_is_sent_when_rekuest_is_not_configured(
    intake: _Intake, settings: SettingsWrapper, authenticated_context: HttpContext
) -> None:
    settings.REKUEST_SERVICE = None
    await _create(authenticated_context, "unconfigured")
    await asyncio.sleep(0.5)
    assert intake.received == []


def test_the_manifest_declares_every_key_mikro_sends(settings: SettingsWrapper) -> None:
    """A signal is declared with every key of its structure: the client's seven array keys, the value kind, the element type, the spec and whether it is whole -- all computed, none merely stated."""
    from django.test import Client as HttpClient
    from django.urls import reverse

    from mikro_server.vocabulary import (
        ARRAY_DESCRIPTORS,
        DSIZE,
        DTYPE,
        IS_WHOLE,
        SOURCE_COMPRESSION,
        SPEC,
        VALUE_KIND,
    )

    settings.REKUEST_SERVICE = {"REKUEST_URL": "http://127.0.0.1:9", "SERVICE": "mikro"}
    settings.INSTANCE = INSTANCE
    url = reverse(
        "rekuest_service_manifest"
    )  # loads the URLconf, which registers the declarations
    authorization = trust.sign(
        "GET", url, b"", issuer="rekuest", audience="mikro", key=REKUEST_KEY
    )
    response = HttpClient().get(url, headers={"Authorization": authorization})
    (declared,) = [
        s
        for s in response.json()["signals"]
        if s["identifier"] == "@mikro/arraydataset"
    ]
    assert declared["kinds"] == ["CREATED", "UPDATED", "DELETED"]
    counted = set(array_descriptors(["CHANNEL", "SPACE"], [2, 8]))
    assert (
        set(declared["descriptors"])
        == {descriptor.key for descriptor in ARRAY_DESCRIPTORS}
        == counted | {VALUE_KIND, DTYPE, DSIZE, SOURCE_COMPRESSION, SPEC, IS_WHOLE}
    )
