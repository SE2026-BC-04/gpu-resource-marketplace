"""Fail-closed Simulator-local HTTP boundary for G1 signer-proof.

The router accepts an explicitly injected active-signer provider. It is
intentionally not mounted by ``create_app``; production wiring and runtime
budgets remain separate gates.
"""
from __future__ import annotations

import base64
import logging
from uuid import UUID, uuid4

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import SecretStr

from gpu_marketplace_simulator.admission_executor import BoundedAdmissionExecutor
from gpu_marketplace_simulator.active_signer import (
    ActiveSignerProof,
    ActiveSignerProvider,
    ActiveSignerUnavailable,
    WorkerKeyBundleNotFound,
    sign_active_signer_proof,
)
from gpu_marketplace_simulator.dispatch import AttemptAdmissionUnavailable
from gpu_marketplace_simulator.internal_auth import manager_bearer_token_matches
from gpu_marketplace_simulator.signer_proof import (
    SignerProofRequestError,
    SignerProofResponse,
    parse_signer_proof_request,
)


logger = logging.getLogger(__name__)


class _BodyTooLarge(ValueError):
    """The authenticated request exceeds its explicitly injected byte limit."""


def _error(
    request_id: str,
    status: int,
    code: str,
    message: str,
    *,
    bearer_challenge: bool = False,
) -> JSONResponse:
    headers = {"X-Request-ID": request_id, "Cache-Control": "no-store"}
    if bearer_challenge:
        headers["WWW-Authenticate"] = "Bearer"
    return JSONResponse(
        status_code=status,
        headers=headers,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
    )


def _declared_length_exceeds_limit(value: str, limit: int) -> bool:
    """Compare decimal lengths without converting attacker-sized integers."""
    normalized = value.lstrip("0") or "0"
    limit_text = str(limit)
    return len(normalized) > len(limit_text) or (
        len(normalized) == len(limit_text) and normalized > limit_text
    )


async def _read_bounded_body(request: Request, max_bytes: int) -> bytes:
    lengths = request.headers.getlist("content-length")
    if len(lengths) > 1:
        raise ValueError("invalid Content-Length")
    if lengths:
        declared = lengths[0]
        if not declared.isascii() or not declared.isdecimal():
            raise ValueError("invalid Content-Length")
        if _declared_length_exceeds_limit(declared, max_bytes):
            raise _BodyTooLarge

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise _BodyTooLarge
        body.extend(chunk)
    return bytes(body)


def _issue_proof(
    provider: ActiveSignerProvider, worker_id: UUID, nonce_raw: bytes
) -> ActiveSignerProof:
    """Acquire, sign, and verify while holding the provider lease off-loop."""
    return sign_active_signer_proof(
        provider, worker_id=worker_id, nonce_raw=nonce_raw
    )


def _has_json_content_type(request: Request) -> bool:
    content_type = request.headers.get("content-type", "")
    media_type, *parameters = content_type.split(";")
    if media_type.strip().lower() != "application/json":
        return False
    return all(
        parameter.strip().lower() in {"charset=utf-8", 'charset="utf-8"'}
        for parameter in parameters
    )


def create_signer_proof_router(
    *,
    manager_token: SecretStr | None,
    max_request_body_bytes: int | None,
    provider: ActiveSignerProvider | None = None,
    signer_proof_executor: BoundedAdmissionExecutor | None = None,
) -> APIRouter:
    if max_request_body_bytes is not None and (
        type(max_request_body_bytes) is not int or max_request_body_bytes <= 0
    ):
        raise ValueError("max_request_body_bytes must be a positive integer")

    router = APIRouter()

    @router.post("/internal/v1/signer-proof", include_in_schema=False)
    async def signer_proof(request: Request) -> JSONResponse:
        request_id = str(uuid4())

        if manager_token is None or not manager_token.get_secret_value():
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE",
                "Service temporarily unavailable.",
            )
        if not manager_bearer_token_matches(
            request.headers.getlist("authorization"), manager_token
        ):
            return _error(
                request_id, 401, "UNAUTHENTICATED", "Manager authentication is required.",
                bearer_challenge=True,
            )
        if max_request_body_bytes is None:
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE",
                "Service temporarily unavailable.",
            )
        if not _has_json_content_type(request):
            return _error(
                request_id, 422, "VALIDATION_ERROR", "Invalid signer-proof request.",
            )

        try:
            raw_body = await _read_bounded_body(request, max_request_body_bytes)
            parsed_request = parse_signer_proof_request(raw_body)
        except _BodyTooLarge:
            # G1's exact-body validation is the only approved body rejection for
            # this internal route; no endpoint-specific numeric limit is chosen here.
            return _error(
                request_id, 422, "VALIDATION_ERROR", "Invalid signer-proof request.",
            )
        except (UnicodeDecodeError, ValueError, SignerProofRequestError, RecursionError):
            return _error(
                request_id, 422, "VALIDATION_ERROR", "Invalid signer-proof request.",
            )

        if provider is None or signer_proof_executor is None:
            logger.info("signer_proof_execution_unavailable", extra={"request_id": request_id})
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.",
            )

        try:
            proof = await signer_proof_executor.run(
                _issue_proof,
                provider,
                UUID(parsed_request.worker_id),
                parsed_request.nonce_raw,
            )
            response = SignerProofResponse(
                worker_id=str(proof.worker_id),
                key_id=str(proof.key_id),
                signature=base64.urlsafe_b64encode(proof.signature_raw)
                .rstrip(b"=")
                .decode("ascii"),
            )
        except WorkerKeyBundleNotFound:
            logger.info("signer_proof_worker_bundle_not_found", extra={"request_id": request_id})
            return _error(
                request_id,
                404,
                "WORKER_KEY_BUNDLE_NOT_FOUND",
                "Worker key bundle not found.",
            )
        except ActiveSignerUnavailable:
            logger.info("signer_proof_issuance_unavailable", extra={"request_id": request_id})
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.",
            )
        except AttemptAdmissionUnavailable:
            logger.info("signer_proof_executor_unavailable", extra={"request_id": request_id})
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.",
            )
        except Exception:
            # Provider and signer exceptions may contain key paths or credentials.
            # Log only a fixed event and request ID; never log exception text/traceback.
            logger.info("signer_proof_issuance_failed", extra={"request_id": request_id})
            return _error(
                request_id, 503, "DEPENDENCY_UNAVAILABLE", "Service temporarily unavailable.",
            )

        return JSONResponse(
            status_code=200,
            headers={"X-Request-ID": request_id, "Cache-Control": "no-store"},
            content=response.model_dump(mode="json"),
        )

    return router
