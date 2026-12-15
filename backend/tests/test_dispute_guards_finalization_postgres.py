"""The candidate guards of B-DIS against the ACTUAL finalization transaction.

``TV2_B_DIS_IMPLEMENTATION.md`` 5.6 adds a once-per-transaction write guard on ``worker_reputation_aggregates``. A synthetic
single UPDATE does not show that the authorized writer still works, so this module re-runs the real finalization tests of
``test_finalization_repository_contract_postgres.py`` (the real ``FinalizationRepository`` under the native Manager
login, its contribution insert and aggregate upsert) with the candidate guards installed by the owner first.
Nothing is changed in those tests; only the guards are added. They cover a first contribution, an existing aggregate for a
scored and an unscored category, two jobs of one Worker, a replay and two concurrent finalizers.
"""

from __future__ import annotations

import pytest
from sqlalchemy.engine import Engine

from dispute_pg_support import CANDIDATE_G3_GUARDS
from test_finalization_repository_contract_postgres import (  # noqa: F401 - imported so that pytest runs them here
    test_a_replay_is_a_noop,
    test_an_existing_aggregate_moves_only_for_a_scored_category,
    test_one_commit_writes_the_whole_finalization,
    test_two_concurrent_finalizers_commit_one_effect,
    test_two_jobs_of_one_worker_both_reach_the_aggregate,
    world,
)
from test_finalization_repository_support import manager_engine  # noqa: F401 - pytest fixture


@pytest.fixture(autouse=True)
def candidate_guards(migrated_database_with_teardown: Engine) -> None:
    with migrated_database_with_teardown.begin() as connection:
        for statement in CANDIDATE_G3_GUARDS:
            connection.exec_driver_sql(statement)
