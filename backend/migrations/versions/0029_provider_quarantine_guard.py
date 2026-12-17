"""B04B-P quarantine fix of the provider no-event clear (PROPOSED; provisional number and parent).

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
Revises: 0026_b_admit_admission
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0029_provider_quarantine_guard"
# Provisional: the landing order is #292 (landed, ``0026``), #290, #291, #324, #293, so the real parent is the revision
# before this one when it lands (expected ``0028``). It is fixed at landing, after the actual Alembic predecessor is
# verified. ``0026`` changes no guard, grant or table of ``0025``, so the 0025 body below is the one in place.
down_revision: str | None = "0026_b_admit_admission"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0026_b_admit_admission"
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
    """The runtime grants of every revision up to ``0026``, as ``0026`` itself checks them."""
    provider = script.get_revision(PROVIDER).module
    admin = script.get_revision(provider.ADMIN).module
    grants = admin.RUNTIME_GRANTS
    for earlier in (*provider.CHAIN_PARENTS, provider.INTENT, provider.LISTING, PROVIDER, PARENT):
        grants += tuple(getattr(script.get_revision(earlier).module, "RUNTIME_GRANTS", ()))
    return grants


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
    """The state of ``0026``, judged as ``0026._verify`` judges ``0025`` plus the guards and objects ``0026`` added.

    ``0026._verify`` is not reused: its guard pass lists the guards of ``0025`` and earlier, so on a database that already
    holds ``0026`` the three admission triggers on ``escrow_intents`` and ``jobs`` read as ``UNEXPECTED_TRIGGER``.
    """
    admission = script.get_revision(PARENT).module
    provider = script.get_revision(PROVIDER).module
    admin = script.get_revision(admission.ADMIN).module
    parent = script.get_revision(admin.PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    _check_privileges(bind, script, granted=False)
    keys = script.get_revision(parent.KEYS).module
    hold = script.get_revision(parent.HOLD).module
    keys.check_provisioning(bind, matrix, keys.PROVISION_GRANTS + hold.PROVISION_GRANTS, granted=True)
    found: list[str] = []
    drift = role_definition_problems(bind)
    if drift:
        found.append("roles differ from the approved definition: " + matrix.report(drift))
    found += script.get_revision(parent.RECOVERY).module.recovery_problems(bind)
    found += [
        str(problem)
        for problem in rollout_readiness.guard_problems(
            bind,
            rollout_readiness.GUARDS
            + rollout_readiness.LISTING_VERSION_GUARDS
            + rollout_readiness.QUOTE_GUARDS
            + rollout_readiness.PROVIDER_GUARDS
            + rollout_readiness.ADMISSION_GUARDS,
        )
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
    ]
    found += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    found += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    # not ``listing_version_problems``: its guard pass lists the quote guards of 0024 only, so the admission triggers 0026
    # added to ``escrow_intents`` would read as UNEXPECTED_TRIGGER; the guards are judged above, the shape here
    shape: list[rollout_readiness.Problem] = []
    rollout_readiness._listing_version_shape(bind, shape)  # noqa: SLF001
    found += [str(problem) for problem in shape]
    found += [str(problem) for problem in rollout_readiness.provider_registration_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.admission_problems(bind)]
    chain = script.get_revision(admission.CHAIN).module
    chain_keys = script.get_revision(chain.KEYS).module
    indexer = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [chain.GROUP, chain.LOGIN]},
        ).scalars()
    )
    expected = {
        (privilege, table, column)
        for _, privilege, table, columns in (
            chain.INDEXER_GRANTS
            + script.get_revision(admission.WALLET).module.INDEXER_GRANTS
            + provider.INDEXER_GRANTS
        )
        for column in columns
    }
    found += chain_keys.effective_findings(bind, indexer, expected) + chain_keys.ownership_findings(bind, indexer)
    if found:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(found))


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
    _verify_parent(bind, script)  # every check of 0026 on the state 0026 left, including the admission guards

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    for group, privilege, table, columns in RUNTIME_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {group}")
    op.execute(_function_sql(provider, new_body(provider.PROVIDER_BODY)))
    op.execute(f"REVOKE ALL ON FUNCTION public.{FUNCTION}() FROM PUBLIC")

    _check_privileges(bind, script, granted=True)
    problems = rollout_readiness.provider_quarantine_problems(bind) + rollout_readiness.admission_problems(bind)
    if problems:
        raise refuse("the guard or the admission objects differ from the reviewed definition: " + ", ".join(map(str, problems)))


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
    _check_privileges(bind, script, granted=False)
    problems = rollout_readiness.provider_registration_problems(bind) + rollout_readiness.admission_problems(bind)
    if problems:
        raise refuse("the 0025 guard was not restored exactly: " + ", ".join(map(str, problems)))
