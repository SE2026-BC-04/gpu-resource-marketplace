"""B04B-P native tests BP-01 to BP-17 and the R295-01 to R295-06 regressions for ``0025_provider_registrations``.

The disposable database is migrated to ``head`` with Alembic, so the revision is exercised as shipped (preflight, grants,
guards, readback). Only the disposable cluster that passes ``db_safety.py`` is used; otherwise they are NOT_RUN.

Roles: the API and the Manager use their real logins. ``gpm_indexer_app`` does not exist yet (``0020`` creates the group
only), so the Indexer is the group ``gpm_indexer_rw`` entered with ``SET LOCAL ROLE`` on the owner connection, the same
way the ``0020`` tests do it. That is NOT authenticated Indexer login evidence. The Indexer observation, the registry
events and the relay actions are disposable fixtures written by ``Scene``; they are not integrated evidence from
TV1/Agent C, TV3 or TV4. Barriers are advisory-lock waits observed in ``pg_stat_activity``, not sleeps.

Written, not verified: CI is the test run.
"""

from __future__ import annotations

import itertools
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from gpu_marketplace.common import rollout_readiness as readiness
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.common.rollout_readiness import ProblemCode
from gpu_marketplace.repositories.provider_registrations import reconcile_pending_in
from test_admin_aggregate_grants_postgres import API_LOGIN
from test_rollout_readiness_postgres import (  # noqa: F401 - owner, logins, rolled_out and script are fixtures
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)
from test_schema_constraints import add_worker, violated

PARENT_REVISION = "0024_listing_versions"
REVISION = "0025_provider_registrations"
HEAD = "0029_provider_quarantine_guard"  # the quarantine revision; the database fixture advances to 0030
CURRENT_HEAD = "0031_dispute_evidence_version"

CHAIN = 11155111
REGISTRY = b"\x66" * 20
ESCROW_CONTRACT = b"\x11" * 20
DEPLOYMENT = b"\x22" * 32
STREAM = {"chain": CHAIN, "contract": REGISTRY, "deployment": DEPLOYMENT}
WALLET = b"\x44" * 20
OTHER_WALLET = b"\x55" * 20
GUARD = "trg_provider_registrations_guard"
EVIDENCE_GUARD = "trg_indexer_stream_verifications_guard"
INDEXER, MANAGER, API = "gpm_indexer_rw", "gpm_manager_rw", "gpm_api_rw"
TABLES = ("provider_registrations", "indexer_stream_verifications")

# topic0 of GPURegistry (abi/signatures.json)
TOPIC0 = {
    "REGISTER": bytes.fromhex("92afd7cab1ef5403ef75cd35b9a572550bc48b3c0ba16288db6a90ce0ffeb2d2"),
    "UPDATE": bytes.fromhex("51d6900ace108933d62c839dfd6510f0ae5690a8c4efbe9b2b7db5858e9a0fc1"),
    "DEACTIVATE": bytes.fromhex("a6f8aa18403defc236aa9c2c084d7904102f9e5d6739d43e2bd1a8e4161ecdfc"),
    "REACTIVATE": bytes.fromhex("608ce237c120f570457d3976ee35a327afd58fa4cb2ad526cc1f119e353f3091"),
}

PROVIDER_COLUMNS = (
    "id worker_id chain_id contract deployment_id provider_ref chain_version chain_active wallet wallet_binding_id"
    " wallet_binding_version block_number tx_hash log_index version pending_action_id pending_kind pending_action_digest"
    " pending_expected_version pending_binding_id pending_binding_version pending_wallet"
).split()
PENDING = (
    "pending_action_id pending_kind pending_action_digest pending_expected_version pending_binding_id"
    " pending_binding_version pending_wallet"
).split()
FINALIZED = (
    "chain_version chain_active wallet wallet_binding_id wallet_binding_version block_number tx_hash log_index"
).split()
EVIDENCE_COLUMNS = (
    "chain_id contract deployment_id verified_block_number verified_block_hash verified_generation verified_at"
).split()

# Reference read for the future store: nothing in it is a port or a DTO. A row comes back only when the provider state is
# current; no row is PROVIDER_STALE. :bound is the configured freshness bound in seconds (PENDING_PARAMS): absent refuses.
CURRENT_READ = """
SELECT p.id FROM public.provider_registrations AS p
JOIN public.workers AS w ON w.id = p.worker_id
JOIN public.wallet_bindings AS b ON b.id = p.wallet_binding_id
JOIN public.indexer_checkpoints AS c
    ON c.chain_id = p.chain_id AND c.contract = p.contract AND c.deployment_id = p.deployment_id
JOIN public.indexer_stream_verifications AS v
    ON v.chain_id = p.chain_id AND v.contract = p.contract AND v.deployment_id = p.deployment_id
WHERE p.chain_id = :chain AND p.contract = :contract AND p.deployment_id = :deployment
    AND p.worker_id = :worker AND p.provider_ref = :ref
    AND p.chain_version >= 1 AND p.chain_active AND p.chain_version = :version AND p.wallet = :payee
    AND p.pending_action_id IS NULL
    AND b.state = 'ACTIVE' AND b.user_id = w.user_id AND b.chain_id = p.chain_id
    AND b.version = p.wallet_binding_version AND b.address = p.wallet
    AND c.quarantine_reason IS NULL AND c.block_number >= p.block_number
    AND v.verified_block_number = c.block_number AND v.verified_block_hash = c.block_hash
    AND v.verified_generation = c.generation
    AND CAST(:bound AS double precision) IS NOT NULL
    AND v.verified_at > clock_timestamp() - make_interval(secs => CAST(:bound AS double precision))
"""


def h(number: int) -> bytes:
    return number.to_bytes(32, "big")


def guard_refusal(call, constraint: str = GUARD) -> None:  # noqa: ANN001
    with pytest.raises(DBAPIError) as caught:
        call()
    assert caught.value.orig.diag.constraint_name == constraint, caught.value.orig


def privilege_refusal(call) -> None:  # noqa: ANN001
    with pytest.raises(DBAPIError) as caught:
        call()
    assert caught.value.orig.sqlstate == "42501", caught.value.orig


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:  # noqa: F811
    command.upgrade(alembic_config, "head")
    return owner


@pytest.fixture
def manager_engine(database: Engine, logins: Logins) -> Engine:  # noqa: F811
    return logins.track(create_engine(logins.url(MANAGER_LOGIN)))


@pytest.fixture
def api_engine(database: Engine, logins: Logins) -> Engine:  # noqa: F811
    return logins.track(create_engine(logins.url(API_LOGIN)))


class Scene:
    """One registry stream at block 10, one Worker with an ACTIVE binding, and helpers for both writers."""

    def __init__(self, owner: Engine, manager: Engine) -> None:
        self.owner = owner
        self.manager = manager
        self.head = 10
        self.counter = 0
        self.row_id = str(uuid4())
        self.ref = h(0x7EF)
        with owner.begin() as connection:
            self.user_id, self.worker_id = add_worker(connection)
            self.binding_id, self.binding_version = self.bind(connection, WALLET)
            self.add_block(connection, 10)
            connection.execute(
                text(
                    "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                    " block_number, block_hash) VALUES (:chain, :contract, :deployment, 10, 10, :hash)"
                ),
                STREAM | {"hash": h(10)},
            )

    # --- fixtures of the surrounding tables -------------------------------------------

    def bind(self, connection: Connection, address: bytes, user_id: str | None = None) -> tuple[str, int]:
        binding_id = str(uuid4())
        user = user_id or self.user_id
        version = connection.execute(
            text("SELECT COALESCE(max(version), 0) + 1 FROM wallet_bindings WHERE user_id = :u AND chain_id = :c"),
            {"u": user, "c": CHAIN},
        ).scalar_one()
        connection.execute(
            text(
                "INSERT INTO wallet_bindings (id, user_id, chain_id, address, version)"
                " VALUES (:id, :user, :chain, :address, :version)"
            ),
            {"id": binding_id, "user": user, "chain": CHAIN, "address": address, "version": version},
        )
        return binding_id, version

    def revoke(self, binding_id: str) -> None:
        with self.owner.begin() as connection:
            connection.execute(
                text("UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp() WHERE id = :id"),
                {"id": binding_id},
            )

    def rebind(self, address: bytes) -> tuple[str, int]:
        with self.owner.begin() as connection:
            connection.execute(
                text(
                    "UPDATE wallet_bindings SET state = 'REVOKED', revoked_at = clock_timestamp()"
                    " WHERE user_id = :u AND chain_id = :c AND state = 'ACTIVE'"
                ),
                {"u": self.user_id, "c": CHAIN},
            )
            return self.bind(connection, address)

    def add_block(self, connection: Connection, number: int) -> None:
        connection.execute(
            text(
                "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash, parent_hash,"
                " block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash, :parent, :number)"
            ),
            STREAM | {"number": number, "hash": h(number), "parent": h(number - 1)},
        )

    def new_action(self, kind: str, obligation: str | None = None) -> tuple[bytes, bytes]:
        self.counter += 1
        action_id, digest = h(0xA000 + self.counter), h(0xD000 + self.counter)
        with self.owner.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind,"
                    " selector, calldata, call_fingerprint, expected_digest, business_id, obligation_id) VALUES"
                    " (:id, :chain, :contract, :deployment, :action, :kind, :selector, :calldata, :fingerprint,"
                    " :digest, :business, :obligation)"
                ),
                STREAM
                | {
                    "id": str(uuid4()),
                    "action": action_id,
                    "kind": f"{kind}_PROVIDER",
                    "selector": b"\x01\x02\x03\x04",
                    "calldata": b"\x01\x02\x03\x04" + h(self.counter),
                    "fingerprint": b"\x00" * 32,
                    "digest": digest,
                    "business": h(0xB000 + self.counter),
                    "obligation": obligation or self.row_id,
                },
            )
        return action_id, digest

    # --- the Manager --------------------------------------------------------------------

    def manager_locks(self, connection: Connection, kind: str, omit: tuple[str, ...] = ()) -> None:
        """The Manager's order: the Worker fence (shared), the registry stream fence, then the account wallet lock."""
        if "worker" not in omit:
            connection.execute(
                text("SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"),
                {"w": self.worker_id},
            ).scalar_one_or_none()
        if "stream" not in omit:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
        if kind != "DEACTIVATE" and "wallet" not in omit:
            connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"wallet:{self.user_id}:{CHAIN}"}
            ).scalar_one_or_none()

    def row(self) -> dict[str, object]:
        with self.owner.connect() as connection:
            return dict(
                connection.execute(text("SELECT * FROM provider_registrations WHERE id = :id"), {"id": self.row_id})
                .mappings()
                .one()
            )

    def register(self, *, binding: str | None = None, wallet: bytes = WALLET, action: tuple[bytes, bytes] | None = None):
        action_id, digest = action or self.new_action("REGISTER")
        with self.manager.begin() as connection:
            self.manager_locks(connection, "REGISTER")
            connection.execute(
                text(
                    "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id,"
                    " provider_ref, pending_action_id, pending_kind, pending_action_digest, pending_expected_version,"
                    " pending_binding_id, pending_binding_version, pending_wallet) VALUES (:id, :worker, :chain,"
                    " :contract, :deployment, :ref, :action, 'REGISTER', :digest, 0, :binding, :bversion, :wallet)"
                ),
                STREAM
                | {
                    "id": self.row_id,
                    "worker": self.worker_id,
                    "ref": self.ref,
                    "action": action_id,
                    "digest": digest,
                    "binding": binding or self.binding_id,
                    "bversion": self.binding_version,
                    "wallet": wallet,
                },
            )
        return action_id, digest

    def prepare(
        self,
        kind: str,
        *,
        binding: str | None = None,
        bversion: int | None = None,
        wallet: bytes | None = None,
        expected: int | None = None,
        action: tuple[bytes, bytes] | None = None,
        connection: Connection | None = None,
    ) -> tuple[bytes, bytes]:
        action_id, digest = action or self.new_action(kind)
        current = self.row()
        deactivate = kind == "DEACTIVATE"
        values = {
            "id": self.row_id,
            "action": action_id,
            "kind": kind,
            "digest": digest,
            "expected": current["chain_version"] if expected is None else expected,
            "binding": None if deactivate else (binding or self.binding_id),
            "bversion": None if deactivate else (bversion or self.binding_version),
            "wallet": None if deactivate else (wallet or WALLET),
        }
        statement = text(
            "UPDATE provider_registrations SET version = version + 1, pending_action_id = :action,"
            " pending_kind = :kind, pending_action_digest = :digest, pending_expected_version = :expected,"
            " pending_binding_id = :binding, pending_binding_version = :bversion, pending_wallet = :wallet"
            " WHERE id = :id"
        )
        if connection is not None:
            self.manager_locks(connection, kind)
            connection.execute(statement, values)
        else:
            with self.manager.begin() as own:
                self.manager_locks(own, kind)
                own.execute(statement, values)
        return action_id, digest

    # --- the Indexer --------------------------------------------------------------------

    def event(
        self,
        connection: Connection,
        kind: str,
        *,
        version: int,
        action_id: bytes,
        digest: bytes,
        ref: bytes | None = None,
        wallet: bytes = WALLET,
        topic0: bytes | None = None,
        data: bytes | None = None,
        topics: list[bytes] | None = None,
    ) -> tuple[int, bytes]:
        """A finalized block with one registry event, and the checkpoint advanced over it."""
        self.head += 1
        number = self.head
        self.add_block(connection, number)
        shape = [topic0 or TOPIC0[kind], ref or self.ref]
        if kind != "DEACTIVATE":
            shape.append(b"\x00" * 12 + wallet)
        shape.append(action_id)
        tx = h(9000 + number)
        connection.execute(
            text(
                "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number,"
                " block_hash, topics, data, action_id, action_digest) VALUES (:chain, :tx, 0, :contract, :deployment,"
                " :number, :hash, :topics, :data, :action, :digest)"
            ),
            STREAM
            | {
                "tx": tx,
                "number": number,
                "hash": h(number),
                "topics": topics or shape,
                "data": data if data is not None else version.to_bytes(32, "big") + digest,
                "action": action_id,
                "digest": digest,
            },
        )
        connection.execute(text(fence_sql(False))).scalar_one_or_none()  # a checkpoint advance holds the stream fence
        connection.execute(
            text(
                "UPDATE indexer_checkpoints SET block_number = :number, block_hash = :hash"
                " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment"
            ),
            STREAM | {"number": number, "hash": h(number)},
        )
        return number, tx

    def finalize(
        self,
        connection: Connection,
        *,
        set_: dict[str, object] | None = None,
        event: dict[str, object] | None = None,
        between=None,  # noqa: ANN001 - runs after the event is stored and before the projection is written
        verify: bool = True,
    ) -> None:
        """One verified finalized event of the pending action, projected by the Indexer in the same transaction."""
        connection.execute(text(fence_sql(False))).scalar_one_or_none()  # the Indexer takes the stream fence first
        row = dict(
            connection.execute(text("SELECT * FROM provider_registrations WHERE id = :id"), {"id": self.row_id})
            .mappings()
            .one()
        )
        kind = row["pending_kind"]
        version = row["chain_version"] + 1
        wallet = row["wallet"] if kind == "DEACTIVATE" else row["pending_wallet"]
        arguments = {
            "version": version,
            "action_id": row["pending_action_id"],
            "digest": row["pending_action_digest"],
            "wallet": wallet,
        } | (event or {})
        number, tx = self.event(connection, kind, **arguments)  # type: ignore[arg-type]
        if verify:
            self.verify(connection)  # the observation of the checkpoint the event is now below
        if between is not None:
            between(connection)
        values = {
            "chain_version": version,
            "chain_active": kind != "DEACTIVATE",
            "wallet": wallet,
            "wallet_binding_id": row["wallet_binding_id"] if kind == "DEACTIVATE" else row["pending_binding_id"],
            "wallet_binding_version": row["wallet_binding_version"]
            if kind == "DEACTIVATE"
            else row["pending_binding_version"],
            "block_number": number,
            "tx_hash": tx,
            "log_index": 0,
        } | (set_ or {})
        assignments = ", ".join(f"{column} = :{column}" for column in values)
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        connection.execute(
            text(
                f"UPDATE provider_registrations SET {assignments}, version = version + 1, pending_action_id = NULL,"
                " pending_kind = NULL, pending_action_digest = NULL, pending_expected_version = NULL,"
                " pending_binding_id = NULL, pending_binding_version = NULL, pending_wallet = NULL WHERE id = :id"
            ),
            values | {"id": self.row_id},
        )

    def apply(self, **kwargs: object) -> None:
        with self.owner.begin() as connection:
            self.finalize(connection, **kwargs)  # type: ignore[arg-type]

    def verify(self, connection: Connection | None = None) -> None:
        """The Indexer's freshness evidence for the checkpoint as it is now; the first call inserts, later ones renew."""

        def write(target: Connection) -> None:
            target.execute(text(fence_sql(False))).scalar_one_or_none()
            target.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            checkpoint = target.execute(
                text(
                    "SELECT block_number, block_hash, generation FROM indexer_checkpoints"
                    " WHERE chain_id = :chain AND contract = :contract AND deployment_id = :deployment"
                ),
                STREAM,
            ).one()
            updated = target.execute(
                text(
                    "UPDATE indexer_stream_verifications SET verified_block_number = :n, verified_block_hash = :h,"
                    " verified_generation = :g WHERE chain_id = :chain AND contract = :contract"
                    " AND deployment_id = :deployment"
                ),
                STREAM | {"n": checkpoint.block_number, "h": bytes(checkpoint.block_hash), "g": checkpoint.generation},
            )
            if updated.rowcount == 0:
                target.execute(
                    text(
                        "INSERT INTO indexer_stream_verifications (chain_id, contract, deployment_id,"
                        " verified_block_number, verified_block_hash, verified_generation) VALUES (:chain, :contract,"
                        " :deployment, :n, :h, :g)"
                    ),
                    STREAM | {"n": checkpoint.block_number, "h": bytes(checkpoint.block_hash), "g": checkpoint.generation},
                )
            target.execute(text("RESET ROLE"))

        if connection is not None:
            write(connection)
            return
        with self.owner.begin() as own:
            write(own)

    def registered(self) -> None:
        """Version 1, active, wallet WALLET, with fresh evidence."""
        self.register()
        self.apply()
        self.verify()

    def current(self, connection: Connection, *, bound: float | None = 60.0, **overrides: object) -> bool:
        values = (
            STREAM
            | {
                "worker": self.worker_id,
                "ref": self.ref,
                "version": 1,
                "payee": WALLET,
                "bound": bound,
            }
            | overrides
        )
        return connection.execute(text(CURRENT_READ), values).first() is not None

    def read(self, *, bound: float | None = 60.0, **overrides: object) -> bool:
        with self.owner.connect() as connection:
            return self.current(connection, bound=bound, **overrides)


@pytest.fixture
def scene(database: Engine, manager_engine: Engine) -> Scene:
    return Scene(database, manager_engine)


@pytest.fixture
def registered(scene: Scene) -> Scene:
    scene.registered()
    return scene


# --- BP-01 -------------------------------------------------------------------------------


def test_bp01_upgrade_is_empty_and_downgrade_refuses_evidence_then_removes_everything(
    scene: Scene, alembic_config: Config
) -> None:
    owner = scene.owner
    script = ScriptDirectory.from_config(alembic_config)
    assert script.get_heads() == ["0031_dispute_evidence_version"]
    assert script.get_revision(HEAD).down_revision == "0028_dispute_authority"
    assert script.get_revision("0027_settlement_obligation").down_revision == "0026_b_admit_admission"
    assert script.get_revision("0026_b_admit_admission").down_revision == REVISION
    assert script.get_revision("0028_dispute_authority").down_revision == "0027_settlement_obligation"
    assert script.get_revision(REVISION).down_revision == PARENT_REVISION
    with owner.connect() as connection:
        for table in TABLES:
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0
        assert readiness.provider_quarantine_problems(connection) == []
    scene.registered()

    # the downgrade preserves stored rows: it refuses as a whole while any exists
    with pytest.raises(RuntimeError, match="evidence"):
        command.downgrade(alembic_config, PARENT_REVISION)
    with owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM provider_registrations")).scalar_one() == 1
        # The refused downgrade leaves the fixture's head intact.
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == CURRENT_HEAD

    with owner.begin() as connection:
        connection.execute(text("DELETE FROM provider_registrations"))
    with pytest.raises(RuntimeError, match="evidence"):
        command.downgrade(alembic_config, PARENT_REVISION)
    with owner.begin() as connection:
        connection.execute(text("DELETE FROM indexer_stream_verifications"))
    command.downgrade(alembic_config, PARENT_REVISION)
    with owner.connect() as connection:
        left = connection.execute(
            text(
                "SELECT (SELECT count(*) FROM pg_class WHERE relname = ANY(:tables)),"
                " (SELECT count(*) FROM pg_proc WHERE proname IN ('fn_provider_registrations_guard',"
                " 'fn_indexer_stream_verifications_guard', 'fn_indexer_checkpoints_fence')),"
                " (SELECT count(*) FROM pg_trigger WHERE tgname = 'trg_indexer_checkpoints_fence')"
            ),
            {"tables": list(TABLES)},
        ).one()
        assert tuple(left) == (0, 0, 0)
        assert "user_id" not in held(connection, MANAGER, "workers", "SELECT")
        assert "precondition_code" not in held(connection, MANAGER, "chain_actions", "SELECT")  # exactly that grant is revoked
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == PARENT_REVISION

    command.upgrade(alembic_config, "head")  # and the revision installs again, with nothing left over
    with owner.connect() as connection:
        assert readiness.provider_quarantine_problems(connection) == []
        assert "user_id" in held(connection, MANAGER, "workers", "SELECT")
        assert "precondition_code" in held(connection, MANAGER, "chain_actions", "SELECT")
        assert "quarantine_reason" in held(connection, MANAGER, "chain_actions", "SELECT")


# --- BP-02 -------------------------------------------------------------------------------

EXPECTED = {
    API: {"provider_registrations": {"SELECT": PROVIDER_COLUMNS}, "indexer_stream_verifications": {"SELECT": EVIDENCE_COLUMNS}},
    MANAGER: {
        "provider_registrations": {
            "SELECT": PROVIDER_COLUMNS,
            "INSERT": "id worker_id chain_id contract deployment_id provider_ref".split() + PENDING,
            "UPDATE": ["version", *PENDING],
        },
        "indexer_stream_verifications": {"SELECT": EVIDENCE_COLUMNS},
    },
    INDEXER: {
        "provider_registrations": {"SELECT": PROVIDER_COLUMNS, "UPDATE": [*FINALIZED, "version", *PENDING]},
        "indexer_stream_verifications": {
            "SELECT": EVIDENCE_COLUMNS,
            "INSERT": "chain_id contract deployment_id verified_block_number verified_block_hash verified_generation".split(),
            "UPDATE": "verified_block_number verified_block_hash verified_generation".split(),
        },
    },
}


def held(connection: Connection, role: str, table: str, privilege: str) -> set[str]:
    rows = connection.execute(
        text(
            "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = CAST(:table AS regclass) AND a.attnum > 0"
            " AND NOT a.attisdropped AND has_column_privilege(:role, a.attrelid, a.attnum, :privilege)"
        ),
        {"table": f"public.{table}", "role": role, "privilege": privilege},
    )
    return set(rows.scalars())


@pytest.mark.parametrize("role", (API, MANAGER, INDEXER, API_LOGIN, MANAGER_LOGIN, "gpm_relay_rw", "gpm_provision_rw", "gpm_purge_rw"))
def test_bp02_the_grant_matrix_is_exact_for_groups_and_real_logins(database: Engine, logins: Logins, role: str) -> None:  # noqa: F811
    group = {API_LOGIN: API, MANAGER_LOGIN: MANAGER}.get(role, role)
    with database.connect() as connection:
        if not connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
            pytest.skip(f"role {role} does not exist on this cluster (named missing dependency: role bootstrap)")
        for table in TABLES:
            for privilege in ("SELECT", "INSERT", "UPDATE"):
                expected = set(EXPECTED.get(group, {}).get(table, {}).get(privilege, ()))
                assert held(connection, role, table, privilege) == expected, (role, table, privilege)
            for privilege in ("DELETE", "TRUNCATE", "REFERENCES", "TRIGGER"):
                assert not connection.execute(
                    text("SELECT has_table_privilege(:r, CAST(:t AS regclass), :p)"),
                    {"r": role, "t": f"public.{table}", "p": privilege},
                ).scalar_one(), (role, table, privilege)


def test_bp02_the_only_grants_outside_the_two_tables_are_the_managers_two_column_reads(database: Engine) -> None:
    with database.connect() as connection:
        # workers.user_id (to match a binding with the Worker's account) and chain_actions.precondition_code (the no-event clear)
        assert held(connection, MANAGER, "chain_actions", "SELECT") >= {"state", "precondition_code"}
        assert not {"calldata", "selector", "business_id"} & held(connection, MANAGER, "chain_actions", "SELECT")
        assert held(connection, MANAGER, "workers", "SELECT") >= {"id", "security_hold", "security_hold_version", "user_id"}
        assert "user_id" not in held(connection, INDEXER, "workers", "SELECT")
        assert held(connection, MANAGER, "workers", "UPDATE") == set()


def test_bp02_nothing_is_granted_on_the_whole_table_or_to_public(database: Engine) -> None:
    with database.connect() as connection:
        entries = connection.execute(
            text(
                "SELECT c.relname, a.grantee, a.privilege_type FROM pg_class c"
                " CROSS JOIN LATERAL aclexplode(c.relacl) AS a"
                " WHERE c.relname = ANY(:tables) AND a.grantee <> c.relowner"
            ),
            {"tables": list(TABLES)},
        ).all()
        functions = connection.execute(
            text(
                "SELECT p.proname FROM pg_proc p WHERE p.proname IN ('fn_provider_registrations_guard',"
                " 'fn_indexer_stream_verifications_guard', 'fn_indexer_checkpoints_fence')"
                " AND has_function_privilege('public', p.oid, 'EXECUTE')"
            )
        ).all()
    assert entries == []
    assert functions == []


# --- BP-03, BP-04 -----------------------------------------------------------------------


def base_values(scene: Scene) -> dict[str, object]:
    return STREAM | {
        "id": str(uuid4()),
        "worker": scene.worker_id,
        "ref": h(0x100),
        "version": 1,
    }


INSERT_PLAIN = (
    "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref, version)"
    " VALUES (:id, :worker, :chain, :contract, :deployment, :ref, :version)"
)


def test_bp03_shape_checks_hold_for_every_writer_even_with_the_guard_out_of_the_way(scene: Scene) -> None:
    base = base_values(scene)
    with scene.owner.begin() as connection:
        # The guard is disabled inside this transaction only, so the table CHECKs are what is being exercised.
        connection.execute(text(f"ALTER TABLE provider_registrations DISABLE TRIGGER {GUARD}"))
        for overrides, expected in (
            ({"ref": b"\x01" * 31}, "ck_provider_registrations_identity"),
            ({"ref": b"\x00" * 32}, "ck_provider_registrations_identity"),
            ({"contract": b"\x00" * 20}, "ck_provider_registrations_identity"),
            ({"deployment": b"\x01" * 31}, "ck_provider_registrations_identity"),
            ({"version": 0}, "ck_provider_registrations_projection"),
        ):
            assert violated(connection, INSERT_PLAIN, **(base | overrides)) == expected, overrides
        for assignments, expected in (
            ("chain_version = 1", "ck_provider_registrations_projection"),  # a version without any event
            ("chain_active = true", "ck_provider_registrations_projection"),  # active while version 0
            ("chain_version = -1", "ck_provider_registrations_projection"),
            ("wallet = decode(repeat('44', 20), 'hex')", "ck_provider_registrations_projection"),  # partial projection
            ("pending_kind = 'REGISTER'", "ck_provider_registrations_pending"),  # partial pending
            (
                "pending_action_id = decode(repeat('00', 32), 'hex'), pending_kind = 'REGISTER',"
                " pending_action_digest = decode(repeat('01', 32), 'hex'), pending_expected_version = 0",
                "ck_provider_registrations_pending",
            ),
            (
                "pending_action_id = decode(repeat('01', 32), 'hex'), pending_kind = 'UPDATE',"
                " pending_action_digest = decode(repeat('01', 32), 'hex'), pending_expected_version = 0,"
                " pending_binding_version = 1, pending_wallet = decode(repeat('44', 20), 'hex')",
                "ck_provider_registrations_pending",
            ),
        ):
            statement = (
                "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref)"
                " VALUES (:id, :worker, :chain, :contract, :deployment, :ref)"
            )
            probe = connection.begin_nested()
            connection.execute(text(statement), base)
            assert violated(connection, f"UPDATE provider_registrations SET {assignments} WHERE id = :id", id=base["id"]) == expected, assignments
            probe.rollback()


def test_bp04_uniqueness_per_deployment(scene: Scene) -> None:
    base = base_values(scene)
    other = STREAM | {"deployment": b"\x23" * 32}
    with scene.owner.begin() as connection:
        connection.execute(text(f"ALTER TABLE provider_registrations DISABLE TRIGGER {GUARD}"))
        connection.execute(text(INSERT_PLAIN), base)
        assert violated(connection, INSERT_PLAIN, **(base | {"id": str(uuid4()), "worker": scene.worker_id, "ref": base["ref"]})) == "uq_provider_registrations_ref"
        assert violated(connection, INSERT_PLAIN, **(base | {"id": str(uuid4()), "ref": h(0x101)})) == "uq_provider_registrations_worker"
        # another registry deployment may hold the same reference and the same Worker
        connection.execute(text(INSERT_PLAIN), base | {"id": str(uuid4()), "deployment": other["deployment"]})


# --- BP-05 -------------------------------------------------------------------------------


def test_bp05_register_update_deactivate_reactivate_project_with_exact_plus_one_versions(scene: Scene) -> None:
    scene.register()
    assert scene.row()["pending_kind"] == "REGISTER" and scene.row()["chain_version"] == 0
    scene.apply()
    row = scene.row()
    assert (row["chain_version"], row["chain_active"], bytes(row["wallet"]), row["pending_action_id"]) == (1, True, WALLET, None)
    assert row["wallet_binding_id"] is not None and str(row["wallet_binding_id"]) == scene.binding_id

    new_binding, new_version = scene.rebind(OTHER_WALLET)
    scene.prepare("UPDATE", binding=new_binding, bversion=new_version, wallet=OTHER_WALLET)
    scene.apply()
    row = scene.row()
    assert (row["chain_version"], bytes(row["wallet"]), str(row["wallet_binding_id"]), row["wallet_binding_version"]) == (
        2, OTHER_WALLET, new_binding, new_version
    )

    scene.prepare("DEACTIVATE")
    scene.apply()
    row = scene.row()
    assert (row["chain_version"], row["chain_active"], bytes(row["wallet"])) == (3, False, OTHER_WALLET)
    assert str(row["wallet_binding_id"]) == new_binding

    scene.prepare("REACTIVATE", binding=new_binding, bversion=new_version, wallet=OTHER_WALLET)
    scene.apply()
    row = scene.row()
    assert (row["chain_version"], row["chain_active"]) == (4, True)


def test_bp05_each_wrong_event_is_refused_and_leaves_the_row_open(scene: Scene) -> None:
    scene.register()
    action_id, digest = scene.row()["pending_action_id"], scene.row()["pending_action_digest"]
    wrong = {
        "skipped version": {"set_": {"chain_version": 2}, "event": {"version": 2}},
        "event version is not the next": {"event": {"data": (3).to_bytes(32, "big") + bytes(digest)}},
        "foreign ref": {"event": {"ref": h(0x999)}},
        "wrong action id": {"event": {"action_id": h(0x998)}},
        "wrong digest": {"event": {"digest": h(0x997)}},
        "wrong topic0": {"event": {"topic0": TOPIC0["UPDATE"]}},
        "wrong wallet in the event": {"event": {"wallet": OTHER_WALLET}},
        "wrong wallet in the row": {"set_": {"wallet": OTHER_WALLET}},
        "wrong binding": {"set_": {"wallet_binding_version": 9}},
        "short data": {"event": {"data": b"\x01"}},
        "deactivated by a register event": {"set_": {"chain_active": False}},
    }
    for name, kwargs in wrong.items():
        guard_refusal(lambda kwargs=kwargs: scene.apply(**kwargs))  # noqa: B023
        row = scene.row()
        assert (row["chain_version"], bytes(row["pending_action_id"])) == (0, bytes(action_id)), name
        scene.head = 10  # every refused attempt rolled its block back
    guard_refusal(lambda: scene.apply(set_={"tx_hash": h(1234)}))  # an event that is not in chain_events


def test_bp05_an_update_without_a_pending_action_is_refused_and_a_replay_is_not_a_second_apply(registered: Scene) -> None:
    def second() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text("UPDATE provider_registrations SET chain_version = 2, version = version + 1 WHERE id = :id"),
                {"id": registered.row_id},
            )

    guard_refusal(second)
    assert registered.row()["chain_version"] == 1


# --- BP-06 -------------------------------------------------------------------------------


def quarantine(scene: Scene) -> None:
    with scene.owner.begin() as connection:
        connection.execute(text(fence_sql(False))).scalar_one_or_none()
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1"))


def test_bp06_a_quarantined_registry_stream_accepts_no_provider_write_and_cannot_be_cleared(registered: Scene) -> None:
    registered.prepare("DEACTIVATE")

    def quarantined_in_the_same_transaction(connection: Connection) -> None:
        connection.execute(text(fence_sql(False))).scalar_one_or_none()
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1"))
        connection.execute(text("RESET ROLE"))

    # the event is stored first, so it is the provider guard that refuses the projection of a quarantined stream
    guard_refusal(lambda: registered.apply(between=quarantined_in_the_same_transaction))
    registered.head = 11
    quarantine(registered)
    guard_refusal(lambda: registered.prepare("DEACTIVATE", action=(h(0xAAAA), h(0xBBBB))))
    row = registered.row()
    assert row["chain_version"] == 1 and row["pending_kind"] == "DEACTIVATE"

    def clear() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()  # with the fence it is 0020's own guard
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = NULL"))

    guard_refusal(clear, "trg_indexer_checkpoints_guard")
    with registered.owner.connect() as connection:
        assert connection.execute(text("SELECT quarantine_reason FROM indexer_checkpoints")).scalar_one() == "TEST"
    assert not registered.read()  # and the quote path sees a quarantined, stale stream


# --- BP-07 -------------------------------------------------------------------------------


@pytest.mark.skip(
    reason=(
        "BP-07 needs the registry-stream initialization proof, which does not exist: indexer_initialization_changes is "
        "escrow-only (change IN FUNDED/BOUND/PAID/REFUNDED) and ports.py has no typed provider change. Named dependency: "
        "TV1/Agent C A-IDX port amendment (DEC-P3-B04BP-PREPARATION-01 Q5, section 4.4)."
    )
)
def test_bp07_exact_initialization_replay_of_the_registry_stream() -> None:
    raise AssertionError("not reachable")


# --- BP-08 -------------------------------------------------------------------------------


def test_bp08_checkpoint_projection_and_pending_clear_commit_together_or_not_at_all(scene: Scene) -> None:
    scene.register()
    before_block = scene.head

    class Abandon(Exception):
        pass

    with pytest.raises(Abandon):
        with scene.owner.begin() as connection:
            scene.finalize(connection)
            raise Abandon

    scene.head = before_block
    with scene.owner.connect() as connection:
        checkpoint = connection.execute(text("SELECT block_number FROM indexer_checkpoints")).scalar_one()
        events = connection.execute(text("SELECT count(*) FROM chain_events")).scalar_one()
    row = scene.row()
    assert (checkpoint, events, row["chain_version"], row["pending_kind"]) == (10, 0, 0, "REGISTER")

    scene.apply()
    with scene.owner.connect() as connection:
        checkpoint = connection.execute(text("SELECT block_number FROM indexer_checkpoints")).scalar_one()
    row = scene.row()
    assert (checkpoint, row["chain_version"], row["pending_action_id"], row["block_number"]) == (11, 1, None, 11)


# --- BP-09 -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("assignment", "who"),
    (
        ("worker_id = :other", "owner"),
        ("provider_ref = decode(repeat('ab', 32), 'hex')", "owner"),
        ("deployment_id = decode(repeat('ab', 32), 'hex')", "owner"),
        ("contract = decode(repeat('ab', 20), 'hex')", "owner"),
        ("id = gen_random_uuid()", "owner"),
        ("worker_id = :other", "manager"),
        ("provider_ref = decode(repeat('ab', 32), 'hex')", "indexer"),
    ),
)
def test_bp09_immutable_columns_cannot_change_for_any_role(registered: Scene, assignment: str, who: str) -> None:
    _, other = add_worker_ids(registered)

    def attempt() -> None:
        engine = registered.manager if who == "manager" else registered.owner
        with engine.begin() as connection:
            if who != "manager":
                connection.execute(text(fence_sql(False))).scalar_one_or_none()
            if who == "indexer":
                connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text(f"UPDATE provider_registrations SET {assignment}, version = version + 1 WHERE id = :id"),
                {"id": registered.row_id, "other": other},
            )

    if who == "owner":
        guard_refusal(attempt)
    else:
        privilege_refusal(attempt)  # not even grantable: the column privilege stops it first


def add_worker_ids(scene: Scene) -> tuple[str, str]:
    with scene.owner.begin() as connection:
        return add_worker(connection)


def test_bp09_finalized_columns_change_only_through_a_matching_event(registered: Scene) -> None:
    def tamper(assignment: str, who: str) -> None:
        engine = registered.owner if who == "indexer" else registered.manager
        with engine.begin() as connection:
            if who == "indexer":
                connection.execute(text(fence_sql(False))).scalar_one_or_none()
                connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text(f"UPDATE provider_registrations SET {assignment}, version = version + 1 WHERE id = :id"),
                {"id": registered.row_id},
            )

    privilege_refusal(lambda: tamper("chain_active = false", "manager"))
    guard_refusal(lambda: tamper("chain_active = false", "indexer"))
    guard_refusal(lambda: tamper("wallet = decode(repeat('55', 20), 'hex')", "indexer"))
    assert registered.row()["chain_active"] is True


# --- BP-10, BP-11 -----------------------------------------------------------------------


def test_bp10_the_currentness_read_is_true_only_for_a_fresh_finalized_matching_row(registered: Scene) -> None:
    assert registered.read()
    assert not registered.read(version=2)
    assert not registered.read(payee=OTHER_WALLET)
    assert not registered.read(ref=h(0x123))
    assert not registered.read(worker=str(uuid4()))
    # registry key equal to the escrow key finds nothing: the row lives under the registry key only
    assert not registered.read(contract=ESCROW_CONTRACT)
    assert not registered.read(chain=CHAIN + 1)
    assert not registered.read(bound=None)  # the configured bound is absent


def test_bp10_refusals_for_state_binding_and_checkpoint(registered: Scene) -> None:
    owner = registered.owner
    registered.prepare("DEACTIVATE")
    assert not registered.read()  # open pending action (Q4)
    registered.apply()
    registered.verify()
    assert not registered.read()  # inactive

    registered.prepare("REACTIVATE")
    registered.apply()
    registered.verify()
    assert registered.read(version=3)

    registered.revoke(registered.binding_id)
    assert not registered.read(version=3)  # non-ACTIVE binding
    with owner.connect() as connection:
        assert connection.execute(text("SELECT chain_version FROM provider_registrations")).scalar_one() == 3


def test_bp10_a_checkpoint_ahead_of_the_evidence_or_below_the_row_is_stale(registered: Scene) -> None:
    with registered.owner.begin() as connection:
        registered.add_block(connection, registered.head + 1)
        registered.head += 1
        connection.execute(text(fence_sql(False))).scalar_one_or_none()
        connection.execute(
            text("UPDATE indexer_checkpoints SET block_number = :n, block_hash = :h"),
            {"n": registered.head, "h": h(registered.head)},
        )
    assert not registered.read()  # the evidence describes an older head: stale until verified again
    registered.verify()
    assert registered.read()


def test_bp11_freshness_is_renewed_only_by_a_matching_verification_and_expires_by_the_database_clock(registered: Scene) -> None:
    with registered.owner.connect() as connection:
        first = connection.execute(text("SELECT verified_at FROM indexer_stream_verifications")).scalar_one()
    registered.verify()  # a genuinely verified unchanged head renews
    with registered.owner.connect() as connection:
        second = connection.execute(text("SELECT verified_at FROM indexer_stream_verifications")).scalar_one()
        assert second > first
        assert connection.execute(text("SELECT pg_sleep(0.05)")) is not None
    assert not registered.read(bound=0.01)  # expired by the database clock
    assert registered.read(bound=60.0)

    # a caller cannot set the time, and cannot move the evidence off the checkpoint
    def forged() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(text("UPDATE indexer_stream_verifications SET verified_block_number = 10"))

    guard_refusal(forged, EVIDENCE_GUARD)
    privilege_refusal(
        lambda: _as_indexer(registered, "UPDATE indexer_stream_verifications SET verified_at = '2000-01-01'")
    )
    with registered.owner.connect() as connection:
        assert connection.execute(text("SELECT verified_at FROM indexer_stream_verifications")).scalar_one() >= second

    quarantine(registered)
    assert not registered.read()
    guard_refusal(lambda: registered.verify(), EVIDENCE_GUARD)  # no evidence for a quarantined stream


def _as_indexer(scene: Scene, statement: str) -> None:
    with scene.owner.begin() as connection:
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        connection.execute(text(statement))


def test_bp11_evidence_for_another_head_or_generation_is_refused(scene: Scene) -> None:
    def insert(**overrides: object) -> None:
        values = STREAM | {"n": 10, "h": h(10), "g": 0} | overrides
        with scene.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text(
                    "INSERT INTO indexer_stream_verifications (chain_id, contract, deployment_id,"
                    " verified_block_number, verified_block_hash, verified_generation)"
                    " VALUES (:chain, :contract, :deployment, :n, :h, :g)"
                ),
                values,
            )

    guard_refusal(lambda: insert(g=1), EVIDENCE_GUARD)
    guard_refusal(lambda: insert(n=9, h=h(9)), EVIDENCE_GUARD)
    insert()


# --- BP-12 -------------------------------------------------------------------------------


def test_bp12_a_rebind_to_the_same_address_cannot_be_adopted_by_an_old_action(registered: Scene) -> None:
    new_binding, new_version = registered.rebind(WALLET)  # same address, new binding id, version + 1
    assert new_binding != registered.binding_id and new_version == registered.binding_version + 1
    assert not registered.read()  # the finalized binding is the revoked one: no ABA

    # An action prepared against the old binding is refused at prepare time, not adopted later
    guard_refusal(lambda: registered.prepare("UPDATE", binding=registered.binding_id))
    registered.prepare("UPDATE", binding=new_binding, bversion=new_version)
    # An event cannot make the row adopt a binding other than the pending one
    guard_refusal(lambda: registered.apply(set_={"wallet_binding_id": registered.binding_id}))
    registered.head = 11
    registered.apply()
    assert str(registered.row()["wallet_binding_id"]) == new_binding
    registered.verify()
    assert registered.read(version=2)


# --- BP-13 -------------------------------------------------------------------------------


def test_bp13_pending_success_refusal_and_ambiguity(registered: Scene) -> None:
    action = registered.prepare("DEACTIVATE")
    row = registered.row()
    assert bytes(row["pending_action_id"]) == action[0]

    # no blind second action while one is open, and a replacement is refused even with the same identity
    guard_refusal(lambda: registered.prepare("UPDATE", action=registered.new_action("UPDATE")))
    guard_refusal(lambda: registered.prepare("DEACTIVATE", action=action))
    assert bytes(registered.row()["pending_action_id"]) == action[0]

    # the Manager cannot clear it (an RPC acknowledgement, a broadcast or a failed action is not a resolution)
    def clear_by_manager() -> None:
        with registered.manager.begin() as connection:
            registered.manager_locks(connection, "DEACTIVATE")  # holding the fences, the guard is what refuses
            connection.execute(
                text(
                    "UPDATE provider_registrations SET version = version + 1, pending_action_id = NULL,"
                    " pending_kind = NULL, pending_action_digest = NULL, pending_expected_version = NULL,"
                    " pending_binding_id = NULL, pending_binding_version = NULL, pending_wallet = NULL WHERE id = :id"
                ),
                {"id": registered.row_id},
            )

    # The Manager can read the relay's close of the action (SELECT precondition_code, HANDOFF-04), so a clear without a
    # NOT_APPLICABLE / PROVIDER_VERSION_PASSED close reaches the guard's clear branch and is refused there, not by a
    # missing privilege. An acknowledgement, a broadcast or a failed action is not that close.
    guard_refusal(clear_by_manager)
    assert registered.row() == row  # the pending action and the version are unchanged
    assert bytes(registered.row()["pending_action_id"]) == action[0]

    # an unrelated event of another action does not clear it either
    guard_refusal(lambda: registered.apply(event={"action_id": h(0xBAD)}))
    registered.head = 11
    # the matching event does, and a new action is possible only after that
    registered.apply()
    assert registered.row()["pending_action_id"] is None and registered.row()["chain_active"] is False
    registered.prepare("REACTIVATE")


def test_bp13_a_pending_action_must_exist_in_chain_actions_with_the_same_digest_and_kind(scene: Scene) -> None:
    action_id, digest = scene.new_action("REGISTER")
    guard_refusal(lambda: scene.register(action=(action_id, h(0xFEED))), GUARD)
    guard_refusal(lambda: scene.register(action=(h(0xCAFE), digest)))
    other_kind = scene.new_action("UPDATE")
    guard_refusal(lambda: scene.register(action=other_kind))
    scene.register(action=(action_id, digest))


# --- BP-14 -------------------------------------------------------------------------------


def test_bp14_an_open_pending_action_fails_the_quote_read_closed_and_leaves_escrow_reads_alone(registered: Scene) -> None:
    assert registered.read()
    registered.prepare("UPDATE", wallet=WALLET)
    assert not registered.read()
    with registered.owner.connect() as connection:
        # Signature-free readback of escrow facts is not behind the provider store: it still reads
        assert connection.execute(text("SELECT count(*) FROM chain_escrows")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM indexer_checkpoints")).scalar_one() == 1
    registered.apply()
    registered.verify()
    assert registered.read(version=2)
    # What this test cannot cover, by name: safe exits of an admitted escrow and the incident, dispute and settlement
    # guards are the B-ADMIT, B-SETTLE and B-DIS slices' code, and they read no provider state in this candidate.


# --- BP-15 -------------------------------------------------------------------------------

FENCE = "SELECT pg_advisory_xact_lock{shared}(hashtextextended('chain_index:{chain}:{contract}:{deployment}', 0))"


def fence_sql(shared: bool) -> str:
    return FENCE.format(
        shared="_shared" if shared else "",
        chain=CHAIN,
        contract=REGISTRY.hex(),
        deployment=DEPLOYMENT.hex(),
    )


def wait_blocked(owner: Engine, application: str, timeout: float = 20.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    with owner.connect() as connection:
        while time.monotonic() < deadline:
            # pg_stat_activity is cached for the rest of a transaction: drop the snapshot before every look
            connection.execute(text("SELECT pg_stat_clear_snapshot()"))
            blocked = connection.execute(
                text("SELECT count(*) FROM pg_stat_activity WHERE application_name = :a AND wait_event_type = 'Lock'"),
                {"a": application},
            ).scalar_one()
            if blocked:
                return
            time.sleep(0.02)
    raise AssertionError(f"{application} never blocked on a lock")


def reader_state(connection: Connection) -> tuple[int, bool, bool]:
    row = connection.execute(
        text("SELECT chain_version, chain_active, pending_action_id IS NOT NULL FROM provider_registrations")
    ).one()
    quarantined = connection.execute(text("SELECT quarantine_reason IS NOT NULL FROM indexer_checkpoints")).scalar_one()
    return row.chain_version, quarantined, row[2]


def writer_apply(scene: Scene, connection: Connection, action: object) -> None:
    scene.finalize(connection)


def writer_quarantine(scene: Scene, connection: Connection, action: object) -> None:
    # the adapter takes the stream fence first (repositories/chain_index.py _lock), then writes the checkpoint
    connection.execute(text(fence_sql(False))).scalar_one_or_none()
    connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
    connection.execute(text("UPDATE indexer_checkpoints SET quarantine_reason = 'TEST', generation = generation + 1"))


def writer_prepare(scene: Scene, connection: Connection, action: tuple[bytes, bytes] | None) -> None:
    connection.execute(text("SET LOCAL ROLE gpm_manager_rw"))
    scene.prepare("DEACTIVATE", connection=connection, action=action)


def setup_for(scene: Scene, name: str) -> None:
    if name == "apply":
        scene.register()
    else:
        scene.registered()


@pytest.mark.parametrize("writer_name", ("apply", "quarantine", "prepare"))
@pytest.mark.parametrize("reader_first", (True, False), ids=("reader-first", "writer-first"))
def test_bp15_the_shared_fence_serializes_quote_reads_with_every_registry_writer_in_both_orders(
    scene: Scene, api_engine: Engine, writer_name: str, reader_first: bool
) -> None:
    writer = {"apply": writer_apply, "quarantine": writer_quarantine, "prepare": writer_prepare}[writer_name]
    setup_for(scene, writer_name)
    action = scene.new_action("DEACTIVATE") if writer_name == "prepare" else None
    seen: dict[str, tuple[int, bool, bool]] = {}
    writer_holds = threading.Event()
    release_writer = threading.Event()

    def run_writer() -> None:
        with scene.owner.connect() as connection:
            with connection.begin():
                connection.execute(text("SET LOCAL application_name = 'bp15-writer'"))
                if writer_name == "prepare":
                    # Manager order: the Worker fence (shared), then the stream fence inside the guard
                    connection.execute(
                        text(
                            "SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
                        ),
                        {"w": scene.worker_id},
                    ).scalar_one_or_none()
                writer(scene, connection, action)
                writer_holds.set()
                if not reader_first:
                    assert release_writer.wait(30)

    def run_reader(label: str) -> None:
        with api_engine.connect() as connection:
            with connection.begin():
                connection.execute(text("SET LOCAL application_name = 'bp15-reader'"))
                connection.execute(text(fence_sql(True))).scalar_one_or_none()  # position 4, as the API login
                seen[f"{label}-before"] = reader_state(connection)
                if reader_first:
                    assert release_writer.wait(30)
                    seen[f"{label}-after"] = reader_state(connection)  # the writer is blocked: nothing changed

    with ThreadPoolExecutor(max_workers=2) as pool:
        if reader_first:
            reader = pool.submit(run_reader, "r")
            deadline_wait(lambda: "r-before" in seen)
            writer_future = pool.submit(run_writer)
            wait_blocked(scene.owner, "bp15-writer")
            release_writer.set()
            reader.result(30)
            writer_future.result(30)
        else:
            writer_future = pool.submit(run_writer)
            assert writer_holds.wait(30)
            reader = pool.submit(run_reader, "r")
            wait_blocked(scene.owner, "bp15-reader")
            release_writer.set()
            writer_future.result(30)
            reader.result(30)

    with scene.owner.connect() as connection:
        final = reader_state(connection)
    if reader_first:
        assert seen["r-before"] == seen["r-after"] != final  # the reader never saw a half-applied registry change
    else:
        assert seen["r-before"] == final  # the reader waited, then read the new facts


def deadline_wait(done) -> None:  # noqa: ANN001
    import time

    deadline = time.monotonic() + 20
    while not done():
        assert time.monotonic() < deadline, "reader did not take the fence in time"
        time.sleep(0.01)


@pytest.mark.parametrize("order", tuple(itertools.permutations(("manager", "quote", "rebind"))))
def test_bp15_manager_quote_and_rebind_share_one_lock_order_and_never_deadlock(
    registered: Scene, api_engine: Engine, order: tuple[str, ...]
) -> None:
    """Worker fence, then the stream fence, then the wallet lock: the three never take them the other way round."""
    wallet_key = f"wallet:{registered.user_id}:{CHAIN}"
    wallet_lock = text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))")
    worker_lock = text(
        "SELECT pg_advisory_xact_lock_shared(hashtextextended('gpm:worker-key:' || CAST(:w AS text), 0))"
    )
    action = registered.new_action("DEACTIVATE")
    barrier = threading.Barrier(3, timeout=30)

    def manager() -> None:
        with registered.owner.begin() as connection:
            connection.execute(worker_lock, {"w": registered.worker_id}).scalar_one_or_none()
            barrier.wait()
            connection.execute(text("SET LOCAL ROLE gpm_manager_rw"))
            registered.prepare("DEACTIVATE", connection=connection, action=action)
            connection.execute(text("RESET ROLE"))
            connection.execute(wallet_lock, {"k": wallet_key}).scalar_one_or_none()

    def quote() -> None:
        with api_engine.begin() as connection:
            connection.execute(worker_lock, {"w": registered.worker_id}).scalar_one_or_none()
            barrier.wait()
            connection.execute(text(fence_sql(True))).scalar_one_or_none()
            connection.execute(wallet_lock, {"k": wallet_key}).scalar_one_or_none()

    def rebind() -> None:
        with api_engine.begin() as connection:
            connection.execute(wallet_lock, {"k": wallet_key}).scalar_one_or_none()
            barrier.wait()

    jobs = {"manager": manager, "quote": quote, "rebind": rebind}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(jobs[name]) for name in order]
        for future in futures:
            future.result(60)  # a deadlock would surface as SQLSTATE 40P01 here, or as a timeout


# --- BP-16 -------------------------------------------------------------------------------


def test_bp16_real_roles_are_denied_what_they_do_not_hold(registered: Scene, api_engine: Engine) -> None:
    def api(statement: str) -> None:
        with api_engine.begin() as connection:
            connection.execute(text(statement), {"id": registered.row_id})

    def manager(statement: str) -> None:
        with registered.manager.begin() as connection:
            connection.execute(text(statement), {"id": registered.row_id})

    privilege_refusal(lambda: api("UPDATE provider_registrations SET version = version + 1 WHERE id = :id"))
    privilege_refusal(lambda: api("DELETE FROM provider_registrations WHERE id = :id"))
    privilege_refusal(lambda: api("INSERT INTO indexer_stream_verifications (chain_id) VALUES (1)"))
    privilege_refusal(lambda: api("SELECT 1 FROM provider_registrations WHERE id = :id FOR SHARE"))  # no row-lock privilege
    for column in FINALIZED:
        privilege_refusal(lambda c=column: manager(f"UPDATE provider_registrations SET {c} = {c} WHERE id = :id"))
    privilege_refusal(lambda: manager("DELETE FROM provider_registrations WHERE id = :id"))
    privilege_refusal(lambda: manager("UPDATE indexer_stream_verifications SET verified_generation = 0"))
    privilege_refusal(lambda: _as_indexer(registered, "DELETE FROM provider_registrations"))
    privilege_refusal(lambda: _as_indexer(registered, "TRUNCATE provider_registrations"))
    privilege_refusal(lambda: _as_indexer(registered, "UPDATE provider_registrations SET worker_id = worker_id"))
    privilege_refusal(lambda: _as_indexer(registered, "SELECT * FROM workers"))  # the Indexer reads no domain table

    # the API reads provider state and takes the shared fence without any table UPDATE grant
    with api_engine.begin() as connection:
        assert connection.execute(text("SELECT chain_version FROM provider_registrations")).scalar_one() == 1
        connection.execute(text(fence_sql(True))).scalar_one_or_none()


# --- BP-17 -------------------------------------------------------------------------------


def hold(scene: Scene) -> None:
    """The one-way security hold (0013): there is no runtime release, so each scenario holds its own Worker."""
    with scene.owner.begin() as connection:
        connection.execute(
            text(
                "UPDATE workers SET security_hold = true, security_hold_at = clock_timestamp(),"
                " security_hold_version = security_hold_version + 1 WHERE id = :id AND NOT security_hold"
            ),
            {"id": scene.worker_id},
        )


def test_bp17_a_held_worker_cannot_register(scene: Scene) -> None:
    hold(scene)
    guard_refusal(lambda: scene.register())
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM provider_registrations")).scalar_one() == 0


def test_bp17_register_needs_the_workers_own_active_binding_at_its_address(scene: Scene) -> None:
    guard_refusal(lambda: scene.register(wallet=OTHER_WALLET))  # not the binding's address
    other_user, _ = add_worker_ids(scene)
    with scene.owner.begin() as connection:
        foreign, _ = scene.bind(connection, OTHER_WALLET, user_id=other_user)
    guard_refusal(lambda: scene.register(binding=foreign, wallet=OTHER_WALLET))  # another account's binding
    scene.revoke(scene.binding_id)
    guard_refusal(lambda: scene.register())  # revoked binding
    scene.binding_id, scene.binding_version = scene.rebind(WALLET)
    scene.register()
    scene.apply()
    assert scene.row()["chain_version"] == 1


def test_bp17_update_and_reactivate_need_an_eligible_worker_and_deactivate_never_does(registered: Scene) -> None:
    hold(registered)
    guard_refusal(lambda: registered.prepare("UPDATE"))
    registered.revoke(registered.binding_id)  # neither a hold nor a revoked wallet blocks the safe direction
    registered.prepare("DEACTIVATE")
    registered.apply()
    assert registered.row()["chain_active"] is False
    guard_refusal(lambda: registered.prepare("REACTIVATE"))


def test_bp17_a_revoked_binding_blocks_update_and_reactivate(registered: Scene) -> None:
    registered.revoke(registered.binding_id)
    guard_refusal(lambda: registered.prepare("UPDATE"))
    registered.prepare("DEACTIVATE")
    registered.apply()
    guard_refusal(lambda: registered.prepare("REACTIVATE"))


def test_bp17_nothing_is_created_from_caller_input_alone(scene: Scene) -> None:
    # no chain_actions row, a non-REGISTER kind, or an insert without any pending action is refused by the guard
    guard_refusal(lambda: scene.register(action=(h(0x1), h(0x2))))

    def claimed() -> None:
        with scene.manager.begin() as connection:
            scene.manager_locks(connection, "REGISTER")
            connection.execute(
                text(
                    "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref)"
                    " VALUES (:id, :worker, :chain, :contract, :deployment, :ref)"
                ),
                STREAM | {"id": scene.row_id, "worker": scene.worker_id, "ref": scene.ref},
            )

    guard_refusal(claimed)
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM provider_registrations")).scalar_one() == 0


# --- R295-01: NULL-safe guards and shape checks -------------------------------------------------------------------


def raw_register(scene: Scene, **overrides: object) -> None:
    """A Manager insert written out by hand (the real login, the locks taken), so a malformed shape can be tried."""
    action_id, digest = scene.new_action("REGISTER")
    values = {
        "id": scene.row_id,
        "worker": scene.worker_id,
        "ref": scene.ref,
        "action": action_id,
        "kind": "REGISTER",
        "digest": digest,
        "expected": 0,
        "binding": scene.binding_id,
        "bversion": scene.binding_version,
        "wallet": WALLET,
    } | overrides
    with scene.manager.begin() as connection:
        scene.manager_locks(connection, "REGISTER")
        connection.execute(
            text(
                "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref,"
                " pending_action_id, pending_kind, pending_action_digest, pending_expected_version,"
                " pending_binding_id, pending_binding_version, pending_wallet) VALUES (:id, :worker, :chain, :contract,"
                " :deployment, :ref, :action, :kind, :digest, :expected, :binding, :bversion, :wallet)"
            ),
            STREAM | values,
        )


@pytest.mark.parametrize(
    ("overrides", "constraint"),
    (
        ({"kind": None}, GUARD),
        ({"kind": "BOGUS"}, GUARD),
        ({"binding": None}, GUARD),
        ({"bversion": None}, GUARD),
        ({"wallet": None}, GUARD),
        ({"digest": None}, GUARD),
        ({"expected": None}, "ck_provider_registrations_pending"),
        ({"expected": 5}, "ck_provider_registrations_pending"),
    ),
    ids=lambda value: str(value)[:40],
)
def test_r295_01_a_malformed_pending_shape_is_refused_for_the_real_manager(
    scene: Scene, overrides: dict[str, object], constraint: str
) -> None:
    guard_refusal(lambda: raw_register(scene, **overrides), constraint)
    with scene.owner.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM provider_registrations")).scalar_one() == 0
    raw_register(scene)  # the canonical shape is accepted


def test_r295_01_the_table_checks_refuse_an_unknown_result_too(scene: Scene) -> None:
    """A CHECK that evaluates to UNKNOWN would pass; these are wrapped so that it cannot."""
    action_id, digest = scene.new_action("REGISTER")
    base = STREAM | {"id": scene.row_id, "worker": scene.worker_id, "ref": scene.ref, "action": action_id, "digest": digest}
    statement = (
        "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref,"
        " pending_action_id, pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,"
        " pending_binding_version, pending_wallet) VALUES (:id, :worker, :chain, :contract, :deployment, :ref,"
        " :action, :kind, :digest, 0, :binding, 1, decode(repeat('44', 20), 'hex'))"
    )
    with scene.owner.begin() as connection:
        connection.execute(text(f"ALTER TABLE provider_registrations DISABLE TRIGGER {GUARD}"))
        assert violated(connection, statement, **(base | {"kind": None, "binding": scene.binding_id})) == (
            "ck_provider_registrations_pending"
        )
        assert violated(connection, statement, **(base | {"kind": "REGISTER", "binding": None})) == (
            "ck_provider_registrations_pending"
        )


# --- R295-02: canonical action ------------------------------------------------------------------------------------


def test_r295_02_the_pending_action_must_be_this_registrations_own_open_action(scene: Scene) -> None:
    foreign = scene.new_action("REGISTER", obligation=str(uuid4()))  # another obligation: not this registration's
    guard_refusal(lambda: scene.register(action=foreign))
    wrong_kind = scene.new_action("UPDATE")
    guard_refusal(lambda: scene.register(action=wrong_kind))
    own = scene.new_action("REGISTER")
    scene.register(action=own)  # one transaction: the action existed, the pending intent was written under all locks
    row = scene.row()
    assert bytes(row["pending_action_id"]) == own[0] and bytes(row["pending_action_digest"]) == own[1]
    # the action id is pending on one row only: a second registration cannot borrow it
    with scene.owner.begin() as connection:
        _, other_worker = add_worker(connection)
    other = Scene.__new__(Scene)
    other.__dict__.update(scene.__dict__ | {"worker_id": other_worker, "row_id": str(uuid4()), "ref": h(0x7F0)})
    guard_refusal(lambda: other.register(action=own))


def test_r295_02_an_unknown_commit_is_a_readback_not_a_second_action(registered: Scene) -> None:
    """Replay of a prepare that already committed is refused by identity, never turned into a second action."""
    action = registered.prepare("DEACTIVATE")
    guard_refusal(lambda: registered.prepare("DEACTIVATE", action=action))
    row = registered.row()
    assert (bytes(row["pending_action_id"]), row["pending_kind"]) == (action[0], "DEACTIVATE")
    assert row["version"] == 3  # the rolled-back replay left no second change behind


# --- R295-03: the lock graph, including direct role writers -----------------------------------------------------


def test_r295_03_a_writer_without_the_fences_is_refused_at_once_not_blocked(scene: Scene) -> None:
    import time

    holder_ready, release = threading.Event(), threading.Event()

    def hold_stream() -> None:
        with scene.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            holder_ready.set()
            assert release.wait(30)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(hold_stream)
        assert holder_ready.wait(30)
        started = time.monotonic()
        # no lock taken at all: a direct SQL writer is refused before it can queue behind anyone
        guard_refusal(lambda: raw_without_locks(scene))
        assert time.monotonic() - started < 10
        release.set()
        future.result(30)


def raw_without_locks(scene: Scene) -> None:
    action_id, digest = scene.new_action("REGISTER")
    with scene.manager.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id, provider_ref,"
                " pending_action_id, pending_kind, pending_action_digest, pending_expected_version, pending_binding_id,"
                " pending_binding_version, pending_wallet) VALUES (:id, :worker, :chain, :contract, :deployment, :ref,"
                " :action, 'REGISTER', :digest, 0, :binding, :bversion, :wallet)"
            ),
            STREAM
            | {
                "id": scene.row_id,
                "worker": scene.worker_id,
                "ref": scene.ref,
                "action": action_id,
                "digest": digest,
                "binding": scene.binding_id,
                "bversion": scene.binding_version,
                "wallet": WALLET,
            },
        )


@pytest.mark.parametrize("omitted", ("worker", "stream", "wallet"))
def test_r295_03_the_manager_must_hold_the_worker_stream_and_wallet_locks(scene: Scene, omitted: str) -> None:
    action_id, digest = scene.new_action("REGISTER")

    def attempt() -> None:
        with scene.manager.begin() as connection:
            scene.manager_locks(connection, "REGISTER", omit=(omitted,))
            connection.execute(
                text(
                    "INSERT INTO provider_registrations (id, worker_id, chain_id, contract, deployment_id,"
                    " provider_ref, pending_action_id, pending_kind, pending_action_digest, pending_expected_version,"
                    " pending_binding_id, pending_binding_version, pending_wallet) VALUES (:id, :worker, :chain,"
                    " :contract, :deployment, :ref, :action, 'REGISTER', :digest, 0, :binding, :bversion, :wallet)"
                ),
                STREAM
                | {
                    "id": scene.row_id,
                    "worker": scene.worker_id,
                    "ref": scene.ref,
                    "action": action_id,
                    "digest": digest,
                    "binding": scene.binding_id,
                    "bversion": scene.binding_version,
                    "wallet": WALLET,
                },
            )

    guard_refusal(attempt)
    scene.register(action=(action_id, digest))


def test_r295_03_the_indexer_and_the_evidence_write_also_need_the_stream_fence(registered: Scene) -> None:
    registered.prepare("DEACTIVATE")

    def apply_without_the_fence() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text(
                    "UPDATE provider_registrations SET version = version + 1, pending_action_id = NULL,"
                    " pending_kind = NULL, pending_action_digest = NULL, pending_expected_version = NULL,"
                    " pending_binding_id = NULL, pending_binding_version = NULL, pending_wallet = NULL WHERE id = :id"
                ),
                {"id": registered.row_id},
            )

    def evidence_without_the_fence() -> None:
        with registered.owner.begin() as connection:
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(text("UPDATE indexer_stream_verifications SET verified_generation = verified_generation"))

    guard_refusal(apply_without_the_fence)
    guard_refusal(evidence_without_the_fence, EVIDENCE_GUARD)


# --- R295-04: verified finalized boundary --------------------------------------------------------------------------


def test_r295_04_a_projection_needs_the_observation_of_the_checkpoint_it_lies_under(registered: Scene) -> None:
    registered.prepare("DEACTIVATE")
    guard_refusal(lambda: registered.apply(verify=False))  # the observation still describes the older head
    registered.head = 11
    with registered.owner.connect() as connection:
        assert connection.execute(text("SELECT chain_version FROM provider_registrations")).scalar_one() == 1
    registered.apply()  # the same projection with the checkpoint observed
    assert registered.row()["chain_active"] is False


def test_r295_04_a_first_projection_without_any_observation_is_refused(scene: Scene) -> None:
    scene.register()
    guard_refusal(lambda: scene.apply(verify=False))
    assert scene.row()["chain_version"] == 0


# --- R295-05: no clearing without the matching event ----------------------------------------------------------


def test_r295_05_no_role_clears_a_pending_action_without_its_event(registered: Scene) -> None:
    action = registered.prepare("DEACTIVATE")

    def indexer_clear() -> None:
        # the clear branch is role-agnostic: the evidence decides. The Indexer holds no read of chain_actions, so it
        # cannot even look at the evidence and fails closed (the clear with the evidence is in the HANDOFF-04 file)
        with registered.owner.begin() as connection:
            connection.execute(text(fence_sql(False))).scalar_one_or_none()
            connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
            connection.execute(
                text(
                    "UPDATE provider_registrations SET version = version + 1, pending_action_id = NULL,"
                    " pending_kind = NULL, pending_action_digest = NULL, pending_expected_version = NULL,"
                    " pending_binding_id = NULL, pending_binding_version = NULL, pending_wallet = NULL WHERE id = :id"
                ),
                {"id": registered.row_id},
            )

    privilege_refusal(indexer_clear)
    row = registered.row()
    assert (bytes(row["pending_action_id"]), row["chain_version"], row["chain_active"]) == (action[0], 1, True)
    assert not registered.read()  # unresolved: the quote path stays closed, nothing is released by absence


# --- R295-06: readiness at the definition level -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statement", "code"),
    (
        (f"ALTER TABLE provider_registrations DISABLE TRIGGER {GUARD}", ProblemCode.GUARD_DISABLED),
        (f"ALTER TABLE indexer_stream_verifications DISABLE TRIGGER {EVIDENCE_GUARD}", ProblemCode.GUARD_DISABLED),
        (
            "CREATE OR REPLACE FUNCTION public.fn_provider_registrations_guard() RETURNS trigger LANGUAGE plpgsql"
            " SECURITY INVOKER SET search_path = pg_catalog AS $x$ BEGIN RETURN NEW; END; $x$",
            ProblemCode.GUARD_FUNCTION_BODY,
        ),
        (
            "CREATE TRIGGER trg_bystander BEFORE UPDATE ON provider_registrations FOR EACH ROW"
            " EXECUTE FUNCTION public.fn_provider_registrations_guard()",
            ProblemCode.UNEXPECTED_TRIGGER,
        ),
        (
            "ALTER TABLE provider_registrations DROP CONSTRAINT ck_provider_registrations_pending",
            ProblemCode.PROVIDER_CONSTRAINT_MISSING,
        ),
        (
            "ALTER TABLE provider_registrations ADD CONSTRAINT ck_provider_registrations_extra CHECK (version < 100)",
            ProblemCode.PROVIDER_CONSTRAINT_SHAPE,
        ),
        (
            "ALTER TABLE provider_registrations DROP CONSTRAINT fk_provider_registrations_event,"
            " ADD CONSTRAINT fk_provider_registrations_event FOREIGN KEY (chain_id, contract, deployment_id, tx_hash,"
            " log_index) REFERENCES chain_events (chain_id, contract, deployment_id, tx_hash, log_index)"
            " ON DELETE CASCADE",
            ProblemCode.PROVIDER_CONSTRAINT_SHAPE,
        ),
        ("DROP INDEX uq_provider_registrations_pending_action", ProblemCode.PROVIDER_INDEX_SHAPE),
        (
            # the same name and column set as the pending CHECK, with a body that accepts more
            "ALTER TABLE provider_registrations DROP CONSTRAINT ck_provider_registrations_identity,"
            " ADD CONSTRAINT ck_provider_registrations_identity CHECK (chain_id >= 0 AND octet_length(contract) = 20"
            " AND octet_length(deployment_id) = 32 AND octet_length(provider_ref) = 32)",
            ProblemCode.PROVIDER_CONSTRAINT_SHAPE,
        ),
        (
            "ALTER TABLE provider_registrations ALTER COLUMN chain_version SET DEFAULT 1",
            ProblemCode.PROVIDER_COLUMN_SHAPE,
        ),
    ),
    ids=lambda value: str(value)[:48],
)
def test_r295_06_readiness_names_each_same_name_drift(database: Engine, statement: str, code: ProblemCode) -> None:
    with database.connect() as connection:
        assert readiness.provider_quarantine_problems(connection) == []
    with database.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(statement))
            assert code in {problem.code for problem in readiness.provider_quarantine_problems(connection)}, statement
        finally:
            transaction.rollback()


# --- NOT_RUN, never PASS --------------------------------------------------------------------------------------------


@pytest.mark.skip(
    reason=(
        "NOT_RUN: authenticated gpm_indexer_app login proof. 0020 creates the group only; the login is not provisioned, "
        "and a group role entered with SET LOCAL ROLE is not login evidence."
    )
)
def test_not_run_authenticated_indexer_login_proof() -> None:
    raise AssertionError("not reachable")


@pytest.mark.skip(
    reason=(
        "NOT_RUN: integrated BP-14 (safe exits, incident, dispute and settlement guards) belongs to B-ADMIT, B-SETTLE "
        "and B-DIS and is not integrated with this store. TV3 relay first-attempt authorization and TV4 snapshot "
        "consumption are likewise external."
    )
)
def test_not_run_integrated_bp14_and_external_authorities() -> None:
    raise AssertionError("not reachable")


# --- reconcile_pending: the crash window between the chain index commit and the provider projection -------------------
# The adapter statements run here as the Indexer group role on the owner connection: the ``gpm_indexer_app`` login does
# not exist, so this is the SQL of ``reconcile_pending``, not authenticated adapter evidence (that stays NOT_RUN).

KEY = DeploymentKey(CHAIN, REGISTRY, DEPLOYMENT)


def store_event_without_projection(scene: Scene, **overrides: object) -> None:
    """The first transaction of the crash window: the event and the checkpoint are committed, the projection is not."""
    row = scene.row()
    arguments = {
        "version": row["chain_version"] + 1,
        "action_id": row["pending_action_id"],
        "digest": row["pending_action_digest"],
        "wallet": row["pending_wallet"] or WALLET,
    } | overrides
    with scene.owner.begin() as connection:
        connection.execute(text(fence_sql(False))).scalar_one_or_none()
        scene.event(connection, row["pending_kind"], **arguments)  # type: ignore[arg-type]


def reconcile_refused(scene: Scene) -> None:
    with scene.owner.begin() as connection:
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        with pytest.raises(DBAPIError) as refused:
            reconcile_pending_in(connection, KEY)
        assert refused.value.orig.diag.constraint_name == "trg_provider_registrations_guard"


def reconcile(scene: Scene) -> int:
    with scene.owner.begin() as connection:
        connection.execute(text("SET LOCAL ROLE gpm_indexer_rw"))
        return reconcile_pending_in(connection, KEY)


def test_reconcile_applies_a_stored_event_once_and_a_second_call_is_a_no_op(scene: Scene) -> None:
    scene.register()
    store_event_without_projection(scene)  # crash here: the checkpoint is past the event, the intent is still pending
    assert scene.row()["pending_action_id"] is not None
    # no observation of this head yet: the guard refuses and the intent stays pending
    reconcile_refused(scene)
    assert scene.row()["pending_action_id"] is not None
    scene.verify()  # the consumer observes the head first
    assert reconcile(scene) == 1
    row = scene.row()
    assert (row["chain_version"], row["chain_active"], row["wallet"], row["pending_action_id"]) == (1, True, WALLET, None)
    assert row["block_number"] == scene.head and row["log_index"] == 0
    version = row["version"]
    assert reconcile(scene) == 0  # idempotent: a cleared row is not touched
    assert scene.row()["version"] == version


def test_reconcile_applies_every_kind_in_order_and_deactivation_keeps_the_wallet(registered: Scene) -> None:
    registered.prepare("DEACTIVATE")
    store_event_without_projection(registered)
    registered.verify()
    assert reconcile(registered) == 1
    row = registered.row()
    assert (row["chain_version"], row["chain_active"], row["wallet"], row["pending_action_id"]) == (2, False, WALLET, None)
    registered.prepare("REACTIVATE")
    store_event_without_projection(registered)
    registered.verify()
    assert reconcile(registered) == 1
    assert registered.row()["chain_active"] is True and registered.row()["chain_version"] == 3


def test_reconcile_restarts_from_the_advanced_checkpoint_with_no_new_events(scene: Scene) -> None:
    scene.register()
    store_event_without_projection(scene)  # crash after the event and the checkpoint committed
    scene.verify()  # the restarted cycle observes the current head; it adds no event and no block
    head = scene.head
    assert reconcile(scene) == 1
    assert scene.row()["pending_action_id"] is None and scene.head == head
    assert reconcile(scene) == 0


def test_reconcile_refuses_a_stale_verification_and_keeps_the_intent_pending(scene: Scene) -> None:
    scene.register()
    scene.verify()  # an observation of block 10 ...
    store_event_without_projection(scene)  # ... and the checkpoint has since moved to the event's block
    reconcile_refused(scene)
    assert scene.row()["pending_action_id"] is not None and scene.row()["chain_version"] == 0
    scene.verify()
    assert reconcile(scene) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"topic0": TOPIC0["UPDATE"]},  # another kind's event signature
        {"version": 7},  # a version that is not the pending expected version + 1
        {"ref": h(0x7E1)},  # another provider reference
        {"wallet": b"\x55" * 20},  # another wallet than the pending intent's
    ],
    ids=["kind", "version", "provider-ref", "wallet"],
)
def test_reconcile_keeps_the_intent_pending_for_a_mismatched_stored_event(
    scene: Scene, overrides: dict[str, object]
) -> None:
    scene.register()
    store_event_without_projection(scene, **overrides)
    scene.verify()
    reconcile_refused(scene)
    row = scene.row()
    assert row["pending_action_id"] is not None and row["chain_version"] == 0


def test_reconcile_leaves_a_pending_row_with_no_stored_event_pending(scene: Scene) -> None:
    scene.register()
    scene.verify()
    assert reconcile(scene) == 0
    assert scene.row()["pending_action_id"] is not None and scene.row()["chain_version"] == 0


def test_reconcile_does_not_use_an_event_of_another_digest_or_stream(scene: Scene) -> None:
    action_id, digest = scene.register()
    other = b"\x23" * 32
    with scene.owner.begin() as connection:
        for number in (10, 11):
            connection.execute(
                text(
                    "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash,"
                    " parent_hash, block_timestamp) VALUES (:chain, :contract, :other, :n, :hash, :parent, :n)"
                ),
                {"chain": CHAIN, "contract": REGISTRY, "other": other, "n": number, "hash": h(number), "parent": h(number - 1)},
            )
            if number == 10:
                connection.execute(
                    text(
                        "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                        " block_number, block_hash) VALUES (:chain, :contract, :other, 10, 10, :hash)"
                    ),
                    {"chain": CHAIN, "contract": REGISTRY, "other": other, "hash": h(10)},
                )
        connection.execute(
            text(
                "INSERT INTO chain_events (chain_id, tx_hash, log_index, contract, deployment_id, block_number,"
                " block_hash, topics, data, action_id, action_digest) VALUES (:chain, :tx, 0, :contract, :other, 11,"
                " :hash, :topics, :data, :action, :digest)"
            ),
            {
                "chain": CHAIN, "tx": h(0x9999), "contract": REGISTRY, "other": other, "hash": h(11),
                "topics": [TOPIC0["REGISTER"], scene.ref, b"\x00" * 12 + WALLET, action_id],
                "data": (1).to_bytes(32, "big") + digest, "action": action_id, "digest": digest,
            },
        )
        connection.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:name, 0))"),
            {"name": f"chain_index:{CHAIN}:{REGISTRY.hex()}:{other.hex()}"},
        ).scalar_one_or_none()
        connection.execute(
            text("UPDATE indexer_checkpoints SET block_number = 11, block_hash = :hash WHERE deployment_id = :other"),
            {"hash": h(11), "other": other},
        )
    scene.verify()
    assert reconcile(scene) == 0  # the only event with that action id and digest lies under another stream
    assert scene.row()["pending_action_id"] is not None
