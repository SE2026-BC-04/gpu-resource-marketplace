"""R186-02: every statement of both provisioning writers names its relations and catalog functions in full.

Stand-in connections only; the native regressions are in ``test_key_lifecycle_namespace_identity_postgres.py``.
"""

from __future__ import annotations

import re

import pytest
from gpu_marketplace.key_provisioning import security_hold, service

STATEMENTS = {
    f"{module.__name__.rsplit('.', 1)[1]}.{name}": " ".join(str(value).split())
    for module in (service, security_hold)
    for name, value in vars(module).items()
    if name.startswith("_") and type(value).__name__ == "TextClause"
}
RELATIONS = ("workers", "jobs", "worker_public_keys")
CATALOG = (
    "set_config", "pg_has_role", "to_regclass", "pg_backend_pid", "pg_advisory_xact_lock", "hashtextextended",
    "hashtext", "clock_timestamp", "count", "bool_and", "pg_roles", "pg_class", "pg_auth_members",
    "pg_stat_activity",
)


@pytest.mark.parametrize("name", sorted(STATEMENTS))
def test_no_statement_depends_on_the_search_path(name: str) -> None:
    sql = STATEMENTS[name]
    for relation in RELATIONS:
        assert not re.search(rf"\b(FROM|INTO|UPDATE|JOIN) {relation}\b", sql), relation
    for catalog in CATALOG:
        unbound = rf"(?<![.\w]){catalog}\(" if not catalog.startswith("pg_") else rf"(?<![.\w']){catalog}\b"
        assert not re.search(unbound, sql), catalog


def test_both_writers_pin_the_same_search_path() -> None:
    assert service._PINNED_SEARCH_PATH == "pg_catalog, pg_temp"
    assert security_hold._PINNED_SEARCH_PATH is service._PINNED_SEARCH_PATH
