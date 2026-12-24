"""``0010_settlement_fence`` on real PostgreSQL: the Gate B fence columns, guards and grant (GBA-1, GBA-2, GBA-8, GBA-9).

Every runtime statement here logs in as ``gpm_manager_app``; the owner only seeds and inspects. Only the disposable
cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import shutil
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import DBAPIError

from conftest import reset_schema
from db_safety import TestDatabase
from phase2_pg_support import SIGNED_INSERT, Phase1Seed, signed_params
from test_finalization_repository_support import (  # noqa: F401  (fixture)
    Candidate,
    RunningJob,
    add_candidate,
    manager_engine,
    seed_running_job,
    snapshot,
)

PARENT = "0009_outbox_repair_fence"
REVISION = "0010_settlement_fence"
UNIQUE_KEY = "0011_worker_key_raw_unique"
PROVISIONING = "0012_key_provisioning_grants"  # later revisions, approved by name
HOLD = "0013_worker_security_hold"
RECOVERY = "0014_gate_b_recovery"
PURGE = "0015_job_purge"
DISPUTE = "0016_dispute_schema"
ADMIN = "0017_admin_aggregate_grants"
RECEIPT = "0018_signed_result_read_grants"
STORAGE = "0019_storage_schema"
CHAIN = "0020_chain_index_schema"
WALLET = "0021_wallet_binding_schema"
RELAY = "0022_chain_relay_schema"
INTENT = "0023_escrow_intent_schema"
LISTING = "0024_listing_versions"
PROVIDER = "0025_provider_registrations"
ADMISSION = "0026_b_admit_admission"
SETTLEMENT = "0027_settlement_obligation"
AUTHORITY = "0028_dispute_authority"
QUARANTINE = "0029_provider_quarantine_guard"
FAUCET = "0030_c_faucet_store"
HEAD = "0031_dispute_evidence_version"
BACKEND_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def seed(owner: Engine, *, candidate: bool = True, **options: Any) -> tuple[RunningJob, Candidate | None]:
    with owner.begin() as c:
        job = seed_running_job(c)
        return job, add_candidate(c, job, **options) if candidate else None


def slot(owner: Engine, job: RunningJob) -> dict[str, Any]:
    with owner.connect() as c:
        row = c.execute(
            text("SELECT * FROM execution_attempts WHERE attempt_id = :a"), {"a": job.attempt_id}
        ).one()
    return {k.removeprefix("settlement_"): v for k, v in row._mapping.items() if k.startswith("settlement_")}


@contextmanager
def tx(engine: Engine) -> Iterator[Connection]:
    with engine.begin() as connection:
        yield connection


def open_slot(c: Connection, job: RunningJob, kind: str, candidate: Candidate | None = None, **over: Any) -> uuid.UUID:
    params: dict[str, Any] = {
        "a": job.attempt_id,
        "op": uuid.uuid4(),
        "kind": kind,
        "inbox": candidate.inbox_id if candidate else None,
        "result": candidate.payload["result_id"] if candidate else None,
        "code": "INVALID_SIGNATURE" if kind == "REJECT" else None,
        "owner": uuid.uuid4(),
        "bump": 1,
    }
    params.update(over)
    c.execute(
        text(
            "UPDATE execution_attempts SET settlement_state = 'OPEN', settlement_version = settlement_version + :bump, "
            "settlement_operation_id = :op, settlement_kind = :kind, settlement_inbox_id = :inbox, "
            "settlement_result_id = :result, settlement_rejection_code = :code, "
            "settlement_opened_at = clock_timestamp(), settlement_owner_instance = :owner, "
            "settlement_closed_as = NULL, settlement_unresolved_reason = NULL WHERE attempt_id = :a"
        ),
        params,
    )
    return params["op"]


def move(c: Connection, job: RunningJob, state: str, *, closed_as: str | None = None, reason: str | None = None) -> None:
    """One slot edge that keeps the identity: closure, acknowledgement or tightening."""
    c.execute(
        text(
            "UPDATE execution_attempts SET settlement_state = :state, settlement_version = settlement_version + 1, "
            "settlement_closed_as = COALESCE(CAST(:closed AS varchar), settlement_closed_as), "
            "settlement_unresolved_reason = :reason WHERE attempt_id = :a"
        ),
        {"a": job.attempt_id, "state": state, "closed": closed_as, "reason": reason},
    )


def finalize_effects(c: Connection, job: RunningJob, candidate: Candidate) -> None:
    c.execute(
        text(SIGNED_INSERT),
        signed_params(
            Phase1Seed("", "", job.worker_id, job.listing_id, job.job_id, job.key_id),
            job.attempt_id,
            result=candidate.payload["result_id"],
            raw=candidate.raw,
        ),
    )
    c.execute(
        text("UPDATE jobs SET status = 'COMPLETED', terminal_at = clock_timestamp() WHERE id = :j"), {"j": job.job_id}
    )
    release(c, job)
    c.execute(
        text("UPDATE result_inbox SET state = 'ACCEPTED', processed_at = clock_timestamp() WHERE id = :i"),
        {"i": candidate.inbox_id},
    )


def fallback_effects(c: Connection, job: RunningJob) -> None:
    c.execute(
        text(
            "UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = clock_timestamp() "
            "WHERE id = :j"
        ),
        {"j": job.job_id},
    )
    release(c, job)


def release(c: Connection, job: RunningJob) -> None:
    c.execute(
        text("UPDATE allocations SET state = 'RELEASED', released_at = clock_timestamp() WHERE job_id = :j"),
        {"j": job.job_id},
    )


def reject(c: Connection, candidate: Candidate, code: str = "INVALID_SIGNATURE") -> None:
    c.execute(
        text(
            "UPDATE result_inbox SET state = 'REJECTED', rejection_code = :code, processed_at = clock_timestamp() "
            "WHERE id = :i"
        ),
        {"i": candidate.inbox_id, "code": code},
    )


def refused(engine: Engine, job: RunningJob, owner: Engine, body: Any) -> str:
    """``body`` must fail with a database refusal and leave every row and the slot unchanged."""
    before = snapshot(owner, job), slot(owner, job)
    with pytest.raises(DBAPIError) as caught, tx(engine) as c:
        body(c)
    assert (snapshot(owner, job), slot(owner, job)) == before
    return getattr(caught.value.orig, "sqlstate", "")


# --- GBA-2: intent first, effect and closure together ----------------------------------


def test_new_attempt_starts_idle(owner: Engine) -> None:
    job, _ = seed(owner, candidate=False)

    state = slot(owner, job)

    assert (state["state"], state["version"], state["operation_id"], state["recovery_log"]) == ("IDLE", 0, None, [])


@pytest.mark.parametrize("kind", ["FINALIZE", "FALLBACK", "REJECT"])
def test_effect_without_a_durable_intent_is_refused(owner: Engine, manager_engine: Engine, kind: str) -> None:
    job, candidate = seed(owner)
    effects = {
        "FINALIZE": lambda c: finalize_effects(c, job, candidate),
        "FALLBACK": lambda c: fallback_effects(c, job),
        "REJECT": lambda c: reject(c, candidate),
    }

    assert refused(manager_engine, job, owner, effects[kind]) == "23000"


@pytest.mark.parametrize("kind", ["FINALIZE", "FALLBACK", "REJECT"])
def test_intent_then_effect_with_closure_commits(owner: Engine, manager_engine: Engine, kind: str) -> None:
    job, candidate = seed(owner)
    bound = None if kind == "FALLBACK" else candidate
    with tx(manager_engine) as c:
        open_slot(c, job, kind, bound)

    with tx(manager_engine) as c:
        if kind == "FINALIZE":
            finalize_effects(c, job, candidate)
        elif kind == "FALLBACK":
            fallback_effects(c, job)
        else:
            reject(c, candidate)
        move(c, job, "CLOSED", closed_as="COMMITTED")

    state = slot(owner, job)
    assert (state["state"], state["closed_as"], state["version"]) == ("CLOSED", "COMMITTED", 2)
    assert state["closed_xid"] is not None


def test_intent_and_closure_in_one_transaction_is_refused(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)

    def body(c: Connection) -> None:
        open_slot(c, job, "FALLBACK")
        fallback_effects(c, job)
        move(c, job, "CLOSED", closed_as="COMMITTED")

    assert refused(manager_engine, job, owner, body) == "23000"


def test_effect_while_open_without_closure_is_refused(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")

    assert refused(manager_engine, job, owner, lambda c: fallback_effects(c, job)) == "23000"


@pytest.mark.parametrize("kind", ["FINALIZE", "FALLBACK", "REJECT"])
def test_committed_closure_without_its_effects_is_refused(owner: Engine, manager_engine: Engine, kind: str) -> None:
    job, candidate = seed(owner)
    with tx(manager_engine) as c:
        open_slot(c, job, kind, None if kind == "FALLBACK" else candidate)

    assert refused(manager_engine, job, owner, lambda c: move(c, job, "CLOSED", closed_as="COMMITTED")) == "23000"


@pytest.mark.parametrize("closed_as", ["NO_EFFECT", "ROLLED_BACK"])
def test_closure_without_effect_cannot_carry_an_effect(owner: Engine, manager_engine: Engine, closed_as: str) -> None:
    job, candidate = seed(owner)
    with tx(manager_engine) as c:
        open_slot(c, job, "REJECT", candidate)

    def body(c: Connection) -> None:
        reject(c, candidate)
        move(c, job, "CLOSED", closed_as=closed_as)

    assert refused(manager_engine, job, owner, body) == "23000"
    with tx(manager_engine) as c:
        move(c, job, "CLOSED", closed_as=closed_as)
    assert slot(owner, job)["closed_as"] == closed_as


def test_rejection_must_match_the_exact_row_and_code(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        other = add_candidate(c, job)
    with tx(manager_engine) as c:
        open_slot(c, job, "REJECT", candidate)

    for row, code in ((other, "INVALID_SIGNATURE"), (candidate, "CONTEXT_MISMATCH")):

        def body(c: Connection, row: Candidate = row, code: str = code) -> None:
            reject(c, row, code)
            move(c, job, "CLOSED", closed_as="COMMITTED")

        assert refused(manager_engine, job, owner, body) == "23000"


@pytest.mark.parametrize("kind", ["FINALIZE", "REJECT"])
def test_fallback_effects_do_not_satisfy_another_kind(owner: Engine, manager_engine: Engine, kind: str) -> None:
    job, candidate = seed(owner)
    with tx(manager_engine) as c:
        open_slot(c, job, kind, candidate)

    def body(c: Connection) -> None:
        fallback_effects(c, job)
        move(c, job, "CLOSED", closed_as="COMMITTED")

    assert refused(manager_engine, job, owner, body) == "23000"


# --- GBA-1 / GBA-3: only the listed edges ----------------------------------------------


def closed(manager_engine: Engine, job: RunningJob, closed_as: str = "NO_EFFECT") -> uuid.UUID:
    with tx(manager_engine) as c:
        operation = open_slot(c, job, "FALLBACK")
    with tx(manager_engine) as c:
        move(c, job, "CLOSED", closed_as=closed_as)
    return operation


def test_acknowledgement_returns_the_slot_to_idle_and_keeps_the_identity(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    operation = closed(manager_engine, job)

    with tx(manager_engine) as c:
        move(c, job, "IDLE")

    state = slot(owner, job)
    assert (state["state"], state["operation_id"], state["closed_as"], state["version"]) == (
        "IDLE",
        operation,
        "NO_EFFECT",
        3,
    )


def test_acknowledgement_in_the_closing_transaction_is_refused(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")

    def body(c: Connection) -> None:
        move(c, job, "CLOSED", closed_as="NO_EFFECT")
        move(c, job, "IDLE")

    assert refused(manager_engine, job, owner, body) == "23000"


@pytest.mark.parametrize("held", ["OPEN", "CLOSED", "UNRESOLVED"])
def test_a_held_slot_is_never_reopened(owner: Engine, manager_engine: Engine, held: str) -> None:
    job, _ = seed(owner, candidate=False)
    if held == "CLOSED":
        closed(manager_engine, job)
    else:
        with tx(manager_engine) as c:
            open_slot(c, job, "FALLBACK")
        if held == "UNRESOLVED":
            with tx(manager_engine) as c:
                move(c, job, "UNRESOLVED", reason="COMMIT_UNKNOWN")

    assert refused(manager_engine, job, owner, lambda c: open_slot(c, job, "FALLBACK")) == "23000"


@pytest.mark.parametrize("target", ["IDLE", "CLOSED", "OPEN"])
def test_the_manager_has_no_edge_out_of_unresolved(owner: Engine, manager_engine: Engine, target: str) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")
    with tx(manager_engine) as c:
        move(c, job, "UNRESOLVED", reason="COMMIT_UNKNOWN")

    closed_as = None if target == "IDLE" else "NO_EFFECT"
    assert refused(manager_engine, job, owner, lambda c: move(c, job, target, closed_as=closed_as)) in ("23000", "23514")


def test_open_cannot_return_to_idle(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")

    assert refused(manager_engine, job, owner, lambda c: move(c, job, "IDLE", closed_as="NO_EFFECT")) == "23000"


def test_lift_is_not_an_edge_of_the_manager(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    closed(manager_engine, job)

    assert refused(manager_engine, job, owner, lambda c: move(c, job, "IDLE", closed_as="LIFTED")) == "23000"


def test_closure_cannot_be_rewritten_at_acknowledgement_or_tightening(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    closed(manager_engine, job)

    for target, reason in (("IDLE", None), ("UNRESOLVED", "CONTRADICTION")):

        def body(c: Connection, target: str = target, reason: str | None = reason) -> None:
            move(c, job, target, closed_as="ROLLED_BACK", reason=reason)

        assert refused(manager_engine, job, owner, body) == "23000"


@pytest.mark.parametrize("bump", [0, 2])
def test_every_edge_advances_the_version_by_one(owner: Engine, manager_engine: Engine, bump: int) -> None:
    job, _ = seed(owner, candidate=False)

    assert refused(manager_engine, job, owner, lambda c: open_slot(c, job, "FALLBACK", bump=bump)) == "23000"


def test_the_previous_operation_id_cannot_be_reused(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    operation = closed(manager_engine, job)
    with tx(manager_engine) as c:
        move(c, job, "IDLE")

    assert refused(manager_engine, job, owner, lambda c: open_slot(c, job, "FALLBACK", op=operation)) == "23000"


@pytest.mark.parametrize(
    "assignment",
    ["settlement_operation_id = gen_random_uuid()", "settlement_owner_instance = gen_random_uuid()",
     "settlement_opened_at = clock_timestamp()"],
)
def test_identity_is_immutable_outside_opening(owner: Engine, manager_engine: Engine, assignment: str) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")
    statement = (
        "UPDATE execution_attempts SET settlement_state = 'CLOSED', settlement_closed_as = 'NO_EFFECT', "
        f"settlement_version = settlement_version + 1, {assignment} WHERE attempt_id = :a"
    )

    assert refused(manager_engine, job, owner, lambda c: c.execute(text(statement), {"a": job.attempt_id})) == "23000"


def test_intent_needs_a_running_job_and_a_pending_bound_row(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        c.execute(
            text(
                "UPDATE result_inbox SET state = 'REJECTED', rejection_code = 'INVALID_SIGNATURE', "
                "processed_at = clock_timestamp() WHERE id = :i"
            ),
            {"i": candidate.inbox_id},
        )

    assert refused(manager_engine, job, owner, lambda c: open_slot(c, job, "FINALIZE", candidate)) == "23000"
    with owner.begin() as c:
        fallback_effects(c, job)
    assert refused(manager_engine, job, owner, lambda c: open_slot(c, job, "FALLBACK")) == "23000"


@pytest.mark.parametrize("column", ["settlement_closed_xid", "settlement_recovery_log", "hard_deadline_at"])
def test_the_manager_cannot_write_protected_columns(owner: Engine, manager_engine: Engine, column: str) -> None:
    job, _ = seed(owner, candidate=False)
    statement = f"UPDATE execution_attempts SET {column} = {column} WHERE attempt_id = :a"  # noqa: S608

    assert refused(manager_engine, job, owner, lambda c: c.execute(text(statement), {"a": job.attempt_id})) == "42501"


# --- GBA-8: housekeeping and purge ------------------------------------------------------


def not_selected(c: Connection, candidate: Candidate) -> None:
    reject(c, candidate, "ALREADY_TERMINAL")


def test_housekeeping_needs_an_idle_or_finished_slot(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with owner.begin() as c:
        late = add_candidate(c, job)
    with tx(manager_engine) as c:
        open_slot(c, job, "FINALIZE", candidate)

    def same_transaction(c: Connection) -> None:
        finalize_effects(c, job, candidate)
        move(c, job, "CLOSED", closed_as="COMMITTED")
        not_selected(c, late)

    assert refused(manager_engine, job, owner, same_transaction) == "23000"
    with tx(manager_engine) as c:
        finalize_effects(c, job, candidate)
        move(c, job, "CLOSED", closed_as="COMMITTED")
    with tx(manager_engine) as c:
        not_selected(c, late)


def test_housekeeping_on_a_held_terminal_job_is_refused(owner: Engine, manager_engine: Engine) -> None:
    job, candidate = seed(owner)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")
    with tx(manager_engine) as c:
        fallback_effects(c, job)
        move(c, job, "CLOSED", closed_as="COMMITTED")
    with tx(manager_engine) as c:
        move(c, job, "UNRESOLVED", reason="CONTRADICTION")

    assert refused(manager_engine, job, owner, lambda c: not_selected(c, candidate)) == "23000"


def test_a_job_with_an_unfinished_fence_is_not_purged(owner: Engine, manager_engine: Engine) -> None:
    job, _ = seed(owner, candidate=False)
    with tx(manager_engine) as c:
        open_slot(c, job, "FALLBACK")
    with owner.begin() as c:
        old = c.execute(text("SELECT clock_timestamp()")).scalar_one() - timedelta(days=30)
        c.execute(
            text("UPDATE jobs SET status = 'FAILED', failure_reason = 'SYSTEM_FAULT', terminal_at = :t WHERE id = :j"),
            {"t": old, "j": job.job_id},
        )
    purge = text("DELETE FROM jobs WHERE id = :j")

    with pytest.raises(DBAPIError, match="job_delete_settlement_held"), owner.begin() as c:
        c.execute(purge, {"j": job.job_id})


# --- GBA-9: migration ------------------------------------------------------------------


@pytest.fixture
def at_parent(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    command.upgrade(alembic_config, PARENT)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


def version(engine: Engine) -> str:
    with engine.connect() as c:
        return str(c.execute(text("SELECT version_num FROM alembic_version")).scalar_one())


def test_upgrade_refuses_a_database_with_history_and_no_attestation(at_parent: Engine, alembic_config: Config) -> None:
    with at_parent.begin() as c:
        seed_running_job(c)

    with pytest.raises(RuntimeError, match="settlement was never enabled"):
        command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == PARENT


def test_upgrade_refuses_a_column_grant_widened_to_the_whole_table(
    at_parent: Engine, alembic_config: Config
) -> None:
    """The per-column comparison cannot see this one; 0010 reuses the 0008 check that can."""
    with at_parent.begin() as c:
        c.execute(text("GRANT SELECT ON public.alembic_version TO gpm_manager_rw"))
    try:
        with pytest.raises(RuntimeError, match="whole tables"):
            command.upgrade(alembic_config, REVISION)
        assert version(at_parent) == PARENT
    finally:
        with at_parent.begin() as c:
            c.execute(text("REVOKE SELECT ON public.alembic_version FROM gpm_manager_rw"))


def test_upgrade_refuses_an_incoherent_running_graph(
    at_parent: Engine, alembic_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at_parent.begin() as c:
        job = seed_running_job(c)
        release(c, job)
    monkeypatch.setenv("GPM_SETTLEMENT_NEVER_ENABLED", "1")

    with pytest.raises(RuntimeError, match="RUNNING Job"):
        command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == PARENT


def test_attested_upgrade_of_a_coherent_database_and_clean_downgrade(
    at_parent: Engine, alembic_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at_parent.begin() as c:
        seed_running_job(c)
    monkeypatch.setenv("GPM_SETTLEMENT_NEVER_ENABLED", "1")

    command.upgrade(alembic_config, REVISION)
    command.downgrade(alembic_config, PARENT)
    command.upgrade(alembic_config, REVISION)

    assert version(at_parent) == REVISION


def test_downgrade_refuses_a_held_slot(
    at_parent: Engine, alembic_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    command.upgrade(alembic_config, REVISION)
    with at_parent.begin() as c:
        job = seed_running_job(c)
        open_slot(c, job, "FALLBACK")

    with pytest.raises(RuntimeError, match="settlement slot"):
        command.downgrade(alembic_config, PARENT)

    assert version(at_parent) == REVISION


# --- GBA-9: place in the graph (TV1, #159 comment 7401510741, option A) ---------------------


@pytest.fixture
def empty(db_engine: Engine, test_database: TestDatabase, alembic_config: Config) -> Iterator[Engine]:
    reset_schema(db_engine, test_database)
    try:
        yield db_engine
    finally:
        reset_schema(db_engine, test_database)


def test_each_revision_names_its_approved_heads_and_the_fence_keeps_the_parent_grants(alembic_config: Config) -> None:
    script = ScriptDirectory.from_config(alembic_config)
    fence = script.get_revision(REVISION).module
    parent = script.get_revision(PARENT).module

    assert list(script.get_heads()) == ["0031_dispute_evidence_version"]
    assert script.get_revision(REVISION).down_revision == PARENT
    assert parent.APPROVED_HEADS == (PARENT, REVISION, UNIQUE_KEY, PROVISIONING, HOLD, RECOVERY, PURGE, DISPUTE, ADMIN, RECEIPT, STORAGE, CHAIN, WALLET, RELAY, INTENT, LISTING, PROVIDER, ADMISSION, SETTLEMENT, AUTHORITY, QUARANTINE, FAUCET, HEAD)
    assert fence.APPROVED_HEADS == (REVISION, UNIQUE_KEY, PROVISIONING, HOLD, RECOVERY, PURGE, DISPUTE, ADMIN, RECEIPT, STORAGE, CHAIN, WALLET, RELAY, INTENT, LISTING, PROVIDER, ADMISSION, SETTLEMENT, AUTHORITY, QUARANTINE, FAUCET, HEAD)
    assert fence.METADATA_GRANTS == parent.METADATA_GRANTS + fence.FENCE_GRANTS


@pytest.mark.parametrize("start", [None, "0007_phase2b_r2_grants", "0008_manager_revision_read", PARENT])
def test_upgrade_head_reaches_the_fence_from_a_new_or_earlier_database(
    empty: Engine, alembic_config: Config, start: str | None
) -> None:
    if start is not None:
        command.upgrade(alembic_config, start)

    command.upgrade(alembic_config, "head")

    assert version(empty) == HEAD
    with empty.connect() as c:
        columns = set(
            c.execute(
                text("SELECT table_name || '.' || column_name FROM information_schema.columns WHERE table_schema = 'public'")
            ).scalars()
        )
    assert {"execution_attempts.settlement_state", "execution_outbox.repair_version"} <= columns


@pytest.mark.parametrize(
    ("start", "extra_parent"),
    [(PARENT, HEAD), (PARENT, PARENT), ("0007_phase2b_r2_grants", HEAD), ("0008_manager_revision_read", HEAD)],
    ids=["unknown-descendant", "second-head", "from-0007", "from-0008"],
)
def test_upgrade_refuses_an_unknown_descendant_or_a_second_head(
    empty: Engine, alembic_config: Config, tmp_path: Path, start: str, extra_parent: str
) -> None:
    command.upgrade(alembic_config, start)
    scripts = tmp_path / "migrations"
    shutil.copytree(BACKEND_ROOT / "migrations", scripts, ignore=shutil.ignore_patterns("__pycache__"))
    (scripts / "versions" / "9999_unapproved.py").write_text(
        f'revision = "9999_unapproved"\ndown_revision = "{extra_parent}"\n'
        "branch_labels = None\ndepends_on = None\n\n\ndef upgrade() -> None:\n    pass\n\n\n"
        "def downgrade() -> None:\n    pass\n",
        encoding="utf-8",
    )
    forked = Config(str(BACKEND_ROOT / "alembic.ini"))
    forked.set_main_option("script_location", str(scripts))

    with pytest.raises(RuntimeError, match="head"):
        command.upgrade(forked, REVISION)

    assert version(empty) == start


def test_downgrade_under_a_snapshot_isolation_session_is_refused(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fixed snapshot would hide a slot opened while the downgrade waits for its table lock."""
    command.upgrade(alembic_config, REVISION)
    with at_parent.begin() as c:
        job = seed_running_job(c)
    monkeypatch.setenv(
        "GPU_MARKETPLACE_DATABASE_URL",
        make_url(test_database.url)
        .update_query_dict({"options": "-c default_transaction_isolation=serializable"})
        .render_as_string(hide_password=False),
    )
    writer = at_parent.connect()
    writing = writer.begin()
    try:
        open_slot(writer, job, "FALLBACK")  # uncommitted while the downgrade runs
        with pytest.raises(RuntimeError, match="READ COMMITTED"):
            command.downgrade(alembic_config, PARENT)
        writing.commit()
    finally:
        if writing.is_active:
            writing.rollback()
        writer.close()

    assert version(at_parent) == REVISION
    assert slot(at_parent, job)["state"] == "OPEN"


# --- GBA-9: guarded migration session (TV1, #159 comment 7433044079) ------------------------

FENCE_TABLES = ("execution_attempts", "jobs", "allocations", "result_inbox", "signed_results",
                "job_reputation_contributions")
THREAD_SECONDS = 40


def fence_objects(engine: Engine) -> tuple[Any, ...]:
    """Everything the revision creates or replaces, plus the recorded version."""
    with engine.connect() as c:
        return tuple(c.execute(text(
            "SELECT (SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
            " AND table_name = 'execution_attempts' AND column_name LIKE 'settlement\\_%'), "
            "(SELECT count(*) FROM pg_trigger WHERE tgname LIKE 'trg\\_%settlement%' "
            " OR tgname = 'trg_execution_attempts_guard_update'), "
            "(SELECT count(*) FROM pg_proc WHERE pronamespace = 'public'::regnamespace "
            " AND proname LIKE 'fn\\_settlement%'), "
            "position('job_delete_settlement_held' in "
            " pg_get_functiondef('public.fn_jobs_guard_delete()'::regprocedure)) > 0, "
            "(SELECT count(*) FROM information_schema.column_privileges WHERE table_schema = 'public' "
            " AND table_name = 'execution_attempts' AND grantee = 'gpm_manager_rw' "
            " AND column_name LIKE 'settlement\\_%' AND privilege_type = 'UPDATE'), "
            "(SELECT version_num FROM public.alembic_version)"
        )).one())


def session_options(monkeypatch: pytest.MonkeyPatch, target: TestDatabase, options: str) -> None:
    """Give the migration session (and only it) the libpq startup ``options``."""
    url = make_url(target.url).update_query_dict({"options": options})
    monkeypatch.setenv("GPU_MARKETPLACE_DATABASE_URL", url.render_as_string(hide_password=False))


class Migration:
    """One Alembic command in a thread, so a missing bound fails the test instead of hanging it."""

    def __init__(self, run: Any, config: Config, target: str) -> None:
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, args=(run, config, target), daemon=True)
        self._thread.start()

    def _run(self, run: Any, config: Config, target: str) -> None:
        try:
            run(config, target)
        except BaseException as error:  # noqa: BLE001 (re-asserted by the test)
            self.error = error

    def join(self) -> bool:
        self._thread.join(THREAD_SECONDS)
        return not self._thread.is_alive()


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
@pytest.mark.parametrize(
    ("options", "at_least", "below"),
    [("-c lock_timeout=700", 0.6, 8.0), (None, 9.0, 25.0)],
    ids=["session-lock-timeout-kept", "default-lock-timeout-when-unset"],
)
def test_a_blocked_migration_fails_on_a_bounded_lock_timeout_and_leaves_no_partial_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    direction: str, options: str | None, at_least: float, below: float,
) -> None:
    """The blocked table is reached only after earlier DDL of the same revision has already run."""
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run, target, mode = command.downgrade, PARENT, "ACCESS SHARE"
    else:
        run, target, mode = command.upgrade, REVISION, "ROW EXCLUSIVE"
    before = fence_objects(at_parent)
    if options is not None:
        session_options(monkeypatch, test_database, options)
    blocker = at_parent.connect()
    blocking = blocker.begin()
    try:
        blocker.execute(text(f"LOCK TABLE public.jobs IN {mode} MODE"))
        started = time.monotonic()
        migration = Migration(run, alembic_config, target)
        ended = migration.join()
        elapsed = time.monotonic() - started
    finally:
        blocking.rollback()
        blocker.close()

    assert migration.join(), "the migration thread must not outlive the blocker"
    assert ended, "the migration waited without a bound"
    assert isinstance(migration.error, DBAPIError), repr(migration.error)
    assert migration.error.orig.sqlstate == "55P03"  # type: ignore[union-attr]  # lock_not_available
    assert at_least <= elapsed < below, elapsed
    assert fence_objects(at_parent) == before


@pytest.mark.parametrize("direction", ["upgrade", "downgrade"])
def test_a_shadowing_search_path_is_refused_before_any_change(
    at_parent: Engine, alembic_config: Config, test_database: TestDatabase, monkeypatch: pytest.MonkeyPatch,
    direction: str,
) -> None:
    if direction == "downgrade":
        command.upgrade(alembic_config, REVISION)
        run, target = command.downgrade, PARENT
    else:
        run, target = command.upgrade, REVISION
    before = fence_objects(at_parent)
    with at_parent.begin() as c:
        c.execute(text("CREATE SCHEMA p2_fence_scratch"))
    try:
        session_options(monkeypatch, test_database, "-c search_path=p2_fence_scratch,public")
        with pytest.raises(RuntimeError, match="search_path"):
            run(alembic_config, target)
        assert fence_objects(at_parent) == before
        with at_parent.connect() as c:
            assert c.execute(text(
                "SELECT count(*) FROM pg_proc WHERE pronamespace = 'p2_fence_scratch'::regnamespace"
            )).scalar_one() == 0
    finally:
        with at_parent.begin() as c:
            c.execute(text("DROP SCHEMA p2_fence_scratch CASCADE"))


@pytest.mark.parametrize("table", FENCE_TABLES)
def test_a_temporary_table_shadowing_a_fence_table_is_refused_without_a_lock(
    at_parent: Engine, alembic_config: Config, table: str
) -> None:
    command.upgrade(alembic_config, REVISION)
    script = ScriptDirectory.from_config(alembic_config).get_revision(REVISION).module
    with at_parent.connect() as c:
        transaction = c.begin()
        try:
            c.execute(text(f"CREATE TEMPORARY TABLE {table} (squatter integer)"))
            with pytest.raises(RuntimeError, match="search_path"):
                script.run_downgrade_guard(c)
            assert c.execute(text(
                "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND mode = 'AccessExclusiveLock' "
                "AND relation = to_regclass('public.execution_attempts')"
            )).scalar_one() == 0
        finally:
            transaction.rollback()
