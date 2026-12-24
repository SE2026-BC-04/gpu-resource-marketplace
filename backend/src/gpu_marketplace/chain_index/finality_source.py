"""The finalized block a reconciliation report may rely on (TV1 decision D1).

Read-only: it sends ``eth_chainId``, ``eth_getBlockByNumber`` and ``eth_getCode`` and nothing else. It opens no
database connection and writes nothing. The source is declared by configuration, never probed and never substituted:
there is no fall back to the latest block, to a finality depth or to the other source. Any missing or mismatching
input gives an observation with no block, which every consumer must treat as ``UNKNOWN``.

``RPC_FINALIZED`` uses the ``finalized`` block tag of the configured endpoint. ``SIMULATED_CHECKPOINT`` exists only
for the disposable Anvil profile, which has no consensus finality: the block comes from a checkpoint file that is
configured independently of the endpoint and is marked as simulated wherever it is reported.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from gpu_marketplace.common.a_rpc_chain_verifier import _thaw
from gpu_marketplace.common.a_rpc_manifest import (
    ManifestPurpose,
    ManifestValidationResult,
)
from gpu_marketplace.common.a_rpc_readonly import (
    JsonRpcReadClient,
    RpcFailure,
    RpcMethod,
    parse_quantity,
)
from gpu_marketplace.common.manifest_streams import manifest_streams

ANVIL_CHAIN_ID = 31337
_MAX_CHECKPOINT_BYTES = 4096
_WORD_HEX = re.compile(r"0x[0-9a-f]{64}")
_CHECKPOINT_KEYS = frozenset(
    {
        "schemaVersion",
        "simulatedFinality",
        "chainId",
        "manifestSha256",
        "deploymentId",
        "blockNumber",
        "blockHash",
    }
)


class FinalitySource(StrEnum):
    RPC_FINALIZED = "RPC_FINALIZED"
    SIMULATED_CHECKPOINT = "SIMULATED_CHECKPOINT"


@dataclass(frozen=True, slots=True)
class FinalityObservation:
    """One finalized block, or the reason there is none."""

    source: FinalitySource
    number: int | None = None
    block_hash: bytes | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.source, FinalitySource):
            raise TypeError("a declared finality source is required")
        if self.reason is None:
            if type(self.number) is not int or not 0 <= self.number < 1 << 53:
                raise ValueError("number must be a uint53")
            if type(self.block_hash) is not bytes or len(self.block_hash) != 32:
                raise ValueError("block_hash must be 32 bytes")
        elif self.number is not None or self.block_hash is not None or not self.reason:
            raise ValueError(
                "an observation without a finalized block names only its reason"
            )

    @property
    def simulated(self) -> bool:
        return self.source is FinalitySource.SIMULATED_CHECKPOINT


def _checkpoint_block(
    path: Path | None, *, chain_id: int, manifest_sha256: str, deployment_id: bytes
) -> tuple[int, str] | str:
    """Return ``(number, hash)`` from the checkpoint file, or a reason."""
    if path is None or not Path(path).is_absolute():
        return "CHECKPOINT_NOT_CONFIGURED"
    try:
        with Path(path).open("rb") as handle:
            raw = handle.read(_MAX_CHECKPOINT_BYTES + 1)
        if len(raw) > _MAX_CHECKPOINT_BYTES:
            return "CHECKPOINT_MALFORMED"

        def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
            keys = [key for key, _ in pairs]
            if len(set(keys)) != len(keys):
                raise ValueError("duplicate key")
            return dict(pairs)

        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    except OSError:
        return "CHECKPOINT_UNREADABLE"
    except (UnicodeDecodeError, ValueError, RecursionError):
        return "CHECKPOINT_MALFORMED"
    if not isinstance(document, dict) or set(document) != _CHECKPOINT_KEYS:
        return "CHECKPOINT_MALFORMED"
    number, block_hash = document["blockNumber"], document["blockHash"]
    if (
        type(document["schemaVersion"]) is not int
        or document["schemaVersion"] != 1
        or document["simulatedFinality"] is not True
        or type(number) is not int
        or not 0 <= number < 1 << 53
        or type(block_hash) is not str
        or _WORD_HEX.fullmatch(block_hash) is None
    ):
        return "CHECKPOINT_MALFORMED"
    if (
        type(document["chainId"]) is not int
        or document["chainId"] != chain_id
        or document["manifestSha256"] != manifest_sha256
        or document["deploymentId"] != "0x" + deployment_id.hex()
    ):
        return "CHECKPOINT_OTHER_DEPLOYMENT"
    return number, block_hash


async def observe_finalized_block(
    rpc: JsonRpcReadClient,
    validation: ManifestValidationResult | None,
    *,
    manifest_sha256: str,
    source: FinalitySource,
    checkpoint_file: Path | None = None,
) -> FinalityObservation:
    """Return the finalized block of the pinned deployment, proven canonical on the endpoint, or a reason."""
    if not isinstance(source, FinalitySource):
        raise TypeError("a declared finality source is required")

    def unknown(reason: str) -> FinalityObservation:
        return FinalityObservation(source, reason=reason)

    streams = manifest_streams(validation, manifest_sha256=manifest_sha256)
    if streams is None:
        return unknown("MANIFEST_UNPROVEN")
    stream = streams.job_escrow
    if source is FinalitySource.SIMULATED_CHECKPOINT:
        if (
            stream.chain_id != ANVIL_CHAIN_ID
            or validation.purpose is not ManifestPurpose.ANVIL_VERIFICATION
        ):
            return unknown("SIMULATED_FINALITY_NOT_ALLOWED")
    elif stream.chain_id == ANVIL_CHAIN_ID:
        return unknown("NO_CONSENSUS_FINALITY_ON_ANVIL")

    try:
        contract: Mapping[str, object] = _thaw(validation.manifest)["contracts"][
            "JobEscrow"
        ]
        deploy_block = int(contract["provenance"]["deployBlock"])
        if await rpc.get_chain_id() != stream.chain_id:
            return unknown("CHAIN_ID_MISMATCH")
        if source is FinalitySource.SIMULATED_CHECKPOINT:
            configured = _checkpoint_block(
                checkpoint_file,
                chain_id=stream.chain_id,
                manifest_sha256=manifest_sha256,
                deployment_id=stream.deployment_id,
            )
            if isinstance(configured, str):
                return unknown(configured)
            number, expected_hash = configured
        else:
            tagged = await rpc.request(RpcMethod.BLOCK_BY_NUMBER, ["finalized", False])
            if not isinstance(tagged, Mapping) or type(tagged.get("hash")) is not str:
                return unknown("FINALIZED_BLOCK_MISSING")
            number, expected_hash = (
                parse_quantity(tagged.get("number")),
                tagged["hash"].lower(),
            )
        if number < deploy_block:
            return unknown("BEFORE_DEPLOYMENT")
        block = await rpc.get_block_by_number(number)
        if block.block_hash != expected_hash:
            return unknown("FINALIZED_BLOCK_NOT_CANONICAL")
        if not await rpc.get_code("0x" + stream.contract.hex(), block):
            return unknown("CONTRACT_NOT_PRESENT")
        return FinalityObservation(
            source, number=number, block_hash=bytes.fromhex(block.block_hash[2:])
        )
    except RpcFailure:
        return unknown("RPC_UNAVAILABLE")
    except (KeyError, TypeError, ValueError):
        return unknown("MALFORMED_EVIDENCE")
