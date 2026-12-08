"""The Phase 2B rollout inspection as one Manager database unit of work, for ``#111``.

``PostgresPhase2ReadinessOperation`` has the shape of the Manager's ``ManagerPhase2ReadinessOperation``: a synchronous
``(report_sink) -> None`` that the admission owner submits as one database unit of work. It returns only when the
rollout is ready and its checkout was released cleanly; every other outcome raises :class:`RolloutNotReady`.

The inspection itself is ``common.rollout_readiness``, unchanged: one ``REPEATABLE READ``, ``READ ONLY`` transaction
that is rolled back, never retried. Ownership of the checkout is attested by the shared unit of work, so the sink gets
exactly one :class:`UowCleanupReport` for this operation: ``NO_OWNERSHIP_ACQUIRED`` when the migration graph already
rules the rollout out, ``CLEAN`` or ``INVALIDATED`` from what was observed of the release, and ``UNRESOLVED`` for
anything unproven, including a failed connect or checkout.
"""

from __future__ import annotations

from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection, Engine

from gpu_marketplace.common.rollout_readiness import (
    ProbeBudgets,
    Problem,
    ProblemCode,
    RolloutGraph,
    RolloutReadiness,
    connect_problem,
    inspect_rollout,
    load_rollout_graph,
)
from gpu_marketplace.common.uow_cleanup import UowCleanupReportSink
from gpu_marketplace.repositories.unit_of_work import attested_connection


class RolloutNotReady(Exception):
    """The rollout may not be activated. Holds only the closed problem report, never driver or SQL text."""

    def __init__(self, readiness: RolloutReadiness) -> None:
        super().__init__("Phase 2 rollout is not ready: " + ", ".join(readiness.describe()))
        self.readiness = readiness


def _not_ready(*found: Problem) -> RolloutNotReady:
    return RolloutNotReady(RolloutReadiness.of(found))


class PostgresPhase2ReadinessOperation:
    """``engine`` is one from ``create_probe_engine`` on the Manager login; it stays the caller's to dispose of."""

    def __init__(self, engine: Engine, script: ScriptDirectory, budgets: ProbeBudgets) -> None:
        self._engine = engine
        self._script = script
        self._budgets = budgets

    def __call__(self, report_sink: UowCleanupReportSink, /) -> None:
        found: list[Problem] = []
        inspected = False

        def inspect(connection: Connection, graph: RolloutGraph) -> None:
            nonlocal inspected
            found.extend(inspect_rollout(connection, graph, self._budgets))
            inspected = True

        try:
            attested_connection(self._graph, self._connect, inspect, report=report_sink)
        except RolloutNotReady:
            raise
        except Exception:
            code = ProblemCode.CLEANUP_FAILED if inspected else ProblemCode.DATABASE_ERROR
            raise _not_ready(*found, Problem(code)) from None
        if found:
            raise _not_ready(*found)

    def _graph(self) -> RolloutGraph:
        graph = load_rollout_graph(self._script)
        if graph is None:
            raise _not_ready(Problem(ProblemCode.MIGRATION_GRAPH))
        return graph

    def _connect(self) -> Connection:
        try:
            return self._engine.connect()
        except Exception as error:  # noqa: BLE001 - reduced to a closed code, never re-raised
            raise _not_ready(connect_problem(error)) from None
