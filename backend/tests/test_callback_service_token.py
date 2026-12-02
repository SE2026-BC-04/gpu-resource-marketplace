"""TV3-P2C-09: Simulator -> API callback service-token configuration and dependency.

Pure API-level tests: no database, no route of the real application and no body read.
They are NOT PostgreSQL evidence and do not exercise the callback route (P2C-10).
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from gpu_marketplace.common.config import Settings
from gpu_marketplace.internal_auth.callback_token import (
    check_callback_token,
    create_callback_token_dependency,
)
from service_token_fixtures import AuthCase, new_service_token, service_token_cases

USER_JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"
UNREAD_BODY = b'{"not":"read"}'


def settings_with(value: object) -> Settings:
    return Settings(_env_file=None, simulator_callback_token=value)  # type: ignore[arg-type]


# ---------------------------------------------------------------- configuration


def test_token_defaults_to_none_and_is_hidden_from_repr() -> None:
    settings = Settings(_env_file=None)
    assert settings.simulator_callback_token is None
    token = new_service_token()
    shown = repr(settings_with(token))
    assert token not in shown and token not in str(settings_with(token))


def test_canonical_token_is_accepted() -> None:
    token = new_service_token()
    settings = settings_with(token)
    assert settings.simulator_callback_token is not None
    assert settings.simulator_callback_token.get_secret_value() == token


def test_token_is_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    token = new_service_token()
    monkeypatch.setenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", token)
    settings = Settings(_env_file=None)
    assert settings.simulator_callback_token is not None
    assert settings.simulator_callback_token.get_secret_value() == token


def _noncanonical_with_dirty_trailing_bits() -> str:
    """43 valid base64url characters whose last symbol carries nonzero padding bits."""
    good = new_service_token()
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    last = good[-1]
    # A canonical 32-byte value ends in a symbol whose low 2 bits are zero.
    assert alphabet.index(last) % 4 == 0
    return good[:-1] + alphabet[alphabet.index(last) + 1]


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(lambda: new_service_token()[:-1], id="42-chars"),
        pytest.param(lambda: new_service_token() + "A", id="44-chars"),
        pytest.param(lambda: new_service_token() + "=", id="padded"),
        pytest.param(lambda: "+" + new_service_token()[1:], id="plus-not-base64url"),
        pytest.param(lambda: "/" + new_service_token()[1:], id="slash-not-base64url"),
        pytest.param(lambda: " " + new_service_token()[1:], id="space"),
        pytest.param(lambda: "é" + new_service_token()[1:], id="non-ascii"),
        pytest.param(_noncanonical_with_dirty_trailing_bits, id="non-canonical-trailing-bits"),
        pytest.param(
            lambda: base64.urlsafe_b64encode(b"\x01" * 31).rstrip(b"=").decode(), id="31-bytes"
        ),
        pytest.param(lambda: "", id="empty"),
    ],
)
def test_invalid_token_is_rejected_without_echoing_the_value(bad) -> None:
    value = bad()
    with pytest.raises(ValidationError) as error:
        settings_with(value)
    text = str(error.value)
    assert "canonical" in text
    if value:
        assert value not in text


# ------------------------------------------------------------------- dependency


def build_app(token: SecretStr | None) -> tuple[FastAPI, list[str]]:
    guard = create_callback_token_dependency(token)
    app = FastAPI()
    reached: list[str] = []

    @app.post("/probe", dependencies=[Depends(guard)])
    def probe() -> dict[str, str]:
        reached.append("handler")
        return {"ok": "yes"}

    return app, reached


def test_matrix_accepts_only_the_correct_token() -> None:
    token = new_service_token()
    app, reached = build_app(SecretStr(token))
    client = TestClient(app)
    cases = service_token_cases(token, new_service_token(), USER_JWT)
    assert sum(case.accepted for case in cases) == 2
    for case in cases:
        reached.clear()
        response = client.post("/probe", headers=case.headers, content=UNREAD_BODY)
        if case.accepted:
            assert response.status_code == 200, case.case_id
            assert reached == ["handler"], case.case_id
        else:
            assert response.status_code == 401, case.case_id
            assert reached == [], case.case_id
            assert response.headers["www-authenticate"] == "Bearer", case.case_id


def test_every_rejection_has_the_same_response() -> None:
    token = new_service_token()
    app, _ = build_app(SecretStr(token))
    client = TestClient(app)
    rejected = [
        case
        for case in service_token_cases(token, new_service_token(), USER_JWT)
        if not case.accepted
    ]
    observed = set()
    for case in rejected:
        response = client.post("/probe", headers=case.headers)
        observed.add((response.status_code, response.content, response.headers["www-authenticate"]))
    assert len(observed) == 1
    (status, body, challenge), = observed
    assert status == 401 and challenge == "Bearer"
    assert token.encode() not in body


def test_duplicate_authorization_headers_are_rejected() -> None:
    token = new_service_token()
    app, reached = build_app(SecretStr(token))
    client = TestClient(app)
    response = client.post(
        "/probe",
        headers=[("Authorization", f"Bearer {token}"), ("Authorization", f"Bearer {token}")],
    )
    assert response.status_code == 401 and reached == []


@pytest.mark.parametrize("unset", [None, SecretStr("")], ids=["none", "empty"])
def test_unprovisioned_token_is_503_for_every_request(unset, caplog) -> None:
    app, reached = build_app(unset)
    client = TestClient(app)
    supplied = new_service_token()
    with caplog.at_level(logging.DEBUG):
        for headers in ({}, {"Authorization": f"Bearer {supplied}"}, {"Authorization": "Bearer "}):
            response = client.post("/probe", headers=headers)
            assert response.status_code == 503
            assert response.json()["detail"]["code"] == "DEPENDENCY_UNAVAILABLE"
            assert "www-authenticate" not in response.headers
    assert reached == []
    assert supplied not in caplog.text
    assert "callback_token_not_configured" in caplog.text


def test_wrong_credential_is_401_unauthenticated_when_configured() -> None:
    app, reached = build_app(SecretStr(new_service_token()))
    response = TestClient(app).post(
        "/probe", headers={"Authorization": f"Bearer {new_service_token()}"}
    )
    assert response.status_code == 401 and reached == []
    assert response.json()["detail"]["code"] == "UNAUTHENTICATED"
    assert response.headers["www-authenticate"] == "Bearer"


def test_check_function_reports_the_same_outcomes_without_raising() -> None:
    token = new_service_token()

    def request_with(*values: str) -> Request:
        headers = [(b"authorization", value.encode("ascii")) for value in values]
        return Request({"type": "http", "headers": headers})

    assert check_callback_token(request_with(f"Bearer {token}"), SecretStr(token)) is None
    for bad in (request_with(), request_with(f"Bearer {new_service_token()}")):
        failure = check_callback_token(bad, SecretStr(token))
        assert failure is not None
        assert (failure.status_code, failure.code) == (401, "UNAUTHENTICATED")
        assert failure.headers == {"WWW-Authenticate": "Bearer"}
        assert token not in repr(failure)
    unset = check_callback_token(request_with(f"Bearer {token}"), None)
    assert unset is not None
    assert (unset.status_code, unset.code, unset.headers) == (503, "DEPENDENCY_UNAVAILABLE", {})
    assert token not in repr(unset)


def test_logs_never_contain_token_or_header(caplog) -> None:
    token = new_service_token()
    other = new_service_token()
    app, _ = build_app(SecretStr(token))
    client = TestClient(app)
    with caplog.at_level(logging.DEBUG):
        client.post("/probe", headers={"Authorization": f"Bearer {other}"})
        client.post("/probe", headers={"Authorization": f"Bearer {token}"})
        client.post("/probe", headers={"Authorization": f"Bearer  {token}"})
    for secret in (token, other, f"Bearer {token}", f"Bearer {other}"):
        assert secret not in caplog.text


def test_dependency_does_not_read_the_request_body() -> None:
    token = new_service_token()
    guard = create_callback_token_dependency(SecretStr(token))
    app = FastAPI()
    seen: dict[str, bool] = {}

    @app.post("/probe")
    async def probe(request: Request, _: None = Depends(guard)) -> dict[str, bool]:
        # If the guard had consumed the stream, the cached body would already exist.
        seen["body_cached_before_handler"] = hasattr(request, "_body")
        return {"ok": True}

    response = TestClient(app).post(
        "/probe", headers={"Authorization": f"Bearer {token}"}, content=UNREAD_BODY
    )
    assert response.status_code == 200
    assert seen["body_cached_before_handler"] is False


def test_rejection_happens_before_an_invalid_body_is_looked_at() -> None:
    token = new_service_token()
    app, reached = build_app(SecretStr(token))
    response = TestClient(app).post("/probe", content=b"\xff\xfe not json at all")
    assert response.status_code == 401 and reached == []


def test_dependency_creates_no_database_session(monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy import orm

    created: list[str] = []
    original_init = orm.Session.__init__

    def tracking_init(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        created.append("session")
        original_init(self, *args, **kwargs)

    monkeypatch.setattr(orm.Session, "__init__", tracking_init)
    token = new_service_token()
    app, _ = build_app(SecretStr(token))
    client = TestClient(app)
    client.post("/probe", headers={"Authorization": f"Bearer {token}"})
    client.post("/probe", headers={"Authorization": "Bearer nope"})
    assert created == []


def test_module_imports_no_database_code() -> None:
    import importlib

    module = importlib.import_module("gpu_marketplace.internal_auth.callback_token")
    text = Path(module.__file__ or "").read_text(encoding="utf-8")
    # Purpose separation: no database, no user-JWT code and no body access.
    for forbidden in (
        "sqlalchemy",
        "psycopg",
        "repositories",
        "gpu_marketplace.identity",
        ".body(",
        ".stream(",
        ".json(",
    ):
        assert forbidden not in text, forbidden


def test_matrix_helper_declares_the_expected_case_ids() -> None:
    token = new_service_token()
    ids = [case.case_id for case in service_token_cases(token, new_service_token(), USER_JWT)]
    assert len(ids) == len(set(ids))
    for required in ("correct", "wrong-token", "missing-header", "user-jwt", "opposite-direction-token"):
        assert required in ids
    assert isinstance(service_token_cases(token, token, USER_JWT)[0], AuthCase)
