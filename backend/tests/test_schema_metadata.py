"""ORM metadata mirrors all approved PostgreSQL schema matrices through migration 0030 (no database needed).

The ``EXPECTED_*`` sets are the ten Phase 1B tables; the ``PHASE2_*`` sets are the six Phase 2B R1 tables
(``PHASE2_SCHEMA_MATRIX.md``). The ``ALL_*`` sets are what ``alembic upgrade head`` must produce.
"""

from sqlalchemy import CheckConstraint, UniqueConstraint

import gpu_marketplace.domain  # noqa: F401  (registers the mappings on Base.metadata)
from gpu_marketplace.domain.base import Base

EXPECTED_TABLES = {
    "roles",
    "users",
    "user_roles",
    "workers",
    "worker_public_keys",
    "gpu_listings",
    "jobs",
    "simulation_references",
    "worker_reputation_aggregates",
    "audit_events",
}

EXPECTED_FOREIGN_KEYS = {
    "fk_user_roles_user_id": ("user_roles", ("user_id",), "users", ("id",), "RESTRICT"),
    "fk_user_roles_role_code": ("user_roles", ("role_code",), "roles", ("code",), "RESTRICT"),
    "fk_workers_user_role": (
        "workers",
        ("user_id", "role_code"),
        "user_roles",
        ("user_id", "role_code"),
        "RESTRICT",
    ),
    "fk_worker_public_keys_worker_id": ("worker_public_keys", ("worker_id",), "workers", ("id",), "RESTRICT"),
    "fk_gpu_listings_worker_id": ("gpu_listings", ("worker_id",), "workers", ("id",), "RESTRICT"),
    "fk_jobs_client_user_role": (
        "jobs",
        ("client_id", "client_role"),
        "user_roles",
        ("user_id", "role_code"),
        "RESTRICT",
    ),
    "fk_jobs_listing_worker": (
        "jobs",
        ("listing_id", "worker_id"),
        "gpu_listings",
        ("id", "worker_id"),
        "RESTRICT",
    ),
    "fk_simulation_references_job_id": ("simulation_references", ("job_id",), "jobs", ("id",), "CASCADE"),
    "fk_worker_reputation_aggregates_worker_id": (
        "worker_reputation_aggregates",
        ("worker_id",),
        "workers",
        ("id",),
        "RESTRICT",
    ),
}

EXPECTED_CHECKS = {
    "ck_roles_code",
    "ck_users_status",
    "ck_workers_role_code",
    "ck_workers_security_hold_version",
    "ck_workers_security_hold_at",
    "ck_workers_security_hold_state",
    "ck_worker_public_keys_raw_len",
    "ck_worker_public_keys_retired_after_registered",
    "ck_gpu_listings_gpu_model_nonblank",
    "ck_gpu_listings_vram_positive",
    "ck_gpu_listings_total_positive",
    "ck_gpu_listings_allocated_range",
    "ck_gpu_listings_status",
    "ck_gpu_listings_price_nonnegative",
    "ck_gpu_listings_price_base_units",
    "ck_gpu_listings_versions",
    "ck_jobs_client_role",
    "ck_jobs_requested_gpu_count_positive",
    "ck_jobs_duration_seconds_positive",
    "ck_jobs_status",
    "ck_jobs_terminal_at_consistency",
    "ck_jobs_failure_reason",
    "ck_jobs_started_at_never_running",
    "ck_jobs_idempotency_pair",
    "ck_jobs_request_sha256_len",
    "ck_simulation_references_outcome",
    "ck_simulation_references_outcome_reason",
    "ck_simulation_references_digest_format",
    "ck_worker_reputation_aggregates_successful_nonneg",
    "ck_worker_reputation_aggregates_fault_nonneg",
    "ck_audit_events_actor_kind",
    "ck_audit_events_outcome",
    "ck_audit_events_metadata_object",
}

EXPECTED_UNIQUES = {
    "uq_users_login_name",
    "uq_user_roles_user_id_role_code",
    "uq_workers_user_id",
    "uq_worker_public_keys_worker_id_key_id",
    "uq_worker_public_keys_raw",
    "uq_gpu_listings_id_worker_id",
    "uq_jobs_enqueue_seq",
    "uq_jobs_id_listing_id",
    "uq_jobs_id_worker_id",
    "uq_jobs_id_client_id",
    "uq_jobs_id_listing_id_worker_id",
}

EXPECTED_INDEXES = {
    "ix_gpu_listings_worker_id_status",
    "ix_jobs_listing_fifo",
    "ix_jobs_client_history",
    "ix_jobs_terminal_cleanup",
    "ix_audit_events_created_at_id",
    "uq_jobs_client_idempotency",
}

PHASE2_TABLES = {
    "execution_attempts",
    "allocations",
    "execution_outbox",
    "result_inbox",
    "signed_results",
    "job_reputation_contributions",
}

# Every Job-linked evidence FK cascades so the guarded purge removes the whole graph (database-design 9.3).
# NO ACTION on the two composite Job FKs made DELETE FROM jobs fail (P2B-FK-05); only the key FK is RESTRICT.
PHASE2_FOREIGN_KEYS = {
    "fk_execution_attempts_job_id": ("execution_attempts", ("job_id",), "jobs", ("id",), "CASCADE"),
    "fk_allocations_job_listing": (
        "allocations",
        ("job_id", "listing_id"),
        "jobs",
        ("id", "listing_id"),
        "CASCADE",
    ),
    "fk_execution_outbox_attempt_id": (
        "execution_outbox",
        ("attempt_id",),
        "execution_attempts",
        ("attempt_id",),
        "CASCADE",
    ),
    "fk_result_inbox_bound_attempt": (
        "result_inbox",
        ("bound_job_id", "bound_attempt_id"),
        "execution_attempts",
        ("job_id", "attempt_id"),
        "CASCADE",
    ),
    "fk_signed_results_attempt": (
        "signed_results",
        ("job_id", "attempt_id"),
        "execution_attempts",
        ("job_id", "attempt_id"),
        "CASCADE",
    ),
    "fk_signed_results_job_listing_worker": (
        "signed_results",
        ("job_id", "listing_id", "worker_id"),
        "jobs",
        ("id", "listing_id", "worker_id"),
        "CASCADE",
    ),
    "fk_signed_results_worker_key": (
        "signed_results",
        ("worker_id", "key_id"),
        "worker_public_keys",
        ("worker_id", "key_id"),
        "RESTRICT",
    ),
    "fk_job_reputation_contributions_job_id": (
        "job_reputation_contributions",
        ("job_id",),
        "jobs",
        ("id",),
        "CASCADE",
    ),
    "fk_job_reputation_contributions_job_worker": (
        "job_reputation_contributions",
        ("job_id", "worker_id"),
        "jobs",
        ("id", "worker_id"),
        "CASCADE",
    ),
}

PHASE2_CHECKS = {
    "ck_execution_attempts_deadlines",
    "ck_allocations_gpu_count_positive",
    "ck_allocations_state",
    "ck_allocations_released_at",
    "ck_execution_outbox_event_type",
    "ck_execution_outbox_state",
    "ck_execution_outbox_delivery_attempts_nonneg",
    "ck_execution_outbox_lease_version_nonneg",
    "ck_execution_outbox_payload_shape",
    "ck_execution_outbox_lease_pair",
    "ck_execution_outbox_state_lease",
    "ck_execution_outbox_acked_at",
    "ck_result_inbox_state",
    "ck_result_inbox_bound_pair",
    "ck_result_inbox_pending_bound",
    "ck_result_inbox_processed_at",
    "ck_result_inbox_sha256_len",
    "ck_result_inbox_sha256_matches",
    "ck_result_inbox_rejection_code",
    "ck_signed_results_schema_version",
    "ck_signed_results_outcome",
    "ck_signed_results_failure_reason",
    "ck_signed_results_outcome_reason",
    "ck_signed_results_result_digest",
    "ck_signed_results_signature_len",
    "ck_job_reputation_contributions_initial_category",
    "ck_job_reputation_contributions_effective_category",
    "ck_job_reputation_contributions_phase2_no_correction",
}

# Added by 0009 to a Phase 2B table, so not part of what the 0006 revision creates.
FENCE_CHECKS = {
    "ck_execution_attempts_settlement_state",
    "ck_execution_attempts_settlement_version",
    "ck_execution_attempts_settlement_kind",
    "ck_execution_attempts_settlement_shape",
    "ck_execution_attempts_settlement_values",
}

PHASE2_UNIQUES = {
    "uq_execution_attempts_job_id",
    "uq_execution_attempts_job_id_attempt_id",
    "uq_allocations_job_id",
    "uq_execution_outbox_attempt_id_event_type",
    "uq_signed_results_job_id",
    "uq_signed_results_job_id_result_id",
}

# No ix_allocations_listing_active (D-09) and no repair index (D-20): both are outside R1.
PHASE2_INDEXES = {
    "ix_execution_outbox_due",
    "ix_result_inbox_pending",
    "uq_result_inbox_result_id",
}

# B-DIS-SCHEMA (0016): the two original Phase 3 tables, the final correction CHECK and the composite FK to disputes.
PHASE3_TABLES = {"disputes", "retention_exceptions"}
PHASE3_FOREIGN_KEYS = {
    "fk_disputes_job_id": ("disputes", ("job_id",), "jobs", ("id",), "CASCADE"),
    "fk_disputes_signed_result": (
        "disputes",
        ("job_id", "signed_result_id"),
        "signed_results",
        ("job_id", "result_id"),
        "CASCADE",
    ),
    "fk_disputes_job_client": ("disputes", ("job_id", "client_id"), "jobs", ("id", "client_id"), "CASCADE"),
    "fk_retention_exceptions_job_id": ("retention_exceptions", ("job_id",), "jobs", ("id",), "CASCADE"),
    "fk_retention_exceptions_dispute": (
        "retention_exceptions",
        ("job_id", "dispute_id"),
        "disputes",
        ("job_id", "id"),
        "CASCADE",
    ),
    # NO ACTION: a correction attribution cannot disappear while the contribution is retained (9.3).
    "fk_job_reputation_contributions_dispute": (
        "job_reputation_contributions",
        ("job_id", "corrected_by_dispute_id"),
        "disputes",
        ("job_id", "id"),
        None,
    ),
}
PHASE3_CHECKS = {
    "ck_disputes_status",
    "ck_disputes_decision",
    "ck_disputes_state",
    "ck_disputes_resolution_attempts",
    "ck_retention_exceptions_status",
    "ck_retention_exceptions_reason_code",
    "ck_retention_exceptions_clocks",
    "ck_retention_exceptions_closed",
    "ck_job_reputation_contributions_correction",
    "ck_job_reputation_contributions_correction_version",
}
PHASE3_UNIQUES = {"uq_disputes_job_id", "uq_disputes_job_id_id", "uq_retention_exceptions_dispute_id"}
PHASE3_INDEXES = {"ix_disputes_open_retry", "ix_retention_exceptions_open_critical"}
SUPERSEDED_CHECKS = {"ck_job_reputation_contributions_phase2_no_correction"}  # replaced by 0016

# B-STORE (0019): three tables that reference only ``users`` and each other.
STORAGE_TABLES = {"storage_objects", "storage_operations", "storage_quotas"}
STORAGE_FOREIGN_KEYS = {
    "fk_storage_objects_owner": ("storage_objects", ("owner_id",), "users", ("id",), "RESTRICT"),
    "fk_storage_objects_source": ("storage_objects", ("source_object_id",), "storage_objects", ("id",), "RESTRICT"),
    "fk_storage_operations_object": ("storage_operations", ("object_id",), "storage_objects", ("id",), "RESTRICT"),
    "fk_storage_quotas_owner": ("storage_quotas", ("owner_id",), "users", ("id",), "RESTRICT"),
}
STORAGE_CHECKS = {
    "ck_storage_objects_purpose",
    "ck_storage_objects_state",
    "ck_storage_objects_origin",
    "ck_storage_objects_size",
    "ck_storage_objects_sha256",
    "ck_storage_objects_attempts",
    "ck_storage_objects_snapshot_source",
    "ck_storage_objects_available_has_version",
    "ck_storage_objects_deleted_at",
    "ck_storage_operations_kind",
    "ck_storage_operations_state",
    "ck_storage_operations_generation",
    "ck_storage_operations_closed_at",
    "ck_storage_quotas_scope",
    "ck_storage_quotas_nonnegative",
    "ck_storage_quotas_physical_is_global",
}
STORAGE_UNIQUES = {"uq_storage_objects_owner_origin_request_key", "uq_storage_operations_object_generation"}
STORAGE_INDEXES = {
    "ix_storage_objects_state_reserved_until",
    "ix_storage_operations_open",
    "uq_storage_quotas_owner_purpose",
    "uq_storage_quotas_global",
}

# B04B (0020): the finalized escrow projection; no table references a domain row.
CHAIN_TABLES = {"chain_blocks", "chain_events", "indexer_checkpoints", "chain_escrows", "indexer_initialization_changes"}
_STREAM = ("chain_id", "contract", "deployment_id")
_BLOCK = (*_STREAM, "block_number", "block_hash")
_EVENT = (*_STREAM, "tx_hash", "log_index")


def _event_reference(table: str, prefix: str = "") -> tuple:
    return (table, (*_STREAM, f"{prefix}tx_hash", f"{prefix}log_index"), "chain_events", _EVENT, "RESTRICT")


CHAIN_FOREIGN_KEYS = {
    "fk_chain_events_block": ("chain_events", _BLOCK, "chain_blocks", _BLOCK, "RESTRICT"),
    "fk_indexer_checkpoints_block": ("indexer_checkpoints", _BLOCK, "chain_blocks", _BLOCK, "RESTRICT"),
    "fk_indexer_checkpoints_deploy_block": (
        "indexer_checkpoints", (*_STREAM, "deploy_block_number"), "chain_blocks", (*_STREAM, "block_number"), "RESTRICT",
    ),
    "fk_chain_escrows_funding_event": _event_reference("chain_escrows", "funding_"),
    "fk_chain_escrows_binding_event": _event_reference("chain_escrows", "binding_"),
    "fk_chain_escrows_terminal_event": _event_reference("chain_escrows", "terminal_"),
    "fk_indexer_initialization_changes_event": _event_reference("indexer_initialization_changes"),
}
CHAIN_CHECKS = {
    "ck_chain_blocks_stream",
    "ck_chain_blocks_values",
    "ck_chain_events_values",
    "ck_chain_events_topics",
    "ck_chain_events_action",
    "ck_indexer_checkpoints_stream",
    "ck_indexer_checkpoints_position",
    "ck_indexer_checkpoints_quarantine_reason",
    "ck_chain_escrows_terms",
    "ck_chain_escrows_state_events",
    "ck_indexer_initialization_changes_terms",
}
CHAIN_UNIQUES = {"uq_chain_blocks_hash", "uq_chain_events_stream"}
CHAIN_INDEXES = {"ix_chain_events_block", "ix_indexer_initialization_changes_stream"}

WALLET_TABLES = {"wallet_bindings", "wallet_challenges"}
WALLET_FOREIGN_KEYS = {
    "fk_wallet_bindings_user_id": ("wallet_bindings", ("user_id",), "users", ("id",), "RESTRICT"),
    "fk_wallet_challenges_user_id": ("wallet_challenges", ("user_id",), "users", ("id",), "RESTRICT"),
}
WALLET_CHECKS = {
    "ck_wallet_bindings_values",
    "ck_wallet_bindings_state",
    "ck_wallet_challenges_values",
    "ck_wallet_challenges_purpose",
    "ck_wallet_challenges_times",
}
WALLET_UNIQUES = {"uq_wallet_bindings_version", "uq_wallet_challenges_nonce_digest"}
WALLET_INDEXES = {"uq_wallet_bindings_active_user", "uq_wallet_bindings_active_address", "ix_wallet_challenges_user"}

RELAY_TABLES = {"chain_actions", "chain_nonce_lanes", "chain_tx_attempts"}
RELAY_FOREIGN_KEYS = {
    "fk_chain_nonce_lanes_open_action": (
        "chain_nonce_lanes", ("open_action_ref",), "chain_actions", ("id",), "RESTRICT",
    ),
    "fk_chain_tx_attempts_action": (
        "chain_tx_attempts", ("action_ref", "chain_id", "target_contract"),
        "chain_actions", ("id", "chain_id", "target_contract"), "RESTRICT",
    ),
    "fk_chain_tx_attempts_lane": (
        "chain_tx_attempts", ("chain_id", "signer"), "chain_nonce_lanes", ("chain_id", "signer"), "RESTRICT",
    ),
    "fk_chain_tx_attempts_replaces": ("chain_tx_attempts", ("replaces",), "chain_tx_attempts", ("id",), "RESTRICT"),
}
RELAY_CHECKS = {
    "ck_chain_actions_values",
    "ck_chain_actions_kind",
    "ck_chain_actions_state",
    "ck_chain_nonce_lanes_values",
    "ck_chain_nonce_lanes_open",
    "ck_chain_nonce_lanes_lease",
    "ck_chain_tx_attempts_values",
    "ck_chain_tx_attempts_outcome",
}
RELAY_UNIQUES = {
    "uq_chain_actions_action",
    "uq_chain_actions_target",
    "uq_chain_tx_attempts_hash",
    "uq_chain_tx_attempts_replaces",
}
RELAY_INDEXES = {
    "uq_chain_actions_obligation",
    "ix_chain_actions_due",
    "uq_chain_tx_attempts_mined",
    "ix_chain_tx_attempts_action",
}

INTENT_TABLES = {"escrow_intents", "storage_attachment_pins"}
INTENT_FOREIGN_KEYS = {
    "fk_escrow_intents_client": ("escrow_intents", ("client_id",), "users", ("id",), "RESTRICT"),
    "fk_storage_attachment_pins_intent": (
        "storage_attachment_pins", ("intent_id",), "escrow_intents", ("intent_id",), "RESTRICT",
    ),
    "fk_storage_attachment_pins_object": (
        "storage_attachment_pins", ("object_id",), "storage_objects", ("id",), "RESTRICT",
    ),
}
INTENT_CHECKS = {
    "ck_escrow_intents_request",
    "ck_escrow_intents_quote_together",
    "ck_escrow_intents_quote_values",
    "ck_escrow_intents_signature",
    "ck_escrow_intents_state",
    "ck_escrow_intents_decision",
    "ck_storage_attachment_pins_content",
}
INTENT_UNIQUES = {"uq_escrow_intents_client_request_key", "uq_escrow_intents_job"}
INTENT_INDEXES = {"uq_escrow_intents_escrow", "ix_storage_attachment_pins_object", "ix_escrow_intents_settle_discovery"}

PROVIDER_TABLES = {"provider_registrations", "indexer_stream_verifications"}
_PROVIDER_STREAM = ("chain_id", "contract", "deployment_id")
PROVIDER_FOREIGN_KEYS = {
    "fk_provider_registrations_worker": ("provider_registrations", ("worker_id",), "workers", ("id",), "RESTRICT"),
    "fk_provider_registrations_binding": (
        "provider_registrations", ("wallet_binding_id",), "wallet_bindings", ("id",), "RESTRICT",
    ),
    "fk_provider_registrations_pending_binding": (
        "provider_registrations", ("pending_binding_id",), "wallet_bindings", ("id",), "RESTRICT",
    ),
    "fk_provider_registrations_event": (
        "provider_registrations", (*_PROVIDER_STREAM, "tx_hash", "log_index"), "chain_events",
        (*_PROVIDER_STREAM, "tx_hash", "log_index"), "RESTRICT",
    ),
    "fk_provider_registrations_action": (
        "provider_registrations", (*_PROVIDER_STREAM, "pending_action_id"), "chain_actions",
        ("chain_id", "target_contract", "deployment_id", "action_id"), "RESTRICT",
    ),
    "fk_indexer_stream_verifications_checkpoint": (
        "indexer_stream_verifications", _PROVIDER_STREAM, "indexer_checkpoints", _PROVIDER_STREAM, "RESTRICT",
    ),
    "fk_indexer_stream_verifications_block": (
        "indexer_stream_verifications", (*_PROVIDER_STREAM, "verified_block_number", "verified_block_hash"),
        "chain_blocks", (*_PROVIDER_STREAM, "block_number", "block_hash"), "RESTRICT",
    ),
}
PROVIDER_CHECKS = {
    "ck_provider_registrations_identity",
    "ck_provider_registrations_projection",
    "ck_provider_registrations_pending",
    "ck_indexer_stream_verifications_values",
}
PROVIDER_UNIQUES = {"uq_provider_registrations_ref", "uq_provider_registrations_worker"}
PROVIDER_INDEXES = {"uq_provider_registrations_pending_action"}

FAUCET_TABLES = {"faucet_claims"}
FAUCET_FOREIGN_KEYS = {
    "fk_faucet_claims_user": ("faucet_claims", ("user_id",), "users", ("id",), "RESTRICT"),
    "fk_faucet_claims_binding": (
        "faucet_claims", ("wallet_binding_id",), "wallet_bindings", ("id",), "RESTRICT",
    ),
    "fk_faucet_claims_action": (
        "faucet_claims",
        ("chain_id", "token_contract", "deployment_id", "claim_id"),
        "chain_actions",
        ("chain_id", "target_contract", "deployment_id", "action_id"),
        "RESTRICT",
    ),
}
FAUCET_CHECKS = {"ck_faucet_claims_values", "ck_faucet_claims_expiry", "ck_faucet_claims_state"}
FAUCET_UNIQUES = {"uq_faucet_claims_request_key", "uq_faucet_claims_claim_id"}
FAUCET_INDEXES = {"ix_faucet_claims_account", "ix_faucet_claims_wallet", "ix_faucet_claims_epoch"}

ALL_TABLES = (
    EXPECTED_TABLES | PHASE2_TABLES | PHASE3_TABLES | STORAGE_TABLES | CHAIN_TABLES | WALLET_TABLES | RELAY_TABLES
    | INTENT_TABLES | PROVIDER_TABLES | FAUCET_TABLES
)
ALL_FOREIGN_KEYS = {
    **EXPECTED_FOREIGN_KEYS,
    **PHASE2_FOREIGN_KEYS,
    **PHASE3_FOREIGN_KEYS,
    **STORAGE_FOREIGN_KEYS,
    **CHAIN_FOREIGN_KEYS,
    **WALLET_FOREIGN_KEYS,
    **RELAY_FOREIGN_KEYS,
    **INTENT_FOREIGN_KEYS,
    **PROVIDER_FOREIGN_KEYS,
    **FAUCET_FOREIGN_KEYS,
}
OUTBOX_REPAIR_CHECKS = {
    "ck_execution_outbox_repair_version_nonneg",
    "ck_execution_outbox_repair_count_nonneg",
    "ck_execution_outbox_repair_lease_pair",
    "ck_execution_outbox_repair_state_lease",
}
ALL_CHECKS = (
    EXPECTED_CHECKS | PHASE2_CHECKS | OUTBOX_REPAIR_CHECKS | FENCE_CHECKS | PHASE3_CHECKS | STORAGE_CHECKS
    | CHAIN_CHECKS | WALLET_CHECKS | RELAY_CHECKS | INTENT_CHECKS | PROVIDER_CHECKS | FAUCET_CHECKS
) - SUPERSEDED_CHECKS
ALL_UNIQUES = (
    EXPECTED_UNIQUES | PHASE2_UNIQUES | PHASE3_UNIQUES | STORAGE_UNIQUES | CHAIN_UNIQUES | WALLET_UNIQUES
    | RELAY_UNIQUES | INTENT_UNIQUES | PROVIDER_UNIQUES | FAUCET_UNIQUES
)
ALL_INDEXES = (
    EXPECTED_INDEXES | PHASE2_INDEXES | PHASE3_INDEXES | STORAGE_INDEXES | CHAIN_INDEXES | WALLET_INDEXES
    | RELAY_INDEXES | INTENT_INDEXES | PROVIDER_INDEXES | FAUCET_INDEXES
)


def _constraint_names(kind: type) -> set[str]:
    return {
        constraint.name
        for table in Base.metadata.tables.values()
        for constraint in table.constraints
        if isinstance(constraint, kind)
    }


def test_metadata_contains_every_approved_table_through_faucet_store() -> None:
    assert set(Base.metadata.tables) == ALL_TABLES
    assert len(ALL_TABLES) == 36


def test_every_table_has_a_named_primary_key() -> None:
    names = {table.name: table.primary_key.name for table in Base.metadata.tables.values()}
    assert names == {table: f"pk_{table}" for table in ALL_TABLES}


def test_foreign_keys_match_the_matrix() -> None:
    actual = {}
    for table in Base.metadata.tables.values():
        for fk in table.foreign_key_constraints:
            actual[fk.name] = (
                table.name,
                tuple(element.parent.name for element in fk.elements),
                fk.referred_table.name,
                tuple(element.column.name for element in fk.elements),
                fk.ondelete,
            )
    assert actual == ALL_FOREIGN_KEYS


def test_check_constraints_match_the_matrix() -> None:
    assert _constraint_names(CheckConstraint) == ALL_CHECKS


def test_unique_constraints_match_the_matrix() -> None:
    assert _constraint_names(UniqueConstraint) == ALL_UNIQUES


def test_indexes_match_the_matrix() -> None:
    names = {index.name for table in Base.metadata.tables.values() for index in table.indexes}
    assert names == ALL_INDEXES


def test_jobs_enqueue_seq_is_generated_always_identity() -> None:
    column = Base.metadata.tables["jobs"].c.enqueue_seq
    assert column.identity is not None and column.identity.always is True


def test_jobs_submitted_at_has_no_default() -> None:
    column = Base.metadata.tables["jobs"].c.submitted_at
    assert column.server_default is None and column.default is None


def test_worker_public_keys_has_no_private_key_column() -> None:
    columns = set(Base.metadata.tables["worker_public_keys"].c.keys())
    assert columns == {"key_id", "worker_id", "public_key_raw", "registered_at", "retired_at"}


def test_result_inbox_unique_surface_is_only_the_primary_key_and_the_partial_result_id_index() -> None:
    table = Base.metadata.tables["result_inbox"]
    assert not [c for c in table.constraints if isinstance(c, UniqueConstraint)]
    unique_indexes = {index.name: index for index in table.indexes if index.unique}
    assert set(unique_indexes) == {"uq_result_inbox_result_id"}
    index = unique_indexes["uq_result_inbox_result_id"]
    assert [column.name for column in index.columns] == ["result_id"]
    assert str(index.dialect_options["postgresql"]["where"]) == "result_id IS NOT NULL"


def test_result_inbox_result_id_is_nullable_and_received_at_uses_the_database_clock() -> None:
    table = Base.metadata.tables["result_inbox"]
    assert table.c.result_id.nullable is True  # R1-Q1: non-NULL is enforced later by ingress, not by DDL
    assert str(table.c.received_at.server_default.arg) == "clock_timestamp()"  # D-17


def test_corrected_by_dispute_id_references_the_dispute_of_the_same_job() -> None:
    table = Base.metadata.tables["job_reputation_contributions"]
    assert table.c.corrected_by_dispute_id.nullable is True
    (foreign_key,) = [fk for fk in table.foreign_key_constraints if fk.name == "fk_job_reputation_contributions_dispute"]
    assert [element.target_fullname for element in foreign_key.elements] == ["disputes.job_id", "disputes.id"]


def test_dispute_filing_time_uses_the_database_clock_and_status_starts_open() -> None:
    table = Base.metadata.tables["disputes"]
    assert str(table.c.filed_at.server_default.arg) == "clock_timestamp()"
    assert str(table.c.status.server_default.arg) == "'OPEN'"
    assert table.c.decision.nullable is True and table.c.next_retry_at.nullable is True
