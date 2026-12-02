"""Refused secrets and DSN credentials stay out of Settings diagnostics (TV3-SF-2).

Supported diagnostics: ``errors()``, ``json()``, ``str``, ``repr``, the standard
formatted traceback, error ``ctx`` objects with their cause/context chain, and
startup output. Reading a value out of an explicit ``SecretStr`` carrier, or
dumping live traceback locals, is not a supported diagnostic and is not covered.
All values are synthetic markers.
"""

from __future__ import annotations

import os
import subprocess
import sys
import traceback
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from gpu_marketplace.common.config import Settings

MARK = "SYNTHSF2MARK"
SECRET_FIELDS = ("jwt_secret", "listing_cursor_secret", "jobs_cursor_secret")
VALID_DSN = (
    f"postgresql+psycopg://synthetic:{MARK}%40%3A@db.invalid:5432/app"
    f"?sslmode=require&application_name={MARK}%20x"
)

BAD_SECRETS = {
    "short": f"{MARK}-x",
    "odd-characters": f"{MARK}\x00é ",
    "non-text-list": [MARK],
    "short-bytes": MARK.encode(),
    "invalid-utf8-bytes": MARK.encode() + b"\xff" * 40,
    "lone-surrogate": f"{MARK}\ud800" + "x" * 40,
}

BAD_DSNS = {
    "wrong-driver": f"mysql://u:{MARK}@db.invalid/app",
    "malformed": f"not-a-url-{MARK}",
    "parser-failure": f"postgresql+psycopg://u:{MARK}@db.invalid:{MARK}/app",
    "missing-host": f"postgresql+psycopg:///app?password={MARK}",
    "missing-database": f"postgresql+psycopg://u:{MARK}@db.invalid",
    "percent-encoded": f"mysql://u:%40{MARK}%3A@db.invalid/app?password={MARK}%20",
    "non-text-list": [f"postgresql+psycopg://u:{MARK}@db.invalid/app"],
    "invalid-utf8-bytes": f"postgresql+psycopg://u:{MARK}@h/".encode() + b"\xff",
    "lone-surrogate": f"mysql://u:{MARK}\ud800@db.invalid/app",
}


def _chain(error: BaseException):
    pending, seen = [error], set()
    while pending:
        node = pending.pop()
        if node is None or id(node) in seen:
            continue
        seen.add(id(node))
        yield node
        pending += [node.__cause__, node.__context__]


def _views(error: ValidationError) -> dict[str, str]:
    errors = error.errors()
    chained = list(_chain(error))
    for detail in errors:
        for value in detail.get("ctx", {}).values():
            if isinstance(value, BaseException):
                chained += list(_chain(value))
    return {
        "errors": repr(errors),
        "json": error.json(),
        "str": str(error),
        "repr": repr(error),
        "traceback": "".join(traceback.format_exception(error)),
        "chain": " ".join(
            repr((node.args, getattr(node, "object", None), getattr(node, "doc", None)))
            for node in chained
        ),
    }


def _refused(**values) -> ValidationError:
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **values)
    return caught.value


def _assert_clean(error: ValidationError) -> None:
    leaked = [name for name, text in _views(error).items() if MARK in text]
    assert leaked == []


@pytest.mark.parametrize("kind", list(BAD_SECRETS))
@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_refused_secret_is_absent_from_every_view(field: str, kind: str) -> None:
    error = _refused(**{field: BAD_SECRETS[kind]})
    _assert_clean(error)
    (detail,) = error.errors()
    assert detail["loc"] == (field,)
    expected = "at least 256 bits" if kind in ("short", "odd-characters", "short-bytes") else "text"
    assert expected in detail["msg"]


@pytest.mark.parametrize("kind", list(BAD_DSNS))
def test_refused_database_url_is_absent_from_every_view(kind: str) -> None:
    error = _refused(database_url=BAD_DSNS[kind])
    _assert_clean(error)
    (detail,) = error.errors()
    assert detail["loc"] == ("database_url",)
    assert "database URL" in detail["msg"]


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("wrong-driver", "approved postgresql+psycopg driver"),
        ("malformed", "database URL is invalid"),
        ("parser-failure", "database URL is invalid"),
        ("missing-host", "include a host and database name"),
        ("missing-database", "include a host and database name"),
    ],
)
def test_database_url_keeps_its_fixed_messages(kind: str, message: str) -> None:
    assert message in _refused(database_url=BAD_DSNS[kind]).errors()[0]["msg"]


def test_several_invalid_settings_leak_nothing() -> None:
    error = _refused(
        database_url=BAD_DSNS["wrong-driver"],
        api_port=0,
        **{field: BAD_SECRETS["short"] for field in SECRET_FIELDS},
    )
    _assert_clean(error)
    assert {detail["loc"][0] for detail in error.errors()} == {
        "api_port", "database_url", *SECRET_FIELDS,
    }


@pytest.mark.parametrize("field", (*SECRET_FIELDS, "database_url"))
def test_valid_value_is_not_echoed_when_another_setting_fails(field: str) -> None:
    value = VALID_DSN if field == "database_url" else MARK * 4
    _assert_clean(_refused(api_port=0, **{field: value}))


@pytest.mark.parametrize("wrap", [str, str.encode, lambda t: bytearray(t.encode())],
                         ids=["str", "bytes", "bytearray"])
def test_valid_database_url_round_trips_exactly(wrap) -> None:
    value = Settings(_env_file=None, database_url=wrap(VALID_DSN)).database_url
    assert type(value) is str and value == VALID_DSN


def test_database_url_is_hidden_from_settings_repr_and_str() -> None:
    settings = Settings(_env_file=None, database_url=VALID_DSN)
    assert MARK not in repr(settings) and MARK not in str(settings)
    assert "database_url" not in repr(settings)


def test_default_database_url_is_unchanged() -> None:
    assert Settings.model_fields["database_url"].default == (
        "postgresql+psycopg://gpu_marketplace:local-dev-only-change-me@localhost:5432/gpu_marketplace"
    )


def test_database_url_still_refuses_a_secret_carrier() -> None:
    assert _refused(database_url=SecretStr(VALID_DSN)).errors()[0]["loc"] == ("database_url",)


@pytest.mark.parametrize("wrap", [str, str.encode, lambda t: bytearray(t.encode()), SecretStr],
                         ids=["str", "bytes", "bytearray", "SecretStr"])
@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_valid_secret_round_trips(field: str, wrap) -> None:
    for text in ("v" * 32, "é" * 16, f" {MARK * 3}\x00 "):
        stored = getattr(Settings(_env_file=None, **{field: wrap(text)}), field)
        assert stored.get_secret_value() == text


@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_secret_stays_optional(field: str) -> None:
    assert getattr(Settings(_env_file=None, **{field: None}), field) is None


@pytest.mark.parametrize("module", ["gpu_marketplace.api", "gpu_marketplace.manager"])
@pytest.mark.parametrize("field", (*SECRET_FIELDS, "database_url"))
def test_startup_output_holds_no_refused_value(field: str, module: str, tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GPU_MARKETPLACE_")}
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    env[f"GPU_MARKETPLACE_{field.upper()}"] = (
        BAD_DSNS["wrong-driver"] if field == "database_url" else BAD_SECRETS["short"]
    )
    run = subprocess.run(
        [sys.executable, "-m", module], env=env, cwd=tmp_path,
        capture_output=True, text=True, timeout=60,
    )
    assert run.returncode != 0
    assert "ValidationError" in run.stderr and field in run.stderr
    assert MARK not in run.stdout + run.stderr
