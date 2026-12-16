"""The guards of ``0026_dispute_authority`` against the ACTUAL finalization transaction.

``TV2_B_DIS_IMPLEMENTATION.md`` 5.6 adds a once-per-transaction write guard on ``worker_reputation_aggregates``. A synthetic
single UPDATE does not show that the authorized writer still works, so this module re-runs the real finalization tests of
``test_finalization_repository_contract_postgres.py`` (the real ``FinalizationRepository`` under the native Manager
login, its contribution insert and aggregate upsert) at head, where the migration has installed the guards.
Nothing is changed in those tests. They cover a first contribution, an existing aggregate for a
scored and an unscored category, two jobs of one Worker, a replay and two concurrent finalizers.
"""

from __future__ import annotations

from test_finalization_repository_contract_postgres import (  # noqa: F401 - imported so that pytest runs them here
    test_a_replay_is_a_noop,
    test_an_existing_aggregate_moves_only_for_a_scored_category,
    test_one_commit_writes_the_whole_finalization,
    test_two_concurrent_finalizers_commit_one_effect,
    test_two_jobs_of_one_worker_both_reach_the_aggregate,
    world,
)
from test_finalization_repository_support import manager_engine  # noqa: F401 - pytest fixture
