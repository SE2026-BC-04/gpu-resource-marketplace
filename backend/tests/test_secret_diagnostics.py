"""Refused secrets and DSN credentials stay out of Settings diagnostics (TV3-SF-2).

Supported diagnostics: ``errors()``, ``json()``, ``str``, ``repr``, the standard
formatted traceback, error ``ctx`` objects with their cause/context chain, and
startup output. Reading a value out of an explicit ``SecretStr`` carrier, or
dumping live traceback locals, is not a supported diagnostic and is not covered.
All values are synthetic markers.
"""

from __future__ import annotations

import collections
import os
import subprocess
import sys
import traceback
import types
from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.engine import make_url

from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.database import create_engine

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


# --- targeted verification (DEC-P2C-SF2-01) ------------------------------------------

NON_DICT_MAPPINGS = {
    "mappingproxy": types.MappingProxyType,
    "userdict": collections.UserDict,
}


@pytest.mark.parametrize("wrap", list(NON_DICT_MAPPINGS))
@pytest.mark.parametrize("field", (*SECRET_FIELDS, "database_url"))
def test_non_dict_mapping_is_validated_and_masked(field: str, wrap: str) -> None:
    value = BAD_DSNS["wrong-driver"] if field == "database_url" else BAD_SECRETS["short"]
    with pytest.raises(ValidationError) as caught:
        Settings.model_validate(NON_DICT_MAPPINGS[wrap]({field: value}))
    assert caught.value.errors()[0]["loc"] == (field,)
    _assert_clean(caught.value)


def test_attribute_input_still_validates_the_database_url() -> None:
    source = types.SimpleNamespace(database_url=BAD_DSNS["wrong-driver"])
    with pytest.raises(ValidationError, match="approved postgresql"):
        Settings.model_validate(source, from_attributes=True)


@pytest.mark.parametrize("inner", [[MARK], MARK.encode() * 4, 5], ids=["list", "bytes", "int"])
@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_secret_carrier_with_non_text_content_fails_closed_on_its_field(field, inner) -> None:
    error = _refused(**{field: SecretStr(inner)})
    assert error.errors()[0]["loc"] == (field,)
    _assert_clean(error)


@pytest.mark.parametrize("text", [f"{MARK}", f"{MARK}\ud800" + "x" * 40], ids=["short", "surrogate"])
@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_refused_secret_carrier_is_absent_from_every_view(field: str, text: str) -> None:
    _assert_clean(_refused(**{field: SecretStr(text)}))


@pytest.mark.parametrize(
    "value",
    [None, 5, True, {MARK: 1}, bytearray(MARK.encode() + b"\xff"), bytearray(MARK.encode())],
    ids=["none", "int", "bool", "dict", "bad-bytearray", "short-bytearray"],
)
def test_more_non_text_database_urls_are_refused_cleanly(value) -> None:
    error = _refused(database_url=value)
    assert error.errors()[0]["loc"] == ("database_url",)
    _assert_clean(error)


@pytest.mark.parametrize("wrap", [str, str.encode, lambda t: bytearray(t.encode()), SecretStr],
                         ids=["str", "bytes", "bytearray", "SecretStr"])
@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_minimum_length_is_counted_in_utf8_bytes(field: str, wrap) -> None:
    for refused in ("v" * 31, "é" * 15 + "v"):
        assert "at least 256 bits" in _refused(**{field: wrap(refused)}).errors()[0]["msg"]
    for accepted in ("v" * 32, "€" * 11):
        Settings(_env_file=None, **{field: wrap(accepted)})


@pytest.mark.parametrize("value", [MARK.encode(), [MARK], 5], ids=["bytes", "list", "int"])
def test_callback_token_still_refuses_non_text(value) -> None:
    error = _refused(simulator_callback_token=value)
    assert error.errors()[0]["loc"] == ("simulator_callback_token",)
    assert "canonical" in error.errors()[0]["msg"]
    _assert_clean(error)


@pytest.mark.parametrize("field", (*SECRET_FIELDS, "database_url"))
def test_refused_value_from_an_env_file_is_absent_from_every_view(field, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(f"GPU_MARKETPLACE_{field.upper()}", raising=False)
    value = BAD_DSNS["wrong-driver"] if field == "database_url" else f"{MARK}-x"
    env_file = tmp_path / ".env"
    env_file.write_text(f"GPU_MARKETPLACE_{field.upper()}={value}\n", encoding="utf-8")
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=env_file)
    assert caught.value.errors()[0]["loc"] == (field,)
    _assert_clean(caught.value)


@pytest.mark.parametrize(
    "dsn",
    [
        "postgresql+psycopg://api_role:p%40ss%2Fword@db.invalid:6543/app?sslmode=require",
        "postgresql+psycopg://manager_role:s%3Acret@[2001:db8::1]:5432/app?sslmode=verify-full",
    ],
    ids=["percent-encoded", "ipv6"],
)
def test_engine_receives_the_configured_url_and_role(dsn: str) -> None:
    configured = Settings(_env_file=None, database_url=dsn).database_url
    engine = create_engine(configured)
    try:
        assert configured == dsn
        assert engine.url == make_url(dsn)
        assert engine.url.username in ("api_role", "manager_role")
    finally:
        engine.dispose()


# --- SF2-R02: attribute input (``from_attributes=True``) --------------------------------
#
# Outside the supported ``Settings`` input boundary: the model does not enable
# ``from_attributes`` and no caller in the repository passes an object. The values
# are still refused on their field, but the raw input is not masked.

ATTRIBUTE_INPUTS = {
    "database_url": BAD_DSNS["wrong-driver"],
    **{field: BAD_SECRETS["short"] for field in SECRET_FIELDS},
    "simulator_callback_token": f"{MARK}-x",
}


def _refused_from_attributes(field: str) -> ValidationError:
    source = types.SimpleNamespace(**{field: ATTRIBUTE_INPUTS[field]})
    with pytest.raises(ValidationError) as caught:
        Settings.model_validate(source, from_attributes=True)
    return caught.value


def test_settings_does_not_enable_attribute_input() -> None:
    assert not Settings.model_config.get("from_attributes")


@pytest.mark.parametrize("field", list(ATTRIBUTE_INPUTS))
def test_attribute_input_is_still_refused_on_its_field(field: str) -> None:
    assert _refused_from_attributes(field).errors()[0]["loc"] == (field,)


@pytest.mark.xfail(strict=True, reason="SF2-R02 limitation: attribute input is not masked")
@pytest.mark.parametrize("field", list(ATTRIBUTE_INPUTS))
def test_attribute_input_is_absent_from_every_view(field: str) -> None:
    _assert_clean(_refused_from_attributes(field))
