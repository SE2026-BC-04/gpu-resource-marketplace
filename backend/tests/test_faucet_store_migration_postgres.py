"""C-FAUCET revision 0030 migration, cumulative ACL and downgrade evidence on PostgreSQL 16."""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.repositories.faucet import PostgresFaucetStore
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, PostgresUnitOfWork
from test_faucet_store_postgres import API_LOGIN, LIMITS, call, new_account, reserve
from test_rollout_readiness_postgres import Logins, logins, owner, probe, script

REVISION = "0030_c_faucet_store"
PARENT = "0029_provider_quarantine_guard"
HEAD = "0031_dispute_evidence_version"


@pytest.fixture
def at_parent(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, PARENT)
    return owner


def _quarantine_rights(owner: Engine) -> tuple[bool, bool]:
    with owner.connect() as connection:
        return (
            connection.execute(
                text("SELECT has_column_privilege('gpm_manager_rw', 'public.chain_actions', 'quarantine_reason', 'SELECT')")
            ).scalar_one(),
            connection.execute(
                text("SELECT has_column_privilege('gpm_api_rw', 'public.chain_actions', 'quarantine_reason', 'SELECT')")
            ).scalar_one(),
        )


def test_revision_is_a_single_head_with_the_exact_0029_parent(script) -> None:  # noqa: ANN001, F811
    migration = script.get_revision(REVISION).module
    parent = script.get_revision(PARENT).module

    assert script.get_heads() == [HEAD]
    assert script.get_revision(REVISION).down_revision == PARENT
    assert migration.APPROVED_HEADS == (REVISION, HEAD)
    assert parent.APPROVED_HEADS == (PARENT, REVISION, HEAD)
    assert rollout_readiness.APPROVED_DESCENDANT_REVISIONS[-2:] == (REVISION, HEAD)


def test_upgrade_and_empty_downgrade_preserve_the_inherited_quarantine_grant(
    at_parent: Engine, alembic_config: Config, logins: Logins, script  # noqa: F811
) -> None:
    inherited_before = _quarantine_rights(at_parent)
    assert inherited_before == (True, False)
    assert probe(logins, script).ready

    command.upgrade(alembic_config, REVISION)

    assert probe(logins, script).ready
    assert _quarantine_rights(at_parent) == inherited_before
    with at_parent.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one() == REVISION
        assert connection.execute(text("SELECT count(*) FROM public.faucet_claims")).scalar_one() == 0

    command.downgrade(alembic_config, PARENT)

    assert probe(logins, script).ready
    assert _quarantine_rights(at_parent) == inherited_before
    with at_parent.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one() == PARENT
        assert connection.execute(text("SELECT pg_catalog.to_regclass('public.faucet_claims')")).scalar_one() is None
        assert connection.execute(
            text(
                "SELECT count(*) FROM pg_catalog.pg_proc WHERE pronamespace = 'public'::regnamespace "
                "AND proname = ANY(:names)"
            ),
            {"names": list(script.get_revision(REVISION).module.FUNCTIONS)},
        ).scalar_one() == 0
        assert connection.execute(
            text(
                "SELECT count(*) FROM pg_catalog.pg_trigger WHERE tgname = 'ctrg_chain_actions_mint_claim_reserved'"
            )
        ).scalar_one() == 0
        assert connection.execute(
            text(
                "SELECT has_column_privilege('gpm_manager_rw', 'public.chain_actions', 'quarantine_reason', 'SELECT')"
            )
        ).scalar_one()

    command.upgrade(alembic_config, REVISION)
    assert probe(logins, script).ready


def test_downgrade_refuses_any_claim_without_dropping_guards_or_quarantine_grant(
    at_parent: Engine, alembic_config: Config, logins: Logins, script  # noqa: F811
) -> None:
    command.upgrade(alembic_config, REVISION)
    account = new_account(at_parent)
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    unit = PostgresUnitOfWork(sessionmaker(api), identity=API_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000)
    store = PostgresFaucetStore(unit, decide, LIMITS.amount)
    made = call(account)
    assert reserve(store, made).claim_id == made.action.action_id
    inherited_before = _quarantine_rights(at_parent)

    with pytest.raises(RuntimeError, match="contains claim evidence"):
        command.downgrade(alembic_config, PARENT)

    assert _quarantine_rights(at_parent) == inherited_before == (True, False)
    assert probe(logins, script).ready
    with at_parent.connect() as connection:
        assert connection.execute(text("SELECT version_num FROM public.alembic_version")).scalar_one() == REVISION
        assert connection.execute(text("SELECT count(*) FROM public.faucet_claims")).scalar_one() == 1
        assert connection.execute(
            text(
                "SELECT count(*) FROM pg_catalog.pg_trigger WHERE tgname IN "
                "('trg_faucet_claims_guard', 'ctrg_chain_actions_mint_claim_reserved')"
            )
        ).scalar_one() == 2


def test_revision_refuses_offline_sql(alembic_config: Config) -> None:
    with pytest.raises(RuntimeError, match="live connection"):
        command.upgrade(alembic_config, f"{PARENT}:{REVISION}", sql=True)
