"""C-ACC (C05C), partial: the Python action builders against the REAL contracts on a disposable Anvil.

Test only. No PostgreSQL, no Manager, no relay loop and no signer custody: the builders ``bind_action``,
``SettleBuilder`` and ``publish_action`` produce the action, and this module sends its calldata from the role lane that
the signed-transaction vectors name, as a type-2 transaction signed with an in-memory test key.

* The chain is a disposable Anvil that every test starts and stops. It deploys the exact ``ComputeToken``,
  ``GPURegistry``, ``JobEscrow`` and ``ResultAnchor`` artifacts built from ``contracts/src`` with the pinned
  ``deploymentId`` and chain id 31337 of ``fixtures/a02a/manifest_fixture_anvil.json`` (the ones that the C-PREFLIGHT
  signed-transaction vectors use). The contract addresses come from the deployment and are therefore not the placeholder
  addresses of the manifest. Deployer and governance are impersonated; every role holder, the payer, the payee and the
  quote signer are random keys of the run, held in memory and never written anywhere.
* The setup (registering the provider, minting test credit, the EIP-712 quote, ``fund``, ``approve``, role grants and
  pause) is raw calldata of this file: the builders under test are the three of BIND, SETTLE and PUBLISH only.
* ``JobEscrow``/``ResultAnchor`` take no digest argument: the contract computes the action digest itself. "The contract
  accepted the Python digest" therefore means: the stored ``actionDigestOf(actionId)`` and the digest in the event equal
  ``action.expected_digest``. A wrong digest is refused by ``validate_action`` (the builder-side check of SIGNING.md
  section 8) and cannot equal what the chain stores.
* No gas or fee value is a parameter proposal; these are test values (PENDING_PARAMS stays pending).

Skipped with the shared NOT_RUN reason unless ``GPU_MARKETPLACE_ANVIL_BINARY`` names the anvil executable and
``forge build`` has produced the four artifacts.
"""

from __future__ import annotations

import dataclasses
import json
import os
import socket
import subprocess
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from coincurve import PrivateKey

from gpu_marketplace.chain_accounts.siwe_v1 import keccak256
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.chain_relay.bind import bind_action
from gpu_marketplace.chain_relay.publish import publish_action
from gpu_marketplace.chain_relay.relay import validate_action
from gpu_marketplace.chain_relay.settle import SettleBuilder, settle_action
from gpu_marketplace.chain_relay.transaction_validation import _keccak, _rlp_encode
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.settlement.policy import Decision
from gpu_marketplace.settlement.ports import EscrowRef

# --- the shared NOT_RUN gate ------------------------------------------------------------------------------------------

ANVIL_VAR = "GPU_MARKETPLACE_ANVIL_BINARY"
NOT_RUN_REASON = (
    "NOT_RUN: the builders-on-Anvil evidence needs GPU_MARKETPLACE_ANVIL_BINARY for the anvil executable and the "
    "ComputeToken, GPURegistry, JobEscrow and ResultAnchor artifacts from forge build in contracts/out"
)
REPOSITORY = Path(__file__).resolve().parents[2]
OUT = REPOSITORY / "contracts/out"
CONTRACTS = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
PIN = REPOSITORY / "backend/tests/fixtures/a02a/manifest_fixture_anvil.json"
VECTORS = REPOSITORY / "docs/architecture/phases/phase3-mvp/c-preflight/signed-tx-vectors"
_ENABLED = Path(os.environ.get(ANVIL_VAR, "")).is_file() and all(
    (OUT / f"{name}.sol/{name}.json").is_file() for name in CONTRACTS
)
pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

CHAIN_ID = 31337
GAS_LIMIT = 500_000
MAX_FEE = 20_000_000_000
PRIORITY_FEE = 1_000_000_000
DAY = 86400
ETHER = 10**18
DEPOSIT = 40 * ETHER
QUOTE_LIFETIME = 3000  # seconds, below the pinned maxQuoteTtlSeconds of 3600; a test value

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
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            found = self("eth_getTransactionReceipt", tx_hash)
            if found is not None:
                return found
            time.sleep(0.05)
        raise AssertionError("no receipt within 15 seconds")

    def close(self) -> None:
        self._client.close()


def word(value: int) -> bytes:
    return value.to_bytes(32, "big")


def address_word(address: bytes) -> bytes:
    return address.rjust(32, b"\0")


def selector(signature: str) -> bytes:
    return keccak256(signature.encode())[:4]


def topic(signature: str) -> str:
    return "0x" + keccak256(signature.encode()).hex()


def padded(data: bytes) -> bytes:
    return data + bytes(-len(data) % 32)


def random_address() -> bytes:
    return keccak256(os.urandom(32))[-20:]


def random_id() -> bytes:
    return os.urandom(32)


@dataclass
class Key:
    """A random in-memory key. It is never printed, stored or committed."""

    secret: PrivateKey = field(default_factory=lambda: PrivateKey(os.urandom(32)), repr=False)

    @property
    def address(self) -> bytes:
        return _keccak(self.secret.public_key.format(compressed=False)[1:])[-20:]


def _int_bytes(value: int) -> bytes:
    return b"" if value == 0 else value.to_bytes((value.bit_length() + 7) // 8, "big")


def sign_type2(key: Key, nonce: int, to: bytes, data: bytes) -> bytes:
    fields: list = [
        _int_bytes(CHAIN_ID),
        _int_bytes(nonce),
        _int_bytes(PRIORITY_FEE),
        _int_bytes(MAX_FEE),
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


_QUOTE_TYPEHASH = keccak256(
    b"Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,"
    b"uint64 providerVersion,bytes32 deploymentId)"
)
_DOMAIN_TYPEHASH = keccak256(b"EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)")
_ERRORS = {
    name: selector(f"{name}()")
    for name in (
        "ActionIdUsed",
        "WrongEscrowState",
        "InvalidDecision",
        "FundingIsPaused",
        "QuoteExpired",
        "NotYetExpired",
        "AnchorConflict",
        "UnsupportedScheme",
        "ZeroValue",
    )
}
_UNAUTHORIZED = selector("AccessControlUnauthorizedAccount(address,bytes32)")
_STATE = {"NONE": 0, "FUNDED": 1, "BOUND": 2, "PAID": 3, "REFUNDED": 4}

_BOUND_TOPIC = topic("EscrowBound(bytes32,bytes32,bytes32)")
_PAID_TOPIC = topic("EscrowPaid(bytes32,address,uint256,bytes32,bytes32)")
_REFUNDED_TOPIC = topic("EscrowRefunded(bytes32,address,uint256,bytes32,bytes32)")
_ANCHORED_TOPIC = topic("ResultAnchored(bytes32,bytes32,uint16,bytes32,bytes32)")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def role(name: str) -> bytes:
    return keccak256(name.encode())


def log_words(receipt: dict) -> list[bytes]:
    """Every 32-byte word that a receipt's logs carry: all topics and all data words."""
    words: list[bytes] = []
    for entry in receipt["logs"]:
        words.extend(bytes.fromhex(t[2:]) for t in entry["topics"])
        data = bytes.fromhex(entry["data"][2:])
        words.extend(data[i : i + 32] for i in range(0, len(data), 32))
    return words


# --- the disposable chain ---------------------------------------------------------------------------------------------


@dataclass
class Chain:
    rpc: Rpc
    deployment_id: bytes
    addresses: dict[str, bytes]
    keys: dict[str, Key]
    governance: bytes
    registry_ref: bytes
    config: dict
    deploy_blocks: dict[str, int] = field(default_factory=dict)

    @property
    def escrow(self) -> DeploymentKey:
        return DeploymentKey(CHAIN_ID, self.addresses["JobEscrow"], self.deployment_id)

    @property
    def anchor(self) -> DeploymentKey:
        return DeploymentKey(CHAIN_ID, self.addresses["ResultAnchor"], self.deployment_id)

    def head_time(self) -> int:
        return int(self.rpc("eth_getBlockByNumber", "latest", False)["timestamp"], 16)

    def call(self, to: bytes, data: bytes, sender: bytes | None = None) -> bytes:
        message: dict = {"to": "0x" + to.hex(), "data": "0x" + data.hex()}
        if sender is not None:
            message["from"] = "0x" + sender.hex()
        return bytes.fromhex(self.rpc("eth_call", message, "latest")[2:])

    def reverts_with(self, to: bytes, data: bytes, sender: bytes) -> bytes:
        """The full revert data (selector and arguments) of the custom error that ``eth_call`` reverts with."""
        with pytest.raises(RpcError) as error:
            self.call(to, data, sender)
        return error.value.data

    def nonce_of(self, holder: bytes) -> int:
        return int(self.rpc("eth_getTransactionCount", "0x" + holder.hex(), "latest"), 16)

    def send(self, key: Key, to: bytes, data: bytes) -> dict:
        """A real type-2 transaction of ``key``, mined by Anvil's automine; the receipt may carry status 0x0."""
        raw = sign_type2(key, self.nonce_of(key.address), to, data)
        return self.rpc.receipt(self.rpc("eth_sendRawTransaction", "0x" + raw.hex()))

    def send_ok(self, key: Key, to: bytes, data: bytes) -> dict:
        receipt = self.send(key, to, data)
        assert receipt["status"] == "0x1"
        return receipt

    def send_action(self, key: Key, action: p.NewAction) -> dict:
        """The calldata of a Python-built action, sent to the contract of the action's deployment key."""
        return self.send(key, action.deployment.contract, action.calldata)

    def refused(self, key: Key, action: p.NewAction, error: str | bytes) -> None:
        """The action reverts with ``error`` on a dry run and as a mined transaction; the sender's nonce still moves."""
        expected = error if isinstance(error, bytes) else _ERRORS[error]
        assert self.reverts_with(action.deployment.contract, action.calldata, key.address) == expected
        assert self.send_action(key, action)["status"] == "0x0"

    def balance_of(self, holder: bytes) -> int:
        return int.from_bytes(
            self.call(self.addresses["ComputeToken"], selector("balanceOf(address)") + address_word(holder)), "big"
        )

    def total_supply(self) -> int:
        return int.from_bytes(self.call(self.addresses["ComputeToken"], selector("totalSupply()")), "big")

    def total_held(self) -> int:
        return int.from_bytes(self.call(self.addresses["JobEscrow"], selector("totalHeld()")), "big")

    def escrow_state(self, escrow_id: bytes) -> int:
        return int.from_bytes(
            self.call(self.addresses["JobEscrow"], selector("getEscrow(bytes32)") + escrow_id)[:32], "big"
        )

    def escrow_digest(self, action_id: bytes) -> bytes:
        return self.call(self.addresses["JobEscrow"], selector("actionDigestOf(bytes32)") + action_id)

    def anchor_digest(self, action_id: bytes) -> bytes:
        return self.call(self.addresses["ResultAnchor"], selector("actionDigestOf(bytes32)") + action_id)

    def anchor_of(self, anchor_id: bytes) -> tuple[bytes, int]:
        reply = self.call(self.addresses["ResultAnchor"], selector("getAnchor(bytes32)") + anchor_id)
        return reply[:32], int.from_bytes(reply[32:], "big")

    def has_role(self, contract: str, role_name: str, holder: bytes) -> bool:
        data = selector("hasRole(bytes32,address)") + role(role_name) + address_word(holder)
        return bool(int.from_bytes(self.call(self.addresses[contract], data), "big"))

    def funding_paused(self) -> bool:
        return bool(int.from_bytes(self.call(self.addresses["JobEscrow"], selector("fundingPaused()")), "big"))

    def governed(self, contract: str, data: bytes) -> dict:
        receipt = self.rpc.receipt(
            self.rpc(
                "eth_sendTransaction",
                {
                    "from": "0x" + self.governance.hex(),
                    "to": "0x" + self.addresses[contract].hex(),
                    "data": "0x" + data.hex(),
                    "gas": hex(500_000),
                },
            )
        )
        assert receipt["status"] == "0x1"
        return receipt

    # --- the setup that is not under test (raw calldata) ---

    def fund_escrow(
        self, escrow_id: bytes | None = None, amount: int = DEPOSIT, *, ttl: int = QUOTE_LIFETIME
    ) -> tuple[bytes, int]:
        """Mint credit to a fresh payer, approve and ``fund``. Returns ``(escrow_id, expires_at)``; the payer is
        ``self.keys["payer"]`` and the payee ``self.keys["payee"]``."""
        escrow_id = escrow_id or random_id()
        payer, payee = self.keys["payer"], self.keys["payee"]
        escrow = self.addresses["JobEscrow"]
        now = self.head_time()
        expires = now + ttl
        self.send_ok(
            payer,
            self.addresses["ComputeToken"],
            selector("approve(address,uint256)") + address_word(escrow) + word(amount),
        )
        quote = (
            escrow_id
            + address_word(payer.address)
            + address_word(payee.address)
            + word(amount)
            + word(expires)
            + self.registry_ref
            + word(1)
            + self.deployment_id
        )
        domain = keccak256(
            _DOMAIN_TYPEHASH + keccak256(b"Foxism Job Escrow") + keccak256(b"1") + word(CHAIN_ID) + address_word(escrow)
        )
        digest = keccak256(b"\x19\x01" + domain + keccak256(_QUOTE_TYPEHASH + quote))
        raw = self.keys["quote_signer"].secret.sign_recoverable(digest, hasher=None)
        signature = raw[:64] + bytes([raw[64] + 27])
        data = (
            selector("fund((bytes32,address,address,uint256,uint64,bytes32,uint64,bytes32),bytes)")
            + quote
            + word(9 * 32)
            + word(len(signature))
            + padded(signature)
        )
        self.send_ok(payer, escrow, data)
        assert self.escrow_state(escrow_id) == _STATE["FUNDED"]
        return escrow_id, expires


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


def _constructor(
    name: str, config: dict, deployment_id: bytes, addresses: dict[str, bytes], governance: bytes
) -> bytes:
    delay, governed = word(1), address_word(governance)
    if name == "ComputeToken":
        token = config["token"]
        label, symbol = token["name"].encode(), token["symbol"].encode()
        head_size = 9 * 32
        label_tail, symbol_tail = word(len(label)) + padded(label), word(len(symbol)) + padded(symbol)
        return (
            word(head_size)
            + word(head_size + len(label_tail))
            + word(token["decimals"])
            + word(int(token["supplyCapBaseUnits"]))
            + word(int(config["faucet"]["claimAmountBaseUnits"]))
            + word(int(config["faucet"]["dailyCapBaseUnits"]))
            + deployment_id
            + delay
            + governed
            + label_tail
            + symbol_tail
        )
    if name == "JobEscrow":
        ttl = word(config["escrow"]["maxQuoteTtlSeconds"])
        return (
            address_word(addresses["ComputeToken"])
            + address_word(addresses["GPURegistry"])
            + deployment_id
            + ttl
            + delay
            + governed
        )
    return deployment_id + delay + governed  # GPURegistry and ResultAnchor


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
                name, pin["config"], deployment_id, addresses, governance
            )
            sent = rpc(
                "eth_sendTransaction",
                {"from": "0x" + deployer.hex(), "data": "0x" + creation.hex(), "gas": hex(8_000_000)},
            )
            receipt = rpc.receipt(sent)
            assert receipt["status"] == "0x1", name
            addresses[name] = bytes.fromhex(receipt["contractAddress"][2:])
            blocks[name] = int(receipt["blockNumber"], 16)
        roles = (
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
        keys = {name: Key() for name in roles}
        for key in keys.values():
            rpc("anvil_setBalance", "0x" + key.address.hex(), hex(100 * ETHER))
        built = Chain(rpc, deployment_id, addresses, keys, governance, random_id(), pin["config"], blocks)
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
        # the provider that the escrow checks (ref, wallet = payee, version 1, active) and the payer's credit
        built.send_ok(
            keys["registrar"],
            addresses["GPURegistry"],
            selector("registerProvider(bytes32,address,bytes32)")
            + built.registry_ref
            + address_word(keys["payee"].address)
            + random_id(),
        )
        now = built.head_time()
        claim_amount = int(pin["config"]["faucet"]["claimAmountBaseUnits"])
        built.send_ok(
            keys["faucet_minter"],
            addresses["ComputeToken"],
            selector("mintClaim(bytes32,address,uint64,uint64)")
            + random_id()
            + address_word(keys["payer"].address)
            + word(now // DAY)
            + word(now + 600),
        )
        assert built.balance_of(keys["payer"].address) == claim_amount
        yield built
    finally:
        rpc.close()
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def obligation_must_not_leak(obligation, haystack: bytes) -> None:
    """The internal id (the obligation of the action) is never on chain, in either of its two byte forms."""
    assert obligation.bytes not in haystack
    assert obligation.hex.encode() not in haystack
    assert str(obligation).encode() not in haystack


def only_known_words(receipt: dict, allowed: set[bytes]) -> None:
    """The logs carry nothing but the action's own values and the event signature hashes."""
    signatures = {bytes.fromhex(t[2:]) for t in (_BOUND_TOPIC, _PAID_TOPIC, _REFUNDED_TOPIC, _ANCHORED_TOPIC)}
    assert set(log_words(receipt)) <= allowed | signatures


# --- offline: the builders reproduce the pinned signed-transaction vectors --------------------------------------------


def _vector(case_id: str) -> dict:
    cases = json.loads((VECTORS / "positive_cases.json").read_text(encoding="utf8"))["cases"]
    return next(case for case in cases if case["id"] == case_id)


def _pinned(case: dict, contract: str) -> DeploymentKey:
    pin = case["pin"]
    return DeploymentKey(
        pin["chainId"], bytes.fromhex(pin["contracts"][contract][2:]), bytes.fromhex(pin["deploymentId"][2:])
    )


@pytest.mark.parametrize(
    ("case_id", "decision"), [("PV-006", None), ("PV-007", Decision.PAY), ("PV-008", Decision.REFUND), ("PV-009", None)]
)
def test_01_builders_reproduce_the_vectors_with_the_pinned_deployment(case_id: str, decision) -> None:
    case = _vector(case_id)
    args = case["arguments"]
    action_id = bytes.fromhex(args["actionId"][2:])
    if case_id == "PV-006":
        action = bind_action(_pinned(case, "JobEscrow"), bytes.fromhex(args["escrowId"][2:]), action_id, uuid4())
    elif case_id == "PV-009":
        action = publish_action(
            _pinned(case, "ResultAnchor"),
            bytes.fromhex(args["anchorId"][2:]),
            bytes.fromhex(args["commitment"][2:]),
            args["schemeVersion"],
            action_id,
            uuid4(),
        )
    else:
        action = settle_action(
            _pinned(case, "JobEscrow"), bytes.fromhex(args["escrowId"][2:]), decision, action_id, uuid4()
        )
    assert "0x" + action.calldata.hex() == case["stored"]["calldata"]
    assert "0x" + action.expected_digest.hex() == case["stored"]["expectedDigest"]
    assert "0x" + action.selector.hex() == case["stored"]["calldata"][:10]


# --- BIND ---------------------------------------------------------------------------------------------------------------


def test_02_bind_from_the_binder_lane_matches_state_event_and_python_digest(chain: Chain) -> None:
    escrow_id, _ = chain.fund_escrow()
    intent = uuid4()
    action = bind_action(chain.escrow, escrow_id, random_id(), intent)
    assert chain.escrow_digest(action.action_id) == bytes(32)
    receipt = chain.send_action(chain.keys["binder"], action)
    assert receipt["status"] == "0x1"
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    assert chain.escrow_digest(action.action_id) == action.expected_digest  # the contract accepted the Python digest
    (event,) = [e for e in receipt["logs"] if e["topics"][0] == _BOUND_TOPIC]
    assert event["address"].lower() == "0x" + chain.addresses["JobEscrow"].hex()
    assert event["topics"][1:] == ["0x" + escrow_id.hex(), "0x" + action.action_id.hex()]
    assert bytes.fromhex(event["data"][2:]) == action.expected_digest
    only_known_words(receipt, {escrow_id, action.action_id, action.expected_digest})
    obligation_must_not_leak(intent, action.calldata + b"".join(log_words(receipt)))
    assert len(action.calldata) == 4 + 2 * 32  # selector, escrowId, actionId: nothing else


def test_03_bind_refused_for_every_other_role_lane(chain: Chain) -> None:
    escrow_id, _ = chain.fund_escrow()
    action = bind_action(chain.escrow, escrow_id, random_id(), uuid4())
    for lane in ("settlement", "publisher", "pauser", "registrar", "faucet_minter", "quote_signer", "stranger"):
        key = chain.keys[lane]
        chain.refused(key, action, _UNAUTHORIZED + address_word(key.address) + role("BINDER_ROLE"))
        assert chain.escrow_state(escrow_id) == _STATE["FUNDED"]
        assert chain.escrow_digest(action.action_id) == bytes(32)


def test_04_bind_replay_unknown_escrow_and_a_wrong_digest_are_refused(chain: Chain) -> None:
    escrow_id, _ = chain.fund_escrow()
    binder = chain.keys["binder"]
    action = bind_action(chain.escrow, escrow_id, random_id(), uuid4())
    chain.send_ok(binder, action.deployment.contract, action.calldata)
    # replay of the same action id: the unused-action check comes before the state check
    chain.refused(binder, action, "ActionIdUsed")
    # a second action id for the same escrow: the escrow is no longer FUNDED
    chain.refused(binder, bind_action(chain.escrow, escrow_id, random_id(), uuid4()), "WrongEscrowState")
    # an escrow that was never funded
    unknown = bind_action(chain.escrow, random_id(), random_id(), uuid4())
    chain.refused(binder, unknown, "WrongEscrowState")
    assert chain.escrow_digest(unknown.action_id) == bytes(32)
    # a wrong digest is refused by the builder-side check and is not what the chain stored
    flipped = bytes([action.expected_digest[0] ^ 1]) + action.expected_digest[1:]
    with pytest.raises(Exception, match="expected_digest"):
        validate_action(dataclasses.replace(action, expected_digest=flipped))
    assert chain.escrow_digest(action.action_id) != flipped
    # the digest binds the deployment: the same escrow on another deployment id or contract is another digest
    other_id = bind_action(
        DeploymentKey(CHAIN_ID, chain.escrow.contract, random_id()), escrow_id, action.action_id, uuid4()
    )
    other_contract = bind_action(
        DeploymentKey(CHAIN_ID, random_address(), chain.deployment_id), escrow_id, action.action_id, uuid4()
    )
    assert other_id.expected_digest != chain.escrow_digest(action.action_id)
    assert other_contract.expected_digest != chain.escrow_digest(action.action_id)
    # the digest binds the escrow: another escrow id is another digest
    assert bind_action(chain.escrow, random_id(), action.action_id, uuid4()).expected_digest != action.expected_digest


def test_05_bind_after_pause_and_after_expiry_with_the_safe_exit(chain: Chain) -> None:
    escrow_id, _ = chain.fund_escrow()
    binder, pauser = chain.keys["binder"], chain.keys["pauser"]
    pause = selector("pauseFunding()")
    # only the pauser may pause; a stranger may not
    assert chain.reverts_with(chain.addresses["JobEscrow"], pause, chain.keys["stranger"].address)[:4] == _UNAUTHORIZED
    chain.send_ok(pauser, chain.addresses["JobEscrow"], pause)
    assert chain.funding_paused()
    action = bind_action(chain.escrow, escrow_id, random_id(), uuid4())
    chain.refused(binder, action, "FundingIsPaused")
    assert chain.escrow_state(escrow_id) == _STATE["FUNDED"]
    chain.governed("JobEscrow", selector("resumeFunding()"))
    assert not chain.funding_paused()
    chain.send_ok(binder, action.deployment.contract, action.calldata)
    assert chain.escrow_digest(action.action_id) == action.expected_digest


def test_06_an_expired_unbound_escrow_cannot_be_bound_and_is_reclaimed_by_the_payer(chain: Chain) -> None:
    escrow_id, expires = chain.fund_escrow()
    payer, binder = chain.keys["payer"], chain.keys["binder"]
    before = chain.balance_of(payer.address)
    escrow = chain.addresses["JobEscrow"]
    chain.rpc("evm_setNextBlockTimestamp", hex(expires + 1))
    chain.rpc("evm_mine")
    action = bind_action(chain.escrow, escrow_id, random_id(), uuid4())
    chain.refused(binder, action, "QuoteExpired")
    chain.send_ok(payer, escrow, selector("reclaimExpired(bytes32)") + escrow_id)  # the safe exit, open to the payer
    assert chain.escrow_state(escrow_id) == _STATE["REFUNDED"]
    assert chain.balance_of(payer.address) == before + DEPOSIT
    assert chain.total_held() == 0
    chain.refused(binder, bind_action(chain.escrow, escrow_id, random_id(), uuid4()), "WrongEscrowState")


# --- SETTLE -------------------------------------------------------------------------------------------------------------


def _bound(chain: Chain, amount: int = DEPOSIT) -> bytes:
    escrow_id, _ = chain.fund_escrow(amount=amount)
    chain.send_ok(
        chain.keys["binder"], chain.escrow.contract, bind_action(chain.escrow, escrow_id, random_id(), uuid4()).calldata
    )
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    return escrow_id


@pytest.mark.parametrize("decision", [Decision.PAY, Decision.REFUND])
def test_07_settle_from_the_settlement_lane_conserves_the_deposit(chain: Chain, decision: Decision) -> None:
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    supply = chain.total_supply()
    escrow_id = _bound(chain)
    payer_after_deposit, payee_before = chain.balance_of(payer), chain.balance_of(payee)
    assert chain.balance_of(chain.escrow.contract) == chain.total_held() == DEPOSIT
    intent = uuid4()
    action = SettleBuilder().build(
        escrow=EscrowRef(chain.escrow, escrow_id), decision=decision, action_id=random_id(), obligation_id=intent
    )
    receipt = chain.send_action(chain.keys["settlement"], action)
    assert receipt["status"] == "0x1"
    paid, refunded = chain.balance_of(payee) - payee_before, chain.balance_of(payer) - payer_after_deposit
    assert paid + refunded == DEPOSIT  # sum of deposits = payouts + refunds
    assert (paid, refunded) == ((DEPOSIT, 0) if decision is Decision.PAY else (0, DEPOSIT))
    assert chain.balance_of(chain.escrow.contract) == chain.total_held() == 0
    assert chain.total_supply() == supply  # nothing minted or burned by settlement
    assert chain.escrow_state(escrow_id) == _STATE["PAID" if decision is Decision.PAY else "REFUNDED"]
    assert chain.escrow_digest(action.action_id) == action.expected_digest
    event_topic, recipient = (_PAID_TOPIC, payee) if decision is Decision.PAY else (_REFUNDED_TOPIC, payer)
    (event,) = [e for e in receipt["logs"] if e["topics"][0] == event_topic]
    assert event["address"].lower() == "0x" + chain.escrow.contract.hex()
    assert event["topics"][1:] == [
        "0x" + escrow_id.hex(),
        "0x" + address_word(recipient).hex(),
        "0x" + action.action_id.hex(),
    ]
    assert bytes.fromhex(event["data"][2:]) == word(DEPOSIT) + action.expected_digest
    assert not [e for e in receipt["logs"] if e["topics"][0] in {_PAID_TOPIC, _REFUNDED_TOPIC} and e is not event]
    obligation_must_not_leak(intent, action.calldata + b"".join(log_words(receipt)))
    assert len(action.calldata) == 4 + 3 * 32  # selector, escrowId, decision, actionId
    assert action.decision == int(decision)


def test_08_two_escrows_pay_and_refund_conserve_the_sum_of_deposits(chain: Chain) -> None:
    payer, payee = chain.keys["payer"].address, chain.keys["payee"].address
    start_payer, start_payee = chain.balance_of(payer), chain.balance_of(payee)
    first, second = 30 * ETHER, 50 * ETHER
    escrows = [(_bound(chain, first), Decision.PAY), (_bound(chain, second), Decision.REFUND)]
    assert chain.total_held() == first + second
    for escrow_id, decision in escrows:
        action = settle_action(chain.escrow, escrow_id, decision, random_id(), uuid4())
        chain.send_ok(chain.keys["settlement"], action.deployment.contract, action.calldata)
    payouts, refunds = chain.balance_of(payee) - start_payee, chain.balance_of(payer) - (start_payer - first - second)
    assert (payouts, refunds) == (first, second)
    assert payouts + refunds == first + second  # sum of deposits
    assert chain.balance_of(chain.escrow.contract) == chain.total_held() == 0


def test_09_settle_refused_for_every_other_role_lane(chain: Chain) -> None:
    escrow_id = _bound(chain)
    action = settle_action(chain.escrow, escrow_id, Decision.PAY, random_id(), uuid4())
    for lane in (
        "binder",
        "publisher",
        "pauser",
        "registrar",
        "faucet_minter",
        "quote_signer",
        "payer",
        "payee",
        "stranger",
    ):
        key = chain.keys[lane]
        chain.refused(key, action, _UNAUTHORIZED + address_word(key.address) + role("SETTLEMENT_ROLE"))
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    assert chain.escrow_digest(action.action_id) == bytes(32)
    assert chain.balance_of(chain.keys["payee"].address) == 0


def test_10_settle_replay_wrong_decision_wrong_escrow_and_wrong_digest_are_refused(chain: Chain) -> None:
    settlement = chain.keys["settlement"]
    escrow_id = _bound(chain)
    # a wrong decision never reaches the chain through the builder ...
    for bad in (0, 3, True, 1, 2.0):
        with pytest.raises(Exception, match="decision"):
            settle_action(chain.escrow, escrow_id, bad, random_id(), uuid4())  # type: ignore[arg-type]
    # ... and raw calldata with an unsupported decision value is refused by the contract
    good = settle_action(chain.escrow, escrow_id, Decision.PAY, random_id(), uuid4())
    selector_ = good.selector
    for value in (0, 3, 255):
        raw = selector_ + escrow_id + word(value) + random_id()
        assert chain.reverts_with(chain.escrow.contract, raw, settlement.address) == _ERRORS["InvalidDecision"]
        assert chain.send(settlement, chain.escrow.contract, raw)["status"] == "0x0"
    assert chain.escrow_state(escrow_id) == _STATE["BOUND"]
    # an escrow that is only FUNDED (not bound) and one that does not exist
    funded, _ = chain.fund_escrow(amount=DEPOSIT)
    chain.refused(
        settlement, settle_action(chain.escrow, funded, Decision.PAY, random_id(), uuid4()), "WrongEscrowState"
    )
    unknown = settle_action(chain.escrow, random_id(), Decision.PAY, random_id(), uuid4())
    chain.refused(settlement, unknown, "WrongEscrowState")
    # the digest of the other decision is not what the chain stores for this one
    refund_digest = settle_action(chain.escrow, escrow_id, Decision.REFUND, good.action_id, uuid4()).expected_digest
    assert refund_digest != good.expected_digest
    chain.send_ok(settlement, good.deployment.contract, good.calldata)
    assert chain.escrow_digest(good.action_id) == good.expected_digest != refund_digest
    flipped = bytes([good.expected_digest[0] ^ 1]) + good.expected_digest[1:]
    with pytest.raises(Exception, match="expected_digest"):
        validate_action(dataclasses.replace(good, expected_digest=flipped))
    # a decision that does not match the calldata is refused by the builder-side check
    with pytest.raises(Exception, match="decision"):
        validate_action(dataclasses.replace(good, decision=2))
    # replay of the settled action id and a second settle of the same escrow: one terminal transition only
    chain.refused(settlement, good, "ActionIdUsed")
    chain.refused(
        settlement, settle_action(chain.escrow, escrow_id, Decision.REFUND, random_id(), uuid4()), "WrongEscrowState"
    )
    assert chain.escrow_state(escrow_id) == _STATE["PAID"]
    assert chain.balance_of(chain.keys["payee"].address) == DEPOSIT
    assert chain.balance_of(chain.escrow.contract) == chain.total_held() == DEPOSIT  # only the funded, unbound one


def test_11_settle_stays_open_while_funding_is_paused(chain: Chain) -> None:
    escrow_id = _bound(chain)
    chain.send_ok(chain.keys["pauser"], chain.addresses["JobEscrow"], selector("pauseFunding()"))
    assert chain.funding_paused()
    action = settle_action(chain.escrow, escrow_id, Decision.REFUND, random_id(), uuid4())
    chain.send_ok(chain.keys["settlement"], action.deployment.contract, action.calldata)
    assert chain.escrow_state(escrow_id) == _STATE["REFUNDED"]
    assert chain.escrow_digest(action.action_id) == action.expected_digest
    assert chain.balance_of(chain.escrow.contract) == chain.total_held() == 0


# --- PUBLISH ------------------------------------------------------------------------------------------------------------


def test_12_publish_from_the_anchor_lane_matches_state_event_and_python_digest(chain: Chain) -> None:
    receipt_blob = os.urandom(96)  # stands for a raw signed receipt: it is never an input of the calldata
    commitment = random_id()
    anchor_id = random_id()
    intent = uuid4()
    action = publish_action(chain.anchor, anchor_id, commitment, 1, random_id(), intent)
    assert chain.anchor_digest(action.action_id) == bytes(32)
    receipt = chain.send_action(chain.keys["publisher"], action)
    assert receipt["status"] == "0x1"
    assert chain.anchor_of(anchor_id) == (commitment, 1)
    assert chain.anchor_digest(action.action_id) == action.expected_digest
    (event,) = [e for e in receipt["logs"] if e["topics"][0] == _ANCHORED_TOPIC]
    assert event["address"].lower() == "0x" + chain.anchor.contract.hex()
    assert event["topics"][1:] == ["0x" + anchor_id.hex(), "0x" + action.action_id.hex()]
    assert bytes.fromhex(event["data"][2:]) == commitment + word(1) + action.expected_digest
    only_known_words(receipt, {anchor_id, commitment, word(1), action.action_id, action.expected_digest})
    haystack = action.calldata + b"".join(log_words(receipt))
    obligation_must_not_leak(intent, haystack)
    for fragment in (receipt_blob, receipt_blob[:32], receipt_blob[32:64], receipt_blob[64:]):
        assert fragment not in haystack
    assert len(action.calldata) == 4 + 4 * 32  # selector, anchorId, commitment, schemeVersion, actionId: no payload


def test_13_publish_duplicate_replay_wrong_lane_and_wrong_digest_are_refused(chain: Chain) -> None:
    publisher = chain.keys["publisher"]
    anchor_id, commitment = random_id(), random_id()
    action = publish_action(chain.anchor, anchor_id, commitment, 1, random_id(), uuid4())
    for lane in ("binder", "settlement", "pauser", "registrar", "faucet_minter", "stranger"):
        key = chain.keys[lane]
        chain.refused(key, action, _UNAUTHORIZED + address_word(key.address) + role("ANCHOR_PUBLISHER_ROLE"))
        assert chain.anchor_of(anchor_id) == (bytes(32), 0)
    chain.send_ok(publisher, action.deployment.contract, action.calldata)
    chain.refused(publisher, action, "ActionIdUsed")  # replay of the same action id
    # a duplicate of the anchor under a new action id, with the same or another commitment, is a conflict
    chain.refused(
        publisher, publish_action(chain.anchor, anchor_id, commitment, 1, random_id(), uuid4()), "AnchorConflict"
    )
    chain.refused(
        publisher, publish_action(chain.anchor, anchor_id, random_id(), 1, random_id(), uuid4()), "AnchorConflict"
    )
    assert chain.anchor_of(anchor_id) == (commitment, 1)
    # an unsupported scheme version never leaves the builder, and raw calldata with one is refused by the contract
    for bad in (0, 2, True):
        with pytest.raises(Exception, match="scheme_version"):
            publish_action(chain.anchor, random_id(), random_id(), bad, random_id(), uuid4())  # type: ignore[arg-type]
    raw = action.selector + random_id() + random_id() + word(2) + random_id()
    assert chain.reverts_with(chain.anchor.contract, raw, publisher.address) == _ERRORS["UnsupportedScheme"]
    # the digest binds every argument; a flipped digest is refused by the builder-side check
    flipped = bytes([action.expected_digest[0] ^ 1]) + action.expected_digest[1:]
    with pytest.raises(Exception, match="expected_digest"):
        validate_action(dataclasses.replace(action, expected_digest=flipped))
    assert chain.anchor_digest(action.action_id) == action.expected_digest != flipped
    other = publish_action(chain.anchor, anchor_id, random_id(), 1, action.action_id, uuid4())
    assert other.expected_digest != chain.anchor_digest(action.action_id)
    # ResultAnchor has no pause or safe exit (CONTRACTS.md section 6): nothing further to exercise there


def test_14_the_builders_selectors_equal_the_action_map_and_the_contracts_abi(chain: Chain) -> None:
    kinds = {k["kind"]: k for k in json.loads((VECTORS / "action_map.json").read_text(encoding="utf8"))["kinds"]}
    built = {
        "BIND": bind_action(chain.escrow, random_id(), random_id(), uuid4()),
        "SETTLE": settle_action(chain.escrow, random_id(), Decision.PAY, random_id(), uuid4()),
        "PUBLISH": publish_action(chain.anchor, random_id(), random_id(), 1, random_id(), uuid4()),
    }
    for kind, action in built.items():
        assert "0x" + action.selector.hex() == kinds[kind]["selector"]
        assert action.selector == selector(kinds[kind]["function"])
        contract = kinds[kind]["contract"]
        assert action.deployment.contract == chain.addresses[contract]
        artifact = json.loads((OUT / f"{contract}.sol/{contract}.json").read_text(encoding="utf8"))
        assert artifact["methodIdentifiers"][kinds[kind]["function"]] == kinds[kind]["selector"][2:]
