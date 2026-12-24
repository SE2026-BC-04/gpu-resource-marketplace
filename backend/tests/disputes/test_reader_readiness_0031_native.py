"""The rollout gate of ``TX-RESOLVE-DISPUTE`` with a real, provisioned evidence Reader (PR 338 comment 8031686563).

Policy under test: the group ``gpm_evidence_reader`` is empty, or its only member is ``gpm_evidence_app`` exactly as
defined. Any other direct or indirect member, or drift of an option, attribute, membership, ACL entry or ownership,
defers: the verdict port is not asked, nothing is written and no attempt is counted. Every case restores the database and
then resolves the same Dispute, so the deferral is shown to come from the drift alone.

The verdict comes from the real provider over the real login; the resolver runs as ``gpm_manager_app`` behind the real
inspection. The drifts are owner statements against the disposable cluster.
"""

# ruff: noqa: F811 - imported pytest fixtures are named by test parameters

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import sessionmaker
from test_dispute_resolution_postgres import retry_state, snapshot
from test_protected_reader_0031_native import (  # noqa: F401 - fixtures form the real migration/login chain
    BUDGET,
    GROUP,
    LOGIN,
    STRANGER,
    Native,
    at_head,
    build_bounded,
    logins,
    native,
    owner,
    pair_provider,
)
from test_rollout_readiness_postgres import BUDGETS, script  # noqa: F401 - fixtures

from gpu_marketplace.common.rollout_readiness import create_probe_engine
from gpu_marketplace.disputes.comparison_ports import DisputeSubject, Refusal, Refused
from gpu_marketplace.disputes.resolution_ports import Resolution, ResolutionState
from gpu_marketplace.repositories.dispute_resolution import PostgresDisputeResolution
from gpu_marketplace.repositories.phase2_readiness import (
    PostgresPhase2ReadinessOperation,
)

_MEMBER = f"GRANT {GROUP} TO {LOGIN} WITH"
DRIFTS = {
    "second-direct-member": (
        f"GRANT {GROUP} TO {STRANGER}",
        f"REVOKE {GROUP} FROM {STRANGER}",
    ),
    "indirect-member": (
        f"GRANT {LOGIN} TO {STRANGER}",
        f"REVOKE {LOGIN} FROM {STRANGER}",
    ),
    "admin-option": (f"{_MEMBER} ADMIN TRUE", f"{_MEMBER} ADMIN FALSE"),
    "inherit-option-off": (f"{_MEMBER} INHERIT FALSE", f"{_MEMBER} INHERIT TRUE"),
    "set-option-off": (f"{_MEMBER} SET FALSE", f"{_MEMBER} SET TRUE"),
    "extra-membership": (
        f"GRANT pg_read_all_stats TO {LOGIN}",
        f"REVOKE pg_read_all_stats FROM {LOGIN}",
    ),
    "login-without-membership": (
        f"REVOKE {GROUP} FROM {LOGIN}",
        f"{_MEMBER} ADMIN FALSE, INHERIT TRUE, SET TRUE",
    ),
    "createdb": (f"ALTER ROLE {LOGIN} CREATEDB", f"ALTER ROLE {LOGIN} NOCREATEDB"),
    "createrole": (
        f"ALTER ROLE {LOGIN} CREATEROLE",
        f"ALTER ROLE {LOGIN} NOCREATEROLE",
    ),
    "bypassrls": (f"ALTER ROLE {LOGIN} BYPASSRLS", f"ALTER ROLE {LOGIN} NOBYPASSRLS"),
    "noinherit": (f"ALTER ROLE {LOGIN} NOINHERIT", f"ALTER ROLE {LOGIN} INHERIT"),
    "own-column-acl": (
        f"GRANT SELECT (seed_value) ON public.simulation_references TO {LOGIN}",
        f"REVOKE SELECT (seed_value) ON public.simulation_references FROM {LOGIN}",
    ),
    "own-schema-acl": (
        f"GRANT USAGE ON SCHEMA public TO {LOGIN}",
        f"REVOKE USAGE ON SCHEMA public FROM {LOGIN}",
    ),
    "owned-object": (
        f"CREATE SCHEMA tv3_reader_owned AUTHORIZATION {LOGIN}",
        "DROP SCHEMA tv3_reader_owned",
    ),
}


class Verdicts:
    """The real provider, with a call count and an optional step after the first answer."""

    def __init__(
        self, world: Native, after_first: Callable[[], None] | None = None
    ) -> None:
        self._source = pair_provider(world)
        self._after_first = after_first
        self.calls = 0

    def verdict(self, subject: DisputeSubject):  # noqa: ANN201
        self.calls += 1
        answer = self._source.verdict(subject)
        if self.calls == 1 and self._after_first is not None:
            self._after_first()
        return answer


def _run(engine: Engine, statement: str) -> None:
    with engine.begin() as connection:
        connection.execute(text(statement))


@contextmanager
def drifted(world: Native, name: str) -> Iterator[None]:
    apply, restore = DRIFTS[name]
    _run(world.owner, apply)
    try:
        yield
    finally:
        _run(world.owner, restore)
        world.reader.dispose()  # the next verdict uses a new session


@pytest.fixture
def manager(logins) -> Iterator[Engine]:  # noqa: ANN001
    engine = create_engine(
        logins.url("gpm_manager_app"), connect_args={"application_name": "gpm-pytest"}
    )
    yield engine
    engine.dispose()


def resolver(manager: Engine, verdicts, readiness) -> PostgresDisputeResolution:  # noqa: ANN001
    return PostgresDisputeResolution(
        sessionmaker(manager),
        verdicts,
        lock_timeout_ms=5000,
        statement_timeout_ms=10000,
        readiness=readiness,
    )


def real_gate(logins, script) -> PostgresPhase2ReadinessOperation:  # noqa: ANN001
    return PostgresPhase2ReadinessOperation(logins.engine(), script, BUDGETS)


def assert_deferred(outcome: Resolution, world: Native, before: dict) -> None:
    dispute_id = world.subject.dispute_id
    assert outcome == Resolution(ResolutionState.DEFERRED_NOT_READY, dispute_id)
    assert snapshot(world.owner, world.seeded) == before
    assert retry_state(world.owner, str(dispute_id)).resolution_attempts == 0


def assert_resolves(adapter: PostgresDisputeResolution, world: Native) -> None:
    outcome = adapter.resolve(world.subject.dispute_id)
    assert outcome.state is ResolutionState.RESOLVED


@pytest.mark.parametrize("drift", sorted(DRIFTS))
def test_membership_drift_defers_without_asking_or_writing(
    native, logins, script, manager, drift
):
    verdicts = Verdicts(native)
    adapter = resolver(manager, verdicts, real_gate(logins, script))
    before = snapshot(native.owner, native.seeded)
    with drifted(native, drift):
        assert_deferred(adapter.resolve(native.subject.dispute_id), native, before)
        assert verdicts.calls == 0
    assert_resolves(adapter, native)


def test_membership_drift_while_the_verdict_is_computed_drops_it(
    native, logins, script, manager
):
    apply, restore = DRIFTS["second-direct-member"]
    verdicts = Verdicts(native, after_first=lambda: _run(native.owner, apply))
    adapter = resolver(manager, verdicts, real_gate(logins, script))
    before = snapshot(native.owner, native.seeded)
    try:
        assert_deferred(adapter.resolve(native.subject.dispute_id), native, before)
        assert verdicts.calls == 1
    finally:
        _run(native.owner, restore)
    assert_resolves(adapter, native)


@pytest.mark.parametrize("fault", ["wrong-password", "unreachable-port"])
def test_a_database_error_in_the_inspection_fails_closed(
    native, logins, script, manager, fault
):
    url = make_url(logins.url("gpm_manager_app"))
    url = (
        url.set(password="not-the-password")
        if fault == "wrong-password"
        else url.set(port=1)
    )
    probe = create_probe_engine(url.render_as_string(hide_password=False), BUDGETS)
    verdicts = Verdicts(native)
    before = snapshot(native.owner, native.seeded)
    try:
        broken = resolver(
            manager, verdicts, PostgresPhase2ReadinessOperation(probe, script, BUDGETS)
        )
        assert_deferred(broken.resolve(native.subject.dispute_id), native, before)
        assert verdicts.calls == 0
    finally:
        probe.dispose()
    assert_resolves(resolver(manager, verdicts, real_gate(logins, script)), native)


def test_an_unreachable_reader_is_a_counted_refusal_and_not_a_readiness_deferral(
    native, logins, script, manager
):
    """The gate judges the database; a Reader that cannot read refuses, and TV2's contract counts that attempt."""

    def no_connection():
        raise ConnectionError("injected")

    adapter = resolver(
        manager, pair_provider(native, no_connection), real_gate(logins, script)
    )
    outcome = adapter.resolve(native.subject.dispute_id)
    assert outcome.state is ResolutionState.RETRY_SCHEDULED
    assert (
        retry_state(native.owner, str(native.subject.dispute_id)).resolution_attempts
        == 1
    )


def test_a_blocked_read_is_cancelled_within_the_budget_and_leaves_no_busy_reader_session(
    native,
):
    provider = build_bounded(native.reader.connect, receipt_version=True)
    try:
        with native.owner.connect() as holder:
            holder.execute(
                text("LOCK TABLE public.simulation_references IN ACCESS EXCLUSIVE MODE")
            )
            answer = provider.verdict(native.subject)
            assert (
                type(answer) is Refused
                and answer.reason is Refusal.CAPABILITY_UNAVAILABLE
            )
            with native.owner.connect() as observer:
                busy = observer.execute(
                    text(
                        "SELECT count(*) FROM pg_stat_activity WHERE usename = :login AND state <> 'idle'"
                    ),
                    {"login": LOGIN},
                ).scalar_one()
            assert busy == 0, (
                f"reader sessions still busy after the {BUDGET.deadline_ms} ms deadline"
            )
            holder.rollback()
        recovered = provider.verdict(native.subject)
        assert type(recovered) is not Refused
    finally:
        provider.close()
