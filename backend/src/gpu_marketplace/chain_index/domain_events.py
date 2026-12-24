"""Pure decoder for finalized, non-escrow A-IDX domain observations.

The caller supplies one exact deployment stream and a bounded, verified finalized block-hash
range. This module has no persistence capability and never reads chain_actions. A future consumer
must persist its complete output atomically with the canonical events and checkpoint through the
TV2-owned store contract.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TypeAlias

from gpu_marketplace.chain_index.ports import FinalizedEvent
from gpu_marketplace.common.a_rpc_manifest import load_cabi_artifacts
from gpu_marketplace.common.chain_values import DeploymentKey, MAX_UINT256


class DomainEventFault(ValueError):
    """Stable, value-free failure from decoding a finalized domain event."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class DomainContract(StrEnum):
    GPU_REGISTRY = "GPURegistry"
    COMPUTE_TOKEN = "ComputeToken"
    RESULT_ANCHOR = "ResultAnchor"


class ProviderEventKind(StrEnum):
    REGISTER = "ProviderRegistered"
    UPDATE = "ProviderUpdated"
    DEACTIVATE = "ProviderDeactivated"
    REACTIVATE = "ProviderReactivated"


_EXPECTED_SIGNATURES: Mapping[DomainContract, Mapping[str, str]] = MappingProxyType(
    {
        DomainContract.GPU_REGISTRY: MappingProxyType(
            {
                "ProviderRegistered": "ProviderRegistered(bytes32,address,uint64,bytes32,bytes32)",
                "ProviderUpdated": "ProviderUpdated(bytes32,address,uint64,bytes32,bytes32)",
                "ProviderDeactivated": "ProviderDeactivated(bytes32,uint64,bytes32,bytes32)",
                "ProviderReactivated": "ProviderReactivated(bytes32,address,uint64,bytes32,bytes32)",
            }
        ),
        DomainContract.COMPUTE_TOKEN: MappingProxyType(
            {"FaucetClaimMinted": "FaucetClaimMinted(bytes32,address,uint256,bytes32)"}
        ),
        DomainContract.RESULT_ANCHOR: MappingProxyType(
            {"ResultAnchored": "ResultAnchored(bytes32,bytes32,uint16,bytes32,bytes32)"}
        ),
    }
)

_UINT64_MAX = (1 << 64) - 1
_UINT16_MAX = (1 << 16) - 1
_MAX_BLOCK_NUMBER = (1 << 63) - 1


def domain_event_topics_from_cabi(
    artifacts: object | None = None,
) -> Mapping[DomainContract, Mapping[bytes, str]]:
    """Load exact allowlisted event selectors from the bundled, hash-verified C-ABI."""
    if artifacts is None:
        artifacts = load_cabi_artifacts()
    signatures = getattr(artifacts, "signatures", None)
    contracts = signatures.get("contracts") if isinstance(signatures, Mapping) else None
    if not isinstance(contracts, Mapping):
        raise ValueError("invalid pinned C-ABI signatures")

    result: dict[DomainContract, Mapping[bytes, str]] = {}
    for contract, expected in _EXPECTED_SIGNATURES.items():
        entry = contracts.get(contract.value)
        events = entry.get("events") if isinstance(entry, Mapping) else None
        if not isinstance(events, Sequence) or isinstance(events, (str, bytes, bytearray)):
            raise ValueError(f"pinned {contract.value} event inventory is missing")
        by_topic: dict[bytes, str] = {}
        by_name: dict[str, str] = {}
        for event in events:
            if not isinstance(event, Mapping):
                raise ValueError(f"invalid pinned {contract.value} event entry")
            signature = event.get("signature")
            topic_text = event.get("topic0")
            if type(signature) is not str or type(topic_text) is not str:
                raise ValueError(f"invalid pinned {contract.value} event identity")
            name = signature.split("(", 1)[0]
            if name not in expected:
                continue
            if signature != expected[name]:
                raise ValueError(f"pinned {contract.value} signature differs from the A-IDX contract")
            topic = _hex(topic_text, 32, "MALFORMED_TOPIC")
            if topic in by_topic or name in by_name:
                raise ValueError(f"duplicate pinned {contract.value} event identity")
            by_topic[topic] = name
            by_name[name] = signature
        if set(by_name) != set(expected):
            raise ValueError(f"pinned {contract.value} event inventory is incomplete")
        result[contract] = MappingProxyType(by_topic)
    return MappingProxyType(result)


@dataclass(frozen=True, slots=True)
class FinalizedBoundary:
    """One stream's trusted finalized range; pending heights are intentionally excluded."""

    stream: DeploymentKey
    contract: DomainContract
    observed_chain_id: int
    generation: int
    block_hashes: Mapping[int, bytes]

    def __post_init__(self) -> None:
        if type(self.observed_chain_id) is not int or self.observed_chain_id != self.stream.chain_id:
            raise DomainEventFault("CHAIN_ID_MISMATCH")
        if type(self.generation) is not int or self.generation < 0:
            raise DomainEventFault("INVALID_GENERATION")
        if not isinstance(self.contract, DomainContract):
            raise DomainEventFault("INVALID_CONTRACT")
        if not isinstance(self.block_hashes, Mapping) or not self.block_hashes:
            raise DomainEventFault("EMPTY_FINALIZED_BOUNDARY")
        copied: dict[int, bytes] = {}
        for number, block_hash in self.block_hashes.items():
            if type(number) is not int or number < 0 or number > _MAX_BLOCK_NUMBER:
                raise DomainEventFault("INVALID_FINALIZED_BLOCK_NUMBER")
            if type(block_hash) is not bytes or len(block_hash) != 32:
                raise DomainEventFault("INVALID_FINALIZED_BLOCK_HASH")
            copied[number] = block_hash
        numbers = sorted(copied)
        if len(numbers) != numbers[-1] - numbers[0] + 1:
            raise DomainEventFault("NONCONTIGUOUS_FINALIZED_BOUNDARY")
        object.__setattr__(self, "block_hashes", MappingProxyType(copied))


@dataclass(frozen=True, slots=True)
class CanonicalEventIdentity:
    """Immutable event identity and the checkpoint generation that authorized projection."""

    stream: DeploymentKey
    generation: int
    event: FinalizedEvent

    def __post_init__(self) -> None:
        if type(self.generation) is not int or self.generation < 0:
            raise DomainEventFault("INVALID_GENERATION")

    @property
    def event_key(self) -> tuple[int, bytes, int]:
        return (self.stream.chain_id, self.event.tx_hash, self.event.log_index)


@dataclass(frozen=True, slots=True)
class ProviderFinalizedObservation:
    identity: CanonicalEventIdentity
    kind: ProviderEventKind
    provider_ref: bytes
    chain_version: int
    wallet: bytes | None
    action_id: bytes
    action_digest: bytes


@dataclass(frozen=True, slots=True)
class FaucetMintObservation:
    identity: CanonicalEventIdentity
    claim_id: bytes
    recipient: bytes
    amount: int
    action_digest: bytes


@dataclass(frozen=True, slots=True)
class ResultAnchorObservation:
    identity: CanonicalEventIdentity
    anchor_id: bytes
    commitment: bytes
    scheme_version: int
    action_id: bytes
    action_digest: bytes


DomainObservation: TypeAlias = (
    ProviderFinalizedObservation | FaucetMintObservation | ResultAnchorObservation
)


@dataclass(frozen=True, slots=True)
class _ProviderPayload:
    kind: ProviderEventKind
    provider_ref: bytes
    chain_version: int
    wallet: bytes | None
    action_id: bytes
    action_digest: bytes


@dataclass(frozen=True, slots=True)
class _FaucetPayload:
    claim_id: bytes
    recipient: bytes
    amount: int
    action_digest: bytes


@dataclass(frozen=True, slots=True)
class _AnchorPayload:
    anchor_id: bytes
    commitment: bytes
    scheme_version: int
    action_id: bytes
    action_digest: bytes


_DecodedPayload: TypeAlias = _ProviderPayload | _FaucetPayload | _AnchorPayload


def decode_finalized_domain_log(
    raw: Mapping[str, object],
    boundary: FinalizedBoundary,
    topics: Mapping[DomainContract, Mapping[bytes, str]] | None = None,
) -> DomainObservation:
    """Decode one log only when its deployment and exact finalized block are proven."""
    if not isinstance(raw, Mapping):
        raise DomainEventFault("MALFORMED_LOG")
    removed = raw.get("removed", False)
    if type(removed) is not bool:
        raise DomainEventFault("MALFORMED_REMOVED_FLAG")
    if removed:
        raise DomainEventFault("REMOVED_FINALIZED_LOG")

    address = _hex(raw.get("address"), 20, "MALFORMED_ADDRESS")
    if address != boundary.stream.contract:
        raise DomainEventFault("WRONG_DEPLOYMENT")
    raw_topics = raw.get("topics")
    if not isinstance(raw_topics, list) or not 1 <= len(raw_topics) <= 4:
        raise DomainEventFault("MALFORMED_TOPICS")
    decoded_topics = tuple(_hex(item, 32, "MALFORMED_TOPIC") for item in raw_topics)
    inventory = topics if topics is not None else domain_event_topics_from_cabi()
    contract_topics = inventory.get(boundary.contract)
    if not isinstance(contract_topics, Mapping):
        raise DomainEventFault("EVENT_INVENTORY_MISSING")
    event_name = contract_topics.get(decoded_topics[0])
    if event_name is None:
        raise DomainEventFault("UNKNOWN_DOMAIN_EVENT")

    block_number = _quantity(raw.get("blockNumber"), "MALFORMED_BLOCK_NUMBER")
    expected_hash = boundary.block_hashes.get(block_number)
    if expected_hash is None:
        raise DomainEventFault("NOT_FINALIZED")
    block_hash = _hex(raw.get("blockHash"), 32, "MALFORMED_BLOCK_HASH")
    if block_hash != expected_hash:
        raise DomainEventFault("FINALIZED_REORG")
    tx_hash = _hex(raw.get("transactionHash"), 32, "MALFORMED_TRANSACTION_HASH")
    log_index = _quantity(raw.get("logIndex"), "MALFORMED_LOG_INDEX")
    data = _hex_data(raw.get("data"))
    payload = _decode_payload(boundary.contract, event_name, decoded_topics, data)

    if isinstance(payload, _ProviderPayload):
        action_id, action_digest = payload.action_id, payload.action_digest
    elif isinstance(payload, _AnchorPayload):
        action_id, action_digest = payload.action_id, payload.action_digest
    else:
        # ComputeToken defines the claim id as the mintClaim action id.
        action_id, action_digest = payload.claim_id, payload.action_digest
    event = FinalizedEvent(
        tx_hash=tx_hash,
        log_index=log_index,
        block_number=block_number,
        block_hash=block_hash,
        topics=decoded_topics,
        data=data,
        action_id=action_id,
        action_digest=action_digest,
    )
    identity = CanonicalEventIdentity(boundary.stream, boundary.generation, event)
    if isinstance(payload, _ProviderPayload):
        return ProviderFinalizedObservation(
            identity, payload.kind, payload.provider_ref, payload.chain_version,
            payload.wallet, payload.action_id, payload.action_digest,
        )
    if isinstance(payload, _FaucetPayload):
        return FaucetMintObservation(
            identity, payload.claim_id, payload.recipient, payload.amount, payload.action_digest
        )
    return ResultAnchorObservation(
        identity, payload.anchor_id, payload.commitment, payload.scheme_version,
        payload.action_id, payload.action_digest,
    )


def decode_finalized_domain_batch(
    raw_logs: Sequence[Mapping[str, object]],
    boundary: FinalizedBoundary,
    topics: Mapping[DomainContract, Mapping[bytes, str]] | None = None,
) -> tuple[DomainObservation, ...]:
    """Decode all-or-nothing, reject duplicate canonical keys, and return log order."""
    if not isinstance(raw_logs, Sequence) or isinstance(raw_logs, (str, bytes, bytearray)):
        raise DomainEventFault("MALFORMED_LOG_BATCH")
    decoded = tuple(decode_finalized_domain_log(item, boundary, topics) for item in raw_logs)
    keys = tuple(item.identity.event_key for item in decoded)
    if len(keys) != len(set(keys)):
        raise DomainEventFault("DUPLICATE_EVENT_IDENTITY")
    return tuple(sorted(decoded, key=lambda item: (
        item.identity.event.block_number, item.identity.event.log_index
    )))


def require_current_generation(
    observations: Sequence[DomainObservation], expected_generation: int
) -> None:
    """Fail closed if a decoded batch was built against a stale checkpoint generation."""
    if type(expected_generation) is not int or expected_generation < 0:
        raise DomainEventFault("INVALID_GENERATION")
    if any(item.identity.generation != expected_generation for item in observations):
        raise DomainEventFault("STALE_GENERATION")


def _decode_payload(
    contract: DomainContract,
    event_name: str,
    topics: tuple[bytes, ...],
    data: bytes,
) -> _DecodedPayload:
    words = _words(data)
    if contract is DomainContract.GPU_REGISTRY:
        try:
            kind = ProviderEventKind(event_name)
        except ValueError:
            raise DomainEventFault("UNKNOWN_PROVIDER_EVENT") from None
        expected_topics = 3 if kind is ProviderEventKind.DEACTIVATE else 4
        if len(topics) != expected_topics or len(words) != 2:
            raise DomainEventFault("MALFORMED_PROVIDER_EVENT")
        provider_ref = topics[1]
        if not any(provider_ref):
            raise DomainEventFault("MALFORMED_PROVIDER_REF")
        if kind is ProviderEventKind.DEACTIVATE:
            wallet = None
            action_id = topics[2]
        else:
            wallet = _word_address(topics[2])
            action_id = topics[3]
        version = int.from_bytes(words[0], "big")
        digest = words[1]
        if not 1 <= version <= _UINT64_MAX:
            raise DomainEventFault("MALFORMED_PROVIDER_VERSION")
        _require_bytes(action_id, 32, nonzero=True, reason="MALFORMED_ACTION_ID")
        _require_bytes(digest, 32, nonzero=True, reason="MALFORMED_ACTION_DIGEST")
        return _ProviderPayload(kind, provider_ref, version, wallet, action_id, digest)

    if contract is DomainContract.COMPUTE_TOKEN:
        if event_name != "FaucetClaimMinted" or len(topics) != 3 or len(words) != 2:
            raise DomainEventFault("MALFORMED_FAUCET_MINT")
        claim_id = topics[1]
        if not any(claim_id):
            raise DomainEventFault("MALFORMED_CLAIM_ID")
        recipient = _word_address(topics[2])
        amount, digest = int.from_bytes(words[0], "big"), words[1]
        if not 1 <= amount <= MAX_UINT256:
            raise DomainEventFault("MALFORMED_MINT_AMOUNT")
        _require_bytes(digest, 32, nonzero=True, reason="MALFORMED_ACTION_DIGEST")
        return _FaucetPayload(claim_id, recipient, amount, digest)

    if event_name != "ResultAnchored" or len(topics) != 3 or len(words) != 3:
        raise DomainEventFault("MALFORMED_RESULT_ANCHOR")
    anchor_id, action_id = topics[1], topics[2]
    commitment, scheme_word, digest = words
    scheme_version = int.from_bytes(scheme_word, "big")
    if not any(anchor_id):
        raise DomainEventFault("MALFORMED_ANCHOR_ID")
    if not any(commitment):
        raise DomainEventFault("MALFORMED_COMMITMENT")
    if not 1 <= scheme_version <= _UINT16_MAX:
        raise DomainEventFault("MALFORMED_SCHEME_VERSION")
    _require_bytes(action_id, 32, nonzero=True, reason="MALFORMED_ACTION_ID")
    _require_bytes(digest, 32, nonzero=True, reason="MALFORMED_ACTION_DIGEST")
    return _AnchorPayload(anchor_id, commitment, scheme_version, action_id, digest)


def _words(data: bytes) -> tuple[bytes, ...]:
    if len(data) % 32:
        raise DomainEventFault("MALFORMED_EVENT_DATA")
    return tuple(data[offset : offset + 32] for offset in range(0, len(data), 32))


def _quantity(value: object, reason: str) -> int:
    if type(value) is not str or not re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)", value):
        raise DomainEventFault(reason)
    number = int(value[2:], 16)
    if number < 0 or number > _MAX_BLOCK_NUMBER:
        raise DomainEventFault(reason)
    return number


def _hex(value: object, size: int, reason: str) -> bytes:
    if type(value) is not str or not value.startswith("0x"):
        raise DomainEventFault(reason)
    if not re.fullmatch(rf"[0-9a-fA-F]{{{size * 2}}}", value[2:]):
        raise DomainEventFault(reason)
    return bytes.fromhex(value[2:])


def _hex_data(value: object) -> bytes:
    if type(value) is not str or not value.startswith("0x"):
        raise DomainEventFault("MALFORMED_EVENT_DATA")
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", value[2:]):
        raise DomainEventFault("MALFORMED_EVENT_DATA")
    return bytes.fromhex(value[2:])


def _word_address(word: bytes) -> bytes:
    if len(word) != 32 or any(word[:12]):
        raise DomainEventFault("MALFORMED_ADDRESS_TOPIC")
    address = word[12:]
    if not any(address):
        raise DomainEventFault("MALFORMED_ADDRESS_TOPIC")
    return address


def _require_bytes(value: object, size: int, *, nonzero: bool, reason: str) -> None:
    if type(value) is not bytes or len(value) != size or (nonzero and not any(value)):
        raise DomainEventFault(reason)
