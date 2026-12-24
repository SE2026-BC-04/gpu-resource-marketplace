"""Owner-scoped, unmounted E-ATTACH HTTP routes.

The integration owner composes and mounts this router only after the accepted
ArtifactStore provider and validated application composition are available.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Event, Lock
from time import monotonic
from uuid import UUID, uuid4

import anyio
from fastapi import APIRouter, Depends, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, field_serializer
from starlette.exceptions import HTTPException
from starlette.types import Message, Receive, Scope, Send

from gpu_marketplace.attachments.consumer import (
    AttachmentConsumer,
    AttachmentConsumerError,
    AttachmentConsumerErrorCode,
    AttachmentStoreOperation,
    AttachmentStoreFailure,
)
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.storage.ports import (
    DOWNLOAD_CHUNK_BYTES,
    DOWNLOAD_PROVIDER_PEAK_BYTES,
    ArtifactErrorCode,
    ArtifactPurpose,
    ArtifactState,
    FinalizeDisposition,
    FinalizeResult,
    ObjectManifest,
    ReserveUpload,
)

logger = logging.getLogger(__name__)
PrincipalDependency = Callable[..., AuthenticatedPrincipal]
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")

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
    """Sanitize route failures while preserving the public error envelope."""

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
                elif failure.status_code == 413:
                    code, message = "PAYLOAD_TOO_LARGE", "Request body exceeds the allowed size."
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


def _single_upload_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0]:
        raise HTTPException(status_code=422)
    return values[0]


def _upload_size(request: Request, *, max_file_bytes: int) -> int:
    raw = _single_upload_header(request, "content-length")
    if re.fullmatch(r"[0-9]+", raw, flags=re.ASCII) is None:
        raise HTTPException(status_code=422)
    normalized = raw.lstrip("0") or "0"
    maximum = str(max_file_bytes)
    if len(normalized) > len(maximum) or (
        len(normalized) == len(maximum) and normalized > maximum
    ):
        raise HTTPException(status_code=413)
    size = int(normalized)
    if size <= 0:
        raise HTTPException(status_code=422)
    return size


def _raise_upload_failure(
    upload_failure: list[AttachmentConsumerError | AttachmentStoreFailure],
    body_error: str | None,
) -> None:
    failure = upload_failure[0]
    if body_error == "TOO_LARGE":
        raise HTTPException(status_code=413) from None
    is_validation_failure = (
        isinstance(failure, AttachmentConsumerError)
        and failure.code is AttachmentConsumerErrorCode.INVALID_ATTACHMENT
    ) or (
        isinstance(failure, AttachmentStoreFailure)
        and failure.code
        in {ArtifactErrorCode.VALIDATION_ERROR, ArtifactErrorCode.DIGEST_MISMATCH}
    )
    if body_error == "STREAM_UNAVAILABLE" and not is_validation_failure:
        raise HTTPException(status_code=503) from None
    raise failure


@dataclass(frozen=True)
class DownloadSpoolPolicy:
    """Composition-supplied limits; never infer deployment values from a manifest.

    max_file_bytes must be the accepted B-STORE StorageLimits.max_file_bytes.
    Limits are per shared API budget; composition must partition them across
    processes and choose a private, capacity-limited temporary volume.
    """

    max_file_bytes: int
    memory_spool_bytes: int
    total_memory_bytes: int
    total_disk_bytes: int
    max_concurrent: int
    chunk_bytes: int
    timeout_seconds: float
    temp_dir: str

    def __post_init__(self) -> None:
        for value in (
            self.max_file_bytes,
            self.memory_spool_bytes,
            self.total_memory_bytes,
            self.total_disk_bytes,
            self.max_concurrent,
            self.chunk_bytes,
        ):
            if type(value) is not int or value <= 0:
                raise ValueError("Download limits must be positive integers.")
        if (
            isinstance(self.timeout_seconds, bool)
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
            or not self.temp_dir
        ):
            raise ValueError(
                "Download requires a finite deadline and temporary directory."
            )


class _SpoolUnavailable(Exception):
    """Internal redacted download budget or verification failure."""


class DownloadSpoolBudget:
    """Shared, non-waiting admission and byte reservations through spool close."""

    def __init__(self, policy: DownloadSpoolPolicy) -> None:
        self.policy = policy
        self._lock = Lock()
        self._active = self._memory = self._disk = 0

    @contextmanager
    def admit(self) -> Iterator[None]:
        # Reserve before provider allocation: its peak, the previous yielded chunk
        # retained while next() runs, and both spool send buffers that can overlap.
        buffers = (
            DOWNLOAD_PROVIDER_PEAK_BYTES
            + DOWNLOAD_CHUNK_BYTES
            + 2 * self.policy.chunk_bytes
        )
        with self._lock:
            if (
                self._active >= self.policy.max_concurrent
                or self._memory + buffers > self.policy.total_memory_bytes
            ):
                raise _SpoolUnavailable
            self._active += 1
            self._memory += buffers
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
                self._memory -= buffers

    @contextmanager
    def admit_upload(self, size: int) -> Iterator[None]:
        """Share download concurrency and byte budgets before reading an upload body.

        Charge a conservative three body-sized memory copies (incoming ASGI body,
        spooled content, and a rollover copy) plus the two bounded channel chunks.
        The exact runtime budget is supplied by composition; this reservation is
        held until the synchronous provider call and its cleanup actually return.
        """
        policy = self.policy
        if type(size) is not int or not 0 < size <= policy.max_file_bytes:
            raise _SpoolUnavailable
        memory = 3 * size + 2 * policy.chunk_bytes
        disk = size
        with self._lock:
            if (
                self._active >= policy.max_concurrent
                or self._memory + memory > policy.total_memory_bytes
                or self._disk + disk > policy.total_disk_bytes
            ):
                raise _SpoolUnavailable
            self._active += 1
            self._memory += memory
            self._disk += disk
        try:
            yield
        finally:
            with self._lock:
                self._active -= 1
                self._memory -= memory
                self._disk -= disk

    @contextmanager
    def reserve(self, size: int) -> Iterator[bool]:
        policy = self.policy
        if not 0 < size <= policy.max_file_bytes:
            raise _SpoolUnavailable
        on_disk = size > policy.memory_spool_bytes
        # Reserve conservatively for BytesIO allocation/copy overhead.
        memory, disk = (0, size) if on_disk else (2 * size, 0)
        with self._lock:
            if (
                self._memory + memory > policy.total_memory_bytes
                or self._disk + disk > policy.total_disk_bytes
            ):
                raise _SpoolUnavailable
            self._memory += memory
            self._disk += disk
        try:
            yield on_disk
        finally:
            with self._lock:
                self._memory -= memory
                self._disk -= disk


class _VerifiedDownloadResponse(Response):
    """Own the canonical iterator and spool in a single bounded worker.

    No resource is acquired by the route handler. The worker owns cleanup,
    including if the request coroutine is cancelled while a synchronous store
    operation is blocked. Its admission remains charged until actual cleanup.
    A timed-out/disconnected request cannot send bytes from that worker later.
    """

    def __init__(
        self,
        *,
        consumer: AttachmentConsumer,
        principal: AuthenticatedPrincipal,
        object_id: UUID,
        budget: DownloadSpoolBudget,
    ) -> None:
        super().__init__(status_code=200)
        self._consumer = consumer
        self._principal = principal
        self._object_id = object_id
        self._budget = budget

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        policy = self._budget.policy
        deadline = monotonic() + policy.timeout_seconds
        stopped = Event()
        started = False
        disconnected = False
        send_scope: anyio.CancelScope | None = None
        request_id = self.headers["X-Request-ID"]

        def checkpoint() -> None:
            if stopped.is_set() or monotonic() >= deadline:
                raise _SpoolUnavailable

        async def guarded_send(message: Message) -> None:
            nonlocal started, send_scope
            checkpoint()
            if message["type"] == "http.response.start":
                started = True  # Send failure can be ambiguous, so never append JSON.
            # from_thread.run schedules a separate async task. Raw asyncio task
            # cancellation may not cancel that task through the AnyIO group.
            # Explicitly retain its cancel scope until send leaves.
            with anyio.CancelScope() as active_send:
                send_scope = active_send
                try:
                    await send(message)
                finally:
                    send_scope = None

        def verify_and_send() -> None:
            checkpoint()
            with self._budget.admit():
                checkpoint()
                manifest, chunks = self._consumer.download_owned_attachment(
                    principal=self._principal, object_id=self._object_id
                )
                # Spool and admission remain worker-owned across all send failures.
                try:
                    checkpoint()
                    content_type = _safe_content_type(manifest.content_type)
                    with (
                        self._budget.reserve(manifest.ref.size_bytes) as on_disk,
                        tempfile.SpooledTemporaryFile(
                            max_size=policy.memory_spool_bytes,
                            mode="w+b",
                            dir=policy.temp_dir,
                        ) as spool,
                    ):
                        if on_disk:
                            # Never copy an oversized write through BytesIO.
                            spool.rollover()
                        size = 0
                        digest = hashlib.sha256()
                        while True:
                            checkpoint()
                            try:
                                chunk = next(chunks)
                            except StopIteration:
                                break
                            checkpoint()
                            size += len(chunk)
                            if (
                                len(chunk) > DOWNLOAD_CHUNK_BYTES
                                or size > manifest.ref.size_bytes
                                or size > policy.max_file_bytes
                            ):
                                raise _SpoolUnavailable
                            digest.update(chunk)
                            if spool.write(chunk) != len(chunk):
                                raise _SpoolUnavailable
                            checkpoint()
                        # Exhaustion includes the provider's final digest check.
                        chunks.close()
                        if (
                            size != manifest.ref.size_bytes
                            or digest.hexdigest() != manifest.ref.sha256
                        ):
                            raise _SpoolUnavailable
                        spool.seek(0)
                        checkpoint()
                        headers = Response(
                            status_code=200,
                            media_type=content_type,
                            headers={
                                "Content-Length": str(size),
                                "Content-Disposition": "attachment",
                                "X-Content-SHA256": manifest.ref.sha256,
                                "X-Request-ID": request_id,
                                "Cache-Control": "private, no-store",
                            },
                        ).raw_headers
                        anyio.from_thread.run(
                            guarded_send,
                            {
                                "type": "http.response.start",
                                "status": 200,
                                "headers": headers,
                            },
                        )
                        while True:
                            checkpoint()
                            body = spool.read(policy.chunk_bytes)
                            if not body:
                                break
                            checkpoint()
                            anyio.from_thread.run(
                                guarded_send,
                                {
                                    "type": "http.response.body",
                                    "body": body,
                                    "more_body": True,
                                },
                            )
                        anyio.from_thread.run(
                            guarded_send,
                            {
                                "type": "http.response.body",
                                "body": b"",
                                "more_body": False,
                            },
                        )
                finally:
                    chunks.close()

        async def watch_disconnect() -> None:
            nonlocal disconnected
            while True:
                if (await receive())["type"] == "http.disconnect":
                    disconnected = True
                    stopped.set()
                    group.cancel_scope.cancel()
                    return

        error: tuple[int, str, str] | None = None
        try:
            async with anyio.create_task_group() as group:
                group.start_soon(watch_disconnect)
                try:
                    with anyio.move_on_after(policy.timeout_seconds) as timeout:
                        try:
                            await anyio.to_thread.run_sync(
                                verify_and_send, abandon_on_cancel=True
                            )
                        except AttachmentStoreFailure as failure:
                            if failure.code is ArtifactErrorCode.OBJECT_NOT_FOUND:
                                error = _artifact_error(failure)
                            else:
                                error = (
                                    503,
                                    "DEPENDENCY_UNAVAILABLE",
                                    "Storage is temporarily unavailable.",
                                )
                        except Exception:  # noqa: BLE001 -- redact spool/provider details.
                            error = (
                                503,
                                "DEPENDENCY_UNAVAILABLE",
                                "Storage is temporarily unavailable.",
                            )
                    if timeout.cancel_called:
                        error = (
                            503,
                            "DEPENDENCY_UNAVAILABLE",
                            "Storage is temporarily unavailable.",
                        )
                finally:
                    stopped.set()
                    if send_scope is not None:
                        send_scope.cancel()
                    group.cancel_scope.cancel()
        finally:
            stopped.set()
            if send_scope is not None:
                send_scope.cancel()
        if disconnected:
            return
        if error is not None:
            if started:
                # A post-start spool/send failure cannot become a second response.
                raise OSError("Verified attachment response interrupted.") from None
            status, code, message = error
            await _error(request_id, status=status, code=code, message=message)(
                scope, receive, send
            )


def create_attachment_router(
    *,
    consumer: AttachmentConsumer,
    principal_dependency: PrincipalDependency,
    download_budget: DownloadSpoolBudget,
    max_file_bytes: int,
) -> APIRouter:
    """Create unmounted attachment routes; composition must inject validated limits."""
    if type(max_file_bytes) is not int or max_file_bytes <= 0:
        raise ValueError("max_file_bytes must be a positive validated integer.")
    router = APIRouter(
        prefix="/api/v1/artifacts",
        tags=["Artifacts"],
        route_class=AttachmentAPIRoute,
    )

    @router.post("/uploads")
    async def upload_attachment(
        request: Request,
        principal: AuthenticatedPrincipal = Depends(principal_dependency),  # noqa: B008
    ) -> Response:
        client = _require_authenticated_client(principal)
        request_key = _single_upload_header(request, "idempotency-key")
        purpose_value = _single_upload_header(request, "x-artifact-purpose")
        try:
            purpose = ArtifactPurpose(purpose_value)
        except ValueError:
            raise HTTPException(status_code=422) from None
        digest = _single_upload_header(request, "x-artifact-sha256")
        if _SHA256.fullmatch(digest) is None:
            raise HTTPException(status_code=422)
        content_type_value = _single_upload_header(request, "content-type")
        try:
            content_type = _safe_content_type(content_type_value)
        except AttachmentConsumerError:
            raise HTTPException(status_code=422) from None
        size_bytes = _upload_size(request, max_file_bytes=max_file_bytes)
        upload_request = ReserveUpload(
            purpose=purpose,
            size_bytes=size_bytes,
            sha256=digest,
            content_type=content_type,
            request_key=request_key,
        )

        send, receive = anyio.create_memory_object_stream[bytes](1)
        body_error: list[str | None] = [None]
        upload_result: list[FinalizeResult] = []
        upload_failure: list[AttachmentConsumerError | AttachmentStoreFailure] = []

        async def feed_request_body() -> None:
            received = 0
            try:
                async for chunk in request.stream():
                    if not isinstance(chunk, bytes):
                        body_error[0] = "INVALID_BODY"
                        break
                    if not chunk:
                        continue
                    received += len(chunk)
                    if received > max_file_bytes:
                        body_error[0] = "TOO_LARGE"
                        break
                    if received > size_bytes:
                        body_error[0] = "LENGTH_MISMATCH"
                        break
                    chunk_size = download_budget.policy.chunk_bytes
                    for offset in range(0, len(chunk), chunk_size):
                        await send.send(chunk[offset : offset + chunk_size])
                if body_error[0] is None and received != size_bytes:
                    body_error[0] = "LENGTH_MISMATCH"
            except anyio.get_cancelled_exc_class():
                raise
            except Exception:  # noqa: BLE001 -- redact request stream details.
                body_error[0] = "STREAM_UNAVAILABLE"
            finally:
                await send.aclose()

        def synchronous_chunks() -> Iterator[bytes]:
            while True:
                try:
                    yield anyio.from_thread.run(receive.receive)
                except anyio.EndOfStream:
                    if body_error[0] is not None:
                        raise AttachmentConsumerError(
                            AttachmentConsumerErrorCode.INVALID_ATTACHMENT
                        )
                    return

        def prepare_upload() -> None:
            try:
                upload_result.append(
                    consumer.prepare_upload_result(
                        principal=client,
                        request=upload_request,
                        chunks=synchronous_chunks(),
                    )
                )
            except (AttachmentConsumerError, AttachmentStoreFailure) as failure:
                # Keep typed consumer outcomes outside AnyIO's task group so the
                # route maps them to their approved public status instead of a
                # generic ExceptionGroup/500 response.
                upload_failure.append(failure)

        timed_out = False
        try:
            with anyio.move_on_after(download_budget.policy.timeout_seconds) as deadline:
                with download_budget.admit_upload(size_bytes):
                    async with send, receive:
                        async with anyio.create_task_group() as group:
                            group.start_soon(feed_request_body)
                            # Keep the worker owned and the reservation charged until
                            # synchronous provider cleanup actually returns.
                            await anyio.to_thread.run_sync(prepare_upload)
                            group.cancel_scope.cancel()
            timed_out = deadline.cancel_called
        except _SpoolUnavailable:
            await send.aclose()
            await receive.aclose()
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.UPLOAD,
                code=ArtifactErrorCode.STORAGE_UNAVAILABLE,
            ) from None

        if timed_out:
            raise AttachmentStoreFailure(
                operation=AttachmentStoreOperation.UPLOAD,
                code=ArtifactErrorCode.STORAGE_UNAVAILABLE,
            ) from None

        if upload_failure:
            _raise_upload_failure(upload_failure, body_error[0])
        result = upload_result[0]

        response_model = AttachmentManifestResponse.from_manifest(result.manifest)
        status_code = 201 if result.disposition is FinalizeDisposition.CREATED else 200
        return JSONResponse(
            status_code=status_code,
            content=response_model.model_dump(mode="json"),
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
    ) -> Response:
        client = _require_authenticated_client(principal)
        try:
            parsed_object_id = _parse_object_id(object_id)
        except ValueError:
            raise HTTPException(status_code=422) from None
        return _VerifiedDownloadResponse(
            consumer=consumer,
            principal=client,
            object_id=parsed_object_id,
            budget=download_budget,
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
