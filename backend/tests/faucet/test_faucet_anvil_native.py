"""C-FAUCET (C02B): reserve -> MINT_CLAIM -> real ``mintClaim`` on a disposable Anvil -> ``ClaimFinisher.finish``.

Test only. Nothing here is production composition: there is no Manager loop, Indexer or signer custody. The pieces
that the finished system will own are played by the test, and each one is named where it is played:

* The chain is a disposable Anvil that this module starts and stops. It deploys the exact ``ComputeToken`` artifact built
  from ``contracts/src`` with the pinned configuration of ``fixtures/a02a/manifest_fixture_anvil.json``, including the two
  pinned faucet amounts (claim 100e18, daily cap 500e18, read from the pin, not scaled). ``PostgresFaucetStore`` bounds
  ``mint_amount`` by uint256 (the column is ``numeric``), and ``test_0`` checks that it accepts the pinned amount. Deployer
  and governance are impersonated, and the FAUCET_MINTER lane key and every other key are random per run, held in memory and
  never written anywhere. Anvil funds them (decision D2 of the TV3 handoff: gas is the environment's business).
* The relay is the real ``Relay`` step over the real ``PostgresRelayStore`` and the real transaction validator. Only the
  signer, the sender and the finalized observation are written here. Anvil has no finality, so its latest block stands
  in for the finalized one; the finality depth stays PENDING_PARAMS.
* The Indexer is the owner of the disposable database writing the block, event and checkpoint that it would write, from
  the real block, receipt and log of the chain.
* ``FaucetService`` and ``ClaimFinisher`` run unchanged over the real ``PostgresFaucetStore`` with the API and Manager
  logins.

The claim lifetime used here is a test value of this file, not a parameter proposal.

Skipped with the shared NOT_RUN reason unless the disposable PostgreSQL variables and ``GPU_MARKETPLACE_ANVIL_BINARY``
are set, and unless ``forge build`` has produced the ComputeToken artifact.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from coincurve import PrivateKey
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker
from test_chain_relay_postgres import engines, unit  # noqa: F401 - fixtures
from test_faucet_service_store_native_postgres import claim_row, state_of
from test_faucet_store_postgres import (  # noqa: F401 - fixtures
    Account,
    _LostAfterCommit,
    database,
    new_account,
)
from test_rollout_readiness_postgres import (  # noqa: F401 - fixtures
    API_LOGIN,
    MANAGER_LOGIN,
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)

from gpu_marketplace.chain_accounts.ports import (
    ClaimStatus,
    CurrentBinding,
    FaucetLimits,
    FinishResult,
)
from gpu_marketplace.chain_accounts.siwe_v1 import keccak256
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.relay import Observation, Relay
from gpu_marketplace.chain_relay.transaction_validation import (
    _ROLE_CONTRACT,
    AttemptFeeAuthority,
    RelayManifestBinding,
    RelayValidationContext,
    VerifiedActionObligation,
    _decode_type2,
    _keccak,
    _rlp_encode,
    _sender,
)
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.faucet.eligibility import decide
from gpu_marketplace.faucet.finish import (
    ClaimFinisher,
    FinishReadbackDisposition,
    FinishRefusal,
    UnknownFinishOutcome,
)
from gpu_marketplace.faucet.service import (
    ClaimOutcomeStatus,
    FaucetConfig,
    FaucetService,
    mint_claim_action,
)
from gpu_marketplace.repositories.chain_relay import PostgresRelayStore
from gpu_marketplace.repositories.faucet import PostgresFaucetStore
from gpu_marketplace.repositories.unit_of_work import (
    API_IDENTITY,
    MANAGER_IDENTITY,
    RELAY_IDENTITY,
    PostgresUnitOfWork,
)

# --- the shared NOT_RUN gate ------------------------------------------------------------------------------------------

ANVIL_VAR = "GPU_MARKETPLACE_ANVIL_BINARY"
_REQUIRED = (
    "GPU_MARKETPLACE_TEST_DATABASE_URL",
    "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS",
    "GPU_MARKETPLACE_TEST_CLUSTER_TOKEN",
    ANVIL_VAR,
)
NOT_RUN_REASON = (
    "NOT_RUN: the faucet Anvil round trip needs GPU_MARKETPLACE_TEST_DATABASE_URL, "
    "GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS=1 and GPU_MARKETPLACE_TEST_CLUSTER_TOKEN for a disposable PostgreSQL "
    "cluster, GPU_MARKETPLACE_ANVIL_BINARY for the anvil executable, and a ComputeToken artifact from forge build"
)
REPOSITORY = Path(__file__).resolve().parents[3]
ARTIFACT = REPOSITORY / "contracts/out/ComputeToken.sol/ComputeToken.json"
PIN = REPOSITORY / "backend/tests/fixtures/a02a/manifest_fixture_anvil.json"
_ENABLED = (
    all(os.environ.get(name) for name in _REQUIRED)
    and os.environ.get("GPU_MARKETPLACE_ALLOW_DESTRUCTIVE_DB_TESTS") == "1"
    and Path(os.environ.get(ANVIL_VAR, "")).is_file()
    and ARTIFACT.is_file()
)
pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

CHAIN_ID = 31337
GAS_LIMIT = 250_000
MAX_FEE = 2_000_000_000
PRIORITY_FEE = 1_000_000_000
DAY = 86400
CLAIM_LIFETIME_SECONDS = 3600  # a test value; the production lifetime is PENDING_PARAMS
SAFE_SECONDS_LEFT_IN_THE_DAY = 1800
ETHER = 10**18

# --- JSON-RPC and ABI helpers (no web3 dependency) ----------------------------------------------------------------------


class RpcError(Exception):
    def __init__(self, error: dict) -> None:
        super().__init__(str(error.get("message")))
        data = error.get("data")
        self.data: bytes = bytes.fromhex(data[2:]) if isinstance(data, str) and data.startswith("0x") else b""


class Rpc:
    def __init__(self, url: str) -> None:
        self._client = httpx.Client(base_url=url, timeout=30)
        self._ids = iter(range(1, 10**9))

    def __call__(self, method: str, *params: object) -> object:
        reply = self._client.post(
            "/", json={"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": list(params)}
        ).json()
        if "error" in reply:
            raise RpcError(reply["error"])
        return reply["result"]

    def receipt(self, tx_hash: str) -> dict:
        """The receipt of a transaction that Anvil's automine has not necessarily finished yet."""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            found = self("eth_getTransactionReceipt", tx_hash)
            if found is not None:
                return found
            time.sleep(0.05)
        raise AssertionError("no receipt within 15 seconds")

    def close(self) -> None:
        self._client.close()


def hexint(value: int) -> str:
    return hex(value)


def word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def address_word(address: bytes) -> bytes:
    return address.rjust(32, b"\0")


def selector(signature: str) -> bytes:
    return keccak256(signature.encode())[:4]


def padded(data: bytes) -> bytes:
    return data + bytes(-len(data) % 32)


def encode_constructor(config: dict, deployment_id: bytes, delay: int, governance: bytes) -> bytes:
    token = config["token"]
    name, symbol = token["name"].encode(), token["symbol"].encode()
    head_size = 9 * 32
    name_tail = word(len(name)) + padded(name)
    symbol_tail = word(len(symbol)) + padded(symbol)
    head = [
        word(head_size),
        word(head_size + len(name_tail)),
        word(token["decimals"]),
        word(int(token["supplyCapBaseUnits"])),
        word(CLAIM_AMOUNT),
        word(DAILY_CAP),
        deployment_id,
        word(delay),
        address_word(governance),
    ]
    return b"".join(head) + name_tail + symbol_tail


def random_address() -> bytes:
    return keccak256(os.urandom(32))[-20:]


@dataclass
class Key:
    """A random in-memory key. It is never printed, stored or committed."""

    secret: PrivateKey = field(default_factory=lambda: PrivateKey(os.urandom(32)), repr=False)

    @property
    def address(self) -> bytes:
        return _keccak(self.secret.public_key.format(compressed=False)[1:])[-20:]


def _int_bytes(value: int) -> bytes:
    return b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")


def sign_type2(
    key: Key, nonce: int, to: bytes, data: bytes, *, fee: int = MAX_FEE, priority: int = PRIORITY_FEE
) -> bytes:
    fields: list = [
        _int_bytes(CHAIN_ID),
        _int_bytes(nonce),
        _int_bytes(priority),
        _int_bytes(fee),
        _int_bytes(GAS_LIMIT),
        to,
        b"",
        data,
        [],
    ]
    signature = key.secret.sign_recoverable(_keccak(b"\x02" + _rlp_encode(fields)), hasher=None)
    fields.extend(
        (
            _int_bytes(signature[64]),
            _int_bytes(int.from_bytes(signature[:32], "big")),
            _int_bytes(int.from_bytes(signature[32:64], "big")),
        )
    )
    return b"\x02" + _rlp_encode(fields)


# --- the disposable chain ---------------------------------------------------------------------------------------------

_MINTED_TOPIC = "0x" + keccak256(b"FaucetClaimMinted(bytes32,address,uint256,bytes32)").hex()
_FAUCET_MINTER_ROLE = keccak256(b"FAUCET_MINTER_ROLE")
_ERRORS = {
    name: selector(f"{name}()")
    for name in ("ClaimAlreadyMinted", "DailyCapExceeded", "WrongClaimEpoch", "ClaimExpired", "ZeroValue")
}
_UNAUTHORIZED = selector("AccessControlUnauthorizedAccount(address,bytes32)")


def minted_log_index(receipt: dict) -> int:
    """The ERC-20 ``Transfer`` precedes ``FaucetClaimMinted`` in the same transaction; pick the faucet event."""
    (log,) = [entry for entry in receipt["logs"] if entry["topics"][0] == _MINTED_TOPIC]
    return int(log["logIndex"], 16)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@dataclass
class Chain:
    rpc: Rpc
    token: DeploymentKey
    deploy_block: int
    governance: bytes
    minter: Key
    stranger: Key
    config: dict

    def head(self) -> dict:
        return self.rpc("eth_getBlockByNumber", "latest", False)

    def head_time(self) -> int:
        return int(self.head()["timestamp"], 16)

    def call(self, data: bytes, sender: bytes | None = None, number: int | None = None) -> bytes:
        message: dict = {"to": "0x" + self.token.contract.hex(), "data": "0x" + data.hex()}
        if sender is not None:
            message["from"] = "0x" + sender.hex()
        return bytes.fromhex(self.rpc("eth_call", message, "latest" if number is None else hexint(number))[2:])

    def reverts_with(self, data: bytes, sender: bytes) -> bytes:
        """The selector of the custom error that ``eth_call`` reverts with."""
        with pytest.raises(RpcError) as error:
            self.call(data, sender)
        return error.value.data[:4]

    def balance_of(self, holder: bytes) -> int:
        return int.from_bytes(self.call(selector("balanceOf(address)") + address_word(holder)), "big")

    def total_supply(self) -> int:
        return int.from_bytes(self.call(selector("totalSupply()")), "big")

    def minted_in_epoch(self, epoch: int) -> int:
        return int.from_bytes(self.call(selector("mintedInEpoch(uint64)") + word(epoch)), "big")

    def digest_of(self, claim_id: bytes, number: int | None = None) -> bytes:
        return self.call(selector("actionDigestOf(bytes32)") + claim_id, number=number)

    def is_minted(self, claim_id: bytes) -> bool:
        return bool(int.from_bytes(self.call(selector("isClaimMinted(bytes32)") + claim_id), "big"))

    def has_role(self, holder: bytes) -> bool:
        data = selector("hasRole(bytes32,address)") + _FAUCET_MINTER_ROLE + address_word(holder)
        return bool(int.from_bytes(self.call(data), "big"))

    def nonce_of(self, holder: bytes) -> int:
        return int(self.rpc("eth_getTransactionCount", "0x" + holder.hex(), "latest"), 16)

    def send_raw(self, raw: bytes) -> bytes:
        return bytes.fromhex(self.rpc("eth_sendRawTransaction", "0x" + raw.hex())[2:])

    def receipt(self, tx_hash: bytes) -> dict | None:
        return self.rpc("eth_getTransactionReceipt", "0x" + tx_hash.hex())

    def minted_logs(self, claim_id: bytes, to_block: int) -> list[dict]:
        return self.rpc(
            "eth_getLogs",
            {
                "address": "0x" + self.token.contract.hex(),
                "fromBlock": hexint(self.deploy_block),
                "toBlock": hexint(to_block),
                "topics": [_MINTED_TOPIC, "0x" + claim_id.hex()],
            },
        )

    def mint_data(self, claim_id: bytes, recipient: bytes, epoch: int, expires: int) -> bytes:
        arguments = address_word(recipient) + word(epoch) + word(expires)
        return selector("mintClaim(bytes32,address,uint64,uint64)") + claim_id + arguments

    def mine_from(self, key: Key, data: bytes) -> dict:
        """A real transaction of ``key`` on the token, mined by Anvil's automine."""
        raw = sign_type2(key, self.nonce_of(key.address), self.token.contract, data)
        receipt = self.receipt(self.send_raw(raw))
        assert receipt is not None
        return receipt


def _wait_for_rpc(rpc: Rpc, process: subprocess.Popen) -> None:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        assert process.poll() is None, "anvil exited before it answered"
        try:
            if rpc("eth_chainId") == hex(CHAIN_ID):
                return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise AssertionError("anvil did not answer within 20 seconds")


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
        constructor = pin["contracts"]["ComputeToken"]["provenance"]["constructorArgs"]
        deployment_id = bytes.fromhex(constructor["deploymentId_"][2:])
        deployer, governance = random_address(), random_address()
        for holder in (deployer, governance):
            rpc("anvil_setBalance", "0x" + holder.hex(), hexint(100 * ETHER))
            rpc("anvil_impersonateAccount", "0x" + holder.hex())
        # Never cross a UTC day boundary inside one test: the contract binds a claim to the epoch of block time.
        left = DAY - int(rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16) % DAY
        if left < SAFE_SECONDS_LEFT_IN_THE_DAY:
            rpc("evm_increaseTime", left + 3600)
            rpc("evm_mine")
        artifact = json.loads(ARTIFACT.read_text(encoding="utf8"))
        creation = bytes.fromhex(artifact["bytecode"]["object"][2:]) + encode_constructor(
            pin["config"], deployment_id, constructor["initialAdminDelay"], governance
        )
        sent = rpc(
            "eth_sendTransaction",
            {"from": "0x" + deployer.hex(), "data": "0x" + creation.hex(), "gas": hexint(8_000_000)},
        )
        receipt = rpc.receipt(sent)
        assert receipt["status"] == "0x1"
        token = DeploymentKey(CHAIN_ID, bytes.fromhex(receipt["contractAddress"][2:]), deployment_id)
        minter, stranger = Key(), Key()
        for key in (minter, stranger):
            rpc("anvil_setBalance", "0x" + key.address.hex(), hexint(100 * ETHER))
        granted = rpc(
            "eth_sendTransaction",
            {
                "from": "0x" + governance.hex(),
                "to": "0x" + token.contract.hex(),
                "data": "0x"
                + (selector("grantRole(bytes32,address)") + _FAUCET_MINTER_ROLE + address_word(minter.address)).hex(),
                "gas": hexint(300_000),
            },
        )
        assert rpc.receipt(granted)["status"] == "0x1"
        yield Chain(rpc, token, int(receipt["blockNumber"], 16), governance, minter, stranger, pin["config"])
    finally:
        rpc.close()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


# --- the database side ------------------------------------------------------------------------------------------------


def signed_bytes_match(wanted: p.NewAction, lane: p.LaneKey, nonce: int, signed_tx: bytes) -> bool:
    """The decoder port of ``PostgresRelayStore``: the stored bytes are this call, from this lane, at this nonce."""
    try:
        tx = _decode_type2(signed_tx)
        return (
            tx.chain == lane.chain_id
            and tx.nonce == nonce
            and tx.target == wanted.deployment.contract
            and tx.data == wanted.calldata
            and tx.value == 0
            and _sender(tx) == lane.signer
        )
    except Exception:  # noqa: BLE001 - any decoding failure is a mismatch
        return False


class Wallets:
    """Only ``read_binding`` of ``WalletStore`` is used by ``FaucetService``; the binding rows are real."""

    def __init__(self) -> None:
        self.accounts: dict[UUID, Account] = {}

    def read_binding(self, user_id: UUID, chain_id: int) -> CurrentBinding | None:
        account = self.accounts.get(user_id)
        return None if account is None else CurrentBinding(account.binding, account.address, 1)


_PINNED_FAUCET = json.loads(PIN.read_text(encoding="utf8"))["config"]["faucet"]
PINNED_CLAIM_AMOUNT = int(_PINNED_FAUCET["claimAmountBaseUnits"])
PINNED_DAILY_CAP = int(_PINNED_FAUCET["dailyCapBaseUnits"])
# The faucet amounts of this run are the pinned ones (see the module text), and so is the cooldown.
CLAIM_AMOUNT = PINNED_CLAIM_AMOUNT
DAILY_CAP = PINNED_DAILY_CAP
LIMITS = FaucetLimits(
    amount=CLAIM_AMOUNT,
    cooldown=timedelta(seconds=_PINNED_FAUCET["backendCooldownSeconds"]),
    daily_cap=DAILY_CAP,
)


@dataclass
class Harness:
    chain: Chain
    database: Engine
    engines: dict
    store: object
    make_finisher: Callable[..., object]
    wallets: Wallets
    service: FaucetService
    lane: p.LaneKey
    ttl: timedelta = timedelta(seconds=30)
    owner_name: str = "w21-relay"
    _recipients: int = 0
    _indexed: int | None = None

    # -- accounts and claims --

    def account(self) -> Account:
        self._recipients += 1
        recipient = keccak256(b"w21-recipient" + self._recipients.to_bytes(4, "big"))[-20:]
        account = new_account(self.database, recipient)
        self.wallets.accounts[account.user] = account
        return account

    def claim(self, account: Account, key: UUID | None = None, service: FaucetService | None = None):
        return (service or self.service).claim(account.user, key or uuid4(), self.chain.head_time())

    def action_of(self, claim_id: bytes) -> tuple[p.NewAction, UUID]:
        pending = self.relay_store().next_pending([p.ActionKind.MINT_CLAIM], 50)
        item = next(i for i in pending if i.action.action_id == claim_id)
        return item.action, item.action_ref

    # -- the relay --

    def relay_store(self, unit_class=None) -> PostgresRelayStore:
        kwargs = {} if unit_class is None else {"unit_class": unit_class}
        return PostgresRelayStore(
            unit(self.engines["relay"], RELAY_IDENTITY, **kwargs), signed_bytes_match=signed_bytes_match
        )

    def relay(self, store: PostgresRelayStore, send: Callable[[bytes], bytes] | None = None) -> Relay:
        chain = self.chain
        binding = self.binding()

        def sign(lane: p.LaneKey, action: p.NewAction, nonce: int, previous: p.StoredAttempt | None) -> bytes:
            assert previous is None, "this test never replaces an attempt"
            return sign_type2(chain.minter, nonce, action.deployment.contract, action.calldata)

        def context(action: p.NewAction, attempt, previous) -> RelayValidationContext:
            tx = _decode_type2(attempt.signed_tx)
            fees = AttemptFeeAuthority(attempt.action_ref, attempt.nonce, tx.gas, tx.fee, tx.priority, attempt.replaces)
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
            self.lane,
            p.SignerRole.FAUCET_MINTER,
            self.owner_name,
            self.ttl,
            sign,
            send or (lambda raw: chain.send_raw(raw)),
            validation_context=context,
            manifest_binding=binding,
        )

    def binding(self) -> RelayManifestBinding:
        roles = list(p.SignerRole)
        holders = {role: bytes((0x60 + i,)) * 20 for i, role in enumerate(roles, start=1)}
        holders[p.SignerRole.FAUCET_MINTER] = self.chain.minter.address
        others = iter(bytes((0x20 + i,)) * 20 for i in range(1, 9))
        contracts = {"ComputeToken": self.chain.token.contract}
        contracts |= {name: next(others) for name in ("GPURegistry", "JobEscrow", "ResultAnchor")}
        return RelayManifestBinding(
            CHAIN_ID,
            self.chain.token.deployment_id,
            contracts,
            _ROLE_CONTRACT,
            holders,
            {role: p.LaneKey(CHAIN_ID, holder) for role, holder in holders.items()},
        )

    def observe(self, store: PostgresRelayStore, item: p.PendingAction) -> Observation:
        """What the finalized-block reader would hand the relay: Anvil's latest block stands for the finalized one."""
        chain = self.chain
        head = chain.head()
        number, block_hash = int(head["number"], 16), bytes.fromhex(head["hash"][2:])
        nonce = chain.nonce_of(self.lane.signer)
        digest = chain.digest_of(item.action.action_id, number)
        logs = chain.minted_logs(item.action.action_id, number) if any(digest) else []
        event = (bytes.fromhex(logs[0]["transactionHash"][2:]), int(logs[0]["logIndex"], 16)) if logs else None
        proof = p.FinalizedProof(item.action.deployment, item.action.action_id, number, block_hash, digest, event, None)
        live = [row for row in store.read_attempts(item.action_ref) if row.outcome == "UNRESOLVED"]
        receipt, mined_hash = None, None
        if live and nonce > live[-1].nonce:
            mined_hash = live[-1].tx_hash
            found = chain.receipt(mined_hash)
            if found is not None:
                ok = found["status"] == "0x1"
                receipt = p.Finality(
                    p.MinedOutcome.MINED_SUCCESS if ok else p.MinedOutcome.MINED_REVERTED,
                    int(found["blockNumber"], 16),
                    bytes.fromhex(found["blockHash"][2:]),
                    int(found["status"], 16),
                    (mined_hash, minted_log_index(found)) if ok else None,
                )
        return Observation(self.lane, item.action.call_fingerprint(), nonce, proof, receipt, mined_hash)

    def step(self, relay: Relay, ref: UUID):
        item = relay.store.read_pending(ref)
        assert item is not None
        return self.step_item(relay, item)

    def step_item(self, relay: Relay, item: p.PendingAction):
        # This helper selects an explicit fixture action; all reservation reads
        # still use the real Manager identity and canonical per-UoW admission.
        import asyncio
        from gpu_marketplace.chain_relay.relay import RelaySelection
        from gpu_marketplace.chain_relay.runtime import run_manager_verified_relay_cycle
        from faucet.test_option_a_manager_native_identity import _owned_resources, _shutdown, RESOURCES

        class SelectedRelay:
            def __getattr__(self, name):
                return getattr(relay, name)

            def select_pending(self, limit):
                assert limit == 1
                return RelaySelection((item,), False)

        async def run():
            owner, admission, executors = _owned_resources(lambda _completion: None)
            verifier = owner.create_postgres_faucet_reservation_verifier(
                unit_of_work=self.make_finisher()._unit,
                rule=decide,
                mint_amount=LIMITS.amount,
                resource_vector=RESOURCES,
            )
            try:
                return await run_manager_verified_relay_cycle(
                    relay=SelectedRelay(), reservation_verifier=verifier, limit=1,
                    observe=lambda selected: self.observe(relay.store, selected),
                )
            finally:
                await _shutdown(admission, executors)

        return asyncio.run(run())

    def index(self, claim_id: bytes) -> None:
        """The Indexer's rows, copied from the real chain: every block from the deployment block to the head, the mint
        events in them, and the checkpoint. The guards of ``0020`` need the history contiguous from the deployment block."""
        chain, token = self.chain, self.chain.token
        head_number = int(chain.head()["number"], 16)
        first = chain.deploy_block if self._indexed is None else self._indexed + 1
        stream = {"chain": token.chain_id, "contract": token.contract, "deployment": token.deployment_id}
        with self.database.begin() as c:
            for number in range(first, head_number + 1):
                header = chain.rpc("eth_getBlockByNumber", hexint(number), False)
                values = stream | {
                    "number": number,
                    "hash": bytes.fromhex(header["hash"][2:]),
                    "parent": bytes.fromhex(header["parentHash"][2:]),
                    "timestamp": int(header["timestamp"], 16),
                }
                c.execute(
                    text(
                        "INSERT INTO chain_blocks (chain_id, contract, deployment_id, block_number, block_hash,"
                        " parent_hash, block_timestamp) VALUES (:chain, :contract, :deployment, :number, :hash,"
                        " :parent, :timestamp)"
                    ),
                    values,
                )
                if self._indexed is None:  # the first block of the stream is its deployment block
                    c.execute(
                        text(
                            "INSERT INTO indexer_checkpoints (chain_id, contract, deployment_id, deploy_block_number,"
                            " block_number, block_hash) VALUES (:chain, :contract, :deployment, :number, :number,"
                            " :hash)"
                        ),
                        values,
                    )
                    self._indexed = number
                logs = chain.rpc(
                    "eth_getLogs",
                    {
                        "address": "0x" + token.contract.hex(),
                        "fromBlock": hexint(number),
                        "toBlock": hexint(number),
                        "topics": [_MINTED_TOPIC],
                    },
                )
                for log in logs:
                    data = bytes.fromhex(log["data"][2:])
                    c.execute(
                        text(
                            "INSERT INTO chain_events (chain_id, contract, deployment_id, tx_hash, log_index,"
                            " block_number, block_hash, topics, data, action_id, action_digest) VALUES (:chain,"
                            " :contract, :deployment, :tx, :log, :number, :hash, :topics, :data, :action, :digest)"
                        ),
                        values
                        | {
                            "tx": bytes.fromhex(log["transactionHash"][2:]),
                            "log": int(log["logIndex"], 16),
                            "topics": [bytes.fromhex(t[2:]) for t in log["topics"]],
                            "data": data,
                            "action": bytes.fromhex(log["topics"][1][2:]),
                            "digest": data[32:64],
                        },
                    )
                if number > self._indexed:
                    c.execute(
                        text(
                            "UPDATE indexer_checkpoints SET block_number = :number, block_hash = :hash WHERE"
                            " chain_id = :chain AND contract = :contract AND deployment_id = :deployment"
                        ),
                        values,
                    )
                    self._indexed = number

    def mint(self, claim_id: bytes, relay: Relay | None = None) -> None:
        """Submit, record, index and close one claim's action through the real relay step."""
        _, ref = self.action_of(claim_id)
        relay = relay or self.relay(self.relay_store())
        assert self.step(relay, ref) == "SUBMITTED"
        assert self.step(relay, ref) is p.RecordResult.RECORDED
        self.index(claim_id)
        assert self.step(relay, ref) is p.CloseResult.CLOSED

    def finisher(self, unit_class=None) -> ClaimFinisher:
        return ClaimFinisher(self.make_finisher() if unit_class is None else self.make_finisher(unit_class))

    def new_service(self, token: DeploymentKey | None = None) -> FaucetService:
        return FaucetService(
            self.wallets, self.store, FaucetConfig(token or self.chain.token, LIMITS, CLAIM_LIFETIME_SECONDS)
        )


@pytest.fixture
def store(database: Engine, logins: Logins) -> PostgresFaucetStore:
    """The API login's store. It checks the mint amount against the pinned claim amount of the deployment."""
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    unit_of_work = PostgresUnitOfWork(
        sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000
    )
    return PostgresFaucetStore(unit_of_work, decide, LIMITS.amount)


@pytest.fixture
def make_finisher(database: Engine, logins: Logins) -> Callable[..., PostgresFaucetStore]:
    engine = logins.track(create_engine(logins.url(MANAGER_LOGIN)))

    def build(unit_class: type[PostgresUnitOfWork] = PostgresUnitOfWork) -> PostgresFaucetStore:
        unit_of_work = unit_class(
            sessionmaker(engine), identity=MANAGER_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000
        )
        return PostgresFaucetStore(unit_of_work, decide, LIMITS.amount)

    return build


@pytest.fixture
def harness(chain: Chain, database: Engine, engines: dict, store, make_finisher) -> Harness:
    wallets = Wallets()
    lane = p.LaneKey(CHAIN_ID, chain.minter.address)
    made = Harness(chain, database, engines, store, make_finisher, wallets, None, lane)  # type: ignore[arg-type]
    made.service = made.new_service()
    return made


def reserved(harness: Harness, account: Account | None = None):
    account = account or harness.account()
    outcome = harness.claim(account)
    assert outcome.status is ClaimOutcomeStatus.RESERVED and outcome.claim_id is not None
    return account, outcome.claim_id


def action_state(database: Engine, claim_id: bytes) -> tuple[str, int]:
    with database.connect() as c:
        row = c.execute(text("SELECT state, version FROM chain_actions WHERE action_id = :c"), {"c": claim_id}).one()
    return row.state, row.version


def action_count(database: Engine) -> int:
    with database.connect() as c:
        return c.execute(text("SELECT count(*) FROM chain_actions")).scalar_one()


# --- 0. the pinned amounts ------------------------------------------------------------------------------------------------


def test_0_the_store_accepts_the_pinned_claim_amount(database: Engine, logins: Logins) -> None:
    assert (PINNED_CLAIM_AMOUNT, PINNED_DAILY_CAP) == (100 * ETHER, 500 * ETHER)
    assert (LIMITS.amount, LIMITS.daily_cap) == (PINNED_CLAIM_AMOUNT, PINNED_DAILY_CAP)
    engine = logins.track(create_engine(logins.url(API_LOGIN)))
    unit_of_work = PostgresUnitOfWork(
        sessionmaker(engine), identity=API_IDENTITY, lock_timeout_ms=15000, statement_timeout_ms=15000
    )
    assert PostgresFaucetStore(unit_of_work, decide, PINNED_CLAIM_AMOUNT) is not None


# --- 1. happy path -------------------------------------------------------------------------------------------------------


def test_1_happy_path_reserve_relay_mint_finish(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    account, claim_id = reserved(harness)
    action, ref = harness.action_of(claim_id)
    assert action.kind is p.ActionKind.MINT_CLAIM and action.deployment == chain.token
    assert action_state(database, claim_id) == ("PENDING", 1)
    assert not chain.is_minted(claim_id) and chain.balance_of(account.address) == 0

    relay = harness.relay(harness.relay_store())
    assert harness.step(relay, ref) == "SUBMITTED"
    # Mined on the chain, not yet known to the database: the claim cannot be closed.
    assert chain.balance_of(account.address) == LIMITS.amount and chain.is_minted(claim_id)
    before = claim_row(database, claim_id)
    assert harness.finisher().finish(claim_id, 1) is FinishResult.STILL_OPEN
    assert claim_row(database, claim_id) == before

    assert harness.step(relay, ref) is p.RecordResult.RECORDED
    assert harness.finisher().finish(claim_id, 1) is FinishResult.STILL_OPEN  # the action is not closed yet
    harness.index(claim_id)
    assert harness.step(relay, ref) is p.CloseResult.CLOSED
    assert action_state(database, claim_id) == ("SUCCEEDED", 2)

    assert harness.finisher().finish(claim_id, 1) is FinishResult.MINTED
    assert state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)
    # The service digest is the digest the contract stores: the chain agrees with what the database promised.
    assert chain.digest_of(claim_id) == action.expected_digest
    assert chain.balance_of(account.address) == LIMITS.amount == chain.total_supply()
    claim_epoch = int.from_bytes(action.calldata[4 + 32 + 32 : 4 + 32 + 64], "big")
    assert chain.minted_in_epoch(claim_epoch) == LIMITS.amount
    assert chain.nonce_of(chain.minter.address) == 1


# --- 2. duplicate and replayed claim --------------------------------------------------------------------------------------


def test_2_a_replayed_claim_mints_once_in_the_database_and_on_the_chain(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    account = harness.account()
    key = uuid4()
    first = harness.claim(account, key)
    assert first.status is ClaimOutcomeStatus.RESERVED
    again = harness.claim(account, key)
    assert (again.status, again.claim_id) == (ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    assert action_count(database) == 1  # no second action was enqueued

    harness.mint(first.claim_id)
    assert harness.finisher().finish(first.claim_id, 1) is FinishResult.MINTED
    # After the mint the same request key still answers with the original claim, and a new key meets the cooldown.
    replay = harness.claim(account, key)
    assert (replay.status, replay.claim_id) == (ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    other_key = harness.claim(account, uuid4())
    assert other_key.status is ClaimOutcomeStatus.COOLDOWN and other_key.claim_id is None
    # The same key for another deployment is a different request.
    elsewhere = harness.new_service(DeploymentKey(CHAIN_ID, random_address(), chain.token.deployment_id))
    assert harness.claim(account, key, elsewhere).status is ClaimOutcomeStatus.KEY_REUSED
    assert action_count(database) == 1

    # The contract refuses the same claim id again, from the real minter, with the exact same call.
    data = chain.mint_data(first.claim_id, account.address, *_epoch_and_expiry(database, first.claim_id))
    assert chain.reverts_with(data, chain.minter.address) == _ERRORS["ClaimAlreadyMinted"]
    receipt = chain.mine_from(chain.minter, data)
    assert receipt["status"] == "0x0"  # a resent mint is a reverted transaction, not a second mint
    assert chain.balance_of(account.address) == LIMITS.amount == chain.total_supply()
    assert harness.finisher().finish(first.claim_id, 1) is FinishResult.MINTED  # a terminal replay, no write


def _epoch_and_expiry(database: Engine, claim_id: bytes) -> tuple[int, int]:
    with database.connect() as c:
        row = c.execute(
            text("SELECT claim_epoch, expires_at FROM faucet_claims WHERE claim_id = :c"), {"c": claim_id}
        ).one()
    return row.claim_epoch, row.expires_at


# --- 3. cooldown and cap races (two sessions and more) --------------------------------------------------------------------


def race(calls: list[Callable[[], object]]) -> list:
    barrier = threading.Barrier(len(calls), timeout=30)

    def run(call: Callable[[], object]) -> object:
        barrier.wait()
        return call()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return [f.result(timeout=60) for f in [pool.submit(run, c) for c in calls]]


def test_3a_two_sessions_of_one_account_get_one_claim_and_the_chain_one_mint(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    account = harness.account()
    time_now = chain.head_time()
    outcomes = race([lambda: harness.service.claim(account.user, uuid4(), time_now) for _ in range(2)])
    assert sorted(o.status.value for o in outcomes) == ["COOLDOWN", "RESERVED"]
    winner = next(o for o in outcomes if o.status is ClaimOutcomeStatus.RESERVED)
    assert action_count(database) == 1
    harness.mint(winner.claim_id)
    assert harness.finisher().finish(winner.claim_id, 1) is FinishResult.MINTED
    assert chain.balance_of(account.address) == LIMITS.amount == chain.total_supply()


def test_3b_the_daily_cap_admits_exactly_the_capped_number_and_the_contract_agrees(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    allowed = LIMITS.daily_cap // LIMITS.amount
    accounts = [harness.account() for _ in range(allowed + 1)]
    time_now = chain.head_time()
    outcomes = race([lambda a=a: harness.service.claim(a.user, uuid4(), time_now) for a in accounts])
    statuses = sorted(o.status.value for o in outcomes)
    assert statuses == ["CAP_REACHED"] + ["RESERVED"] * allowed
    assert action_count(database) == allowed
    winners = [(a, o.claim_id) for a, o in zip(accounts, outcomes, strict=True) if o.claim_id is not None]
    for _, claim_id in winners:
        harness.mint(claim_id)
        assert harness.finisher().finish(claim_id, 1) is FinishResult.MINTED
    epoch = time_now // DAY
    assert chain.minted_in_epoch(epoch) == LIMITS.daily_cap == chain.total_supply()
    # The contract has its own cap: one more mint from the real minter is refused on the chain as well.
    expires = (epoch + 1) * DAY
    extra = chain.mint_data(os.urandom(32), random_address(), epoch, expires)
    assert chain.reverts_with(extra, chain.minter.address) == _ERRORS["DailyCapExceeded"]
    assert chain.mine_from(chain.minter, extra)["status"] == "0x0"
    assert chain.total_supply() == LIMITS.daily_cap


# --- 4. only FAUCET_MINTER can mint ---------------------------------------------------------------------------------------


def test_4_only_the_faucet_minter_can_mint(harness: Harness) -> None:
    chain = harness.chain
    claim_id, recipient = os.urandom(32), random_address()
    epoch = chain.head_time() // DAY
    data = chain.mint_data(claim_id, recipient, epoch, (epoch + 1) * DAY)
    assert chain.has_role(chain.minter.address)
    assert not chain.has_role(chain.stranger.address) and not chain.has_role(chain.governance)
    for outsider in (chain.stranger.address, chain.governance, random_address()):
        refusal = chain.reverts_with(data, outsider)
        assert refusal == _UNAUTHORIZED  # governance holds DEFAULT_ADMIN, which is not the minter role
    receipt = chain.mine_from(chain.stranger, data)  # as a real transaction too
    assert receipt["status"] == "0x0" and receipt["logs"] == []
    assert not chain.is_minted(claim_id) and chain.balance_of(recipient) == 0 and chain.total_supply() == 0
    # The role holder is exactly the lane key the relay validates against: another lane's transaction is refused
    # before it is persisted or sent (the validator is the real one).
    account, claim = reserved(harness)
    _, ref = harness.action_of(claim)
    stranger_nonce = chain.nonce_of(chain.stranger.address)  # one, from the real transaction above
    rogue = Harness(**{**harness.__dict__, "lane": p.LaneKey(CHAIN_ID, chain.stranger.address)})
    relay = rogue.relay(rogue.relay_store())
    result = rogue.step(relay, ref)
    assert result == "VALIDATION_REFUSED"  # the signer is not the manifest holder of the role
    assert chain.nonce_of(chain.stranger.address) == stranger_nonce and chain.balance_of(account.address) == 0


def test_4b_mint_destination_is_compute_token_not_the_valid_minter_address(harness: Harness) -> None:
    chain = harness.chain
    account, claim_id = reserved(harness)
    action, ref = harness.action_of(claim_id)
    binding = harness.binding()
    minter = binding.role_holders[p.SignerRole.FAUCET_MINTER]

    assert action.kind is p.ActionKind.MINT_CLAIM
    assert action.deployment.contract == binding.contracts["ComputeToken"] == chain.token.contract
    assert binding.lanes[p.SignerRole.FAUCET_MINTER].signer == minter == chain.minter.address
    assert chain.token.contract != minter

    store = harness.relay_store()
    pending = store.read_pending(ref)
    assert pending is not None
    wrong_deployment = DeploymentKey(CHAIN_ID, minter, action.deployment.deployment_id)
    calldata = action.calldata
    wrong_action = mint_claim_action(
        wrong_deployment,
        action.action_id,
        account.address,
        int.from_bytes(calldata[4 + 32 + 32 : 4 + 32 + 64], "big"),
        int.from_bytes(calldata[4 + 32 + 64 : 4 + 32 + 96], "big"),
        action.obligation_id,
    )
    wrong_pending = replace(pending, action=wrong_action)

    sent: list[bytes] = []

    def capture_send(raw: bytes) -> bytes:
        sent.append(raw)
        return chain.send_raw(raw)

    relay = harness.relay(store, send=capture_send)
    assert relay.lane.signer == minter and relay.role is p.SignerRole.FAUCET_MINTER
    assert harness.step_item(relay, wrong_pending) == "VALIDATION_REFUSED"
    assert store.read_attempts(ref) == () and sent == []
    assert chain.nonce_of(minter) == 0 and not chain.is_minted(claim_id)
    assert chain.balance_of(account.address) == 0 and chain.total_supply() == 0

    valid_pending = store.read_pending(ref)
    assert valid_pending is not None
    assert harness.step_item(relay, valid_pending) == "SUBMITTED"
    saved_attempts = store.read_attempts(ref)
    assert len(saved_attempts) == 1
    valid_tx = _decode_type2(saved_attempts[0].signed_tx)
    assert _sender(valid_tx) == minter and valid_tx.target == chain.token.contract
    assert len(sent) == 1
    assert chain.nonce_of(minter) == 1 and chain.is_minted(claim_id)
    assert len(chain.minted_logs(claim_id, int(chain.head()["number"], 16))) == 1


# --- 5. unknown COMMIT: mined, but the caller never learned of it ----------------------------------------------------------


def test_5a_a_send_whose_answer_was_lost_resolves_by_readback_without_a_second_mint(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    account, claim_id = reserved(harness)
    _, ref = harness.action_of(claim_id)

    def lost_answer(raw: bytes) -> bytes:
        chain.send_raw(raw)  # the node took and mined it ...
        raise OSError("connection reset")  # ... but the caller never saw the answer

    relay = harness.relay(harness.relay_store(), send=lost_answer)
    assert harness.step(relay, ref) == "SEND_UNKNOWN"
    assert chain.balance_of(account.address) == LIMITS.amount and chain.nonce_of(chain.minter.address) == 1

    # The caller restarts: a new store and relay, nothing in memory. The attempt is open and unresolved in the database.
    restarted_store = harness.relay_store()
    restarted = harness.relay(restarted_store)
    assert harness.step(restarted, ref) is p.RecordResult.RECORDED  # recorded from the chain; nothing was sent again
    assert len(restarted_store.read_attempts(ref)) == 1
    assert chain.nonce_of(chain.minter.address) == 1
    harness.index(claim_id)
    assert harness.step(restarted, ref) is p.CloseResult.CLOSED
    assert harness.finisher().finish(claim_id, 1) is FinishResult.MINTED
    assert chain.balance_of(account.address) == LIMITS.amount == chain.total_supply()
    # A blind resend of the stored bytes is refused by the node: it cannot mint twice.
    stored = restarted_store.read_attempts(ref)[0]
    with pytest.raises(RpcError):
        chain.send_raw(stored.signed_tx)
    assert chain.total_supply() == LIMITS.amount and state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)


def test_5b_an_attempt_stored_but_never_sent_is_sent_once_by_the_restarted_relay(harness: Harness) -> None:
    chain = harness.chain
    account, claim_id = reserved(harness)
    _, ref = harness.action_of(claim_id)

    def never_sent(raw: bytes) -> bytes:
        raise OSError("crashed before the send")

    relay = harness.relay(harness.relay_store(), send=never_sent)
    assert harness.step(relay, ref) == "SEND_UNKNOWN"
    assert chain.nonce_of(chain.minter.address) == 0 and not chain.is_minted(claim_id)
    restarted_store = harness.relay_store()
    restarted = harness.relay(restarted_store)
    assert harness.step(restarted, ref) == "SUBMITTED"
    assert harness.step(restarted, ref) is p.RecordResult.RECORDED
    harness.index(claim_id)
    assert harness.step(restarted, ref) is p.CloseResult.CLOSED
    assert harness.finisher().finish(claim_id, 1) is FinishResult.MINTED
    assert len(restarted_store.read_attempts(ref)) == 1 and chain.nonce_of(chain.minter.address) == 1
    assert chain.balance_of(account.address) == LIMITS.amount == chain.total_supply()


def test_5c_unknown_finish_without_manager_cleanup_evidence_does_not_read_back(harness: Harness) -> None:
    chain, database = harness.chain, harness.database
    account, claim_id = reserved(harness)
    harness.mint(claim_id)
    supply = chain.total_supply()
    lost = harness.finisher(_LostAfterCommit)  # the commit is real but Manager cleanup evidence is absent
    with pytest.raises(UnknownFinishOutcome) as unknown:
        lost.finish(claim_id, 1)
    assert unknown.value.evidence.claim_id == claim_id
    assert unknown.value.evidence.readback is FinishReadbackDisposition.NOT_RUN
    assert unknown.value.evidence.readback_operation_id is None
    assert unknown.value.evidence.readback_outcome == "cleanup_or_ownership_unresolved"
    # Inspecting the disposable row here is test evidence only; ClaimFinisher did not use it as authority.
    assert state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)
    assert chain.total_supply() == supply == LIMITS.amount and chain.balance_of(account.address) == LIMITS.amount


# --- 6. STILL_OPEN stays open ---------------------------------------------------------------------------------------------


def test_6_still_open_stays_open_until_the_action_is_closed(harness: Harness) -> None:
    database = harness.database
    _, claim_id = reserved(harness)
    _, ref = harness.action_of(claim_id)
    before = claim_row(database, claim_id)
    finisher = harness.finisher()
    for _ in range(3):  # a poller asking again and again writes nothing and decides nothing
        assert finisher.finish(claim_id, 1) is FinishResult.STILL_OPEN
    assert claim_row(database, claim_id) == before
    relay = harness.relay(harness.relay_store())
    assert harness.step(relay, ref) == "SUBMITTED"
    assert finisher.finish(claim_id, 1) is FinishResult.STILL_OPEN  # mined, but the database has not closed it
    assert harness.step(relay, ref) is p.RecordResult.RECORDED
    assert finisher.finish(claim_id, 1) is FinishResult.STILL_OPEN
    assert finisher.finish(claim_id, 2) is FinishRefusal.STALE_VERSION
    assert claim_row(database, claim_id) == before
    harness.index(claim_id)
    assert harness.step(relay, ref) is p.CloseResult.CLOSED
    assert finisher.finish(claim_id, 1) is FinishResult.MINTED
    assert harness.finisher().finish(os.urandom(32), 1) is FinishRefusal.NOT_FOUND
