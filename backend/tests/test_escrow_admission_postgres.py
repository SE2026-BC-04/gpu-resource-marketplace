"""B-ADMIT admission and abort on real PostgreSQL. PROPOSED, written and not run.

The adapters (``repositories/escrow_admission.py``) call two ``SECURITY DEFINER`` functions of the dedicated owner role
``gpm_admission_owner`` and a decision guard: migration ``0026_b_admit_admission`` installs them (exact text:
``common/admission_capability.py``). ``b_admit_candidate_sql.py`` holds only what the deployment (manifest pin) and the
G4 activation (cutover marker, abort gate) would replace, applied by the owner connection as a test device. ``gpm_api_app`` admits, ``gpm_manager_app`` aborts, and neither holds a table grant on the decision columns.
Anything that waits on B04B-P (#295), B-SETTLE (#290), B-CLEAN or the relay is a skipped placeholder that names its
dependency, never a pass. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are
NOT_RUN. Fixture authority (the owner engine, ``session_replication_role = replica`` for chain rows) is a test device
and is never a production write path.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from b_admit_candidate_sql import (
    ABORT_SIGNATURE,
    ADMIT_SIGNATURE,
    freshness_bound_body,
    gate_body,
    marker_body,
    pin_body,
    registry_pin_body,
)
from dispute_pg_support import blocked_on_lock, wait_for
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

CORRELATION = UUID(int=99)
FUNDED_TOPIC = (0xF1).to_bytes(32, "big")  # stand-ins for the pinned topic0 of EscrowFunded and EscrowBound
BOUND_TOPIC = (0xB0).to_bytes(32, "big")
REGISTRY = DeploymentKey(31337, b"\x33" * 20, b"\xee" * 32)  # the GPURegistry stream of the manifest (not the JobEscrow's)
REGISTERED_TOPIC = (0xA7).to_bytes(32, "big")
ACTION_ID = b"\xa1" * 32  # the canonical identity and digest the BIND action of an intent carries
ACTION_DIGEST = b"\xa2" * 32


class _ProvenRollback(PostgresUnitOfWork):
    """Runs every statement and reports that PostgreSQL proved the COMMIT failed (simulated)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        return CommitRolledBack("40001", super().write(lambda tx: Abandon(work(tx)), report=report).value)


REVISION = "0026_b_admit_admission"


@pytest.fixture
def database(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    """The disposable database migrated to the capability revision (shadows the E-INTENT fixture of the same name)."""
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def shipped(database: Engine) -> Engine:
    """The migrated database with the installations the deployment and the G4 revision would make, and nothing else:
    ``gpm_admission_owner`` holds exactly the privileges the revision grants (no ``workers (user_id)``)."""
    with database.begin() as connection:
        set_pin(connection, terms().deployment)
        set_registry(connection, REGISTRY, "1 hour")
        connection.exec_driver_sql(gate_body(True))
    return database


@pytest.fixture
def candidate(shipped: Engine) -> Engine:
    """``shipped`` plus the one test device that is NOT part of this revision: the request for ``SELECT (user_id)`` on
    ``workers`` is separate (TV1, #292), so the admission success paths run with the grant the owner would hold if that
    request is approved. Fixture authority only; ``shipped`` shows the revision without it."""
    with shipped.begin() as connection:
        connection.exec_driver_sql("GRANT SELECT (user_id) ON public.workers TO gpm_admission_owner")
    return shipped


def set_pin(connection: Connection, stream: DeploymentKey) -> None:
    """The deployment's installation of the manifest pin (fixture authority; the shipped body pins nothing)."""
    connection.exec_driver_sql(pin_body(stream.chain_id, stream.contract, stream.deployment_id, BOUND_TOPIC))


def set_registry(connection: Connection, stream: DeploymentKey, bound: str | None) -> None:
    """The deployment's installation of the registry pin and the owner-controlled freshness bound (fixture authority;
    the shipped bodies pin nothing and approve no bound)."""
    connection.exec_driver_sql(registry_pin_body(stream.chain_id, stream.contract, stream.deployment_id))
    connection.exec_driver_sql(freshness_bound_body(bound))


def build(unit: PostgresUnitOfWork) -> PostgresIntentAdmission:  # noqa: F811
    return PostgresIntentAdmission(unit)


def manager_unit(logins: Logins, unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresUnitOfWork:  # noqa: F811
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN)))
    return unit_class(sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000)


@pytest.fixture
def admission(candidate: Engine, unit: PostgresUnitOfWork) -> PostgresIntentAdmission:  # noqa: F811
    return build(unit)


@pytest.fixture
def aborter(candidate: Engine, logins: Logins) -> PostgresIntentAbort:  # noqa: F811
    return PostgresIntentAbort(manager_unit(logins))


def _chain_block(connection: Connection, stream: DeploymentKey, number: int) -> None:
    connection.execute(
        text(
            "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
            " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, :number)"
        ),
        _key(stream) | {"number": number, "hash": number.to_bytes(32, "big"), "parent": (number - 1).to_bytes(32, "big")},
    )


def _chain_event(
    connection: Connection,
    stream: DeploymentKey,
    number: int,
    topics: list[bytes],
    *,
    action: tuple[bytes, bytes] | None = None,
) -> bytes:
    tx = (1000 + number).to_bytes(32, "big")
    connection.execute(
        text(
            "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number, block_hash,"
            " topics, data, action_id, action_digest) VALUES (:chain, :tx, 0, :contract, :deployment, :number, :hash,"
            " :topics, :data, :action_id, :action_digest)"
        ),
        _key(stream)
        | {
            "tx": tx,
            "number": number,
            "hash": number.to_bytes(32, "big"),
            "topics": topics,
            "data": b"" if action is None else action[1],
            "action_id": None if action is None else action[0],
            "action_digest": None if action is None else action[1],
        },
    )
    return tx


def _key(stream: DeploymentKey) -> dict[str, object]:
    return {"chain": stream.chain_id, "contract": stream.contract, "deployment": stream.deployment_id}


def _intent_of(connection: Connection, escrow_id: bytes) -> UUID | None:
    return connection.execute(
        text("SELECT intent_id FROM escrow_intents WHERE escrow_id = :escrow"), {"escrow": escrow_id}
    ).scalar()


def seed_provider(owner: Engine, value: QuoteTerms) -> None:
    """What the Indexer would have projected for the intent's Worker: the finalized, active registration on the registry
    stream, the Worker account's ACTIVE binding for the payee, a checkpoint at the registration block and the verified
    observation of that very head. Rows are written by the owner with triggers off: fixture authority."""
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        if connection.execute(
            text(
                "SELECT 1 FROM provider_registrations p JOIN gpu_listings l ON l.worker_id = p.worker_id"
                " JOIN escrow_intents i ON i.listing_id = l.id WHERE i.escrow_id = :escrow"
            ),
            {"escrow": value.escrow_id},
        ).first() is not None:
            return  # the E-INTENT ``market`` fixture already projected the same registry facts (its NEW commit needs them)
        worker, account = connection.execute(
            text(
                "SELECT w.id, w.user_id FROM escrow_intents i JOIN gpu_listings l ON l.id = i.listing_id"
                " JOIN workers w ON w.id = l.worker_id WHERE i.escrow_id = :escrow"
            ),
            {"escrow": value.escrow_id},
        ).one()
        binding = UUID(int=0x5EED)
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, :chain, :address, 1)"
            ),
            {"id": binding, "user": account, "chain": REGISTRY.chain_id, "address": value.payee},
        )
        _chain_block(connection, REGISTRY, 20)
        _chain_block(connection, REGISTRY, 21)
        registered = _chain_event(connection, REGISTRY, 21, [REGISTERED_TOPIC, value.provider_ref])
        connection.execute(
            text(
                "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number, block_number,"
                " block_hash) VALUES (:chain, :contract, :deployment, 20, 21, :hash)"
            ),
            _key(REGISTRY) | {"hash": (21).to_bytes(32, "big")},
        )
        connection.execute(
            text(
                "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref,"
                " chain_version, chain_active, wallet, wallet_binding_id, wallet_binding_version, block_number, tx_hash,"
                " log_index) VALUES (:id, :worker, :chain, :contract, :deployment, :ref, :version, true, :wallet,"
                " :binding, 1, 21, :tx, 0)"
            ),
            _key(REGISTRY)
            | {
                "id": uuid4(),
                "worker": worker,
                "ref": value.provider_ref,
                "version": value.provider_version,
                "wallet": value.payee,
                "binding": binding,
                "tx": registered,
            },
        )
        connection.execute(
            text(
                "INSERT INTO indexer_stream_verifications (chain_id, contract, deployment_id, verified_block_number,"
                " verified_block_hash, verified_generation) VALUES (:chain, :contract, :deployment, 21, :hash, 0)"
            ),
            _key(REGISTRY) | {"hash": (21).to_bytes(32, "big")},
        )


def seed_escrow(owner: Engine, value: QuoteTerms, *, provider: bool = True, **chain: object) -> None:  # noqa: F811
    """The chain facts (``seed_chain``) and, unless ``provider`` is false, the registry facts of the Worker."""
    seed_chain(owner, value, **chain)
    if provider:
        seed_provider(owner, value)


def seed_chain(
    owner: Engine,
    value: QuoteTerms,
    *,
    state: int = 2,
    checkpoint: bool = True,
    bind: str = "ok",
    **override: object,  # noqa: F811
) -> None:
    """What the Indexer and the relay would have projected: a started stream, one escrow (``FUNDED`` or finalized
    ``BOUND``) and, for a bound escrow, the ``BIND`` action of the intent that the binding event closed.

    ``bind`` is ``ok``, ``none`` (no action), ``pending`` (an in-flight attempt, no closing event), ``other-escrow`` (the
    action's business id is another escrow), ``digest`` (the event carries another digest than the action) or
    ``wrong-kind`` (the matching key, action and digest, but the topic of another event kind).
    ``override`` changes a stored escrow column (``payee``, ``amount``). Chain rows are written by the owner with triggers
    off: fixture authority, not a production path.
    """
    stream = value.deployment
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        intent_id = _intent_of(connection, value.escrow_id)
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
        funding = _chain_event(connection, stream, 11, [FUNDED_TOPIC, value.escrow_id])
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
            event_digest = b"\xff" * 32 if bind == "digest" else ACTION_DIGEST
            kind = FUNDED_TOPIC if bind == "wrong-kind" else BOUND_TOPIC  # same key, action and digest, other kind
            binding = _chain_event(
                connection, stream, 12, [kind, value.escrow_id, ACTION_ID], action=(ACTION_ID, event_digest)
            )
            connection.execute(
                text(
                    "UPDATE chain_escrows SET state = 2, binding_tx_hash = :tx, binding_log_index = 0,"
                    " version = version + 1 WHERE escrow_id = :escrow"
                ),
                {"tx": binding, "escrow": value.escrow_id},
            )
            advanced = 12
        if bind != "none" and intent_id is not None and state >= 1:
            closed = state == 2 and bind != "pending"
            connection.execute(
                text(
                    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                    " calldata, call_fingerprint, expected_digest, business_id, obligation_id, state,"
                    " close_block_number, close_block_hash, close_digest, event_tx_hash, event_log_index)"
                    " VALUES (:id, :chain, :contract, :deployment, :action, 'BIND', :selector, :calldata, :fingerprint,"
                    " :digest, :business, :obligation, :state, :block, :block_hash, :close_digest, :event_tx, :event_log)"
                ),
                _key(stream)
                | {
                    "id": uuid4(),
                    "action": ACTION_ID,
                    "selector": b"\x01\x02\x03\x04",
                    "calldata": b"\x01\x02\x03\x04",
                    "fingerprint": b"\x07" * 32,
                    "digest": ACTION_DIGEST,
                    "business": b"\x99" * 32 if bind == "other-escrow" else value.escrow_id,
                    "obligation": intent_id,
                    "state": "SUCCEEDED" if closed else "PENDING",
                    "block": 12 if closed else None,
                    "block_hash": (12).to_bytes(32, "big") if closed else None,
                    "close_digest": b"\x05" * 32 if closed else None,
                    "event_tx": binding if closed else None,
                    "event_log": 0 if closed else None,
                },
            )
        if checkpoint:
            connection.execute(
                text(
                    "UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h WHERE chain_id = :chain"
                    " AND contract = :contract AND deployment_id = :deployment"
                ),
                _key(stream) | {"n": advanced, "h": advanced.to_bytes(32, "big")},
            )


def seed_next_bound_escrow(owner: Engine, value: QuoteTerms, action_id: bytes) -> None:  # noqa: F811
    """A second finalized ``BOUND`` escrow on the stream ``seed_chain`` started, in its blocks 13 and 14 (fixture authority)."""
    stream = value.deployment
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        _chain_block(connection, stream, 13)
        funding = _chain_event(connection, stream, 13, [FUNDED_TOPIC, value.escrow_id])
        _chain_block(connection, stream, 14)
        binding = _chain_event(
            connection, stream, 14, [BOUND_TOPIC, value.escrow_id, action_id], action=(action_id, ACTION_DIGEST)
        )
        connection.execute(
            text(
                "INSERT INTO chain_escrows (chain_id, contract, deployment_id, escrow_id, payer, payee, amount,"
                " expires_at, state, funding_tx_hash, funding_log_index, binding_tx_hash, binding_log_index, version)"
                " VALUES (:chain, :contract, :deployment, :escrow, :payer, :payee, CAST(:amount AS numeric), :expires, 2,"
                " :funding, 0, :binding, 0, 2)"
            ),
            _key(stream)
            | {
                "escrow": value.escrow_id,
                "payer": value.payer,
                "payee": value.payee,
                "amount": str(value.amount),
                "expires": value.expires_at,
                "funding": funding,
                "binding": binding,
            },
        )
        connection.execute(
            text(
                "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                " calldata, call_fingerprint, expected_digest, business_id, obligation_id, state, close_block_number,"
                " close_block_hash, close_digest, event_tx_hash, event_log_index) VALUES (:id, :chain, :contract,"
                " :deployment, :action, 'BIND', :selector, :selector, :fingerprint, :digest, :business, :obligation,"
                " 'SUCCEEDED', 14, :block_hash, :close_digest, :event_tx, 0)"
            ),
            _key(stream)
            | {
                "id": uuid4(),
                "action": action_id,
                "selector": b"\x01\x02\x03\x04",
                "fingerprint": b"\x08" * 32,
                "digest": ACTION_DIGEST,
                "business": value.escrow_id,
                "obligation": _intent_of(connection, value.escrow_id),
                "block_hash": (14).to_bytes(32, "big"),
                "close_digest": b"\x05" * 32,
                "event_tx": binding,
            },
        )
        connection.execute(
            text(
                "UPDATE indexer_checkpoints SET block_number = 14, block_hash = :hash WHERE chain_id = :chain"
                " AND contract = :contract AND deployment_id = :deployment"
            ),
            _key(stream) | {"hash": (14).to_bytes(32, "big")},
        )


def expire(owner: Engine, intent_id: UUID) -> None:  # noqa: F811
    """Fixture authority: the admission deadline has passed (``admit_by`` is a frozen request column)."""
    with owner.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "UPDATE escrow_intents SET created_at = clock_timestamp() - interval '2 seconds',"
                " admit_by = clock_timestamp() - interval '1 second' WHERE intent_id = :id"  # admit_by > created_at (CHECK)
            ),
            {"id": intent_id},
        )


def funded_intent(store: PostgresEscrowIntentStore, market: tuple[UUID, UUID], **terms_override: object) -> UUID:  # noqa: F811
    """A published quote, ready to be admitted once the chain says BOUND."""
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    assert publish(store, market[0], intent_id, terms(**terms_override)).result is QuoteResult.PUBLISHED
    return intent_id


def counts(owner: Engine) -> dict[str, int]:  # noqa: F811
    with owner.connect() as connection:
        return {
            name: connection.execute(text(f"SELECT count(*) FROM {name}{where}")).scalar_one()
            for name, where in (
                ("jobs", ""),
                ("simulation_references", ""),
                ("allocations", ""),
                # The seeded BIND action is the fixture's own row: admission and abort write no chain action of any kind.
                ("chain_actions", " WHERE kind <> 'BIND'"),
            )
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


def test_ba03_two_admissions_of_one_intent_make_one_job(candidate, unit, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first, second = build(unit), build(unit)

    outcomes = race(lambda: admit(first, market, intent_id), lambda: admit(second, market, intent_id))

    results = sorted(str(outcome.result) for outcome in outcomes)
    assert results == [AdmitResult.ADMITTED, AdmitResult.ALREADY_ADMITTED]
    assert counts(candidate)["jobs"] == 1
    assert outcomes[0].job_id == outcomes[1].job_id


def test_bacc_r03_b02_competing_admissions_of_two_intents_make_one_job_each(  # noqa: ANN001
    candidate, unit, store, market
) -> None:
    """B-ACC R03/B02: two intents of one Listing, each admitted twice at once. One queued Job per intent, no shared Job."""
    first = funded_intent(store, market)
    other = terms(escrow_id=b"\x0c" * 32)
    second = store.create_intent(new_intent(market, request_key="request-key-2")).intent.intent_id
    assert publish(store, market[0], second, other).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms())
    seed_next_bound_escrow(candidate, other, b"\xa3" * 32)

    intents = (first, second, first, second)
    outcomes = race(*[lambda intent=intent: admit(build(unit), market, intent) for intent in intents])

    jobs = {}
    for intent in (first, second):
        mine = [outcome for outcome, name in zip(outcomes, intents, strict=True) if name == intent]
        assert sorted(str(outcome.result) for outcome in mine) == [AdmitResult.ADMITTED, AdmitResult.ALREADY_ADMITTED]
        assert mine[0].job_id == mine[1].job_id
        assert decision(candidate, intent) == ("ADMITTED", mine[0].job_id, True)
        jobs[intent] = mine[0].job_id
    assert jobs[first] != jobs[second]
    assert counts(candidate) == {"jobs": 2, "simulation_references": 2, "allocations": 0, "chain_actions": 0}
    with candidate.connect() as connection:
        queued = connection.execute(text("SELECT id, enqueue_seq FROM jobs WHERE status = 'QUEUED'")).all()
    assert {row.id for row in queued} == set(jobs.values()) and len({row.enqueue_seq for row in queued}) == 2


def test_ba04_a_decided_replay_checks_nothing_afresh(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first = admit(admission, market, intent_id)
    revoke_binding(candidate)
    with candidate.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED'"))

    again = admit(admission, market, intent_id)

    assert (again.result, again.job_id) == (AdmitResult.ALREADY_ADMITTED, first.job_id)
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


def test_ba05_a_paused_listing_refuses(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        connection.execute(text("UPDATE gpu_listings SET status = 'PAUSED'"))

    assert admit(admission, market, intent_id).result is AdmitResult.LISTING_UNAVAILABLE
    _unchanged(candidate, intent_id)


def test_the_listing_must_still_hold_the_requested_gpus(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = store.create_intent(new_intent(market, requested_gpu_count=4)).intent.intent_id
    value = terms(amount=480)  # price 2 x 4 GPUs x 60 seconds
    assert publish(store, market[0], intent_id, value).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, value)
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


def test_ba09_the_deadline_is_read_after_the_intent_lock_wait(candidate, unit, market) -> None:  # noqa: ANN001
    store = PostgresEscrowIntentStore(
        unit, admission_ttl=timedelta(seconds=2), registry=REGISTRY, registry_freshness_bound=timedelta(hours=1)
    )
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    admission = build(unit)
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
        ("bind-missing", TrustedStateFailure),
        ("bind-other-escrow", TrustedStateFailure),
        ("bind-digest", TrustedStateFailure),
        ("bind-wrong-kind", TrustedStateFailure),
        ("bind-pending", AdmitResult.ESCROW_NOT_FINALIZED),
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
    elif setup == "bind-missing":
        seed_escrow(candidate, value, bind="none")
    elif setup == "bind-other-escrow":
        seed_escrow(candidate, value, bind="other-escrow")
    elif setup == "bind-digest":
        seed_escrow(candidate, value, bind="digest")
    elif setup == "bind-wrong-kind":
        seed_escrow(candidate, value, bind="wrong-kind")
    elif setup == "bind-pending":
        seed_escrow(candidate, value, bind="pending")
    elif setup == "other-payee":
        seed_escrow(candidate, value, payee=b"\x09" * 20)
    elif setup == "other-amount":
        seed_escrow(candidate, value, amount="5")
    elif setup == "quarantined":
        seed_escrow(candidate, value)
        with candidate.begin() as connection:
            # fixture authority: the checkpoint fence trigger of 0025 asks a real writer for the stream fence
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(
                text(
                    "UPDATE indexer_checkpoints SET quarantine_reason = 'TEST_FAULT', generation = generation + 1"
                    " WHERE contract = :contract"
                ),
                {"contract": value.deployment.contract},  # the JobEscrow stream; the registry stream stays healthy
            )
    else:  # no JobEscrow stream at all (blocks cannot exist without a checkpoint), so there is no checkpoint to read
        seed_provider(candidate, value)  # the registry facts are fine: the refusal under test is the missing stream

    if isinstance(expected, AdmitResult):
        assert admit(admission, market, intent_id).result is expected
    else:
        with pytest.raises(expected):
            admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


# --- BA-11, BA-28: abort ----------------------------------------------------------------------


def test_ba11_admission_and_abort_never_both_win(candidate, unit, store, market, aborter) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    expire(candidate, intent_id)  # an abort is eligible only after the deadline, and an admission is refused then
    first = build(unit)

    admitted, aborted = race(lambda: admit(first, market, intent_id), lambda: aborter.abort(intent_id=intent_id))

    assert decision(candidate, intent_id)[0] == "ABORTED_NO_JOB"
    assert aborted.result is AbortResult.ABORTED
    assert admitted.result in (AdmitResult.DEADLINE_PASSED, AdmitResult.ALREADY_ABORTED)
    assert counts(candidate)["jobs"] == 0


def test_ba11_an_admission_that_commits_first_blocks_the_abort(candidate, store, admission, aborter, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    outcome = admit(admission, market, intent_id)
    expire(candidate, intent_id)

    aborted = aborter.abort(intent_id=intent_id)

    assert (aborted.result, aborted.job_id) == (AbortResult.ALREADY_ADMITTED, outcome.job_id)
    assert decision(candidate, intent_id)[0] == "ADMITTED" and counts(candidate)["jobs"] == 1


def test_ba11_an_aborted_intent_is_never_admitted(candidate, store, admission, aborter, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    expire(candidate, intent_id)

    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED
    assert admit(admission, market, intent_id).result is AdmitResult.ALREADY_ABORTED
    assert aborter.abort(intent_id=intent_id).result is AbortResult.ALREADY_ABORTED
    assert decision(candidate, intent_id)[0] == "ABORTED_NO_JOB" and counts(candidate)["jobs"] == 0


def test_ba28_an_intent_without_terms_can_be_aborted_and_a_held_lock_elsewhere_does_not_block_it(  # noqa: ANN001
    candidate, store, aborter, market
) -> None:
    intent_id = store.create_intent(new_intent(market)).intent.intent_id
    expire(candidate, intent_id)  # no early abort: even an unquoted intent waits for its deadline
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
    candidate, logins, store, market, unit_class: type[PostgresUnitOfWork], call: str  # noqa: F811
) -> None:
    committed = unit_class is _LostAfterCommit
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    if call == "abort":
        expire(candidate, intent_id)
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    lost_admit = build(
        unit_class(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000)
    )
    lost_abort = PostgresIntentAbort(manager_unit(logins, unit_class))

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
        again = admit(build(_plain(logins)), market, intent_id)
        assert again.result is (AdmitResult.ALREADY_ADMITTED if committed else AdmitResult.ADMITTED)
        assert (again.job_id == seen.job_id) if committed else again.job_id is not None
    else:
        good = PostgresIntentAbort(manager_unit(logins))
        assert good.abort(intent_id=intent_id).result is (AbortResult.ALREADY_ABORTED if committed else AbortResult.ABORTED)
    assert counts(candidate)["jobs"] == (1 if call == "admit" else 0)


@pytest.mark.parametrize("call", ("admit", "abort"))
def test_a_proven_rollback_is_not_an_unknown_outcome(  # noqa: ANN001
    candidate, logins, store, market, call: str  # noqa: F811
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    if call == "abort":
        expire(candidate, intent_id)
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    api = _ProvenRollback(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=5000, statement_timeout_ms=5000)

    with pytest.raises(IntentStoreUnavailable):
        if call == "admit":
            admit(build(api), market, intent_id)
        else:
            PostgresIntentAbort(manager_unit(logins, _ProvenRollback)).abort(intent_id=intent_id)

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


def test_a_quote_for_a_stream_the_manifest_does_not_pin_is_an_integrity_failure(candidate, admission, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        set_pin(connection, DeploymentKey(31337, b"\x77" * 20, b"\x88" * 32))

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


def test_an_unpinned_deployment_fails_closed(candidate, admission, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:  # the shipped, inert body of the pin: no row
        connection.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION public.fn_job_escrow_pin() RETURNS TABLE (p_chain bigint, p_contract bytea,"
            " p_deployment bytea, p_bound_topic bytea) LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp"
            " AS $pin$ SELECT NULL::bigint, NULL::bytea, NULL::bytea, NULL::bytea WHERE false $pin$"
        )

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


# --- R292-03: two capabilities, enforced by the database --------------------------------------


def _refused(engine: Engine, statement: str, **values: object) -> None:  # noqa: F811
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text(statement), values)


_ABORT_SQL = "UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = clock_timestamp() WHERE intent_id = :id"
_ADMIT_SQL = (
    "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job WHERE intent_id = :id"
)


def _stray_job(owner: Engine, client: UUID) -> UUID:  # noqa: F811
    with owner.begin() as connection:
        return connection.execute(
            text(
                "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds, submitted_at,"
                " correlation_id) SELECT :c, id, worker_id, 1, 60, clock_timestamp(), :corr FROM gpu_listings"
                " RETURNING id"
            ),
            {"c": client, "corr": uuid4()},
        ).scalar_one()


def test_the_api_login_cannot_abort_by_direct_sql_or_by_the_abort_function(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    _refused(api, _ABORT_SQL, id=intent_id)
    _refused(api, "SELECT * FROM public.fn_abort_intent(:id)", id=intent_id)
    _unchanged(candidate, intent_id)


def test_the_manager_login_cannot_admit_by_direct_sql_or_by_the_admit_function(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    job = _stray_job(candidate, market[0])
    manager = logins.track(create_engine(logins.url(MANAGER_LOGIN), connect_args={"options": "-c role=gpm_manager_rw"}))

    _refused(manager, _ADMIT_SQL, id=intent_id, job=job)
    _refused(
        manager,
        "SELECT * FROM public.fn_admit_intent(:id, :c, :corr, :job, :w, 31337, :k, :d, 1, 60, 1, 'a', 'SUCCESS', NULL, 'x')",
        id=intent_id,
        c=market[0],
        corr=uuid4(),
        job=uuid4(),
        w=uuid4(),
        k=b"\x00" * 20,
        d=b"\x00" * 32,
    )
    assert decision(candidate, intent_id) == ("PENDING", None, False)


@pytest.mark.parametrize("role", ("gpm_api_rw", "gpm_manager_rw"))
@pytest.mark.parametrize("decide", ("abort", "admit-linking-an-existing-job"))
def test_the_guard_refuses_a_decision_even_when_a_stray_grant_exists(  # noqa: ANN001
    candidate, logins, store, market, role: str, decide: str
) -> None:
    """Defence in depth: a wrong grant must not be enough, because only the function owner may decide."""
    intent_id = funded_intent(store, market)
    job = _stray_job(candidate, market[0])  # a pre-existing matching Job, the link the review asked about
    login = API_LOGIN if role == "gpm_api_rw" else MANAGER_LOGIN
    with candidate.begin() as connection:
        connection.execute(text(f"GRANT UPDATE (state, decided_at, job_id) ON escrow_intents TO {role}"))
    try:
        engine = logins.track(create_engine(logins.url(login), connect_args={"options": f"-c role={role}"}))
        if decide == "abort":
            _refused(engine, _ABORT_SQL, id=intent_id)
        else:
            _refused(engine, _ADMIT_SQL, id=intent_id, job=job)
    finally:
        with candidate.begin() as connection:
            connection.execute(text(f"REVOKE UPDATE (state, decided_at, job_id) ON escrow_intents FROM {role}"))
    assert decision(candidate, intent_id) == ("PENDING", None, False)


@pytest.mark.parametrize(
    "statement",
    (
        "UPDATE escrow_intents SET job_id = gen_random_uuid() WHERE intent_id = :id",
        "UPDATE escrow_intents SET decided_at = clock_timestamp() WHERE intent_id = :id",
    ),
    ids=("job-alone", "time-alone"),
)
def test_the_decision_columns_never_move_alone(candidate, store, market, statement: str) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    with pytest.raises(DBAPIError), candidate.begin() as connection:  # even the owner
        connection.execute(text(statement), {"id": intent_id})
    _unchanged(candidate, intent_id)


@pytest.mark.parametrize("quoted", (True, False), ids=("quoted", "unquoted"))
def test_an_abort_is_ineligible_before_the_deadline(candidate, store, aborter, market, quoted: bool) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market) if quoted else store.create_intent(new_intent(market)).intent.intent_id

    assert aborter.abort(intent_id=intent_id).result is AbortResult.NOT_ELIGIBLE  # there is no early abort
    _unchanged(candidate, intent_id)
    expire(candidate, intent_id)
    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED


def test_an_abort_is_ineligible_while_a_bind_attempt_is_in_flight(candidate, store, aborter, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), state=1, bind="pending")
    expire(candidate, intent_id)

    assert aborter.abort(intent_id=intent_id).result is AbortResult.NOT_ELIGIBLE
    assert decision(candidate, intent_id) == ("PENDING", None, False)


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
    expire(candidate, aborted_id)
    assert aborter.abort(intent_id=aborted_id).result is AbortResult.ABORTED
    gone = store.read_intent(intent_id=aborted_id, client_id=market[0]).intent
    assert (gone.state, gone.job_id) == ("ABORTED_NO_JOB", None) and gone.decided_at is not None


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


def test_bacc_b02_the_version_recheck_waits_for_a_listing_writer_and_sees_its_change(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    """B-ACC BACC-10: admission rechecks the offer UNDER the Listing lock, not from a read before a writer committed."""
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    with ThreadPoolExecutor(max_workers=1) as pool:
        with candidate.begin() as writer:
            writer.execute(text("UPDATE gpu_listings SET price_per_gpu_second_base_units = 3"))
            running = pool.submit(admit, admission, market, intent_id)
            wait_for(lambda: blocked_on_lock(candidate, API_LOGIN), what="the admission at the Listing lock")
            assert not running.done()
        outcome = running.result(30)

    assert outcome.result is AdmitResult.LISTING_CHANGED
    _unchanged(candidate, intent_id)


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
        "UPDATE storage_objects SET sha256 = repeat('b', 64) WHERE id = :original",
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
    candidate, unit, store, storage, market
) -> None:
    client = market[0]
    ref = finished(storage, client).ref
    intent_id = store.create_intent(new_intent(market, attachment_object_id=ref.object_id)).intent.intent_id
    storage.pin(client, intent_id, ref)
    assert publish(store, client, intent_id, terms(attachment=ref)).result is QuoteResult.PUBLISHED
    seed_escrow(candidate, terms(attachment=ref))
    first = build(unit)

    admitted, deleted = race(
        lambda: admit(first, market, intent_id), lambda: storage.mark_delete(client, ref.object_id)
    )

    state = decision(candidate, intent_id)[0]
    if state == "ADMITTED":  # the pin is transferred: the delete was refused
        assert admitted.result is AdmitResult.ADMITTED and isinstance(deleted, Exception)
    else:  # the delete won: the object is no longer what the pin says, nothing was written
        assert admitted.result is AdmitResult.PIN_MISMATCH and not isinstance(deleted, Exception)
        _unchanged(candidate, intent_id)


# --- trusted inputs: a direct call with substituted arguments --------------------------------


def _direct_admit(engine: Engine, intent_id: UUID, client: UUID, worker: UUID, **override: object) -> object:  # noqa: F811
    arguments = {
        "i": intent_id,
        "c": client,
        "corr": uuid4(),
        "job": uuid4(),
        "w": worker,
        "n": 1,
        "d": 60,
        "seed": 1,
        "alg": "demo-v1",
        "out": "SUCCESS",
        "reason": None,
        "digest": "sha256:" + "0" * 64,
    } | override
    with engine.begin() as connection:
        return connection.execute(
            text("SELECT r_result FROM public.fn_admit_intent(:i, :c, :corr, :job, :w, :n, :d, :seed, :alg, :out, :reason, :digest)"),
            arguments,
        ).scalar_one()


def _worker_of(owner: Engine) -> UUID:  # noqa: F811
    with owner.connect() as connection:
        return connection.execute(text("SELECT worker_id FROM gpu_listings")).scalar_one()


def test_a_direct_call_with_substituted_inputs_fails_closed_and_writes_nothing(  # noqa: ANN001
    candidate, logins, store, market
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    worker = _worker_of(candidate)

    assert _direct_admit(api, intent_id, market[0], uuid4()) == "TRUSTED_STATE_FAILURE"  # another Worker
    assert _direct_admit(api, intent_id, market[0], worker, n=2) == "TRUSTED_STATE_FAILURE"  # another count
    assert _direct_admit(api, intent_id, market[0], worker, d=61) == "TRUSTED_STATE_FAILURE"  # another duration
    assert _direct_admit(api, intent_id, uuid4(), worker) == "INTENT_NOT_FOUND"  # another client
    _unchanged(candidate, intent_id)
    for bad in ({"digest": "not-a-digest"}, {"out": "MAYBE"}, {"out": "FAILED", "reason": None}):
        with pytest.raises(DBAPIError):
            _direct_admit(api, intent_id, market[0], worker, **bad)  # the table CHECKs refuse; the whole call rolls back
        _unchanged(candidate, intent_id)


def test_a_reused_job_id_rolls_the_whole_admission_back(candidate, logins, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    existing = _stray_job(candidate, market[0])
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    with pytest.raises(DBAPIError):
        _direct_admit(api, intent_id, market[0], _worker_of(candidate), job=existing)

    assert decision(candidate, intent_id) == ("PENDING", None, False)
    assert counts(candidate)["simulation_references"] == 0
    with candidate.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM audit_events WHERE subject_type = 'JOB'")).scalar_one() == 0


# --- the pinned boundary of the capability ---------------------------------------------------


def _function_facts(owner: Engine, signature: str) -> dict[str, object]:  # noqa: F811
    with owner.connect() as connection:
        row = connection.execute(
            text(
                "SELECT p.prosecdef, p.proconfig, pg_get_userbyid(p.proowner) AS owner, p.proacl::text AS acl"
                " FROM pg_proc p WHERE p.oid = CAST(:sig AS regprocedure)"
            ),
            {"sig": signature},
        ).one()
    return {"definer": row.prosecdef, "config": list(row.proconfig or []), "owner": row.owner, "acl": row.acl}


def test_the_capability_boundary_is_pinned_in_the_catalog(candidate) -> None:  # noqa: ANN001
    for signature, group in ((ADMIT_SIGNATURE, "gpm_api_rw"), (ABORT_SIGNATURE, "gpm_manager_rw")):
        facts = _function_facts(candidate, signature)
        assert facts["definer"] is True and facts["config"] == ["search_path=pg_catalog, pg_temp"]
        assert facts["owner"] == "gpm_admission_owner"  # the dedicated NOLOGIN owner, never the database owner
        acl = str(facts["acl"])
        assert f"{group}=X/gpm_admission_owner" in acl and "gpm_admission_owner=X/gpm_admission_owner" in acl
        assert "{=X" not in acl and ",=X" not in acl  # no PUBLIC entry
    with candidate.connect() as connection:
        grants = {
            (role, function): connection.execute(
                text("SELECT has_function_privilege(:role, CAST(:function AS regprocedure), 'EXECUTE')"),
                {"role": role, "function": function},
            ).scalar_one()
            for role in ("gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app")
            for function in (ADMIT_SIGNATURE, ABORT_SIGNATURE, "public.fn_job_escrow_pin()", "public.fn_funded_cutover_seq()")
        }
        decision_updates = connection.execute(
            text(
                "SELECT count(*) FROM information_schema.column_privileges WHERE table_name = 'escrow_intents'"
                " AND privilege_type = 'UPDATE' AND column_name IN ('state', 'decided_at', 'job_id')"
                " AND grantee IN ('gpm_api_rw', 'gpm_manager_rw', 'gpm_api_app', 'gpm_manager_app', 'PUBLIC')"
            )
        ).scalar_one()
    assert grants[("gpm_api_rw", ADMIT_SIGNATURE)] and not grants[("gpm_manager_rw", ADMIT_SIGNATURE)]
    assert grants[("gpm_manager_rw", ABORT_SIGNATURE)] and not grants[("gpm_api_rw", ABORT_SIGNATURE)]
    assert not any(value for (role, function), value in grants.items() if function == "public.fn_job_escrow_pin()")
    assert grants[("gpm_api_rw", "public.fn_funded_cutover_seq()")]  # the Job trigger's WHEN needs it for the API login
    assert not grants[("gpm_manager_rw", "public.fn_funded_cutover_seq()")]
    assert decision_updates == 0  # no runtime role holds a direct decision-column UPDATE


# --- C-3: the inert deferred pair and the marker ---------------------------------------------

_API_JOB = (
    "INSERT INTO jobs (client_id, listing_id, worker_id, requested_gpu_count, duration_seconds, submitted_at,"
    " correlation_id) SELECT :c, id, worker_id, 1, 60, clock_timestamp(), :corr FROM gpu_listings"
)


def _activate(owner: Engine) -> None:  # noqa: F811
    """Fixture authority: what the G4 revision would do under a table lock (the serialization proof is G4)."""
    with owner.begin() as connection:
        last = connection.execute(
            text("SELECT pg_sequence_last_value(pg_get_serial_sequence('jobs', 'enqueue_seq'))")
        ).scalar()
        connection.exec_driver_sql(marker_body(int(last or 0)))


def test_inert_the_api_login_still_creates_a_phase2_job_and_the_pair_changes_nothing(  # noqa: ANN001
    candidate, logins, store, admission, market
) -> None:
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    with api.begin() as connection:  # the marker is NULL: the WHEN predicate runs as the API login and is false
        connection.execute(text(_API_JOB), {"c": market[0], "corr": uuid4()})
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    assert admit(admission, market, intent_id).result is AdmitResult.ADMITTED  # the deferred checks pass at COMMIT
    assert counts(candidate)["jobs"] == 2


def test_active_a_bare_job_insert_fails_at_commit_and_leaves_nothing(candidate, logins, store, market) -> None:  # noqa: ANN001
    _activate(candidate)
    api = logins.track(create_engine(logins.url(API_LOGIN)))

    with pytest.raises(DBAPIError), api.begin() as connection:
        connection.execute(text(_API_JOB), {"c": market[0], "corr": uuid4()})

    assert counts(candidate)["jobs"] == 0 and counts(candidate)["simulation_references"] == 0


def test_active_the_admission_function_still_admits_and_a_legacy_job_is_untouched(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    legacy = _stray_job(candidate, market[0])  # below the marker: no retrocharge
    _activate(candidate)
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    outcome = admit(admission, market, intent_id)

    assert outcome.result is AdmitResult.ADMITTED and outcome.job_id != legacy
    assert counts(candidate)["jobs"] == 2


def test_the_admitted_pair_refuses_a_decision_without_a_job_or_without_a_bound_escrow(candidate, store, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), state=1)  # FUNDED only: not BOUND
    job = _stray_job(candidate, market[0])  # the owner stands in for the function owner: the guard accepts it
    decide = (
        "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = clock_timestamp(), job_id = :job"
        " WHERE intent_id = :id"
    )

    with pytest.raises(DBAPIError), candidate.begin() as connection:  # a Job that matches, an escrow that is not BOUND
        connection.exec_driver_sql("SET LOCAL ROLE gpm_admission_owner")  # the one role the guard lets decide
        connection.execute(text(decide), {"job": job, "id": intent_id})
    with pytest.raises(DBAPIError), candidate.begin() as connection:  # no Job at all
        connection.exec_driver_sql("SET LOCAL ROLE gpm_admission_owner")
        connection.execute(text(decide), {"job": uuid4(), "id": intent_id})
    assert decision(candidate, intent_id) == ("PENDING", None, False)


# --- placeholders: each names what it waits for -----------------------------------------------

_WAITING = {
    "BA-01": "the G4 activation revision of the cutover marker (serialization against in-flight inserts, restore): the inert pair is tested above",
    "BA-08": "the Worker hold writer fixtures of test_worker_security_hold_postgres, in a follow-up",
    "BA-17": "G3 candidate G-3: the Manager BIND path and its RLS policy",
    "BA-18": "the G4 activation revision: live activation, restore and readiness of the cutover value",
    "BA-22": "the production registry observation: an authenticated Indexer login proof (gpm_indexer_app) and a quarantine writer exercised under the real login; the registry fence and quarantine reads are tested below with fixtures",
    "BA-25": "Agent B relay seam (Q18) and B-SETTLE #290: first-attempt authorization and the refund obligation",
    "BA-23b": "the approved production freshness bound (PENDING_PARAMS) and the authenticated observation proof; the bound mechanism is tested below with a test bound that never authorizes production",
    "BA-27": "B-CLEAN and the G3 candidate G-6: the admitted pin lifecycle and purge",
    "BA-29": "the Manager/Maintenance discovery job that calls the abort function (D-19 reconcile, Q20)",
}


@pytest.mark.parametrize("test_id", sorted(_WAITING))
def test_placeholder(test_id: str) -> None:
    pytest.skip(f"{test_id} is NOT_RUN: waits for {_WAITING[test_id]}")


# --- the dedicated owner (DEC-P3-BADMIT-G3-02) ------------------------------------------------


def test_the_readiness_probe_accepts_exactly_the_shipped_capability(shipped) -> None:  # noqa: ANN001
    candidate = shipped
    from gpu_marketplace.common.rollout_readiness import admission_problems

    with candidate.connect() as connection:
        assert admission_problems(connection) == []


def test_the_owner_is_nologin_has_no_member_and_cannot_be_assumed_by_a_runtime_login(candidate, logins) -> None:  # noqa: ANN001
    with candidate.connect() as connection:
        row = connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication,"
                " (SELECT count(*) FROM pg_auth_members WHERE roleid = r.oid OR member = r.oid) AS links"
                " FROM pg_roles r WHERE rolname = 'gpm_admission_owner'"
            )
        ).one()
    assert tuple(row) == (False, False, False, False, False, False, 0)
    for login in (API_LOGIN, MANAGER_LOGIN):
        engine = logins.track(create_engine(logins.url(login)))
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.exec_driver_sql("SET ROLE gpm_admission_owner")


def test_the_owner_privileges_are_exactly_the_derived_matrix(shipped) -> None:  # noqa: ANN001
    candidate = shipped
    from gpu_marketplace.common.admission_capability import OWNER_GRANTS

    expected = {(p, table, column) for p, table, columns in OWNER_GRANTS for column in columns}
    with candidate.connect() as connection:
        columns = {
            tuple(row)
            for row in connection.execute(
                text(
                    "SELECT x.privilege_type, c.relname, a.attname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid"
                    " CROSS JOIN LATERAL aclexplode(a.attacl) x WHERE x.grantee = 'gpm_admission_owner'::regrole"
                )
            )
        }
        table_wide = connection.execute(
            text("SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x WHERE x.grantee = 'gpm_admission_owner'::regrole")
        ).scalar_one()
        no_delete = connection.execute(
            text(
                "SELECT bool_or(has_table_privilege('gpm_admission_owner', c.oid, 'DELETE') OR has_table_privilege("
                "'gpm_admission_owner', c.oid, 'TRUNCATE')) FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace"
                " AND c.relkind = 'r'"
            )
        ).scalar_one()
    assert columns == expected and table_wide == 0 and not no_delete


def test_the_shipped_abort_gate_fails_closed_even_for_an_expired_intent(candidate, store, aborter, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    expire(candidate, intent_id)
    with candidate.begin() as connection:
        connection.exec_driver_sql(gate_body(False))  # the shipped body

    assert aborter.abort(intent_id=intent_id).result is AbortResult.NOT_ELIGIBLE
    _unchanged(candidate, intent_id)


def test_deferred_triggers_run_at_commit_under_the_login_that_commits(candidate, logins, store, admission, market) -> None:  # noqa: ANN001
    """An admission under the API login, with the cutover active: the commit-time checks read as that login."""
    legacy = _stray_job(candidate, market[0])
    _activate(candidate)
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())

    outcome = admit(admission, market, intent_id)

    assert outcome.result is AdmitResult.ADMITTED and outcome.job_id != legacy


# --- BA-07, BA-22, BA-23b: the provider and payee fence and the registry stream evidence (DEC-P3-BADMIT-CLOSEOUT-05) ---


def _provider_state(candidate: Engine, statement: str) -> None:  # noqa: F811
    """Fixture authority: change what the Indexer or the account owner would have changed (triggers off)."""
    with candidate.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for part in statement.split(";"):
            connection.exec_driver_sql(part)


_PROVIDER_REFUSALS = {
    "no-registration": "DELETE FROM provider_registrations",
    "deactivated": "UPDATE provider_registrations SET chain_active = false",
    "pending": (
        "UPDATE provider_registrations SET pending_action_id = decode(repeat('a3', 32), 'hex'), pending_kind = 'UPDATE',"
        " pending_action_digest = decode(repeat('a4', 32), 'hex'), pending_expected_version = 1,"
        " pending_binding_id = wallet_binding_id, pending_binding_version = 1, pending_wallet = wallet"
    ),
    "other-provider-ref": "UPDATE provider_registrations SET provider_ref = decode(repeat('08', 32), 'hex')",
    "other-version": "UPDATE provider_registrations SET chain_version = 2",
    "other-payee": "UPDATE provider_registrations SET wallet = decode(repeat('0a', 20), 'hex')",
    "binding-revoked": "UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = '"
    + str(UUID(int=0x5EED))
    + "'",
    "binding-of-another-account": "UPDATE workers SET user_id = (SELECT u.id FROM users u WHERE u.id <> workers.user_id"
    " LIMIT 1)",
    "binding-version-moved": "UPDATE provider_registrations SET wallet_binding_version = 2",
    "event-missing": "DELETE FROM chain_events WHERE contract = decode(repeat('33', 20), 'hex')",
}


@pytest.mark.parametrize("kind", sorted(_PROVIDER_REFUSALS))
def test_ba07_a_missing_or_mismatched_provider_registration_refuses(  # noqa: ANN001
    candidate, store, admission, market, kind: str
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    _provider_state(candidate, _PROVIDER_REFUSALS[kind])

    assert admit(admission, market, intent_id).result is AdmitResult.PROVIDER_STALE
    _unchanged(candidate, intent_id)


_EVIDENCE_REFUSALS = {
    "quarantined": "UPDATE indexer_checkpoints SET quarantine_reason = 'REORG' WHERE contract = decode(repeat('33', 20),"
    " 'hex')",
    "checkpoint-below-the-registration": "UPDATE indexer_checkpoints SET block_number = 20, block_hash = decode("
    "repeat('00', 31) || '14', 'hex') WHERE contract = decode(repeat('33', 20), 'hex')",
    "no-observation": "DELETE FROM indexer_stream_verifications",
    "observation-of-another-head": "UPDATE indexer_stream_verifications SET verified_block_number = 20,"
    " verified_block_hash = decode(repeat('00', 31) || '14', 'hex')",
    "observation-of-another-generation": "UPDATE indexer_stream_verifications SET verified_generation = 1",
    "stale-observation": "UPDATE indexer_stream_verifications SET verified_at = clock_timestamp() - interval '2 hours'",
    "observation-from-the-future": "UPDATE indexer_stream_verifications SET verified_at = clock_timestamp() + interval"
    " '1 hour'",
    "no-checkpoint": "DELETE FROM indexer_stream_verifications; DELETE FROM provider_registrations;"
    " DELETE FROM indexer_checkpoints WHERE contract = decode(repeat('33', 20), 'hex')",
}


@pytest.mark.parametrize("kind", sorted(_EVIDENCE_REFUSALS))
def test_ba22_ba23b_missing_stale_or_unverified_registry_evidence_refuses(  # noqa: ANN001
    candidate, store, admission, market, kind: str
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    _provider_state(candidate, _EVIDENCE_REFUSALS[kind])

    assert admit(admission, market, intent_id).result is AdmitResult.PROVIDER_STALE
    _unchanged(candidate, intent_id)


@pytest.mark.parametrize("bound", [None, "0 seconds", "-1 hour"])
def test_ba23b_an_absent_or_unapproved_freshness_bound_fails_closed(  # noqa: ANN001
    candidate, store, admission, market, bound: str | None
) -> None:
    """The shipped bound is ``NULL``: a NEW funded admission fails closed even with fresh evidence in the table."""
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        connection.exec_driver_sql(freshness_bound_body(bound))

    assert admit(admission, market, intent_id).result is AdmitResult.PROVIDER_STALE
    _unchanged(candidate, intent_id)


def test_ba23b_the_bound_is_not_a_caller_or_session_input(candidate, store, logins, market) -> None:  # noqa: ANN001
    """A setting the caller controls changes nothing: the bound is the owner-controlled function's."""
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        connection.exec_driver_sql(freshness_bound_body(None))
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    with engine.begin() as connection:
        for setting in ("gpm.registry_freshness_bound", "gpm.freshness_bound", "gpm.registry_freshness"):
            connection.execute(text("SELECT set_config(:name, '1 year', false)"), {"name": setting})
    assert _direct_admit(engine, intent_id, market[0], _worker_of(candidate)) == "PROVIDER_STALE"
    _unchanged(candidate, intent_id)


def test_ba07_an_unpinned_registry_stream_fails_closed(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:  # the shipped, inert body of the registry pin: no row
        connection.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION public.fn_registry_pin() RETURNS TABLE (p_chain bigint, p_contract bytea,"
            " p_deployment bytea) LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp"
            " AS $registry$ SELECT NULL::bigint, NULL::bytea, NULL::bytea WHERE false $registry$"
        )

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


def test_ba07_a_registry_stream_equal_to_the_job_escrow_stream_fails_closed(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    with candidate.begin() as connection:
        set_registry(connection, terms().deployment, "1 hour")

    with pytest.raises(TrustedStateFailure):
        admit(admission, market, intent_id)
    _unchanged(candidate, intent_id)


def test_ba07_a_pending_registration_is_not_substituted_for_finalized_evidence(  # noqa: ANN001
    candidate, store, admission, market
) -> None:
    """A registration that was only intended (no finalized projection) cannot admit, whatever the caller states."""
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), provider=False)
    seed_provider(candidate, terms())
    _provider_state(
        candidate,
        "UPDATE provider_registrations SET chain_version = 0, chain_active = false, wallet = NULL,"
        " wallet_binding_id = NULL, wallet_binding_version = NULL, block_number = NULL, tx_hash = NULL, log_index = NULL,"
        " pending_action_id = decode(repeat('a3', 32), 'hex'), pending_kind = 'REGISTER',"
        " pending_action_digest = decode(repeat('a4', 32), 'hex'), pending_expected_version = 0,"
        " pending_binding_id = (SELECT id FROM wallet_bindings WHERE id = '" + str(UUID(int=0x5EED)) + "'),"
        " pending_binding_version = 1, pending_wallet = decode(repeat('05', 20), 'hex')",
    )

    assert admit(admission, market, intent_id).result is AdmitResult.PROVIDER_STALE
    _unchanged(candidate, intent_id)


def test_ba07_ba04_a_decided_replay_is_returned_before_any_provider_check(candidate, store, admission, market) -> None:  # noqa: ANN001
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    first = admit(admission, market, intent_id)
    _provider_state(candidate, "DELETE FROM indexer_stream_verifications; DELETE FROM provider_registrations")
    with candidate.begin() as connection:
        connection.exec_driver_sql(freshness_bound_body(None))

    again = admit(admission, market, intent_id)

    assert (again.result, again.job_id) == (AdmitResult.ALREADY_ADMITTED, first.job_id)
    assert counts(candidate)["jobs"] == 1


def test_ba07_abort_does_not_read_the_provider_evidence(candidate, store, aborter, market) -> None:  # noqa: ANN001
    """The abort semantics are unchanged: deadline-only, and no registry state is consulted."""
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms(), provider=False, state=0)
    expire(candidate, intent_id)

    assert aborter.abort(intent_id=intent_id).result is AbortResult.ABORTED


def test_ba07_the_owner_may_read_the_provider_evidence_and_write_nothing_of_it(candidate) -> None:  # noqa: ANN001
    with candidate.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT t.relname, has_table_privilege('gpm_admission_owner', t.oid, 'SELECT') AS t_select,"
                " has_table_privilege('gpm_admission_owner', t.oid, 'INSERT') AS t_insert,"
                " has_table_privilege('gpm_admission_owner', t.oid, 'UPDATE') AS t_update,"
                " has_table_privilege('gpm_admission_owner', t.oid, 'DELETE') AS t_delete,"
                " bool_or(has_column_privilege('gpm_admission_owner', t.oid, a.attnum, 'INSERT')"
                "         OR has_column_privilege('gpm_admission_owner', t.oid, a.attnum, 'UPDATE')) AS c_write,"
                " bool_and(has_column_privilege('gpm_admission_owner', t.oid, a.attnum, 'SELECT')) AS c_all_select"
                " FROM pg_class t JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum > 0 AND NOT a.attisdropped"
                " WHERE t.relname IN ('provider_registrations', 'indexer_stream_verifications') GROUP BY t.oid, t.relname"
            )
        ).all()
        pending_detail = connection.execute(
            text(
                "SELECT has_column_privilege('gpm_admission_owner', 'provider_registrations', c, 'SELECT')"
                " FROM unnest(ARRAY['pending_kind', 'pending_action_digest', 'pending_expected_version',"
                " 'pending_binding_id', 'pending_binding_version', 'pending_wallet', 'id', 'version']) AS c"
            )
        ).scalars().all()
    assert {row.relname for row in rows} == {"provider_registrations", "indexer_stream_verifications"}
    for row in rows:
        assert (row.t_select, row.t_insert, row.t_update, row.t_delete, row.c_write) == (False, False, False, False, False)
    assert not any(pending_detail)  # only the pending marker is read, never the pending action's detail


def test_ba07_no_runtime_role_can_call_the_registry_inputs_or_widen_its_provider_access(candidate) -> None:  # noqa: ANN001
    with candidate.connect() as connection:
        callable_by = connection.execute(
            text(
                "SELECT r.rolname, p.sig FROM pg_roles r CROSS JOIN (VALUES ('public.fn_registry_pin()'),"
                " ('public.fn_registry_freshness_bound()')) AS p(sig) WHERE r.rolname IN ('gpm_api_rw', 'gpm_manager_rw',"
                " 'gpm_api_app', 'gpm_manager_app') AND has_function_privilege(r.oid, p.sig::regprocedure, 'EXECUTE')"
            )
        ).all()
        owner_member_of = connection.execute(
            text("SELECT count(*) FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.roleid"
                 " WHERE r.rolname = 'gpm_admission_owner'")
        ).scalar_one()
    assert callable_by == [] and owner_member_of == 0


# --- the Worker account read: two callers, separately (TV1, #292) ---------------------------------


def test_the_shipped_owner_cannot_read_the_worker_account_and_a_new_admission_fails_closed(  # noqa: ANN001
    shipped, store, unit, market
) -> None:
    """Effective privilege and actual read result at the canonical query boundary, for ``gpm_admission_owner`` only."""
    intent_id = funded_intent(store, market)
    seed_escrow(shipped, terms())
    with shipped.connect() as connection:
        effective = connection.execute(
            text("SELECT has_column_privilege('gpm_admission_owner', 'public.workers', 'user_id', 'SELECT')")
        ).scalar_one()
    with pytest.raises(DBAPIError, match="permission denied"), shipped.begin() as connection:
        connection.exec_driver_sql("SET LOCAL ROLE gpm_admission_owner")  # the owner's own read of the exact column
        connection.exec_driver_sql("SELECT user_id FROM public.workers")
    assert effective is False

    assert build(unit).admit(intent_id=intent_id, client_id=market[0], correlation_id=CORRELATION).result is (
        AdmitResult.PROVIDER_STALE
    )
    _unchanged(shipped, intent_id)


def test_the_api_identity_reads_the_worker_account_through_its_own_privilege(shipped, logins, market) -> None:  # noqa: ANN001
    """The other caller: the API login (the identity of #282's trusted snapshot) holds ``workers`` ``SELECT`` already.
    A ``SECURITY DEFINER`` body runs as the owner, so that privilege is not available to the admission function."""
    with shipped.connect() as connection:
        effective = connection.execute(
            text("SELECT has_column_privilege('gpm_api_rw', 'public.workers', 'user_id', 'SELECT')")
        ).scalar_one()
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    with engine.connect() as connection:
        read = connection.execute(text("SELECT count(user_id) FROM public.workers")).scalar_one()
    assert effective is True and read >= 1
