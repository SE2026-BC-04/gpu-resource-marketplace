"""Phase 2B rollout readiness probe (P2B-MIG-05): fail-closed behaviour that needs no database."""

from __future__ import annotations

import asyncio
import hashlib
import re
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import event

from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.config import Settings
from gpu_marketplace.common.rollout_readiness import (
    PHASE2_ROLLOUT_REVISION,
    ProbeBudgets,
    Problem,
    ProblemCode,
    RolloutReadiness,
    create_probe_engine,
    probe_phase2_rollout,
)
from gpu_marketplace.manager.composition import ManagerRuntimeComposition
from gpu_marketplace.manager.service import ManagerStartupProbeError, run_manager
from gpu_marketplace.manager.supervisor import ManagerGroup, ManagerGroupContext
from gpu_marketplace.common.uow_cleanup import CleanupDisposition, CleanupEvidence, UowCleanupReport
from gpu_marketplace.repositories.phase2_readiness import PostgresPhase2ReadinessOperation, RolloutNotReady

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FAKE_SECRET = "not-a-real-password"
# Port 1 on loopback: nothing listens there.
UNREACHABLE_URL = f"postgresql+psycopg://probe_user:{FAKE_SECRET}@127.0.0.1:1/probe_database"
# Explicit test values; production budgets are not decided (PENDING_PARAMS).
BUDGETS = ProbeBudgets(
    connect_timeout_seconds=2, pool_timeout_seconds=2, statement_timeout_ms=5_000, lock_timeout_ms=2_000
)
FUNCTION_BODY = re.compile(r"CREATE FUNCTION (?:public\.)?(fn_\w+)\(\).*?AS \$(\w+)\$(.*?)\$\2\$", re.DOTALL)


def repository_script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(BACKEND_ROOT / "alembic.ini")))


def reviewed_function_bodies() -> dict[str, str]:
    """Function bodies as the reviewed migration files define them, never as a database reports them."""
    bodies: dict[str, str] = {}
    for path in sorted((BACKEND_ROOT / "migrations" / "versions").glob("*.py")):
        for name, _, body in FUNCTION_BODY.findall(path.read_text(encoding="utf-8")):
            assert name not in bodies, f"{name} is defined twice; the pinned fingerprint needs a review"
            assert "\\" not in body, f"{name} holds a backslash; source text and installed body may differ"
            bodies[name] = body
    bodies.update(rendered_fence_bodies())
    return bodies


def rendered_fence_bodies() -> dict[str, str]:
    """Revisions 0010, 0013, 0014 and 0015 render functions and replace earlier bodies: render the reviewed source."""
    script = repository_script()
    fence = script.get_revision("0010_settlement_fence").module
    statements = [fence._guard_function(name, declare, body) for name, declare, body in fence.FUNCTIONS]
    statements.append(fence.jobs_delete_function(script, fenced=True).replace("CREATE OR REPLACE", "CREATE", 1))
    bodies = {name: body for statement in statements for name, _, body in FUNCTION_BODY.findall(statement)}
    hold = script.get_revision("0013_worker_security_hold").module
    replaced = hold.jobs_delete_function(script, held=True).replace("CREATE OR REPLACE", "CREATE", 1)
    bodies.update({name: body for name, _, body in FUNCTION_BODY.findall(replaced)})
    recovery = script.get_revision("0014_gate_b_recovery").module
    guard = recovery.guard_function(fence, restore=False).replace("CREATE OR REPLACE", "CREATE", 1)
    bodies.update({name: body for name, _, body in FUNCTION_BODY.findall(guard)})
    purge = script.get_revision("0015_job_purge").module
    for statement in (purge.jobs_delete_function(script, purge=True), purge.LISTING_GUARD):
        rendered = statement.replace("CREATE OR REPLACE", "CREATE", 1)
        bodies.update({name: body for name, _, body in FUNCTION_BODY.findall(rendered)})
    return bodies


def test_the_probe_keeps_the_phase2_pin_and_accepts_only_the_approved_descendant() -> None:
    script = repository_script()
    assert PHASE2_ROLLOUT_REVISION == "0015_job_purge"
    assert readiness.APPROVED_DESCENDANT_REVISIONS == (
        "0016_dispute_schema",
        "0017_admin_aggregate_grants",
        "0018_signed_result_read_grants",
        "0019_storage_schema",
        "0020_chain_index_schema",
        "0021_wallet_binding_schema",
        "0022_chain_relay_schema",
        "0023_escrow_intent_schema",
        "0024_listing_versions",
        "0025_provider_registrations",
        "0026_b_admit_admission",
        "0027_settlement_obligation",
        "0028_dispute_authority",
        "0029_provider_quarantine_guard",
        "0030_c_faucet_store",
        "0031_dispute_evidence_version",
    )
    assert script.get_heads() == ["0031_dispute_evidence_version"]
    graph = readiness.load_rollout_graph(script)
    assert graph is not None
    dispute = script.get_revision("0016_dispute_schema").module.RUNTIME_GRANTS
    admin = script.get_revision("0017_admin_aggregate_grants").module.RUNTIME_GRANTS
    receipt = script.get_revision("0018_signed_result_read_grants").module.RUNTIME_GRANTS
    storage = script.get_revision("0019_storage_schema").module.RUNTIME_GRANTS
    chain_index = script.get_revision("0020_chain_index_schema").module.RUNTIME_GRANTS
    wallet = script.get_revision("0021_wallet_binding_schema").module.RUNTIME_GRANTS
    relay = script.get_revision("0022_chain_relay_schema").module.RUNTIME_GRANTS
    intent = script.get_revision("0023_escrow_intent_schema").module.RUNTIME_GRANTS
    listing = script.get_revision("0024_listing_versions").module.RUNTIME_GRANTS
    provider = script.get_revision("0025_provider_registrations").module.RUNTIME_GRANTS
    admission = script.get_revision("0026_b_admit_admission").module.RUNTIME_GRANTS
    assert admission == ()
    settlement = script.get_revision("0027_settlement_obligation").module.RUNTIME_GRANTS
    authority = script.get_revision("0028_dispute_authority").module.RUNTIME_GRANTS
    quarantine = script.get_revision("0029_provider_quarantine_guard").module.RUNTIME_GRANTS
    faucet = script.get_revision("0030_c_faucet_store").module.RUNTIME_GRANTS
    evidence = script.get_revision("0031_dispute_evidence_version").module.RUNTIME_GRANTS
    assert graph.descendants == {
        "0016_dispute_schema": dispute,
        "0017_admin_aggregate_grants": dispute + admin,
        "0018_signed_result_read_grants": dispute + admin + receipt,
        "0019_storage_schema": dispute + admin + receipt + storage,
        "0020_chain_index_schema": dispute + admin + receipt + storage + chain_index,
        "0021_wallet_binding_schema": dispute + admin + receipt + storage + chain_index + wallet,
        "0022_chain_relay_schema": dispute + admin + receipt + storage + chain_index + wallet + relay,
        "0023_escrow_intent_schema": dispute + admin + receipt + storage + chain_index + wallet + relay + intent,
        "0024_listing_versions": dispute + admin + receipt + storage + chain_index + wallet + relay + intent + listing,
        "0025_provider_registrations": dispute + admin + receipt + storage + chain_index + wallet + relay + intent + listing + provider,
        "0026_b_admit_admission": dispute + admin + receipt + storage + chain_index + wallet + relay + intent + listing
        + provider + admission,
        "0027_settlement_obligation": dispute + admin + receipt + storage + chain_index + wallet + relay + intent + listing
        + provider + admission + settlement,
        "0028_dispute_authority": dispute
        + admin
        + receipt
        + storage
        + chain_index
        + wallet
        + relay
        + intent
        + listing
        + provider
        + admission
        + settlement
        + authority,
        "0029_provider_quarantine_guard": dispute + admin + receipt + storage + chain_index + wallet + relay + intent
        + listing + provider + admission + settlement + authority + quarantine,
        "0030_c_faucet_store": dispute + admin + receipt + storage + chain_index + wallet + relay + intent
        + listing + provider + admission + settlement + authority + quarantine + faucet,
        "0031_dispute_evidence_version": dispute + admin + receipt + storage + chain_index + wallet + relay + intent
        + listing + provider + admission + settlement + authority + quarantine + faucet + evidence,
    }
    assert script.get_revision("0016_dispute_schema").down_revision == PHASE2_ROLLOUT_REVISION


def test_a_head_that_is_not_approved_by_name_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(readiness, "APPROVED_DESCENDANT_REVISIONS", ())

    assert readiness.load_rollout_graph(repository_script()) is None


def test_the_privilege_delta_is_read_from_the_last_revision_that_names_runtime_grants() -> None:
    script = repository_script()
    named = [
        revision.revision
        for revision in script.walk_revisions()  # head first
        if hasattr(revision.module, "METADATA_GRANTS")
    ]

    assert named[0] == readiness.GRANT_DELTA_REVISION == "0013_worker_security_hold"
    graph = readiness.load_rollout_graph(script)
    assert graph is not None
    assert graph.delta == script.get_revision(readiness.GRANT_DELTA_REVISION).module.METADATA_GRANTS


def test_every_pinned_fingerprint_matches_the_reviewed_migration_definition() -> None:
    bodies = reviewed_function_bodies()

    assert set(readiness.GUARD_FINGERPRINTS) == {guard[2] for guard in readiness.GUARDS}
    assert len(readiness.GUARDS) == 16
    for function, fingerprint in readiness.GUARD_FINGERPRINTS.items():
        assert fingerprint == hashlib.sha256(bodies[function].encode("utf-8")).hexdigest(), function


def test_the_listing_version_fingerprints_match_the_reviewed_migrations() -> None:
    script = repository_script()
    listing = script.get_revision("0024_listing_versions").module
    intent = script.get_revision("0023_escrow_intent_schema").module
    bodies = {
        "fn_gpu_listings_versions": listing.VERSIONS_BODY,
        "fn_escrow_intents_guard_listing": listing.FENCE_BODY,
        "fn_escrow_intents_guard_update": re.search(r"\$intent\$(.*?)\$intent\$", intent.GUARD_FUNCTION, re.DOTALL).group(1),
    }

    assert set(readiness.LISTING_VERSION_FINGERPRINTS) == set(bodies)
    for name, body in bodies.items():
        assert "\\" not in body, name
        assert readiness.LISTING_VERSION_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name
    # the SQL the migration runs carries exactly those bodies
    for statement, (name, tag) in zip(
        listing.FUNCTION_SQL, (("fn_gpu_listings_versions", "versions"), ("fn_escrow_intents_guard_listing", "fence")), strict=True
    ):
        assert re.search(rf"\${tag}\$(.*?)\${tag}\$", statement, re.DOTALL).group(1) == bodies[name]
    assert {guard[2] for guard in readiness.LISTING_VERSION_GUARDS + readiness.QUOTE_GUARDS} == set(bodies)


def test_the_provider_registration_fingerprints_match_the_reviewed_migration() -> None:
    provider = repository_script().get_revision("0025_provider_registrations").module
    bodies = {
        "fn_provider_registrations_guard": provider.PROVIDER_BODY,
        "fn_indexer_stream_verifications_guard": provider.EVIDENCE_BODY,
        "fn_indexer_checkpoints_fence": provider.FENCE_BODY,
        # the guard of 0020 is listed because the fence trigger shares its table; its body is the one 0020 created
        "fn_indexer_checkpoints_guard": re.search(
            r"\$chain\$(.*?)\$chain\$",
            next(
                statement
                for statement in repository_script().get_revision("0020_chain_index_schema").module.FUNCTIONS
                if "CREATE FUNCTION public.fn_indexer_checkpoints_guard()" in statement
            ),
            re.DOTALL,
        ).group(1),
    }

    assert set(readiness.PROVIDER_FINGERPRINTS) == set(bodies)
    for name, body in bodies.items():
        assert "\\" not in body, name
        assert readiness.PROVIDER_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name
    for statement, (name, tag) in zip(
        provider.FUNCTION_SQL,
        (
            ("fn_provider_registrations_guard", "provider"),
            ("fn_indexer_stream_verifications_guard", "evidence"),
            ("fn_indexer_checkpoints_fence", "fence"),
        ),
        strict=True,
    ):
        assert re.search(rf"\${tag}\$(.*?)\${tag}\$", statement, re.DOTALL).group(1) == bodies[name]
    assert {guard[2] for guard in readiness.PROVIDER_GUARDS} == set(bodies)
    assert provider.APPROVED_HEADS == ("0025_provider_registrations", "0026_b_admit_admission", "0027_settlement_obligation", "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")


def test_the_dispute_authority_fingerprints_match_the_reviewed_migration() -> None:
    authority = repository_script().get_revision("0028_dispute_authority").module
    bodies = {name: body for name, (_, body) in authority.BODIES.items()}

    assert set(readiness.AUTHORITY_FINGERPRINTS) == set(bodies) == set(authority.FUNCTIONS)
    for name, body in bodies.items():
        assert "\\" not in body, name
        assert readiness.AUTHORITY_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name
    # the SQL the migration runs carries exactly those bodies
    for statement, (name, (tag, _)) in zip(authority.FUNCTION_SQL, authority.BODIES.items(), strict=True):
        assert re.search(rf"\${tag}\$(.*?)\${tag}\$", statement, re.DOTALL).group(1) == bodies[name]
    # the four triggers the migration creates are exactly the four the probe expects
    expected = {(table, trigger, function) for table, trigger, function, _ in authority.GUARD_DEFINITIONS}
    pinned = {(guard[0], guard[1], guard[2]) for guard in readiness.AUTHORITY_GUARDS + readiness.AUTHORITY_DISPUTE_GUARDS}
    assert expected == pinned


def test_the_quarantine_guard_fingerprint_is_the_0025_body_with_the_one_added_condition() -> None:
    script = repository_script()
    provider = script.get_revision("0025_provider_registrations").module
    quarantine = script.get_revision("0029_provider_quarantine_guard").module
    body = quarantine.new_body(provider.PROVIDER_BODY)

    assert set(readiness.PROVIDER_QUARANTINE_FINGERPRINTS) == {"fn_provider_registrations_guard"}
    assert (
        readiness.PROVIDER_QUARANTINE_FINGERPRINTS["fn_provider_registrations_guard"]
        == hashlib.sha256(body.encode("utf-8")).hexdigest()
    )
    # the 0025 pin is unchanged, so a database at 0025 and one at 0029 are told apart
    assert (
        readiness.PROVIDER_FINGERPRINTS["fn_provider_registrations_guard"]
        == hashlib.sha256(provider.PROVIDER_BODY.encode("utf-8")).hexdigest()
    )
    assert body != provider.PROVIDER_BODY and body.count("a.quarantine_reason IS NULL") == 1
    assert body.replace("\n                    AND a.quarantine_reason IS NULL", "") == provider.PROVIDER_BODY
    assert quarantine.RUNTIME_GRANTS == (("gpm_manager_rw", "SELECT", "chain_actions", ("quarantine_reason",)),)
    assert quarantine.down_revision == "0028_dispute_authority"
    assert quarantine.APPROVED_HEADS == ("0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")


def test_the_pinned_recovery_function_fingerprints_match_the_reviewed_migration() -> None:
    recovery = repository_script().get_revision("0014_gate_b_recovery").module
    rendered = {
        name: re.search(r"\$recovery\$(.*?)\$recovery\$", recovery.function_sql(name, arguments, body), re.DOTALL).group(1)
        for name, arguments, body in (
            (recovery.APPROVE, recovery.APPROVE_ARGS, recovery.APPROVE_BODY),
            (recovery.APPLY, recovery.APPLY_ARGS, recovery.APPLY_BODY),
        )
    }

    assert set(readiness.RECOVERY_FUNCTION_FINGERPRINTS) == set(rendered)
    for name, body in rendered.items():
        assert "\\" not in body, name
        assert readiness.RECOVERY_FUNCTION_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name


@pytest.mark.parametrize("field", ("connect_timeout_seconds", "pool_timeout_seconds", "statement_timeout_ms", "lock_timeout_ms"))
@pytest.mark.parametrize("value", (0, -1, None, 1.5, True, 10**9))
def test_every_budget_must_be_an_explicit_bounded_integer(field: str, value: object) -> None:
    values = {
        "connect_timeout_seconds": 2,
        "pool_timeout_seconds": 2,
        "statement_timeout_ms": 5_000,
        "lock_timeout_ms": 2_000,
        field: value,
    }

    with pytest.raises(ValueError, match=field):
        ProbeBudgets(**values)


def test_budgets_have_no_default_values() -> None:
    with pytest.raises(TypeError):
        ProbeBudgets()  # type: ignore[call-arg]


def test_only_a_report_without_problems_is_ready() -> None:
    assert RolloutReadiness(()).ready
    assert not RolloutReadiness((Problem(ProblemCode.TABLE_MISSING, "jobs"),)).ready
    assert not RolloutReadiness((), omitted=1).ready


def test_a_long_list_of_problems_is_truncated_explicitly() -> None:
    found = [Problem(ProblemCode.TABLE_MISSING, f"t{number}") for number in range(readiness.MAX_PROBLEMS + 7)]

    report = RolloutReadiness.of(found)

    assert report.problems == tuple(found[: readiness.MAX_PROBLEMS])
    assert report.omitted == 7
    assert report.describe()[-1] == "and 7 more"


def test_an_unreachable_database_blocks_without_leaking_the_connection_string() -> None:
    engine = create_probe_engine(UNREACHABLE_URL, BUDGETS)
    try:
        report = probe_phase2_rollout(engine, repository_script(), BUDGETS)
    finally:
        engine.dispose()

    assert report.problems == (Problem(ProblemCode.CONNECT_FAILED),)
    rendered = " ".join(report.describe()) + repr(report)
    for secret in (FAKE_SECRET, "probe_user", "probe_database", "127.0.0.1"):
        assert secret not in rendered


@pytest.mark.parametrize("versions", ((), ("0007_phase2b_r2_grants",)), ids=("empty", "older-head"))
def test_a_script_directory_without_the_expected_head_blocks_before_connecting(
    tmp_path: Path, versions: tuple[str, ...]
) -> None:
    (tmp_path / "versions").mkdir()
    for revision in versions:
        (tmp_path / "versions" / f"{revision}.py").write_text(
            f"revision = {revision!r}\ndown_revision = None\n", encoding="utf-8"
        )
    engine = create_probe_engine(UNREACHABLE_URL, BUDGETS)
    connects: list[bool] = []
    event.listen(engine, "do_connect", lambda *_: connects.append(True))
    try:
        report = probe_phase2_rollout(engine, ScriptDirectory(str(tmp_path)), BUDGETS)
    finally:
        engine.dispose()

    assert report.problems == (Problem(ProblemCode.MIGRATION_GRAPH),)
    assert connects == []


def test_a_blocked_phase2_composition_probe_keeps_the_manager_from_starting() -> None:
    """A real blocked Phase 2 probe stops the isolated Manager before any runner starts."""
    engine = create_probe_engine(UNREACHABLE_URL, BUDGETS)

    async def wait_for_stop(context: ManagerGroupContext) -> None:
        await context.stop_event.wait()

    class TestLifecycle:
        async def run(self, supervisor) -> None:
            await supervisor.run()

        async def cleanup_before_start(self) -> None:
            return None

    async def phase2_readiness_probe() -> None:
        report = await asyncio.to_thread(
            probe_phase2_rollout, engine, repository_script(), BUDGETS
        )
        if not report.ready:
            raise RuntimeError("PostgreSQL readiness report is blocked")

    composition = ManagerRuntimeComposition(
        isolated_test_only=True,
        group_runners={group: wait_for_stop for group in ManagerGroup},
        phase2_readiness_probe=phase2_readiness_probe,
        resource_lifecycle=TestLifecycle(),
    )

    async def scenario() -> None:
        with pytest.raises(ManagerStartupProbeError) as raised:
            # The timeout turns a probe that wrongly reports ready into a failure instead of a hang.
            await asyncio.wait_for(
                run_manager(
                    settings=Settings(_env_file=None),
                    # Phase 1 connectivity is an isolated stub; the separate Phase 2 operation above is real.
                    database_probe=lambda: True,
                    composition=composition,
                ),
                timeout=15,
            )
        assert raised.value.probe_name == "phase2_schema_acl_guard"
        assert raised.value.cause_type == "RuntimeError"

    try:
        asyncio.run(scenario())
    finally:
        engine.dispose()


def test_the_readiness_operation_never_connects_for_a_wrong_graph_and_says_it_acquired_nothing(
    tmp_path: Path,
) -> None:
    (tmp_path / "versions").mkdir()
    engine = create_probe_engine(UNREACHABLE_URL, BUDGETS)
    connects: list[bool] = []
    event.listen(engine, "do_connect", lambda *_: connects.append(True))
    reports: list[UowCleanupReport] = []
    try:
        operation = PostgresPhase2ReadinessOperation(engine, ScriptDirectory(str(tmp_path)), BUDGETS)
        with pytest.raises(RolloutNotReady) as raised:
            operation(reports.append)
    finally:
        engine.dispose()

    assert raised.value.readiness.problems == (Problem(ProblemCode.MIGRATION_GRAPH),)
    assert connects == []
    assert reports == [
        UowCleanupReport(
            CleanupDisposition.NO_OWNERSHIP_ACQUIRED, frozenset({CleanupEvidence.NO_ACQUISITION})
        )
    ]


def test_an_unreachable_database_leaves_the_readiness_cleanup_unresolved_and_leaks_nothing() -> None:
    engine = create_probe_engine(UNREACHABLE_URL, BUDGETS)
    reports: list[UowCleanupReport] = []
    try:
        with pytest.raises(RolloutNotReady) as raised:
            PostgresPhase2ReadinessOperation(engine, repository_script(), BUDGETS)(reports.append)
    finally:
        engine.dispose()

    assert raised.value.readiness.problems == (Problem(ProblemCode.CONNECT_FAILED),)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    rendered = str(raised.value) + repr(raised.value) + repr(raised.value.readiness)
    assert "CONNECT_FAILED" in str(raised.value)
    for secret in (FAKE_SECRET, "probe_user", "probe_database", "127.0.0.1"):
        assert secret not in rendered
    assert reports == [UowCleanupReport(CleanupDisposition.UNRESOLVED, frozenset())]


def test_the_dispute_guard_fingerprints_are_those_of_revision_0016() -> None:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    module = ScriptDirectory.from_config(config).get_revision(readiness.DISPUTE_REVISION).module

    rendered = {name: module._guard(name, body).split("$dispute$")[1] for name, body in module.GUARD_FUNCTIONS}

    assert {n: hashlib.sha256(b.encode("utf-8")).hexdigest() for n, b in rendered.items()} == (
        readiness.DISPUTE_GUARD_FINGERPRINTS
    )
    assert {guard[2] for guard in readiness.DISPUTE_GUARDS} == set(rendered)
    assert {guard[:3] for guard in readiness.DISPUTE_GUARDS} == {trigger[:3] for trigger in module.GUARD_TRIGGERS}


def test_the_admission_fingerprints_match_the_reviewed_capability_module() -> None:
    from gpu_marketplace.common import admission_capability as capability

    def body(block: str, tag: str) -> str:
        return re.search(rf"\${tag}\$(.*?)\${tag}\$", block, re.DOTALL).group(1)

    bodies = {
        "fn_escrow_intents_guard_decision": body(capability.DECISION_GUARD, "decision"),
        "fn_escrow_intents_admitted_consistency": body(capability.ADMITTED_CONSISTENCY, "consistency"),
        "fn_jobs_funded_consistency": body(capability.FUNDED_JOB_CONSISTENCY, "funded"),
    }
    assert set(readiness.ADMISSION_FINGERPRINTS) == set(bodies)
    for name, text_ in bodies.items():
        assert readiness.ADMISSION_FINGERPRINTS[name] == hashlib.sha256(text_.encode("utf-8")).hexdigest(), name
    decisions = {
        "fn_admit_intent": body(capability.ADMIT_FUNCTION, "admit"),
        "fn_abort_intent": body(capability.ABORT_FUNCTION, "abort"),
    }
    for name, text_ in decisions.items():
        assert readiness.ADMISSION_FUNCTIONS[name][0] == hashlib.sha256(text_.encode("utf-8")).hexdigest(), name
    assert {guard[2] for guard in readiness.ADMISSION_GUARDS} == set(bodies)
    migration = repository_script().get_revision("0026_b_admit_admission").module
    assert migration.down_revision == "0025_provider_registrations" and migration.RUNTIME_GRANTS == ()


def test_the_settlement_fingerprints_match_the_reviewed_migration() -> None:
    migration = repository_script().get_revision("0027_settlement_obligation").module
    body = re.search(r"\$settle\$(.*?)\$settle\$", migration.FUNCTION_SQL, re.DOTALL).group(1)
    assert readiness.SETTLEMENT_BACKSTOP_FINGERPRINT == hashlib.sha256(body.encode("utf-8")).hexdigest()
    assert migration.down_revision == "0026_b_admit_admission"
    assert migration.APPROVED_HEADS == (migration.revision, "0028_dispute_authority", "0029_provider_quarantine_guard", "0030_c_faucet_store", "0031_dispute_evidence_version")
    assert (readiness.SETTLEMENT_FUNCTION_NAME, readiness.SETTLEMENT_TRIGGER_NAME, readiness.SETTLEMENT_POLICY_NAME) == (
        migration.FUNCTION, migration.TRIGGER, migration.POLICY,
    )
    assert readiness.SETTLEMENT_INDEX_NAME == migration.INDEX and readiness.SETTLEMENT_REVISION == migration.revision
    assert set(readiness.SETTLEMENT_INPUTS) == {migration.BOUND_FUNCTION, migration.BIND_DIGEST_FUNCTION}


def test_the_faucet_guard_fingerprints_match_the_reviewed_migration() -> None:
    migration = repository_script().get_revision("0030_c_faucet_store").module
    bodies = {
        "fn_faucet_claims_guard": re.search(r"\$faucet\$(.*?)\$faucet\$", migration.FUNCTION_SQL[0], re.DOTALL).group(1),
        "fn_chain_actions_mint_claim_reserved": re.search(r"\$orphan\$(.*?)\$orphan\$", migration.FUNCTION_SQL[1], re.DOTALL).group(1),
    }

    assert set(readiness.FAUCET_FINGERPRINTS) == set(bodies)
    for name, body in bodies.items():
        assert readiness.FAUCET_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name
    assert {guard[2] for guard in readiness.FAUCET_GUARDS} == set(bodies)


def test_the_evidence_guard_fingerprints_match_the_reviewed_migration() -> None:
    migration = repository_script().get_revision("0031_dispute_evidence_version").module
    bodies = {
        "fn_simulation_references_evidence_guard": re.search(r"\$evref\$(.*?)\$evref\$", migration.FUNCTION_SQL[0], re.DOTALL).group(1),
        "fn_signed_results_evidence_guard": re.search(r"\$evres\$(.*?)\$evres\$", migration.FUNCTION_SQL[1], re.DOTALL).group(1),
    }

    assert set(readiness.EVIDENCE_FINGERPRINTS) == set(bodies) == set(migration.FUNCTIONS)
    for name, body in bodies.items():
        assert readiness.EVIDENCE_FINGERPRINTS[name] == hashlib.sha256(body.encode("utf-8")).hexdigest(), name
    assert {guard[2] for guard in readiness.EVIDENCE_GUARDS} == set(bodies)
    assert {(guard[0], guard[1]) for guard in readiness.EVIDENCE_GUARDS} == set(migration.TRIGGERS)
    assert readiness.EVIDENCE_REVISION == migration.revision
    assert migration.APPROVED_HEADS == (migration.revision,)
    assert readiness.APPROVED_DESCENDANT_REVISIONS[-1] == migration.revision
