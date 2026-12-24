"""Read-only reconciliation report for a quarantined JobEscrow stream (R-A2 gates 2 and 4, R-B).

Pure functions over values the caller has already read. This module opens no database or RPC connection, writes
nothing and signs nothing. It does not collect the affected inventory, decide finality, lift quarantine or authorize
any action: a report never makes a dependent admission, BIND, settlement or readback allowable. ``MATCH`` only says
that one stored escrow equals the chain at one block. Anything not proven is ``UNKNOWN``.

The finalized block comes from ``finality_source``; no height is chosen here and a simulated one is marked as such.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

import rfc8785

from gpu_marketplace.chain_index.finality_source import FinalityObservation
from gpu_marketplace.common.a_rpc_manifest import ManifestValidationResult
from gpu_marketplace.common.manifest_streams import manifest_streams

if TYPE_CHECKING:  # the report stays pure: it takes the values, not the database reader
    from gpu_marketplace.repositories.recovery_inventory import RecoveryInventory

REPORT_VERSION = 2
# Contract enum order of ``JobEscrow.EscrowState``; ``chain_escrows.state`` stores the same numbers.
_STATE_NAMES = ("NONE", "FUNDED", "BOUND", "PAID", "REFUNDED")
_WORD = 32


class Verdict(StrEnum):
    MATCH = "MATCH"
    MISMATCH = "MISMATCH"
    UNKNOWN = "UNKNOWN"


class ProofStatus(StrEnum):
    CANONICAL = "CANONICAL"
    DIVERGED = "DIVERGED"
    UNKNOWN = "UNKNOWN"


def _require_bytes(value: object, size: int, name: str) -> None:
    if type(value) is not bytes or len(value) != size:
        raise ValueError(f"{name} must be {size} bytes")


def _require_uint(value: object, bits: int, name: str) -> None:
    if type(value) is not int or not 0 <= value < 1 << bits:
        raise ValueError(f"{name} must be a uint{bits}")


@dataclass(frozen=True, slots=True)
class BlockRef:
    number: int
    block_hash: bytes

    def __post_init__(self) -> None:
        _require_uint(self.number, 53, "number")
        _require_bytes(self.block_hash, _WORD, "block_hash")


@dataclass(frozen=True, slots=True)
class EscrowValue:
    """The fields both the projection and ``getEscrow`` hold."""

    state: int
    payer: bytes
    payee: bytes
    amount: int
    expires_at: int

    def __post_init__(self) -> None:
        _require_uint(self.state, 8, "state")
        if self.state >= len(_STATE_NAMES):
            raise ValueError("state is not an EscrowState")
        _require_bytes(self.payer, 20, "payer")
        _require_bytes(self.payee, 20, "payee")
        _require_uint(self.amount, 256, "amount")
        _require_uint(self.expires_at, 64, "expires_at")


@dataclass(frozen=True, slots=True)
class ChainReading:
    """One ``getEscrow`` result and the block hash it was read at. ``value`` is ``None`` when the read failed."""

    block_hash: bytes
    value: EscrowValue | None


def decode_get_escrow(data: object) -> EscrowValue | None:
    """Decode ``getEscrow(bytes32)`` return data; any unexpected shape is ``None``."""
    # state, payer, payee, amount, expiresAt, providerRef, providerVersion
    if type(data) is not bytes or len(data) != 7 * _WORD:
        return None
    words = [data[i : i + _WORD] for i in range(0, len(data), _WORD)]
    if any(words[1][:12]) or any(words[2][:12]) or int.from_bytes(words[6]) >= 1 << 64:
        return None
    try:
        return EscrowValue(
            state=int.from_bytes(words[0]),
            payer=words[1][12:],
            payee=words[2][12:],
            amount=int.from_bytes(words[3]),
            expires_at=int.from_bytes(words[4]),
        )
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    canonical_bytes: bytes
    sha256: str


def _canonical_proof(
    stored: Sequence[BlockRef],
    canonical: Mapping[int, bytes | None],
    finalized_height: int | None,
) -> tuple[ProofStatus, int | None]:
    """Compare stored hashes with canonical ones. The first divergent block is named only if all below it are proven."""
    if finalized_height is None or not stored:
        return ProofStatus.UNKNOWN, None
    for block in sorted(stored, key=lambda item: item.number):
        value = canonical.get(block.number)
        if block.number > finalized_height or type(value) is not bytes or len(value) != _WORD:
            return ProofStatus.UNKNOWN, None
        if value != block.block_hash:
            return ProofStatus.DIVERGED, block.number
    return ProofStatus.CANONICAL, None


def _fields(value: EscrowValue) -> dict[str, object]:
    return {
        "state": _STATE_NAMES[value.state],
        "payer": "0x" + value.payer.hex(),
        "payee": "0x" + value.payee.hex(),
        "amount": str(value.amount),
        "expiresAt": str(value.expires_at),
    }


def _classify(stored: EscrowValue, reading: ChainReading | None, at: BlockRef | None) -> dict[str, object]:
    row: dict[str, object] = {"database": _fields(stored), "chain": None, "differs": []}
    if at is None or reading is None or reading.value is None or reading.block_hash != at.block_hash:
        return row | {"verdict": Verdict.UNKNOWN.value}
    database, chain = _fields(stored), _fields(reading.value)
    differs = sorted(name for name in database if database[name] != chain[name])
    verdict = Verdict.MISMATCH if differs else Verdict.MATCH
    return row | {"chain": chain, "differs": differs, "verdict": verdict.value}


_INVENTORY_LIMITS = (
    "Projection up to the checkpoint block only: not a complete on-chain inventory and not a conservation proof.",
    "No escrow intent, job, settlement obligation, dispute, wallet or provider registration is included.",
    "Actions and attempts are not frozen by the stream fence: they are as observed at the read.",
    (
        "Chain values are read at the finalized block, the projection ends at the checkpoint block: when the two "
        "differ, a MISMATCH can be ordinary later progress. It is not evidence of a reorg and authorizes nothing."
    ),
    (
        "The block proof stops at the first divergent or unreadable block. RPC work grows with the stored blocks and "
        "escrows, sequential and without a total deadline: disposable profile only."
    ),
)


def _plain(value: object) -> object:
    """JSON form of a stored value. Integers beyond the exact JSON range become decimal strings."""
    if value is None or isinstance(value, bool | str):
        return value
    if isinstance(value, int):
        return value if -(1 << 53) < value < 1 << 53 else str(value)
    if isinstance(value, bytes):
        return "0x" + value.hex()
    return str(value)  # UUID and exact NUMERIC


def _inventory_section(inventory: RecoveryInventory) -> dict[str, object]:
    def table(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
        return [{column: _plain(value) for column, value in row.items()} for row in rows]

    return {
        "inventoryScope": "PROJECTION_UP_TO_CHECKPOINT",
        "limits": list(_INVENTORY_LIMITS),
        "checkpoint": table((inventory.checkpoint,))[0],
        "projectionBlocks": table(inventory.blocks),
        "projectionEscrows": table(inventory.escrows),
        "events": table(inventory.events),
        "actions": table(inventory.actions),
    }


def build_recovery_report(
    validation: ManifestValidationResult | None,
    *,
    manifest_sha256: str,
    quarantine_reason: str,
    generation: int,
    verified_block: BlockRef | None,
    finality: FinalityObservation,
    stored_blocks: Sequence[BlockRef],
    canonical_hashes: Mapping[int, bytes | None],
    stored_escrows: Mapping[bytes, EscrowValue],
    chain_readings: Mapping[bytes, ChainReading],
    inventory: RecoveryInventory | None = None,
) -> RecoveryReport | None:
    """Return canonical report bytes, or ``None`` when the manifest identity is not proven.

    ``stored_escrows`` is whatever the caller supplies: the report says so and does not claim a complete inventory.
    Every escrow is ``UNKNOWN`` unless ``verified_block`` is final, canonical and is the block it was read at.
    """
    streams = manifest_streams(validation, manifest_sha256=manifest_sha256)
    if streams is None:
        return None
    if type(quarantine_reason) is not str or not quarantine_reason:
        raise ValueError("only a quarantined stream is reconciled")
    _require_uint(generation, 53, "generation")
    if type(finality) is not FinalityObservation:
        raise ValueError("a finality observation is required")
    if len({block.number for block in stored_blocks}) != len(stored_blocks):
        raise ValueError("stored blocks repeat a number")
    for escrow_id in stored_escrows:
        _require_bytes(escrow_id, _WORD, "escrow_id")
    if set(chain_readings) - set(stored_escrows):
        raise ValueError("a chain reading has no stored escrow")

    finalized_height, finality_reason = finality.number, finality.reason
    # The caller's own read at that height must not contradict the observation.
    seen = canonical_hashes.get(finalized_height) if finalized_height is not None else None
    if seen is not None and seen != finality.block_hash:
        finalized_height, finality_reason = None, "FINALIZED_BLOCK_NOT_CANONICAL"
    proof, first_divergent = _canonical_proof(stored_blocks, canonical_hashes, finalized_height)
    at = verified_block
    if (
        at is None
        or finalized_height is None
        or at.number > finalized_height
        or canonical_hashes.get(at.number) != at.block_hash
    ):
        at = None
    escrows = [
        {"escrowId": "0x" + escrow_id.hex()} | _classify(stored_escrows[escrow_id], chain_readings.get(escrow_id), at)
        for escrow_id in sorted(stored_escrows)
    ]
    stream = streams.job_escrow
    document = {
        "reportVersion": REPORT_VERSION,
        "manifestSha256": manifest_sha256,
        "stream": {
            "chainId": stream.chain_id,
            "contract": "0x" + stream.contract.hex(),
            "deploymentId": "0x" + stream.deployment_id.hex(),
        },
        "quarantine": {"reason": quarantine_reason, "generation": generation},
        "finality": {"source": finality.source.value, "simulated": finality.simulated, "reason": finality_reason},
        "finalizedHeight": finalized_height,
        "verifiedBlock": None
        if verified_block is None
        else {"number": verified_block.number, "hash": "0x" + verified_block.block_hash.hex()},
        "verifiedBlockAccepted": at is not None,
        "canonicalProof": {
            "status": proof.value,
            "firstDivergentBlock": first_divergent,
            "storedBlocks": [
                {"number": block.number, "hash": "0x" + block.block_hash.hex()}
                for block in sorted(stored_blocks, key=lambda item: item.number)
            ],
        },
        "inventoryScope": "CALLER_SUPPLIED_ESCROWS",
        "summary": {verdict.value: sum(row["verdict"] == verdict.value for row in escrows) for verdict in Verdict},
        "escrows": escrows,
    }
    if inventory is not None:
        if inventory.stream != stream:
            raise ValueError("the inventory belongs to another stream")
        document |= _inventory_section(inventory)
    encoded = rfc8785.dumps(document)
    return RecoveryReport(encoded, hashlib.sha256(encoded).hexdigest())
