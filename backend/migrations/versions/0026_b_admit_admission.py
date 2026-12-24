"""B-ADMIT admission: two definer functions of a dedicated owner, the decision guard and the inert C-3 pair (PROPOSED).

``docs/development/handoffs/phase3/TV2_B_ADMIT_G3_CANDIDATE.md`` revision 4 and ``DEC-P3-BADMIT-G3-02`` (#292). The exact
SQL is ``gpu_marketplace.common.admission_capability.INSTALL``; this file orders it, assigns the owner and derives the
owner's privileges. Applying this revision to a deployment is not authorized.

What it installs, with nothing activated:

* ``fn_admit_intent`` (``EXECUTE`` for ``gpm_api_rw``) and ``fn_abort_intent`` (``EXECUTE`` for ``gpm_manager_rw``), both
  ``SECURITY DEFINER`` and owned by the dedicated ``NOLOGIN`` role ``gpm_admission_owner`` (created by the role bootstrap,
  no member, no membership, not superuser, no ``BYPASSRLS``). They are the only writers of the decision columns of
  ``escrow_intents`` and of a funded Job. No runtime role gets a direct ``UPDATE (state, decided_at, job_id)``.
* the decision guard (``BEFORE UPDATE``, the owner of the matching function is the only legal writer) and the inert
  deferred consistency pair (intent to Job, Job to intent), whose cutover marker is ``NULL``.
* ``fn_job_escrow_pin`` and ``fn_registry_pin`` returning no row, ``fn_registry_freshness_bound`` returning ``NULL``
  (a NEW admission fails closed), ``fn_funded_cutover_seq`` returning ``NULL`` and ``fn_intent_abort_authorized``
  returning ``false`` (abort fails closed). The deployment and the G4 activation replace those bodies; this revision
  does not.
* the owner's column privileges (``OWNER_GRANTS``) and one ``chain_actions`` read policy for ``BIND`` rows.

The migration role must be a superuser or a member of the owner role (``ALTER FUNCTION ... OWNER TO``). The downgrade
refuses once any intent is decided: a decision is evidence and there is no override.

Revision ID: 0026_b_admit_admission
Revises: 0025_provider_registrations
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import admission_capability as capability
from gpu_marketplace.common import rollout_readiness
from gpu_marketplace.common.db_roles import role_definition_problems

revision: str = "0026_b_admit_admission"
down_revision: str | None = "0025_provider_registrations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0025_provider_registrations"
LISTING = "0024_listing_versions"
CHAIN = "0020_chain_index_schema"
WALLET = "0021_wallet_binding_schema"
INTENT = "0023_escrow_intent_schema"
CHAIN_PARENTS = (
    "0018_signed_result_read_grants",
    "0019_storage_schema",
    "0020_chain_index_schema",
    "0021_wallet_binding_schema",
    "0022_chain_relay_schema",
)
ADMIN = "0017_admin_aggregate_grants"

LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
OWNER = capability.OWNER
# This revision grants the runtime groups table privileges of none: ``EXECUTE`` on two functions only.
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = ()

FUNCTIONS = (
    "fn_admit_intent",
    "fn_abort_intent",
    "fn_job_escrow_pin",
    "fn_registry_pin",
    "fn_registry_freshness_bound",
    "fn_funded_cutover_seq",
    "fn_intent_abort_authorized",
    "fn_escrow_intents_guard_decision",
    "fn_escrow_intents_admitted_consistency",
    "fn_jobs_funded_consistency",
)
TRIGGERS = (
    ("jobs", "trg_jobs_funded_consistency"),
    ("escrow_intents", "trg_escrow_intents_admitted_consistency"),
    ("escrow_intents", "trg_escrow_intents_guard_decision"),
)
DROP_SIGNATURES = (
    capability.ADMIT_SIGNATURE,
    capability.ABORT_SIGNATURE,
    "public.fn_job_escrow_pin()",
    "public.fn_registry_pin()",
    "public.fn_registry_freshness_bound()",
    "public.fn_funded_cutover_seq()",
    "public.fn_intent_abort_authorized()",
    "public.fn_escrow_intents_guard_decision()",
    "public.fn_escrow_intents_admitted_consistency()",
    "public.fn_jobs_funded_consistency()",
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(
        f"B-ADMIT admission refused: {message}. The revision is rolled back as a whole; nothing was changed"
    )


def _verify(bind: sa.engine.Connection, script) -> None:  # noqa: ANN001
    """The predecessor state judged with the earlier revisions' own checks, as ``0017.verify`` does, except that the
    guard pass includes the 0024 and 0025 guards (``0017.verify`` knows only the guards of 0003 to 0015), and the Indexer
    group and the provider tables of 0025 are judged as 0025 does."""
    admin = script.get_revision(ADMIN).module
    parent = script.get_revision(admin.PARENT).module
    matrix = script.get_revision(parent.MATRIX).module
    added = admin.RUNTIME_GRANTS
    for earlier in (*CHAIN_PARENTS, INTENT, LISTING, PARENT):
        added += script.get_revision(earlier).module.RUNTIME_GRANTS
    script.get_revision(parent.READER).module.check_privileges(
        bind, matrix, parent.base_grants(script, matrix) + parent.RUNTIME_GRANTS + added
    )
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
            + rollout_readiness.PROVIDER_GUARDS,
        )
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
    ]
    found += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    found += [str(problem) for problem in rollout_readiness.dispute_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.admin_view_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.listing_version_problems(bind)]
    found += [str(problem) for problem in rollout_readiness.provider_registration_problems(bind)]
    chain = script.get_revision(CHAIN).module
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
            + script.get_revision(WALLET).module.INDEXER_GRANTS
            + script.get_revision(PARENT).module.INDEXER_GRANTS
        )
        for column in columns
    }
    found += chain_keys.effective_findings(bind, indexer, expected) + chain_keys.ownership_findings(bind, indexer)
    if found:
        raise refuse("privileges or guards differ from the matrix: " + matrix.report(found))


def _owner_ready(bind: sa.engine.Connection) -> None:
    row = bind.execute(
        sa.text(
            "SELECT r.rolcanlogin, r.rolsuper, r.rolbypassrls, r.rolcreaterole, r.rolcreatedb, r.rolreplication,"
            " pg_catalog.pg_has_role(CURRENT_USER, r.oid, 'MEMBER') AS assignable"
            " FROM pg_catalog.pg_roles AS r WHERE r.rolname = :owner"
        ),
        {"owner": OWNER},
    ).one_or_none()
    if row is None:
        raise refuse(f"the role {OWNER} does not exist; run the role bootstrap first")
    if row.rolcanlogin or row.rolsuper or row.rolbypassrls or row.rolcreaterole or row.rolcreatedb or row.rolreplication:
        raise refuse(f"the role {OWNER} must be NOLOGIN and hold no SUPERUSER, BYPASSRLS, CREATEROLE, CREATEDB or REPLICATION")
    if not row.assignable:
        raise refuse(f"the migration role must be a superuser or a member of {OWNER} to assign function ownership")
    drift = [problem for problem in role_definition_problems(bind) if OWNER in problem]
    if drift:
        raise refuse("the owner role differs from the approved definition: " + "; ".join(drift))
    holds = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM pg_catalog.pg_class c, LATERAL pg_catalog.aclexplode(c.relacl) x"
            "         WHERE x.grantee = r.oid)"
            " + (SELECT count(*) FROM pg_catalog.pg_attribute a, LATERAL pg_catalog.aclexplode(a.attacl) x"
            "     WHERE x.grantee = r.oid)"
            " + (SELECT count(*) FROM pg_catalog.pg_class c WHERE c.relowner = r.oid)"
            " + (SELECT count(*) FROM pg_catalog.pg_proc p WHERE p.proowner = r.oid)"
            " FROM pg_catalog.pg_roles r WHERE r.rolname = :owner"
        ),
        {"owner": OWNER},
    ).scalar_one()
    if holds:
        raise refuse(f"the role {OWNER} already holds privileges or owns objects")


def upgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its preflight; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [PARENT]:
        raise refuse(f"public.alembic_version must hold exactly [{PARENT!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    _verify(bind, script)
    _owner_ready(bind)
    existing = sorted(
        bind.execute(
            sa.text(
                "SELECT proname FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname = ANY(:names)"
            ),
            {"names": list(FUNCTIONS)},
        ).scalars()
    )
    if existing:
        raise refuse(f"these functions already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("LOCK TABLE public.escrow_intents, public.jobs IN ACCESS EXCLUSIVE MODE")
    for statement in capability.INSTALL:
        # driver level: the bodies carry colons ('gpm:worker-key:') that ``text()`` would read as bind parameters
        bind.exec_driver_sql(statement)
    for signature in capability.OWNED_FUNCTIONS:
        op.execute(f"ALTER FUNCTION {signature} OWNER TO {OWNER}")
    op.execute(f"GRANT USAGE ON SCHEMA public TO {OWNER}")
    for name in capability.OWNER_EXECUTE:
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{name} TO {OWNER}")
    for privilege, table, columns in capability.OWNER_GRANTS:
        op.execute(f"GRANT {privilege} ({', '.join(columns)}) ON public.{table} TO {OWNER}")
    op.execute(capability.OWNER_POLICY_SQL)
    problems = rollout_readiness.admission_problems(bind)
    if problems:
        raise refuse("the functions, owner, privileges or guards differ from the reviewed definition: " + ", ".join(map(str, problems)))


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    op.execute("LOCK TABLE public.escrow_intents, public.jobs IN ACCESS EXCLUSIVE MODE")
    decided = bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM public.escrow_intents WHERE state <> 'PENDING')")).scalar_one()
    if decided:
        raise refuse("a decided intent exists; a decision is evidence and there is no override")
    for table, trigger in TRIGGERS:
        op.execute(f"DROP TRIGGER {trigger} ON public.{table}")
    op.execute(f"DROP POLICY {capability.OWNER_POLICY} ON public.chain_actions")
    for signature in DROP_SIGNATURES:
        op.execute(f"DROP FUNCTION {signature}")
    for privilege, table, columns in capability.OWNER_GRANTS:
        op.execute(f"REVOKE {privilege} ({', '.join(columns)}) ON public.{table} FROM {OWNER}")
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {OWNER}")
    left = bind.execute(
        sa.text(
            "SELECT (SELECT count(*) FROM pg_catalog.pg_attribute a, LATERAL pg_catalog.aclexplode(a.attacl) x"
            "         WHERE x.grantee = r.oid)"
            " + (SELECT count(*) FROM pg_catalog.pg_proc p WHERE p.proowner = r.oid)"
            " FROM pg_catalog.pg_roles r WHERE r.rolname = :owner"
        ),
        {"owner": OWNER},
    ).scalar_one()
    if left:
        raise refuse(f"{OWNER} still holds a privilege or an object after the downgrade")
