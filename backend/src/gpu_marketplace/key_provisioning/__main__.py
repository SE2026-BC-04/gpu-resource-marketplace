"""Operator CLI: ``python -m gpu_marketplace.key_provisioning register|rotate|retire|set-hold``.

``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01`` KL-D03. Takes public material only. The database URL
comes from ``--database-url`` or ``GPU_MARKETPLACE_PROVISIONING_DATABASE_URL`` (prefer the
variable: arguments are visible in process listings); there is no default and the API,
Manager and migration settings are never read. The writer accepts the login
``gpm_provision_app`` with exactly its group (see ``service``); every other login is refused. The expected
provisioning role is required (``--expected-db-role`` or
``GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE``, no default); the writer connection must be
exactly that role. Publish a signer bundle only after exit code 0.

Exit codes: 0 done, 1 refused with nothing committed by this call (or unexpected failure),
2 invalid invocation, 3 COMMIT outcome unknown (do not publish; do not mint a new key;
run the same command again with the same ``key_id``).

``set-hold`` only sets the incident hold (see ``security_hold``); nothing clears it. Its exit
codes separate three kinds of result. Exit 1 ``REFUSED``: this call committed nothing and the
reason is known (including ``HOLD_NOT_COMMITTED``, where a read-back showed no hold). Exit 3
``UNKNOWN``: unresolved, either the COMMIT answer was lost and no read-back settled it, or a
failure before COMMIT was followed by no readable state (``HOLD_STATE_UNKNOWN``); read the Worker
before repeating, and do not claim the hold is active. Exit 4 ``ESCALATE`` (``UNEXPECTED_HOLD_STATE``):
the read-back after a lost COMMIT showed a state this call cannot explain; stop and escalate to TV1,
never repeat. Codes are fixed words; nothing else is printed.

An unexpected failure (``ERROR``) proves nothing about the database: check before retrying.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from gpu_marketplace.key_provisioning.security_hold import WorkerSecurityHoldV1
from gpu_marketplace.key_provisioning.service import (
    KeyLifecycleError,
    KeyMaterialV1,
    WorkerKeyLifecycleV1,
    admit,
)
from gpu_marketplace.result_verification.verifier_v1 import PublicKeyNotAdmissibleError

DATABASE_URL_VARIABLE = "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL"
EXPECTED_ROLE_VARIABLE = "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE"
# Not a known refusal: the outcome is unresolved (3), or the state is one this call cannot explain (4).
_UNRESOLVED = frozenset({"COMMIT_OUTCOME_UNKNOWN", "HOLD_STATE_UNKNOWN"})
_ESCALATE = frozenset({"UNEXPECTED_HOLD_STATE"})
_MATERIAL_MEMBERS = ("worker_id", "key_id", "public_key", "self_check_signature")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
class _InvalidInput(Exception):
    pass


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # argparse would echo the offending value
        self.exit(2, f"{self.prog}: ERROR: INVALID_ARGUMENTS (see --help)\n")


def _positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise ValueError
    return number


def _parser() -> _Parser:
    parser = _Parser(
        prog="python -m gpu_marketplace.key_provisioning",
        description="Provision Worker public signing keys. Private keys are never accepted.",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, summary in (
        ("register", "register the first key of a Worker with no active key"),
        ("rotate", "register K2 while exactly --old-key-id is active"),
        ("retire", "set retired_at; with --keep-key-id, finish a rotation"),
        ("set-hold", "set the incident hold of a Worker; it cannot be cleared here"),
    ):
        command = commands.add_parser(name, help=summary, description=summary, allow_abbrev=False)
        command.add_argument("--database-url", help=f"or set {DATABASE_URL_VARIABLE}")
        command.add_argument(
            "--expected-db-role", help=f"required; or set {EXPECTED_ROLE_VARIABLE}"
        )
        command.add_argument("--lock-timeout-ms", type=_positive, required=True)
        command.add_argument("--statement-timeout-ms", type=_positive, required=True)
        if name == "set-hold":
            command.add_argument("--worker-id", type=UUID, required=True)
            command.add_argument("--expected-version", type=int, choices=range(2**31), metavar="N", required=True)
            continue
        if name == "retire":
            command.add_argument("--worker-id", type=UUID, required=True)
            command.add_argument("--key-id", type=UUID, required=True)
            command.add_argument("--keep-key-id", type=UUID)
            command.add_argument("--signer-self-check-passed", action="store_true")
            continue
        if name == "rotate":
            command.add_argument("--old-key-id", type=UUID, required=True)
        command.add_argument("--bundle", help=f"public JSON file with exactly {', '.join(_MATERIAL_MEMBERS)}")
        command.add_argument("--worker-id")
        command.add_argument("--key-id")
        command.add_argument("--public-key", help="base64url without padding; use --public-key=VALUE")
        command.add_argument("--self-check-signature", help="base64url without padding; use =VALUE")
    return parser


def _unique_members(pairs: list) -> dict:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise _InvalidInput
    return members


def _decode(value: str) -> bytes:
    if not _BASE64URL.fullmatch(value):
        raise _InvalidInput
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii") != value:
        raise _InvalidInput
    return raw


def _material(args: argparse.Namespace) -> KeyMaterialV1:
    direct = {name: getattr(args, name) for name in _MATERIAL_MEMBERS}
    try:
        if args.bundle is None:
            members = direct
        else:
            if any(value is not None for value in direct.values()):
                raise _InvalidInput
            members = json.loads(Path(args.bundle).read_text("utf-8"), object_pairs_hook=_unique_members)
        if type(members) is not dict or set(members) != set(_MATERIAL_MEMBERS):
            raise _InvalidInput
        if any(type(value) is not str for value in members.values()):
            raise _InvalidInput
        return KeyMaterialV1(
            worker_id=UUID(members["worker_id"]),
            key_id=UUID(members["key_id"]),
            public_key_raw=_decode(members["public_key"]),
            self_check_signature=_decode(members["self_check_signature"]),
        )
    except (OSError, ValueError) as error:  # ValueError covers bad JSON, UTF-8, base64 and UUID
        raise _InvalidInput from error


def open_database(url: str) -> Callable[[], Any]:
    return create_engine(url, poolclass=NullPool, hide_parameters=True).connect


def _fail(code: int, label: str, reason: str) -> int:
    print(f"{label}: {reason}", file=sys.stderr)
    return code


def _run(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    try:
        material = _material(args) if args.command in ("register", "rotate") else None
    except _InvalidInput:
        return _fail(2, "ERROR", "INVALID_INPUT")
    url = args.database_url or env.get(DATABASE_URL_VARIABLE)
    if not url:
        return _fail(2, "ERROR", "DATABASE_URL_REQUIRED")
    if not url.startswith("postgresql+psycopg://"):
        return _fail(2, "ERROR", "INVALID_INPUT")
    expected_role = args.expected_db_role or env.get(EXPECTED_ROLE_VARIABLE)
    if not expected_role:
        return _fail(2, "ERROR", "EXPECTED_ROLE_REQUIRED")
    if material is not None:
        admit(material)  # an inadmissible key never opens a connection
    if args.command == "set-hold":
        held = WorkerSecurityHoldV1(
            open_database(url),
            expected_db_role=expected_role,
            lock_timeout_ms=args.lock_timeout_ms,
            statement_timeout_ms=args.statement_timeout_ms,
        ).set_hold(args.worker_id, expected_version=args.expected_version)
        print(json.dumps({
            "outcome": held.outcome,
            "worker_id": str(held.worker_id),
            "security_hold_version": held.version,
            "security_hold_at": held.held_at.isoformat(),
            "reconciled": held.reconciled,
        }))
        return 0
    service = WorkerKeyLifecycleV1(
        open_database(url),
        expected_db_role=expected_role,
        lock_timeout_ms=args.lock_timeout_ms,
        statement_timeout_ms=args.statement_timeout_ms,
    )
    if args.command == "register":
        result = service.register(material)
    elif args.command == "rotate":
        result = service.rotate(material, expected_active_key_id=args.old_key_id)
    elif args.keep_key_id is None:
        result = service.retire(args.worker_id, args.key_id)
    else:
        result = service.complete_rotation(
            args.worker_id, args.key_id,
            keep_key_id=args.keep_key_id, signer_self_check_passed=args.signer_self_check_passed,
        )
    print(json.dumps({
        "outcome": result.outcome,
        "worker_id": str(result.worker_id),
        "key_id": str(result.key_id),
        "reconciled": result.reconciled,
    }))
    return 0


def main(argv: list[str] | None = None, *, env: Mapping[str, str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args, os.environ if env is None else env)
    except PublicKeyNotAdmissibleError as error:
        return _fail(1, "REFUSED", error.reason)
    except KeyLifecycleError as error:
        if error.code in _UNRESOLVED:
            return _fail(3, "UNKNOWN", error.code)
        if error.code in _ESCALATE:
            return _fail(4, "ESCALATE", error.code)
        return _fail(1, "REFUSED", error.code)
    except Exception:  # noqa: BLE001 - exception text can hold the URL: print nothing of it
        return _fail(1, "ERROR", "UNEXPECTED_FAILURE")


if __name__ == "__main__":
    sys.exit(main())
