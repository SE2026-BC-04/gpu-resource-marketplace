"""C-FAUCET durable claim reservation, its commit-time guards and exact runtime grants.

The reviewed candidate is ``docs/development/handoffs/phase3/TV2_FAUCET_STORE.md``. This revision follows the landed
0029 provider quarantine guard. Its one new privilege delta is limited to ``faucet_claims``; the inherited
``chain_actions.quarantine_reason`` grant belongs to 0029 and is never repeated or revoked here.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op

from gpu_marketplace.common import rollout_readiness

revision: str = "0030_c_faucet_store"
down_revision: str | None = "0029_provider_quarantine_guard"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PARENT = "0029_provider_quarantine_guard"
ADMIN = "0017_admin_aggregate_grants"
PROVIDER = "0025_provider_registrations"
INDEXER = "0020_chain_index_schema"
WALLET = "0021_wallet_binding_schema"
LOCK_TIMEOUT = "10s"
APPROVED_HEADS = (revision, "0031_dispute_evidence_version")
API_GROUP = "gpm_api_rw"
MANAGER_GROUP = "gpm_manager_rw"

SELECT_COLUMNS = (
    "id", "user_id", "request_key", "request_fingerprint", "wallet_binding_id", "chain_id", "token_contract",
    "deployment_id", "claim_id", "recipient", "amount", "claim_epoch", "expires_at", "state", "created_at", "version",
)
INSERT_COLUMNS = (
    "id", "user_id", "request_key", "request_fingerprint", "wallet_binding_id", "chain_id", "token_contract",
    "deployment_id", "claim_id", "recipient", "amount", "claim_epoch", "expires_at",
)
RUNTIME_GRANTS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (API_GROUP, "SELECT", "faucet_claims", SELECT_COLUMNS),
    (API_GROUP, "INSERT", "faucet_claims", INSERT_COLUMNS),
    (MANAGER_GROUP, "SELECT", "faucet_claims", SELECT_COLUMNS),
    (MANAGER_GROUP, "UPDATE", "faucet_claims", ("state", "version")),
)

FUNCTIONS = ("fn_faucet_claims_guard", "fn_chain_actions_mint_claim_reserved")
TRIGGERS = (
    ("faucet_claims", "trg_faucet_claims_guard"),
    ("chain_actions", "ctrg_chain_actions_mint_claim_reserved"),
)
INDEXES = ("ix_faucet_claims_account", "ix_faucet_claims_wallet", "ix_faucet_claims_epoch")

TABLE_SQL = """CREATE TABLE public.faucet_claims (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    request_key uuid NOT NULL,
    request_fingerprint bytea NOT NULL,
    wallet_binding_id uuid NOT NULL,
    chain_id bigint NOT NULL,
    token_contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    claim_id bytea NOT NULL,
    recipient bytea NOT NULL,
    amount numeric NOT NULL,
    claim_epoch bigint NOT NULL,
    expires_at bigint NOT NULL,
    state varchar(8) NOT NULL DEFAULT 'RESERVED',
    created_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    version bigint NOT NULL DEFAULT 1,
    CONSTRAINT pk_faucet_claims PRIMARY KEY (id),
    CONSTRAINT fk_faucet_claims_user FOREIGN KEY (user_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT fk_faucet_claims_binding FOREIGN KEY (wallet_binding_id)
        REFERENCES public.wallet_bindings (id) ON DELETE RESTRICT,
    CONSTRAINT fk_faucet_claims_action FOREIGN KEY (chain_id, token_contract, deployment_id, claim_id)
        REFERENCES public.chain_actions (chain_id, target_contract, deployment_id, action_id) ON DELETE RESTRICT,
    CONSTRAINT uq_faucet_claims_request_key UNIQUE (user_id, request_key),
    CONSTRAINT uq_faucet_claims_claim_id UNIQUE (claim_id),
    CONSTRAINT ck_faucet_claims_values CHECK (
        chain_id >= 0
        AND octet_length(token_contract) = 20 AND token_contract <> decode(repeat('00', 20), 'hex')
        AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex')
        AND octet_length(claim_id) = 32 AND claim_id <> decode(repeat('00', 32), 'hex')
        AND octet_length(request_fingerprint) = 32
        AND octet_length(recipient) = 20 AND recipient <> decode(repeat('00', 20), 'hex')
        AND amount = trunc(amount) AND amount > 0
        AND amount <= 115792089237316195423570985008687907853269984665640564039457584007913129639935
        AND claim_epoch >= 0 AND version >= 1),
    CONSTRAINT ck_faucet_claims_expiry CHECK (
        claim_epoch::numeric * 86400 < expires_at AND expires_at::numeric <= (claim_epoch::numeric + 1) * 86400),
    CONSTRAINT ck_faucet_claims_state CHECK (state IN ('RESERVED', 'MINTED', 'RELEASED'))
)"""

INDEX_SQL = (
    "CREATE INDEX ix_faucet_claims_account ON public.faucet_claims "
    "(chain_id, token_contract, deployment_id, user_id, created_at) WHERE state <> 'RELEASED'",
    "CREATE INDEX ix_faucet_claims_wallet ON public.faucet_claims "
    "(chain_id, token_contract, deployment_id, recipient, created_at) WHERE state <> 'RELEASED'",
    "CREATE INDEX ix_faucet_claims_epoch ON public.faucet_claims "
    "(chain_id, token_contract, deployment_id, claim_epoch) WHERE state <> 'RELEASED'",
)

FUNCTION_SQL = (
    """CREATE FUNCTION public.fn_faucet_claims_guard() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $faucet$
DECLARE
    refused boolean := false;
    settled varchar;
    quarantined varchar;
BEGIN
    IF TG_OP = 'INSERT' THEN
        refused := NEW.state <> 'RESERVED' OR NEW.version <> 1
            OR NOT EXISTS (
                SELECT 1 FROM public.chain_actions a
                WHERE a.chain_id = NEW.chain_id AND a.target_contract = NEW.token_contract
                    AND a.deployment_id = NEW.deployment_id AND a.action_id = NEW.claim_id
                    AND a.kind = 'MINT_CLAIM' AND a.obligation_id = NEW.id AND a.state = 'PENDING')
            OR NOT EXISTS (
                SELECT 1 FROM public.wallet_bindings b
                WHERE b.id = NEW.wallet_binding_id AND b.user_id = NEW.user_id AND b.chain_id = NEW.chain_id
                    AND b.address = NEW.recipient AND b.state = 'ACTIVE')
            OR NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = NEW.user_id AND u.status = 'ACTIVE');
    ELSE
        refused := OLD.state <> 'RESERVED' OR NEW.state NOT IN ('MINTED', 'RELEASED') OR NEW.version <> OLD.version + 1
            OR (NEW.id, NEW.user_id, NEW.request_key, NEW.request_fingerprint, NEW.wallet_binding_id, NEW.chain_id,
                NEW.token_contract, NEW.deployment_id, NEW.claim_id, NEW.recipient, NEW.amount, NEW.claim_epoch,
                NEW.expires_at, NEW.created_at)
                IS DISTINCT FROM
                (OLD.id, OLD.user_id, OLD.request_key, OLD.request_fingerprint, OLD.wallet_binding_id, OLD.chain_id,
                OLD.token_contract, OLD.deployment_id, OLD.claim_id, OLD.recipient, OLD.amount, OLD.claim_epoch,
                OLD.expires_at, OLD.created_at);
        IF NOT refused THEN
            SELECT a.state, a.quarantine_reason INTO settled, quarantined FROM public.chain_actions a
            WHERE a.chain_id = OLD.chain_id AND a.target_contract = OLD.token_contract
                AND a.deployment_id = OLD.deployment_id AND a.action_id = OLD.claim_id
                AND a.kind = 'MINT_CLAIM' AND a.obligation_id = OLD.id;
            refused := quarantined IS NOT NULL OR settled IS DISTINCT FROM (CASE NEW.state WHEN 'MINTED' THEN 'SUCCEEDED' ELSE 'NOT_APPLICABLE' END);
        END IF;
    END IF;
    IF refused THEN
        RAISE EXCEPTION 'faucet_claim_refused' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$faucet$""",
    """CREATE FUNCTION public.fn_chain_actions_mint_claim_reserved() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $orphan$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM public.faucet_claims f
        WHERE f.id = NEW.obligation_id AND f.claim_id = NEW.action_id AND f.chain_id = NEW.chain_id
            AND f.token_contract = NEW.target_contract AND f.deployment_id = NEW.deployment_id) THEN
        RAISE EXCEPTION 'mint_claim_without_reservation'
            USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NULL;
END;
$orphan$""",
)

TRIGGER_SQL = (
    "CREATE TRIGGER trg_faucet_claims_guard BEFORE INSERT OR UPDATE ON public.faucet_claims "
    "FOR EACH ROW EXECUTE FUNCTION public.fn_faucet_claims_guard()",
    "CREATE CONSTRAINT TRIGGER ctrg_chain_actions_mint_claim_reserved AFTER INSERT ON public.chain_actions "
    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.kind = 'MINT_CLAIM') "
    "EXECUTE FUNCTION public.fn_chain_actions_mint_claim_reserved()",
)
GRANT_SQL = (
    "GRANT SELECT (" + ", ".join(SELECT_COLUMNS) + ") ON public.faucet_claims TO gpm_api_rw, gpm_manager_rw",
    "GRANT INSERT (" + ", ".join(INSERT_COLUMNS) + ") ON public.faucet_claims TO gpm_api_rw",
    "GRANT UPDATE (state, version) ON public.faucet_claims TO gpm_manager_rw",
)
HANDOFF_DDL = (
    TABLE_SQL,
    *INDEX_SQL,
    FUNCTION_SQL[0],
    "REVOKE ALL ON FUNCTION public.fn_faucet_claims_guard() FROM PUBLIC",
    TRIGGER_SQL[0],
    FUNCTION_SQL[1],
    "REVOKE ALL ON FUNCTION public.fn_chain_actions_mint_claim_reserved() FROM PUBLIC",
    TRIGGER_SQL[1],
    *GRANT_SQL,
)


def refuse(message: str) -> RuntimeError:
    return RuntimeError(f"FaucetStore migration refused: {message}. Nothing was changed")


def _check_privileges(bind: sa.engine.Connection, script, *, granted: bool) -> None:  # noqa: ANN001
    """The complete runtime matrix through 0029 plus this revision's FaucetStore delta, if installed."""
    parent = script.get_revision(PARENT).module
    provider = script.get_revision(PROVIDER).module
    admin = script.get_revision(ADMIN).module
    grant_owner = script.get_revision(admin.PARENT).module
    matrix_module = script.get_revision(grant_owner.MATRIX).module
    added = parent._predecessor_grants(script) + parent.RUNTIME_GRANTS + (RUNTIME_GRANTS if granted else ())
    script.get_revision(grant_owner.READER).module.check_privileges(
        bind,
        matrix_module,
        grant_owner.base_grants(script, matrix_module) + grant_owner.RUNTIME_GRANTS + added,
    )

    indexer = script.get_revision(INDEXER).module
    keys = script.get_revision(indexer.KEYS).module
    wallet = script.get_revision(WALLET).module
    roles = list(
        bind.execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names) ORDER BY rolname"),
            {"names": [indexer.GROUP, indexer.LOGIN]},
        ).scalars()
    )
    expected = {
        (privilege, table, column)
        for _, privilege, table, columns in indexer.INDEXER_GRANTS + wallet.INDEXER_GRANTS + provider.INDEXER_GRANTS
        for column in columns
    }
    drift = keys.effective_findings(bind, roles, expected) + keys.ownership_findings(bind, roles)
    if drift:
        raise refuse("Indexer privileges differ from the 0029 matrix: " + matrix_module.report(drift))


def _cumulative_guards(*, installed: bool) -> tuple[tuple[str, str, str, str], ...]:
    guards = (
        rollout_readiness.GUARDS
        + rollout_readiness.DISPUTE_GUARDS
        + rollout_readiness.LISTING_VERSION_GUARDS
        + rollout_readiness.QUOTE_GUARDS
        + rollout_readiness.PROVIDER_GUARDS
        + rollout_readiness.ADMISSION_GUARDS
        + rollout_readiness.AUTHORITY_GUARDS
        + rollout_readiness.AUTHORITY_DISPUTE_GUARDS
    )
    if installed:
        guards += tuple(guard for guard in rollout_readiness.FAUCET_GUARDS if guard[0] == "faucet_claims")
    return guards


def _verify(bind: sa.engine.Connection, script, *, granted: bool, installed: bool) -> None:  # noqa: ANN001
    """Fail closed on the entire 0029 state, then verify this revision's cumulative delta."""
    admin = script.get_revision(ADMIN).module
    grant_owner = script.get_revision(admin.PARENT).module
    matrix_module = script.get_revision(grant_owner.MATRIX).module
    _check_privileges(bind, script, granted=granted)

    found: list[str] = []
    drift = rollout_readiness.role_definition_problems(bind)
    if drift:
        found.append("roles differ from the approved definition: " + matrix_module.report(drift))
    found += script.get_revision(admin.PURGE).module.purge_problems(bind, script, granted=True)
    guard_pins = dict(rollout_readiness.PROVIDER_QUARANTINE_FINGERPRINTS)
    if installed:
        guard_pins.update(rollout_readiness.FAUCET_FINGERPRINTS)
    found += [
        str(problem)
        for problem in rollout_readiness.guard_problems(
            bind,
            _cumulative_guards(installed=installed),
            guard_pins,
        )
        + rollout_readiness.unique_key_problems(bind)
        + rollout_readiness.hold_problems(bind)
        + rollout_readiness.listing_version_shape_problems(bind)
        + rollout_readiness.provider_quarantine_problems(bind)
        + rollout_readiness.admission_problems(bind)
        + rollout_readiness.settlement_problems(bind)
        + rollout_readiness.dispute_problems(bind, authority=True)
        + rollout_readiness.admin_view_problems(bind)
        + (rollout_readiness.faucet_deferred_trigger_problems(bind) if installed else [])
        + (rollout_readiness.faucet_claims_shape_problems(bind) if installed else [])
    ]
    if found:
        raise refuse("cumulative ACL, readiness or guard definitions differ: " + matrix_module.report(found))


def _present_objects(bind: sa.engine.Connection) -> list[str]:
    found = []
    if bind.execute(sa.text("SELECT pg_catalog.to_regclass('public.faucet_claims') IS NOT NULL")).scalar_one():
        found.append("faucet_claims")
    found += list(
        bind.execute(
            sa.text(
                "SELECT p.proname FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = ANY(:names) ORDER BY p.proname"
            ),
            {"names": list(FUNCTIONS)},
        ).scalars()
    )
    found += list(
        bind.execute(
            sa.text(
                "SELECT t.tgname FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND t.tgname = ANY(:names) ORDER BY t.tgname"
            ),
            {"names": [trigger for _, trigger in TRIGGERS]},
        ).scalars()
    )
    found += list(
        bind.execute(
            sa.text(
                "SELECT c.relname FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relname = ANY(:names) ORDER BY c.relname"
            ),
            {"names": list(INDEXES)},
        ).scalars()
    )
    return found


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
    _verify(bind, script, granted=False, installed=False)
    existing = _present_objects(bind)
    if existing:
        raise refuse(f"these FaucetStore objects already exist: {existing!r}")

    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    # Do not wait while holding either table: reservation inserts chain_actions before faucet_claims. NOWAIT leaves
    # both objects untouched when an application transaction is in flight.
    op.execute("LOCK TABLE public.chain_actions IN ACCESS EXCLUSIVE MODE NOWAIT")
    op.execute(TABLE_SQL)
    for statement in INDEX_SQL:
        op.execute(statement)
    for statement in FUNCTION_SQL:
        op.execute(statement)
    for name in FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}() FROM PUBLIC")
    for statement in TRIGGER_SQL:
        op.execute(statement)
    for statement in GRANT_SQL:
        op.execute(statement)
    _verify(bind, script, granted=True, installed=True)


def downgrade() -> None:
    if context.is_offline_mode():
        raise RuntimeError("This revision needs a live connection for its downgrade guard; offline SQL is refused")
    bind = op.get_bind()
    script = op.get_context().script
    script.get_revision(ADMIN).module.preflight(bind, script)
    versions = list(bind.execute(sa.text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions != [revision]:
        raise refuse(f"public.alembic_version must hold exactly [{revision!r}], found {versions!r}")
    heads = script.get_heads()
    if len(heads) != 1 or heads[0] not in APPROVED_HEADS:
        raise refuse(f"the migration graph must have one approved head {APPROVED_HEADS!r}, found {sorted(heads)!r}")
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    # NOWAIT avoids a lock cycle with reserve_claim (chain_actions then faucet_claims) and finish_claim (claim then
    # chain_actions). A concurrent transaction makes the downgrade retryable without touching its evidence.
    op.execute("LOCK TABLE public.chain_actions IN ACCESS EXCLUSIVE MODE NOWAIT")
    op.execute("LOCK TABLE public.faucet_claims IN ACCESS EXCLUSIVE MODE NOWAIT")
    _verify(bind, script, granted=True, installed=True)
    if bind.execute(sa.text("SELECT EXISTS (SELECT 1 FROM public.faucet_claims)")).scalar_one():
        raise refuse("faucet_claims contains claim evidence; there is no downgrade override")

    # Remove the deferred chain_actions dependency before its function and the faucet-side guard objects.
    op.execute("DROP TRIGGER ctrg_chain_actions_mint_claim_reserved ON public.chain_actions")
    op.execute("DROP FUNCTION public.fn_chain_actions_mint_claim_reserved()")
    op.execute("DROP TRIGGER trg_faucet_claims_guard ON public.faucet_claims")
    op.execute("DROP FUNCTION public.fn_faucet_claims_guard()")
    op.execute("DROP TABLE public.faucet_claims")
    _verify(bind, script, granted=False, installed=False)
