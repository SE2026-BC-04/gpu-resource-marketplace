"""FaucetStore runtime and migration regression on real PostgreSQL (FS-01 to FS-23).

The accepted migration chain through 0030 is installed on a disposable cluster. ``gpm_api_app`` does every store call
and ``gpm_manager_app`` every Manager statement. Waiting is by a barrier on ``pg_locks`` (every contender is blocked),
never by a fixed sleep. Only the disposable cluster that passes ``db_safety.py`` is used; otherwise these tests are
NOT_RUN. FS-16 (finish against actual relay-closed actions) remains NOT_RUN until A-RELAY integration exists.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import timedelta
from itertools import count as counter
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from gpu_marketplace.chain_accounts.ports import (
    ClaimRequest,
    ClaimStatus,
    FaucetLimits,
    ReserveResult,
    claim_request_fingerprint,
)
from gpu_marketplace.chain_relay.ports import ActionKind, NewAction
from gpu_marketplace.common.chain_values import ChainValueError, CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.chain_accounts.ports import FinishResult
from gpu_marketplace.repositories.faucet import (
    ClaimNotFound,
    ClaimVersionStale,
    FaucetStoreConflict,
    FaucetStoreUnavailable,
    NotVerified,
    PostgresFaucetStore,
    VerifiedReservation,
)
from gpu_marketplace.repositories.unit_of_work import API_IDENTITY, MANAGER_IDENTITY, Abandon, CommitUnknown, PostgresUnitOfWork
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    API_LOGIN,
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import add_user

REVISION = "0030_c_faucet_store"
PARENT_REVISION = "0029_provider_quarantine_guard"
HANDOFF = Path(__file__).resolve().parents[2] / "docs/development/handoffs/phase3/TV2_FAUCET_STORE.md"
CHAIN = 31337
TOKEN = DeploymentKey(CHAIN, b"\x22" * 20, b"\xdd" * 32)
OTHER_TOKEN = DeploymentKey(CHAIN, b"\x23" * 20, b"\xde" * 32)
EPOCH = 20_000
EXPIRES = EPOCH * 86400 + 3600
LIMITS = FaucetLimits(amount=10, cooldown=timedelta(hours=1), daily_cap=25)
SELECTOR = b"\x01\x02\x03\x04"
COLUMNS = (
    "id user_id request_key request_fingerprint wallet_binding_id chain_id token_contract deployment_id claim_id"
    " recipient amount claim_epoch expires_at state created_at version"
)
INSERTED = (
    "id user_id request_key request_fingerprint wallet_binding_id chain_id token_contract deployment_id claim_id"
    " recipient amount claim_epoch expires_at"
)


def handoff_ddl() -> list[str]:
    document = HANDOFF.read_text(encoding="utf-8")
    begin, end = document.index("<!-- faucet-ddl:begin -->"), document.index("<!-- faucet-ddl:end -->")
    blocks = re.findall(r"```sql\n(.*?)\n```", document[begin:end], flags=re.DOTALL)
    assert len(blocks) == 13, "the DDL block list of the handoff changed; update this test with it"
    return blocks


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, REVISION)
    return owner


@pytest.fixture
def make_store(database: Engine, logins: Logins) -> Iterator[Callable[..., PostgresFaucetStore]]:  # noqa: F811
    engine = logins.track(create_engine(logins.url(API_LOGIN)))

    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresFaucetStore:
        unit = unit_class(sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000)
        return PostgresFaucetStore(unit, decide, LIMITS.amount)

    yield build


@pytest.fixture
def store(make_store: Callable[..., PostgresFaucetStore]) -> PostgresFaucetStore:
    return make_store()


@pytest.fixture
def make_finisher(database: Engine, logins: Logins) -> Callable[..., PostgresFaucetStore]:  # noqa: F811
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN)))

    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresFaucetStore:
        unit = unit_class(
            sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000
        )
        return PostgresFaucetStore(unit, decide, LIMITS.amount)

    return build


@pytest.fixture
def manager(database: Engine, logins: Logins) -> Engine:  # noqa: F811
    return logins.track(create_engine(logins.url(MANAGER_LOGIN)))


# --- fixtures of data -----------------------------------------------------------------

_address = counter(1)


@dataclass(frozen=True)
class Account:
    user: UUID
    binding: UUID
    address: bytes


def new_account(database: Engine, address: bytes | None = None) -> Account:
    with database.begin() as connection:
        user = UUID(add_user(connection, "CLIENT"))
        address = address or next(_address).to_bytes(20, "big")
        binding = uuid4()
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, :chain, :address, 1)"
            ),
            {"id": binding, "user": user, "chain": CHAIN, "address": address},
        )
    return Account(user, binding, address)


def fingerprint(token: DeploymentKey) -> bytes:
    return claim_request_fingerprint(token)


@dataclass(frozen=True)
class Call:
    request: ClaimRequest
    action: NewAction


_claim_ids = counter(1)


def call(
    account: Account,
    *,
    key: UUID | None = None,
    token: DeploymentKey = TOKEN,
    claim_id: bytes | None = None,
    claim_epoch: int = EPOCH,
    expires: int = EXPIRES,
    recipient: bytes | None = None,
) -> Call:
    claim_id = claim_id or next(_claim_ids).to_bytes(32, "big")
    recipient = recipient or account.address
    request = ClaimRequest(account.user, key or uuid4(), fingerprint(token), account.binding, recipient, claim_epoch, expires)
    arguments = recipient.rjust(32, b"\0") + claim_epoch.to_bytes(32, "big") + expires.to_bytes(32, "big")
    action = NewAction(
        deployment=token,
        action_id=claim_id,
        kind=ActionKind.MINT_CLAIM,
        selector=SELECTOR,
        calldata=SELECTOR + claim_id + arguments,
        decision=None,
        expected_digest=b"\x55" * 32,
        business_id=claim_id,
        obligation_id=uuid4(),
    )
    return Call(request, action)


def reserve(store: PostgresFaucetStore, made: Call, limits: FaucetLimits = LIMITS):  # noqa: ANN201
    return store.reserve_claim(made.request, limits, made.action)


def rows(database: Engine, table: str) -> int:
    with database.connect() as connection:
        return connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


def counts(database: Engine) -> tuple[int, int]:
    return rows(database, "faucet_claims"), rows(database, "chain_actions")


def refused(engine: Engine, statement: str, **parameters: object) -> DBAPIError:
    with pytest.raises(DBAPIError) as caught:
        with engine.begin() as connection:
            connection.execute(text(statement), parameters)
    return caught.value


def constraint(error: DBAPIError) -> str | None:
    return error.orig.diag.constraint_name


def set_guard(database: Engine, enabled: bool) -> None:
    with database.begin() as connection:
        connection.exec_driver_sql(f"ALTER TABLE faucet_claims {'ENABLE' if enabled else 'DISABLE'} TRIGGER trg_faucet_claims_guard")


def close_action(database: Engine, claim_id: bytes, state: str, *, quarantined: bool = False) -> None:
    """Fixture bypass of A-RELAY's close proof (FIN-14 and FIN-20 cover the proof): put the action in ``state``."""
    pending = state == "PENDING"
    with database.begin() as connection:
        connection.exec_driver_sql("ALTER TABLE chain_actions DISABLE TRIGGER USER")
        connection.execute(
            text(
                "UPDATE chain_actions SET state = :state, close_block_number = :block, close_block_hash = :hash,"
                " close_digest = :hash, event_tx_hash = :event, event_log_index = :log, precondition_code = :code,"
                " quarantine_reason = :reason WHERE action_id = :claim"
            ),
            {
                "state": state,
                "block": None if pending else 1,
                "hash": None if pending else b"\x66" * 32,
                "event": b"\x77" * 32 if state == "SUCCEEDED" else None,
                "log": 0 if state == "SUCCEEDED" else None,
                "code": "CLAIM_EXPIRED" if state == "NOT_APPLICABLE" else None,
                "reason": "test" if state == "CONFLICT" or quarantined else None,
                "claim": claim_id,
            },
        )
        connection.exec_driver_sql("ALTER TABLE chain_actions ENABLE TRIGGER USER")


# --- barrier --------------------------------------------------------------------------


def wait_until_blocked(database: Engine, contenders: int, timeout: float = 20.0) -> None:
    """Return once ``contenders`` lock requests are waiting. ``pg_locks`` is readable by every role."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with database.connect() as connection:
            waiting = connection.execute(text("SELECT count(*) FROM pg_locks WHERE NOT granted")).scalar_one()
        if waiting >= contenders:
            return
        time.sleep(0.02)
    raise AssertionError(f"fewer than {contenders} requests are waiting for a lock")


def race(database: Engine, calls: list[Callable[[], object]]) -> list[object]:
    """Start every call while ``faucet_claims`` is locked against writers; all of them are waiting when it is released."""
    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        with database.begin() as blocker:
            blocker.execute(text("LOCK TABLE faucet_claims IN SHARE MODE"))
            attempts = [pool.submit(work) for work in calls]
            wait_until_blocked(database, len(calls))
            assert not any(attempt.done() for attempt in attempts)
        return [attempt.result(timeout=60) for attempt in attempts]


# --- FS-01 grants ---------------------------------------------------------------------


def test_fs00_migration_matches_the_reviewed_handoff_and_inherits_quarantine_grant(script) -> None:  # noqa: ANN001, F811
    module = script.get_revision(REVISION).module

    def normalize(statements: tuple[str, ...] | list[str]) -> list[str]:
        return [" ".join(statement.split()) for statement in statements]

    assert script.get_revision(REVISION).down_revision == PARENT_REVISION
    assert normalize(module.HANDOFF_DDL) == normalize(handoff_ddl())
    assert module.RUNTIME_GRANTS == (
        ("gpm_api_rw", "SELECT", "faucet_claims", tuple(COLUMNS.split())),
        ("gpm_api_rw", "INSERT", "faucet_claims", tuple(INSERTED.split())),
        ("gpm_manager_rw", "SELECT", "faucet_claims", tuple(COLUMNS.split())),
        ("gpm_manager_rw", "UPDATE", "faucet_claims", ("state", "version")),
    )
    assert all(table != "chain_actions" for _, _, table, _ in module.RUNTIME_GRANTS)
    assert "quarantine_reason" not in " ".join(module.GRANT_SQL)


def test_fs01_the_grant_matrix_is_exact(database: Engine) -> None:
    held = (
        "SELECT p.privilege, string_agg(a.attname, ' ' ORDER BY a.attname) FROM pg_attribute a"
        " CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) AS p(privilege)"
        " WHERE a.attrelid = 'public.faucet_claims'::regclass AND a.attnum > 0 AND NOT a.attisdropped"
        " AND has_column_privilege(:role, 'public.faucet_claims'::regclass, a.attnum, p.privilege) GROUP BY 1"
    )
    every = " ".join(sorted(COLUMNS.split()))
    expected = {
        "gpm_api_rw": {"SELECT": every, "INSERT": " ".join(sorted(INSERTED.split()))},
        "gpm_manager_rw": {"SELECT": every, "UPDATE": "state version"},
    }
    with database.connect() as connection:
        roles = list(connection.execute(text(
                    "SELECT rolname FROM pg_roles WHERE rolname LIKE 'gpm\\_%' AND NOT rolsuper AND rolname <> ("
                    "SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'public.faucet_claims'::regclass)"
                )).scalars())
        assert {"gpm_api_rw", "gpm_manager_rw", "gpm_api_app", "gpm_manager_app"} <= set(roles)
        for role in roles:
            group = role.removesuffix("_app") + "_rw" if role.endswith("_app") else role
            got = {privilege: columns for privilege, columns in connection.execute(text(held), {"role": role})}
            assert got == expected.get(group, {}), role
            for privilege in ("DELETE", "TRUNCATE"):
                assert not connection.execute(
                    text("SELECT has_table_privilege(:role, 'public.faucet_claims', :privilege)"),
                    {"role": role, "privilege": privilege},
                ).scalar_one(), (role, privilege)
        public = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_class c, aclexplode(c.relacl) x WHERE c.oid = 'public.faucet_claims'::regclass"
                " AND x.grantee = 0) + (SELECT count(*) FROM pg_attribute a, aclexplode(a.attacl) x"
                " WHERE a.attrelid = 'public.faucet_claims'::regclass AND x.grantee = 0)"
            )
        ).scalar_one()
        assert public == 0


# --- FS-02 values ---------------------------------------------------------------------

_INSERT = (
    "INSERT INTO faucet_claims (id, user_id, request_key, request_fingerprint, wallet_binding_id, chain_id,"
    " token_contract, deployment_id, claim_id, recipient, amount, claim_epoch, expires_at) VALUES (:id, :user, :key,"
    " :fp, :binding, :chain, :contract, :deployment, :claim, :recipient, CAST(:amount AS numeric), :epoch, :expires)"
)


def baseline(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "id": uuid4(),
        "user": uuid4(),
        "key": uuid4(),
        "fp": b"\x01" * 32,
        "binding": uuid4(),
        "chain": CHAIN,
        "contract": b"\x22" * 20,
        "deployment": b"\xdd" * 32,
        "claim": b"\x07" * 32,
        "recipient": b"\x44" * 20,
        "amount": "10",
        "epoch": EPOCH,
        "expires": EXPIRES,
    }
    return values | overrides


@pytest.mark.parametrize(
    ("field", "value", "name"),
    [
        ("amount", "1.5", "ck_faucet_claims_values"),
        ("amount", "NaN", "ck_faucet_claims_values"),
        ("amount", "0", "ck_faucet_claims_values"),
        ("amount", "-1", "ck_faucet_claims_values"),
        ("amount", str(2**256), "ck_faucet_claims_values"),
        ("claim", b"\x00" * 32, "ck_faucet_claims_values"),
        ("claim", b"\x07" * 31, "ck_faucet_claims_values"),
        ("recipient", b"\x00" * 20, "ck_faucet_claims_values"),
        ("recipient", b"\x44" * 19, "ck_faucet_claims_values"),
        ("contract", b"\x22" * 21, "ck_faucet_claims_values"),
        ("deployment", b"\x00" * 32, "ck_faucet_claims_values"),
        ("fp", b"\x01" * 31, "ck_faucet_claims_values"),
        ("chain", -1, "ck_faucet_claims_values"),
        ("expires", EPOCH * 86400, "ck_faucet_claims_expiry"),
        ("expires", (EPOCH + 1) * 86400 + 1, "ck_faucet_claims_expiry"),
    ],
)
def test_fs02_the_table_refuses_values_outside_their_type(database: Engine, field: str, value: object, name: str) -> None:
    set_guard(database, False)  # the guard would answer first; the checks are what is tested here
    assert constraint(refused(database, _INSERT, **baseline(**{field: value}))) == name


def test_fs02_the_largest_amount_and_the_last_second_of_the_epoch_pass_the_checks(database: Engine) -> None:
    set_guard(database, False)
    for values in (baseline(amount=str(2**256 - 1)), baseline(expires=(EPOCH + 1) * 86400)):
        assert constraint(refused(database, _INSERT, **values)).startswith("fk_faucet_claims_")  # only the references fail


# --- FS-03 reservation ----------------------------------------------------------------


def test_fs03_a_reservation_makes_one_claim_and_one_action(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    made = call(account)
    reservation = reserve(store, made)
    assert (reservation.result, reservation.claim_id, reservation.cooldown_until) == (
        ReserveResult.RESERVED,
        made.action.action_id,
        None,
    )
    assert counts(database) == (1, 1)
    with database.connect() as connection:
        claim = connection.execute(text("SELECT * FROM faucet_claims")).one()
        action = connection.execute(text("SELECT * FROM chain_actions")).one()
    assert (claim.id, bytes(claim.claim_id), claim.state, claim.version) == (
        made.action.obligation_id,
        made.action.action_id,
        "RESERVED",
        1,
    )
    assert (claim.user_id, claim.request_key, claim.wallet_binding_id, bytes(claim.recipient)) == (
        account.user,
        made.request.request_key,
        account.binding,
        account.address,
    )
    assert (claim.claim_epoch, claim.expires_at, int(claim.amount)) == (EPOCH, EXPIRES, LIMITS.amount)
    assert (action.kind, action.obligation_id, bytes(action.business_id), action.state) == (
        "MINT_CLAIM",
        claim.id,
        made.action.action_id,
        "PENDING",
    )
    assert bytes(action.call_fingerprint) == made.action.call_fingerprint()
    state = store.read_claim_by_id(made.action.action_id)
    assert (state.state, state.version, state.binding_id, state.recipient) == (
        ClaimStatus.RESERVED,
        1,
        account.binding,
        account.address,
    )
    assert store.read_claim_by_id(b"\x09" * 32) is None


# --- FS-04 replay ---------------------------------------------------------------------


def test_fs04_a_replay_returns_the_original_claim_and_writes_nothing(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    first = call(account)
    assert reserve(store, first).result is ReserveResult.RESERVED
    again = call(account, key=first.request.request_key)  # a new claim id for the same key
    replay = reserve(store, again)
    assert (replay.result, replay.claim_id) == (ReserveResult.ALREADY_RESERVED, first.action.action_id)
    assert counts(database) == (1, 1)
    changed = reserve(store, call(account, key=first.request.request_key, token=OTHER_TOKEN))
    assert (changed.result, changed.claim_id) == (ReserveResult.KEY_REUSED, None)
    assert counts(database) == (1, 1)


def test_fs04_the_same_call_seen_again_is_the_same_reservation(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    first = call(account)
    assert reserve(store, first).result is ReserveResult.RESERVED
    assert reserve(store, first).result is ReserveResult.RESERVED
    assert counts(database) == (1, 1)
    moved = call(account, key=first.request.request_key, claim_id=first.action.action_id, expires=EXPIRES + 60)
    moved = replace(moved, action=replace(moved.action, obligation_id=first.action.obligation_id))
    with pytest.raises(FaucetStoreConflict):
        reserve(store, moved)
    assert counts(database) == (1, 1)


def test_fs04_a_replay_survives_a_rebind_a_disabled_account_and_a_full_cap(
    store: PostgresFaucetStore, database: Engine
) -> None:
    account = new_account(database)
    first = call(account)
    assert reserve(store, first).result is ReserveResult.RESERVED
    with database.begin() as connection:
        connection.execute(
            text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
            {"id": account.binding},
        )
        connection.execute(text("UPDATE users SET status = 'DISABLED' WHERE id = :id"), {"id": account.user})
    tight = replace(LIMITS, daily_cap=LIMITS.amount)  # the cap is full and the account is in cooldown
    replay = reserve(store, call(account, key=first.request.request_key), tight)
    assert (replay.result, replay.claim_id) == (ReserveResult.ALREADY_RESERVED, first.action.action_id)
    assert counts(database) == (1, 1)


def test_fs13_the_same_key_under_another_deployment_is_key_reused(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    first = call(account)
    assert reserve(store, first).result is ReserveResult.RESERVED
    other = call(account, key=first.request.request_key, token=OTHER_TOKEN)
    result = reserve(store, other)
    assert (result.result, result.claim_id) == (ReserveResult.KEY_REUSED, None)
    assert counts(database) == (1, 1)
    claim = store.read_claim(OTHER_TOKEN, account.user, first.request.request_key)
    assert claim.claim_id == first.action.action_id  # whichever deployment reserved it


# --- FS-05 same key race --------------------------------------------------------------


def test_fs05_two_reservations_with_one_key_make_one_claim(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    key = uuid4()
    calls = [call(account, key=key) for _ in range(2)]
    results = race(database, [lambda s=make_store(), c=c: reserve(s, c) for c in calls])
    assert sorted(r.result for r in results) == [ReserveResult.ALREADY_RESERVED, ReserveResult.RESERVED]
    winner = next(r for r in results if r.result is ReserveResult.RESERVED)
    assert next(r for r in results if r.result is ReserveResult.ALREADY_RESERVED).claim_id == winner.claim_id
    assert counts(database) == (1, 1)


# --- FS-06 binding fence --------------------------------------------------------------


@pytest.mark.parametrize("case", ["binding", "recipient", "revoked", "disabled"])
def test_fs06_a_stale_binding_or_account_is_refused_and_nothing_is_written(
    store: PostgresFaucetStore, database: Engine, case: str
) -> None:
    account = new_account(database)
    made = call(account)
    if case == "binding":
        made = replace(made, request=replace(made.request, binding_id=uuid4()))
    elif case == "recipient":
        made = call(account, recipient=b"\x99" * 20)
        made = replace(made, request=replace(made.request, binding_id=account.binding))
    elif case == "revoked":
        with database.begin() as connection:
            connection.execute(
                text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                {"id": account.binding},
            )
    else:
        with database.begin() as connection:
            connection.execute(text("UPDATE users SET status = 'DISABLED' WHERE id = :id"), {"id": account.user})
    result = reserve(store, made)
    assert (result.result, result.claim_id) == (ReserveResult.BINDING_STALE, None)
    assert counts(database) == (0, 0)


def test_fs06_a_rebind_that_holds_the_wallet_lock_decides_the_reservation(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    made = call(account)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as rebind:
            rebind.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": f"wallet:{account.user}:{CHAIN}"}
            )
            attempt = pool.submit(lambda: reserve(make_store(), made))
            wait_until_blocked(database, 1)
            assert not attempt.done()
            rebind.execute(
                text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                {"id": account.binding},
            )
            rebind.execute(
                text(
                    "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                    " VALUES (:id, :user, :chain, :address, 2)"
                ),
                {"id": uuid4(), "user": account.user, "chain": CHAIN, "address": b"\x98" * 20},
            )
        assert attempt.result(timeout=60).result is ReserveResult.BINDING_STALE
    assert counts(database) == (0, 0)


# --- FS-07 cooldown -------------------------------------------------------------------


def backdate(database: Engine, hours: int) -> None:
    set_guard(database, False)
    with database.begin() as connection:
        connection.execute(
            text("UPDATE faucet_claims SET created_at = created_at - make_interval(hours => :hours)"), {"hours": hours}
        )
    set_guard(database, True)


def test_fs07_the_account_cooldown_and_what_ends_it(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    assert reserve(store, call(account)).result is ReserveResult.RESERVED
    second = reserve(store, call(account))
    assert (second.result, second.claim_id) == (ReserveResult.COOLDOWN, None)
    assert second.cooldown_until is not None
    assert counts(database) == (1, 1)
    backdate(database, 2)
    assert reserve(store, call(account)).result is ReserveResult.RESERVED
    assert counts(database) == (2, 2)


def test_fs07_the_wallet_cooldown_follows_the_address_to_another_account(
    store: PostgresFaucetStore, database: Engine
) -> None:
    first = new_account(database)
    assert reserve(store, call(first)).result is ReserveResult.RESERVED
    with database.begin() as connection:
        connection.execute(
            text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
            {"id": first.binding},
        )
    second = new_account(database, first.address)
    refusal = reserve(store, call(second))
    assert (refusal.result, refusal.claim_id) == (ReserveResult.COOLDOWN, None)
    assert counts(database) == (1, 1)


def test_fs07_a_released_claim_counts_for_neither_cooldown_nor_cap(store: PostgresFaucetStore, database: Engine) -> None:
    account = new_account(database)
    assert reserve(store, call(account), replace(LIMITS, daily_cap=LIMITS.amount)).result is ReserveResult.RESERVED
    set_guard(database, False)
    with database.begin() as connection:
        connection.execute(text("UPDATE faucet_claims SET state = 'RELEASED', version = 2"))
    assert reserve(store, call(account), replace(LIMITS, daily_cap=LIMITS.amount)).result is ReserveResult.RESERVED


@pytest.mark.parametrize("scope", ["account", "wallet"])
def test_fs08_concurrent_reservations_never_pass_the_cooldown(
    make_store: Callable[..., PostgresFaucetStore], database: Engine, scope: str
) -> None:
    if scope == "account":
        accounts = [new_account(database)] * 4
        calls = [call(account) for account in accounts]
        results = race(database, [lambda s=make_store(), c=c: reserve(s, c) for c in calls])
        assert sorted(result.result for result in results) == [ReserveResult.COOLDOWN] * 3 + [ReserveResult.RESERVED]
        assert counts(database) == (1, 1)
    else:
        first = new_account(database, b"\x91" * 20)
        assert reserve(make_store(), call(first)).result is ReserveResult.RESERVED
        with database.begin() as connection:
            connection.execute(
                text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                {"id": first.binding},
            )
        second = new_account(database, first.address)
        calls = [call(second) for _ in range(4)]
        with ThreadPoolExecutor(max_workers=len(calls)) as pool:
            with database.begin() as blocker:
                blocker.execute(
                    text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                    {"name": f"wallet:{second.user}:{CHAIN}"},
                )
                attempts = [pool.submit(reserve, make_store(), made) for made in calls]
                wait_until_blocked(database, len(calls))
                assert not any(attempt.done() for attempt in attempts)
            results = [attempt.result(timeout=60) for attempt in attempts]
        assert [result.result for result in results] == [ReserveResult.COOLDOWN] * len(calls)
        assert counts(database) == (1, 1)


def test_fs23_a_token_lock_wait_never_rebases_the_captured_chain_epoch(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    with database.connect() as connection:
        database_epoch = connection.execute(
            text("SELECT floor(extract(epoch FROM clock_timestamp()) / 86400)::bigint")
        ).scalar_one()
    captured_epoch = int(database_epoch) - 1
    expiry = int(database_epoch) * 86400
    made = call(account, claim_epoch=captured_epoch, expires=expiry)
    token_lock = f"faucet:{TOKEN.chain_id}:{TOKEN.contract.hex()}:{TOKEN.deployment_id.hex()}"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as blocker:
            blocker.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": token_lock}
            )
            attempt = pool.submit(reserve, make_store(), made)
            wait_until_blocked(database, 1)
            assert not attempt.done()
        assert attempt.result(timeout=60).result is ReserveResult.RESERVED

    with database.connect() as connection:
        row = connection.execute(
            text(
                "SELECT f.claim_epoch, f.expires_at, a.calldata FROM faucet_claims f JOIN chain_actions a"
                " ON a.chain_id = f.chain_id AND a.target_contract = f.token_contract"
                " AND a.deployment_id = f.deployment_id AND a.action_id = f.claim_id WHERE f.id = :id"
            ),
            {"id": made.action.obligation_id},
        ).one()
        after_wait_epoch = connection.execute(
            text("SELECT floor(extract(epoch FROM clock_timestamp()) / 86400)::bigint")
        ).scalar_one()
    assert int(after_wait_epoch) >= captured_epoch + 1
    assert (row.claim_epoch, row.expires_at) == (captured_epoch, expiry)
    assert int.from_bytes(bytes(row.calldata)[68:100], "big") == captured_epoch
    assert int.from_bytes(bytes(row.calldata)[100:132], "big") == expiry


# --- FS-08 cap ------------------------------------------------------------------------


def test_fs08_concurrent_reservations_never_pass_the_daily_cap(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    accounts = [new_account(database) for _ in range(4)]  # 4 x 10 against a cap of 25: two fit
    results = race(database, [lambda s=make_store(), a=a: reserve(s, call(a)) for a in accounts])
    assert sorted(r.result for r in results) == [ReserveResult.CAP_REACHED] * 2 + [ReserveResult.RESERVED] * 2
    with database.connect() as connection:
        total = connection.execute(text("SELECT COALESCE(sum(amount), 0) FROM faucet_claims")).scalar_one()
    assert total == 20 and counts(database) == (2, 2)


def test_fs08_a_pending_reservation_counts_and_another_deployment_does_not(
    store: PostgresFaucetStore, database: Engine
) -> None:
    first, second, third = (new_account(database) for _ in range(3))
    tight = replace(LIMITS, daily_cap=LIMITS.amount)
    assert reserve(store, call(first), tight).result is ReserveResult.RESERVED  # RESERVED, not minted: counted
    assert reserve(store, call(second), tight).result is ReserveResult.CAP_REACHED
    assert reserve(store, call(third, token=OTHER_TOKEN), tight).result is ReserveResult.RESERVED


# --- FS-09 and FS-10 unknown COMMIT ---------------------------------------------------


class _LostAfterCommit(PostgresUnitOfWork):
    """Commits for real and then reports that the answer was lost."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        result = super().write(work, report=report)
        return CommitUnknown(None, result.value)


class _LostWithRollback(PostgresUnitOfWork):
    """Runs every statement, rolls back and reports an unknown answer (simulated, not a network fault)."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        def then_abandon(tx):  # noqa: ANN001, ANN202
            value = work(tx)
            return value if isinstance(value, Abandon) else Abandon(value)

        return CommitUnknown(None, super().write(then_abandon, report=report).value)


def test_fs09_after_a_lost_answer_that_committed_the_readback_finds_the_claim(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    made = call(account)
    with pytest.raises(CommitOutcomeUnknown):
        reserve(make_store(_LostAfterCommit), made)
    state = make_store().read_claim(TOKEN, account.user, made.request.request_key)
    assert state is not None and state.claim_id == made.action.action_id
    assert (state.request_fingerprint, state.binding_id, state.recipient, state.claim_epoch, state.expires_at) == (
        made.request.request_fingerprint,
        account.binding,
        account.address,
        EPOCH,
        EXPIRES,
    )
    assert counts(database) == (1, 1)


def test_fs09_after_a_lost_answer_that_rolled_back_nothing_exists_and_the_same_ids_reserve_once(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    made = call(account)
    with pytest.raises(CommitOutcomeUnknown):
        reserve(make_store(_LostWithRollback), made)
    reader = make_store()
    assert reader.read_claim(TOKEN, account.user, made.request.request_key) is None
    assert counts(database) == (0, 0)
    assert reserve(reader, made).result is ReserveResult.RESERVED
    assert reserve(reader, made).result is ReserveResult.RESERVED
    assert counts(database) == (1, 1)


def test_fs10_the_readback_waits_for_the_lock_an_in_doubt_reservation_holds(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    key = uuid4()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as in_doubt:
            in_doubt.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
                {"name": f"faucet-key:{account.user}:{key}"},
            )
            attempt = pool.submit(lambda: make_store().read_claim(TOKEN, account.user, key))
            wait_until_blocked(database, 1)
            assert not attempt.done()  # not "absent" while the other transaction is undecided
        assert attempt.result(timeout=60) is None  # decided without a claim: rolled back


# --- FS-11 the update guard -----------------------------------------------------------


def reserved_claim(store: PostgresFaucetStore, database: Engine) -> bytes:
    made = call(new_account(database))
    assert reserve(store, made).result is ReserveResult.RESERVED
    return made.action.action_id


_UPDATE = "UPDATE faucet_claims SET state = :state, version = :version WHERE claim_id = :claim"


@pytest.mark.parametrize(
    ("action_state", "target", "allowed"),
    [
        ("SUCCEEDED", "MINTED", True),
        ("SUCCEEDED", "RELEASED", False),
        ("NOT_APPLICABLE", "RELEASED", True),
        ("NOT_APPLICABLE", "MINTED", False),
        ("PENDING", "MINTED", False),
        ("PENDING", "RELEASED", False),
        ("CONFLICT", "MINTED", False),
        ("CONFLICT", "RELEASED", False),
    ],
)
def test_fs11_a_claim_moves_only_with_its_closed_action(
    store: PostgresFaucetStore, database: Engine, manager: Engine, action_state: str, target: str, allowed: bool
) -> None:
    claim = reserved_claim(store, database)
    close_action(database, claim, action_state)
    parameters = {"state": target, "version": 2, "claim": claim}
    if allowed:
        with manager.begin() as connection:
            connection.execute(text(_UPDATE), parameters)
        assert store.read_claim_by_id(claim).state is ClaimStatus(target)
    else:
        assert constraint(refused(manager, _UPDATE, **parameters)) == "trg_faucet_claims_guard"
        assert store.read_claim_by_id(claim).state is ClaimStatus.RESERVED


def test_fs11_a_terminal_claim_is_frozen_and_its_identity_never_changes(
    store: PostgresFaucetStore, database: Engine, manager: Engine
) -> None:
    claim = reserved_claim(store, database)
    close_action(database, claim, "SUCCEEDED")
    assert constraint(refused(manager, _UPDATE, state="MINTED", version=3, claim=claim)) == "trg_faucet_claims_guard"
    with manager.begin() as connection:
        connection.execute(text(_UPDATE), {"state": "MINTED", "version": 2, "claim": claim})
    assert constraint(refused(manager, _UPDATE, state="RELEASED", version=3, claim=claim)) == "trg_faucet_claims_guard"
    assert constraint(refused(manager, _UPDATE, state="MINTED", version=3, claim=claim)) == "trg_faucet_claims_guard"


def test_fs11_the_version_goes_up_by_one_and_only_state_and_version_can_be_written(
    store: PostgresFaucetStore, database: Engine, manager: Engine, logins: Logins  # noqa: F811
) -> None:
    claim = reserved_claim(store, database)
    close_action(database, claim, "SUCCEEDED")
    assert constraint(refused(manager, _UPDATE, state="MINTED", version=5, claim=claim)) == "trg_faucet_claims_guard"
    assert refused(manager, "UPDATE faucet_claims SET amount = 1 WHERE claim_id = :claim", claim=claim).orig.sqlstate == "42501"
    assert refused(manager, "DELETE FROM faucet_claims WHERE claim_id = :claim", claim=claim).orig.sqlstate == "42501"
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    assert refused(api, _UPDATE, state="MINTED", version=2, claim=claim).orig.sqlstate == "42501"


def claim_values(account: Account, made: Call) -> dict[str, object]:
    return baseline(
        id=made.action.obligation_id,
        user=account.user,
        binding=account.binding,
        claim=made.action.action_id,
        recipient=account.address,
        contract=TOKEN.contract,
        deployment=TOKEN.deployment_id,
    )


def api_action(connection, made: Call, obligation: UUID) -> None:  # noqa: ANN001
    connection.execute(
        text(
            "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
            " calldata, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract, :deployment,"
            " :claim, 'MINT_CLAIM', :selector, :calldata, :digest, :claim, :obligation)"
        ),
        {
            "id": uuid4(),
            "chain": CHAIN,
            "contract": TOKEN.contract,
            "deployment": TOKEN.deployment_id,
            "claim": made.action.action_id,
            "selector": SELECTOR,
            "calldata": made.action.calldata,
            "digest": made.action.expected_digest,
            "obligation": obligation,
        },
    )


def test_fs17_a_claim_and_its_action_commit_together_or_not_at_all(
    database: Engine, logins: Logins  # noqa: F811
) -> None:
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    accounts = [new_account(database) for _ in range(3)]
    none, wrong, good = (call(account) for account in accounts)

    # a claim without an action
    assert constraint(refused(api, _INSERT, **claim_values(accounts[0], none))) == "trg_faucet_claims_guard"

    # an action alone never commits (R293-01)
    with pytest.raises(DBAPIError) as orphan:
        with api.begin() as connection:
            api_action(connection, none, none.action.obligation_id)
    assert constraint(orphan.value) == "ctrg_chain_actions_mint_claim_reserved"

    # an action of another obligation, then the claim: the claim guard refuses and nothing commits
    with pytest.raises(DBAPIError) as mismatch:
        with api.begin() as connection:
            api_action(connection, wrong, uuid4())
            connection.execute(text(_INSERT), claim_values(accounts[1], wrong))
    assert constraint(mismatch.value) == "trg_faucet_claims_guard"
    assert counts(database) == (0, 0)

    with api.begin() as connection:
        api_action(connection, good, good.action.obligation_id)
        connection.execute(text(_INSERT), claim_values(accounts[2], good))
    assert counts(database) == (1, 1)

    # a second claim for the same action
    again = baseline(**{**claim_values(accounts[0], good), "key": uuid4()}) | {"id": uuid4(), "user": accounts[0].user,
                                                                            "binding": accounts[0].binding,
                                                                            "recipient": accounts[0].address}
    assert constraint(refused(api, _INSERT, **again)) == "trg_faucet_claims_guard"
    assert counts(database) == (1, 1)


def test_fs17_a_claim_of_another_deployment_than_its_action_is_refused_by_the_foreign_key(
    database: Engine,
) -> None:
    account = new_account(database)
    made = call(account)
    values = claim_values(account, made) | {"contract": OTHER_TOKEN.contract, "deployment": OTHER_TOKEN.deployment_id}
    set_guard(database, False)  # the guard answers first; the composite foreign key is what is attacked here
    with pytest.raises(DBAPIError) as caught:
        with database.begin() as connection:
            api_action(connection, made, made.action.obligation_id)  # the action is on TOKEN
            connection.execute(text(_INSERT), values)  # the claim names OTHER_TOKEN
    assert constraint(caught.value) == "fk_faucet_claims_action"
    assert counts(database) == (0, 0)


def test_fs17_the_readback_of_an_action_that_has_no_claim_is_none(
    database: Engine, logins: Logins, store: PostgresFaucetStore  # noqa: F811
) -> None:
    api = logins.track(create_engine(logins.url(API_LOGIN)))
    account = new_account(database)
    made = call(account)
    with pytest.raises(DBAPIError) as orphan:  # an action alone cannot commit, so no such row is ever stored
        with api.begin() as connection:
            api_action(connection, made, made.action.obligation_id)
    assert constraint(orphan.value) == "ctrg_chain_actions_mint_claim_reserved"
    assert store.read_claim_by_id(made.action.action_id) is None
    assert store.read_claim(TOKEN, account.user, made.request.request_key) is None
    assert counts(database) == (0, 0)


# --- FS-12 arguments ------------------------------------------------------------------


def test_fs12_a_call_that_disagrees_with_itself_is_refused_before_any_write(
    store: PostgresFaucetStore, database: Engine
) -> None:
    account = new_account(database)
    good = call(account)
    other_recipient = call(account, recipient=b"\x97" * 20)
    wrong_calldata = replace(
        good,
        action=replace(other_recipient.action, action_id=good.action.action_id, business_id=good.action.action_id),
    )
    wrong_kind = replace(good, action=replace(good.action, kind=ActionKind.REGISTER_PROVIDER))
    wrong_business = replace(good, action=replace(good.action, business_id=b"\x08" * 32))
    for bad in (wrong_calldata, wrong_kind, wrong_business):
        with pytest.raises(ChainValueError):
            reserve(store, bad)
    assert counts(database) == (0, 0)


# --- FS-14 atomicity ------------------------------------------------------------------


class _Injected(Exception):
    pass


class _FailsAfterTheBody(PostgresUnitOfWork):
    """Runs every statement of the call and then fails before COMMIT."""

    def write(self, work, *, report=None):  # noqa: ANN001, ANN201
        def failing(tx):  # noqa: ANN001, ANN202
            work(tx)
            raise _Injected

        return super().write(failing, report=report)


def test_fs14_a_failure_after_both_inserts_leaves_neither(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    made = call(account)
    with pytest.raises(_Injected):
        reserve(make_store(_FailsAfterTheBody), made)
    assert counts(database) == (0, 0)
    assert reserve(make_store(), made).result is ReserveResult.RESERVED
    assert counts(database) == (1, 1)


def test_fs14_a_claim_id_that_is_already_an_action_is_refused_and_leaves_nothing_new(
    store: PostgresFaucetStore, database: Engine
) -> None:
    first = call(new_account(database))
    assert reserve(store, first).result is ReserveResult.RESERVED
    clash = call(new_account(database), claim_id=first.action.action_id)
    with pytest.raises(FaucetStoreUnavailable):
        reserve(store, clash)
    assert counts(database) == (1, 1)


# --- FS-18 finish ---------------------------------------------------------------------


def finish_setup(store: PostgresFaucetStore, database: Engine) -> bytes:
    return reserved_claim(store, database)


@pytest.mark.parametrize(
    ("action_state", "expected"),
    [
        ("SUCCEEDED", FinishResult.MINTED),
        ("NOT_APPLICABLE", FinishResult.RELEASED),
        ("PENDING", FinishResult.STILL_OPEN),
        ("CONFLICT", FinishResult.STILL_OPEN),
    ],
)
def test_fs18_a_claim_closes_only_with_its_closed_action(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine,
    action_state: str, expected: FinishResult,
) -> None:
    claim = finish_setup(store, database)
    close_action(database, claim, action_state)
    finisher = make_finisher()
    assert finisher.finish_claim(claim, 1) is expected
    state = store.read_claim_by_id(claim)
    if expected is FinishResult.STILL_OPEN:
        assert (state.state, state.version) == (ClaimStatus.RESERVED, 1)
    else:
        assert (state.state, state.version) == (ClaimStatus(expected.value), 2)
        assert finisher.finish_claim(claim, 1) is expected  # an immutable replay
        assert finisher.finish_claim(claim, 7) is expected
        assert store.read_claim_by_id(claim).version == 2


def test_fs18_a_stale_version_and_an_unknown_claim_are_typed_and_write_nothing(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    claim = finish_setup(store, database)
    close_action(database, claim, "SUCCEEDED")
    with pytest.raises(ClaimVersionStale):
        make_finisher().finish_claim(claim, 2)
    with pytest.raises(ClaimNotFound):
        make_finisher().finish_claim(b"\x09" * 32, 1)
    assert store.read_claim_by_id(claim).state is ClaimStatus.RESERVED


def test_fs18_the_api_login_cannot_finish(store: PostgresFaucetStore, database: Engine) -> None:
    claim = finish_setup(store, database)
    close_action(database, claim, "SUCCEEDED")
    with pytest.raises(FaucetStoreUnavailable):
        store.finish_claim(claim, 1)
    assert store.read_claim_by_id(claim).state is ClaimStatus.RESERVED


def test_fs18_two_competing_closers_write_once(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    claim = finish_setup(store, database)
    close_action(database, claim, "SUCCEEDED")
    results = race(database, [lambda f=make_finisher(): f.finish_claim(claim, 1) for _ in range(2)])
    assert results == [FinishResult.MINTED, FinishResult.MINTED]
    assert store.read_claim_by_id(claim).version == 2


def test_fs18_unknown_commit_and_the_serialized_readback(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    claim = finish_setup(store, database)
    close_action(database, claim, "SUCCEEDED")
    with pytest.raises(CommitOutcomeUnknown):
        make_finisher(_LostWithRollback).finish_claim(claim, 1)
    assert store.read_claim_by_id(claim).state is ClaimStatus.RESERVED  # rolled back, no writer in doubt
    with pytest.raises(CommitOutcomeUnknown):
        make_finisher(_LostAfterCommit).finish_claim(claim, 1)
    assert store.read_claim_by_id(claim).state is ClaimStatus.MINTED
    other = finish_setup(store, database)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as in_doubt:
            in_doubt.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": f"faucet-claim:{other.hex()}"}
            )
            attempt = pool.submit(lambda: store.read_claim_by_id(other))
            wait_until_blocked(database, 1)
            assert not attempt.done()  # RESERVED is not proof of rollback while the close is in doubt
        assert attempt.result(timeout=60).state is ClaimStatus.RESERVED


# --- FS-19 configuration and the disable race -----------------------------------------


def test_fs19_wrong_fingerprint_deployment_or_amount_is_refused_before_any_write(
    store: PostgresFaucetStore, database: Engine, make_store: Callable[..., PostgresFaucetStore]
) -> None:
    account = new_account(database)
    good = call(account)
    wrong_fingerprint = replace(good, request=replace(good.request, request_fingerprint=b"\x01" * 32))
    other_deployment = call(account, token=OTHER_TOKEN)
    other_deployment = replace(
        other_deployment, request=replace(other_deployment.request, request_fingerprint=fingerprint(TOKEN))
    )
    for bad in (wrong_fingerprint, other_deployment):
        with pytest.raises(ChainValueError):
            reserve(store, bad)
    with pytest.raises(ChainValueError):
        reserve(store, good, replace(LIMITS, amount=LIMITS.amount + 1))
    with pytest.raises(ChainValueError):
        PostgresFaucetStore(store._unit, decide, 0)
    assert counts(database) == (0, 0)


def test_fs19_adapter_uses_the_canonical_c_faucet_fingerprint() -> None:
    token = DeploymentKey(31337, b"\x11" * 20, b"\xdd" * 32)

    assert fingerprint(token).hex() == "583ae2b0879705cc0f1d80fd86e3161cfec5ca702bdab5d1a368888474af1c95"


def test_fs19_an_account_disable_that_takes_the_wallet_lock_decides_the_reservation(
    make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    account = new_account(database)
    made = call(account)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.begin() as disabler:
            disabler.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"), {"name": f"wallet:{account.user}:{CHAIN}"}
            )
            attempt = pool.submit(lambda: reserve(make_store(), made))
            wait_until_blocked(database, 1)
            disabler.execute(text("UPDATE users SET status = 'DISABLED' WHERE id = :id"), {"id": account.user})
        assert attempt.result(timeout=60).result is ReserveResult.BINDING_STALE
    assert counts(database) == (0, 0)


# --- FS-20 definitions ----------------------------------------------------------------


def test_fs20_the_constraints_functions_triggers_and_indexes_have_their_exact_definitions(database: Engine) -> None:
    with database.connect() as c:
        def one(statement: str, **parameters: object) -> str:
            return c.execute(text(statement), parameters).scalar_one()

        expiry = one("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'ck_faucet_claims_expiry'")
        assert "86400" in expiry and "claim_epoch" in expiry and "expires_at" in expiry
        action = one("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'fk_faucet_claims_action'")
        assert "(chain_id, token_contract, deployment_id, claim_id)" in action and "RESTRICT" in action
        assert "UNIQUE (claim_id)" in one("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'uq_faucet_claims_claim_id'")
        assert "UNIQUE (user_id, request_key)" in one(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'uq_faucet_claims_request_key'"
        )
        for name in ("account", "wallet", "epoch"):
            definition = one("SELECT indexdef FROM pg_indexes WHERE indexname = :n", n=f"ix_faucet_claims_{name}")
            assert "RELEASED" in definition and "deployment_id" in definition
        deferred = one("SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = 'ctrg_chain_actions_mint_claim_reserved'")
        assert "AFTER INSERT" in deferred and "DEFERRABLE INITIALLY DEFERRED" in deferred and "MINT_CLAIM" in deferred
        guard = one("SELECT pg_get_triggerdef(oid) FROM pg_trigger WHERE tgname = 'trg_faucet_claims_guard'")
        assert "BEFORE INSERT OR UPDATE" in guard and "FOR EACH ROW" in guard
        for function in ("fn_faucet_claims_guard", "fn_chain_actions_mint_claim_reserved"):
            secdef, config = c.execute(
                text("SELECT prosecdef, proconfig FROM pg_proc WHERE proname = :n"), {"n": function}
            ).one()
            assert secdef is False and config == ["search_path=pg_catalog"]


# --- FS-21 the relay's read-only reservation check ------------------------------------


class _ReadFails(PostgresUnitOfWork):
    def read(self, work, *, report=None):  # noqa: ANN001, ANN201
        from gpu_marketplace.repositories.unit_of_work import DependencyUnavailable

        raise DependencyUnavailable


def test_fs21_a_matching_reserved_claim_is_verified_with_exactly_its_identity(
    store: PostgresFaucetStore, database: Engine
) -> None:
    made = call(new_account(database))
    assert reserve(store, made).result is ReserveResult.RESERVED
    result = store.verify_reservation(made.action.obligation_id, made.action.action_id, TOKEN)
    assert result == VerifiedReservation(made.action.obligation_id, made.action.action_id, TOKEN)
    assert [f for f in VerifiedReservation.__dataclass_fields__] == ["obligation_id", "claim_id", "deployment"]


@pytest.mark.parametrize("field", ["obligation", "action", "contract", "deployment", "chain"])
def test_fs21_any_mismatched_identity_is_not_verified(store: PostgresFaucetStore, database: Engine, field: str) -> None:
    made = call(new_account(database))
    assert reserve(store, made).result is ReserveResult.RESERVED
    obligation, action, token = made.action.obligation_id, made.action.action_id, TOKEN
    if field == "obligation":
        obligation = uuid4()
    elif field == "action":
        action = b"\x0a" * 32
    elif field == "contract":
        token = DeploymentKey(token.chain_id, b"\x31" * 20, token.deployment_id)
    elif field == "deployment":
        token = DeploymentKey(token.chain_id, token.contract, b"\x32" * 32)
    else:
        token = DeploymentKey(token.chain_id + 1, token.contract, token.deployment_id)
    assert store.verify_reservation(obligation, action, token) is NotVerified.NOT_FOUND


def test_fs21_a_missing_claim_and_a_closed_claim_are_not_verified(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    made = call(new_account(database))
    assert store.verify_reservation(made.action.obligation_id, made.action.action_id, TOKEN) is NotVerified.NOT_FOUND
    assert reserve(store, made).result is ReserveResult.RESERVED
    close_action(database, made.action.action_id, "SUCCEEDED")
    assert make_finisher().finish_claim(made.action.action_id, 1) is FinishResult.MINTED
    assert store.verify_reservation(made.action.obligation_id, made.action.action_id, TOKEN) is NotVerified.NOT_RESERVED


def test_fs21_a_failed_read_or_a_malformed_input_is_never_verified(
    store: PostgresFaucetStore, make_store: Callable[..., PostgresFaucetStore], database: Engine
) -> None:
    made = call(new_account(database))
    assert reserve(store, made).result is ReserveResult.RESERVED
    failing = make_store(_ReadFails)
    assert failing.verify_reservation(made.action.obligation_id, made.action.action_id, TOKEN) is NotVerified.UNAVAILABLE
    assert store.verify_reservation("not-a-uuid", made.action.action_id, TOKEN) is NotVerified.UNAVAILABLE  # type: ignore[arg-type]
    assert store.verify_reservation(made.action.obligation_id, b"\x01", TOKEN) is NotVerified.UNAVAILABLE


# --- FS-22 a quarantined closed action never frees or mints ---------------------------


@pytest.mark.parametrize("action_state", ["SUCCEEDED", "NOT_APPLICABLE"])
def test_fs22_a_quarantined_terminal_action_keeps_the_claim_reserved(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine,
    manager: Engine, action_state: str,
) -> None:
    claim = reserved_claim(store, database)
    close_action(database, claim, action_state, quarantined=True)
    assert make_finisher().finish_claim(claim, 1) is FinishResult.STILL_OPEN
    target = "MINTED" if action_state == "SUCCEEDED" else "RELEASED"
    assert constraint(refused(manager, _UPDATE, state=target, version=2, claim=claim)) == "trg_faucet_claims_guard"
    state = store.read_claim_by_id(claim)
    assert (state.state, state.version) == (ClaimStatus.RESERVED, 1)


@pytest.mark.parametrize(("action_state", "expected"), [("SUCCEEDED", FinishResult.MINTED), ("NOT_APPLICABLE", FinishResult.RELEASED)])
def test_fs22_an_ordinary_close_still_mints_or_releases(
    store: PostgresFaucetStore, make_finisher: Callable[..., PostgresFaucetStore], database: Engine,
    action_state: str, expected: FinishResult,
) -> None:
    claim = reserved_claim(store, database)
    close_action(database, claim, action_state)
    assert make_finisher().finish_claim(claim, 1) is expected


def test_fs22_manager_chain_action_reads_match_the_approved_cumulative_acl(database: Engine, script) -> None:  # noqa: ANN001, F811
    query = (
        "SELECT string_agg(a.attname, ' ' ORDER BY a.attname) FROM pg_attribute a"
        " WHERE a.attrelid = 'public.chain_actions'::regclass AND a.attnum > 0 AND NOT a.attisdropped"
        " AND has_column_privilege(:role, 'public.chain_actions'::regclass, a.attnum, 'SELECT')"
    )
    read_set = "id chain_id target_contract deployment_id action_id kind expected_digest obligation_id call_fingerprint state"
    manager_reads = set(read_set.split())
    for revision in (
        "0025_provider_registrations",
        "0027_settlement_obligation",
        "0029_provider_quarantine_guard",
    ):
        manager_reads.update(
            column
            for group, privilege, table, columns in script.get_revision(revision).module.RUNTIME_GRANTS
            if (group, privilege, table) == ("gpm_manager_rw", "SELECT", "chain_actions")
            for column in columns
        )
    with database.connect() as c:
        def columns(role: str) -> set[str]:
            return set((c.execute(text(query), {"role": role}).scalar() or "").split())

        assert columns("gpm_manager_rw") == manager_reads
        assert columns("gpm_manager_app") == manager_reads
        assert columns("gpm_api_rw") == set(read_set.split())
        assert columns("gpm_api_app") == set(read_set.split())
        assert "quarantine_reason" not in columns("gpm_indexer_rw")
