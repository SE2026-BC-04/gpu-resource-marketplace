"""The real admission writer against the per-Job evidence fence of ``0031_dispute_evidence_version`` (B-DIS, test 3).

``fn_admit_intent`` inserts the simulation reference inside its own transaction, so it must wait for a holder of the
SHARED fence of the new Job. The database is migrated to ``head``; the manifest pin, the registry and the
``workers (user_id)`` grant are the same fixture devices the B-ADMIT tests use, not production authority.
Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine

from test_admin_aggregate_grants_postgres import API_LOGIN
from test_dispute_evidence_writer_races_postgres import rows, run_behind_the_fence
from test_escrow_admission_postgres import (  # noqa: F401 - fixtures and helpers of the B-ADMIT tests
    admission,
    admit,
    candidate,
    decision,
    funded_intent,
    logins,
    market,
    owner,
    rolled_out,
    script,
    seed_escrow,
    shipped,
    storage,
    store,
    terms,
    unit,
)


@pytest.fixture
def database(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    """Shadows the B-ADMIT fixture: the fence exists only from ``0031``, so the database is at ``head``."""
    command.upgrade(alembic_config, "head")
    return owner


def test_the_real_admission_inserts_the_reference_only_after_the_fence_is_released(
    candidate, store, admission, market, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    intent_id = funded_intent(store, market)
    seed_escrow(candidate, terms())
    job_id = uuid4()
    # The adapter chooses the Job id itself; fixing it lets the test hold that Job's fence before the INSERT.
    monkeypatch.setattr("gpu_marketplace.repositories.escrow_admission.uuid4", lambda: job_id)

    outcome = run_behind_the_fence(
        candidate,
        job_id,
        API_LOGIN,
        lambda: admit(admission, market, intent_id),
        lambda: rows(candidate, "simulation_references", job_id) == 0,
    )

    assert outcome.job_id == job_id
    assert rows(candidate, "simulation_references", job_id) == 1
    assert decision(candidate, intent_id) == ("ADMITTED", job_id, True)
