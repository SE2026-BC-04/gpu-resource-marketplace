"""Pure C-ABI-bound type-2 validation. No loader, RPC, signer, store, or send path."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from uuid import UUID

from coincurve import PublicKey
from Crypto.Hash import keccak

from . import ports as p


class RelayTransactionValidationError(ValueError):
    """Refuse a transaction that lacks exact manifest, action, lane, obligation, or fee evidence."""


def _expected_provider_version(action: p.NewAction) -> int:
    """Read the frozen ABI version argument used to authorize the provider transition."""
    if action.kind is p.ActionKind.REGISTER_PROVIDER:
        return 0
    word_index = _PROVIDER_VERSION_WORD_INDEX.get(action.kind)
    if word_index is None:
        raise RelayTransactionValidationError("action.expected_version_kind")
    start = 4 + word_index * 32
    encoded = action.calldata[start : start + 32]
    if len(encoded) != 32:
        raise RelayTransactionValidationError("action.expected_version_calldata")
    return int.from_bytes(encoded, "big")


_ACTION_CONTRACT = {
    p.ActionKind.MINT_CLAIM: "ComputeToken",
    p.ActionKind.REGISTER_PROVIDER: "GPURegistry",
    p.ActionKind.UPDATE_PROVIDER: "GPURegistry",
    p.ActionKind.DEACTIVATE_PROVIDER: "GPURegistry",
    p.ActionKind.REACTIVATE_PROVIDER: "GPURegistry",
    p.ActionKind.BIND: "JobEscrow",
    p.ActionKind.SETTLE: "JobEscrow",
    p.ActionKind.PUBLISH: "ResultAnchor",
}
_ROLE_CONTRACT = {
    p.SignerRole.FAUCET_MINTER: "ComputeToken",
    p.SignerRole.REGISTRAR: "GPURegistry",
    p.SignerRole.BINDER: "JobEscrow",
    p.SignerRole.SETTLEMENT: "JobEscrow",
    p.SignerRole.ANCHOR_PUBLISHER: "ResultAnchor",
}
_PROVIDER_VERSION_WORD_INDEX = {
    p.ActionKind.UPDATE_PROVIDER: 2,
    p.ActionKind.DEACTIVATE_PROVIDER: 1,
    p.ActionKind.REACTIVATE_PROVIDER: 2,
}
_PROVIDER_VERSIONED_ACTIONS = frozenset(
    {
        p.ActionKind.REGISTER_PROVIDER,
        p.ActionKind.UPDATE_PROVIDER,
        p.ActionKind.DEACTIVATE_PROVIDER,
        p.ActionKind.REACTIVATE_PROVIDER,
    }
)
_SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141


@dataclass(frozen=True, slots=True)
class RelayManifestBinding:
    """Exact immutable map derived by A-COMP from canonical validation plus verified chain readiness."""

    chain_id: int
    deployment_id: bytes
    contracts: Mapping[str, bytes]
    role_contracts: Mapping[p.SignerRole, str]
    role_holders: Mapping[p.SignerRole, bytes]
    lanes: Mapping[p.SignerRole, p.LaneKey]

    def __post_init__(self) -> None:
        names = {"ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor"}
        roles = set(p.SignerRole)
        if type(self.chain_id) is not int or self.chain_id <= 0:
            raise RelayTransactionValidationError("binding.chain_id")
        if (
            type(self.deployment_id) is not bytes
            or len(self.deployment_id) != 32
            or not any(self.deployment_id)
        ):
            raise RelayTransactionValidationError("binding.deployment_id")
        if (
            set(self.contracts) != names
            or set(self.role_contracts) != roles
            or set(self.role_holders) != roles
            or set(self.lanes) != roles
        ):
            raise RelayTransactionValidationError("binding.shape")
        addresses = tuple(self.contracts[name] for name in sorted(names))
        if (
            any(type(a) is not bytes or len(a) != 20 or not any(a) for a in addresses)
            or len(set(addresses)) != 4
        ):
            raise RelayTransactionValidationError("binding.contracts")
        for role in roles:
            holder, lane = self.role_holders[role], self.lanes[role]
            if self.role_contracts[role] != _ROLE_CONTRACT[role]:
                raise RelayTransactionValidationError("binding.role_contract")
            if type(holder) is not bytes or len(holder) != 20 or not any(holder):
                raise RelayTransactionValidationError("binding.holder")
            if (
                not isinstance(lane, p.LaneKey)
                or lane.chain_id != self.chain_id
                or lane.signer != holder
            ):
                raise RelayTransactionValidationError("binding.lane")
        if len(set(self.role_holders.values())) != len(roles):
            raise RelayTransactionValidationError("binding.holder_reused")
        if len(set(self.lanes.values())) != len(roles):
            raise RelayTransactionValidationError("binding.lane_reused")
        object.__setattr__(self, "contracts", MappingProxyType(dict(self.contracts)))
        object.__setattr__(
            self, "role_contracts", MappingProxyType(dict(self.role_contracts))
        )
        object.__setattr__(
            self, "role_holders", MappingProxyType(dict(self.role_holders))
        )
        object.__setattr__(self, "lanes", MappingProxyType(dict(self.lanes)))


@dataclass(frozen=True, slots=True)
class AttemptFeeAuthority:
    """TV2-owned per-attempt approval readback; values must be persisted with signed bytes."""

    action_ref: UUID
    nonce: int
    gas_limit: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int
    replaces: UUID | None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.action_ref, UUID)
            or type(self.nonce) is not int
            or self.nonce < 0
        ):
            raise RelayTransactionValidationError("fee.identity")
        if type(self.gas_limit) is not int or self.gas_limit <= 0:
            raise RelayTransactionValidationError("fee.gas_limit")
        if type(self.max_fee_per_gas) is not int or self.max_fee_per_gas < 0:
            raise RelayTransactionValidationError("fee.max_fee")
        if (
            type(self.max_priority_fee_per_gas) is not int
            or self.max_priority_fee_per_gas < 0
        ):
            raise RelayTransactionValidationError("fee.priority")
        if self.max_priority_fee_per_gas > self.max_fee_per_gas:
            raise RelayTransactionValidationError("fee.order")
        if self.replaces is not None and not isinstance(self.replaces, UUID):
            raise RelayTransactionValidationError("fee.replaces")


@dataclass(frozen=True, slots=True)
class VerifiedActionObligation:
    """Normalized identity from an authoritative provider readback, never from caller input."""

    action_ref: UUID
    obligation_id: UUID
    action_id: bytes
    kind: p.ActionKind
    business_id: bytes
    deployment: p.DeploymentKey
    expected_digest: bytes
    expected_version: int | None = None


@dataclass(frozen=True, slots=True)
class RelayValidationContext:
    """Per-attempt evidence read outside database locks by the canonical composition."""

    binding: RelayManifestBinding
    fee_authority: AttemptFeeAuthority
    obligation: VerifiedActionObligation | None = None
    previous_fee_authority: AttemptFeeAuthority | None = None


@dataclass(frozen=True, slots=True)
class ValidatedRelayTransaction:
    action_ref: UUID
    attempt_id: UUID | None
    tx_hash: bytes
    sender: bytes
    nonce: int
    target: bytes
    calldata: bytes
    gas_limit: int
    max_fee_per_gas: int
    max_priority_fee_per_gas: int


@dataclass(frozen=True, slots=True)
class _Tx:
    chain: int
    nonce: int
    priority: int
    fee: int
    gas: int
    target: bytes
    value: int
    data: bytes
    access_list: list[object]
    parity: int
    r: int
    s: int
    signing_hash: bytes
    tx_hash: bytes


def _keccak(raw: bytes) -> bytes:
    return keccak.new(digest_bits=256, data=raw).digest()


def _rlp_decode(raw: bytes, offset: int = 0) -> tuple[bytes | list[object], int]:
    if offset >= len(raw):
        raise RelayTransactionValidationError("rlp.truncated")
    b = raw[offset]
    if b <= 0x7F:
        return bytes((b,)), offset + 1
    if b <= 0xB7:
        n, start = b - 0x80, offset + 1
        end = start + n
        if end > len(raw):
            raise RelayTransactionValidationError("rlp.truncated")
        item = raw[start:end]
        if n == 1 and item[0] < 0x80:
            raise RelayTransactionValidationError("rlp.noncanonical")
        return item, end
    if b <= 0xBF:
        ll, start = b - 0xB7, offset + 1
        if ll == 0 or start + ll > len(raw) or raw[start] == 0:
            raise RelayTransactionValidationError("rlp.length")
        n = int.from_bytes(raw[start : start + ll], "big")
        start += ll
        if n < 56:
            raise RelayTransactionValidationError("rlp.noncanonical")
        end = start + n
        if end > len(raw):
            raise RelayTransactionValidationError("rlp.truncated")
        return raw[start:end], end
    if b <= 0xF7:
        n, start = b - 0xC0, offset + 1
    else:
        ll, start = b - 0xF7, offset + 1
        if ll == 0 or start + ll > len(raw) or raw[start] == 0:
            raise RelayTransactionValidationError("rlp.length")
        n = int.from_bytes(raw[start : start + ll], "big")
        start += ll
        if n < 56:
            raise RelayTransactionValidationError("rlp.noncanonical")
    end = start + n
    if end > len(raw):
        raise RelayTransactionValidationError("rlp.truncated")
    items: list[object] = []
    cursor = start
    while cursor < end:
        item, cursor = _rlp_decode(raw, cursor)
        if cursor > end:
            raise RelayTransactionValidationError("rlp.boundary")
        items.append(item)
    if cursor != end:
        raise RelayTransactionValidationError("rlp.boundary")
    return items, end


def _rlp_encode(value: bytes | list[object]) -> bytes:
    if isinstance(value, bytes):
        if len(value) == 1 and value[0] < 0x80:
            return value
        if len(value) < 56:
            return bytes((0x80 + len(value),)) + value
        size = len(value).to_bytes((len(value).bit_length() + 7) // 8, "big")
        return bytes((0xB7 + len(size),)) + size + value
    if isinstance(value, list):
        payload = b"".join(_rlp_encode(x) for x in value)  # type: ignore[arg-type]
        if len(payload) < 56:
            return bytes((0xC0 + len(payload),)) + payload
        size = len(payload).to_bytes((len(payload).bit_length() + 7) // 8, "big")
        return bytes((0xF7 + len(size),)) + size + payload
    raise RelayTransactionValidationError("rlp.type")


def _int(item: object, name: str) -> int:
    if type(item) is not bytes or (item and item[0] == 0):
        raise RelayTransactionValidationError(name)
    return int.from_bytes(item, "big")


def _bytes(item: object, name: str) -> bytes:
    if type(item) is not bytes:
        raise RelayTransactionValidationError(name)
    return item


def _decode_type2(raw: bytes) -> _Tx:
    if type(raw) is not bytes or not raw or raw[0] != 2:
        raise RelayTransactionValidationError("tx.type")
    payload = raw[1:]
    fields, end = _rlp_decode(payload)
    if end != len(payload) or type(fields) is not list or len(fields) != 12:
        raise RelayTransactionValidationError("tx.shape")
    if _rlp_encode(fields) != payload:
        raise RelayTransactionValidationError("tx.noncanonical")
    chain, nonce = _int(fields[0], "tx.chain"), _int(fields[1], "tx.nonce")
    priority, fee, gas = (
        _int(fields[2], "tx.priority"),
        _int(fields[3], "tx.fee"),
        _int(fields[4], "tx.gas"),
    )
    target, value, data = (
        _bytes(fields[5], "tx.target"),
        _int(fields[6], "tx.value"),
        _bytes(fields[7], "tx.data"),
    )
    if type(fields[8]) is not list:
        raise RelayTransactionValidationError("tx.access_list")
    parity, r, s = (
        _int(fields[9], "tx.parity"),
        _int(fields[10], "tx.r"),
        _int(fields[11], "tx.s"),
    )
    return _Tx(
        chain,
        nonce,
        priority,
        fee,
        gas,
        target,
        value,
        data,
        fields[8],
        parity,
        r,
        s,
        _keccak(b"\x02" + _rlp_encode(fields[:9])),
        _keccak(raw),
    )


def _sender(tx: _Tx) -> bytes:
    if (
        tx.parity not in (0, 1)
        or not 1 <= tx.r < _SECP256K1_N
        or not 1 <= tx.s <= _SECP256K1_N // 2
    ):
        raise RelayTransactionValidationError("tx.signature")
    sig = tx.r.to_bytes(32, "big") + tx.s.to_bytes(32, "big") + bytes((tx.parity,))
    try:
        pub = PublicKey.from_signature_and_message(sig, tx.signing_hash, hasher=None)
    except Exception as exc:
        raise RelayTransactionValidationError("tx.signature") from exc
    return _keccak(pub.format(compressed=False)[1:])[-20:]


def _require_empty_access_list(tx: _Tx, error_field: str) -> None:
    if tx.access_list != []:
        raise RelayTransactionValidationError(error_field)


def _replaces(attempt: p.SignedAttempt | p.StoredAttempt) -> UUID | None:
    value = attempt.replaces
    if value is not None and not isinstance(value, UUID):
        raise RelayTransactionValidationError("attempt.replaces_not_read")
    return value


def validate_signed_attempt(
    *,
    action_ref: UUID,
    action: p.NewAction,
    lane: p.LaneKey,
    attempt: p.SignedAttempt | p.StoredAttempt,
    binding: RelayManifestBinding,
    fee_authority: AttemptFeeAuthority,
    obligation: VerifiedActionObligation | None = None,
    previous: p.StoredAttempt | None = None,
    previous_fee_authority: AttemptFeeAuthority | None = None,
) -> ValidatedRelayTransaction:
    """Validate a new signature before persistence or persisted bytes before every send.

    For a new attempt, call before ``open_attempt``. For initial send and every replay,
    validate the exact persisted attempt before requesting fresh ``authorize_send``. The Relay
    then compares the authorized bytes with the validated persisted bytes and broadcasts only
    after that comparison succeeds. This function never mutates, releases, signs, sends, performs
    RPC, or holds a database transaction.
    """
    from .relay import validate_action

    try:
        if not isinstance(action_ref, UUID) or attempt.action_ref != action_ref:
            raise RelayTransactionValidationError("attempt.action_ref")
        role = p.SIGNER_ROLE_OF[action.kind]
        contract_name = _ACTION_CONTRACT[action.kind]
        if _ROLE_CONTRACT[role] != contract_name:
            raise RelayTransactionValidationError("action.role_contract")
        target = binding.contracts[contract_name]
        if (
            (
                action.deployment.chain_id,
                action.deployment.deployment_id,
                action.deployment.contract,
            )
            != (binding.chain_id, binding.deployment_id, target)
            or lane != binding.lanes[role]
            or lane.signer != binding.role_holders[role]
        ):
            raise RelayTransactionValidationError("manifest_binding")
        validate_action(action)
        if action.obligation_id.int == 0:
            raise RelayTransactionValidationError("action.obligation")
        if action.kind in {
            p.ActionKind.MINT_CLAIM,
            p.ActionKind.REGISTER_PROVIDER,
            p.ActionKind.UPDATE_PROVIDER,
            p.ActionKind.DEACTIVATE_PROVIDER,
            p.ActionKind.REACTIVATE_PROVIDER,
        }:
            if (
                not isinstance(obligation, VerifiedActionObligation)
                or obligation.kind is not action.kind
            ):
                raise RelayTransactionValidationError("action.obligation_proof")
            if (
                obligation.action_ref,
                obligation.obligation_id,
                obligation.action_id,
                obligation.kind,
                obligation.business_id,
                obligation.deployment,
                obligation.expected_digest,
            ) != (
                action_ref,
                action.obligation_id,
                action.action_id,
                action.kind,
                action.business_id,
                action.deployment,
                action.expected_digest,
            ):
                raise RelayTransactionValidationError("action.obligation_proof")
            if action.kind in _PROVIDER_VERSIONED_ACTIONS:
                expected_version = _expected_provider_version(action)
                if (
                    type(obligation.expected_version) is not int
                    or obligation.expected_version != expected_version
                ):
                    raise RelayTransactionValidationError("action.expected_version")
        if isinstance(attempt, p.StoredAttempt) and attempt.outcome != "UNRESOLVED":
            raise RelayTransactionValidationError("attempt.not_unresolved")
        replaces = _replaces(attempt)
        if (fee_authority.action_ref, fee_authority.nonce, fee_authority.replaces) != (
            action_ref,
            attempt.nonce,
            replaces,
        ):
            raise RelayTransactionValidationError("fee.identity")
        tx = _decode_type2(attempt.signed_tx)
        _require_empty_access_list(tx, "tx.access_list")
        sender = _sender(tx)
        if (
            tx.chain != binding.chain_id
            or lane.chain_id != binding.chain_id
            or tx.nonce != attempt.nonce
            or tx.target != target
            or tx.target != action.deployment.contract
            or tx.data != action.calldata
            or tx.value != 0
            or sender != lane.signer
            or tx.gas != fee_authority.gas_limit
            or tx.fee != fee_authority.max_fee_per_gas
            or tx.priority != fee_authority.max_priority_fee_per_gas
            or tx.priority > tx.fee
            or tx.tx_hash != attempt.tx_hash
        ):
            raise RelayTransactionValidationError("tx.fields")
        if replaces is None:
            if previous is not None or previous_fee_authority is not None:
                raise RelayTransactionValidationError("replacement.unexpected_previous")
        else:
            if previous is None or previous_fee_authority is None:
                raise RelayTransactionValidationError("replacement.missing")
            if (
                previous.attempt_id != replaces
                or previous.action_ref != action_ref
                or previous.outcome != "UNRESOLVED"
                or previous.nonce != attempt.nonce
                or (
                    previous_fee_authority.action_ref,
                    previous_fee_authority.nonce,
                    previous_fee_authority.replaces,
                )
                != (action_ref, previous.nonce, _replaces(previous))
            ):
                raise RelayTransactionValidationError("replacement.identity")
            old = _decode_type2(previous.signed_tx)
            _require_empty_access_list(old, "replacement.previous_access_list")
            old_sender = _sender(old)
            if (
                old.tx_hash != previous.tx_hash
                or old_sender != lane.signer
                or old.chain != binding.chain_id
                or old.nonce != tx.nonce
                or old.target != tx.target
                or old.data != tx.data
                or old.value != tx.value
                or old.gas != previous_fee_authority.gas_limit
                or old.fee != previous_fee_authority.max_fee_per_gas
                or old.priority != previous_fee_authority.max_priority_fee_per_gas
                or tx.fee <= old.fee
                or tx.priority <= old.priority
            ):
                raise RelayTransactionValidationError("replacement.fields")
        return ValidatedRelayTransaction(
            action_ref,
            attempt.attempt_id if isinstance(attempt, p.StoredAttempt) else None,
            tx.tx_hash,
            sender,
            tx.nonce,
            tx.target,
            tx.data,
            tx.gas,
            tx.fee,
            tx.priority,
        )
    except RelayTransactionValidationError:
        raise
    except Exception as exc:
        raise RelayTransactionValidationError("validation.failed") from exc
