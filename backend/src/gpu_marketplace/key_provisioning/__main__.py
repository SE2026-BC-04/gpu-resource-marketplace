"""Operator CLI: ``python -m gpu_marketplace.key_provisioning register|rotate|retire``.

``DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01`` KL-D03. Takes public material only. The database URL
comes from ``--database-url`` or ``GPU_MARKETPLACE_PROVISIONING_DATABASE_URL`` (prefer the
variable: arguments are visible in process listings); there is no default and the API,
Manager and migration settings are never read. API, Manager, superuser and table-owner
identities are refused. Publish a signer bundle only after exit code 0.

Exit codes: 0 done, 1 refused with nothing committed by this call (or unexpected failure),
2 invalid invocation, 3 COMMIT outcome unknown (do not publish; do not mint a new key;
run the same command again with the same ``key_id``).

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

from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool

from gpu_marketplace.key_provisioning.service import (
    KeyLifecycleError,
    KeyMaterialV1,
    WorkerKeyLifecycleV1,
    admit,
)
from gpu_marketplace.result_verification.verifier_v1 import PublicKeyNotAdmissibleError

DATABASE_URL_VARIABLE = "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL"
_MATERIAL_MEMBERS = ("worker_id", "key_id", "public_key", "self_check_signature")
_BASE64URL = re.compile(r"[A-Za-z0-9_-]+")
_REFUSED_IDENTITY = text(
    "SELECT EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname IN (current_user, session_user) AND r.rolsuper) "
    "OR EXISTS (SELECT 1 FROM pg_roles g WHERE g.rolname IN "
    "('gpm_api_rw', 'gpm_api_app', 'gpm_manager_rw', 'gpm_manager_app') "
    "AND (pg_has_role(session_user, g.oid, 'MEMBER') OR pg_has_role(current_user, g.oid, 'MEMBER'))) "
    "OR EXISTS (SELECT 1 FROM pg_class c WHERE c.oid = to_regclass('public.worker_public_keys') "
    "AND pg_has_role(session_user, c.relowner, 'MEMBER'))"
)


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
    ):
        command = commands.add_parser(name, help=summary, description=summary, allow_abbrev=False)
        command.add_argument("--database-url", help=f"or set {DATABASE_URL_VARIABLE}")
        command.add_argument("--lock-timeout-ms", type=_positive, required=True)
        command.add_argument("--statement-timeout-ms", type=_positive, required=True)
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


def identity_is_refused(connect: Callable[[], Any]) -> bool:
    with connect() as connection:
        return connection.execute(_REFUSED_IDENTITY).scalar_one() is not False


def _fail(code: int, label: str, reason: str) -> int:
    print(f"{label}: {reason}", file=sys.stderr)
    return code


def _run(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    try:
        material = None if args.command == "retire" else _material(args)
    except _InvalidInput:
        return _fail(2, "ERROR", "INVALID_INPUT")
    url = args.database_url or env.get(DATABASE_URL_VARIABLE)
    if not url:
        return _fail(2, "ERROR", "DATABASE_URL_REQUIRED")
    if not url.startswith("postgresql+psycopg://"):
        return _fail(2, "ERROR", "INVALID_INPUT")
    if material is not None:
        admit(material)  # an inadmissible key never opens a connection
    connect = open_database(url)
    if identity_is_refused(connect):
        return _fail(1, "REFUSED", "IDENTITY_NOT_ALLOWED")
    service = WorkerKeyLifecycleV1(
        connect, lock_timeout_ms=args.lock_timeout_ms, statement_timeout_ms=args.statement_timeout_ms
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
        if error.code == "COMMIT_OUTCOME_UNKNOWN":
            return _fail(3, "UNKNOWN", error.code)
        return _fail(1, "REFUSED", error.code)
    except Exception:  # noqa: BLE001 - exception text can hold the URL: print nothing of it
        return _fail(1, "ERROR", "UNEXPECTED_FAILURE")


if __name__ == "__main__":
    sys.exit(main())
