"""Cross-runtime G1 checks: Manager bytes and verifier against the real Simulator source.

The Simulator is a separate project, so its source directory is put on ``sys.path``
for this module only. The route is the unmounted router with a test-only provider
and a synthetic token; nothing listens on a socket.
"""

from __future__ import annotations

import asyncio
import json
import sys
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI
from pydantic import SecretStr

from gpu_marketplace.internal_auth.signer_proof_v1 import (
    signer_proof_message_v1,
    signer_proof_request_body_v1,
)
from gpu_marketplace.manager.allocation_ports import SignerReadiness
from gpu_marketplace.manager.signer_readiness import (
    ActiveWorkerKeySnapshotV1,
    ActiveWorkerKeyV1,
    SignerNotReady,
    SignerNotReadyReason,
    SignerProofHttpResponse,
    SignerReadinessVerifier,
)

_ROOT = Path(__file__).resolve().parents[2]
_SIMULATOR_SRC = str(_ROOT / "simulator" / "src")
if _SIMULATOR_SRC not in sys.path:
    sys.path.append(_SIMULATOR_SRC)

from gpu_marketplace_simulator.active_signer import ActiveSignerBundle  # noqa: E402
from gpu_marketplace_simulator.admission_executor import BoundedAdmissionExecutor  # noqa: E402
from gpu_marketplace_simulator.signer_proof import (  # noqa: E402
    parse_signer_proof_request,
    signer_proof_message,
)
from gpu_marketplace_simulator.signer_proof_http import create_signer_proof_router  # noqa: E402

_VECTOR = json.loads(
    (_ROOT / "tests" / "fixtures" / "g1_signer_proof_v1.json").read_text(encoding="utf-8")
)
_TOKEN = "synthetic-test-only-manager-token"


def test_manager_message_bytes_match_the_shared_known_answer_vector() -> None:
    assert signer_proof_message_v1(
        UUID(_VECTOR["worker_id"]),
        UUID(_VECTOR["key_id"]),
        bytes.fromhex(_VECTOR["nonce_raw_hex"]),
    ) == bytes.fromhex(_VECTOR["message_hex"])


def test_manager_and_simulator_agree_on_message_and_request_bytes() -> None:
    for index in range(64):
        worker_id, key_id = uuid4(), uuid4()
        nonce = bytes((index * 7 + offset * 11) % 256 for offset in range(32))

        assert signer_proof_message_v1(worker_id, key_id, nonce) == signer_proof_message(
            str(worker_id), str(key_id), nonce
        )
        parsed = parse_signer_proof_request(signer_proof_request_body_v1(worker_id, nonce))
        assert (parsed.worker_id, parsed.nonce_raw) == (str(worker_id), nonce)


class _Signer:
    def __init__(self) -> None:
        self._private = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
        self.public_key_raw = self._private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )

    def sign(self, message: bytes) -> bytes:
        return self._private.sign(message)


class _Provider:
    def __init__(self, worker_id: UUID, key_id: UUID) -> None:
        signer = _Signer()
        self.bundle = ActiveSignerBundle(worker_id, key_id, signer.public_key_raw, signer)

    @contextmanager
    def acquire_active(self, *, worker_id: UUID):
        yield self.bundle


class _AsgiTransport:
    def __init__(self, app: FastAPI, token: str) -> None:
        self.app, self.token = app, token

    def post_signer_proof(self, *, body: bytes, timeout_seconds: float, max_response_bytes: int):
        async def send() -> httpx.Response:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.app), base_url="http://simulator.test"
            ) as client:
                return await client.post(
                    "/internal/v1/signer-proof",
                    content=body,
                    headers={
                        "Authorization": f"Bearer {self.token}",
                        "Content-Type": "application/json",
                    },
                    timeout=timeout_seconds,
                )

        response = asyncio.run(send())
        return SignerProofHttpResponse(response.status_code, response.content)


@pytest.mark.parametrize(
    ("token", "expected_reason"),
    [(_TOKEN, None), ("wrong", SignerNotReadyReason.AUTHENTICATION_REFUSED)],
    ids=["ready", "wrong-token"],
)
def test_verifier_against_the_real_simulator_route(token, expected_reason) -> None:
    worker_id, key_id = uuid4(), uuid4()
    provider = _Provider(worker_id, key_id)
    executor = BoundedAdmissionExecutor(workers=1, max_outstanding=1)
    app = FastAPI()
    app.include_router(
        create_signer_proof_router(
            manager_token=SecretStr(_TOKEN),
            max_request_body_bytes=1024,
            provider=provider,
            signer_proof_executor=executor,
        )
    )

    class Keys:
        def read_active_worker_keys(self, requested: UUID):
            row = ActiveWorkerKeyV1(requested, key_id, provider.bundle.public_key_raw)
            return ActiveWorkerKeySnapshotV1(db_now=now, keys=(row,))

    now = datetime(2026, 12, 5, tzinfo=UTC)
    verifier = SignerReadinessVerifier(
        keys=Keys(),
        transport=_AsgiTransport(app, token),
        proof_ttl_seconds=7,
        nonce_lifetime_seconds=30,
        http_timeout_seconds=5,
        max_response_bytes=1024,
        retry_spacing_seconds=11,
    )
    try:
        outcome = verifier.verify(worker_id)
    finally:
        asyncio.run(executor.shutdown(None, timeout_seconds=2))

    if expected_reason is None:
        assert outcome == SignerReadiness(
            worker_id, key_id, provider.bundle.signer_identity, now + timedelta(seconds=7)
        )
    else:
        assert outcome == SignerNotReady(worker_id, expected_reason, 11)
