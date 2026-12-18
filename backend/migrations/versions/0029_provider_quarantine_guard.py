"""B04B-P quarantine fix of the provider no-event clear (candidate pending predecessor landing).

``DEC-P3-B04BP-QUARANTINE-06``. ``0022`` lets a PENDING relay action that already carries a ``quarantine_reason`` be closed
``NOT_APPLICABLE`` (the reason is kept), and the clear branch of the ``0025`` provider guard did not look at it. This
revision closes that gap and nothing else:

* ``gpm_manager_rw`` gets ``SELECT (quarantine_reason)`` on ``public.chain_actions``. The row policy of ``0022`` is not
  touched, so the Manager still sees provider kinds (and the kinds it already saw) only. No other grant, no write.
* ``fn_provider_registrations_guard`` is replaced by the body of ``0025`` with exactly one added condition in the clear
  branch: the closed action must have ``quarantine_reason IS NULL``. The condition is a plain ``IS NULL`` test, so it is
  never UNKNOWN, and a role that cannot read the column fails with a privilege error, which is a refusal.

Serialization against a concurrent quarantine needs no extra lock: the relay quarantines only a ``PENDING`` action
(``WHERE state = 'PENDING' AND quarantine_reason IS NULL``) and ``fn_chain_actions_guard`` refuses every update of a row
whose old state is not ``PENDING``. The clear reads a row that is already closed, and a closed row's ``quarantine_reason``
can never change, so a quarantine can not commit between that read and the clear.

The downgrade restores the exact body of ``0025`` (taken from that module) and revokes only the new grant. It changes no
rows, so it needs no data guard; the readiness probe reads the restored body back against the ``0025`` pin.

``read_no_event_close`` of the provider store applies the same condition.

Revision ID: 0029_provider_quarantine_guard
Revises: 0028_dispute_authority
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness

revision: str = "0029_provider_quarantine_guard"
# The candidate follows #291 (``0028``); reconcile again against its actual landed commit before landing #324.
down_revision: str | None = "0028_dispute_authority"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0028_dispute_authority"
SETTLEMENT = "0027_settlement_obligation"
PROVIDER = "0025_provider_registrations"
LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision,)
MANAGER_GROUP = "gpm_manager_rw"
FUNCTION = "fn_provider_registrations_guard"

RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (MANAGER_GROUP, "SELECT", "chain_actions", ("quarantine_reason",)),
)

_OLD_CLEAR = """                    AND a.obligation_id = OLD.id AND a.state = 'NOT_APPLICABLE'
                    AND a.precondition_code = 'PROVIDER_VERSION_PASSED');"""
_NEW_CLEAR = """                    AND a.obligation_id = OLD.id AND a.state = 'NOT_APPLICABLE'
                    AND a.precondition_code = 'PROVIDER_VERSION_PASSED'
                    AND a.quarantine_reason IS NULL);"""


def new_body(previous_body: str) -> str:
    """The body of ``0025`` with the one added condition; anything but exactly one occurrence is refused."""
    if previous_body.count(_OLD_CLEAR) != 1:
        raise RuntimeError("the clear branch of the 0025 guard was not found exactly once")
    return previous_body.replace(_OLD_CLEAR, _NEW_CLEAR)


def _function_sql(parent_module, body: str) -> str:  # noqa: ANN001
    return (
        f"CREATE OR REPLACE FUNCTION public.{FUNCTION}() RETURNS trigger LANGUAGE plpgsql SECURITY INVOKER"
        f" SET search_path = pg_catalog AS $provider${body}$provider$"
    )


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"Provider quarantine guard refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _predecessor_grants(script) -> tuple:  # noqa: ANN001
    """The runtime grants of every revision up to the parent, as the parent itself checks them."""
    settlement = script.get_revision(SETTLEMENT).module
    return settlement.predecessor_grants(script) + settlement.RUNTIME_GRANTS + script.get_revision(PARENT).module.RUNTIME_GRANTS


def _check_privileges(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """The privilege matrix read back with ``0017``'s checker, with or without the grant of this revision."""
    provider = script.get_revision(PROVIDER).module
    parent = script.get_revision(script.get_revision(provider.ADMIN).module.PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    added = _predecessor_grants(script) + (RUNTIME_GRANTS if granted else ())
    script.get_revision(parent.READER).module.check_privileges(
        bind, matrix, parent.base_grants(script, matrix) + parent.RUNTIME_GRANTS + added
    )


def _verify_parent(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    """The state the parent leaves, judged by the parent's own complete check.

    ``0028.verify(granted=True, guarded=True)`` reads the cumulative privileges, guards, admission, settlement and Indexer
    state with the ``0025`` pin of the provider guard. It is run
    only while this revision's grant is absent and the ``0025`` guard body is in place: before the upgrade changes
    anything, and after the downgrade has restored both.
    """
    script.get_revision(PARENT).module.verify(bind, script, granted=True, guarded=True)


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    provider = script.get_revision(PROVIDER).module
    script.get_revision(provider.ADMIN).module.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    _verify_parent(bind, script)  # every check of the parent on the state it left

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    op.execute(_function_sql(provider, new_body(provider.PROVIDER_BODY)))
    op.execute(f"REVOKE ALL ON FUNCTION public.{FUNCTION}() FROM PUBLIC")

    _check_privileges(bind, script, granted=True)
    problems = (
        rollout_readiness.provider_quarantine_problems(bind)
        + rollout_readiness.admission_problems(bind)
        + rollout_readiness.settlement_problems(bind)
        + rollout_readiness.dispute_problems(bind, authority=True)
        + rollout_readiness.guard_problems(
            bind,
            tuple(g for g in rollout_readiness.GUARDS if g[0] in {a[0] for a in rollout_readiness.AUTHORITY_GUARDS})
            + rollout_readiness.AUTHORITY_GUARDS,
        )
    )
    if problems:
        raise refuse("the guard, the admission or the settlement objects differ from the reviewed definition: " + ", ".join(map(str, problems)))


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    provider = script.get_revision(PROVIDER).module
    script.get_revision(provider.ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute(_function_sql(provider, provider.PROVIDER_BODY))
    op.execute(f"REVOKE ALL ON FUNCTION public.{FUNCTION}() FROM PUBLIC")
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {group}")
    _verify_parent(bind, script)  # the 0025 guard body (its own pin) and the parent's privileges, exactly
