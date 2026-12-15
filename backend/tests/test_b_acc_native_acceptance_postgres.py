"""B-ACC native acceptance on real PostgreSQL 16 for modules that are already merged on ``main``.

Scope of this file (see ``docs/development/handoffs/phase3/TV2_B_ACC_NATIVE_ACCEPTANCE.md``):

* the one merged revision that had no native migration, grant or constraint test of its own,
  ``0023_escrow_intent_schema`` (``escrow_intents`` and ``storage_attachment_pins``);
* the server version the acceptance evidence is allowed to claim;
* explicit skips for acceptance that needs a module which has not landed.

Sources: ``TV2_B_FIN_SCHEMA_INTERFACE.md`` section 2.2.1 ("As implemented by 0023") and the FIN-01, FIN-02 and FIN-03
oracles of its section 7 (all tables: downgrade with a row refuses and changes nothing; the grant matrix holds for every
login, inherited membership and ``PUBLIC`` included; fraction, NaN, zero and 2^256 are refused, never rounded).
Nothing here is a new rule: each expectation is the interface document or the migration's own stated contract.

Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are NOT_RUN, never PASS.
A skip below names the missing delivery and is also NOT_RUN.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from test_admin_aggregate_grants_postgres import API_GROUP, API_LOGIN, OTHER_ROLES, run_as_api
from test_key_provisioning_role_postgres import privileges
from test_rollout_readiness_postgres import (  # noqa: F401 - owner and logins are fixtures
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
)
from test_schema_constraints import add_user, new_id, violated
from test_storage_schema_postgres import add_object

REVISION = "0023_escrow_intent_schema"
PARENT = "0022_chain_relay_schema"
TABLES = ("escrow_intents", "storage_attachment_pins")
GUARD = "trg_escrow_intents_guard_update"
DENIED = "42501"

REQUEST = (
    "intent_id client_id request_key listing_id requested_gpu_count duration_seconds attachment_object_id"
    " created_at admit_by"
).split()
QUOTE = (
    "quote_committed_at request_sha256 price_per_gpu_second_base_units price_version listing_version chain_id contract"
    " deployment_id escrow_id payer payee amount expires_at provider_ref provider_version payer_binding_id"
    " payer_binding_version"
).split()
SIGNATURE = ["signature", "quote_published_at"]
DECISION = ["state", "decided_at", "job_id"]
PIN = "intent_id object_id content_version sha256 size_bytes".split()

QUOTE_VALUES: dict[str, object] = {
    "request_sha256": b"\x11" * 32,
    "price_per_gpu_second_base_units": Decimal(5),
    "price_version": 1,
    "listing_version": 1,
    "chain_id": 31337,
    "contract": b"\x22" * 20,
    "deployment_id": b"\x33" * 32,
    "escrow_id": b"\x44" * 32,
    "payer": b"\x55" * 20,
    "payee": b"\x66" * 20,
    "amount": Decimal(10),
    "expires_at": 1_900_000_000,
    "provider_ref": b"\x77" * 32,
    "provider_version": 1,
    "payer_binding_version": 1,
}
UINT256_MAX = 2**256 - 1


@pytest.fixture
def migrated(owner: Engine, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


def add_intent(connection, client_id: str, **overrides: object) -> str:  # noqa: ANN001
    values: dict[str, object] = {
        "intent_id": new_id(),
        "client_id": client_id,
        "request_key": f"key-{new_id()}",
        "listing_id": new_id(),
        "gpus": 1,
        "seconds": 60,
    } | overrides
    connection.execute(
        text(
            "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
            " duration_seconds, created_at, admit_by) VALUES (:intent_id, :client_id, :request_key, :listing_id,"
            " :gpus, :seconds, now(), now() + interval '1 hour')"
        ),
        values,
    )
    return values["intent_id"]  # type: ignore[return-value]


def quote_statement(columns: list[str]) -> str:
    assignments = ["quote_committed_at = now()"] + [
        f"{column} = :{column}" for column in columns if column in QUOTE_VALUES or column == "payer_binding_id"
    ]
    return f"UPDATE escrow_intents SET {', '.join(assignments)} WHERE intent_id = :intent_id"


def quote_params(intent_id: str, **overrides: object) -> dict[str, object]:
    return {"intent_id": intent_id, "payer_binding_id": new_id()} | QUOTE_VALUES | overrides


FULL_QUOTE = quote_statement(QUOTE)


def commit_quote(connection, intent_id: str, **overrides: object) -> None:  # noqa: ANN001
    connection.execute(text(FULL_QUOTE), quote_params(intent_id, **overrides))


def run_as(logins: Logins, login: str, statement: str) -> None:  # noqa: F811
    with logins.engine(login).connect() as connection:
        connection.execute(text(statement)).close()
        connection.rollback()


# --- environment: the version the evidence may claim ----------------------------------


def test_bacc_the_disposable_cluster_is_postgresql_16(db_engine: Engine) -> None:
    """B-ACC is defined as native PostgreSQL 16 (Phase 3 tracker, B-ACC row; AGENTS.md stack)."""
    with db_engine.connect() as connection:
        number = connection.execute(text("SELECT current_setting('server_version_num')::integer")).scalar_one()

    assert number // 10000 == 16, f"server_version_num={number}: evidence from another major version is not B-ACC"


# --- FIN-01: upgrade, refusing downgrade, repeatable ----------------------------------


def test_fin01_0023_downgrade_refuses_data_changes_nothing_then_removes_everything(
    owner: Engine, alembic_config: Config  # noqa: F811
) -> None:
    command.upgrade(alembic_config, PARENT)
    before = privileges(owner, API_GROUP)
    command.upgrade(alembic_config, REVISION)
    with owner.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))

    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)

    with owner.connect() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
        assert set(TABLES) <= present
        assert connection.execute(text("SELECT count(*) FROM escrow_intents")).scalar_one() == 1
    with owner.begin() as connection:
        connection.execute(text("DELETE FROM escrow_intents WHERE intent_id = :id"), {"id": intent_id})

    command.downgrade(alembic_config, PARENT)

    with owner.connect() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
        functions = connection.execute(
            text("SELECT count(*) FROM pg_proc WHERE proname = 'fn_escrow_intents_guard_update'")
        ).scalar_one()
    assert not set(TABLES) & present
    assert functions == 0
    assert privileges(owner, API_GROUP) == before

    command.upgrade(alembic_config, REVISION)
    with owner.connect() as connection:
        present = set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars())
    assert set(TABLES) <= present


def test_fin01_a_pin_row_also_blocks_the_downgrade(migrated: Engine, alembic_config: Config) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        intent_id = add_intent(connection, client)
        object_id = add_object(connection, client)
        connection.execute(
            text(
                "INSERT INTO storage_attachment_pins (intent_id, object_id, content_version, sha256, size_bytes)"
                " VALUES (:intent, :object, 'v1', :sha, 10)"
            ),
            {"intent": intent_id, "object": object_id, "sha": "a" * 64},
        )

    with pytest.raises(RuntimeError):
        command.downgrade(alembic_config, PARENT)

    with migrated.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM storage_attachment_pins")).scalar_one() == 1


# --- FIN-02: the grant matrix for every login, membership and PUBLIC ------------------


def test_fin02_the_api_holds_exactly_the_listed_columns_and_nobody_else_holds_anything(migrated: Engine) -> None:
    with migrated.connect() as connection:
        columns = {
            table: set(
                connection.execute(
                    text("SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :t"),
                    {"t": table},
                ).scalars()
            )
            for table in TABLES
        }
    assert columns["escrow_intents"] == set(REQUEST + QUOTE + SIGNATURE + DECISION), "a column has no grant decision"
    assert columns["storage_attachment_pins"] == set(PIN + ["pinned_at"]), "a column has no grant decision"

    expected = {("SELECT", "escrow_intents", column) for column in columns["escrow_intents"]}
    expected |= {("INSERT", "escrow_intents", column) for column in REQUEST}
    expected |= {("UPDATE", "escrow_intents", column) for column in QUOTE + SIGNATURE}
    expected |= {("SELECT", "storage_attachment_pins", column) for column in columns["storage_attachment_pins"]}
    expected |= {("INSERT", "storage_attachment_pins", column) for column in PIN}

    def held(role: str) -> set[tuple[str, str, str]]:
        return {item for item in privileges(migrated, role) if item[1] in TABLES}

    assert held(API_GROUP) == expected
    assert held(API_LOGIN) == expected
    for role in OTHER_ROLES:
        assert held(role) == set(), role


def test_fin02_no_login_holds_delete_truncate_or_trigger_and_public_holds_nothing(migrated: Engine) -> None:
    with migrated.connect() as connection:
        for role in (API_GROUP, API_LOGIN, *OTHER_ROLES):
            for table in TABLES:
                for privilege in ("DELETE", "TRUNCATE", "TRIGGER"):
                    granted = connection.execute(
                        text("SELECT has_table_privilege(CAST(:role AS name), CAST(:table AS regclass), :privilege)"),
                        {"role": role, "table": f"public.{table}", "privilege": privilege},
                    ).scalar_one()
                    assert granted is False, f"{role} holds {privilege} on {table}"
        relation_public = connection.execute(
            text(
                "SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a "
                "WHERE c.oid = ANY(ARRAY['public.escrow_intents'::regclass, 'public.storage_attachment_pins'::regclass]) "
                "AND a.grantee = 0"
            )
        ).scalar_one()
        column_public = connection.execute(
            text(
                "SELECT count(*) FROM pg_attribute t CROSS JOIN LATERAL aclexplode(t.attacl) a "
                "WHERE t.attrelid = ANY(ARRAY['public.escrow_intents'::regclass, 'public.storage_attachment_pins'::regclass]) "
                "AND t.attacl IS NOT NULL AND a.grantee = 0"
            )
        ).scalar_one()
        function_public = connection.execute(
            text(
                "SELECT count(*) FROM pg_proc p CROSS JOIN LATERAL "
                "aclexplode(COALESCE(p.proacl, acldefault('f', p.proowner))) a "
                "WHERE p.proname = 'fn_escrow_intents_guard_update' AND a.grantee = 0"
            )
        ).scalar_one()
    assert (relation_public, column_public, function_public) == (0, 0, 0)


@pytest.mark.parametrize(
    "statement",
    (
        "DELETE FROM escrow_intents",
        "DELETE FROM storage_attachment_pins",
        "TRUNCATE escrow_intents",
        "UPDATE escrow_intents SET state = state",
        "UPDATE escrow_intents SET decided_at = now()",
        "UPDATE escrow_intents SET job_id = gen_random_uuid()",
        "UPDATE escrow_intents SET client_id = client_id",
        "UPDATE escrow_intents SET request_key = request_key",
        "UPDATE escrow_intents SET admit_by = admit_by",
        "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
        " duration_seconds, created_at, admit_by, state) VALUES (gen_random_uuid(), gen_random_uuid(), 'k',"
        " gen_random_uuid(), 1, 1, now(), now() + interval '1 hour', 'ADMITTED')",
        "UPDATE storage_attachment_pins SET size_bytes = size_bytes",
        "UPDATE storage_attachment_pins SET sha256 = sha256",
    ),
)
def test_fin02_the_api_login_cannot_decide_delete_or_rewrite(
    migrated: Engine, logins: Logins, statement: str  # noqa: F811
) -> None:
    with pytest.raises(DBAPIError) as refused:
        run_as_api(logins, statement)

    assert getattr(refused.value.orig, "sqlstate", None) == DENIED


@pytest.mark.parametrize(
    "statement",
    (
        "SELECT intent_id FROM escrow_intents",
        "SELECT intent_id FROM storage_attachment_pins",
        "INSERT INTO storage_attachment_pins (intent_id, object_id, content_version, sha256, size_bytes)"
        " VALUES (gen_random_uuid(), gen_random_uuid(), 'v', repeat('a', 64), 1)",
        "UPDATE escrow_intents SET signature = NULL",
        "DELETE FROM escrow_intents",
    ),
)
def test_fin02_the_manager_login_has_no_access_until_its_consumer_names_it(
    migrated: Engine, logins: Logins, statement: str  # noqa: F811
) -> None:
    with pytest.raises(DBAPIError) as refused:
        run_as(logins, MANAGER_LOGIN, statement)

    assert getattr(refused.value.orig, "sqlstate", None) == DENIED


# --- FIN-03: exact integers and fixed-length byte values ------------------------------


def test_fin03_the_largest_uint256_amount_is_stored_exactly(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        commit_quote(
            connection,
            intent_id,
            amount=Decimal(UINT256_MAX),
            price_per_gpu_second_base_units=Decimal(UINT256_MAX),
            chain_id=0,
        )
        stored = connection.execute(
            text("SELECT amount = CAST(:max AS numeric) AND chain_id = 0 FROM escrow_intents WHERE intent_id = :id"),
            {"max": str(UINT256_MAX), "id": intent_id},
        ).scalar_one()
    assert stored is True


@pytest.mark.parametrize(
    "overrides",
    (
        {"amount": Decimal(0)},
        {"amount": Decimal(UINT256_MAX + 1)},
        {"amount": Decimal("1.5")},
        {"amount": Decimal("NaN")},
        {"price_per_gpu_second_base_units": Decimal(0)},
        {"price_per_gpu_second_base_units": Decimal(UINT256_MAX + 1)},
        {"price_per_gpu_second_base_units": Decimal("0.5")},
        {"contract": b"\x22" * 19},
        {"contract": b"\x22" * 21},
        {"contract": b"\x00" * 20},
        {"payer": b"\x55" * 19},
        {"payer": b"\x00" * 20},
        {"payee": b"\x66" * 21},
        {"payee": b"\x00" * 20},
        {"deployment_id": b"\x00" * 32},
        {"escrow_id": b"\x44" * 31},
        {"escrow_id": b"\x00" * 32},
        {"provider_ref": b"\x00" * 32},
        {"request_sha256": b"\x11" * 31},
        {"price_version": 0},
        {"listing_version": 0},
        {"provider_version": 0},
        {"payer_binding_version": 0},
        {"chain_id": -1},
        {"expires_at": 0},
    ),
    ids=lambda overrides: "-".join(f"{key}" for key in overrides),
)
def test_fin03_a_quote_term_that_is_not_exact_is_refused_never_rounded(
    migrated: Engine, overrides: dict[str, object]
) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        constraint = violated(connection, FULL_QUOTE, **quote_params(intent_id, **overrides))

    assert constraint == "ck_escrow_intents_quote_values"


# --- schema constraints: names are the repository's error mapping ---------------------


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"gpus": 0}, "ck_escrow_intents_request"),
        ({"seconds": 0}, "ck_escrow_intents_request"),
    ),
)
def test_a_request_needs_positive_size_and_duration(migrated: Engine, overrides: dict[str, object], constraint: str) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        values = {"intent_id": new_id(), "client_id": client, "request_key": "k", "listing_id": new_id(),
                  "gpus": 1, "seconds": 60} | overrides
        statement = (
            "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
            " duration_seconds, created_at, admit_by) VALUES (:intent_id, :client_id, :request_key, :listing_id,"
            " :gpus, :seconds, now(), now() + interval '1 hour')"
        )
        assert violated(connection, statement, **values) == constraint


def test_admit_by_must_be_after_creation_and_the_client_must_exist(migrated: Engine) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        assert violated(
            connection,
            "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
            " duration_seconds, created_at, admit_by) VALUES (:id, :client, 'k', :listing, 1, 1, now(), now())",
            id=new_id(), client=client, listing=new_id(),
        ) == "ck_escrow_intents_request"
        assert violated(
            connection,
            "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
            " duration_seconds, created_at, admit_by) VALUES (:id, :client, 'k', :listing, 1, 1, now(),"
            " now() + interval '1 hour')",
            id=new_id(), client=new_id(), listing=new_id(),
        ) == "fk_escrow_intents_client"


def test_one_request_key_per_client_but_not_across_clients(migrated: Engine) -> None:
    with migrated.begin() as connection:
        first, second = add_user(connection, "CLIENT"), add_user(connection, "CLIENT")
        add_intent(connection, first, request_key="same")
        add_intent(connection, second, request_key="same")
        statement = (
            "INSERT INTO escrow_intents (intent_id, client_id, request_key, listing_id, requested_gpu_count,"
            " duration_seconds, created_at, admit_by) VALUES (:id, :client, 'same', :listing, 1, 1, now(),"
            " now() + interval '1 hour')"
        )
        assert violated(connection, statement, id=new_id(), client=first, listing=new_id()) == (
            "uq_escrow_intents_client_request_key"
        )


def test_the_quote_terms_are_all_present_or_all_absent(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        partial = quote_statement([column for column in QUOTE if column != "payer_binding_version"])
        assert violated(connection, partial, **quote_params(intent_id)) == "ck_escrow_intents_quote_together"
        assert violated(
            connection,
            "UPDATE escrow_intents SET quote_committed_at = now() WHERE intent_id = :id",
            id=intent_id,
        ) == "ck_escrow_intents_quote_together"


def test_one_escrow_id_serves_one_committed_quote(migrated: Engine) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        first, second = add_intent(connection, client), add_intent(connection, client)
        commit_quote(connection, first)
        assert violated(connection, FULL_QUOTE, **quote_params(second)) == "uq_escrow_intents_escrow"
        commit_quote(connection, second, escrow_id=b"\x45" * 32)  # another escrow is fine


@pytest.mark.parametrize(
    "overrides",
    (
        {"signature": b"\x01" * 64},
        {"signature": b"\x00" * 65},
        {"signature": None},
    ),
    ids=("short-signature", "zero-signature", "published-without-signature"),
)
def test_a_signature_is_65_nonzero_bytes_with_its_publication_time(
    migrated: Engine, overrides: dict[str, object]
) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        commit_quote(connection, intent_id)
        params = {"id": intent_id, "signature": b"\x01" * 65} | overrides
        assert violated(
            connection,
            "UPDATE escrow_intents SET signature = :signature, quote_published_at = now() WHERE intent_id = :id",
            **params,
        ) == "ck_escrow_intents_signature"


def test_a_signature_needs_a_committed_quote_and_both_signature_columns(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        assert violated(
            connection,
            "UPDATE escrow_intents SET signature = :signature, quote_published_at = now() WHERE intent_id = :id",
            id=intent_id, signature=b"\x01" * 65,
        ) == "ck_escrow_intents_signature"
        commit_quote(connection, intent_id)
        assert violated(
            connection,
            "UPDATE escrow_intents SET signature = :signature WHERE intent_id = :id",
            id=intent_id, signature=b"\x01" * 65,
        ) == "ck_escrow_intents_signature"


def test_a_decision_is_exactly_pending_admitted_or_aborted_and_one_job_is_one_intent(migrated: Engine) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        first, second = add_intent(connection, client), add_intent(connection, client)
        assert violated(
            connection,
            "UPDATE escrow_intents SET state = 'OTHER', decided_at = now() WHERE intent_id = :id",
            id=first,
        ) == "ck_escrow_intents_state"
        assert violated(
            connection, "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = now() WHERE intent_id = :id", id=first
        ) == "ck_escrow_intents_decision"
        assert violated(
            connection, "UPDATE escrow_intents SET decided_at = now() WHERE intent_id = :id", id=first
        ) == "ck_escrow_intents_decision"
        job = new_id()
        admit = "UPDATE escrow_intents SET state = 'ADMITTED', decided_at = now(), job_id = :job WHERE intent_id = :id"
        connection.execute(text(admit), {"id": first, "job": job})
        assert violated(connection, admit, id=second, job=job) == "uq_escrow_intents_job"


# --- once-only guard: identity, quote, signature and a decision never change twice ----


def test_the_request_never_changes(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        for change in ("listing_id = gen_random_uuid()", "requested_gpu_count = 2", "duration_seconds = 61",
                       "admit_by = admit_by + interval '1 minute'", "request_key = 'other'"):
            assert violated(
                connection, f"UPDATE escrow_intents SET {change} WHERE intent_id = :id", id=intent_id
            ) == GUARD, change


def test_the_quote_is_written_once_and_the_signature_once(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        commit_quote(connection, intent_id)
        for change in ("amount = amount", "amount = 11", "escrow_id = decode(repeat('45', 32), 'hex')",
                       "quote_committed_at = now() + interval '1 second'"):
            statement = f"UPDATE escrow_intents SET {change} WHERE intent_id = :id"
            if change == "amount = amount":
                connection.execute(text(statement), {"id": intent_id})  # a no-op write is not a change
            else:
                assert violated(connection, statement, id=intent_id) == GUARD, change

        connection.execute(
            text("UPDATE escrow_intents SET signature = :s, quote_published_at = now() WHERE intent_id = :id"),
            {"id": intent_id, "s": b"\x01" * 65},
        )
        assert violated(
            connection, "UPDATE escrow_intents SET signature = :s WHERE intent_id = :id", id=intent_id, s=b"\x02" * 65
        ) == GUARD
        assert violated(
            connection,
            "UPDATE escrow_intents SET quote_published_at = quote_published_at + interval '1 second'"
            " WHERE intent_id = :id",
            id=intent_id,
        ) == GUARD


def test_a_decided_row_is_frozen(migrated: Engine) -> None:
    with migrated.begin() as connection:
        intent_id = add_intent(connection, add_user(connection, "CLIENT"))
        connection.execute(
            text("UPDATE escrow_intents SET state = 'ABORTED_NO_JOB', decided_at = now() WHERE intent_id = :id"),
            {"id": intent_id},
        )
        for change in ("state = 'PENDING', decided_at = NULL", "decided_at = decided_at + interval '1 second'",
                       "state = 'ADMITTED', job_id = gen_random_uuid()"):
            assert violated(
                connection, f"UPDATE escrow_intents SET {change} WHERE intent_id = :id", id=intent_id
            ) == GUARD, change


# --- pins -----------------------------------------------------------------------------


def pin_statement() -> str:
    return (
        "INSERT INTO storage_attachment_pins (intent_id, object_id, content_version, sha256, size_bytes)"
        " VALUES (:intent, :object, :version, :sha, :size)"
    )


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"sha": "A" * 64}, "ck_storage_attachment_pins_content"),
        ({"sha": "a" * 63}, "ck_storage_attachment_pins_content"),
        ({"version": ""}, "ck_storage_attachment_pins_content"),
        ({"size": 0}, "ck_storage_attachment_pins_content"),
        ({"intent": "00000000-0000-4000-8000-000000000001"}, "fk_storage_attachment_pins_intent"),
        ({"object": "00000000-0000-4000-8000-000000000002"}, "fk_storage_attachment_pins_object"),
    ),
)
def test_a_pin_is_a_digest_of_a_stored_object_for_a_stored_intent(
    migrated: Engine, overrides: dict[str, object], constraint: str
) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        values = {"intent": add_intent(connection, client), "object": add_object(connection, client),
                  "version": "v1", "sha": "a" * 64, "size": 10} | overrides
        assert violated(connection, pin_statement(), **values) == constraint


def test_one_intent_has_one_pin_and_neither_side_of_a_pin_can_be_deleted(migrated: Engine) -> None:
    with migrated.begin() as connection:
        client = add_user(connection, "CLIENT")
        intent_id, object_id = add_intent(connection, client), add_object(connection, client)
        values = {"intent": intent_id, "object": object_id, "version": "v1", "sha": "a" * 64, "size": 10}
        connection.execute(text(pin_statement()), values)
        assert violated(connection, pin_statement(), **values) == "pk_storage_attachment_pins"
        assert violated(
            connection, "DELETE FROM escrow_intents WHERE intent_id = :id", id=intent_id
        ) == "fk_storage_attachment_pins_intent"
        assert violated(
            connection, "DELETE FROM storage_objects WHERE id = :id", id=object_id
        ) == "fk_storage_attachment_pins_object"


# --- acceptance that needs a module which has not landed: NOT_RUN, never PASS ---------

B_ADMIT = (
    "NOT_RUN: depends on B-ADMIT, which has not landed (admission transaction and its lock order against the "
    "intent row are open: TV2_B_FIN_SCHEMA_INTERFACE.md section 2.2.1)"
)


@pytest.mark.skip(reason=B_ADMIT)
def test_bacc_r03_b02_concurrent_admission_of_one_intent_creates_exactly_one_queued_job() -> None:
    """Sources: B-ACC groups R03 and B02 (tracker); AGENTS.md lock order Listing then Job, FIFO by enqueue_seq."""


@pytest.mark.skip(reason=B_ADMIT)
def test_bacc_r02_admission_of_competing_intents_never_exceeds_listing_capacity() -> None:
    """Sources: B-ACC group R02; AGENTS.md atomic capacity and true FIFO head (never SKIP LOCKED on the Job head)."""


@pytest.mark.skip(
    reason=(
        "NOT_RUN: depends on D-LIST (Listing version/price columns, revision after 0023) and B-ADMIT; "
        "gpu_listings has no listing_version or price_version yet, so no recheck can be tested"
    )
)
def test_bacc_b02_admission_rechecks_listing_and_price_versions_under_the_listing_lock() -> None:
    """Source: TV2_B_FIN_SCHEMA_INTERFACE.md section 2.2.1, version contract D2."""


@pytest.mark.skip(
    reason="NOT_RUN: depends on B-DIS (dispute filing and correction logic) and C-COMPARE; only B-DIS-SCHEMA has landed"
)
def test_bacc_r06_r07_dispute_cutoff_race_and_one_effective_correction() -> None:
    """Sources: B-ACC groups R06 and R07; AGENTS.md half-open 168h window, correction and reputation exactly once."""


@pytest.mark.skip(
    reason="NOT_RUN: depends on B-SETTLE (terminal and obligation transaction) and C-ANCHOR; neither has landed"
)
def test_bacc_r05_b06_terminal_obligations_are_atomic_and_nothing_transfers_or_releases_twice() -> None:
    """Sources: B-ACC groups R05 and B06; AGENTS.md one terminal transition, one GPU release, one transfer."""


@pytest.mark.skip(
    reason="NOT_RUN: depends on B-CLEAN (23-day retention, OPEN hold, coordinated DB and object restore); not landed"
)
def test_bacc_r08_retention_open_hold_and_restore_keep_lifetime_reputation() -> None:
    """Sources: B-ACC group R08; AGENTS.md OPEN-evidence hold past 23 days, lifetime reputation never decremented."""
