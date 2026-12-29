"""Loopback local-demo access requests and Admin account creation.

This router is mounted only by an explicit local TEST_PROFILE. Public requests
contain no password; an authenticated Admin creates the account using the
existing Identity hash and schema, without a migration or runtime grant change.
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import tempfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool

from gpu_marketplace.identity.normalization import normalize_login_name
from gpu_marketplace.identity.passwords import PasswordHashingBusy, ScryptPasswordHasher
from gpu_marketplace.identity.principal import AuthenticatedPrincipal

PrincipalProvider = Callable[..., AuthenticatedPrincipal]
RequestedRole = Literal["CLIENT", "WORKER"]
CreateRole = Literal["CLIENT", "WORKER", "ADMIN"]
_EMAIL_LOCAL = re.compile(r"[A-Za-z0-9_%+!-]+(?:\.[A-Za-z0-9_%+!-]+)*")
_EMAIL_DOMAIN = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


class AccountRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    login_name: str = Field(min_length=3, max_length=80)
    role: RequestedRole
    display_name: str = Field(min_length=1, max_length=160)
    email: str = Field(min_length=3, max_length=254, repr=False)

    @field_validator("login_name")
    @classmethod
    def normalized_login(cls, value: str) -> str:
        return normalize_login_name(value)

    @field_validator("display_name")
    @classmethod
    def normalized_display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("display name is invalid")
        return value


    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str) -> str:
        local, separator, domain = value.strip().rpartition("@")
        if (
            not separator or len(local) > 64
            or _EMAIL_LOCAL.fullmatch(local) is None
            or _EMAIL_DOMAIN.fullmatch(domain) is None
        ):
            raise ValueError("email address is invalid")
        return f"{local}@{domain.lower()}"

class CreateAccountBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    login_name: str = Field(min_length=3, max_length=80)
    role: CreateRole
    display_name: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=12, max_length=256)

    @field_validator("login_name")
    @classmethod
    def normalized_login(cls, value: str) -> str:
        return normalize_login_name(value)

    @field_validator("display_name")
    @classmethod
    def normalized_display_name(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("display name is invalid")
        return value


class AccountRequestResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    id: UUID
    login_name: str
    role: RequestedRole
    display_name: str
    status: Literal["PENDING", "CREATED"]
    created_at: datetime
    created_user_id: UUID | None


class AdminAccountRequestResponse(AccountRequestResponse):
    email: str = Field(repr=False)

class LocalActivationBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    user_id: UUID
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$", repr=False)
    password: str = Field(min_length=12, max_length=256, repr=False)


class LocalApprovalMail(BaseModel):
    recipient: str
    subject: str
    body: str
    activation_url: str = Field(repr=False)


class _Request(AccountRequestBody):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: UUID
    created_at: datetime
    created_user_id: UUID | None = None
    invitation: str | None = Field(default=None, repr=False)

    def response(self) -> AdminAccountRequestResponse:
        return AdminAccountRequestResponse(
            id=self.id,
            login_name=self.login_name,
            role=self.role,
            display_name=self.display_name,
            email=self.email,
            status="CREATED" if self.created_user_id is not None else "PENDING",
            created_at=self.created_at,
            created_user_id=self.created_user_id,
        )


_REQUEST_ROWS = TypeAdapter(list[_Request])
_INVITATION_PREFIX = "local-demo-activation:"
_LOCAL_LOGIN_ORIGIN = "http://127.0.0.1:25174"


class _RequestStore:
    def __init__(self, path: Path | None) -> None:
        self._lock = Lock()
        self._path = path
        try:
            rows = _REQUEST_ROWS.validate_json(path.read_bytes()) if path is not None else []
        except FileNotFoundError:
            rows = []
        self._rows = {row.id: row for row in rows}

    def _save(self, row: _Request) -> None:
        rows = {**self._rows, row.id: row}
        if self._path is not None:
            try:
                with tempfile.NamedTemporaryFile(dir=self._path.parent, delete=False) as file:
                    temporary = Path(file.name)
                    try:
                        file.write(_REQUEST_ROWS.dump_json(list(rows.values())))
                        file.flush()
                        os.fsync(file.fileno())
                        file.close()
                        temporary.replace(self._path)
                    finally:
                        temporary.unlink(missing_ok=True)
            except OSError:
                raise HTTPException(status_code=503, detail="Local account storage unavailable") from None
        self._rows = rows

    def create(self, body: AccountRequestBody) -> _Request:
        row = _Request(**body.model_dump(), id=uuid4(), created_at=datetime.now(UTC))
        with self._lock:
            if len(self._rows) >= 500:
                raise HTTPException(status_code=503, detail="Local account request capacity reached")
            self._save(row)
        return row

    def list(self) -> tuple[_Request, ...]:
        with self._lock:
            return tuple(sorted(self._rows.values(), key=lambda row: (row.created_at, str(row.id)), reverse=True))

    def approve(self, request_id: UUID, sessions: sessionmaker[Session]) -> _Request:
        with self._lock:
            row = self._rows.get(request_id)
            if row is None:
                raise HTTPException(status_code=404, detail="Account request not found")
            if row.created_user_id is not None:
                return row
            # Save the invitation first so a retry can reconcile a committed account.
            if row.invitation is None:
                row = row.model_copy(update={"invitation": secrets.token_urlsafe(32)})
                self._save(row)
            _insert_invited_account(sessions, row)
            approved = row.model_copy(update={"created_user_id": row.id})
            self._save(approved)
            return approved

    def mail(self, request_id: UUID) -> LocalApprovalMail:
        with self._lock:
            row = self._rows.get(request_id)
            if row is None or row.created_user_id is None or row.invitation is None:
                raise HTTPException(status_code=404, detail="Local approval email not found")
        return LocalApprovalMail(
            recipient=row.email,
            subject="Foxism: Tài khoản đã được duyệt",
            body=(
                f"Admin Foxism đã duyệt tài khoản {row.login_name} ({row.role}). "
                "Dùng liên kết bên dưới để tự đặt mật khẩu. Liên kết có hiệu lực 24 giờ và chỉ dùng được một lần."
            ),
            activation_url=f"{_LOCAL_LOGIN_ORIGIN}/#/activate-account?user_id={row.id}&token={row.invitation}",
        )

def _admin(principal: AuthenticatedPrincipal) -> None:
    if type(principal) is not AuthenticatedPrincipal or principal.status != "ACTIVE" or principal.role != "ADMIN":
        raise HTTPException(status_code=403, detail="Forbidden")


def _write_account(
    session: Session, user_id: UUID, login_name: str, role: CreateRole, display_name: str, password_hash: str,
    *, invited: bool = False,
) -> None:
    inserted = session.execute(
        text(
            "INSERT INTO users (id, login_name, password_hash, status) "
            "VALUES (:id, :login_name, :password_hash, :status) ON CONFLICT (id) DO NOTHING RETURNING id"
        ),
        {
            "id": user_id, "login_name": login_name, "password_hash": password_hash,
            "status": "DISABLED" if invited else "ACTIVE",
        },
    ).scalar_one_or_none()
    if inserted is None:
        existing = session.execute(
            text("SELECT login_name, status, password_hash FROM users WHERE id = :id"), {"id": user_id},
        ).one()
        if invited and tuple(existing) == (login_name, "DISABLED", password_hash):
            return
        raise HTTPException(status_code=409, detail="Local account already exists")
    session.execute(text("INSERT INTO user_roles (user_id, role_code) VALUES (:user_id, :role)"), {
        "user_id": user_id, "role": role,
    })
    if role == "WORKER":
        worker_id = uuid4()
        session.execute(
            text("INSERT INTO workers (id, user_id, display_name) VALUES (:id, :user_id, :display_name)"),
            {"id": worker_id, "user_id": user_id, "display_name": display_name},
        )
        session.execute(
            text("INSERT INTO worker_reputation_aggregates (worker_id) VALUES (:worker_id)"),
            {"worker_id": worker_id},
        )


def _insert_account(
    sessions: sessionmaker[Session], hasher: ScryptPasswordHasher, body: CreateAccountBody
) -> UUID:
    user_id = uuid4()
    password_hash = hasher.hash_password(body.password)
    try:
        with sessions.begin() as session:
            _write_account(session, user_id, body.login_name, body.role, body.display_name, password_hash)
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Login name is already in use") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Local account creation is unavailable") from None
    return user_id


def _invitation_digest(token: str) -> str:
    return _INVITATION_PREFIX + hashlib.sha256(token.encode("ascii")).hexdigest()


def _insert_invited_account(sessions: sessionmaker[Session], row: _Request) -> None:
    assert row.invitation is not None
    try:
        with sessions.begin() as session:
            _write_account(
                session, row.id, row.login_name, row.role, row.display_name,
                _invitation_digest(row.invitation), invited=True,
            )
    except IntegrityError:
        raise HTTPException(status_code=409, detail="Login name is already in use") from None
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Local account creation is unavailable") from None


def _activate(sessions: sessionmaker[Session], hasher: ScryptPasswordHasher, body: LocalActivationBody) -> None:
    try:
        password_hash = hasher.hash_password(body.password)
    except (UnicodeError, ValueError):
        raise HTTPException(status_code=422, detail="Invalid password") from None
    except PasswordHashingBusy:
        raise HTTPException(status_code=503, detail="Try again shortly") from None
    try:
        with sessions.begin() as session:
            activated = session.execute(
                text(
                    "UPDATE users SET password_hash = :password_hash, status = 'ACTIVE' "
                    "WHERE id = :id AND status = 'DISABLED' AND password_hash = :invitation "
                    "AND created_at + interval '24 hours' > clock_timestamp() RETURNING id"
                ),
                {"id": body.user_id, "password_hash": password_hash, "invitation": _invitation_digest(body.token)},
            ).scalar_one_or_none()
            if activated is None:
                raise HTTPException(status_code=410, detail="Invalid or expired activation link")
    except SQLAlchemyError:
        raise HTTPException(status_code=503, detail="Local activation is unavailable") from None

def create_local_demo_accounts_router(
    *, sessions: sessionmaker[Session], principal_provider: PrincipalProvider, state_path: str | None = None
) -> APIRouter:
    router = APIRouter(prefix="/api/test-profile/account-requests", tags=["local demo account requests"])
    requests = _RequestStore(Path(state_path) if state_path is not None else None)
    hasher = ScryptPasswordHasher()

    @router.post("", response_model=AccountRequestResponse, status_code=201)
    async def request_account(body: AccountRequestBody) -> AccountRequestResponse:
        row = await run_in_threadpool(requests.create, body)
        return row.response()

    @router.get("", response_model=list[AdminAccountRequestResponse])
    def list_requests(
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> list[AdminAccountRequestResponse]:
        _admin(principal)
        return [row.response() for row in requests.list()]

    @router.post("/{request_id}/approve", response_model=AdminAccountRequestResponse)
    async def approve_account(
        request_id: UUID,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> AdminAccountRequestResponse:
        _admin(principal)
        row = await run_in_threadpool(requests.approve, request_id, sessions)
        return row.response()

    @router.get("/{request_id}/email", response_model=LocalApprovalMail)
    def approval_mail(
        request_id: UUID,
        response: Response,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> LocalApprovalMail:
        _admin(principal)
        response.headers["Cache-Control"] = "no-store"
        return requests.mail(request_id)

    @router.post("/activate", status_code=204)
    async def activate_account(request: Request) -> Response:
        # Validate here so FastAPI never echoes the activation token or password on a 422.
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 4096:
                raise HTTPException(status_code=422, detail="Invalid activation request")
            raw.extend(chunk)
        try:
            body = LocalActivationBody.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(status_code=422, detail="Invalid activation request") from None
        await run_in_threadpool(_activate, sessions, hasher, body)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    @router.post("/create", status_code=201)
    async def create_account(
        body: CreateAccountBody,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> dict[str, str]:
        _admin(principal)
        user_id = await run_in_threadpool(_insert_account, sessions, hasher, body)
        return {"user_id": str(user_id), "login_name": body.login_name, "role": body.role}

    return router
