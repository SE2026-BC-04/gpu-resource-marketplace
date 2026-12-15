"""B-ADMIT admission and abort (``repositories/escrow_admission.py``) on real PostgreSQL. PROPOSED, written and not run.

``gpm_api_app`` admits and ``gpm_manager_app`` aborts, each through its own adapter. The decision-column grants and the
role-aware decision guard are the G3 candidates C-1, C-2 and C-4 of
``docs/development/handoffs/phase3/TV2_B_ADMIT_G3_CANDIDATE.md``; they are in no migration, so the fixture below applies
them to the disposable database only, to exercise the candidate. Anything that waits on D-LIST (#289), B04B-P (#285),
B-SETTLE (#290), B-CLEAN or the other G3 items is a skipped placeholder that names its dependency, never a pass.
Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import monotonic, sleep
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.escrow_intents.admission import (
    AbortResult,
    AdmitResult,
    TrustedStateFailure,
)
from gpu_marketplace.escrow_intents.ports import IntentStoreUnavailable, QuoteResult, QuoteTerms
from gpu_marketplace.repositories.escrow_admission import PostgresIntentAbort, PostgresIntentAdmission
from gpu_marketplace.repositories.escrow_intents import PostgresEscrowIntentStore
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    Abandon,
    CommitRolledBack,
    PostgresUnitOfWork,
)
from gpu_marketplace.storage.ports import ArtifactErrorCode
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_escrow_intent_store_postgres import (  # noqa: F401 - fixtures and helpers of the E-INTENT tests
    _LostAfterCommit,
    _LostWithRollback,
    database,
    market,
    new_intent,
    publish,
    revoke_binding,
    storage,
    store,
    terms,
    unit,
)
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_storage_repository_postgres import finished, finished_durable, rejected

REGISTRY = DeploymentKey(31337, b"\x33" * 20, b"\xee" * 32)
CORRELATION = UUID(int=99)
FUNDED_TOPIC = (1).to_bytes(32, "big")  # stand-ins for the event kinds of the JobEscrow contract
BOUND_TOPIC = (2).to_bytes(32, "big")

# C-1 of the G3 candidate: the decision is legal or illegal in the database, by statement shape and by role.
DECISION_GUARD = """
CREATE FUNCTION public.fn_escrow_intents_guard_decision() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $decision$
BEGIN
    IF NEW.state = OLD.state AND (NEW.decided_at, NEW.job_id) IS DISTINCT FROM (OLD.decided_at, OLD.job_id)
        OR NEW.state = 'PENDING'
        OR NEW.state = 'ADMITTED' AND (OLD.state <> 'PENDING' OR OLD.quote_committed_at IS NULL
            OR OLD.signature IS NULL OR NEW.job_id IS NULL OR NEW.decided_at IS NULL
            OR NOT pg_has_role(current_user, 'gpm_api_rw', 'MEMBER'))
        OR NEW.state = 'ABORTED_NO_JOB' AND (OLD.state <> 'PENDING' OR NEW.job_id IS NOT NULL
            OR NEW.decided_at IS NULL OR NOT pg_has_role(current_user, 'gpm_manager_rw', 'MEMBER')) THEN
        RAISE EXCEPTION 'escrow_intent_decision_refused' USING ERRCODE = 'integrity_constraint_violation',
            CONSTRAINT = 'trg_escrow_intents_guard_decision';
    END IF;
    RETURN NEW;
END;
$decision$;
REVOKE ALL ON FUNCTION public.fn_escrow_intents_guard_decision() FROM PUBLIC;
CREATE TRIGGER trg_escrow_intents_guard_decision BEFORE UPDATE ON public.escrow_intents
    FOR EACH ROW WHEN (NEW.state IS DISTINCT FROM OLD.state OR (NEW.decided_at, NEW.job_id) IS DISTINCT FROM
                       (OLD.decided_at, OLD.job_id))
    EXECUTE FUNCTION public.fn_escrow_intents_guard_decision();
"""


class Fence:
    """A stand-in for the B04B-P and D-LIST fence. Test only: it admits unless told to refuse."""

    def __init__(self) -> None:
        self.refusal: AdmitResult | None = None
        self.checked = 0

    def registry_stream(self) -> DeploymentKey:
        return REGISTRY

    def extra_wallet_lock_keys(self, tx: Any, *, intent: Any, terms: QuoteTerms) -> tuple[str, ...]:  # noqa: ARG002
        return ()

    def check(self, tx: Any, *, intent: Any, listing: Any, terms: QuoteTerms) -> AdmitResult | None:  # noqa: ARG002
        self.checked += 1
        return self.refusal


class Events:
    """A stand-in for the narrow event verification of the G3 candidate: the right kind, on the canonical block, not
    beyond the checkpoint. Test only: it reads through the owner engine, which the real seam must never need."""

    def __init__(self, owner: Engine) -> None:  # noqa: F811
        self._owner = owner
        self.refusal: AdmitResult | None = None
        self.checkpoint_blocks: list[int] = []

    def verify_bind(  # noqa: ANN201
        self,
        tx: Any,  # noqa: ARG002
        *,
        intent_id: UUID,  # noqa: ARG002 - the canonical action identity of the intent is the production seam's
        terms: QuoteTerms,
        tx_hash: bytes,
        log_index: int,
        checkpoint_block: int,
        checkpoint_generation: int,  # noqa: ARG002
    ):
        stream = terms.deployment
        self.checkpoint_blocks.append(checkpoint_block)
        if self.refusal is not None:
            return self.refusal
        with self._owner.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT e.topics, e.block_number, e.block_hash, b.block_hash AS canonical FROM chain_events e"
                    " JOIN chain_blocks b ON (b.chain_id, b.contract, b.deployment_id, b.block_number)"
                    " = (e.chain_id, e.contract, e.deployment_id, e.block_number)"
                    " WHERE e.chain_id = :chain AND e.contract = :contract AND e.deployment_id = :deployment"
                    " AND e.tx_hash = :tx AND e.log_index = :log"
                ),
                _key(stream) | {"tx": tx_hash, "log": log_index},
            ).first()
        if row is None:
            return AdmitResult.ESCROW_NOT_FINALIZED
        if (
            bytes(row.topics[0]) != BOUND_TOPIC
            or bytes(row.topics[1]) != terms.escrow_id  # a BIND of another escrow of the same stream
            or bytes(row.block_hash) != bytes(row.canonical)
            or row.block_number > checkpoint_block
        ):
            raise TrustedStateFailure
        return None


class Eligible:
    """The maintenance predicate of the abort, read inside the decision transaction. Test only."""

    def __init__(self) -> None:
        self.value = True
        self.asked = 0

    def eligible(self, tx: Any, *, intent: Any) -> bool:  # noqa: ARG002
        self.asked += 1
        return self.value


class _ProvenRollback(PostgresUnitOfWork):
    """Runs every statement and reports that PostgreSQL proved the COMMIT failed (simulated)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitRolledBack("40001", super().write(lambda tx: Abandon(work(tx)), report=report).value)


@pytest.fixture
def candidate(database: Engine) -> Engine:  # noqa: F811
    """C-1, C-2 and C-4 of the G3 candidate, on the disposable database only."""
    with database.begin() as connection:
        connection.execute(text("GRANT UPDATE (state, decided_at, job_id) ON escrow_intents TO gpm_api_rw"))
        connection.execute(
            text(
                "GRANT SELECT (intent_id, client_id, listing_id, state, decided_at, job_id, created_at, admit_by,"
                " quote_committed_at) ON escrow_intents TO gpm_manager_rw"
            )
        )
        connection.execute(text("GRANT UPDATE (state, decided_at) ON escrow_intents TO gpm_manager_rw"))
        connection.exec_driver_sql(DECISION_GUARD)
    return database


@pytest.fixture
def fence() -> Fence:
    return Fence()


@pytest.fixture
def events(candidate: Engine) -> Events:
    return Events(candidate)


@pytest.fixture
def eligibility() -> Eligible:
    return Eligible()


def build(unit: PostgresUnitOfWork, fence: Fence, events: Events, stream: DeploymentKey | None = None) -> PostgresIntentAdmission:
    return PostgresIntentAdmission(unit, fence=fence, escrow_stream=stream or terms().deployment, events=events)


def manager_unit(logins: Logins, unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresUnitOfWork:  # noqa: F811
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN)))
    return unit_class(sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000)


@pytest.fixture
def admission(candidate: Engine, unit: PostgresUnitOfWork, fence: Fence, events: Events) -> PostgresIntentAdmission:  # noqa: F811
    return build(unit, fence, events)


@pytest.fixture
def aborter(candidate: Engine, logins: Logins, eligibility: Eligible) -> PostgresIntentAbort:  # noqa: F811
    return PostgresIntentAbort(manager_unit(logins), eligibility=eligibility)


def _chain_block(connection: Connection, stream: DeploymentKey, number: int) -> None:
    connection.execute(
        text(
            "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
            " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, :number)"
        ),
        _key(stream) | {"number": number, "hash": number.to_bytes(32, "big"), "parent": (number - 1).to_bytes(32, "big")},
    )


def _chain_event(connection: Connection, stream: DeploymentKey, number: int, topic: bytes, escrow: bytes) -> bytes:
    tx = (1000 + number).to_bytes(32, "big")
    connection.execute(
        text(
            "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number, block_hash,"
            " topics, data) VALUES (:chain, :tx, 0, :contract, :deployment, :number, :hash, :topics, :data)"
        ),
        _key(stream)
        | {"tx": tx, "number": number, "hash": number.to_bytes(32, "big"), "topics": [topic, escrow], "data": b""},
    )
    return tx


def _key(stream: DeploymentKey) -> dict[str, object]:
    return {"chain": stream.chain_id, "contract": stream.contract, "deployment": stream.deployment_id}


def seed_escrow(
    owner: Engine,
    value: QuoteTerms,
    *,
    state: int = 2,
    checkpoint: bool = True,
    binding_topic: bytes = BOUND_TOPIC,
    binding_escrow: bytes | None = None,
    **override: object  # noqa: F811
) -> None:
    """What the Indexer would have projected: a started stream and one escrow, ``FUNDED`` or finalized ``BOUND``.

    ``override`` changes a stored column (``payee``, ``amount``) to make a stored row differ from the quote.
    """
    stream = value.deployment
    with owner.begin() as connection:
        _chain_block(connection, stream, 10)
        if checkpoint:
            connection.execute(
                text(
                    "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                    " block_number, block_hash) VALUES (:chain, :contract, :deployment, 10, 10, :hash)"
                ),
                _key(stream) | {"hash": (10).to_bytes(32, "big")},
            )
        if state == 0:
            return
        _chain_block(connection, stream, 11)
        funding = _chain_event(connection, stream, 11, FUNDED_TOPIC, value.escrow_id)
        values = {
            "escrow": value.escrow_id,
            "payer": value.payer,
            "payee": value.payee,
            "amount": str(value.amount),
            "expires": value.expires_at,
            "tx": funding,
        } | override
        connection.execute(
            text(
                "INSERT INTO chain_escrows (chain_id, contract, deployment_id, escrow_id, payer, payee, amount,"
                " expires_at, state, funding_tx_hash, funding_log_index) VALUES (:chain, :contract, :deployment,"
                " :escrow, :payer, :payee, CAST(:amount AS numeric), :expires, 1, :tx, 0)"
            ),
            _key(stream) | values,
        )
        advanced = 11
        if state == 2:
            _chain_block(connection, stream, 12)
            binding = _chain_event(connection, stream, 12, binding_topic, binding_escrow or value.escrow_id)
            connection.execute(
                text(
                    "UPDATE chain_escrows SET state = 2, binding_tx_hash = :tx, binding_log_index = 0,"
                    " version = version + 1 WHERE escrow_id = :escrow"
                ),
                {"tx": binding, "escrow": value.escrow_id},
            )
            advanced = 12
        if checkpoint:
            connection.execute(
                text("UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h"),
                {"n": advanced, "h": advanced.to_bytes(32, "big")},
            )


def funded_intent(store: PostgresEscrowIntentStore, market: tuple[UUID, UUID], **terms_override: object) -> UUID:  # noqa: F811
    """A published quote, ready to be admitted once the chain says BOUND."""
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert publish(store, market[0], intent_id, terms(**terms_override)).result is QuoteResult.PUBLISHED
    return intent_id


def counts(owner: Engine) -> dict[str, int]:  # noqa: F811
    with owner.connect() as connection:
        return {
            name: connection.execute(text(f"SELECT count(*) FROM {name}")).scalar_one()
            for name in ("jobs", "simulation_references", "allocations", "chain_actions")
        }


def decision(owner: Engine, intent_id: UUID) -> tuple[str, UUID | None, bool]:  # noqa: F811
    with owner.connect() as connection:
        row = connection.execute(
            text("SELECT state, job_id, decided_at IS NOT NULL AS decided FROM escrow_intents WHERE intent_id = :id"),
            {"id": intent_id},
        ).one()
    return row.state, row.job_id, row.decided


def wait_blocked(owner: Engine, *, timeout: float = 10.0) -> None:  # noqa: F811
    """Until a backend waits for a lock, so a barrier and not a sleep decides that the call is queued."""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with owner.connect() as connection:
            if connection.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted")).scalar_one():
                return
        sleep(0.05)
    raise AssertionError("no backend is waiting for a lock")


def race(*calls: Callable[[], object]) -> list[object]:
    barrier = threading.Barrier(len(calls))
    outcomes: list[object] = [None] * len(calls)

    def run(index: int, call: Callable[[], object]) -> None:
        barrier.wait()
        try:
            outcomes[index] = call()
        except Exception as error:  # noqa: BLE001 - the outcome is what a caller would see
            outcomes[index] = error

    threads = [threading.Thread(target=run, args=item) for item in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return outcomes


def admit(admission: PostgresIntentAdmission, market: tuple[UUID, UUID], intent_id: UUID):  # noqa: ANN201, F811
    return admission.admit(intent_id=intent_id, client_id=market[0], correlation_id=CORRELATION)


# --- BA-02, BA-03, BA-04 -----------------------------------------------------------------


def test_ba02_an_admission_writes_the_whole_decision_and_nothing_else(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    outcome = admit(admission, market, intent_id)

    assert outcome.result is AdmitResult.ADMITTED and outcome.job_id is not None
    assert decision(candidate, intent_id) == ("ADMITTED", outcome.job_id, True)
    with candidate.connect() as connection:
        job = connection.execute(
            text(
                "SELECT client_id, listing_id, status, requested_gpu_count, duration_seconds, idempotency_key,"
                " request_sha256 FROM jobs WHERE id = :id"
            ),
            {"id": outcome.job_id},
        ).one()
        audit = connection.execute(
            text("SELECT event_type, subject_id FROM audit_events WHERE subject_type = 'JOB'")
        ).all()
    assert (job.client_id, job.listing_id, job.status) == (market[0], market[1], "QUEUED")
    assert (job.requested_gpu_count, job.duration_seconds) == (1, 60)
    assert (job.idempotency_key, job.request_sha256) == (None, None)  # the intent is the exactly-once key (Q5)
    assert [(row.event_type, row.subject_id) for row in audit] == [("JOB_SUBMIT", outcome.job_id)]
    assert counts(candidate) == {"jobs": 1, "simulation_references": 1, "allocations": 0, "chain_actions": 0}


def test_ba03_two_admissions_of_one_intent_make_one_job(candidate, unit, store, market, fence, events) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first, second = build(unit, fence, events), build(unit, fence, events)

    outcomes = race(lambda: admit(first, market, intent_id), lambda: admit(second, market, intent_id))

    results = sorted(str(outcome.result) for outcome in outcomes)
    assert results == [AdmitResult.ADMITTED, AdmitResult.ALREADY_ADMITTED]
    assert counts(candidate)["jobs"] == 1
    assert outcomes[0].job_id == outcomes[1].job_id


def test_ba04_a_decided_replay_checks_nothing_afresh(candidate, store, admission, market, fence) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first = admit(admission, market, intent_id)
    checked = fence.checked
    revoke_binding(candidate)
    fence.refusal = AdmitResult.PROVIDER_STALE
    with candidate.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED'"))

    again = admit(admission, market, intent_id)

    assert (again.result, again.job_id) == (AdmitResult.ALREADY_ADMITTED, first.job_id)
    assert fence.checked == checked
    assert counts(candidate)["jobs"] == 1


# --- refusals write nothing ------------------------------------------------------------------


def _unchanged(candidate: Engine, intent_id: UUID) -> None:  # noqa: F811
    assert decision(candidate, intent_id) == ("PENDING", None, False)
    assert counts(candidate) == {"jobs": 0, "simulation_references": 0, "allocations": 0, "chain_actions": 0}


def test_ba06_a_payer_rebind_before_admission_refuses(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    revoke_binding(candidate)

    assert admit(admission, market, intent_id).result is AdmitResult.PAYER_BINDING_STALE
    _unchanged(candidate, intent_id)


def test_ba05_a_paused_listing_refuses_and_the_provider_fence_can_refuse(  # noqa: ANN001
    candidate, store, admission, market, fence
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    fence.refusal = AdmitResult.PROVIDER_STALE
    assert admit(admission, market, intent_id).result is AdmitResult.PROVIDER_STALE
    fence.refusal = AdmitResult.LISTING_CHANGED
    assert admit(admission, market, intent_id).result is AdmitResult.LISTING_CHANGED
    fence.refusal = None
    with candidate.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED'"))

    assert admit(admission, market, intent_id).result is AdmitResult.LISTING_UNAVAILABLE
    _unchanged(candidate, intent_id)


def test_the_listing_must_still_hold_the_requested_gpus(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = store.create_intent(new_intent(market, requested_gpu_count=4)).intent.intent_id
    assert publish(store, market[0], intent_id, terms()).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET total_gpu_count = 2"))

    assert admit(admission, market, intent_id).result is AdmitResult.LISTING_CHANGED
    _unchanged(candidate, intent_id)


@pytest.mark.parametrize("kind", ("unquoted", "unsigned"))
def test_an_intent_without_terms_or_a_signature_is_refused(candidate, store, admission, market, kind: str) -> None:  # noqa: ANN001
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    if kind == "unsigned":
        assert store.commit_quote(intent_id=intent_id, client_id=market[0], terms=terms()).result is QuoteResult.COMMITTED
        seed_escrow(candidate, terms())

    expected = AdmitResult.NOT_COMMITTED if kind == "unquoted" else AdmitResult.NOT_PUBLISHED
    assert admit(admission, market, intent_id).result is expected
    _unchanged(candidate, intent_id)


def test_another_clients_intent_is_not_found(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    outcome = admission.admit(intent_id=intent_id, client_id=uuid4(), correlation_id=CORRELATION)

    assert outcome.result is AdmitResult.INTENT_NOT_FOUND
    _unchanged(candidate, intent_id)


def test_ba09_the_deadline_is_read_after_the_intent_lock_wait(candidate, unit, market, fence, events) -> None:  # noqa: ANN001
    store = PostgresEscrowIntentStore(unit, admission_ttl=timedelta(seconds=2))
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    admission = build(unit, fence, events)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with candidate.begin() as holder:
            holder.execute(text("SELECT 1 FROM escrow_intents WHERE intent_id = :id FOR UPDATE"), {"id": intent_id})
            waiting = pool.submit(admit, admission, market, intent_id)
            wait_blocked(candidate)
            sleep(2.2)  # the deadline is a clock fact; the barrier above proves the call was already queued
        outcome = waiting.result()

    assert outcome.result is AdmitResult.DEADLINE_PASSED
    _unchanged(candidate, intent_id)


# --- BA-10: escrow evidence ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "expected"),
    (
        ("no-row", AdmitResult.ESCROW_NOT_FINALIZED),
        ("funded-only", AdmitResult.ESCROW_NOT_FINALIZED),
        ("other-payee", TrustedStateFailure),
        ("other-amount", TrustedStateFailure),
        ("quarantined", TrustedStateFailure),
        ("no-checkpoint", TrustedStateFailure),
    ),
)
def test_ba10_only_a_finalized_matching_bound_row_admits(  # noqa: ANN001
    candidate, store, admission, market, setup: str, expected: object
) -> None:
    intent_id = funded_intent(store, market)
    value = terms()
    if setup == "no-row":
        seed_escrow(candidate, value, state=0)
    elif setup == "funded-only":
        seed_escrow(candidate, value, state=1)
    elif setup == "other-payee":
        seed_escrow(candidate, value, payee=b"\x09" * 20)
    elif setup == "other-amount":
        seed_escrow(candidate, value, amount="5")
    elif setup == "quarantined":
        seed_escrow(candidate, value)
        with candidate.begin() as connection:
            connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST_FAULT', generation = generation + 1"))
    # else: no stream at all (blocks cannot exist without a checkpoint), so there is no checkpoint to read

    if isinstance(expected, AdmitResult):
        assert admit(admission, market, intent_id).result is expected
    else:
        with pytest.raises(expected):
            admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


# --- BA-11, BA-28: abort ----------------------------------------------------------------------


def test_ba11_admission_and_abort_never_both_win(candidate, unit, store, market, fence, events, aborter) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first = build(unit, fence, events)

    admitted, aborted = race(lambda: admit(first, market, intent_id), lambda: aborter.abort(intent_id=intent_id))

    state, job_id, _ = decision(candidate, intent_id)
    if state == "ADMITTED":
        assert (admitted.result, aborted.result) == (AdmitResult.ADMITTED, AbortResult.ALREADY_ADMITTED)
        assert counts(candidate)["jobs"] == 1 and aborted.job_id == job_id
    else:
        assert state == "ABORTED_NO_JOB"
        assert (admitted.result, aborted.result) == (AdmitResult.ALREADY_ABORTED, AbortResult.ABORTED)
        assert counts(candidate)["jobs"] == 0


def test_ba11_an_aborted_intent_is_never_admitted(candidate, store, admission, aborter, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED
    assert admit(admission, market, intent_id).result is AdmitResult.ALREADY_ABORTED
    assert aborter.abort(intent_id=intent_id).result is AbortResult.ALREADY_ABORTED
    assert decision(candidate, intent_id)[0] == "ABORTED_NO_JOB" and counts(candidate)["jobs"] == 0


def test_ba28_an_intent_without_terms_can_be_aborted_and_a_held_lock_elsewhere_does_not_block_it(  # noqa: ANN001
    candidate, store, aborter, market
) -> None:
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with candidate.begin() as holder:  # the Worker fence, exclusively: a hold setter would hold it
        holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended('gpm:worker-key:' || w::text, 0)) FROM"
                 " (SELECT worker_id AS w FROM gpu_listings) AS s"),
        )
        assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED
    assert decision(candidate, intent_id)[0:2] == ("ABORTED_NO_JOB", None)
    assert counts(candidate)["jobs"] == 0


def test_abort_is_unknown_for_an_absent_intent(aborter) -> None:  # noqa: ANN001
    assert aborter.abort(intent_id=uuid4()).result is AbortResult.INTENT_NOT_FOUND


# --- BA-13, BA-24: unknown COMMIT -------------------------------------------------------------


@pytest.mark.parametrize("unit_class", (_LostAfterCommit, _LostWithRollback), ids=("committed", "rolled-back"))
@pytest.mark.parametrize("call", ("admit", "abort"))
def test_ba13_ba24_an_unknown_commit_is_settled_by_the_readback(  # noqa: ANN001
    candidate, logins, store, market, fence, events, eligibility, unit_class: type[PostgresUnitOfWork], call: str  # noqa: F811
) -> None:
    committed = unit_class is _LostAfterCommit
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    lost_admit = build(
        unit_class(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000),
        fence,
        events,
    )
    lost_abort = PostgresIntentAbort(manager_unit(logins, unit_class), eligibility=eligibility)

    with pytest.raises(CommitOutcomeUnknown):
        if call == "admit":
            admit(lost_admit, market, intent_id)
        else:
            lost_abort.abort(intent_id=intent_id)

    # The canonical readback alone settles it: state, exact Job and decision time, no second write needed.
    seen = store.read_intent(intent_id=intent_id, client_id=market[0]).intent
    expected = ("ADMITTED" if call == "admit" else "ABORTED_NO_JOB") if committed else "PENDING"
    assert seen.state == expected
    assert (seen.decided_at is not None) == committed
    with candidate.connect() as connection:
        jobs = connection.execute(text("SELECT id FROM jobs")).scalars().all()
    assert jobs == ([seen.job_id] if committed and call == "admit" else [])
    assert (seen.job_id is not None) == (committed and call == "admit")
    if call == "admit":
        again = admit(build(_plain(logins), fence, events), market, intent_id)
        assert again.result is (AdmitResult.ALREADY_ADMITTED if committed else AdmitResult.ADMITTED)
        assert (again.job_id == seen.job_id) if committed else again.job_id is not None
    else:
        good = PostgresIntentAbort(manager_unit(logins), eligibility=eligibility)
        assert good.abort(intent_id=intent_id).result is (AbortResult.ALREADY_ABORTED if committed else AbortResult.ABORTED)
    assert counts(candidate)["jobs"] == (1 if call == "admit" else 0)


@pytest.mark.parametrize("call", ("admit", "abort"))
def test_a_proven_rollback_is_not_an_unknown_outcome(  # noqa: ANN001
    candidate, logins, store, market, fence, events, eligibility, call: str  # noqa: F811
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    api = _ProvenRollback(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000)

    with pytest.raises(IntentStoreUnavailable):
        if call == "admit":
            admit(build(api, fence, events), market, intent_id)
        else:
            PostgresIntentAbort(manager_unit(logins, _ProvenRollback), eligibility=eligibility).abort(intent_id=intent_id)

    _unchanged(candidate, intent_id)
    assert store.read_intent(intent_id=intent_id, client_id=market[0]).intent.state == "PENDING"


def _plain(logins: Logins) -> PostgresUnitOfWork:  # noqa: F811
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    return PostgresUnitOfWork(
        sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000
    )


# --- BA-12, BA-16, BA-26: the attached object -------------------------------------------------


def test_ba16_an_admitted_upload_pin_stays_transferred(candidate, store, storage, admission, market) -> None:  # noqa: ANN001
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    storage.pin(client, intent_id, ref)
    assert publish(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=ref))

    assert admit(admission, market, intent_id).result is AdmitResult.ADMITTED

    rejected(lambda: storage.pin(client, intent_id, ref), ArtifactErrorCode.ATTACHMENT_TRANSFERRED)
    rejected(lambda: storage.mark_delete(client, ref.object_id), ArtifactErrorCode.OBJECT_HELD)


def test_ba26_a_snapshot_pin_is_proven_through_its_lineage(candidate, store, storage, admission, market) -> None:  # noqa: ANN001
    client = market[0]
    original = finished_durable(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=original.object_id)).intent.intent_id
    copy = storage.complete_snapshot(storage.begin_snapshot(client, original, f"eintent-snapshot:{intent_id}"), "final-2")
    storage.pin(client, intent_id, copy.ref)
    assert publish(store, client, intent_id, terms(attachment=copy.ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=copy.ref))
    storage.mark_delete(client, original.object_id)  # the durable original may go: the copy is the attachment

    assert admit(admission, market, intent_id).result is AdmitResult.ADMITTED


def test_ba26_an_object_that_is_no_longer_what_the_pin_says_is_refused(  # noqa: ANN001
    candidate, store, storage, admission, market
) -> None:
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    storage.pin(client, intent_id, ref)
    assert publish(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=ref))
    with candidate.begin() as connection:  # what the pin and the quote both still say, the object no longer does
        connection.execute(text("UPDATE storage_objects SET state = 'DELETE_PENDING' WHERE id = :id"), {"id": ref.object_id})

    assert admit(admission, market, intent_id).result is AdmitResult.PIN_MISMATCH
    _unchanged(candidate, intent_id)


# --- BA-14: FIFO with TX-SUBMIT ---------------------------------------------------------------


def test_ba14_an_admitted_job_is_queued_behind_an_earlier_one_and_allocates_nothing(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    with candidate.begin() as connection:
        earlier = connection.execute(
            text(
                "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds,"
                " submitted_at, correlation_id) SELECT :c, id, worker_id, 1, 60, clock_timestamp(), :corr"
                " FROM gpu_listings RETURNING enqueue_seq"
            ),
            {"c": market[0], "corr": uuid4()},
        ).scalar_one()
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    job_id = admit(admission, market, intent_id).job_id

    with candidate.connect() as connection:
        later = connection.execute(text("SELECT enqueue_seq FROM jobs WHERE id = :id"), {"id": job_id}).scalar_one()
        queued = connection.execute(text("SELECT count(*) FROM jobs WHERE status = 'QUEUED'")).scalar_one()
    assert later > earlier and queued == 2
    assert counts(candidate)["allocations"] == 0


# --- R292-02: the evidence of the finalized BIND --------------------------------------------


def test_the_checkpoint_block_reaches_the_event_check(candidate, store, admission, market, events) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    assert admit(admission, market, intent_id).result is AdmitResult.ADMITTED
    assert events.checkpoint_blocks == [12]


def test_a_retryable_event_absence_is_a_result_and_decides_nothing(  # noqa: ANN001
    candidate, store, admission, market, events
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    events.refusal = AdmitResult.ESCROW_NOT_FINALIZED

    assert admit(admission, market, intent_id).result is AdmitResult.ESCROW_NOT_FINALIZED
    _unchanged(candidate, intent_id)


def test_a_binding_event_of_the_wrong_kind_is_an_integrity_failure(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), binding_topic=FUNDED_TOPIC)  # the BOUND row's event is not a binding event

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


def test_a_quote_for_a_stream_the_manifest_does_not_pin_is_an_integrity_failure(  # noqa: ANN001
    candidate, unit, store, market, fence, events
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    other = DeploymentKey(31337, b"\x77" * 20, b"\x88" * 32)

    with pytest.raises(TrustedStateFailure):
        admit(build(unit, fence, events, other), market, intent_id)
    _unchanged(candidate, intent_id)


# --- R292-03: two capabilities, enforced by the database --------------------------------------


def _refused(engine: Engine, statement: str, **values: object) -> None:  # noqa: F811
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text(statement), values)


def test_the_api_login_cannot_abort_an_intent_by_direct_sql(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    _refused(
        api,
        "UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp() WHERE intent_id = :id",
        id=intent_id,
    )
    _unchanged(candidate, intent_id)


def test_the_manager_login_cannot_admit_or_name_a_job(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    with candidate.begin() as connection:
        job = connection.execute(
            text(
                "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds, submitted_at,"
                " correlation_id) SELECT :c, id, worker_id, 1, 60, clock_timestamp(), :corr FROM gpu_listings"
                " RETURNING id"
            ),
            {"c": market[0], "corr": uuid4()},
        ).scalar_one()
    manager = logins.track(create_engine(logins.url(MANAGER_LOGIN), connect_args={"options": "-c role=gpm_manager_rw"}))

    _refused(
        manager,
        "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job"
        " WHERE intent_id = :id",
        id=intent_id,
        job=job,
    )
    assert decision(candidate, intent_id) == ("PENDING", None, False)


@pytest.mark.parametrize(
    "statement",
    (
        "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp() WHERE intent_id = :id",
        "UPDATE escrow_intents SET job_id = gen_random_uuid() WHERE intent_id = :id",
        "UPDATE escrow_intents SET decided_at = clock_timestamp() WHERE intent_id = :id",
        "UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp(), job_id = gen_random_uuid()"
        " WHERE intent_id = :id",
    ),
    ids=("admitted-without-job", "job-alone", "time-alone", "abort-with-job"),
)
def test_the_decision_guard_refuses_a_wrong_statement_shape(candidate, logins, store, market, statement: str) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    _refused(api, statement, id=intent_id)
    _unchanged(candidate, intent_id)


def test_an_unquoted_or_unsigned_intent_cannot_be_written_admitted(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    with candidate.begin() as connection:
        job = connection.execute(
            text(
                "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds, submitted_at,"
                " correlation_id) SELECT :c, id, worker_id, 1, 60, clock_timestamp(), :corr FROM gpu_listings"
                " RETURNING id"
            ),
            {"c": market[0], "corr": uuid4()},
        ).scalar_one()
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    _refused(
        api,
        "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job"
        " WHERE intent_id = :id",
        id=intent_id,
        job=job,
    )
    assert decision(candidate, intent_id) == ("PENDING", None, False)


def test_an_ineligible_abort_decides_nothing(candidate, store, aborter, eligibility, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    eligibility.value = False

    assert aborter.abort(intent_id=intent_id).result is AbortResult.NOT_ELIGIBLE
    assert eligibility.asked == 1
    _unchanged(candidate, intent_id)
    eligibility.value = True
    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED


def test_a_decided_abort_replay_does_not_ask_again(candidate, store, aborter, eligibility, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED
    asked = eligibility.asked

    assert aborter.abort(intent_id=intent_id).result is AbortResult.ALREADY_ABORTED
    assert eligibility.asked == asked


# --- R292-04: the signature-free readback shows the decision ---------------------------------


def test_the_readback_shows_the_exact_job_and_the_decision_time(  # noqa: ANN001
    candidate, store, admission, aborter, market
) -> None:
    admitted_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    undecided = store.read_intent(intent_id=admitted_id, client_id=market[0]).intent
    assert (undecided.job_id, undecided.decided_at) == (None, None)

    outcome = admit(admission, market, admitted_id)

    seen = store.read_intent(intent_id=admitted_id, client_id=market[0]).intent
    assert (seen.state, seen.job_id) == ("ADMITTED", outcome.job_id) and seen.decided_at is not None
    aborted_id = store.create_intent(new_intent(market, request_key="request-key-2")).intent.intent_id
    assert aborter.abort(intent_id=aborted_id).result is AbortResult.ABORTED
    gone = store.read_intent(intent_id=aborted_id, client_id=market[0]).intent
    assert (gone.state, gone.job_id) == ("ABORTED_NO_JOB", None) and gone.decided_at is not None


def test_a_binding_event_of_another_escrow_is_an_integrity_failure(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), binding_escrow=b"\x99" * 32)  # a valid BIND, but of another escrow

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


# --- BA-05b: the quote must still be the current offer ----------------------------------------


@pytest.mark.parametrize("change", ("price", "total"), ids=("price-and-versions", "listing-version"))
def test_ba05b_a_changed_price_or_listing_version_refuses(candidate, store, admission, market, change: str) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    column = "price_per_gpu_second_base_units = 3" if change == "price" else "total_gpu_count = 5"
    with candidate.begin() as connection:
        connection.execute(text(f"UPDATE gpu_listings SET {column}"))  # the version trigger moves the versions

    assert admit(admission, market, intent_id).result is AdmitResult.LISTING_CHANGED
    _unchanged(candidate, intent_id)


def test_ba05b_an_unchanged_offer_admits(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    assert admit(admission, market, intent_id).result is AdmitResult.ADMITTED


# --- R292-05: lineage negatives on a disposable fixture (the owner engine forges what no runtime role can write) ---


def _snapshot_intent(store, storage, market, candidate):  # noqa: ANN001, ANN202
    client = market[0]
    original = finished_durable(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=original.object_id)).intent.intent_id
    copy = storage.complete_snapshot(storage.begin_snapshot(client, original, f"eintent-snapshot:{intent_id}"), "final-2")
    storage.pin(client, intent_id, copy.ref)
    assert publish(store, client, intent_id, terms(attachment=copy.ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=copy.ref))
    return intent_id, original, copy


@pytest.mark.parametrize(
    "forge",
    (
        "UPDATE storage_objects SET source_content_version = 'forged-version' WHERE id = :copy",
        "UPDATE storage_objects SET content_version = 'moved-on-version' WHERE id = :original",
        "UPDATE storage_objects SET sha256 = repeat('a', 64) WHERE id = :original",
        "UPDATE storage_objects SET size_bytes = size_bytes + 1 WHERE id = :original",
        "UPDATE storage_objects SET owner_id = (SELECT id FROM users WHERE id <> :client LIMIT 1) WHERE id = :original",
        "UPDATE storage_objects SET purpose = 'TEMP_JOB' WHERE id = :original",
    ),
    ids=("version-forged", "source-moved-on", "source-hash", "source-size", "source-owner", "source-purpose"),
)
def test_r292_05_a_wrong_lineage_is_refused_and_the_decision_is_preserved(  # noqa: ANN001
    candidate, store, storage, admission, market, forge: str
) -> None:
    intent_id, original, copy = _snapshot_intent(store, storage, market, candidate)
    with candidate.begin() as connection:
        connection.execute(
            text(forge), {"copy": copy.ref.object_id, "original": original.object_id, "client": market[0]}
        )

    assert admit(admission, market, intent_id).result is AdmitResult.PIN_MISMATCH
    _unchanged(candidate, intent_id)


def test_r292_05_admission_and_a_delete_of_the_pinned_object_serialize(  # noqa: ANN001
    candidate, unit, store, storage, market, fence, events
) -> None:
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    storage.pin(client, intent_id, ref)
    assert publish(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=ref))
    first = build(unit, fence, events)

    admitted, deleted = race(
        lambda: admit(first, market, intent_id), lambda: storage.mark_delete(client, ref.object_id)
    )

    state = decision(candidate, intent_id)[0]
    if state == "ADMITTED":  # the pin is transferred: the delete was refused
        assert admitted.result is AdmitResult.ADMITTED and isinstance(deleted, Exception)
    else:  # the delete won: the object is no longer what the pin says, nothing was written
        assert admitted.result is AdmitResult.PIN_MISMATCH and not isinstance(deleted, Exception)
        _unchanged(candidate, intent_id)


# --- placeholders: each names what it waits for -----------------------------------------------

_WAITING = {
    "BA-01": "G3 candidate DDL (guard extension, deferred checks, readiness pin): TV2_B_ADMIT_G3_CANDIDATE.md",
    "BA-07": "B04B-P #285: provider projection, registry stream and provider wallet lock",
    "BA-08": "the Worker hold writer fixtures of test_worker_security_hold_postgres, in a follow-up",
    "BA-17": "G3 candidate G-3: the Manager BIND path and its RLS policy",
    "BA-18": "G3 candidate CUT-1..CUT-4: the funded-mode backstop on jobs INSERT",
    "BA-22": "B04B-P #285: the registry stream, and a quarantine writer for both streams",
    "BA-25": "Agent B relay seam (Q18) and B-SETTLE #290: first-attempt authorization and the refund obligation",
    "BA-23b": "the production BIND-event seam: canonical action id and digest of the intent's BIND (G3 candidate C-6, relay seam)",
    "BA-27": "B-CLEAN and the G3 candidate G-6: the admitted pin lifecycle and purge",
    "BA-29": "G3 candidate G-4: the Manager/Maintenance abort capability and discovery",
}


@pytest.mark.parametrize("test_id", sorted(_WAITING))
def test_placeholder(test_id: str) -> None:
    pytest.skip(f"{test_id} is NOT_RUN: waits for {_WAITING[test_id]}")
