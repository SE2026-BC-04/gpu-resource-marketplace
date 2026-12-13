"""``0018_signed_result_read_grants`` on real PostgreSQL: three more column reads for the API role and nothing else.

The grants are written out here on purpose: they are the review artifact, not a copy of the migration's constants.
Row-level authorization is the consumer's and is tested with it. Only the disposable cluster that passes
``db_safety.py`` is used; otherwise these tests are NOT_RUN.
"""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from test_admin_aggregate_grants_postgres import API_GROUP, API_LOGIN, OTHER_ROLES, run_as_api
from test_key_provisioning_role_postgres import privileges
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    Logins,
    logins,
    owner,
    probe,
    rolled_out,
    script,
)

REVISION = "0018_signed_result_read_grants"
PARENT = "0017_admin_aggregate_grants"
NEW = {("SELECT", "signed_results", column) for column in ("payload_jcs_raw", "signature_raw", "accepted_at")}

REFUSED = (
    "SELECT * FROM signed_results",
    "SELECT result_id FROM signed_results",
    "SELECT original_envelope_raw FROM signed_results",
    "SELECT verified_at FROM signed_results",
    "SELECT key_id FROM signed_results",
    "SELECT worker_id FROM signed_results",
    "SELECT original_envelope_raw FROM result_inbox",
    "UPDATE signed_results SET signature_raw = signature_raw",
    "INSERT INTO signed_results DEFAULT VALUES",
    "DELETE FROM signed_results",
)


@pytest.fixture
def granted(rolled_out: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return rolled_out


def test_upgrade_adds_exactly_three_column_reads_and_downgrade_removes_them(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    before = privileges(owner, API_GROUP)
    others = {role: privileges(owner, role) for role in OTHER_ROLES}
    assert not NEW & before

    command.upgrade(alembic_config, REVISION)
    assert privileges(owner, API_GROUP) == before | NEW
    assert privileges(owner, API_LOGIN) == before | NEW  # inherited, nothing of its own
    assert {role: privileges(owner, role) for role in OTHER_ROLES} == others

    command.downgrade(alembic_config, PARENT)
    assert privileges(owner, API_GROUP) == before


def test_the_api_login_reads_the_accepted_evidence(granted: Engine, logins: Logins) -> None:  # noqa: F811
    run_as_api(logins, "SELECT job_id, payload_jcs_raw, signature_raw, accepted_at FROM signed_results")


@pytest.mark.parametrize("statement", REFUSED)
def test_the_api_login_is_refused_everything_else(granted: Engine, logins: Logins, statement: str) -> None:  # noqa: F811
    with pytest.raises(DBAPIError) as refused:
        run_as_api(logins, statement)

    assert getattr(refused.value.orig, "sqlstate", None) == "42501"


def test_the_readiness_probe_accepts_the_new_head(granted: Engine, logins: Logins, script) -> None:  # noqa: ANN001, F811
    report = probe(logins, script)

    assert report.ready, report.describe()
