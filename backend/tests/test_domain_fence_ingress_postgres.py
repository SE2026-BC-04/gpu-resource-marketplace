"""Inbox ingress around the set of a Worker security hold (``TV3_INCIDENT_FENCE_DELTA.md``: FEN-DB-11).

Ingress is not fenced and takes no Worker lock. An on-time receipt is stored ``PENDING`` and no settlement call
takes it while the Worker is held; a late one is refused and the deadline does not move. Real PostgreSQL, the
native API login for ingress, the native Manager login for settlement and discovery, the reserved provisioning
login for the open setter.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from db_safety import TestDatabase
from gpu_marketplace.repositories.finalization_contract import SecurityHeld, SettlementKind
from gpu_marketplace.result_ingress.ports import ExactDuplicate, Stored, UntrustedContext
from test_domain_fence_allocation_postgres import hold
from test_domain_fence_settlement_postgres import discovery, port_for, slot
from test_finalization_repository_support import RunningJob, seed_running_job, snapshot
from test_key_provisioning_role_postgres import provisioning_login
from test_result_ingress_provider_postgres import LATE, _provider, native  # noqa: F401 - pytest fixture
from test_worker_key_unique_postgres import started
from test_worker_security_hold_postgres import SET_HOLD, WORKER_LOCK


@pytest.fixture
def owner(migrated_database_with_teardown: Engine) -> Engine:
    return migrated_database_with_teardown


def seed(owner: Engine, *, seconds: float = 3600) -> RunningJob:
    with owner.begin() as c:
        return seed_running_job(c, deadline_in=timedelta(seconds=seconds))


class Receipt:
    """One callback body for the Job. The provider treats the bytes as opaque."""

    def __init__(self, job: RunningJob) -> None:
        result_id = uuid.uuid4()
        self.raw = b'{"result_id": "' + str(result_id).encode() + b'"}'
        self.ctx = UntrustedContext(result_id, UUID(job.job_id), UUID(job.attempt_id), UUID(job.worker_id))
        self.listing = UUID(job.listing_id)

    def send(self, api: sessionmaker[Session]) -> Any:
        return _provider(api).ingest_signed_result(self.raw, self.ctx, self.listing)


def rows(owner: Engine) -> list[tuple[Any, ...]]:
    with owner.connect() as c:
        return [
            tuple(row)
            for row in c.execute(
                text("SELECT id, result_id, state, rejection_code, processed_at FROM result_inbox ORDER BY received_at")
            )
        ]


def deadline(owner: Engine, job: RunningJob) -> datetime:
    with owner.connect() as c:
        return c.execute(
            text("SELECT hard_deadline_at FROM execution_attempts WHERE attempt_id = :a"), {"a": job.attempt_id}
        ).scalar_one()


def assert_nothing_settles(owner: Engine, manager: Engine, job: RunningJob, receipt: Receipt, inbox_id: UUID) -> None:
    job_id = UUID(job.job_id)
    port = port_for(manager, uuid.uuid4())
    before = snapshot(owner, job)

    finalize = port.open_intent(
        job_id, SettlementKind.FINALIZE, uuid.uuid4(), inbox_id=inbox_id, result_id=receipt.ctx.result_id
    )
    fallback = port.open_intent(job_id, SettlementKind.FALLBACK, uuid.uuid4())

    assert finalize == fallback == SecurityHeld(job_id)
    assert discovery(manager).list_pending_candidates(None, 10).candidates == ()
    assert snapshot(owner, job) == before
    assert slot(owner, job) == ("IDLE", 0, None)


@pytest.mark.parametrize("order", ["set-committed-first", "set-still-open", "ingress-first"])
def test_an_on_time_receipt_is_stored_and_never_settled_while_held(
    owner: Engine, native: dict[str, sessionmaker[Session]], test_database: TestDatabase, order: str  # noqa: F811
) -> None:
    api, manager = native["gpm_api_app"], native["gpm_manager_app"].kw["bind"]
    job = seed(owner)
    receipt = Receipt(job)

    if order == "set-committed-first":
        hold(owner, job.worker_id)
        outcome = receipt.send(api)
    elif order == "set-still-open":
        with provisioning_login(owner, test_database) as login, login.connect() as setting:
            transaction = setting.begin()
            setting.execute(text(f"SELECT {WORKER_LOCK}"), {"w": job.worker_id})
            assert setting.execute(text(SET_HOLD), {"w": job.worker_id, "expected": 0}).one()
            thread, result = started(lambda: receipt.send(api))
            thread.join(8)
            assert not thread.is_alive(), "ingress waited for the setter"
            transaction.commit()
        outcome = result[0]
    else:
        outcome = receipt.send(api)
        hold(owner, job.worker_id)

    assert type(outcome) is Stored, outcome
    assert outcome.received_at < job.hard_deadline_at
    assert rows(owner) == [(outcome.inbox_id, receipt.ctx.result_id, "PENDING", None, None)]
    assert_nothing_settles(owner, manager, job, receipt, outcome.inbox_id)


def test_a_late_receipt_is_refused_while_held_and_the_deadline_does_not_move(
    owner: Engine, native: dict[str, sessionmaker[Session]]  # noqa: F811
) -> None:
    api, manager = native["gpm_api_app"], native["gpm_manager_app"].kw["bind"]
    job = seed(owner, seconds=5)
    on_time, late = Receipt(job), Receipt(job)
    stored = on_time.send(api)
    assert type(stored) is Stored, stored
    hold(owner, job.worker_id)
    with owner.connect() as c:
        c.execute(
            text("SELECT pg_sleep(GREATEST(extract(epoch FROM (:t - clock_timestamp())), 0) + 0.05)"),
            {"t": job.hard_deadline_at},
        )

    assert late.send(api) == LATE
    assert on_time.send(api) == ExactDuplicate()  # a retained receipt is still answered, not settled

    assert deadline(owner, job) == job.hard_deadline_at
    assert rows(owner) == [(stored.inbox_id, on_time.ctx.result_id, "PENDING", None, None)]
    assert_nothing_settles(owner, manager, job, on_time, stored.inbox_id)
