"""TV3-P2C-09: Simulator -> API callback service-token configuration and dependency.

Pure API-level tests: no database, no route of the real application and no body read.
They are NOT PostgreSQL evidence and do not exercise the callback route (P2C-10).
"""

from __future__ import annotations

import base64
import logging
import traceback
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


# ------------------------------------------- startup diagnostics (TV1 C-R01)


def _malformed(kind: str) -> str:
    """A refused value that is recognisable if any diagnostic repeats it."""
    if kind == "short":
        return "Zq7SecretShort0123456789"
    if kind == "long":
        return "Zq7SecretLong" + "k" * 90
    if kind == "strange-characters":
        return "Zq7Secret+/=!*()<>{}" + "m" * 22
    return _noncanonical_with_dirty_trailing_bits()


MALFORMED_KINDS = ["short", "long", "strange-characters", "dirty-trailing-bits"]


def _renderings(error: ValidationError) -> dict[str, str]:
    return {
        "str": str(error),
        "repr": repr(error),
        "errors": repr(error.errors()),
        "json": error.json(),
        "traceback": "".join(traceback.format_exception(error)),
    }


@pytest.mark.parametrize("source", ["environment", "dotenv-file"])
@pytest.mark.parametrize("kind", MALFORMED_KINDS)
def test_settings_diagnostics_never_repeat_a_refused_secret(
    kind, source, tmp_path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    secret = _malformed(kind)
    env_file = None
    if source == "environment":
        monkeypatch.setenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", secret)
    else:
        monkeypatch.delenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", raising=False)
        env_file = tmp_path / ".env"
        env_file.write_text(
            f'GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN="{secret}"\n'
            if kind != "strange-characters"
            else f"GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN={secret}\n",
            encoding="utf-8",
        )
    with caplog.at_level(logging.DEBUG), pytest.raises(ValidationError) as caught:
        Settings(_env_file=env_file)
    # The operator still learns which setting is wrong and why.
    (detail,) = caught.value.errors()
    assert detail["loc"] == ("simulator_callback_token",)
    assert "canonical" in detail["msg"]
    marker = secret[:12]
    for name, text in _renderings(caught.value).items():
        assert marker not in text, name
    assert marker not in caplog.text


@pytest.mark.parametrize("kind", MALFORMED_KINDS)
def test_api_startup_with_a_refused_secret_emits_nothing_secret(
    kind, tmp_path, monkeypatch: pytest.MonkeyPatch, caplog, capsys
) -> None:
    from gpu_marketplace.api import __main__ as api_main

    secret = _malformed(kind)
    monkeypatch.chdir(tmp_path)  # no developer .env file takes part
    monkeypatch.setenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", secret)
    monkeypatch.setattr(api_main.uvicorn, "run", lambda *a, **k: pytest.fail("server started"))
    with caplog.at_level(logging.DEBUG), pytest.raises(ValidationError) as caught:
        api_main.main()
    captured = capsys.readouterr()
    emitted = [caplog.text, captured.out, captured.err, *_renderings(caught.value).values()]
    assert all(secret[:12] not in text for text in emitted)


def test_a_refused_secret_stays_hidden_when_another_setting_is_also_wrong(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = _malformed("short")
    monkeypatch.setenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", secret)
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, api_port=70000)
    assert {error["loc"][0] for error in caught.value.errors()} == {
        "api_port",
        "simulator_callback_token",
    }
    assert all(secret[:12] not in text for text in _renderings(caught.value).values())


@pytest.mark.parametrize("value", [b"Zq7SecretBytes-0123456789", 70123456789012345])
def test_a_non_text_value_is_refused_without_being_repeated(value) -> None:
    with pytest.raises(ValidationError) as caught:
        settings_with(value)
    marker = "Zq7SecretBytes" if isinstance(value, bytes) else str(value)
    assert all(marker not in text for text in _renderings(caught.value).values())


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


# --------------------------------------- isolated guard contract (TV1 C-R02)
#
# These pin behaviour that already held before the remediation.


def _request_whose_body_must_not_be_read(*authorization: str) -> Request:
    async def receive() -> dict[str, object]:
        raise AssertionError("the guard read the request body")

    headers = [(b"authorization", value.encode("ascii")) for value in authorization]
    return Request({"type": "http", "headers": headers}, receive)


def test_distinct_provisioning_refuses_the_other_direction_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    callback, dispatch = new_service_token(), new_service_token()
    assert callback != dispatch
    monkeypatch.setenv("GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN", callback)
    guard_token = Settings(_env_file=None).simulator_callback_token

    accepted = _request_whose_body_must_not_be_read(f"Bearer {callback}")
    assert check_callback_token(accepted, guard_token) is None
    refused = check_callback_token(
        _request_whose_body_must_not_be_read(f"Bearer {dispatch}"), guard_token
    )
    assert refused is not None
    assert (refused.status_code, refused.code) == (401, "UNAUTHENTICATED")


@pytest.mark.parametrize(
    "authorization",
    [
        pytest.param(lambda good, other: [], id="missing"),
        pytest.param(lambda good, other: [f"Bearer {good}", f"Bearer {other}"], id="good-then-bad"),
        pytest.param(lambda good, other: [f"Bearer {other}", f"Bearer {good}"], id="bad-then-good"),
        pytest.param(lambda good, other: [f"Bearer {good}, Bearer {good}"], id="comma-joined"),
        pytest.param(lambda good, other: [f"Bearer	{good}"], id="tab-separator"),
        pytest.param(lambda good, other: ["Bearer " + "A" * 4096], id="oversized"),
    ],
)
def test_malformed_or_repeated_credentials_are_401_without_reading_the_body(authorization) -> None:
    good, other = new_service_token(), new_service_token()
    request = _request_whose_body_must_not_be_read(*authorization(good, other))
    failure = check_callback_token(request, SecretStr(good))
    assert failure is not None
    assert (failure.status_code, failure.code) == (401, "UNAUTHENTICATED")


def test_unprovisioned_is_503_not_401_and_does_not_read_the_body() -> None:
    request = _request_whose_body_must_not_be_read("Bearer " + new_service_token())
    failure = check_callback_token(request, None)
    assert failure is not None
    assert (failure.status_code, failure.code) == (503, "DEPENDENCY_UNAVAILABLE")


def test_matrix_helper_declares_the_expected_case_ids() -> None:
    token = new_service_token()
    ids = [case.case_id for case in service_token_cases(token, new_service_token(), USER_JWT)]
    assert len(ids) == len(set(ids))
    for required in ("correct", "wrong-token", "missing-header", "user-jwt", "opposite-direction-token"):
        assert required in ids
    assert isinstance(service_token_cases(token, token, USER_JWT)[0], AuthCase)
