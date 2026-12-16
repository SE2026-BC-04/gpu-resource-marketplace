"""Owner-scoped, unmounted E-ATTACH HTTP routes.

The integration owner composes and mounts this router only after the accepted
ArtifactStore provider and validated application composition are available.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, field_serializer
from starlette.exceptions import HTTPException

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentConsumerErrorCode,
    AttachmentStoreFailure,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    ArtifactErrorCode,
    ArtifactState,
    ObjectManifest,
)

logger = logging.getLogger(__name__)
PrincipalDependency = Callable[..., AuthenticatedPrincipal]

# Keep this exhaustive as the canonical ArtifactStore adds no parallel HTTP errors.
_ARTIFACT_ERROR_STATUS: dict[ArtifactErrorCode, int] = {
    ArtifactErrorCode.VALIDATION_ERROR: 422,
    ArtifactErrorCode.QUOTA_EXCEEDED: 409,
    ArtifactErrorCode.OBJECT_NOT_FOUND: 404,
    ArtifactErrorCode.UPLOAD_EXPIRED: 410,
    ArtifactErrorCode.DIGEST_MISMATCH: 422,
    ArtifactErrorCode.OBJECT_HELD: 409,
    ArtifactErrorCode.OBJECT_VERSION_CONFLICT: 409,
    ArtifactErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ArtifactErrorCode.UPLOAD_IN_PROGRESS: 409,
    ArtifactErrorCode.INTENT_NOT_FOUND: 404,
    ArtifactErrorCode.INTENT_NOT_PINNABLE: 409,
    ArtifactErrorCode.ATTACHMENT_TRANSFERRED: 409,
    ArtifactErrorCode.ATTACHMENT_RELEASED: 409,
    ArtifactErrorCode.STORAGE_UNAVAILABLE: 503,
}


def _request_id(request: Request) -> str:
    candidate = getattr(request.state, "request_id", None)
    if isinstance(candidate, str):
        try:
            parsed = UUID(candidate)
        except ValueError:
            parsed = None
        if parsed is not None and parsed.version == 4 and str(parsed) == candidate:
            return candidate
    request.state.request_id = str(uuid4())
    return request.state.request_id


def _error(
    request_id: str,
    *,
    status: int,
    code: str,
    message: str,
    challenge: str | None = None,
) -> JSONResponse:
    headers = {
        "X-Request-ID": request_id,
        "Cache-Control": "private, no-store",
    }
    if status == 401 and challenge and challenge.lower().startswith("bearer"):
        headers["WWW-Authenticate"] = challenge
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
        headers=headers,
    )


def _artifact_error(failure: AttachmentStoreFailure) -> tuple[int, str, str]:
    code = failure.code
    if not isinstance(code, ArtifactErrorCode) or code not in _ARTIFACT_ERROR_STATUS:
        return 503, "DEPENDENCY_UNAVAILABLE", "Storage is temporarily unavailable."
    status = _ARTIFACT_ERROR_STATUS[code]
    public_code = (
        "DEPENDENCY_UNAVAILABLE"
        if code is ArtifactErrorCode.STORAGE_UNAVAILABLE
        else code.value
    )
    message = {
        404: "Attachment not found.",
        409: "The attachment conflicts with its current state.",
        410: "The upload reservation has expired.",
        422: "The request contains invalid attachment values.",
        503: "Storage is temporarily unavailable.",
    }.get(status, "The attachment request could not be accepted.")
    return status, public_code, message


class AttachmentAPIRoute(APIRoute):
    """Sanitize pre-response failures while allowing late stream errors to abort."""

    def get_route_handler(self) -> Callable:
        original = super().get_route_handler()

        async def handler(request: Request) -> Response:
            request_id = _request_id(request)
            request.state.request_id = request_id
            try:
                response = await original(request)
            except RequestValidationError:
                response = _error(
                    request_id,
                    status=422,
                    code="VALIDATION_ERROR",
                    message="The request contains invalid values.",
                )
            except AttachmentStoreFailure as failure:
                status, code, message = _artifact_error(failure)
                response = _error(request_id, status=status, code=code, message=message)
            except AttachmentConsumerError as failure:
                if failure.code == AttachmentConsumerErrorCode.FORBIDDEN:
                    status, code, message = (
                        403,
                        "FORBIDDEN",
                        "This operation is not permitted.",
                    )
                elif failure.code == AttachmentConsumerErrorCode.INVALID_ATTACHMENT:
                    status, code, message = (
                        422,
                        "VALIDATION_ERROR",
                        "The request contains invalid attachment values.",
                    )
                else:
                    status, code, message = (
                        503,
                        "DEPENDENCY_UNAVAILABLE",
                        "Storage is temporarily unavailable.",
                    )
                response = _error(request_id, status=status, code=code, message=message)
            except HTTPException as failure:
                if failure.status_code == 401:
                    code, message = "UNAUTHORIZED", "Authentication is required."
                elif failure.status_code == 403:
                    code, message = "FORBIDDEN", "This operation is not permitted."
                elif failure.status_code == 422:
                    code, message = (
                        "VALIDATION_ERROR",
                        "The request contains invalid values.",
                    )
                else:
                    code, message = (
                        "DEPENDENCY_UNAVAILABLE",
                        "Storage is temporarily unavailable.",
                    )
                response = _error(
                    request_id,
                    status=failure.status_code,
                    code=code,
                    message=message,
                    challenge=(failure.headers or {}).get("WWW-Authenticate"),
                )
            except Exception as failure:  # noqa: BLE001 - suppress storage/provider detail.
                logger.error(
                    "attachment_request_failed",
                    extra={
                        "exception_type": type(failure).__name__,
                        "request_id": request_id,
                    },
                )
                response = _error(
                    request_id,
                    status=500,
                    code="INTERNAL_ERROR",
                    message="Internal server error.",
                )
            response.headers["X-Request-ID"] = request_id
            response.headers["Cache-Control"] = "private, no-store"
            return response

        return handler


class AttachmentManifestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    object_id: UUID
    content_version: str
    sha256: str
    size_bytes: int
    purpose: str
    state: str
    content_type: str
    created_at: datetime

    @field_serializer("created_at", when_used="json")
    def serialize_created_at(self, value: datetime) -> str:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Manifest timestamp must be timezone-aware")
        return (
            value.astimezone(UTC)
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )

    @classmethod
    def from_manifest(cls, manifest: ObjectManifest) -> AttachmentManifestResponse:
        return cls(
            object_id=manifest.ref.object_id,
            content_version=manifest.ref.content_version,
            sha256=manifest.ref.sha256,
            size_bytes=manifest.ref.size_bytes,
            purpose=manifest.purpose.value,
            state=manifest.state.value,
            content_type=manifest.content_type,
            created_at=manifest.created_at,
        )


def _parse_object_id(raw: str) -> UUID:
    try:
        parsed = UUID(raw)
    except (AttributeError, TypeError, ValueError):
        raise ValueError("Object ID must be a canonical UUID.") from None
    if str(parsed) != raw:
        raise ValueError("Object ID must be a canonical UUID.")
    return parsed


def _require_authenticated_client(principal: object) -> AuthenticatedPrincipal:
    if type(principal) is not AuthenticatedPrincipal:
        raise HTTPException(status_code=401, headers={"WWW-Authenticate": "Bearer"})
    if principal.role != "CLIENT":
        raise HTTPException(status_code=403)
    return principal


def _safe_content_type(value: object) -> str:
    if (
        not isinstance(value, str)
        or not value
        or not value.isascii()
        or any(ord(character) < 0x20 or ord(character) == 0x7F for character in value)
    ):
        raise AttachmentConsumerError(
            AttachmentConsumerErrorCode.STORE_CONTRACT_VIOLATION
        )
    return value


def create_attachment_router(
    *,
    consumer: AttachmentConsumer,
    principal_dependency: PrincipalDependency,
) -> APIRouter:
    """Create the agreed read/download/delete routes without mounting them."""
    router = APIRouter(
        prefix="/api/v1/artifacts",
        tags=["Artifacts"],
        route_class=AttachmentAPIRoute,
    )

    @router.get("/{object_id}", response_model=AttachmentManifestResponse)
    def get_attachment(
        object_id: str,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),  # noqa: B008
    ) -> AttachmentManifestResponse:
        client = _require_authenticated_client(principal)
        try:
            parsed_object_id = _parse_object_id(object_id)
        except ValueError:
            raise HTTPException(status_code=422) from None
        manifest = consumer.read_owned_attachment(
            principal=client, object_id=parsed_object_id
        )
        return AttachmentManifestResponse.from_manifest(manifest)

    @router.get("/{object_id}/content")
    def download_attachment(
        object_id: str,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),  # noqa: B008
    ) -> StreamingResponse:
        client = _require_authenticated_client(principal)
        try:
            parsed_object_id = _parse_object_id(object_id)
        except ValueError:
            raise HTTPException(status_code=422) from None
        manifest, chunks = consumer.download_owned_attachment(
            principal=client, object_id=parsed_object_id
        )
        content_type = _safe_content_type(manifest.content_type)
        return StreamingResponse(
            chunks,
            status_code=200,
            media_type=content_type,
            headers={
                "Content-Length": str(manifest.ref.size_bytes),
                "Content-Disposition": "attachment",
                "X-Content-SHA256": manifest.ref.sha256,
                "Cache-Control": "private, no-store",
            },
        )

    @router.delete("/{object_id}")
    def delete_attachment(
        object_id: str,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),  # noqa: B008
    ) -> Response:
        client = _require_authenticated_client(principal)
        try:
            parsed_object_id = _parse_object_id(object_id)
        except ValueError:
            raise HTTPException(status_code=422) from None
        state = consumer.delete_owned_attachment(
            principal=client, object_id=parsed_object_id
        )
        if state is ArtifactState.DELETE_PENDING:
            return JSONResponse(
                status_code=202,
                content={"state": ArtifactState.DELETE_PENDING.value},
            )
        return Response(status_code=204)

    return router
