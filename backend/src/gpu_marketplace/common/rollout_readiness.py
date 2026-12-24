"""Read-only Phase 2B rollout readiness probe (``P2B-MIG-05``, TV1 ``DEC-P2B-MIG05-01``).

``probe_phase2_rollout`` is the one fail-closed preflight a Manager runs, as ``gpm_manager_app``, before it admits a
Phase 2 task. It reports why the database does not carry the complete rollout: the exact single Alembic head, the
tables and effective privileges of the approved matrix, the runtime role definitions, the session identity and
``session_replication_role``, and the mandatory guard triggers including a pinned fingerprint of each function body. It
reuses the checks the migrations own (``run_privilege_check`` of revision 0007 and ``table_level_problems`` of
revision 0008, over the 0007 matrix plus the deltas ``GRANT_DELTA_REVISION`` names, and ``role_definition_problems``), so there is one
privilege matrix.

At the approved descendant ``0016_dispute_schema`` it also judges the three Dispute guards the same way, with their own
pinned bodies, and the constraints and foreign keys that keep a Dispute, its retention exception and a correction
together (targeted, not a schema audit).

It runs in one ``READ ONLY`` transaction with transaction-local timeouts, always rolls back and closes, repairs
nothing and never retries. A report holds only closed codes and object names taken from reviewed constants; no
driver, SQL or exception text reaches it. Whatever cannot be verified is a problem.

Composition into Manager startup belongs to TV1; nothing calls this yet. ``repositories.phase2_readiness`` runs the
same inspection as a Manager unit of work with a cleanup report. A report is a point-in-time observation and
not an audit of constraints, indexes, column types or rewrite rules. It does check the provisioning identity of
revision 0012 (group, the reserved login when it exists, exact privileges, plus the fence grants of 0013) with that
revision's own function, the three Worker security hold columns and their checks of 0013, and the recovery roles, privileges and
pinned functions of 0014 (targeted, not a schema audit). It does not replace
``tools/verify_alembic_head.py``. See ``docs/development/handoffs/phase2/TV2_P2B_MIG05_READINESS.md``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, fields
from enum import StrEnum
from types import ModuleType

from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine, RowMapping
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from gpu_marketplace.common import admission_capability
from gpu_marketplace.common.db_roles import RoleNames, role_definition_problems

# The pins change only through review, together with the migration that moves the head or the runtime grants.
PHASE2_ROLLOUT_REVISION = "0015_job_purge"
# Approved descendants of the Phase 2 pin. The pin and the Phase 2 matrix stay as they are: a descendant is accepted
# only by its exact id, in an unbroken chain from the pin, and adds the ``RUNTIME_GRANTS`` of the chain so far (TV2 owner
# decision for B-DIS-SCHEMA, 2026-12-09). Nothing here lets a later revision in without review.
APPROVED_DESCENDANT_REVISIONS = ("0016_dispute_schema", "0017_admin_aggregate_grants", "0018_signed_result_read_grants", "0019_storage_schema", "0020_chain_index_schema", "0021_wallet_binding_schema", "0022_chain_relay_schema", "0023_escrow_intent_schema", "0024_listing_versions", "0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
GRANT_DELTA_REVISION = "0013_worker_security_hold"  # the last revision that changes runtime privileges
PROVISIONING_REVISION = "0012_key_provisioning_grants"  # owns the provisioning identity checks
HOLD_REVISION = "0013_worker_security_hold"  # adds the fence columns and their provisioning grants
RECOVERY_REVISION = "0014_gate_b_recovery"  # adds the settlement recovery roles, functions and slot guard branch
PURGE_REVISION = "0015_job_purge"  # adds the purge grants, the delete guard checks and the Listing write refusal
MATRIX_REVISION = "0007_phase2b_r2_grants"
WIDENED_CHECK_REVISION = "0008_manager_revision_read"  # owns table_level_problems
PROBE_IDENTITY = RoleNames().manager_login
SUPPORTED_SERVER_MAJOR = 16
MAX_PROBLEMS = 20

# pg_trigger.tgtype bits: ROW = 1, BEFORE = 2, INSERT = 4, DELETE = 8, UPDATE = 16.
_TRIGGER_TYPES = {"UPDATE": 19, "DELETE": 11, "INSERT_UPDATE": 23, "INSERT_UPDATE_DELETE": 31}
# AFTER ROW constraint triggers, DEFERRABLE INITIALLY DEFERRED: INSERT = 5, UPDATE = 17.
_DEFERRED_TYPES = {"DEFERRED_INSERT": 5, "DEFERRED_UPDATE": 17}

# The guards of revisions 0003, 0004, 0005, 0007, 0009, 0010, 0012, 0013, 0014 and 0015:
# (table, trigger, function, event).
GUARDS = (
    ("jobs", "trg_jobs_guard_update", "fn_jobs_guard_update", "UPDATE"),
    ("jobs", "trg_jobs_guard_delete", "fn_jobs_guard_delete", "DELETE"),
    ("workers", "trg_workers_security_hold_guard", "fn_workers_security_hold_guard", "INSERT_UPDATE"),
    ("gpu_listings", "trg_gpu_listings_guard_update", "fn_gpu_listings_guard_update", "UPDATE"),
    ("gpu_listings", "trg_gpu_listings_refuse_purge", "fn_gpu_listings_refuse_purge", "UPDATE"),
    ("allocations", "trg_allocations_guard_update", "fn_allocations_guard_update", "UPDATE"),
    ("result_inbox", "trg_result_inbox_guard_update", "fn_result_inbox_guard_update", "UPDATE"),
    ("execution_attempts", "trg_execution_attempts_guard_update", "fn_execution_attempts_guard_update", "UPDATE"),
    (
        "execution_attempts",
        "trg_execution_attempts_settlement_closure",
        "fn_settlement_closure_guard",
        "DEFERRED_UPDATE",
    ),
    ("jobs", "trg_jobs_settlement_effect", "fn_settlement_effect_guard", "DEFERRED_UPDATE"),
    ("allocations", "trg_allocations_settlement_effect", "fn_settlement_effect_guard", "DEFERRED_UPDATE"),
    ("result_inbox", "trg_result_inbox_settlement_effect", "fn_settlement_effect_guard", "DEFERRED_UPDATE"),
    ("signed_results", "trg_signed_results_settlement_effect", "fn_settlement_effect_guard", "DEFERRED_INSERT"),
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_settlement_effect",
        "fn_settlement_effect_guard",
        "DEFERRED_INSERT",
    ),
    ("execution_outbox", "trg_execution_outbox_repair_guard", "fn_execution_outbox_repair_guard", "UPDATE"),
    (
        "worker_public_keys",
        "trg_worker_public_keys_guard_update",
        "fn_worker_public_keys_guard_update",
        "UPDATE",
    ),
)

# The count-only view of 0017 and its definition as PostgreSQL 16 prints it, without the schema qualifier.
ADMIN_VIEW = "admin_rejected_inbox_count"
ADMIN_VIEW_DEFINITION = (
    "SELECT count(*) AS rejected_inbox_results FROM result_inbox WHERE ((state)::text = 'REJECTED'::text);"
)

# The guards and constraints that exist only at the approved descendant 0016.
DISPUTE_REVISION = "0016_dispute_schema"
DISPUTE_GUARDS = (
    ("disputes", "trg_disputes_guard_update", "fn_disputes_guard_update", "UPDATE"),
    ("disputes", "trg_disputes_guard_delete", "fn_disputes_guard_delete", "DELETE"),
    (
        "retention_exceptions",
        "trg_retention_exceptions_guard_update",
        "fn_retention_exceptions_guard_update",
        "UPDATE",
    ),
)
DISPUTE_GUARD_FINGERPRINTS = {
    "fn_disputes_guard_update": "a3fe197393c5d109163d8035ecc0817b0eaad7ce14710947d8753db22fc2ddac",
    "fn_disputes_guard_delete": "8068c46e4af740f59fd1826b45baee82a221d438d78e7161d9788013b83a1064",
    "fn_retention_exceptions_guard_update": "8b6c8d5d0358310e029ba6a7eeb1398a195678513320aed8c5ccb733c4caf479",
}

# The guards that exist only from the approved descendant 0024 (D-LIST persistence, #277 section 2.5).
LISTING_VERSION_REVISION = "0024_listing_versions"
LISTING_VERSION_GUARDS = (
    ("gpu_listings", "trg_gpu_listings_versions", "fn_gpu_listings_versions", "INSERT_UPDATE"),
)
# ``escrow_intents`` carries two guards from 0024: the frozen-quote guard of 0023 and the conditional Listing fence.
QUOTE_GUARDS = (
    ("escrow_intents", "trg_escrow_intents_guard_update", "fn_escrow_intents_guard_update", "UPDATE"),
    ("escrow_intents", "trg_escrow_intents_guard_listing", "fn_escrow_intents_guard_listing", "UPDATE"),
)
CONDITIONAL_GUARDS = frozenset(
    {
        "trg_escrow_intents_guard_listing",
        "trg_disputes_check_resolution",
        "trg_escrow_intents_guard_decision",
        "trg_escrow_intents_admitted_consistency",
        "trg_jobs_funded_consistency",
        "trg_chain_actions_settle_backstop",
        "ctrg_chain_actions_mint_claim_reserved",
    }
)  # BEFORE UPDATE ... WHEN (...)
# The guards that exist only from the approved descendant 0025 (B04B-P provider registration projection).
PROVIDER_REVISION = "0025_provider_registrations"
PROVIDER_GUARDS = (
    ("provider_registrations", "trg_provider_registrations_guard", "fn_provider_registrations_guard", "INSERT_UPDATE"),
    (
        "indexer_stream_verifications",
        "trg_indexer_stream_verifications_guard",
        "fn_indexer_stream_verifications_guard",
        "INSERT_UPDATE",
    ),
    # 0025 adds a forward fence trigger to the existing checkpoint table. Judging that table also makes the guard of 0020
    # known, so it is listed with the body 0020 created (pinned below) instead of being read as a bystander trigger.
    ("indexer_checkpoints", "trg_indexer_checkpoints_guard", "fn_indexer_checkpoints_guard", "INSERT_UPDATE"),
    ("indexer_checkpoints", "trg_indexer_checkpoints_fence", "fn_indexer_checkpoints_fence", "UPDATE"),
)
PROVIDER_FINGERPRINTS = {
    "fn_provider_registrations_guard": "2ce687a63578f10164984acb8da76daf97efafaabd2ac3ab0a6f13273847c47f",
    "fn_indexer_stream_verifications_guard": "6a96c19f4b58e3aaa0a2ea0561bcf5e78154442b7d27ff82ea47b38365c78aca",
    "fn_indexer_checkpoints_fence": "146741a1002959f0c7b7c5f2b158066401e49c0549a22fc36cb5c3196dd37e9f",
    # the body of 0020 as created, unchanged by 0025
    "fn_indexer_checkpoints_guard": "8ca72551d9261d0f1f4d874c7e897800f4f1458eb18170671a36d8a9fd16e94e",
}
# From the approved descendant 0029 the provider guard also requires the closed action's ``quarantine_reason`` to be NULL
# (``DEC-P3-B04BP-QUARANTINE-06``). The pin is revision-aware: a database at 0025 keeps the 0025 body, a database at 0029
# must hold this one, and neither accepts the other.
PROVIDER_QUARANTINE_REVISION = "0029_provider_quarantine_guard"
PROVIDER_QUARANTINE_FINGERPRINTS = {
    "fn_provider_registrations_guard": "dc1cde7888285272685e47669dcf96a30bd64c4e962d19547814d0342ef88088",
}
# Revision 0030's claim guard and the deferred orphan check. The deferred trigger is on chain_actions, whose unrelated
# relay/settlement triggers are validated by their own owners; its targeted check below pins only this named trigger.
FAUCET_REVISION = "0030_c_faucet_store"
FAUCET_GUARDS = (
    ("faucet_claims", "trg_faucet_claims_guard", "fn_faucet_claims_guard", "INSERT_UPDATE"),
    ("chain_actions", "ctrg_chain_actions_mint_claim_reserved", "fn_chain_actions_mint_claim_reserved", "DEFERRED_INSERT"),
)
FAUCET_FINGERPRINTS = {
    "fn_faucet_claims_guard": "5a2f5245109735773af304ac35f163b7cebeb88935cdf82c45131a201fc955b8",
    "fn_chain_actions_mint_claim_reserved": "6d12b5316645a827e7517b5730ad9e34013afe74904b6eeb7385b4426935900d",
}
FAUCET_RESERVED_PREDICATE = "new.kind = 'mint_claim'"
# Revision 0031: one generated, opaque evidence identity per reference row and per receipt row, and the inert protected
# reader group. Its column, grant and group checks live in the migration module (``reader_findings``) and are read here.
EVIDENCE_REVISION = "0031_dispute_evidence_version"
EVIDENCE_GUARDS = (
    (
        "simulation_references",
        "trg_simulation_references_evidence_guard",
        "fn_simulation_references_evidence_guard",
        "INSERT_UPDATE_DELETE",
    ),
    ("signed_results", "trg_signed_results_evidence_guard", "fn_signed_results_evidence_guard", "INSERT_UPDATE_DELETE"),
)
EVIDENCE_FINGERPRINTS = {
    "fn_simulation_references_evidence_guard": "410312f534e0a70ddb55567a24fb2ad10b6cb18574a37afa9e51a288e5f2db25",
    "fn_signed_results_evidence_guard": "1e8b7e70e7fb54e7cddd40b087ac33dc57a4c2d3ec02f8eb96f446e6ec7f32b9",
}
EVIDENCE_TABLES = ("simulation_references", "signed_results")
LISTING_VERSION_FINGERPRINTS = {
    "fn_gpu_listings_versions": "c51511f5a9d016dc6243330bc88d298a90b919f22f543fd83f2ee1dade715520",
    "fn_escrow_intents_guard_listing": "330074dd2472b0f9ca4fa0fe27b84fbc0ba533fdcdc4d9177289d658fe4b5a91",
    "fn_escrow_intents_guard_update": "a2aeb5f8d269ed085c19961f2ef31192b55554796e669e5ce16585f8cb4816ca",
}

# The guards that exist only from the approved descendant 0026 (B-DIS authority, TV2_B_DIS_IMPLEMENTATION.md 5.6).
AUTHORITY_REVISION = "0028_dispute_authority"
# Tables other than ``disputes``; ``disputes`` carries its one guard in ``AUTHORITY_DISPUTE_GUARDS`` because the Dispute
# guards of 0016 are judged by ``dispute_problems``.
AUTHORITY_GUARDS = (
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_guard_update",
        "fn_job_reputation_contributions_guard_update",
        "UPDATE",
    ),
    (
        "job_reputation_contributions",
        "trg_job_reputation_contributions_check_correction",
        "fn_job_reputation_contributions_check_correction",
        "DEFERRED_UPDATE",
    ),
    (
        "worker_reputation_aggregates",
        "trg_worker_reputation_aggregates_guard_update",
        "fn_worker_reputation_aggregates_guard_update",
        "UPDATE",
    ),
)
AUTHORITY_DISPUTE_GUARDS = (("disputes", "trg_disputes_check_resolution", "fn_disputes_check_resolution", "DEFERRED_UPDATE"),)
AUTHORITY_FINGERPRINTS = {
    "fn_job_reputation_contributions_guard_update": "f905ec234171124dc2fa401ba1cadbf85e4f5a83737096e276152d04ce1a5993",
    "fn_job_reputation_contributions_check_correction": "f479b5bff548a58150a92d2a3209838892296eafa4aa9095b0f52b7a02856c42",
    "fn_disputes_check_resolution": "3e846a3a415275244fe2a697a1e6419245ca423645a8577f799e57ae8c5c6cdf",
    "fn_worker_reputation_aggregates_guard_update": "6f66b4a45a05e3a863025e6b8bf850268d5d59858a90cecadc3d09b0c7e28115",
}

# SHA-256 of each function body (``pg_proc.prosrc``, UTF-8, no normalization) as the reviewed migration files define
# it. ``tests/test_rollout_readiness.py`` derives them from those files, never from a database.
GUARD_FINGERPRINTS = {
    "fn_jobs_guard_update": "37e76fceaa2cbd40571fd73dca1ea55f49b362308a736198df161bbdf3f3cdcd",
    "fn_jobs_guard_delete": "5a2cb3372498a9ec8cdfffa2d3549b92a7b5df84e9df038b9622fe908e476b67",
    "fn_workers_security_hold_guard": "89f9631445bfb2fab9e44459ba7bbc8d01e51f04c092f77f725cf906947daa16",
    "fn_gpu_listings_guard_update": "3bde72b3c0f1e529bcf604d89fb11f53e7c77cf265a0f79610601fff690d7d36",
    "fn_allocations_guard_update": "a0fc55897b120f4f3edb7e19e85b6b1c3c45004132d8d25eb5a3fdff33f2a05d",
    "fn_result_inbox_guard_update": "ac094aea08d624a07ddb0351e5c7f7191d02d0ccbeb70a2fde5323a4af2d5446",
    "fn_execution_attempts_guard_update": "524bbb97d6048c4b46e56d128a02a4763b6754d457423d12e0f59732d5c5c6ed",
    "fn_settlement_effect_guard": "1021fa399f671abafb95eb5a1ca8ae54a4664b53f32f251f5fa9f2623b637625",
    "fn_settlement_closure_guard": "43e9fe417cc5b35666a587ebb8940302d9bdef7ebc82a59081cb80d66942e467",
    "fn_execution_outbox_repair_guard": "da0649546d2ff6cfde600bb4fd5b754f76051e16e80e3ed805eba972d047078e",
    "fn_worker_public_keys_guard_update": "d5f3894370d7d00977ea18c71d03e05d64f4e1b9e65dfc3b9a4dc5d06bb89dde",
    "fn_gpu_listings_refuse_purge": "fc58c9c704b4e3facc4cf585a5a60e20f084ab301c14bcd83119294f1d8a3df5",
}

# Everything else about a guard function, as every migration that creates one does.
_FUNCTION_ATTRIBUTES = {
    "language": "plpgsql",
    "volatility": "v",
    "parallel": "u",
    "strict": False,
    "leakproof": False,
    "security_definer": False,
}
_FUNCTION_CONFIG = ["search_path=pg_catalog"]

_MAX_SECONDS = 600
_MAX_MILLISECONDS = 600_000
# lock_not_available and query_canceled: what lock_timeout and statement_timeout raise.
_TIMEOUT_STATES = frozenset({"55P03", "57014"})


class ProblemCode(StrEnum):
    MIGRATION_GRAPH = "MIGRATION_GRAPH"
    CONNECT_FAILED = "CONNECT_FAILED"
    CHECKOUT_TIMEOUT = "CHECKOUT_TIMEOUT"
    DATABASE_TIMEOUT = "DATABASE_TIMEOUT"
    DATABASE_ERROR = "DATABASE_ERROR"
    CLEANUP_FAILED = "CLEANUP_FAILED"
    UNSUPPORTED_SERVER = "UNSUPPORTED_SERVER"
    IDENTITY = "IDENTITY"
    REVISION_TABLE_MISSING = "REVISION_TABLE_MISSING"
    REVISION_UNREADABLE = "REVISION_UNREADABLE"
    REVISION_MISMATCH = "REVISION_MISMATCH"
    TABLE_MISSING = "TABLE_MISSING"
    ROLE_MISSING = "ROLE_MISSING"
    ROLE_DEFINITION = "ROLE_DEFINITION"
    PRIVILEGES_NOT_EVALUATED = "PRIVILEGES_NOT_EVALUATED"
    PRIVILEGE_MATRIX = "PRIVILEGE_MATRIX"
    SESSION_REPLICATION_ROLE = "SESSION_REPLICATION_ROLE"
    REPLICATION_OVERRIDE = "REPLICATION_OVERRIDE"
    GUARD_MISSING = "GUARD_MISSING"
    GUARD_DISABLED = "GUARD_DISABLED"
    GUARD_SHAPE = "GUARD_SHAPE"
    GUARD_FUNCTION = "GUARD_FUNCTION"
    GUARD_FUNCTION_ATTRIBUTES = "GUARD_FUNCTION_ATTRIBUTES"
    GUARD_FUNCTION_CONFIG = "GUARD_FUNCTION_CONFIG"
    GUARD_FUNCTION_PUBLIC = "GUARD_FUNCTION_PUBLIC"
    GUARD_FUNCTION_BODY = "GUARD_FUNCTION_BODY"
    UNEXPECTED_TRIGGER = "UNEXPECTED_TRIGGER"
    UNIQUE_KEY_MISSING = "UNIQUE_KEY_MISSING"
    UNIQUE_KEY_SHAPE = "UNIQUE_KEY_SHAPE"
    PROVISIONING_PRIVILEGES = "PROVISIONING_PRIVILEGES"
    HOLD_COLUMN_MISSING = "HOLD_COLUMN_MISSING"
    HOLD_COLUMN_SHAPE = "HOLD_COLUMN_SHAPE"
    HOLD_CHECK_MISSING = "HOLD_CHECK_MISSING"
    HOLD_CHECK_SHAPE = "HOLD_CHECK_SHAPE"
    RECOVERY_FUNCTION = "RECOVERY_FUNCTION"
    RECOVERY_PRIVILEGES = "RECOVERY_PRIVILEGES"
    PURGE_PRIVILEGES = "PURGE_PRIVILEGES"
    DISPUTE_CONSTRAINT_MISSING = "DISPUTE_CONSTRAINT_MISSING"
    DISPUTE_CONSTRAINT_SHAPE = "DISPUTE_CONSTRAINT_SHAPE"
    ADMIN_VIEW_SHAPE = "ADMIN_VIEW_SHAPE"
    LISTING_COLUMN_MISSING = "LISTING_COLUMN_MISSING"
    LISTING_COLUMN_SHAPE = "LISTING_COLUMN_SHAPE"
    LISTING_CHECK_MISSING = "LISTING_CHECK_MISSING"
    LISTING_CHECK_SHAPE = "LISTING_CHECK_SHAPE"
    ADMISSION_OWNER = "ADMISSION_OWNER"
    ADMISSION_FUNCTION = "ADMISSION_FUNCTION"
    ADMISSION_PRIVILEGES = "ADMISSION_PRIVILEGES"
    ADMISSION_EXECUTE = "ADMISSION_EXECUTE"
    ADMISSION_POLICY = "ADMISSION_POLICY"
    SETTLEMENT_FUNCTION = "SETTLEMENT_FUNCTION"
    SETTLEMENT_EXECUTE = "SETTLEMENT_EXECUTE"
    SETTLEMENT_TRIGGER = "SETTLEMENT_TRIGGER"
    SETTLEMENT_POLICY = "SETTLEMENT_POLICY"
    SETTLEMENT_INDEX = "SETTLEMENT_INDEX"
    PROVIDER_COLUMN_MISSING = "PROVIDER_COLUMN_MISSING"
    PROVIDER_COLUMN_SHAPE = "PROVIDER_COLUMN_SHAPE"
    PROVIDER_CONSTRAINT_MISSING = "PROVIDER_CONSTRAINT_MISSING"
    PROVIDER_CONSTRAINT_SHAPE = "PROVIDER_CONSTRAINT_SHAPE"
    PROVIDER_INDEX_SHAPE = "PROVIDER_INDEX_SHAPE"
    FAUCET_COLUMN_MISSING = "FAUCET_COLUMN_MISSING"
    FAUCET_COLUMN_SHAPE = "FAUCET_COLUMN_SHAPE"
    FAUCET_CONSTRAINT_MISSING = "FAUCET_CONSTRAINT_MISSING"
    FAUCET_CONSTRAINT_SHAPE = "FAUCET_CONSTRAINT_SHAPE"
    FAUCET_INDEX_MISSING = "FAUCET_INDEX_MISSING"
    FAUCET_INDEX_SHAPE = "FAUCET_INDEX_SHAPE"
    EVIDENCE_COLUMN_MISSING = "EVIDENCE_COLUMN_MISSING"
    EVIDENCE_COLUMN_SHAPE = "EVIDENCE_COLUMN_SHAPE"
    EVIDENCE_READER = "EVIDENCE_READER"


@dataclass(frozen=True)
class Problem:
    """A closed code and, at most, the name of an object this module or the reviewed matrix already names."""

    code: ProblemCode
    subject: str | None = None

    def __str__(self) -> str:
        return self.code.value if self.subject is None else f"{self.code.value}:{self.subject}"


@dataclass(frozen=True)
class RolloutReadiness:
    """At most ``MAX_PROBLEMS`` reasons against activation; ``omitted`` counts the ones left out."""

    problems: tuple[Problem, ...]
    omitted: int = 0

    @classmethod
    def of(cls, found: Sequence[Problem]) -> RolloutReadiness:
        return cls(tuple(found[:MAX_PROBLEMS]), max(len(found) - MAX_PROBLEMS, 0))

    @property
    def ready(self) -> bool:
        return not self.problems and not self.omitted

    def describe(self) -> tuple[str, ...]:
        lines = tuple(str(problem) for problem in self.problems)
        return (*lines, f"and {self.omitted} more") if self.omitted else lines


@dataclass(frozen=True)
class RolloutGraph:
    """What the inspection takes from the reviewed migrations."""

    matrix: ModuleType
    delta: tuple
    widened: Callable[..., list[str]]
    provisioning: ModuleType
    provision_grants: tuple
    recovery: ModuleType
    purge: ModuleType
    script: ScriptDirectory
    # revision id -> the runtime grants the revision adds to the Phase 2 matrix
    descendants: Mapping[str, tuple] = field(default_factory=dict)


@dataclass(frozen=True, kw_only=True)
class ProbeBudgets:
    """Explicit time limits of one probe. There are no defaults: production values are not decided."""

    connect_timeout_seconds: int
    pool_timeout_seconds: int
    statement_timeout_ms: int
    lock_timeout_ms: int

    def __post_init__(self) -> None:
        for item in fields(self):
            value = getattr(self, item.name)
            limit = _MAX_MILLISECONDS if item.name.endswith("_ms") else _MAX_SECONDS
            if type(value) is not int or not 1 <= value <= limit:
                raise ValueError(f"{item.name} must be an integer in [1, {limit}]")


def create_probe_engine(database_url: str, budgets: ProbeBudgets) -> Engine:
    """A one-connection Engine whose connect, checkout and every statement from startup on are bounded."""
    return create_engine(
        database_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=budgets.pool_timeout_seconds,
        connect_args={
            "connect_timeout": budgets.connect_timeout_seconds,
            "options": f"-c statement_timeout={budgets.statement_timeout_ms} -c lock_timeout={budgets.lock_timeout_ms}",
        },
    )


def probe_phase2_rollout(engine: Engine, script: ScriptDirectory, budgets: ProbeBudgets) -> RolloutReadiness:
    """Inspect the database behind ``engine``; ``script`` is the repository migration directory."""
    graph = load_rollout_graph(script)
    if graph is None:
        return RolloutReadiness((Problem(ProblemCode.MIGRATION_GRAPH),))

    try:
        connection = engine.connect()
    except Exception as error:  # noqa: BLE001 - reduced to a closed code
        return RolloutReadiness((connect_problem(error),))

    found: list[Problem] = []
    try:
        found = inspect_rollout(connection, graph, budgets)
    finally:
        if not _release(connection):
            found.append(Problem(ProblemCode.CLEANUP_FAILED))
    return RolloutReadiness.of(found)


def load_rollout_graph(script: ScriptDirectory) -> RolloutGraph | None:
    """``None`` unless ``script`` has exactly the expected head and the checks it needs."""
    try:
        heads = script.get_heads()
        descendants: dict[str, tuple] = {}
        if heads != [PHASE2_ROLLOUT_REVISION]:
            if len(heads) != 1:
                return None
            # Walk from the head down to the pin; every step must be approved by its exact id.
            chain, current = [], heads[0]
            while current != PHASE2_ROLLOUT_REVISION:
                if current not in APPROVED_DESCENDANT_REVISIONS:
                    return None
                chain.append(script.get_revision(current))
                current = chain[-1].down_revision
            added: tuple = ()
            for descendant in reversed(chain):
                added += tuple(descendant.module.RUNTIME_GRANTS)
                descendants[descendant.revision] = added
        matrix = script.get_revision(MATRIX_REVISION).module
        delta = script.get_revision(GRANT_DELTA_REVISION).module.METADATA_GRANTS
        widened = script.get_revision(WIDENED_CHECK_REVISION).module.table_level_problems
        provisioning = script.get_revision(PROVISIONING_REVISION).module
        hold = script.get_revision(HOLD_REVISION).module
        grants = provisioning.PROVISION_GRANTS + hold.PROVISION_GRANTS
        recovery = script.get_revision(RECOVERY_REVISION).module
        purge = script.get_revision(PURGE_REVISION).module
        return RolloutGraph(matrix, delta, widened, provisioning, grants, recovery, purge, script, descendants)
    except Exception:
        return None


def connect_problem(error: Exception) -> Problem:
    timed_out = isinstance(error, PoolTimeoutError)
    return Problem(ProblemCode.CHECKOUT_TIMEOUT if timed_out else ProblemCode.CONNECT_FAILED)


def inspect_rollout(connection: Connection, graph: RolloutGraph, budgets: ProbeBudgets) -> list[Problem]:
    """Inspect over a connection with no transaction yet; the caller rolls it back and closes it."""
    found: list[Problem] = []
    try:
        _inspect(connection, graph, budgets, found)
    except DBAPIError as error:
        timed_out = getattr(error.orig, "sqlstate", None) in _TIMEOUT_STATES
        found.append(Problem(ProblemCode.DATABASE_TIMEOUT if timed_out else ProblemCode.DATABASE_ERROR))
    except Exception:
        found.append(Problem(ProblemCode.DATABASE_ERROR))
    return found


def _release(connection: Connection) -> bool:
    """Roll back and close; a connection that cannot be rolled back is thrown away."""
    clean = True
    try:
        connection.rollback()
    except Exception:
        clean = False
        try:
            connection.invalidate()
        except Exception:
            pass
    try:
        connection.close()
    except Exception:
        clean = False
    return clean


def _inspect(connection: Connection, graph: RolloutGraph, budgets: ProbeBudgets, found: list[Problem]) -> None:
    # An explicit isolation level also overrides an AUTOCOMMIT engine, where READ ONLY would not hold.
    connection.execution_options(isolation_level="REPEATABLE READ")
    connection.exec_driver_sql("SET TRANSACTION READ ONLY")
    connection.execute(
        text(
            "SELECT pg_catalog.set_config('statement_timeout', :statement, true), "
            "pg_catalog.set_config('lock_timeout', :lock, true)"
        ),
        {"statement": f"{budgets.statement_timeout_ms}ms", "lock": f"{budgets.lock_timeout_ms}ms"},
    )
    _session_checks(connection, found)
    deployed = _revision_checks(connection, graph, found)
    # Only the deployed revision's own additions count: the descendant's grants on a Phase 2 database are drift.
    added = graph.descendants.get(deployed, ()) if deployed is not None else ()
    _matrix_checks(connection, graph.matrix, graph.delta + added, graph.widened, found)
    versioned = _has_listing_versions(deployed)
    provider = _has_provider_registrations(deployed)
    admitted = _has_admission(deployed)
    authorized = _at_or_after(deployed, AUTHORITY_REVISION)
    faucet = _has_faucet(deployed)
    evidenced = _has_evidence(deployed)
    guards = GUARDS + LISTING_VERSION_GUARDS + QUOTE_GUARDS if versioned else GUARDS
    guards = guards + PROVIDER_GUARDS if provider else guards
    guards = guards + ADMISSION_GUARDS if admitted else guards
    guards = guards + AUTHORITY_GUARDS if authorized else guards
    if faucet:
        # The deferred orphan guard is checked by name below because chain_actions already owns other triggers.
        guards += tuple(guard for guard in FAUCET_GUARDS if guard[0] == "faucet_claims")
    if evidenced:
        guards += EVIDENCE_GUARDS
    pins: dict[str, str] = {}
    if _has_provider_quarantine(deployed):
        pins.update(PROVIDER_QUARANTINE_FINGERPRINTS)
    if faucet:
        pins.update(FAUCET_FINGERPRINTS)
    if evidenced:
        pins.update(EVIDENCE_FINGERPRINTS)
    _guard_checks(connection, found, guards, pins or None)
    _unique_key_checks(connection, found)
    _hold_checks(connection, found)
    _provisioning_checks(connection, graph.provisioning, graph.provision_grants, found)
    _recovery_checks(connection, graph.recovery, found)
    _purge_checks(connection, graph, found)
    if deployed in graph.descendants:  # every approved descendant keeps the Dispute guards of 0016
        found.extend(dispute_problems(connection, authority=authorized))
    if any(grant[2] == ADMIN_VIEW for grant in added):
        found.extend(admin_view_problems(connection))
    if versioned:  # the Listing columns, CHECKs and the quote guards of 0024
        _listing_version_shape(connection, found)
    if provider:  # the two tables of 0025
        _provider_registration_shape(connection, found)
    if admitted:  # the capability of 0026; its trigger guards were judged with the others above
        _admission_shape(connection, found)
    if _has_settlement(deployed):  # the SETTLE policy, backstop, index and owner functions of 0027
        found.extend(settlement_problems(connection))
    if faucet:
        found.extend(faucet_deferred_trigger_problems(connection))
        found.extend(faucet_claims_shape_problems(connection))
    if evidenced:
        found.extend(evidence_shape_problems(connection))
        found.extend(evidence_reader_problems(connection, graph.script))


def _has_provider_quarantine(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(PROVIDER_QUARANTINE_REVISION)


def _has_provider_registrations(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(PROVIDER_REVISION)


def _has_settlement(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(SETTLEMENT_REVISION)


def _has_admission(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(ADMISSION_REVISION)


def _has_faucet(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(FAUCET_REVISION)


def _has_evidence(deployed: str | None) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(EVIDENCE_REVISION)


def _at_or_after(deployed: str | None, revision: str) -> bool:
    order = APPROVED_DESCENDANT_REVISIONS
    return deployed in order and order.index(deployed) >= order.index(revision)


def _has_listing_versions(deployed: str | None) -> bool:
    return _at_or_after(deployed, LISTING_VERSION_REVISION)


def _session_checks(connection: Connection, found: list[Problem]) -> None:
    version, session_user, current_user, replication = connection.execute(
        text(
            "SELECT pg_catalog.current_setting('server_version_num')::integer, session_user, current_user, "
            "pg_catalog.current_setting('session_replication_role')"
        )
    ).one()
    if version // 10000 != SUPPORTED_SERVER_MAJOR:
        found.append(Problem(ProblemCode.UNSUPPORTED_SERVER))
    if (session_user, current_user) != (PROBE_IDENTITY, PROBE_IDENTITY):
        found.append(Problem(ProblemCode.IDENTITY))
    if replication != "origin":
        found.append(Problem(ProblemCode.SESSION_REPLICATION_ROLE))


def _revision_checks(connection: Connection, graph: RolloutGraph, found: list[Problem]) -> str | None:
    """The deployed revision when it is the pin or an approved descendant; otherwise a problem and ``None``."""
    exists = connection.execute(text("SELECT pg_catalog.to_regclass('public.alembic_version') IS NOT NULL")).scalar_one()
    if not exists:
        found.append(Problem(ProblemCode.REVISION_TABLE_MISSING))
        return None
    # The Manager holds a column privilege only, which a table privilege check does not see.
    readable = connection.execute(
        text("SELECT pg_catalog.has_column_privilege('public.alembic_version', 'version_num', 'SELECT')")
    ).scalar_one()
    if not readable:
        found.append(Problem(ProblemCode.REVISION_UNREADABLE))
        return None
    versions = list(connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars())
    if versions == [PHASE2_ROLLOUT_REVISION] or (len(versions) == 1 and versions[0] in graph.descendants):
        return versions[0]
    found.append(Problem(ProblemCode.REVISION_MISMATCH))
    return None


def _matrix_checks(
    connection: Connection, matrix: ModuleType, delta: tuple, widened: Callable[..., list[str]], found: list[Problem]
) -> None:
    grants = matrix.PHASE1_API_GRANTS + matrix.R2_GRANTS + delta
    present = set(
        connection.execute(
            text(
                "SELECT c.relname FROM pg_catalog.pg_class AS c "
                "WHERE c.relnamespace = 'public'::pg_catalog.regnamespace "
                "AND (c.relkind IN ('r', 'p') OR (c.relkind = 'v' AND c.relname = :view))"
            ),
            {"view": ADMIN_VIEW},
        ).scalars()
    )
    missing = [Problem(ProblemCode.TABLE_MISSING, table) for table in sorted({g[2] for g in grants} - present)]
    roles = set(connection.execute(text("SELECT rolname FROM pg_catalog.pg_roles")).scalars())
    missing += [Problem(ProblemCode.ROLE_MISSING, role) for role in matrix.RUNTIME_ROLES if role not in roles]
    found.extend(missing)

    drifted = {problem.split(":", 1)[0] for problem in role_definition_problems(connection)}
    found.extend(Problem(ProblemCode.ROLE_DEFINITION, role) for role in matrix.RUNTIME_ROLES if role in drifted)
    if _replication_override(connection, list(matrix.RUNTIME_ROLES)):
        found.append(Problem(ProblemCode.REPLICATION_OVERRIDE))

    # The privilege self-check cannot run over a missing table or role.
    if missing:
        found.append(Problem(ProblemCode.PRIVILEGES_NOT_EVALUATED))
        return
    try:
        matrix.run_privilege_check(connection, grants)
    except RuntimeError:
        # The findings are free text worded for a migration run, so only the fact is reported.
        found.append(Problem(ProblemCode.PRIVILEGE_MATRIX))
    else:
        # The per-column comparison cannot see a whole-table grant where an entry names every column.
        if widened(connection, matrix, grants):
            found.append(Problem(ProblemCode.PRIVILEGE_MATRIX))


def _provisioning_checks(
    connection: Connection, provisioning: ModuleType, grants: tuple, found: list[Problem]
) -> None:
    """The provisioning group and, when it exists, the reserved login, against the checks of revision 0012.

    A login that does not exist means provisioning is disabled and is not a problem. A login that does exist is judged
    as strictly as the group: definition, membership and every privilege. The check reads catalogs only, so the
    Manager needs no privilege beyond its own; the findings are free text, so only the fact is reported.
    """
    group, login = provisioning.GROUP, provisioning.LOGIN
    roles = set(connection.execute(text("SELECT rolname FROM pg_catalog.pg_roles")).scalars())
    if group not in roles:
        found.append(Problem(ProblemCode.ROLE_MISSING, group))
        return
    drifted = {problem.split(":", 1)[0] for problem in role_definition_problems(connection)}
    found.extend(Problem(ProblemCode.ROLE_DEFINITION, role) for role in (group, login) if role in drifted)
    if provisioning.provisioning_problems(connection, grants, granted=True):
        found.append(Problem(ProblemCode.PROVISIONING_PRIVILEGES))


def _purge_checks(connection: Connection, graph: RolloutGraph, found: list[Problem]) -> None:
    """The purge group and, when it exists, the reserved login, against the matrix of revision 0015."""
    group, login = graph.purge.GROUP, graph.purge.LOGIN
    if group not in graph.purge.existing_roles(connection):
        found.append(Problem(ProblemCode.ROLE_MISSING, group))
        return
    drifted = {problem.split(":", 1)[0] for problem in role_definition_problems(connection)}
    found.extend(Problem(ProblemCode.ROLE_DEFINITION, role) for role in (group, login) if role in drifted)
    if graph.purge.purge_problems(connection, graph.script):
        found.append(Problem(ProblemCode.PURGE_PRIVILEGES))


def _replication_override(connection: Connection, runtime_roles: list[str]) -> bool:
    """A stored role or database setting, or a privilege, that lets a runtime session skip ordinary triggers."""
    return connection.execute(
        text(
            "SELECT EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_db_role_setting AS s"
            " CROSS JOIN LATERAL pg_catalog.unnest(s.setconfig) AS entry(setting)"
            " WHERE pg_catalog.starts_with(entry.setting, 'session_replication_role=')"
            " AND entry.setting <> 'session_replication_role=origin'"
            " AND s.setdatabase IN (0, (SELECT d.oid FROM pg_catalog.pg_database AS d"
            "                           WHERE d.datname = pg_catalog.current_database()))"
            " AND (s.setrole = 0 OR s.setrole IN (SELECT r.oid FROM pg_catalog.pg_roles AS r"
            "                                    WHERE r.rolname = ANY(CAST(:roles AS text[]))))"
            ") OR EXISTS ("
            " SELECT 1 FROM pg_catalog.pg_roles AS r WHERE r.rolname = ANY(CAST(:roles AS text[]))"
            " AND pg_catalog.has_parameter_privilege(r.oid, 'session_replication_role', 'SET'))"
        ),
        {"roles": runtime_roles},
    ).scalar_one()


_TRIGGER_QUERY = text("""
    SELECT c.relname AS table_name,
           t.tgname AS trigger_name,
           t.tgenabled IN ('O', 'A') AS enabled,
           t.tgtype AS kind,
           t.tgqual IS NULL AND t.tgattr = ''::pg_catalog.int2vector AND t.tgnargs = 0
               AND t.tgoldtable IS NULL AND t.tgnewtable IS NULL AND t.tgparentid = 0 AS plain,
           t.tgqual IS NOT NULL AND t.tgattr = ''::pg_catalog.int2vector AND t.tgnargs = 0
               AND t.tgoldtable IS NULL AND t.tgnewtable IS NULL AND t.tgparentid = 0 AS conditional,
           t.tgconstraint = 0 AND NOT t.tgdeferrable AND NOT t.tginitdeferred AS immediate,
           t.tgconstraint <> 0 AND t.tgdeferrable AND t.tginitdeferred AS deferred,
           n.nspname AS function_schema,
           p.proname AS function_name,
           p.pronargs = 0 AND NOT p.proretset
               AND p.prorettype = 'pg_catalog.trigger'::pg_catalog.regtype AS trigger_signature,
           l.lanname AS language,
           p.provolatile AS volatility,
           p.proparallel AS parallel,
           p.proisstrict AS strict,
           p.proleakproof AS leakproof,
           p.prosecdef AS security_definer,
           p.proowner = c.relowner AS owned_by_table_owner,
           p.proconfig AS config,
           p.prosrc AS body,
           EXISTS (
               SELECT 1 FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS a
               WHERE a.grantee = 0
           ) AS public_execute
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
    JOIN pg_catalog.pg_language AS l ON l.oid = p.prolang
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND c.relname = ANY(CAST(:tables AS text[]))
        AND NOT t.tgisinternal
""")
_FAUCET_DEFERRED_QUERY = text(
    _TRIGGER_QUERY.text.replace(
        "c.relname = ANY(CAST(:tables AS text[]))",
        "c.relname = 'chain_actions' AND t.tgname = 'ctrg_chain_actions_mint_claim_reserved'",
    )
)
_FAUCET_DEFERRED_PREDICATE_QUERY = text("""
    SELECT pg_catalog.substring(pg_catalog.pg_get_triggerdef(t.oid), ' WHEN (.*) EXECUTE (FUNCTION|PROCEDURE) ')
    FROM pg_catalog.pg_trigger AS t
    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relname = 'chain_actions'
      AND t.tgname = 'ctrg_chain_actions_mint_claim_reserved' AND NOT t.tgisinternal
""")


# Revision 0011: one public key is registered once, across all Workers and retired rows.
UNIQUE_KEY_CONSTRAINT = "uq_worker_public_keys_raw"

_UNIQUE_KEY_QUERY = text("""
    SELECT k.condeferrable AS deferrable,
           k.condeferred AS deferred,
           k.convalidated AS validated,
           k.conkey = ARRAY[a.attnum] AS raw_only,
           i.indisunique AND i.indisvalid AND i.indisready AND i.indnkeyatts = 1 AND i.indnatts = 1
               AND i.indpred IS NULL AND i.indexprs IS NULL AS plain_unique_index
    FROM pg_catalog.pg_constraint AS k
    JOIN pg_catalog.pg_index AS i ON i.indexrelid = k.conindid
    LEFT JOIN pg_catalog.pg_attribute AS a
           ON a.attrelid = k.conrelid AND a.attname = 'public_key_raw' AND NOT a.attisdropped
    WHERE k.conrelid = pg_catalog.to_regclass('public.worker_public_keys')
        AND k.conname = :name AND k.contype = 'u'
""")


def unique_key_problems(connection: Connection) -> list[Problem]:
    """The ``0011`` check on its own, for a migration that builds on it."""
    found: list[Problem] = []
    _unique_key_checks(connection, found)
    return found


def _unique_key_checks(connection: Connection, found: list[Problem]) -> None:
    """The named global ``UNIQUE`` of ``0011`` on ``public.worker_public_keys``, whatever the revision pin says.

    Only this constraint is judged; this is not a general constraint or index audit.
    """
    row = connection.execute(_UNIQUE_KEY_QUERY, {"name": UNIQUE_KEY_CONSTRAINT}).mappings().one_or_none()
    if row is None:
        found.append(Problem(ProblemCode.UNIQUE_KEY_MISSING, UNIQUE_KEY_CONSTRAINT))
    elif (
        row["deferrable"] or row["deferred"] or not row["validated"] or not row["raw_only"]
        or not row["plain_unique_index"]
    ):
        found.append(Problem(ProblemCode.UNIQUE_KEY_SHAPE, UNIQUE_KEY_CONSTRAINT))


def guard_problems(
    connection: Connection,
    guards: Sequence[tuple[str, str, str, str]] = GUARDS,
    pins: Mapping[str, str] | None = None,
) -> list[Problem]:
    """Judge ``guards`` (default: every mandatory guard); a migration passes the guards of its predecessors."""
    found: list[Problem] = []
    _guard_checks(connection, found, guards, pins)
    return found


HOLD_TABLE = "workers"
# (type, NOT NULL, default expression) as ``format_type``, ``attnotnull`` and ``pg_get_expr`` report them.
HOLD_COLUMNS = {
    "security_hold": ("boolean", True, "false"),
    "security_hold_at": ("timestamp(6) with time zone", False, None),
    "security_hold_version": ("bigint", True, "'0'::bigint"),
}
# ``pg_get_constraintdef`` text of the three CHECK constraints of revision 0013.
HOLD_CHECKS = {
    "ck_workers_security_hold_version": "CHECK ((security_hold_version >= 0))",
    "ck_workers_security_hold_at": "CHECK (((security_hold_version = 0) = (security_hold_at IS NULL)))",
    "ck_workers_security_hold_state": "CHECK (((NOT security_hold) OR (security_hold_version > 0)))",
}

_HOLD_COLUMN_QUERY = text("""
    SELECT a.attname AS name,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
           a.attnotnull AS not_null,
           pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
           a.attgenerated = '' AND a.attidentity = '' AS plain
    FROM pg_catalog.pg_attribute AS a
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attrelid = pg_catalog.to_regclass('public.workers') AND a.attnum > 0 AND NOT a.attisdropped
      AND a.attname = ANY(CAST(:names AS pg_catalog.text[]))
""")
_HOLD_CHECK_QUERY = text("""
    SELECT c.conname AS name, pg_catalog.pg_get_constraintdef(c.oid) AS definition, c.convalidated AS validated
    FROM pg_catalog.pg_constraint AS c
    WHERE c.conrelid = pg_catalog.to_regclass('public.workers') AND c.contype = 'c'
      AND c.conname = ANY(CAST(:names AS pg_catalog.text[]))
""")


def hold_problems(connection: Connection) -> list[Problem]:
    """The fence columns and CHECKs of ``0013``, for a later migration's preflight."""
    found: list[Problem] = []
    _hold_checks(connection, found)
    return found


def _hold_checks(connection: Connection, found: list[Problem]) -> None:
    """Definition, nullability and default of the three fence columns and the three CHECKs of ``0013``.

    Targeted security invariants of the Worker incident fence, not a general schema audit.
    """
    columns = {row["name"]: row for row in connection.execute(_HOLD_COLUMN_QUERY, {"names": list(HOLD_COLUMNS)}).mappings()}
    for name, (kind, not_null, default) in HOLD_COLUMNS.items():
        row = columns.get(name)
        if row is None:
            found.append(Problem(ProblemCode.HOLD_COLUMN_MISSING, name))
        elif (row["type"], row["not_null"], row["default_expression"]) != (kind, not_null, default) or not row["plain"]:
            found.append(Problem(ProblemCode.HOLD_COLUMN_SHAPE, name))
    checks = {row["name"]: row for row in connection.execute(_HOLD_CHECK_QUERY, {"names": list(HOLD_CHECKS)}).mappings()}
    for name, definition in HOLD_CHECKS.items():
        row = checks.get(name)
        if row is None:
            found.append(Problem(ProblemCode.HOLD_CHECK_MISSING, name))
        elif row["definition"] != definition or not row["validated"]:
            found.append(Problem(ProblemCode.HOLD_CHECK_SHAPE, name))


# Revision 0014: the two settlement recovery functions, pinned like the guard functions. The bounds function is the one
# object an operator changes (its body is the enabling step), so its existence and shape are judged and not its body.
_BOUNDS_RESULT = "TABLE(max_entries integer, max_bytes integer, evidence_ref_max_length integer)"
RECOVERY_FUNCTION_FINGERPRINTS = {
    "settlement_approve": "19a3b8fd774562b65b3c6a0fce0e76877f403423beaa08ea5ea903ffadc01f78",
    "settlement_apply": "711c01252ddfc1642e3ae6a042b7d0dc932577cac6ffce575e6338d3c0f7095a",
}
_RECOVERY_FUNCTION_QUERY = text("""
    SELECT p.proname AS name,
           pg_catalog.pg_get_function_identity_arguments(p.oid) AS identity,
           pg_catalog.pg_get_userbyid(p.proowner) AS owner,
           p.prosecdef AS security_definer,
           p.prolang = (SELECT oid FROM pg_catalog.pg_language WHERE lanname = 'plpgsql') AS plpgsql,
           p.prolang = (SELECT oid FROM pg_catalog.pg_language WHERE lanname = 'sql') AS sql_language,
           p.provolatile AS volatility,
           pg_catalog.pg_get_function_result(p.oid) AS result,
           p.proconfig AS config,
           p.prosrc AS body,
           EXISTS (
               SELECT 1 FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS a
               WHERE a.grantee = 0
           ) AS public_execute
    FROM pg_catalog.pg_proc AS p
    WHERE p.pronamespace = 'public'::pg_catalog.regnamespace AND p.proname = ANY(CAST(:names AS pg_catalog.text[]))
""")


def _recovery_checks(connection: Connection, recovery: ModuleType, found: list[Problem]) -> None:
    """The recovery roles, their privileges and the pinned recovery functions of revision 0014 (catalog reads only)."""
    roles = set(connection.execute(text("SELECT rolname FROM pg_catalog.pg_roles")).scalars())
    names = (recovery.OWNER, recovery.APPROVER, recovery.EXECUTOR)
    missing = [role for role in names if role not in roles]
    found.extend(Problem(ProblemCode.ROLE_MISSING, role) for role in missing)
    if missing:
        return
    drifted = {problem.split(":", 1)[0] for problem in role_definition_problems(connection)}
    found.extend(Problem(ProblemCode.ROLE_DEFINITION, role) for role in names if role in drifted)
    if recovery.recovery_problems(connection):
        found.append(Problem(ProblemCode.RECOVERY_PRIVILEGES))
    by_name: dict[str, list[RowMapping]] = {}
    for row in connection.execute(_RECOVERY_FUNCTION_QUERY, {"names": [*RECOVERY_FUNCTION_FINGERPRINTS, recovery.BOUNDS]}).mappings():
        by_name.setdefault(row["name"], []).append(row)
    expected_identity = {"settlement_approve": recovery.APPROVE_ARGS, "settlement_apply": recovery.APPLY_ARGS, recovery.BOUNDS: ""}
    for name, fingerprint in RECOVERY_FUNCTION_FINGERPRINTS.items():
        candidates = by_name.get(name, [])
        row = candidates[0] if len(candidates) == 1 else None  # an overload of the same name is drift, never ignored
        if (
            row is None
            or row["identity"] != expected_identity[name]
            or row["owner"] != recovery.OWNER
            or not row["security_definer"]
            or not row["plpgsql"]
            or row["config"] != _FUNCTION_CONFIG
            or row["public_execute"]
            or hashlib.sha256(row["body"].encode("utf-8")).hexdigest() != fingerprint
        ):
            found.append(Problem(ProblemCode.RECOVERY_FUNCTION, name))
    candidates = by_name.get(recovery.BOUNDS, [])
    bounds = candidates[0] if len(candidates) == 1 else None
    if (
        bounds is None
        or bounds["identity"] != expected_identity[recovery.BOUNDS]
        or bounds["owner"] != recovery.OWNER
        or bounds["security_definer"]
        or bounds["public_execute"]
        # Only the body is the operator's. A SQL function that is not volatile cannot write as the recovery owner.
        or not bounds["sql_language"]
        or bounds["volatility"] != "s"
        or bounds["config"] != _FUNCTION_CONFIG
        or bounds["result"] != _BOUNDS_RESULT
    ):
        found.append(Problem(ProblemCode.RECOVERY_FUNCTION, recovery.BOUNDS))


# (table, constraint) -> ``pg_get_constraintdef`` text at 0016, without a ``public.`` qualifier on the referenced table.
DISPUTE_CONSTRAINTS = {
    ("disputes", "ck_disputes_status"): (
        "CHECK (((status)::text = ANY ((ARRAY['OPEN'::character varying, 'RESOLVED'::character varying])::text[])))"
    ),
    ("disputes", "ck_disputes_decision"): (
        "CHECK (((decision IS NULL) OR ((decision)::text = ANY ((ARRAY['UPHELD'::character varying, 'REJECTED'::character varying])::text[]))))"
    ),
    ("disputes", "ck_disputes_state"): (
        "CHECK (COALESCE(((((status)::text = 'OPEN'::text) AND (decision IS NULL) AND (resolved_at IS NULL)) OR (((status)::text = 'RESOLVED'::text) AND (decision IS NOT NULL) AND (resolved_at IS NOT NULL))), false))"
    ),
    ("disputes", "uq_disputes_job_id"): (
        'UNIQUE (job_id)'
    ),
    ("disputes", "uq_disputes_job_id_id"): (
        'UNIQUE (job_id, id)'
    ),
    ("disputes", "fk_disputes_job_id"): (
        'FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE'
    ),
    ("disputes", "fk_disputes_signed_result"): (
        'FOREIGN KEY (job_id, signed_result_id) REFERENCES signed_results(job_id, result_id) ON DELETE CASCADE'
    ),
    ("disputes", "fk_disputes_job_client"): (
        'FOREIGN KEY (job_id, client_id) REFERENCES jobs(id, client_id) ON DELETE CASCADE'
    ),
    ("retention_exceptions", "ck_retention_exceptions_status"): (
        "CHECK (((status)::text = ANY ((ARRAY['OPEN'::character varying, 'CLOSED'::character varying])::text[])))"
    ),
    ("retention_exceptions", "ck_retention_exceptions_reason_code"): (
        "CHECK (((reason_code)::text = 'UNRESOLVED_DISPUTE'::text))"
    ),
    ("retention_exceptions", "ck_retention_exceptions_clocks"): (
        "CHECK (((warning_due_at = (detected_at + '01:00:00'::interval)) AND (critical_due_at = (detected_at + '24:00:00'::interval))))"
    ),
    ("retention_exceptions", "ck_retention_exceptions_closed"): (
        "CHECK ((((status)::text = 'OPEN'::text) OR (closed_at IS NOT NULL)))"
    ),
    ("retention_exceptions", "uq_retention_exceptions_dispute_id"): (
        'UNIQUE (dispute_id)'
    ),
    ("retention_exceptions", "fk_retention_exceptions_job_id"): (
        'FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE'
    ),
    ("retention_exceptions", "fk_retention_exceptions_dispute"): (
        'FOREIGN KEY (job_id, dispute_id) REFERENCES disputes(job_id, id) ON DELETE CASCADE'
    ),
    ("job_reputation_contributions", "ck_job_reputation_contributions_correction"): (
        'CHECK ((((correction_version = 0) AND (corrected_by_dispute_id IS NULL) AND ((effective_category)::text = (initial_category)::text)) OR ((correction_version = 1) AND (corrected_by_dispute_id IS NOT NULL))))'
    ),
    ("job_reputation_contributions", "ck_job_reputation_contributions_correction_version"): (
        'CHECK ((correction_version = ANY (ARRAY[0, 1])))'
    ),
    ("job_reputation_contributions", "fk_job_reputation_contributions_dispute"): (
        'FOREIGN KEY (job_id, corrected_by_dispute_id) REFERENCES disputes(job_id, id)'
    ),
}

_DISPUTE_CONSTRAINT_QUERY = text("""
    SELECT c.relname AS table_name,
           k.conname AS name,
           pg_catalog.pg_get_constraintdef(k.oid) AS definition,
           k.convalidated AND NOT k.condeferrable AS enforced,
           k.confrelid = 0 OR EXISTS (
               SELECT 1 FROM pg_catalog.pg_class AS r
               WHERE r.oid = k.confrelid AND r.relnamespace = 'public'::pg_catalog.regnamespace
           ) AS public_reference
    FROM pg_catalog.pg_constraint AS k
    JOIN pg_catalog.pg_class AS c ON c.oid = k.conrelid
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND k.conname = ANY(CAST(:names AS pg_catalog.text[]))
""")


def dispute_problems(connection: Connection, *, authority: bool = False) -> list[Problem]:
    """The security boundary of 0016, for the probe and for that revision's readback (catalog reads only).

    ``authority`` is True from the approved descendant 0026, which adds one deferred guard on ``disputes``."""
    found: list[Problem] = []
    _guard_checks(connection, found, DISPUTE_GUARDS + AUTHORITY_DISPUTE_GUARDS if authority else DISPUTE_GUARDS)
    rows = {
        (row["table_name"], row["name"]): row
        for row in connection.execute(
            _DISPUTE_CONSTRAINT_QUERY, {"names": [name for _, name in DISPUTE_CONSTRAINTS]}
        ).mappings()
    }
    for (table, name), definition in DISPUTE_CONSTRAINTS.items():
        row = rows.get((table, name))
        if row is None:
            found.append(Problem(ProblemCode.DISPUTE_CONSTRAINT_MISSING, name))
        elif (
            row["definition"].replace("REFERENCES public.", "REFERENCES ") != definition
            or not row["enforced"]
            or not row["public_reference"]
        ):
            found.append(Problem(ProblemCode.DISPUTE_CONSTRAINT_SHAPE, name))
    if authority:
        trigger = "trg_disputes_check_resolution"
        predicate = connection.execute(_RESOLUTION_PREDICATE_QUERY, {"name": trigger}).scalar_one_or_none()
        # A missing trigger is already reported by the guard pass; a present one must carry exactly the pinned WHEN.
        if predicate is not None and _bare(predicate) != RESOLUTION_GUARD_PREDICATE:
            found.append(Problem(ProblemCode.GUARD_SHAPE, trigger))
    return found


def _bare(predicate: str) -> str:
    """A WHEN predicate without type casts, grouping and case, so the pin does not depend on the column's text type."""
    without_casts = re.sub(r"::(?:text|character varying)", "", predicate.lower())
    return " ".join(without_casts.replace("(", " ").replace(")", " ").split())


# The WHEN clause of ``trg_disputes_check_resolution``: only the OPEN to RESOLVED transition is judged at COMMIT.
RESOLUTION_GUARD_PREDICATE = "old.status = 'open' and new.status = 'resolved'"
_RESOLUTION_PREDICATE_QUERY = text("""
    SELECT pg_catalog.substring(pg_catalog.pg_get_triggerdef(t.oid), ' WHEN (.*) EXECUTE (FUNCTION|PROCEDURE) ')
    FROM pg_catalog.pg_trigger AS t
    WHERE t.tgrelid = pg_catalog.to_regclass('public.disputes') AND t.tgname = :name AND NOT t.tgisinternal
""")


def admin_view_problems(connection: Connection) -> list[Problem]:
    """The count-only view of 0017: pinned text over ``public.result_inbox``, same owner, no options (catalog reads).

    It must run with its owner's rights, so any option (``security_invoker`` included) is drift.
    """
    row = connection.execute(
        text(
            "SELECT c.relkind = 'v' AND c.reloptions IS NULL AND c.relowner = t.relowner AS shape, "
            "pg_catalog.pg_get_viewdef(c.oid) AS definition, "
            "EXISTS (SELECT 1 FROM pg_catalog.pg_rewrite AS w JOIN pg_catalog.pg_depend AS d "
            "ON d.classid = 'pg_catalog.pg_rewrite'::pg_catalog.regclass AND d.objid = w.oid "
            "WHERE w.ev_class = c.oid AND d.refobjid = t.oid) AS reads_inbox "
            "FROM pg_catalog.pg_class AS c, pg_catalog.pg_class AS t "
            "WHERE c.oid = pg_catalog.to_regclass(:view) AND t.oid = pg_catalog.to_regclass('public.result_inbox')"
        ),
        {"view": f"public.{ADMIN_VIEW}"},
    ).mappings().one_or_none()
    if (
        row is None
        or not row["shape"]
        or not row["reads_inbox"]
        or " ".join(row["definition"].replace("public.", "").split()) != ADMIN_VIEW_DEFINITION
    ):
        return [Problem(ProblemCode.ADMIN_VIEW_SHAPE, ADMIN_VIEW)]
    return []


def _guard_checks(
    connection: Connection,
    found: list[Problem],
    guards: Sequence[tuple[str, str, str, str]] = GUARDS,
    pins: Mapping[str, str] | None = None,
) -> None:
    tables = sorted({table for table, _, _, _ in guards})
    rows = {
        (row["table_name"], row["trigger_name"]): row
        for row in connection.execute(_TRIGGER_QUERY, {"tables": tables}).mappings()
    }
    for table, trigger, function, event_name in guards:
        row = rows.pop((table, trigger), None)
        if row is None:
            found.append(Problem(ProblemCode.GUARD_MISSING, trigger))
        else:
            found.extend(Problem(code, trigger) for code in _guard_problems(row, function, event_name, pins))
    # Another trigger on a guarded table could rewrite a row after its guard accepted it.
    found.extend(Problem(ProblemCode.UNEXPECTED_TRIGGER, table) for table in sorted({key[0] for key in rows}))


def faucet_deferred_trigger_problems(connection: Connection) -> list[Problem]:
    """Pin only FaucetStore's deferred action trigger; other chain_actions triggers have separate owners."""
    _, trigger, function, event_name = FAUCET_GUARDS[1]
    row = connection.execute(_FAUCET_DEFERRED_QUERY).mappings().one_or_none()
    if row is None:
        return [Problem(ProblemCode.GUARD_MISSING, trigger)]
    found = [Problem(code, trigger) for code in _guard_problems(row, function, event_name, FAUCET_FINGERPRINTS)]
    predicate = connection.execute(_FAUCET_DEFERRED_PREDICATE_QUERY).scalar_one_or_none()
    if predicate is not None and _bare(predicate) != FAUCET_RESERVED_PREDICATE:
        found.append(Problem(ProblemCode.GUARD_SHAPE, trigger))
    return found


def _guard_problems(
    row: RowMapping, function: str, event_name: str, pins: Mapping[str, str] | None = None
) -> list[ProblemCode]:
    codes: list[ProblemCode] = []
    if not row["enabled"]:
        codes.append(ProblemCode.GUARD_DISABLED)
    deferred = event_name in _DEFERRED_TYPES
    kind = _DEFERRED_TYPES[event_name] if deferred else _TRIGGER_TYPES[event_name]
    shaped = row["conditional"] if row["trigger_name"] in CONDITIONAL_GUARDS else row["plain"]
    if row["kind"] != kind or not shaped or not row["deferred" if deferred else "immediate"]:
        codes.append(ProblemCode.GUARD_SHAPE)
    if (row["function_schema"], row["function_name"]) != ("public", function) or not row["trigger_signature"]:
        return [*codes, ProblemCode.GUARD_FUNCTION]
    if any(row[name] != expected for name, expected in _FUNCTION_ATTRIBUTES.items()):
        codes.append(ProblemCode.GUARD_FUNCTION_ATTRIBUTES)
    if row["config"] != _FUNCTION_CONFIG:
        codes.append(ProblemCode.GUARD_FUNCTION_CONFIG)
    if row["public_execute"]:
        codes.append(ProblemCode.GUARD_FUNCTION_PUBLIC)
    if function in AUTHORITY_FINGERPRINTS and not row["owned_by_table_owner"]:
        codes.append(ProblemCode.GUARD_FUNCTION)  # the 0026 guards are owned by the table owner, as the migration creates them
    pinned = (
        (pins or {}).get(function)
        or GUARD_FINGERPRINTS.get(function)
        or DISPUTE_GUARD_FINGERPRINTS.get(function)
        or AUTHORITY_FINGERPRINTS.get(function)
        or LISTING_VERSION_FINGERPRINTS.get(function)
        or PROVIDER_FINGERPRINTS.get(function)
        or FAUCET_FINGERPRINTS.get(function)
        or EVIDENCE_FINGERPRINTS.get(function)
        or ADMISSION_FINGERPRINTS[function]
    )
    if hashlib.sha256(row["body"].encode("utf-8")).hexdigest() != pinned:
        codes.append(ProblemCode.GUARD_FUNCTION_BODY)
    return codes


# Revision 0024: the funded price and the two version columns of ``gpu_listings`` (#277 section 2.1).
LISTING_COLUMNS = {
    "price_per_gpu_second_base_units": ("numeric", False, None),
    "listing_version": ("bigint", True, "1"),
    "price_version": ("bigint", True, "1"),
}
_UINT256 = 2**256 - 1
def squash(text_: str) -> str:
    """Whitespace runs collapsed, nothing else: casts, quotes and grouping are part of the pinned PostgreSQL 16 deparse."""
    return " ".join(text_.split())


# ``pg_get_constraintdef`` of the two CHECKs of 0024 as PostgreSQL 16 prints them. A same-name CHECK with another body
# (a dropped cast, other grouping, a different bound) is drift.
LISTING_CHECK_DEFINITIONS = {
    "ck_gpu_listings_price_base_units": (
        "CHECK (((price_per_gpu_second_base_units IS NULL) OR ((price_per_gpu_second_base_units > (0)::numeric)"
        f" AND (price_per_gpu_second_base_units <= '{_UINT256}'::numeric) AND (scale(price_per_gpu_second_base_units) = 0))))"
    ),
    "ck_gpu_listings_versions": "CHECK (((listing_version > 0) AND (price_version > 0)))",
}
LISTING_CHECKS = tuple(LISTING_CHECK_DEFINITIONS)
# The WHEN clause of ``trg_escrow_intents_guard_listing`` (read from ``pg_get_triggerdef``), flattened.
QUOTE_GUARD_PREDICATE = "(((old.quote_committed_at IS NULL) AND (new.quote_committed_at IS NOT NULL)))"

_LISTING_COLUMN_QUERY = text("""
    SELECT a.attname AS name,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
           a.attnotnull AS not_null,
           pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
           a.attgenerated = '' AND a.attidentity = '' AS plain
    FROM pg_catalog.pg_attribute AS a
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attrelid = pg_catalog.to_regclass('public.gpu_listings') AND a.attnum > 0 AND NOT a.attisdropped
      AND a.attname = ANY(CAST(:names AS pg_catalog.text[]))
""")
_LISTING_CHECK_QUERY = text("""
    SELECT c.conname AS name, c.convalidated AS validated, pg_catalog.pg_get_constraintdef(c.oid) AS definition
    FROM pg_catalog.pg_constraint AS c
    WHERE c.conrelid = pg_catalog.to_regclass('public.gpu_listings') AND c.contype = 'c'
      AND c.conname = ANY(CAST(:names AS pg_catalog.text[]))
""")
_QUOTE_PREDICATE_QUERY = text("""
    SELECT pg_catalog.substring(pg_catalog.pg_get_triggerdef(t.oid), ' WHEN (.*) EXECUTE (FUNCTION|PROCEDURE) ')
    FROM pg_catalog.pg_trigger AS t
    WHERE t.tgrelid = pg_catalog.to_regclass('public.escrow_intents') AND t.tgname = :name AND NOT t.tgisinternal
""")


def listing_version_shape_problems(connection: Connection) -> list[Problem]:
    """The columns, CHECKs and quote-guard predicate of 0024 only. A later revision judges every trigger of its tables
    itself (``listing_version_problems`` judges ``escrow_intents`` with the guards of 0024 alone, so it reads the triggers
    that 0026 adds to that table as drift)."""
    found: list[Problem] = []
    _listing_version_shape(connection, found)
    return found


def listing_version_problems(connection: Connection) -> list[Problem]:
    """Everything 0024 adds, for that revision's readback (catalog reads only).

    The CHECK definitions and the WHEN predicate of the quote guard are compared with the pinned PostgreSQL 16 text, at
    the migration readback and at startup readiness alike.
    """
    found: list[Problem] = []
    # Every trigger on gpu_listings is judged together, so a bystander is drift and the new guard is not.
    listing_guards = tuple(guard for guard in GUARDS if guard[0] == "gpu_listings") + LISTING_VERSION_GUARDS
    _guard_checks(connection, found, listing_guards + QUOTE_GUARDS)
    _listing_version_shape(connection, found)
    return found


def _listing_version_shape(connection: Connection, found: list[Problem]) -> None:
    """Columns and CHECK names of 0024. Its guards are judged by the one guard pass. Targeted, not a schema audit."""
    columns = {
        row["name"]: row
        for row in connection.execute(_LISTING_COLUMN_QUERY, {"names": list(LISTING_COLUMNS)}).mappings()
    }
    for name, (kind, not_null, default) in LISTING_COLUMNS.items():
        row = columns.get(name)
        if row is None:
            found.append(Problem(ProblemCode.LISTING_COLUMN_MISSING, name))
        elif (row["type"], row["not_null"], row["default_expression"]) != (kind, not_null, default) or not row["plain"]:
            found.append(Problem(ProblemCode.LISTING_COLUMN_SHAPE, name))
    checks = {
        row["name"]: row for row in connection.execute(_LISTING_CHECK_QUERY, {"names": list(LISTING_CHECKS)}).mappings()
    }
    for name in LISTING_CHECKS:
        row = checks.get(name)
        if row is None:
            found.append(Problem(ProblemCode.LISTING_CHECK_MISSING, name))
        elif not row["validated"] or (squash(row["definition"]) != LISTING_CHECK_DEFINITIONS[name]):
            found.append(Problem(ProblemCode.LISTING_CHECK_SHAPE, name))
    trigger = "trg_escrow_intents_guard_listing"
    predicate = connection.execute(_QUOTE_PREDICATE_QUERY, {"name": trigger}).scalar_one_or_none()
    # A missing trigger is already reported by the guard pass; a present one must carry exactly the pinned WHEN.
    if predicate is not None and squash(predicate) != QUOTE_GUARD_PREDICATE:
        found.append(Problem(ProblemCode.GUARD_SHAPE, trigger))


# Revision 0026: the admission capability (``admission_capability.py``): two definer functions of a dedicated owner,
# three guards and the privileges derived for that owner. ``TV2_B_ADMIT_G3_CANDIDATE.md`` section 2.
ADMISSION_REVISION = "0026_b_admit_admission"
ADMISSION_GUARDS = (
    ("escrow_intents", "trg_escrow_intents_guard_decision", "fn_escrow_intents_guard_decision", "UPDATE"),
    (
        "escrow_intents",
        "trg_escrow_intents_admitted_consistency",
        "fn_escrow_intents_admitted_consistency",
        "DEFERRED_UPDATE",
    ),
    ("jobs", "trg_jobs_funded_consistency", "fn_jobs_funded_consistency", "DEFERRED_INSERT"),
)
ADMISSION_FINGERPRINTS = {
    "fn_escrow_intents_guard_decision": "01655cc66ebb24f575b6e3d6399df9402fc4f056c55f3d491428b3167e8f9ec1",
    "fn_escrow_intents_admitted_consistency": "24a806b6689004b797e7ae965c7dd77fa66d3e0da265c18ed2ceefb4334ec934",
    "fn_jobs_funded_consistency": "b01b0af84eb6bdaaa098cc1e488179eed9cf3b02e1f4be3b35246a22b8af10c9",
}
# The two decision functions: (body SHA-256, who may execute besides the owner). The inert markers are the
# deployment's, so only their callers are pinned.
ADMISSION_FUNCTIONS = {
    "fn_admit_intent": ("855b690ea73c195c1b1c7c83190f97b053f7e6956af70ba49bddd03b1612a8c3", RoleNames().api_group),
    "fn_abort_intent": ("2dfd3ea7374cc6f6d6de9cf2e7865ec21590fabd3a2f05d4eec9343ca0cd7403", RoleNames().manager_group),
}
ADMISSION_MARKERS = {
    "fn_job_escrow_pin": frozenset(),
    "fn_registry_pin": frozenset(),
    "fn_registry_freshness_bound": frozenset(),
    "fn_funded_cutover_seq": frozenset({RoleNames().api_group}),
    "fn_intent_abort_authorized": frozenset(),
}
ADMISSION_DECISION_COLUMNS = ("state", "decided_at", "job_id")

_ADMISSION_FUNCTION_QUERY = text("""
    SELECT p.proname AS name,
           p.prosecdef AS definer,
           pg_catalog.pg_get_userbyid(p.proowner)::text AS owner,
           p.proconfig AS config,
           p.prosrc AS body,
           p.prolang = (SELECT oid FROM pg_catalog.pg_language WHERE lanname = 'plpgsql') AS plpgsql,
           ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee)::text END
                 FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS a
                 WHERE a.privilege_type = 'EXECUTE' ORDER BY 1) AS executors
    FROM pg_catalog.pg_proc AS p
    WHERE p.pronamespace = 'public'::pg_catalog.regnamespace AND p.proname = ANY(CAST(:names AS text[]))
""")
_ADMISSION_COLUMN_ACL_QUERY = text("""
    SELECT c.relname AS table_name, a.attname AS column_name, x.privilege_type AS privilege
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    CROSS JOIN LATERAL pg_catalog.aclexplode(a.attacl) AS x
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND x.grantee = (
        SELECT oid FROM pg_catalog.pg_roles WHERE rolname = :owner)
""")
_ADMISSION_TABLE_ACL_QUERY = text("""
    SELECT count(*) FROM pg_catalog.pg_class AS c CROSS JOIN LATERAL pg_catalog.aclexplode(c.relacl) AS x
    WHERE x.grantee = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname = :owner)
""")
_ADMISSION_OWNED_QUERY = text("""
    SELECT (SELECT count(*) FROM pg_catalog.pg_class AS c
             WHERE c.relowner = r.oid)
         + (SELECT count(*) FROM pg_catalog.pg_proc AS p
             WHERE p.proowner = r.oid AND NOT (p.proname = ANY(CAST(:functions AS text[]))))
         + (SELECT count(*) FROM pg_catalog.pg_type AS t WHERE t.typowner = r.oid AND t.typtype <> 'c')
         + (SELECT count(*) FROM pg_catalog.pg_namespace AS n WHERE n.nspowner = r.oid)
    FROM pg_catalog.pg_roles AS r WHERE r.rolname = :owner
""")
_ADMISSION_POLICY_QUERY = text("""
    SELECT pol.polname AS name, pol.polcmd AS command, pol.polpermissive AS permissive,
           (SELECT array_agg(CASE WHEN o = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(o)::text END ORDER BY 1)
            FROM unnest(pol.polroles) AS o) AS roles,
           pg_catalog.pg_get_expr(pol.polqual, pol.polrelid) AS using_expression,
           pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid) AS check_expression
    FROM pg_catalog.pg_policy AS pol
    WHERE pol.polrelid = 'public.chain_actions'::pg_catalog.regclass
      AND (pol.polname = :name OR :owner = ANY(
           ARRAY(SELECT pg_catalog.pg_get_userbyid(o)::text FROM unnest(pol.polroles) AS o)))
""")
_ADMISSION_RUNTIME_QUERY = text("""
    SELECT r.rolname AS role_name, c.column_name AS column_name,
           pg_catalog.has_column_privilege(r.oid, 'public.escrow_intents'::pg_catalog.regclass, c.column_name, 'UPDATE')
               AS can_update
    FROM pg_catalog.pg_roles AS r CROSS JOIN unnest(CAST(:columns AS text[])) AS c(column_name)
    WHERE r.rolname = ANY(CAST(:roles AS text[]))
""")


def admission_problems(connection: Connection) -> list[Problem]:
    """Everything 0025 adds, for that revision's readback and for startup readiness (catalog reads only)."""
    found: list[Problem] = []
    _guard_checks(
        connection,
        found,
        tuple(guard for guard in GUARDS if guard[0] == "jobs")
        + ADMISSION_GUARDS
        + QUOTE_GUARDS,
    )
    _admission_shape(connection, found)
    return found


def _admission_shape(connection: Connection, found: list[Problem]) -> None:
    names = RoleNames()
    owner = admission_capability.OWNER
    runtime = [names.api_group, names.manager_group, names.api_login, names.manager_login]
    # the owner: NOLOGIN, restricted, no membership, no member, owns nothing but the two functions
    owner_row = connection.execute(
        text("SELECT rolcanlogin FROM pg_catalog.pg_roles WHERE rolname = :owner"), {"owner": owner}
    ).one_or_none()
    if owner_row is None or owner_row.rolcanlogin or any(
        owner in problem for problem in role_definition_problems(connection)
    ):
        found.append(Problem(ProblemCode.ADMISSION_OWNER, owner))
    else:
        owned = connection.execute(
            _ADMISSION_OWNED_QUERY, {"owner": owner, "functions": list(ADMISSION_FUNCTIONS)}
        ).scalar_one()
        if owned:
            found.append(Problem(ProblemCode.ADMISSION_OWNER, owner))
    # the two functions and the three inert markers
    rows = {
        row["name"]: row
        for row in connection.execute(
            _ADMISSION_FUNCTION_QUERY, {"names": [*ADMISSION_FUNCTIONS, *ADMISSION_MARKERS]}
        ).mappings()
    }
    for name, (fingerprint, caller) in ADMISSION_FUNCTIONS.items():
        row = rows.get(name)
        if row is None:
            found.append(Problem(ProblemCode.ADMISSION_FUNCTION, name))
            continue
        if (
            not row["definer"]
            or not row["plpgsql"]
            or row["owner"] != owner
            or row["config"] != ["search_path=pg_catalog, pg_temp"]
            or hashlib.sha256(row["body"].encode("utf-8")).hexdigest() != fingerprint
        ):
            found.append(Problem(ProblemCode.ADMISSION_FUNCTION, name))
        if sorted(row["executors"]) != sorted({owner, caller}):
            found.append(Problem(ProblemCode.ADMISSION_EXECUTE, name))
    for name, callers in ADMISSION_MARKERS.items():
        row = rows.get(name)
        if row is None or row["definer"] or row["owner"] == owner:
            found.append(Problem(ProblemCode.ADMISSION_FUNCTION, name))
        elif set(row["executors"]) - {row["owner"]} != {owner, *callers}:
            found.append(Problem(ProblemCode.ADMISSION_EXECUTE, name))
    # the owner's privileges equal the derived matrix, column by column; nothing table-wide
    expected = {
        (privilege, table, column)
        for privilege, table, columns in admission_capability.OWNER_GRANTS
        for column in columns
    }
    actual = {
        (row["privilege"], row["table_name"], row["column_name"])
        for row in connection.execute(_ADMISSION_COLUMN_ACL_QUERY, {"owner": owner}).mappings()
    }
    if actual != expected or connection.execute(_ADMISSION_TABLE_ACL_QUERY, {"owner": owner}).scalar_one():
        found.append(Problem(ProblemCode.ADMISSION_PRIVILEGES, owner))
    # no runtime role holds a direct decision UPDATE
    for row in connection.execute(
        _ADMISSION_RUNTIME_QUERY, {"roles": runtime, "columns": list(ADMISSION_DECISION_COLUMNS)}
    ).mappings():
        if row["can_update"]:
            found.append(Problem(ProblemCode.ADMISSION_PRIVILEGES, row["role_name"]))
    # the one policy delta
    policies = list(
        connection.execute(_ADMISSION_POLICY_QUERY, {"name": admission_capability.OWNER_POLICY, "owner": owner}).mappings()
    )
    expression = squash(policies[0]["using_expression"] or "") if len(policies) == 1 else ""
    if (
        len(policies) != 1
        or policies[0]["name"] != admission_capability.OWNER_POLICY
        or policies[0]["command"] != "r"
        or not policies[0]["permissive"]
        or policies[0]["roles"] != [owner]
        or policies[0]["check_expression"] is not None
        or not re.fullmatch(r"\(*\(?kind\)?(::[a-z ]+)? = 'BIND'(::[a-z ]+)?\)*", expression)
    ):
        found.append(Problem(ProblemCode.ADMISSION_POLICY, admission_capability.OWNER_POLICY))


# Revision 0027: the SETTLE backstop (``TV2_B_SETTLE_*``, #290). The pins are read from the catalog: the backstop body by
# SHA-256, the trigger by timing, event, enabled state and WHEN predicate, the policy by command, roles and check, the index
# by columns and predicate. The two owner-owned inputs (freshness bound, BIND digest) pin their shape, never their body: the
# body is the owner's approved value and ships returning NULL, which keeps the production enqueue closed.
SETTLEMENT_REVISION = "0027_settlement_obligation"
SETTLEMENT_FUNCTION_NAME = "fn_chain_actions_settle_backstop"
SETTLEMENT_TRIGGER_NAME = "trg_chain_actions_settle_backstop"
SETTLEMENT_POLICY_NAME = "pl_chain_actions_manager_settle_insert"
SETTLEMENT_INDEX_NAME = "ix_escrow_intents_settle_discovery"
SETTLEMENT_BACKSTOP_FINGERPRINT = "385c00f3f804eb73afcc2ba852bc5d5ab7cb77a3b98089bd10d00aaebd82a76b"
SETTLEMENT_INPUTS = {"fn_settle_checkpoint_max_age_seconds": 0, "fn_settle_bind_digest": 4}  # name: argument count

_SETTLEMENT_TRIGGER_QUERY = text("""
    SELECT t.tgenabled = 'O' AS enabled, t.tgtype AS type, NOT t.tgisinternal AS user_defined,
           p.proname AS function_name, pg_catalog.substring(pg_catalog.pg_get_triggerdef(t.oid), ' WHEN (.*) EXECUTE (FUNCTION|PROCEDURE) ') AS predicate
    FROM pg_catalog.pg_trigger AS t JOIN pg_catalog.pg_proc AS p ON p.oid = t.tgfoid
    WHERE t.tgrelid = 'public.chain_actions'::pg_catalog.regclass AND t.tgname = :name
""")
_SETTLEMENT_POLICY_QUERY = text("""
    SELECT pol.polcmd AS command, pol.polpermissive AS permissive,
           (SELECT array_agg(CASE WHEN o = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(o)::text END ORDER BY 1)
            FROM unnest(pol.polroles) AS o) AS roles,
           pg_catalog.pg_get_expr(pol.polqual, pol.polrelid) AS using_expression,
           pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid) AS check_expression
    FROM pg_catalog.pg_policy AS pol
    WHERE pol.polrelid = 'public.chain_actions'::pg_catalog.regclass AND pol.polname = :name
""")
_SETTLEMENT_INDEX_QUERY = text("""
    SELECT i.indisvalid AS valid, i.indisready AS ready, i.indisunique AS is_unique, i.indnatts AS width,
           pg_catalog.pg_get_indexdef(i.indexrelid, 1, true) AS first_column,
           pg_catalog.pg_get_indexdef(i.indexrelid, 2, true) AS second_column,
           pg_catalog.pg_get_expr(i.indpred, i.indrelid) AS predicate,
           (SELECT amname FROM pg_catalog.pg_am WHERE oid = c.relam) AS method
    FROM pg_catalog.pg_class AS c JOIN pg_catalog.pg_index AS i ON i.indexrelid = c.oid
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND c.relname = :name
      AND i.indrelid = 'public.escrow_intents'::pg_catalog.regclass
""")
_SETTLEMENT_FUNCTION_QUERY = text("""
    SELECT p.proname AS name, p.pronargs AS arguments, p.prosecdef AS definer, p.proconfig AS config,
           p.prosrc AS body, p.provolatile AS volatility, p.proisstrict AS strict,
           (SELECT lanname FROM pg_catalog.pg_language WHERE oid = p.prolang) AS language,
           pg_catalog.pg_get_userbyid(p.proowner)::text AS owner,
           ARRAY(SELECT CASE WHEN a.grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(a.grantee)::text END
                 FROM pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) AS a
                 WHERE a.privilege_type = 'EXECUTE' ORDER BY 1) AS executors
    FROM pg_catalog.pg_proc AS p
    WHERE p.pronamespace = 'public'::pg_catalog.regnamespace AND p.proname = ANY(CAST(:names AS text[]))
""")


def settlement_problems(connection: Connection) -> list[Problem]:
    """Everything 0027 adds, read back from the catalog (catalog reads only)."""
    found: list[Problem] = []
    manager = RoleNames().manager_group
    rows = {
        row["name"]: row
        for row in connection.execute(
            _SETTLEMENT_FUNCTION_QUERY, {"names": [SETTLEMENT_FUNCTION_NAME, *SETTLEMENT_INPUTS]}
        ).mappings()
    }
    backstop = rows.get(SETTLEMENT_FUNCTION_NAME)
    if (
        backstop is None
        or backstop["definer"]
        or backstop["language"] != "plpgsql"
        or backstop["volatility"] != "v"
        or backstop["strict"]
        or backstop["config"] != _FUNCTION_CONFIG
        or hashlib.sha256(backstop["body"].encode("utf-8")).hexdigest() != SETTLEMENT_BACKSTOP_FINGERPRINT
    ):
        found.append(Problem(ProblemCode.SETTLEMENT_FUNCTION, SETTLEMENT_FUNCTION_NAME))
    elif backstop["executors"] != [backstop["owner"]]:
        found.append(Problem(ProblemCode.SETTLEMENT_EXECUTE, SETTLEMENT_FUNCTION_NAME))
    for name, arguments in SETTLEMENT_INPUTS.items():
        row = rows.get(name)
        if (
            row is None
            or row["definer"]
            or row["language"] != "sql"
            or row["strict"]
            or row["arguments"] != arguments
            or row["config"] != _FUNCTION_CONFIG
        ):
            found.append(Problem(ProblemCode.SETTLEMENT_FUNCTION, name))
        elif sorted(row["executors"]) != sorted({row["owner"], manager}):
            found.append(Problem(ProblemCode.SETTLEMENT_EXECUTE, name))
    trigger = connection.execute(_SETTLEMENT_TRIGGER_QUERY, {"name": SETTLEMENT_TRIGGER_NAME}).mappings().one_or_none()
    predicate = squash(trigger["predicate"] or "") if trigger is not None else ""
    if (
        trigger is None
        or not trigger["enabled"]
        or not trigger["user_defined"]
        or trigger["type"] != 7  # ROW | BEFORE | INSERT
        or trigger["function_name"] != SETTLEMENT_FUNCTION_NAME
        or not re.fullmatch(r"\(*\(?new\.kind\)?(::[a-z ]+)? = 'SETTLE'(::[a-z ]+)?\)*", predicate)
    ):
        found.append(Problem(ProblemCode.SETTLEMENT_TRIGGER, SETTLEMENT_TRIGGER_NAME))
    policy = connection.execute(_SETTLEMENT_POLICY_QUERY, {"name": SETTLEMENT_POLICY_NAME}).mappings().one_or_none()
    check = squash(policy["check_expression"] or "") if policy is not None else ""
    if (
        policy is None
        or policy["command"] != "a"
        or not policy["permissive"]
        or policy["roles"] != [manager]
        or policy["using_expression"] is not None
        or not re.fullmatch(r"\(*\(?kind\)?(::[a-z ]+)? = 'SETTLE'(::[a-z ]+)?\)*", check)
    ):
        found.append(Problem(ProblemCode.SETTLEMENT_POLICY, SETTLEMENT_POLICY_NAME))
    index = connection.execute(_SETTLEMENT_INDEX_QUERY, {"name": SETTLEMENT_INDEX_NAME}).mappings().one_or_none()
    pred = squash(index["predicate"] or "") if index is not None else ""
    if (
        index is None
        or not index["valid"]
        or not index["ready"]
        or index["is_unique"]
        or index["width"] != 2
        or index["method"] != "btree"
        or (index["first_column"], index["second_column"]) != ("decided_at", "intent_id")
        or not all(literal in pred for literal in ("'ADMITTED'", "'ABORTED_NO_JOB'", "state"))
        or "'PENDING'" in pred
    ):
        found.append(Problem(ProblemCode.SETTLEMENT_INDEX, SETTLEMENT_INDEX_NAME))
    return found


# Revision 0025: the provider store and the stream verification. Columns, constraints and the partial index are read back
# from the catalog and compared with these reviewed definitions. The CHECK bodies are judged by name, validation and the
# columns they reference (their exact deparse is not pinned; see the B04B-P handoff, residual R-PIN).
_PROVIDER_COLUMNS = {
    "provider_registrations": {
        "id": ("uuid", True, None),
        "worker_id": ("uuid", True, None),
        "chain_id": ("bigint", True, None),
        "contract": ("bytea", True, None),
        "deployment_id": ("bytea", True, None),
        "provider_ref": ("bytea", True, None),
        "chain_version": ("bigint", True, "0"),
        "chain_active": ("boolean", True, "false"),
        "wallet": ("bytea", False, None),
        "wallet_binding_id": ("uuid", False, None),
        "wallet_binding_version": ("bigint", False, None),
        "block_number": ("bigint", False, None),
        "tx_hash": ("bytea", False, None),
        "log_index": ("bigint", False, None),
        "version": ("bigint", True, "1"),
        "pending_action_id": ("bytea", False, None),
        "pending_kind": ("character varying(10)", False, None),
        "pending_action_digest": ("bytea", False, None),
        "pending_expected_version": ("bigint", False, None),
        "pending_binding_id": ("uuid", False, None),
        "pending_binding_version": ("bigint", False, None),
        "pending_wallet": ("bytea", False, None),
    },
    "indexer_stream_verifications": {
        "chain_id": ("bigint", True, None),
        "contract": ("bytea", True, None),
        "deployment_id": ("bytea", True, None),
        "verified_block_number": ("bigint", True, None),
        "verified_block_hash": ("bytea", True, None),
        "verified_generation": ("bigint", True, None),
        "verified_at": ("timestamp with time zone", True, "clock_timestamp()"),
    },
}
_STREAM_COLUMNS = ("chain_id", "contract", "deployment_id")
# (table, name) -> (type, columns, referenced table, referenced columns, delete action)
_PROVIDER_CONSTRAINTS = {
    ("provider_registrations", "pk_provider_registrations"): ("p", ("id",), None, (), None),
    ("provider_registrations", "uq_provider_registrations_ref"): (
        "u", (*_STREAM_COLUMNS, "provider_ref"), None, (), None),
    ("provider_registrations", "uq_provider_registrations_worker"): (
        "u", (*_STREAM_COLUMNS, "worker_id"), None, (), None),
    ("provider_registrations", "fk_provider_registrations_worker"): ("f", ("worker_id",), "workers", ("id",), "r"),
    ("provider_registrations", "fk_provider_registrations_binding"): (
        "f", ("wallet_binding_id",), "wallet_bindings", ("id",), "r"),
    ("provider_registrations", "fk_provider_registrations_pending_binding"): (
        "f", ("pending_binding_id",), "wallet_bindings", ("id",), "r"),
    ("provider_registrations", "fk_provider_registrations_event"): (
        "f", (*_STREAM_COLUMNS, "tx_hash", "log_index"), "chain_events",
        (*_STREAM_COLUMNS, "tx_hash", "log_index"), "r"),
    ("provider_registrations", "fk_provider_registrations_action"): (
        "f", (*_STREAM_COLUMNS, "pending_action_id"), "chain_actions",
        ("chain_id", "target_contract", "deployment_id", "action_id"), "r"),
    ("provider_registrations", "ck_provider_registrations_identity"): (
        "c", ("chain_id", "contract", "deployment_id", "provider_ref"), None, (), None),
    ("provider_registrations", "ck_provider_registrations_projection"): (
        "c", ("chain_version", "chain_active", "wallet", "wallet_binding_id", "wallet_binding_version", "block_number",
              "tx_hash", "log_index", "version"), None, (), None),
    ("provider_registrations", "ck_provider_registrations_pending"): (
        "c", ("pending_action_id", "pending_kind", "pending_action_digest", "pending_expected_version",
              "pending_binding_id", "pending_binding_version", "pending_wallet"), None, (), None),
    ("indexer_stream_verifications", "pk_indexer_stream_verifications"): ("p", _STREAM_COLUMNS, None, (), None),
    ("indexer_stream_verifications", "fk_indexer_stream_verifications_checkpoint"): (
        "f", _STREAM_COLUMNS, "indexer_checkpoints", _STREAM_COLUMNS, "r"),
    ("indexer_stream_verifications", "fk_indexer_stream_verifications_block"): (
        "f", (*_STREAM_COLUMNS, "verified_block_number", "verified_block_hash"), "chain_blocks",
        (*_STREAM_COLUMNS, "block_number", "block_hash"), "r"),
    ("indexer_stream_verifications", "ck_indexer_stream_verifications_values"): (
        "c", ("chain_id", "contract", "deployment_id", "verified_block_number", "verified_block_hash",
              "verified_generation"), None, (), None),
}
PROVIDER_PENDING_INDEX = "uq_provider_registrations_pending_action"
PROVIDER_PENDING_INDEX_COLUMNS = (*_STREAM_COLUMNS, "pending_action_id")

_PROVIDER_COLUMN_QUERY = text("""
    SELECT c.relname AS table_name, a.attname AS name,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
           a.attnotnull AS not_null,
           pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
           a.attgenerated = '' AND a.attidentity = '' AS plain
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace
      AND c.relname = ANY(CAST(:tables AS pg_catalog.text[]))
""")
# ``pg_get_constraintdef`` of the four CHECKs of 0025 as PostgreSQL 16 prints them (taken from CI output). A same-name
# CHECK with another body is drift.
PROVIDER_CHECK_DEFINITIONS = {
    "ck_indexer_stream_verifications_values": (
        'CHECK (COALESCE(((chain_id >= 0) AND (octet_length(contract) = 20) AND (contract <> '
        "decode(repeat('00'::text, 20), 'hex'::text)) AND (octet_length(deployment_id) = 32) AND "
        "(deployment_id <> decode(repeat('00'::text, 32), 'hex'::text)) AND (verified_block_number >= 0) "
        'AND (octet_length(verified_block_hash) = 32) AND (verified_generation >= 0)), false))'
    ),
    "ck_provider_registrations_identity": (
        'CHECK (COALESCE(((chain_id >= 0) AND (octet_length(contract) = 20) AND (contract <> '
        "decode(repeat('00'::text, 20), 'hex'::text)) AND (octet_length(deployment_id) = 32) AND "
        "(deployment_id <> decode(repeat('00'::text, 32), 'hex'::text)) AND (octet_length(provider_ref) = "
        "32) AND (provider_ref <> decode(repeat('00'::text, 32), 'hex'::text))), false))"
    ),
    "ck_provider_registrations_pending": (
        'CHECK (COALESCE((((pending_action_id IS NULL) AND (num_nonnulls(pending_kind, '
        'pending_action_digest, pending_expected_version, pending_binding_id, pending_binding_version, '
        'pending_wallet) = 0)) OR ((pending_action_id IS NOT NULL) AND (octet_length(pending_action_id) = '
        "32) AND (pending_action_id <> decode(repeat('00'::text, 32), 'hex'::text)) AND (pending_kind IS "
        "NOT NULL) AND ((pending_kind)::text = ANY ((ARRAY['REGISTER'::character varying, "
        "'UPDATE'::character varying, 'DEACTIVATE'::character varying, 'REACTIVATE'::character "
        'varying])::text[])) AND (pending_action_digest IS NOT NULL) AND '
        '(octet_length(pending_action_digest) = 32) AND (pending_action_digest <> '
        "decode(repeat('00'::text, 32), 'hex'::text)) AND (pending_expected_version IS NOT NULL) AND "
        "(pending_expected_version >= 0) AND (((pending_kind)::text = 'REGISTER'::text) = "
        "(pending_expected_version = 0)) AND CASE WHEN ((pending_kind)::text = 'DEACTIVATE'::text) THEN "
        '(num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 0) ELSE '
        '((num_nonnulls(pending_binding_id, pending_binding_version, pending_wallet) = 3) AND '
        '(pending_binding_version >= 1) AND (octet_length(pending_wallet) = 20) AND (pending_wallet <> '
        "decode(repeat('00'::text, 20), 'hex'::text))) END)), false))"
    ),
    "ck_provider_registrations_projection": (
        'CHECK (COALESCE(((chain_version >= 0) AND (version >= 1) AND ((chain_version > 0) OR (NOT '
        'chain_active)) AND (num_nonnulls(wallet, wallet_binding_id, wallet_binding_version, '
        'block_number, tx_hash, log_index) = CASE WHEN (chain_version = 0) THEN 0 ELSE 6 END) AND '
        "((wallet IS NULL) OR ((octet_length(wallet) = 20) AND (wallet <> decode(repeat('00'::text, 20), "
        "'hex'::text)))) AND ((wallet_binding_version IS NULL) OR (wallet_binding_version >= 1)) AND "
        '((block_number IS NULL) OR (block_number >= 0)) AND ((tx_hash IS NULL) OR (octet_length(tx_hash) '
        '= 32)) AND ((log_index IS NULL) OR (log_index >= 0))), false))'
    ),
}
_PROVIDER_CONSTRAINT_QUERY = text("""
    SELECT rel.relname AS table_name, c.conname AS name, c.contype AS kind, c.convalidated AS validated,
           pg_catalog.pg_get_constraintdef(c.oid) AS definition,
           NOT c.condeferrable AND c.confupdtype IN ('a', ' ') AND c.confmatchtype IN ('s', ' ') AS plain,
           c.confdeltype AS delete_action, ref.relname AS ref_table,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(c.conkey) WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = k.num
                 ORDER BY k.ord) AS columns,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(c.confkey) WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.confrelid AND a.attnum = k.num
                 ORDER BY k.ord) AS ref_columns
    FROM pg_catalog.pg_constraint AS c
    JOIN pg_catalog.pg_class AS rel ON rel.oid = c.conrelid
    LEFT JOIN pg_catalog.pg_class AS ref ON ref.oid = c.confrelid
    WHERE rel.relnamespace = 'public'::pg_catalog.regnamespace
      AND rel.relname = ANY(CAST(:tables AS pg_catalog.text[]))
""")
_PROVIDER_INDEX_QUERY = text("""
    SELECT i.indisunique AS is_unique, i.indisvalid AS valid,
           pg_catalog.pg_get_expr(i.indpred, i.indrelid) AS predicate,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(i.indkey::pg_catalog.int2[])
                 WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = i.indrelid AND a.attnum = k.num
                 ORDER BY k.ord) AS columns
    FROM pg_catalog.pg_index AS i
    JOIN pg_catalog.pg_class AS x ON x.oid = i.indexrelid
    WHERE x.relnamespace = 'public'::pg_catalog.regnamespace AND x.relname = :name
      AND i.indrelid = pg_catalog.to_regclass('public.provider_registrations')
""")


def _flat(definition: str) -> str:
    """A constraint definition with every run of whitespace (including the newlines of an indented CASE) as one space."""
    return " ".join(definition.split())


def provider_registration_problems(connection: Connection) -> list[Problem]:
    """Everything 0025 adds, for that revision's readback (catalog reads only)."""
    found: list[Problem] = []
    _guard_checks(connection, found, PROVIDER_GUARDS)
    _provider_registration_shape(connection, found)
    return found


def provider_quarantine_problems(connection: Connection) -> list[Problem]:
    """Everything 0025 adds, with the provider guard as 0029 replaced it (catalog reads only)."""
    found: list[Problem] = []
    _guard_checks(connection, found, PROVIDER_GUARDS, PROVIDER_QUARANTINE_FINGERPRINTS)
    _provider_registration_shape(connection, found)
    return found


def _provider_registration_shape(connection: Connection, found: list[Problem]) -> None:
    """Columns, constraints and the partial unique index of both tables; the guards are judged by the guard pass."""
    tables = list(_PROVIDER_COLUMNS)
    columns = {
        (row["table_name"], row["name"]): row
        for row in connection.execute(_PROVIDER_COLUMN_QUERY, {"tables": tables}).mappings()
    }
    for table, expected in _PROVIDER_COLUMNS.items():
        for name, (kind, not_null, default) in expected.items():
            row = columns.get((table, name))
            if row is None:
                found.append(Problem(ProblemCode.PROVIDER_COLUMN_MISSING, f"{table}.{name}"))
            elif (row["type"], row["not_null"], row["default_expression"]) != (kind, not_null, default) or not row["plain"]:
                found.append(Problem(ProblemCode.PROVIDER_COLUMN_SHAPE, f"{table}.{name}"))
        extra = sorted(name for (owner, name) in columns if owner == table and name not in expected)
        found.extend(Problem(ProblemCode.PROVIDER_COLUMN_SHAPE, f"{table}.{name}") for name in extra)
    constraints = {
        (row["table_name"], row["name"]): row
        for row in connection.execute(_PROVIDER_CONSTRAINT_QUERY, {"tables": tables}).mappings()
    }
    for key, (kind, cols, ref_table, ref_cols, delete_action) in _PROVIDER_CONSTRAINTS.items():
        row = constraints.pop(key, None)
        if row is None:
            found.append(Problem(ProblemCode.PROVIDER_CONSTRAINT_MISSING, key[1]))
            continue
        shape = (row["kind"], tuple(row["columns"]) if kind != "c" else tuple(sorted(row["columns"])))
        wanted = (kind, cols if kind != "c" else tuple(sorted(cols)))
        if shape != wanted or not row["validated"]:
            found.append(Problem(ProblemCode.PROVIDER_CONSTRAINT_SHAPE, key[1]))
        elif kind == "c" and _flat(row["definition"]) != PROVIDER_CHECK_DEFINITIONS[key[1]]:
            # PostgreSQL indents a CASE inside a CHECK with newlines, so the text is compared with whitespace collapsed.
            found.append(Problem(ProblemCode.PROVIDER_CONSTRAINT_SHAPE, key[1]))
        elif kind == "f" and (
            (row["ref_table"], tuple(row["ref_columns"]), row["delete_action"]) != (ref_table, ref_cols, delete_action)
            or not row["plain"]
        ):
            found.append(Problem(ProblemCode.PROVIDER_CONSTRAINT_SHAPE, key[1]))
    # Anything else on these tables (an extra CHECK, a second key) is drift.
    found.extend(Problem(ProblemCode.PROVIDER_CONSTRAINT_SHAPE, key[1]) for key in sorted(constraints))
    index = connection.execute(_PROVIDER_INDEX_QUERY, {"name": PROVIDER_PENDING_INDEX}).mappings().first()
    if index is None:
        found.append(Problem(ProblemCode.PROVIDER_INDEX_SHAPE, PROVIDER_PENDING_INDEX))
    else:
        predicate = "".join((index["predicate"] or "").replace("(", " ").replace(")", " ").split())
        if (
            not index["is_unique"]
            or not index["valid"]
            or tuple(index["columns"]) != PROVIDER_PENDING_INDEX_COLUMNS
            or predicate != "pending_action_idISNOTNULL"
        ):
            found.append(Problem(ProblemCode.PROVIDER_INDEX_SHAPE, PROVIDER_PENDING_INDEX))


# Revision 0030: C-FAUCET durable reservations. Exact columns, constraints and indexes are part of readiness as well as
# the migration tests; only the two guard functions are mutable PostgreSQL code and are pinned by SHA-256.
FAUCET_COLUMNS = {
    "id": ("uuid", True, None),
    "user_id": ("uuid", True, None),
    "request_key": ("uuid", True, None),
    "request_fingerprint": ("bytea", True, None),
    "wallet_binding_id": ("uuid", True, None),
    "chain_id": ("bigint", True, None),
    "token_contract": ("bytea", True, None),
    "deployment_id": ("bytea", True, None),
    "claim_id": ("bytea", True, None),
    "recipient": ("bytea", True, None),
    "amount": ("numeric", True, None),
    "claim_epoch": ("bigint", True, None),
    "expires_at": ("bigint", True, None),
    "state": ("character varying(8)", True, "'RESERVED'::character varying"),
    "created_at": ("timestamp(6) with time zone", True, "clock_timestamp()"),
    "version": ("bigint", True, "1"),
}
FAUCET_CONSTRAINTS = {
    "pk_faucet_claims": ("p", ("id",), None, (), None),
    "fk_faucet_claims_user": ("f", ("user_id",), "users", ("id",), "r"),
    "fk_faucet_claims_binding": ("f", ("wallet_binding_id",), "wallet_bindings", ("id",), "r"),
    "fk_faucet_claims_action": (
        "f", ("chain_id", "token_contract", "deployment_id", "claim_id"), "chain_actions",
        ("chain_id", "target_contract", "deployment_id", "action_id"), "r",
    ),
    "uq_faucet_claims_request_key": ("u", ("user_id", "request_key"), None, (), None),
    "uq_faucet_claims_claim_id": ("u", ("claim_id",), None, (), None),
    "ck_faucet_claims_values": (
        "c", ("chain_id", "token_contract", "deployment_id", "claim_id", "request_fingerprint", "recipient", "amount", "claim_epoch", "version"), None, (), None
    ),
    "ck_faucet_claims_expiry": ("c", ("claim_epoch", "expires_at"), None, (), None),
    "ck_faucet_claims_state": ("c", ("state",), None, (), None),
}
FAUCET_CHECK_DEFINITIONS: dict[str, str] = {
    "ck_faucet_claims_values": (
        "CHECK (((chain_id >= 0) AND (octet_length(token_contract) = 20) AND (token_contract <> decode(repeat('00'::text, 20), 'hex'::text)) AND (octet_length(deployment_id) = 32) AND (deployment_id <> decode(repeat('00'::text, 32), 'hex'::text)) AND (octet_length(claim_id) = 32) AND (claim_id <> decode(repeat('00'::text, 32), 'hex'::text)) AND (octet_length(request_fingerprint) = 32) AND (octet_length(recipient) = 20) AND (recipient <> decode(repeat('00'::text, 20), 'hex'::text)) AND (amount = trunc(amount)) AND (amount > (0)::numeric) AND (amount <= '115792089237316195423570985008687907853269984665640564039457584007913129639935'::numeric) AND (claim_epoch >= 0) AND (version >= 1)))"
    ),
    "ck_faucet_claims_expiry": (
        "CHECK (((((claim_epoch)::numeric * (86400)::numeric) < (expires_at)::numeric) AND ((expires_at)::numeric <= (((claim_epoch)::numeric + (1)::numeric) * (86400)::numeric))))"
    ),
    "ck_faucet_claims_state": (
        "CHECK (((state)::text = ANY ((ARRAY['RESERVED'::character varying, 'MINTED'::character varying, 'RELEASED'::character varying])::text[])))"
    ),
}
FAUCET_INDEXES = {
    "pk_faucet_claims": (True, ("id",), None, True),
    "uq_faucet_claims_request_key": (True, ("user_id", "request_key"), None, False),
    "uq_faucet_claims_claim_id": (True, ("claim_id",), None, False),
    "ix_faucet_claims_account": (False, ("chain_id", "token_contract", "deployment_id", "user_id", "created_at"), "state <> 'released'", False),
    "ix_faucet_claims_wallet": (False, ("chain_id", "token_contract", "deployment_id", "recipient", "created_at"), "state <> 'released'", False),
    "ix_faucet_claims_epoch": (False, ("chain_id", "token_contract", "deployment_id", "claim_epoch"), "state <> 'released'", False),
}
_FAUCET_COLUMN_QUERY = text("""
    SELECT a.attname AS name,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
           a.attnotnull AS not_null,
           pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
           a.attgenerated = '' AND a.attidentity = '' AS plain
    FROM pg_catalog.pg_attribute AS a
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attrelid = pg_catalog.to_regclass('public.faucet_claims') AND a.attnum > 0 AND NOT a.attisdropped
""")
_FAUCET_CONSTRAINT_QUERY = text("""
    SELECT c.conname AS name, c.contype AS kind, c.convalidated AS validated,
           pg_catalog.pg_get_constraintdef(c.oid) AS definition,
           NOT c.condeferrable AND c.confupdtype IN ('a', ' ') AND c.confmatchtype IN ('s', ' ') AS plain,
           c.confdeltype AS delete_action, ref.relname AS ref_table,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(c.conkey) WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.conrelid AND a.attnum = k.num
                 ORDER BY k.ord) AS columns,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(c.confkey) WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.confrelid AND a.attnum = k.num
                 ORDER BY k.ord) AS ref_columns
    FROM pg_catalog.pg_constraint AS c
    LEFT JOIN pg_catalog.pg_class AS ref ON ref.oid = c.confrelid
    WHERE c.conrelid = pg_catalog.to_regclass('public.faucet_claims')
""")
_FAUCET_INDEX_QUERY = text("""
    SELECT x.relname AS name, i.indisunique AS is_unique, i.indisvalid AS valid, i.indisready AS ready,
           i.indisprimary AS is_primary,
           ARRAY(SELECT a.attname::pg_catalog.text FROM pg_catalog.unnest(i.indkey::pg_catalog.int2[])
                 WITH ORDINALITY AS k(num, ord)
                 JOIN pg_catalog.pg_attribute AS a ON a.attrelid = i.indrelid AND a.attnum = k.num
                 WHERE k.ord <= i.indnkeyatts ORDER BY k.ord) AS columns,
           pg_catalog.pg_get_expr(i.indpred, i.indrelid) AS predicate,
           i.indexprs IS NULL AS plain
    FROM pg_catalog.pg_index AS i
    JOIN pg_catalog.pg_class AS t ON t.oid = i.indrelid
    JOIN pg_catalog.pg_class AS x ON x.oid = i.indexrelid
    JOIN pg_catalog.pg_namespace AS n ON n.oid = t.relnamespace
    WHERE n.nspname = 'public' AND t.relname = 'faucet_claims'
""")


def faucet_claims_shape_problems(connection: Connection) -> list[Problem]:
    """Exact 0030 columns, constraints and indexes. Guard shape and body are checked separately."""
    found: list[Problem] = []
    columns = {row["name"]: row for row in connection.execute(_FAUCET_COLUMN_QUERY).mappings()}
    for name, expected in FAUCET_COLUMNS.items():
        row = columns.get(name)
        if row is None:
            found.append(Problem(ProblemCode.FAUCET_COLUMN_MISSING, name))
        elif (row["type"], row["not_null"], row["default_expression"], row["plain"]) != (*expected, True):
            found.append(Problem(ProblemCode.FAUCET_COLUMN_SHAPE, name))
    found.extend(
        Problem(ProblemCode.FAUCET_COLUMN_SHAPE, name) for name in sorted(set(columns) - set(FAUCET_COLUMNS))
    )

    constraints = {row["name"]: row for row in connection.execute(_FAUCET_CONSTRAINT_QUERY).mappings()}
    for name, (kind, cols, ref_table, ref_cols, delete_action) in FAUCET_CONSTRAINTS.items():
        row = constraints.pop(name, None)
        if row is None:
            found.append(Problem(ProblemCode.FAUCET_CONSTRAINT_MISSING, name))
            continue
        row_cols = tuple(row["columns"])
        if kind == "c":
            row_cols = tuple(sorted(row_cols))
        if row["kind"] != kind or row_cols != (tuple(sorted(cols)) if kind == "c" else cols) or not row["validated"]:
            found.append(Problem(ProblemCode.FAUCET_CONSTRAINT_SHAPE, name))
        elif kind == "c" and squash(row["definition"]) != FAUCET_CHECK_DEFINITIONS[name]:
            found.append(Problem(ProblemCode.FAUCET_CONSTRAINT_SHAPE, name))
        elif kind == "f" and (
            (row["ref_table"], tuple(row["ref_columns"]), row["delete_action"], row["plain"])
            != (ref_table, ref_cols, delete_action, True)
        ):
            found.append(Problem(ProblemCode.FAUCET_CONSTRAINT_SHAPE, name))
    found.extend(Problem(ProblemCode.FAUCET_CONSTRAINT_SHAPE, name) for name in sorted(constraints))

    indexes = {row["name"]: row for row in connection.execute(_FAUCET_INDEX_QUERY).mappings()}
    for name, (unique, cols, predicate, primary) in FAUCET_INDEXES.items():
        row = indexes.pop(name, None)
        if row is None:
            found.append(Problem(ProblemCode.FAUCET_INDEX_MISSING, name))
            continue
        actual_predicate = row["predicate"]
        if actual_predicate is not None:
            actual_predicate = _bare(actual_predicate)
        if (
            row["is_unique"] != unique
            or not row["valid"]
            or not row["ready"]
            or row["is_primary"] != primary
            or tuple(row["columns"]) != cols
            or actual_predicate != predicate
            or not row["plain"]
        ):
            found.append(Problem(ProblemCode.FAUCET_INDEX_SHAPE, name))
    found.extend(Problem(ProblemCode.FAUCET_INDEX_SHAPE, name) for name in sorted(indexes))
    return found


_EVIDENCE_COLUMN_QUERY = text("""
    SELECT c.relname AS table_name,
           pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
           a.attnotnull AS not_null,
           pg_catalog.pg_get_expr(d.adbin, d.adrelid) AS default_expression,
           a.attgenerated = '' AND a.attidentity = '' AS plain
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid AND a.attname = 'evidence_version' AND NOT a.attisdropped
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE c.relnamespace = 'public'::pg_catalog.regnamespace AND c.relname = ANY(CAST(:tables AS text[]))
""")


def evidence_shape_problems(connection: Connection) -> list[Problem]:
    """Revision 0031: ``evidence_version`` is ``uuid NOT NULL DEFAULT gen_random_uuid()`` on both tables. Read-only."""
    found: list[Problem] = []
    rows = {row["table_name"]: row for row in connection.execute(_EVIDENCE_COLUMN_QUERY, {"tables": list(EVIDENCE_TABLES)}).mappings()}
    for table in EVIDENCE_TABLES:
        row = rows.get(table)
        if row is None:
            found.append(Problem(ProblemCode.EVIDENCE_COLUMN_MISSING, table))
        elif (row["type"], row["not_null"], row["default_expression"], row["plain"]) != (
            "uuid",
            True,
            "gen_random_uuid()",
            True,
        ):
            found.append(Problem(ProblemCode.EVIDENCE_COLUMN_SHAPE, table))
    return found


def evidence_reader_problems(connection: Connection, script: ScriptDirectory) -> list[Problem]:
    """The protected reader group holds exactly the approved privileges and is empty or has its one reserved login.

    The login is judged as strictly as the group; both by the 0031 module, which the Manager runs over catalogs only.

    One problem is reported, whatever the number of findings, so that no role, column or ACL detail leaves this module.
    """
    findings = script.get_revision(EVIDENCE_REVISION).module.reader_findings(connection, script, granted=True)
    return [Problem(ProblemCode.EVIDENCE_READER, RoleNames().evidence_reader)] if findings else []
