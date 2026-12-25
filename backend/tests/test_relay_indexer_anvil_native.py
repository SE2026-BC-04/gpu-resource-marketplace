"""C-ACC (C05C), integrated: the real relay, the real Indexer, PostgreSQL and a disposable Anvil.

Test only. No chain row is written by the test: the hand-written ``chain_blocks``, ``chain_events`` and
``indexer_checkpoints`` rows of the earlier faucet harness (TV1, DEC-P3-CFAUCET-FINISH-CALLER-01) are replaced by the
Indexer reading the chain. What is real here:

* PostgreSQL: a disposable cluster migrated to ``alembic upgrade head``, and the runtime logins of the relay, the Indexer,
  the API and the Manager.
* The chain: Anvil with the exact ``ComputeToken``, ``GPURegistry``, ``JobEscrow`` and ``ResultAnchor`` artifacts built from
  ``contracts/src`` with the pinned ``deploymentId`` and chain id of ``fixtures/a02a/manifest_fixture_anvil.json``.
* ``Relay`` over ``PostgresRelayStore``, the transaction validator and a manifest binding of all five role lanes.
* ``BoundedEscrowIndexer`` over ``PostgresChainIndexStore`` and ``JsonRpcReadClient``: one stream for ``ComputeToken``, one
  for ``JobEscrow`` and one for ``ResultAnchor`` with the pinned event inventory. Every block, event and checkpoint of
  these streams was written by the Indexer.
* ``FaucetService``, ``ClaimFinisher`` and the builders ``bind_action``, ``settle_action`` and ``publish_action``.

What the test plays, each named where it is played:

* Signer: one in-memory key per role lane, random per run, never written anywhere and held by this module only. There is
  no custody code. ``eth-account`` is not in the lock, so ``OfflineSigner`` is not used: the type-2 signature is made with
  ``coincurve`` like the earlier native tests.
* The finalized observation of the relay (proof, nonce, receipt) is read from Anvil at block ``head - FINALITY_DEPTH``.
  ``FINALITY_DEPTH`` and every other number here is a test value, not a parameter proposal (PENDING_PARAMS stays pending).
* The enqueue of ``BIND``, ``SETTLE`` and ``PUBLISH``: no login is granted to insert them yet, the real writers (B-ADMIT,
  B-SETTLE) need whole job and intent fixtures and ``PUBLISH`` has no writer, so the DB owner inserts the action rows that
  the real builders made. These rows are intent, not chain evidence.
* Setup that is not under test (provider registration, role grants, ``approve`` and ``fund`` with the EIP-712 quote) is raw
  calldata from ``test_builders_anvil_native``. The two faucet amounts are the pinned ones (100e18 and 500e18), like the faucet
  harness.

Skipped with the shared NOT_RUN reason unless the disposable PostgreSQL variables and ``GPU_MARKETPLACE_ANVIL_BINARY`` are
set and ``forge build`` has produced the four artifacts.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from faucet.test_faucet_anvil_native import (  # noqa: F401 - fixtures
    CLAIM_AMOUNT,
    CLAIM_LIFETIME_SECONDS,
    DAILY_CAP,
    LIMITS,
    Wallets,
    make_finisher,
    signed_bytes_match,
    store,
)
from sqlalchemy import text
from sqlalchemy.engine import Engine
from test_builders_anvil_native import (
    _ERRORS,
    _STATE,
    ANVIL_VAR,
    CHAIN_ID,
    CONTRACTS,
    DAY,
    ETHER,
    OUT,
    PIN,
    Chain,
    Key,
    Rpc,
    _constructor,
    _wait_for_rpc,
    address_word,
    free_port,
    random_address,
    random_id,
    role,
    selector,
    sign_type2,
    topic,
    word,
)
from test_chain_relay_postgres import engines, unit  # noqa: F401 - fixtures
from test_faucet_service_store_native_postgres import claim_row, state_of
from test_faucet_store_postgres import new_account
from test_rollout_readiness_postgres import (  # noqa: F401 - fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)

from gpu_marketplace.chain_accounts.ports import ClaimStatus, FinishResult
from gpu_marketplace.chain_index.domain_events import DomainContract
from gpu_marketplace.chain_index.indexer import (
    BoundedEscrowIndexer,
    IndexerConfig,
    domain_event_topics_for_cabi,
    event_topics_from_cabi,
)
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.bind import bind_action
from gpu_marketplace.chain_relay.publish import publish_action
from gpu_marketplace.chain_relay.relay import Observation, Relay, transaction_hash
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.chain_relay.transaction_validation import (
    _ROLE_CONTRACT,
    AttemptFeeAuthority,
    RelayManifestBinding,
    RelayValidationContext,
    VerifiedActionObligation,
    _decode_type2,
    _sender,
)
from gpu_marketplace.common.a_rpc_readonly import (
    JsonRpcReadClient,
    RpcMethod,
    RpcPolicy,
)
from gpu_marketplace.common.chain_values import ChainValueError, DeploymentKey
from gpu_marketplace.faucet.discovery import ReservedClaimPage, ReservedClaimRef
from gpu_marketplace.faucet.finish import ClaimFinisher
from gpu_marketplace.faucet.finish_sweep import FinishSweeper, SweepConfig
from gpu_marketplace.faucet.service import (
    ClaimOutcomeStatus,
    FaucetConfig,
    FaucetService,
)
from gpu_marketplace.repositories.chain_index import PostgresChainIndexStore
from gpu_marketplace.repositories.chain_relay import PostgresRelayStore
from gpu_marketplace.repositories.unit_of_work import INDEXER_IDENTITY, MANAGER_IDENTITY, RELAY_IDENTITY
from gpu_marketplace.settlement.policy import Decision

# --- the shared NOT_RUN gate ------------------------------------------------------------------------------------------

_REQUIRED = (
    "GPU_MARKETPLACE_TEST_DATABASE_URL",
    "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS",
    "GPU_MARKETPLACE_TEST_CLUSTER_TOKEN",
    ANVIL_VAR,
)
NOT_RUN_REASON = (
    "NOT_RUN: the integrated relay + Indexer + Anvil evidence needs GPU_MARKETPLACE_TEST_DATABASE_URL, "
    "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS=1 and GPU_MARKETPLACE_TEST_CLUSTER_TOKEN for a disposable PostgreSQL "
    "cluster, GPU_MARKETPLACE_ANVIL_BINARY for the anvil executable, and the ComputeToken, GPURegistry, JobEscrow and "
    "ResultAnchor artifacts from forge build in contracts/out"
)
_ENABLED = (
    all(os.environ.get(name) for name in _REQUIRED)
    and os.environ.get("GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS") == "1"
    and Path(os.environ.get(ANVIL_VAR, "")).is_file()
    and all((OUT / f"{name}.sol/{name}.json").is_file() for name in CONTRACTS)
)
pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

FINALITY_DEPTH = 2  # test value: blocks mined after an event before the Indexer and the relay treat it as final
ESCROW_AMOUNT = CLAIM_AMOUNT // 4  # test value, well inside the credit of one faucet claim
LEASE = timedelta(seconds=30)  # test value
RPC_POLICY = RpcPolicy(  # test values
    connect_timeout_seconds=5,
    read_timeout_seconds=10,
    write_timeout_seconds=5,
    pool_timeout_seconds=5,
    operation_timeout_seconds=30,
    max_attempts=1,
    max_in_flight=2,
    max_response_bytes=1_000_000,
    max_request_bytes=100_000,
    retry_delay_seconds=0,
)

_TOPICS = {
    "FaucetClaimMinted": topic("FaucetClaimMinted(bytes32,address,uint256,bytes32)"),
    "EscrowBound": topic("EscrowBound(bytes32,bytes32,bytes32)"),
    "EscrowPaid": topic("EscrowPaid(bytes32,address,uint256,bytes32,bytes32)"),
    "EscrowRefunded": topic("EscrowRefunded(bytes32,address,uint256,bytes32,bytes32)"),
    "ResultAnchored": topic("ResultAnchored(bytes32,bytes32,uint16,bytes32,bytes32)"),
}
# action kind -> (contract, names of its success events, topic position of the action id)
_EVENT_OF = {
    p.ActionKind.MINT_CLAIM: ("ComputeToken", ("FaucetClaimMinted",), 1),
    p.ActionKind.BIND: ("JobEscrow", ("EscrowBound",), 2),
    p.ActionKind.SETTLE: ("JobEscrow", ("EscrowPaid", "EscrowRefunded"), 3),
    p.ActionKind.PUBLISH: ("ResultAnchor", ("ResultAnchored",), 2),
}
_KEY_OF_ROLE = {
    p.SignerRole.FAUCET_MINTER: "faucet_minter",
    p.SignerRole.REGISTRAR: "registrar",
    p.SignerRole.BINDER: "binder",
    p.SignerRole.SETTLEMENT: "settlement",
    p.SignerRole.ANCHOR_PUBLISHER: "publisher",
}

# --- the disposable chain: the four contracts, the pinned faucet amounts like the faucet harness -----------------------------


@pytest.fixture
def chain() -> Iterator[Chain]:
    process = subprocess.Popen(
        [
            os.environ[ANVIL_VAR],
            "--host",
            "127.0.0.1",
            "--port",
            str(port := free_port()),
            "--chain-id",
            str(CHAIN_ID),
            "--hardfork",
            "cancun",
            "--accounts",
            "10",
            "--balance",
            "10000",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    rpc = Rpc(f"http://127.0.0.1:{port}")
    try:
        _wait_for_rpc(rpc, process)
        pin = json.loads(PIN.read_text(encoding="utf8"))
        assert pin["chainId"] == CHAIN_ID
        config = copy.deepcopy(pin["config"])
        config["faucet"]["claimAmountBaseUnits"] = str(CLAIM_AMOUNT)
        config["faucet"]["dailyCapBaseUnits"] = str(DAILY_CAP)
        deployment_id = bytes.fromhex(pin["deploymentId"][2:])
        deployer, governance = random_address(), random_address()
        for holder in (deployer, governance):
            rpc("anvil_setBalance", "0x" + holder.hex(), hex(100 * ETHER))
            rpc("anvil_impersonateAccount", "0x" + holder.hex())
        # Never cross a UTC day boundary inside one test: the token binds a claim to the epoch of block time.
        left = DAY - int(rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16) % DAY
        if left < 3 * 3600:
            rpc("evm_increaseTime", left + 3600)
            rpc("evm_mine")
        addresses: dict[str, bytes] = {}
        blocks: dict[str, int] = {}
        for name in CONTRACTS:
            artifact = json.loads((OUT / f"{name}.sol/{name}.json").read_text(encoding="utf8"))
            creation = bytes.fromhex(artifact["bytecode"]["object"][2:]) + _constructor(
                name, config, deployment_id, addresses, governance
            )
            sent = rpc(
                "eth_sendTransaction",
                {"from": "0x" + deployer.hex(), "data": "0x" + creation.hex(), "gas": hex(8_000_000)},
            )
            receipt = rpc.receipt(sent)
            assert receipt["status"] == "0x1", name
            addresses[name] = bytes.fromhex(receipt["contractAddress"][2:])
            blocks[name] = int(receipt["blockNumber"], 16)
        keys = {
            name: Key()
            for name in (
                "faucet_minter",
                "registrar",
                "binder",
                "settlement",
                "publisher",
                "pauser",
                "quote_signer",
                "payer",
                "payee",
                "stranger",
            )
        }
        for key in keys.values():
            rpc("anvil_setBalance", "0x" + key.address.hex(), hex(100 * ETHER))
        built = Chain(rpc, deployment_id, addresses, keys, governance, random_id(), config, blocks)
        for contract, role_name, holder in (
            ("ComputeToken", "FAUCET_MINTER_ROLE", "faucet_minter"),
            ("GPURegistry", "REGISTRAR_ROLE", "registrar"),
            ("JobEscrow", "QUOTE_SIGNER_ROLE", "quote_signer"),
            ("JobEscrow", "BINDER_ROLE", "binder"),
            ("JobEscrow", "SETTLEMENT_ROLE", "settlement"),
            ("JobEscrow", "PAUSER_ROLE", "pauser"),
            ("ResultAnchor", "ANCHOR_PUBLISHER_ROLE", "publisher"),
        ):
            built.governed(
                contract, selector("grantRole(bytes32,address)") + role(role_name) + address_word(keys[holder].address)
            )
            assert built.has_role(contract, role_name, keys[holder].address)
        # the provider that the escrow checks (ref, wallet = payee, version 1, active); not under test, raw calldata
        built.send_ok(
            keys["registrar"],
            addresses["GPURegistry"],
            selector("registerProvider(bytes32,address,bytes32)")
            + built.registry_ref
            + address_word(keys["payee"].address)
            + random_id(),
        )
        yield built
    finally:
        rpc.close()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


@pytest.fixture
def database(owner: Engine, logins: Logins, alembic_config: Config) -> Engine:
    """The disposable database, migrated to ``head``."""
    command.upgrade(alembic_config, "head")
    return owner


# --- the rig ------------------------------------------------------------------------------------------------------------


@dataclass
class Rig:
    chain: Chain
    database: Engine
    engines: dict
    api_store: object
    make_finisher: Callable[..., object]
    owner_name: str = "w30-relay"
    wallets: Wallets = field(default_factory=Wallets)
    signed_by: list = field(default_factory=list)  # (key address, lane signer, action id) of every signature made here
    sent: list = field(default_factory=list)  # every raw transaction handed to the node

    # -- identities --

    @property
    def token(self) -> DeploymentKey:
        return DeploymentKey(CHAIN_ID, self.chain.addresses["ComputeToken"], self.chain.deployment_id)

    def lane(self, signer_role: p.SignerRole) -> p.LaneKey:
        return p.LaneKey(CHAIN_ID, self.chain.keys[_KEY_OF_ROLE[signer_role]].address)

    def binding(self) -> RelayManifestBinding:
        holders = {r: self.chain.keys[_KEY_OF_ROLE[r]].address for r in p.SignerRole}
        return RelayManifestBinding(
            CHAIN_ID,
            self.chain.deployment_id,
            {name: self.chain.addresses[name] for name in CONTRACTS},
            _ROLE_CONTRACT,
            holders,
            {r: p.LaneKey(CHAIN_ID, holder) for r, holder in holders.items()},
        )

    # -- the relay --

    def relay_store(self) -> PostgresRelayStore:
        return PostgresRelayStore(unit(self.engines["relay"], RELAY_IDENTITY), signed_bytes_match=signed_bytes_match)

    def send(self, raw: bytes) -> bytes:
        self.sent.append(raw)
        return bytes.fromhex(self.chain.rpc("eth_sendRawTransaction", "0x" + raw.hex())[2:])

    def relay(
        self,
        store: PostgresRelayStore,
        signer_role: p.SignerRole,
        *,
        lane: p.LaneKey | None = None,
        key: Key | None = None,
        send: Callable[[bytes], bytes] | None = None,
        alter_calldata: bool = False,
    ) -> Relay:
        """A real ``Relay`` for one role lane. ``lane``, ``key`` and ``alter_calldata`` are used by the refusals only."""
        key = key or self.chain.keys[_KEY_OF_ROLE[signer_role]]
        lane = lane or self.lane(signer_role)
        binding = self.binding()

        def sign(for_lane: p.LaneKey, action: p.NewAction, nonce: int, previous: p.StoredAttempt | None) -> bytes:
            assert previous is None, "this module never replaces an attempt"
            data = action.calldata
            if alter_calldata:
                data = data[:-1] + bytes((data[-1] ^ 1,))
            self.signed_by.append((key.address, for_lane.signer, action.action_id))
            return sign_type2(key, nonce, action.deployment.contract, data)

        def context(action: p.NewAction, attempt, previous) -> RelayValidationContext:
            tx = _decode_type2(attempt.signed_tx)
            fees = AttemptFeeAuthority(attempt.action_ref, attempt.nonce, tx.gas, tx.fee, tx.priority, attempt.replaces)
            obligation = None
            if action.kind is p.ActionKind.MINT_CLAIM:
                obligation = VerifiedActionObligation(
                    attempt.action_ref,
                    action.obligation_id,
                    action.action_id,
                    action.kind,
                    action.business_id,
                    action.deployment,
                    action.expected_digest,
                    None,
                )
            return RelayValidationContext(binding, fees, obligation=obligation)

        return Relay(
            store,
            lane,
            signer_role,
            self.owner_name,
            LEASE,
            sign,
            send or self.send,
            validation_context=context,
            manifest_binding=binding,
        )

    # -- the finalized view of the chain, read from Anvil at head - FINALITY_DEPTH --

    def finalized(self) -> tuple[int, bytes]:
        number = int(self.chain.rpc("eth_blockNumber"), 16) - FINALITY_DEPTH
        header = self.chain.rpc("eth_getBlockByNumber", hex(number), False)
        return number, bytes.fromhex(header["hash"][2:])

    def mine(self, count: int = FINALITY_DEPTH) -> None:
        self.chain.rpc("anvil_mine", hex(count))

    @staticmethod
    def _event_in(action: p.NewAction, logs: list[dict]) -> dict | None:
        _, names, position = _EVENT_OF[action.kind]
        wanted = {_TOPICS[name] for name in names}
        found = [
            entry
            for entry in logs
            if entry["topics"][0] in wanted and bytes.fromhex(entry["topics"][position][2:]) == action.action_id
        ]
        assert len(found) <= 1
        return found[0] if found else None

    def digest_at(self, contract: bytes, action_id: bytes, number: int | None = None) -> bytes:
        call = {"to": "0x" + contract.hex(), "data": "0x" + (selector("actionDigestOf(bytes32)") + action_id).hex()}
        return bytes.fromhex(self.chain.rpc("eth_call", call, "latest" if number is None else hex(number))[2:])

    def observe(self, store: PostgresRelayStore, relay: Relay, item: p.PendingAction) -> Observation:
        chain, action = self.chain, item.action
        number, block_hash = self.finalized()
        contract = action.deployment.contract
        nonce = int(chain.rpc("eth_getTransactionCount", "0x" + relay.lane.signer.hex(), hex(number)), 16)
        name = _EVENT_OF[action.kind][0]
        logs = chain.rpc(
            "eth_getLogs",
            {"address": "0x" + contract.hex(), "fromBlock": hex(chain.deploy_blocks[name]), "toBlock": hex(number)},
        )
        entry = self._event_in(action, logs)
        event = (bytes.fromhex(entry["transactionHash"][2:]), int(entry["logIndex"], 16)) if entry else None
        digest = self.digest_at(contract, action.action_id, number)
        proof = p.FinalizedProof(action.deployment, action.action_id, number, block_hash, digest, event, None)
        live = [row for row in store.read_attempts(item.action_ref) if row.outcome == "UNRESOLVED"]
        receipt, mined_hash = None, None
        if live and nonce > live[-1].nonce:
            mined_hash = live[-1].tx_hash
            found = chain.rpc("eth_getTransactionReceipt", "0x" + mined_hash.hex())
            if found is not None:
                ok = found["status"] == "0x1"
                logged = self._event_in(action, found["logs"]) if ok else None
                receipt = p.Finality(
                    p.MinedOutcome.MINED_SUCCESS if ok else p.MinedOutcome.MINED_REVERTED,
                    int(found["blockNumber"], 16),
                    bytes.fromhex(found["blockHash"][2:]),
                    int(found["status"], 16),
                    (mined_hash, int(logged["logIndex"], 16)) if logged else None,
                )
        return Observation(relay.lane, action.call_fingerprint(), nonce, proof, receipt, mined_hash)

    def step(self, relay: Relay, ref: UUID):
        item = relay.store.read_pending(ref)
        assert item is not None
        if item.action.kind is not p.ActionKind.MINT_CLAIM:
            return relay.step(item, self.observe(relay.store, relay, item))

        from gpu_marketplace.faucet.eligibility import decide
        from gpu_marketplace.chain_relay.relay import RelaySelection
        from gpu_marketplace.chain_relay.runtime import run_manager_verified_relay_cycle
        from faucet.test_option_a_manager_native_identity import _owned_resources, _shutdown, RESOURCES

        class SelectedRelay:
            def __getattr__(self, name):
                return getattr(relay, name)

            def select_pending(self, limit):
                assert limit == 1
                return RelaySelection((item,), False)

        async def run() -> object:
            owner, admission, executors = _owned_resources(lambda _completion: None)
            verifier = owner.create_postgres_faucet_reservation_verifier(
                unit_of_work=unit(self.engines["manager"], MANAGER_IDENTITY),
                rule=decide,
                mint_amount=LIMITS.amount,
                resource_vector=RESOURCES,
            )
            try:
                return await run_manager_verified_relay_cycle(
                    relay=SelectedRelay(),
                    reservation_verifier=verifier,
                    limit=1,
                    observe=lambda selected: self.observe(relay.store, relay, selected),
                )
            finally:
                await _shutdown(admission, executors)

        return asyncio.run(run())

    # -- the real Indexer: three streams --

    def configs(self) -> list[IndexerConfig]:
        chain = self.chain
        streams = (
            ("ComputeToken", DomainContract.COMPUTE_TOKEN),
            ("JobEscrow", None),
            ("ResultAnchor", DomainContract.RESULT_ANCHOR),
        )
        return [
            IndexerConfig(
                stream=DeploymentKey(CHAIN_ID, chain.addresses[name], chain.deployment_id),
                deploy_block=chain.deploy_blocks[name],
                finality_depth=FINALITY_DEPTH,
                max_block_span=20,
                max_logs_per_range=50,
                max_batches_per_cycle=100,
                event_topics=event_topics_from_cabi() if domain is None else domain_event_topics_for_cabi(domain),
                block_by_number_method=RpcMethod.BLOCK_BY_NUMBER,
                domain_contract=domain,
            )
            for name, domain in streams
        ]

    def index(self) -> None:
        """Run the real Indexer on every stream until its checkpoint has reached the finalized height."""
        index_store = PostgresChainIndexStore(unit(self.engines["indexer"], INDEXER_IDENTITY))
        url = str(self.chain.rpc._client.base_url)

        async def cycle() -> None:
            async with JsonRpcReadClient(url, RPC_POLICY) as rpc:
                for config in self.configs():
                    indexer = BoundedEscrowIndexer(rpc, index_store, config)
                    for _ in range(50):
                        result = await indexer.run_once()
                        if result.checkpoint is not None and result.finalized_backlog_from is None:
                            break
                    else:
                        raise AssertionError("the Indexer did not reach the finalized height")

        asyncio.run(cycle())

    def run_to_close(self, relay: Relay, ref: UUID) -> None:
        """Send, finalize, record the receipt, index with the real Indexer, close."""
        assert self.step(relay, ref) == "SUBMITTED"
        self.mine()
        assert self.step(relay, ref) is p.RecordResult.RECORDED
        self.index()
        assert self.step(relay, ref) is p.CloseResult.CLOSED

    # -- the database --

    def enqueue_as_owner(self, action: p.NewAction) -> UUID | None:
        """The DB owner inserts a row that the builders made (see the module text). ``None``: the key was taken.

        A ``SETTLE`` insert meets ``trg_chain_actions_settle_backstop`` (0027), which fails closed for every caller, the
        owner included, until the owner approves the PENDING_PARAMS checkpoint-freshness bound and the BIND digest
        derivation, and which needs a whole job, listing, intent and checkpoint fixture. The writer is not under test: in
        this disposable database only, that one trigger is switched off for the one insert and switched on again in the
        same transaction. Every other guard of the table, the fingerprint and the unique keys stay in force.
        """
        backstop = "trg_chain_actions_settle_backstop"
        with self.database.begin() as c:
            if action.kind is p.ActionKind.SETTLE:
                c.exec_driver_sql(f"ALTER TABLE public.chain_actions DISABLE TRIGGER {backstop}")
            inserted = c.execute(
                text(
                    "INSERT INTO chain_actions (id, chain_id, target_contract, deployment_id, action_id, kind, selector,"
                    " calldata, decision, expected_digest, business_id, obligation_id) VALUES (:id, :chain, :contract,"
                    " :deployment, :action, :kind, :selector, :calldata, :decision, :digest, :business, :obligation)"
                    " ON CONFLICT DO NOTHING RETURNING id"
                ),
                {
                    "id": uuid4(),
                    "chain": action.deployment.chain_id,
                    "contract": action.deployment.contract,
                    "deployment": action.deployment.deployment_id,
                    "action": action.action_id,
                    "kind": action.kind.value,
                    "selector": action.selector,
                    "calldata": action.calldata,
                    "decision": action.decision,
                    "digest": action.expected_digest,
                    "business": action.business_id,
                    "obligation": action.obligation_id,
                },
            ).scalar_one_or_none()
            if action.kind is p.ActionKind.SETTLE:
                c.exec_driver_sql(f"ALTER TABLE public.chain_actions ENABLE TRIGGER {backstop}")
            return inserted

    def rows(self, statement: str, **values: object) -> list:
        with self.database.connect() as c:
            return [tuple(r) for r in c.execute(text(statement), values)]

    def action_state(self, action_id: bytes) -> tuple[str, int]:
        return self.rows("SELECT state, version FROM chain_actions WHERE action_id = :a", a=action_id)[0]

    def escrow_state(self, escrow_id: bytes) -> int:
        return self.rows("SELECT state FROM chain_escrows WHERE escrow_id = :e", e=escrow_id)[0][0]

    def finisher(self) -> ClaimFinisher:
        return ClaimFinisher(self.make_finisher())

    def service(self) -> FaucetService:
        return FaucetService(self.wallets, self.api_store, FaucetConfig(self.token, LIMITS, CLAIM_LIFETIME_SECONDS))

    def reserve_claim(self, recipient: bytes) -> tuple[bytes, UUID]:
        account = new_account(self.database, recipient)
        self.wallets.accounts[account.user] = account
        outcome = self.service().claim(account.user, uuid4(), self.chain.head_time())
        assert outcome.status is ClaimOutcomeStatus.RESERVED and outcome.claim_id is not None
        return outcome.claim_id, pending_of(self.relay_store(), p.ActionKind.MINT_CLAIM, outcome.claim_id).action_ref


@pytest.fixture
def rig(chain: Chain, database: Engine, engines: dict, store, make_finisher) -> Rig:
    return Rig(chain, database, engines, store, make_finisher)


def pending_of(store: PostgresRelayStore, kind: p.ActionKind, action_id: bytes) -> p.PendingAction:
    (item,) = [i for i in store.next_pending([kind], 50) if i.action.action_id == action_id]
    return item


def credit_payer(rig: Rig) -> None:
    """Setup, not under test: one raw ``mintClaim`` from the faucet minter key gives the payer its credit.

    Kept as plain setup so that (b) and (d) do not depend on the faucet close path that (a) covers.
    """
    chain, payer = rig.chain, rig.chain.keys["payer"]
    now = chain.head_time()
    chain.send_ok(
        chain.keys["faucet_minter"],
        chain.addresses["ComputeToken"],
        selector("mintClaim(bytes32,address,uint64,uint64)")
        + random_id()
        + address_word(payer.address)
        + word(now // DAY)
        + word(now + 600),
    )
    assert chain.balance_of(payer.address) == LIMITS.amount


def bind_in_queue(rig: Rig, escrow_id: bytes) -> tuple[p.NewAction, UUID]:
    action = bind_action(rig.chain.escrow, escrow_id, random_id(), uuid4())
    assert rig.enqueue_as_owner(action) is not None
    return action, pending_of(rig.relay_store(), p.ActionKind.BIND, action.action_id).action_ref


# --- (a) MINT_CLAIM: faucet -> relay -> Anvil -> the real Indexer -> ClaimFinisher -----------------------------------------


def mint_until_indexed(rig: Rig):
    """Reserve, relay, mine to finality and run the real Indexer. Returns what the assertions of (a) need."""
    chain = rig.chain
    payer = chain.keys["payer"]
    claim_id, ref = rig.reserve_claim(payer.address)
    # Nothing of the chain is in the database before the Indexer runs, and this test never writes such a row.
    for table in ("chain_blocks", "chain_events", "indexer_checkpoints"):
        assert rig.rows(f"SELECT count(*) FROM {table}") == [(0,)]
    store = rig.relay_store()
    relay = rig.relay(store, p.SignerRole.FAUCET_MINTER)
    before = claim_row(rig.database, claim_id)
    assert rig.step(relay, ref) == "SUBMITTED"
    assert chain.balance_of(payer.address) == LIMITS.amount  # minted by Anvil's automine
    assert rig.finisher().finish(claim_id, 1) is FinishResult.STILL_OPEN  # not final, not indexed
    rig.mine()
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    # Final on the chain, but the Indexer has not run: the action cannot close and the claim stays open.
    assert rig.step(relay, ref) is p.CloseResult.INDEXER_BEHIND
    assert rig.finisher().finish(claim_id, 1) is FinishResult.STILL_OPEN
    assert claim_row(rig.database, claim_id) == before
    rig.index()  # the REAL Indexer reads the chain and writes blocks, events and checkpoints
    assert rig.rows("SELECT count(*) FROM indexer_checkpoints") == [(3,)]
    assert rig.rows("SELECT count(*) FROM chain_blocks WHERE contract = :c", c=chain.addresses["ComputeToken"]) != [
        (0,)
    ]
    return claim_id, ref, store, relay


def test_a0_the_indexer_wrote_the_mint_event_and_the_checkpoints(rig: Rig) -> None:
    """What the real Indexer does write for the claim: one event row of the token with the log's own identity."""
    chain = rig.chain
    claim_id, ref, store, _ = mint_until_indexed(rig)
    (event,) = rig.rows(
        "SELECT topics, block_number FROM chain_events WHERE contract = :c", c=chain.addresses["ComputeToken"]
    )
    assert bytes(event[0][0]) == bytes.fromhex(_TOPICS["FaucetClaimMinted"][2:]) and bytes(event[0][1]) == claim_id
    finalized, _ = rig.finalized()
    assert rig.rows(
        "SELECT block_number FROM indexer_checkpoints WHERE contract = :c", c=chain.addresses["ComputeToken"]
    ) == [(finalized,)]
    assert store.read_pending(ref) is not None  # still pending until the action closes, see test_a2


class _ReservedClaims:
    """Test-played read-only discovery over ``faucet_claims`` (the persistence adapter of the port is TV2's, not built yet)."""

    def __init__(self, database: Engine) -> None:
        self._database = database

    def list_reserved(self, deployment: DeploymentKey, after: bytes | None, limit: int) -> ReservedClaimPage:
        with self._database.connect() as c:
            rows = c.execute(
                text(
                    "SELECT claim_id, version, expires_at FROM faucet_claims WHERE state = 'RESERVED' AND chain_id = :chain"
                    " AND token_contract = :contract AND deployment_id = :deployment AND (CAST(:after AS bytea) IS NULL OR claim_id > CAST(:after AS bytea))"
                    " ORDER BY claim_id LIMIT :limit"
                ),
                {
                    "chain": deployment.chain_id,
                    "contract": deployment.contract,
                    "deployment": deployment.deployment_id,
                    "after": after,
                    "limit": limit,
                },
            ).all()
        items = tuple(ReservedClaimRef(bytes(r.claim_id), r.version, r.expires_at) for r in rows)
        return ReservedClaimPage(deployment, items, items[-1].claim_id if len(items) == limit else None)


class _SweepClock:
    def __init__(self, chain: Chain) -> None:
        self._chain = chain

    def monotonic_ms(self) -> int:
        return time.monotonic_ns() // 1_000_000

    def unix_seconds(self) -> int:
        return self._chain.head_time()


class _Alarm:
    def __init__(self) -> None:
        self.stuck: list[bytes] = []

    def claim_unsettled(self, claim_prefix: bytes, reason: str) -> None:
        self.__dict__.setdefault("unsettled", []).append((claim_prefix, reason))

    def claim_stuck(self, claim_prefix: bytes, attempts: int) -> None:
        self.stuck.append(claim_prefix)


def sweeper(rig: Rig) -> FinishSweeper:
    """The real ``FinishSweeper`` over the real ``ClaimFinisher``; the numbers are test values, not proposals."""
    config = SweepConfig(
        max_asks_per_cycle=10,
        cycle_budget_ms=20_000,
        page_size=5,
        max_pages_per_cycle=10,
        max_tracked=100,
        max_consecutive_failures=5,
        fast_attempts=1,
        fast_base_delay_ms=1,
        fast_max_delay_ms=1,
        fast_factor=2,
        slow_attempts=1,
        slow_period_ms=1,
        stuck_period_ms=1,
        jitter_permille=0,
        close_margin_s=60,
    )
    return FinishSweeper(
        config=config,
        deployment=rig.token,
        discovery=_ReservedClaims(rig.database),
        finisher=rig.finisher(),
        clock=_SweepClock(rig.chain),
        alarm=_Alarm(),
    )


def mint_events(rig: Rig) -> list:
    return rig.rows(
        "SELECT tx_hash, log_index, action_id, action_digest FROM chain_events WHERE contract = :c ORDER BY block_number",
        c=rig.chain.addresses["ComputeToken"],
    )


def test_a1_the_indexed_mint_event_carries_the_claim_id_and_digest(rig: Rig) -> None:
    claim_id, ref, store, _ = mint_until_indexed(rig)
    (row,) = rig.rows(
        "SELECT action_id, action_digest FROM chain_events WHERE contract = :c",
        c=rig.chain.addresses["ComputeToken"],
    )
    expected = store.read_pending(ref).action.expected_digest
    assert tuple(None if v is None else bytes(v) for v in row) == (claim_id, expected)
    assert expected == rig.digest_at(rig.chain.addresses["ComputeToken"], claim_id)


def test_a2_the_mint_action_closes_and_the_claim_finishes_from_the_real_indexed_state(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref, _store, relay = mint_until_indexed(rig)
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    (evidence,) = rig.rows(
        "SELECT close_digest, expected_digest, event_tx_hash, event_log_index FROM chain_actions WHERE action_id = :a",
        a=claim_id,
    )
    (event,) = mint_events(rig)
    assert bytes(evidence[0]) == bytes(evidence[1]) == bytes(event[3])
    assert (bytes(evidence[2]), evidence[3]) == (bytes(event[0]), event[1])
    recipient, amount = rig.rows("SELECT recipient, amount FROM faucet_claims WHERE claim_id = :c", c=claim_id)[0]
    assert (bytes(recipient), int(amount)) == (chain.keys["payer"].address, LIMITS.amount)
    assert state_of(database, claim_id) == (ClaimStatus.RESERVED.value, 1)

    report = sweeper(rig).run_cycle()  # the real FinishSweeper over the real ClaimFinisher
    assert (report.asked, report.minted, report.failed, report.refused) == (1, 1, 0, 0)
    assert state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)
    assert chain.balance_of(chain.keys["payer"].address) == LIMITS.amount == chain.total_supply()
    finished = claim_row(database, claim_id)
    # exactly once: a second sweep finds nothing RESERVED and the row is untouched
    again = sweeper(rig).run_cycle()
    assert (again.asked, again.minted) == (0, 0)
    assert claim_row(database, claim_id) == finished
    assert rig.finisher().finish(claim_id, 1) is FinishResult.MINTED  # an old ask is answered, not applied twice
    assert claim_row(database, claim_id) == finished


def test_a3_a_replayed_index_run_neither_duplicates_the_event_nor_finishes_twice(rig: Rig) -> None:
    claim_id, ref, _store, relay = mint_until_indexed(rig)
    (first,) = mint_events(rig)
    rig.index()
    rig.index()  # replay of the same finalized range
    assert [tuple(bytes(v) if isinstance(v, memoryview) else v for v in e) for e in mint_events(rig)] == [
        tuple(bytes(v) if isinstance(v, memoryview) else v for v in first)
    ]
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1
    done = claim_row(rig.database, claim_id)
    rig.index()
    assert len(mint_events(rig)) == 1
    assert sweeper(rig).run_cycle().minted == 0
    assert claim_row(rig.database, claim_id) == done
    assert rig.chain.balance_of(rig.chain.keys["payer"].address) == LIMITS.amount == rig.chain.total_supply()


def test_a4_a_wrong_digest_or_a_wrong_claim_id_does_not_close_the_action(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref, _store, relay = mint_until_indexed(rig)
    other_id, other_ref = rig.reserve_claim(chain.keys["payee"].address)
    before_a, before_b = claim_row(database, claim_id), claim_row(database, other_id)
    good = rig.observe(relay.store, relay, relay.store.read_pending(ref))
    # wrong digest: the finalized proof of the action names another digest
    bad_digest = dataclasses.replace(good, proof=dataclasses.replace(good.proof, digest_at_block=bytes(31) + b"\x01"))
    result = relay.step(relay.store.read_pending(ref), bad_digest)
    assert result is not p.CloseResult.CLOSED and rig.action_state(claim_id)[0] == "PENDING"
    # wrong id: the other claim's action offered with the first claim's real indexed event
    other_item = relay.store.read_pending(other_ref)
    stolen = dataclasses.replace(
        rig.observe(relay.store, relay, other_item),
        proof=dataclasses.replace(
            good.proof,
            action_id=other_id,
            digest_at_block=other_item.action.expected_digest,
            event=good.proof.event,
        ),
    )
    result = relay.step(other_item, stolen)
    assert result is not p.CloseResult.CLOSED and rig.action_state(other_id)[0] == "PENDING"
    assert claim_row(database, claim_id) == before_a and claim_row(database, other_id) == before_b
    # nothing closed, so the sweep mints nothing
    report = sweeper(rig).run_cycle()
    assert report.minted == 0 and report.still_open == 2
    assert state_of(database, claim_id) == state_of(database, other_id) == (ClaimStatus.RESERVED.value, 1)


def test_a5_an_event_below_the_finality_depth_is_not_indexed_and_does_not_close(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    claim_id, ref = rig.reserve_claim(chain.keys["payer"].address)
    store = rig.relay_store()
    relay = rig.relay(store, p.SignerRole.FAUCET_MINTER)
    assert rig.step(relay, ref) == "SUBMITTED"  # mined by automine, but only head blocks deep
    rig.index()
    assert mint_events(rig) == []  # the Indexer wrote nothing for a block that is not final
    before = claim_row(database, claim_id)
    report = sweeper(rig).run_cycle()
    assert (report.minted, report.still_open) == (0, 1)
    assert claim_row(database, claim_id) == before and rig.action_state(claim_id) == ("PENDING", 1)
    rig.mine()  # now final: the same path closes
    assert rig.step(relay, ref) is p.RecordResult.RECORDED
    rig.index()
    assert len(mint_events(rig)) == 1
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1


def test_a6_an_unavailable_outcome_leaves_the_claim_open(rig: Rig) -> None:
    claim_id, ref, _store, relay = mint_until_indexed(rig)
    before = claim_row(rig.database, claim_id)
    # the event is indexed but the action is not closed: the finisher has no proof and the sweep must not finish
    report = sweeper(rig).run_cycle()
    assert (report.minted, report.still_open, report.failed) == (0, 1, 0)
    assert claim_row(rig.database, claim_id) == before
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1


# --- (b) BIND, then SETTLE with PAY and with REFUND ------------------------------------------------------------------------


def test_b_bind_then_settle_pay_and_refund_through_the_relay_and_the_real_indexer(rig: Rig) -> None:
    chain = rig.chain
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    credit_payer(rig)
    pay_id, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    refund_id, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    assert chain.balance_of(payer) == LIMITS.amount - 2 * ESCROW_AMOUNT and chain.total_held() == 2 * ESCROW_AMOUNT

    binder = rig.relay(rig.relay_store(), p.SignerRole.BINDER)
    for escrow_id in (pay_id, refund_id):
        action, ref = bind_in_queue(rig, escrow_id)
        rig.run_to_close(binder, ref)
        assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
        assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
        assert rig.digest_at(chain.addresses["JobEscrow"], action.action_id) == action.expected_digest
        assert rig.rows(
            "SELECT action_id, action_digest FROM chain_events WHERE action_id = :a", a=action.action_id
        ) == [(action.action_id, action.expected_digest)]  # written by the Indexer from the EscrowBound log
        assert rig.escrow_state(escrow_id) == _STATE["BOUND"]  # the Indexer's projection
    assert chain.nonce_of(chain.keys["binder"].address) == 2

    settlement = rig.relay(rig.relay_store(), p.SignerRole.SETTLEMENT)
    for escrow_id, decision, state in ((pay_id, Decision.PAY, "PAID"), (refund_id, Decision.REFUND, "REFUNDED")):
        action = settle_action(chain.escrow, escrow_id, decision, random_id(), uuid4())
        assert rig.enqueue_as_owner(action) is not None
        ref = pending_of(rig.relay_store(), p.ActionKind.SETTLE, action.action_id).action_ref
        rig.run_to_close(settlement, ref)
        assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
        assert chain.escrow_state(escrow_id) == _STATE[state]
        assert rig.digest_at(chain.addresses["JobEscrow"], action.action_id) == action.expected_digest
        assert rig.escrow_state(escrow_id) == _STATE[state]
        assert rig.rows(
            "SELECT action_id, action_digest FROM chain_events WHERE action_id = :a", a=action.action_id
        ) == [(action.action_id, action.expected_digest)]
    assert chain.nonce_of(chain.keys["settlement"].address) == 2
    assert chain.balance_of(payee) == ESCROW_AMOUNT  # PAY: the stored payee
    assert chain.balance_of(payer) == LIMITS.amount - ESCROW_AMOUNT  # REFUND: back to the stored payer
    assert chain.total_held() == 0
    # Every signature came from the key of the lane it was made for.
    assert all(key == lane for key, lane, _ in rig.signed_by) and len(rig.signed_by) == 4


# --- (c) PUBLISH ----------------------------------------------------------------------------------------------------------


def test_c_publish_through_the_relay_and_the_real_indexer(rig: Rig) -> None:
    chain = rig.chain
    anchor_id, commitment = random_id(), random_id()
    action = publish_action(chain.anchor, anchor_id, commitment, 1, random_id(), uuid4())
    assert rig.enqueue_as_owner(action) is not None
    ref = pending_of(rig.relay_store(), p.ActionKind.PUBLISH, action.action_id).action_ref
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.ANCHOR_PUBLISHER), ref)
    assert rig.action_state(action.action_id) == ("SUCCEEDED", 2)
    assert chain.anchor_of(anchor_id) == (commitment, 1)
    assert rig.digest_at(chain.addresses["ResultAnchor"], action.action_id) == action.expected_digest
    assert rig.rows("SELECT action_id, action_digest FROM chain_events WHERE action_id = :a", a=action.action_id) == [
        (action.action_id, action.expected_digest)
    ]
    assert chain.nonce_of(chain.keys["publisher"].address) == 1
    assert rig.signed_by == [(chain.keys["publisher"].address,) * 2 + (action.action_id,)]


# --- (d) refusals: nothing is sent, nothing but the lane key signs ----------------------------------------------------------


def test_d_the_relay_refuses_a_tampered_action_a_wrong_lane_and_a_replay_and_settles_a_lost_answer(rig: Rig) -> None:
    chain = rig.chain
    binder, stranger = chain.keys["binder"], chain.keys["stranger"]
    credit_payer(rig)
    escrow_id, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    action, ref = bind_in_queue(rig, escrow_id)
    store = rig.relay_store()

    # 1. A tampered row (the digest is not the one of the call) is refused before anything is signed or sent.
    tampered = dataclasses.replace(
        bind_action(chain.escrow, random_id(), random_id(), uuid4()), expected_digest=random_id()
    )
    assert rig.enqueue_as_owner(tampered) is not None
    tampered_ref = pending_of(store, p.ActionKind.BIND, tampered.action_id).action_ref
    relay = rig.relay(store, p.SignerRole.BINDER)
    item = store.read_pending(tampered_ref)
    with pytest.raises(ChainValueError):
        relay.step(item, rig.observe(store, relay, item))
    assert store.read_attempts(tampered_ref) == () and rig.signed_by == [] and rig.sent == []

    # 2. A lane that is not the manifest holder of the role is refused by the validator before the attempt is stored.
    wrong_lane = p.LaneKey(CHAIN_ID, stranger.address)
    rogue = rig.relay(store, p.SignerRole.BINDER, lane=wrong_lane, key=stranger)
    assert rig.step(rogue, ref) == "VALIDATION_REFUSED"
    assert store.read_attempts(ref) == () and rig.sent == [] and chain.nonce_of(stranger.address) == 0

    # 3. A signer that signs other calldata than the action's is refused by the validator before it is stored or sent.
    altered = rig.relay(store, p.SignerRole.BINDER, alter_calldata=True)
    assert rig.step(altered, ref) == "VALIDATION_REFUSED"
    assert store.read_attempts(ref) == () and rig.sent == [] and chain.nonce_of(binder.address) == 0

    # 4. The honest relay then runs the action exactly once: the refusals consumed no nonce.
    honest = rig.relay(store, p.SignerRole.BINDER)
    rig.run_to_close(honest, ref)
    assert chain.nonce_of(binder.address) == 1 and len(store.read_attempts(ref)) == 1
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]

    # 5. A replayed action id: the same row is taken, a changed row under the same key is taken, and the contract
    #    refuses the id for another escrow.
    assert rig.enqueue_as_owner(action) is None
    assert rig.enqueue_as_owner(dataclasses.replace(action, calldata=action.calldata[:-1] + b"\x01")) is None
    assert rig.rows("SELECT count(*) FROM chain_actions WHERE action_id = :a", a=action.action_id) == [(1,)]
    other_escrow, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    replay = bind_action(chain.escrow, other_escrow, action.action_id, uuid4())
    assert chain.reverts_with(chain.addresses["JobEscrow"], replay.calldata, binder.address) == _ERRORS["ActionIdUsed"]

    # 6. A lost answer: the node mined the transaction but the caller never heard. A restarted relay (a new store, nothing
    #    in memory) records the receipt from the chain and sends nothing again.
    lost_action, lost_ref = bind_in_queue(rig, other_escrow)

    def lost_answer(raw: bytes) -> bytes:
        rig.send(raw)
        raise OSError("connection reset")

    lost = rig.relay(rig.relay_store(), p.SignerRole.BINDER, send=lost_answer)
    assert rig.step(lost, lost_ref) == "SEND_UNKNOWN"
    assert chain.nonce_of(binder.address) == 2 and chain.escrow_state(other_escrow) == _STATE["BOUND"]
    sent_before = len(rig.sent)
    rig.mine()
    restarted_store = rig.relay_store()
    restarted = rig.relay(restarted_store, p.SignerRole.BINDER)
    assert rig.step(restarted, lost_ref) is p.RecordResult.RECORDED
    assert len(rig.sent) == sent_before and len(restarted_store.read_attempts(lost_ref)) == 1
    rig.index()
    assert rig.step(restarted, lost_ref) is p.CloseResult.CLOSED
    assert rig.action_state(lost_action.action_id) == ("SUCCEEDED", 2)
    assert chain.nonce_of(binder.address) == 2 and rig.escrow_state(other_escrow) == _STATE["BOUND"]

    # 7. Nothing but the lane key signs: every signature of the run was made by the key of the lane it was made for, every
    #    stored and every sent transaction recovers to that lane's signer, and no other role key moved.
    assert rig.signed_by and all(key == lane for key, lane, _ in rig.signed_by)
    for attempt_row in (*store.read_attempts(ref), *restarted_store.read_attempts(lost_ref)):
        assert _sender(_decode_type2(attempt_row.signed_tx)) == binder.address
    assert {_sender(_decode_type2(raw)) for raw in rig.sent} == {binder.address}
    assert transaction_hash(rig.sent[0]) == store.read_attempts(ref)[0].tx_hash
    for name in ("settlement", "publisher", "stranger", "payee"):
        assert chain.nonce_of(chain.keys[name].address) == 0
