import json

import pytest

from gpu_marketplace.api.disposable_callback_profile import (
    DisposableCallbackProfileError,
    load_disposable_callback_profile,
)


VALID = {
    "profile": "TEST_PROFILE",
    "callback": {
        "max_bytes": 16384,
        "max_depth": 8,
        "lock_timeout_ms": 1000,
        "statement_timeout_ms": 5000,
        "max_in_flight": 4,
        "shutdown_timeout_seconds": 10.0,
    },
}


def _write(tmp_path, value: object) -> str:
    path = tmp_path / "callback.test-profile.json"
    path.write_text(json.dumps(value, allow_nan=True), encoding="utf-8")
    return str(path)


def test_loads_exact_disposable_callback_profile(tmp_path) -> None:
    profile = load_disposable_callback_profile(_write(tmp_path, VALID))
    assert profile.max_bytes == 16384
    assert profile.lock_timeout_ms == 1000
    assert profile.shutdown_timeout_seconds == 10.0


@pytest.mark.parametrize(
    "mutate",
    [
        lambda value: value.pop("profile"),
        lambda value: value.update(extra=True),
        lambda value: value.update(profile="APPROVED_PRODUCTION"),
        lambda value: value["callback"].update(extra=1),
        lambda value: value["callback"].update(max_depth=True),
        lambda value: value["callback"].update(max_bytes=0),
        lambda value: value["callback"].update(shutdown_timeout_seconds=float("nan")),
        lambda value: value["callback"].update(shutdown_timeout_seconds=float("inf")),
        lambda value: value["callback"].update(lock_timeout_ms=5000),
    ],
)
def test_rejects_incomplete_or_unsafe_callback_profile(tmp_path, mutate) -> None:
    value = json.loads(json.dumps(VALID))
    mutate(value)
    with pytest.raises(DisposableCallbackProfileError):
        load_disposable_callback_profile(_write(tmp_path, value))


def test_rejects_duplicate_json_members_without_exposing_payload(tmp_path) -> None:
    path = tmp_path / "duplicate.json"
    path.write_text(
        '{"profile":"TEST_PROFILE","profile":"APPROVED_PRODUCTION",'
        '"callback":{}}',
        encoding="utf-8",
    )
    with pytest.raises(DisposableCallbackProfileError) as caught:
        load_disposable_callback_profile(path)
    assert str(caught.value) == "Invalid explicit API callback TEST_PROFILE"
