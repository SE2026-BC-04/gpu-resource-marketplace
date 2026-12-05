"""TV3 operator provisioning CLI (``python -m gpu_marketplace.key_provisioning``).

The database is replaced by the in-memory stand-in; only the argument and bundle handling,
credential source, output and exit codes are evidence here.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys

import pytest

from gpu_marketplace.key_provisioning import __main__ as cli
from key_lifecycle_fakes import ROLE, FakeDatabase, connection_lost, material

URL_VAR = "GPU_MARKETPLACE_PROVISIONING_DATABASE_URL"
ROLE_VAR = "GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE"
URL = "postgresql+psycopg://operator:URL-PASSWORD-SENTINEL@127.0.0.1:1/x"
TIMEOUTS = ["--lock-timeout-ms", "1000", "--statement-timeout-ms", "2000"]


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def flags(item) -> list[str]:
    return [
        "--worker-id", str(item.worker_id), "--key-id", str(item.key_id),
        f"--public-key={b64(item.public_key_raw)}", f"--self-check-signature={b64(item.self_check_signature)}",
    ]


def bundle(item) -> dict:
    return {
        "worker_id": str(item.worker_id), "key_id": str(item.key_id),
        "public_key": b64(item.public_key_raw), "self_check_signature": b64(item.self_check_signature),
    }


@pytest.fixture
def db(monkeypatch):
    database = FakeDatabase()
    database.urls = []

    def open_database(url):
        database.urls.append(url)
        return database.connect

    monkeypatch.setattr(cli, "open_database", open_database)
    return database


def run(capsys, argv, env=None):
    code = cli.main(argv, env={URL_VAR: URL, ROLE_VAR: ROLE} if env is None else env)
    out, err = capsys.readouterr()
    assert "SENTINEL" not in out + err
    return code, out, err


def test_register_from_arguments_prints_a_public_summary(db, capsys) -> None:
    item = material()
    db.workers.add(item.worker_id)
    code, out, err = run(capsys, ["register", *flags(item), *TIMEOUTS])
    assert (code, err) == (0, "")
    summary = json.loads(out)
    assert summary["outcome"] == "REGISTERED" and summary["key_id"] == str(item.key_id)
    assert set(summary) == {"outcome", "worker_id", "key_id", "reconciled"}
    assert db.urls == [URL] and item.key_id in db.keys


def test_register_reads_a_public_bundle_file(db, capsys, tmp_path) -> None:
    item = material()
    db.workers.add(item.worker_id)
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps(bundle(item)), "utf-8")
    assert run(capsys, ["register", "--bundle", str(path), *TIMEOUTS])[0] == 0
    assert db.keys[item.key_id][1] == item.public_key_raw


@pytest.mark.parametrize(
    "text",
    [
        lambda b: json.dumps({**b, "private_key": "PRIVATE-SENTINEL"}),
        lambda b: json.dumps({k: v for k, v in b.items() if k != "key_id"}),
        lambda b: json.dumps(b)[:-1] + ', "key_id": "' + b["key_id"] + '"}',
        lambda b: json.dumps({**b, "public_key": b["public_key"] + "="}),
        lambda b: json.dumps({**b, "worker_id": 7}),
        lambda b: json.dumps([b]),
        lambda b: "PRIVATE-SENTINEL not json",
    ],
    ids=["private-key", "missing", "duplicate", "padded", "number", "array", "not-json"],
)
def test_a_bundle_that_is_not_exactly_the_four_public_members_is_refused(db, capsys, tmp_path, text) -> None:
    path = tmp_path / "bundle.json"
    path.write_text(text(bundle(material())), "utf-8")
    code, out, err = run(capsys, ["register", "--bundle", str(path), *TIMEOUTS])
    assert (code, out) == (2, "") and "INVALID_INPUT" in err
    assert db.urls == []


@pytest.mark.parametrize(
    "extra",
    [["--private-key", "PRIVATE-SENTINEL"], ["--private-key=PRIVATE-SENTINEL"], ["PRIVATE-SENTINEL"]],
)
def test_no_private_key_is_accepted_and_a_usage_error_echoes_nothing(db, capsys, extra) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["register", *flags(material()), *TIMEOUTS, *extra], env={URL_VAR: URL, ROLE_VAR: ROLE})
    out, err = capsys.readouterr()
    assert caught.value.code == 2 and "SENTINEL" not in out + err
    assert db.urls == []


@pytest.mark.parametrize(
    "env",
    [{}, {"GPU_MARKETPLACE_DATABASE_URL": URL}, {"GPU_MARKETPLACE_MIGRATION_DATABASE_URL": URL}],
    ids=["nothing", "runtime-url", "migration-url"],
)
def test_there_is_no_default_or_borrowed_database_credential(db, capsys, env) -> None:
    code, _out, err = run(capsys, ["register", *flags(material()), *TIMEOUTS], env=env)
    assert code == 2 and "DATABASE_URL_REQUIRED" in err
    assert db.urls == []


def test_the_database_url_argument_is_used_when_given(db, capsys) -> None:
    item = material()
    db.workers.add(item.worker_id)
    assert run(capsys, ["register", *flags(item), *TIMEOUTS, "--database-url", URL], env={ROLE_VAR: ROLE})[0] == 0
    assert db.urls == [URL]


def test_timeouts_have_no_default(db, capsys) -> None:
    with pytest.raises(SystemExit):
        cli.main(["register", *flags(material())], env={URL_VAR: URL, ROLE_VAR: ROLE})


def test_an_api_manager_or_owner_identity_is_refused_before_any_write(db, capsys) -> None:
    db.identity_allowed = False
    item = material()
    db.workers.add(item.worker_id)
    code, _out, err = run(capsys, ["register", *flags(item), *TIMEOUTS])
    assert code == 1 and "IDENTITY_NOT_ALLOWED" in err
    assert db.keys == {} and "COMMIT" not in db.log


def test_an_inadmissible_key_never_reaches_the_database(db, capsys) -> None:
    item = material()
    argv = ["register", *flags(item), *TIMEOUTS]
    argv[argv.index("--key-id") + 1] = str(material().key_id)  # signature is for another key_id
    code, _out, err = run(capsys, argv)
    assert code == 1 and "SELF_CHECK_FAILED" in err
    assert db.urls == []


def test_rotate_then_retire_with_the_kept_key(db, capsys) -> None:
    k1 = material()
    k2 = material(k1.worker_id)
    db.add_key(k1)
    assert run(capsys, ["rotate", *flags(k2), "--old-key-id", str(k1.key_id), *TIMEOUTS])[0] == 0
    retire = ["retire", "--worker-id", str(k1.worker_id), "--key-id", str(k1.key_id), *TIMEOUTS]
    code, _out, err = run(capsys, retire)
    assert code == 1 and "UNEXPECTED_ACTIVE_KEYS" in err
    code, _out, err = run(capsys, [*retire, "--keep-key-id", str(k2.key_id)])
    assert code == 1 and "SIGNER_SELF_CHECK_REQUIRED" in err
    code, out, _err = run(capsys, [*retire, "--keep-key-id", str(k2.key_id), "--signer-self-check-passed"])
    assert code == 0 and json.loads(out)["outcome"] == "RETIRED"


def test_an_unknown_commit_has_its_own_exit_code(db, capsys) -> None:
    item = material()
    db.workers.add(item.worker_id)
    db.commit_error = connection_lost()
    code, out, err = run(capsys, ["register", *flags(item), *TIMEOUTS])
    assert (code, out) == (3, "") and "COMMIT_OUTCOME_UNKNOWN" in err


def test_an_unexpected_failure_prints_a_fixed_line(db, capsys, monkeypatch) -> None:
    def explode(url):
        raise RuntimeError(f"cannot open {url}")

    monkeypatch.setattr(cli, "open_database", explode)
    code, _out, err = run(capsys, ["register", *flags(material()), *TIMEOUTS])
    assert code == 1 and err.strip() == "ERROR: UNEXPECTED_FAILURE"


def test_the_module_runs_as_an_entrypoint_and_offers_no_delete_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "gpu_marketplace.key_provisioning", "--help"],
        capture_output=True, text=True, timeout=60,
    )
    assert done.returncode == 0
    for command in ("register", "retire", "rotate"):
        assert command in done.stdout
    assert "delete" not in done.stdout.lower()
