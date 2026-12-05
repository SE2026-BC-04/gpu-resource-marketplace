"""Native refusal of an identity that is not the expected provisioning role (R03).

Temporary NOLOGIN roles are created on the disposable cluster and entered with SET SESSION
AUTHORIZATION by the cluster owner. Their grants are test fixtures, not the provisioning
role's definition (TV2 / TV3). This is NOT evidence for N-13 / N-14.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from gpu_marketplace.key_provisioning.service import KeyLifecycleError, WorkerKeyLifecycleV1
from key_lifecycle_fakes import material
from key_lifecycle_roles import temporary_role, writer_connect
from test_key_lifecycle_postgres import active_keys, new_worker
from test_phase2_role_grants_postgres import r1_database, r2_database  # noqa: F401

BUDGETS = {"lock_timeout_ms": 15_000, "statement_timeout_ms": 20_000}


def _key_rows(owner: Engine) -> int:
    with owner.connect() as connection:
        return connection.execute(text("SELECT count(*) FROM worker_public_keys")).scalar_one()


def _refused(connect, expected_role: str, item) -> None:
    lifecycle = WorkerKeyLifecycleV1(connect, expected_db_role=expected_role, **BUDGETS)
    with pytest.raises(KeyLifecycleError) as refused:
        lifecycle.register(item)
    assert refused.value.code == "IDENTITY_NOT_ALLOWED"


def test_kl35_the_expected_role_writes(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    with temporary_role(r2_database) as role:
        lifecycle = WorkerKeyLifecycleV1(writer_connect(r2_database, role), expected_db_role=role, **BUDGETS)
        assert lifecycle.register(item).outcome == "REGISTERED"
        assert lifecycle.retire(item.worker_id, item.key_id).outcome == "RETIRED"


def test_kl35_a_role_with_the_same_grants_but_another_name_is_refused(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    with temporary_role(r2_database) as expected, temporary_role(r2_database) as other:
        _refused(writer_connect(r2_database, other), expected, item)
    assert _key_rows(r2_database) == 0


def test_kl35_the_cluster_owner_is_refused_even_when_named_as_expected(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    with r2_database.connect() as connection:
        owner_name = connection.execute(text("SELECT current_user")).scalar_one()
    _refused(r2_database.connect, str(owner_name), item)
    assert _key_rows(r2_database) == 0


def test_kl35_set_role_alone_does_not_pass(r2_database: Engine) -> None:
    """``current_user`` matches but ``session_user`` is still the owner."""
    item = material(new_worker(r2_database))
    with temporary_role(r2_database) as role:
        _refused(writer_connect(r2_database, role, statement="SET ROLE"), role, item)
    assert _key_rows(r2_database) == 0


def test_kl35_a_role_that_may_act_as_the_table_owner_is_refused(r2_database: Engine) -> None:
    item = material(new_worker(r2_database))
    table_owner = f"gpm_test_owner_{uuid4().hex[:12]}"
    with temporary_role(r2_database) as role:
        with r2_database.begin() as connection:
            previous = connection.execute(text(
                "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = to_regclass('public.worker_public_keys')"
            )).scalar_one()
            connection.execute(text(f'CREATE ROLE "{table_owner}" NOLOGIN'))
            connection.execute(text(f'GRANT CREATE ON SCHEMA public TO "{table_owner}"'))
            connection.execute(text(f'ALTER TABLE worker_public_keys OWNER TO "{table_owner}"'))
            connection.execute(text(f'GRANT "{table_owner}" TO "{role}"'))
        try:
            _refused(writer_connect(r2_database, role), role, item)
        finally:
            with r2_database.begin() as connection:
                connection.execute(text(f'ALTER TABLE worker_public_keys OWNER TO "{previous}"'))
                connection.execute(text(f'REVOKE CREATE ON SCHEMA public FROM "{table_owner}"'))
                connection.execute(text(f'DROP ROLE "{table_owner}"'))
    assert _key_rows(r2_database) == 0
    assert active_keys(r2_database, item.worker_id) == set()
