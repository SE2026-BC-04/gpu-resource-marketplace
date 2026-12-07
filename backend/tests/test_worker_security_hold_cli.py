"""``set-hold`` of the provisioning CLI. The writer itself is covered separately."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from gpu_marketplace.key_provisioning import __main__ as cli
from gpu_marketplace.key_provisioning.security_hold import (
    PROVISION_LOGIN,
    SecurityHoldResult,
)
from gpu_marketplace.key_provisioning.service import KeyLifecycleError

AT = datetime(2026, 12, 5, tzinfo=UTC)
ROLE = PROVISION_LOGIN
URL = "postgresql+psycopg://u:SECRET-SENTINEL@h/d"


@pytest.mark.parametrize(
    ("error", "exit_code", "label"),
    [
        (None, 0, ""),
        # known refusals: this call committed nothing and the state or the reason is known
        ("STALE_VERSION", 1, "REFUSED"),
        ("WORKER_NOT_FOUND", 1, "REFUSED"),
        ("IDENTITY_NOT_ALLOWED", 1, "REFUSED"),
        ("DATABASE_UNAVAILABLE", 1, "REFUSED"),
        ("HOLD_NOT_COMMITTED", 1, "REFUSED"),
        # unresolved: do not repeat before reading the Worker
        ("COMMIT_OUTCOME_UNKNOWN", 3, "UNKNOWN"),
        ("HOLD_STATE_UNKNOWN", 3, "UNKNOWN"),
        # unexpected after a lost COMMIT: stop and escalate, never an ordinary refusal
        ("UNEXPECTED_HOLD_STATE", 4, "ESCALATE"),
    ],
)
def test_set_hold_command(monkeypatch, capsys, error, exit_code, label) -> None:
    worker_id, calls = uuid4(), []

    class Writer:
        def __init__(self, connect, **settings):
            calls.append(settings)

        def set_hold(self, requested, *, expected_version):
            calls.append((requested, expected_version))
            if error:
                raise KeyLifecycleError(error)
            return SecurityHoldResult("HELD", requested, 1, AT)

    monkeypatch.setattr(cli, "WorkerSecurityHoldV1", Writer)
    monkeypatch.setattr(cli, "open_database", lambda url: None)

    code = cli.main(
        ["set-hold", "--worker-id", str(worker_id), "--expected-version", "0",
         "--database-url", URL, "--expected-db-role", ROLE,
         "--lock-timeout-ms", "11", "--statement-timeout-ms", "13"],
        env={},
    )
    out = capsys.readouterr()

    assert code == exit_code and "SECRET-SENTINEL" not in out.out + out.err
    assert calls == [
        {"expected_db_role": ROLE, "lock_timeout_ms": 11, "statement_timeout_ms": 13},
        (worker_id, 0),
    ]
    if error is None:
        assert json.loads(out.out) == {
            "outcome": "HELD", "worker_id": str(worker_id), "security_hold_version": 1,
            "security_hold_at": AT.isoformat(), "reconciled": False,
        }
    else:
        assert out.err.startswith(f"{label}: {error}") and not out.out
