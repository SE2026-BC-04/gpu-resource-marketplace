from __future__ import annotations

from dataclasses import dataclass
import inspect
from types import MappingProxyType
import re
from typing import Any, Awaitable, Mapping, Protocol, Sequence

from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.chain_index.domain_events import (
    DomainContract,
    DomainEventFault,
    FinalizedBoundary,
    decode_finalized_domain_batch,
    domain_event_topics_from_cabi,
)
from gpu_marketplace.chain_index.ports import (
    ApplyResult,
    Bound,
    ChainIndexStore,
    Checkpoint,
    EscrowChange,
    FinalizedBlock,
    FinalizedEvent,
    InitializationReadback,
    Funded,
    Paid,
    QuarantineResult,
    Refunded,
    StartResult,
    batch_applied,
    check_batch_shape,
    check_initialization_shape,
    initialization_absent,
    initialization_applied,
    initialization_escrow_ids,
)


class ReadRpc(Protocol):
    async def get_chain_id(self) -> int: ...
    async def request(self, method: object, params: Sequence[object]) -> object: ...
    async def get_logs(self, filter_: Mapping[str, object]) -> list[Mapping[str, object]]: ...


@dataclass(frozen=True)
class IndexerConfig:
    stream: DeploymentKey
    deploy_block: int
    finality_depth: int
    max_block_span: int
    max_logs_per_range: int
    max_batches_per_cycle: int
    event_topics: Mapping[bytes, str]
    block_by_number_method: object
    domain_contract: DomainContract | None = None

    def __post_init__(self) -> None:
        for name in (
            "deploy_block",
            "finality_depth",
            "max_block_span",
            "max_logs_per_range",
            "max_batches_per_cycle",
        ):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative explicit integer")
        if self.max_block_span < 1 or self.max_logs_per_range < 1:
            raise ValueError("RPC bounds must be positive")
        if self.max_batches_per_cycle < 1:
            raise ValueError("max_batches_per_cycle must be positive")
        if self.block_by_number_method is None:
            raise ValueError("the canonical A-RPC BLOCK_BY_NUMBER method is required")
        if not self.event_topics or any(type(k) is not bytes or len(k) != 32 for k in self.event_topics):
            raise ValueError("event_topics must contain exact bytes32 topics")
        object.__setattr__(self, "event_topics", MappingProxyType(dict(self.event_topics)))
        if any(v not in {"Funded", "Bound", "Paid", "Refunded", "Reclaimed", "Other"} for v in self.event_topics.values()):
            raise ValueError("unsupported escrow event kind")
        if self.domain_contract is not None:
            if not isinstance(self.domain_contract, DomainContract):
                raise ValueError("domain_contract must be an explicit DomainContract")
            expected = domain_event_topics_for_cabi(self.domain_contract)
            if dict(self.event_topics) != dict(expected):
                raise ValueError("domain event topics must exactly match the pinned C-ABI inventory")


@dataclass(frozen=True)
class CycleResult:
    checkpoint: int | None
    applied_batches: int
    pending_from: int | None
    finalized_backlog_from: int | None = None


@dataclass(frozen=True)
class _Log:
    block_number: int
    event: FinalizedEvent
    change: EscrowChange | None
    raw: Mapping[str, object]


class ProviderProjectionRecovery(Protocol):
    """Canonical recovery port for pending GPURegistry projections.

    Implementations must submit observe and reconcile_pending as separate bounded
    INDEXER-owned database operations; no transaction or admission may span RPC.
    """

    def observe(
        self, stream: DeploymentKey, *, block_number: int, block_hash: bytes, generation: int
    ) -> None | Awaitable[None]: ...
    def reconcile_pending(self, stream: DeploymentKey) -> int | Awaitable[int]: ...


def domain_event_topics_for_cabi(
    contract: DomainContract, artifacts: object | None = None
) -> Mapping[bytes, str]:
    """Return the exact pinned event selectors for one non-escrow contract."""
    if not isinstance(contract, DomainContract):
        raise ValueError("domain contract must be explicit")
    topics = domain_event_topics_from_cabi(artifacts).get(contract)
    if topics is None or not topics:
        raise ValueError("pinned domain event inventory is missing")
    return MappingProxyType({topic: "Other" for topic in topics})


def event_topics_from_cabi(artifacts: object | None = None) -> Mapping[bytes, str]:
    """Build the complete JobEscrow event filter from hash-verified bundled C-ABI data."""
    if artifacts is None:
        from gpu_marketplace.common.a_rpc_manifest import load_cabi_artifacts
        artifacts = load_cabi_artifacts()
    signatures = getattr(artifacts, "signatures", None)
    if not isinstance(signatures, Mapping):
        raise ValueError("invalid pinned C-ABI signatures")
    contracts = signatures.get("contracts")
    job_escrow = contracts.get("JobEscrow") if isinstance(contracts, Mapping) else None
    events = job_escrow.get("events") if isinstance(job_escrow, Mapping) else None
    if (
        not isinstance(events, Sequence)
        or isinstance(events, (str, bytes, bytearray))
        or not events
    ):
        raise ValueError("pinned JobEscrow event inventory is missing")
    projection = {
        "EscrowFunded": "Funded",
        "EscrowBound": "Bound",
        "EscrowPaid": "Paid",
        "EscrowRefunded": "Refunded",
        "EscrowReclaimed": "Reclaimed",
    }
    result: dict[bytes, str] = {}
    for event in events:
        if not isinstance(event, Mapping):
            raise ValueError("invalid pinned JobEscrow event entry")
        signature = event.get("signature")
        topic = event.get("topic0")
        if type(signature) is not str or type(topic) is not str:
            raise ValueError("invalid pinned JobEscrow event identity")
        topic_bytes = _hex(topic, 32)
        kind = projection.get(signature.split("(", 1)[0], "Other")
        if topic_bytes in result and result[topic_bytes] != kind:
            raise ValueError("duplicate event topic in pinned C-ABI")
        result[topic_bytes] = kind
    return MappingProxyType(result)


class ChainIndexFault(RuntimeError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class _RemovedFinalizedLog(ChainIndexFault):
    """An RPC provider reported a removed log for a range requested as finalized."""


class _MalformedFinalizedLog(ChainIndexFault):
    """A domain-stream log failed structural decoding before ABI validation."""


class BoundedEscrowIndexer:
    """Bounded coordinator for one deployment. Persistence remains behind B04B."""

    def __init__(
        self,
        rpc: ReadRpc,
        store: ChainIndexStore,
        config: IndexerConfig,
        *,
        provider_projection: ProviderProjectionRecovery | None = None,
    ):
        if config.domain_contract is DomainContract.GPU_REGISTRY and provider_projection is None:
            raise ValueError("GPURegistry indexing requires the provider recovery port")
        if provider_projection is not None and config.domain_contract is not DomainContract.GPU_REGISTRY:
            raise ValueError("provider recovery is only valid for the GPURegistry stream")
        if provider_projection is not None and any(
            not callable(getattr(provider_projection, name, None))
            for name in ("observe", "reconcile_pending")
        ):
            raise ValueError("provider recovery requires observe and reconcile_pending")
        self._rpc = rpc
        self._store = store
        self._cfg = config
        self._provider_projection = provider_projection
        self._pending: tuple[object, ...] = ()

    @property
    def pending_observations(self) -> tuple[object, ...]:
        return self._pending

    async def run_once(self) -> CycleResult:
        if await self._rpc.get_chain_id() != self._cfg.stream.chain_id:
            raise ChainIndexFault("CHAIN_ID_MISMATCH")
        head = await self._block(None)
        finalized_height = head.number - self._cfg.finality_depth
        unfinalized_from = finalized_height + 1 if finalized_height < head.number else None
        self._pending = (
            ((unfinalized_from, head.number),) if unfinalized_from is not None else ()
        )
        checkpoint = await self._store_call("read_checkpoint", self._cfg.stream)
        if checkpoint is None:
            if finalized_height < self._cfg.deploy_block:
                self._pending = ()
                return CycleResult(None, 0, None)
            deploy = await self._block(self._cfg.deploy_block)
            try:
                deployment_logs = await self._bounded_logs(deploy.number, deploy.number)
            except _RemovedFinalizedLog:
                return await self._quarantine(None, "REMOVED_FINALIZED_LOG")
            except _MalformedFinalizedLog:
                return await self._quarantine(None, "MALFORMED_DEPLOYMENT_INITIALIZATION")
            if (await self._block(deploy.number)).block_hash != deploy.block_hash:
                return await self._quarantine(None, "FINALIZED_REORG")
            try:
                deployment_logs = self._decode_domain_logs(deployment_logs, (deploy,), 0)
            except ChainIndexFault as fault:
                reason = "FINALIZED_REORG" if fault.reason == "FINALIZED_REORG" else "MALFORMED_DEPLOYMENT_INITIALIZATION"
                return await self._quarantine(None, reason)
            deployment_events = tuple(item.event for item in deployment_logs)
            deployment_changes = tuple(item.change for item in deployment_logs if item.change is not None)
            deployment_escrow_ids = initialization_escrow_ids(deployment_changes)
            try:
                check_initialization_shape(deploy, deployment_events, deployment_changes)
            except ValueError:
                return await self._quarantine(None, "MALFORMED_DEPLOYMENT_INITIALIZATION")
            initialization_readback: InitializationReadback | None = None
            try:
                started = await self._store_call(
                    "start_stream",
                    self._cfg.stream, deploy, deployment_events, deployment_changes
                )
            except CommitOutcomeUnknown:
                initialization_readback = await self._store_call(
                    "read_initialization",
                    self._cfg.stream, deploy.number, deployment_escrow_ids
                )
                if initialization_applied(
                    initialization_readback, self._cfg.stream, deploy, deployment_events, deployment_changes
                ):
                    started = StartResult.ALREADY_RECORDED
                elif (initialization_readback.checkpoint is not None
                      and initialization_readback.checkpoint.quarantine_reason is not None):
                    raise ChainIndexFault("STREAM_QUARANTINED") from None
                elif initialization_absent(initialization_readback):
                    raise ChainIndexFault("START_OUTCOME_UNRESOLVED") from None
                else:
                    return await self._quarantine(None, "START_OUTCOME_CONFLICT")
            if started is StartResult.CONFLICT:
                return await self._quarantine(None, "DEPLOYMENT_BLOCK_CONFLICT")
            initialized = initialization_readback or await self._store_call(
                "read_initialization", self._cfg.stream, deploy.number, deployment_escrow_ids
            )
            if not initialization_applied(
                initialized, self._cfg.stream, deploy, deployment_events, deployment_changes
            ):
                if initialized.checkpoint is not None and initialized.checkpoint.quarantine_reason is not None:
                    raise ChainIndexFault("STREAM_QUARANTINED")
                return await self._quarantine(None, "DEPLOYMENT_BLOCK_CONFLICT")
            checkpoint = initialized.checkpoint
            if checkpoint is None:
                raise ChainIndexFault("START_READBACK_MISSING")
        if checkpoint.quarantine_reason is not None:
            raise ChainIndexFault("STREAM_QUARANTINED")
        canonical = await self._block(checkpoint.block_number)
        if canonical.block_hash != checkpoint.block_hash:
            return await self._quarantine(checkpoint.generation, "FINALIZED_REORG")
        if finalized_height <= checkpoint.block_number:
            await self._recover_provider_projection(checkpoint, finalized_height)
            return CycleResult(checkpoint.block_number, 0, unfinalized_from)
        first = checkpoint.block_number + 1
        applied = 0
        while first <= finalized_height and applied < self._cfg.max_batches_per_cycle:
            last = min(finalized_height, first + self._cfg.max_block_span - 1)
            try:
                logs = await self._bounded_logs(first, last)
            except _RemovedFinalizedLog:
                return await self._quarantine(
                    checkpoint.generation, "REMOVED_FINALIZED_LOG"
                )
            except _MalformedFinalizedLog:
                return await self._quarantine(
                    checkpoint.generation, "MALFORMED_FINALIZED_BATCH"
                )
            blocks = tuple([await self._block(n) for n in range(first, last + 1)])
            # Recheck the chain boundary after the RPC batch, before any database transaction.
            if (await self._block(blocks[-1].number)).block_hash != blocks[-1].block_hash:
                return await self._quarantine(checkpoint.generation, "FINALIZED_REORG")
            try:
                logs = self._decode_domain_logs(logs, blocks, checkpoint.generation)
            except ChainIndexFault as fault:
                reason = "FINALIZED_REORG" if fault.reason == "FINALIZED_REORG" else "MALFORMED_FINALIZED_BATCH"
                return await self._quarantine(checkpoint.generation, reason)
            events = tuple(item.event for item in logs)
            try:
                check_batch_shape(checkpoint.block_number, blocks, events)
            except ValueError:
                return await self._quarantine(checkpoint.generation, "MALFORMED_FINALIZED_BATCH")
            changes = tuple(item.change for item in logs if item.change is not None)
            expected_generation = checkpoint.generation
            try:
                result = await self._store_call(
                    "apply_finalized",
                    self._cfg.stream, expected_generation, checkpoint.block_number, blocks, events, changes
                )
            except CommitOutcomeUnknown:
                readback = await self._store_call(
                    "read_batch", self._cfg.stream, first, last
                )
                if readback.checkpoint is not None and readback.checkpoint.generation != expected_generation:
                    raise ChainIndexFault("STALE_GENERATION") from None
                if batch_applied(readback, blocks, events):
                    result = ApplyResult.APPLIED
                elif (readback.checkpoint is not None
                      and readback.checkpoint.block_number == checkpoint.block_number
                      and readback.checkpoint.block_hash == checkpoint.block_hash
                      and readback.checkpoint.generation == expected_generation
                      and readback.checkpoint.quarantine_reason is None
                      and not readback.blocks and not readback.events):
                    # Locking readback proved rollback. Re-submit the same immutable batch once.
                    result = await self._store_call(
                        "apply_finalized",
                        self._cfg.stream, expected_generation, checkpoint.block_number, blocks, events, changes
                    )
                else:
                    conflict_generation = readback.checkpoint.generation if readback.checkpoint is not None else checkpoint.generation
                    return await self._quarantine(conflict_generation, "UNKNOWN_COMMIT_CONFLICT")
            if result is ApplyResult.APPLIED:
                checkpoint = await self._store_call("read_checkpoint", self._cfg.stream)
                if checkpoint is None:
                    raise ChainIndexFault("CHECKPOINT_READBACK_MISSING")
                if checkpoint.quarantine_reason is not None:
                    raise ChainIndexFault("STREAM_QUARANTINED")
                if checkpoint.generation != expected_generation:
                    raise ChainIndexFault("STALE_GENERATION")
                if checkpoint.block_number < last:
                    raise ChainIndexFault("CHECKPOINT_DID_NOT_ADVANCE")
                if (
                    checkpoint.block_number == last
                    and checkpoint.block_hash != blocks[-1].block_hash
                ):
                    raise ChainIndexFault("CHECKPOINT_READBACK_CONFLICT")
                if checkpoint.block_number > last:
                    current_head = await self._block(checkpoint.block_number)
                    if current_head.block_hash != checkpoint.block_hash:
                        return await self._quarantine(
                            checkpoint.generation, "FINALIZED_REORG"
                        )
                applied += 1
                first = checkpoint.block_number + 1
                continue
            if result is ApplyResult.STALE_CHECKPOINT:
                raise ChainIndexFault("STALE_GENERATION")
            if result is ApplyResult.QUARANTINED:
                raise ChainIndexFault("STREAM_QUARANTINED")
            if result in {ApplyResult.GAP, ApplyResult.CONFLICT}:
                return await self._quarantine(checkpoint.generation, result.value)
        backlog_from = first if first <= finalized_height else None
        # A checkpoint inside the finalized range is not current provider evidence.
        # Keep bounded progress, but refresh/reconcile provider projections only once
        # this cycle has consumed the complete finalized prefix.
        if backlog_from is None:
            await self._recover_provider_projection(checkpoint, finalized_height)
        return CycleResult(
            checkpoint.block_number, applied, unfinalized_from, backlog_from
        )

    def _decode_domain_logs(
        self,
        logs: tuple[_Log, ...],
        blocks: tuple[FinalizedBlock, ...],
        generation: int,
    ) -> tuple[_Log, ...]:
        contract = self._cfg.domain_contract
        if contract is None or not logs:
            return logs
        boundary = FinalizedBoundary(
            self._cfg.stream,
            contract,
            self._cfg.stream.chain_id,
            generation,
            {block.number: block.block_hash for block in blocks},
        )
        try:
            raw_logs: list[Mapping[str, object]] = []
            for item in logs:
                raw = dict(item.raw)
                raw["topics"] = list(item.raw["topics"])
                raw_logs.append(MappingProxyType(raw))
            observations = decode_finalized_domain_batch(tuple(raw_logs), boundary)
        except DomainEventFault as exc:
            raise ChainIndexFault(exc.reason) from None
        by_key = {item.identity.event_key: item for item in observations}
        decoded: list[_Log] = []
        for item in logs:
            key = (self._cfg.stream.chain_id, item.event.tx_hash, item.event.log_index)
            observation = by_key.get(key)
            if observation is None:
                raise ChainIndexFault("DOMAIN_EVENT_IDENTITY_MISSING")
            decoded.append(_Log(item.block_number, observation.identity.event, item.change, item.raw))
        return tuple(decoded)

    async def _recover_provider_projection(self, checkpoint: Checkpoint, finalized_height: int) -> None:
        provider = self._provider_projection
        if provider is None:
            return
        # A lagging RPC or a concurrently advanced checkpoint cannot prove freshness.
        if checkpoint.block_number > finalized_height:
            raise ChainIndexFault("CHECKPOINT_BEYOND_FINALIZED_HEIGHT")
        # This runs only after the checkpoint hash/generation was verified. The two
        # calls are separate persistence operations, and neither overlaps RPC work.
        await self._provider_call(
            "observe",
            self._cfg.stream,
            block_number=checkpoint.block_number,
            block_hash=checkpoint.block_hash,
            generation=checkpoint.generation,
        )
        reconciled = await self._provider_call("reconcile_pending", self._cfg.stream)
        if type(reconciled) is not int or reconciled < 0:
            raise ChainIndexFault("PROVIDER_RECONCILIATION_INVALID_RESULT")

    async def _provider_call(self, method: str, *args: object, **kwargs: object) -> Any:
        result = getattr(self._provider_projection, method)(*args, **kwargs)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _store_call(self, method: str, *args: object) -> Any:
        """Run one persistence operation and await it when the supplied store is async.

        The native ChainIndexStore contract remains synchronous. Manager-owned runtime
        adapters expose awaitable methods so each DB operation can have its own bounded
        admission and report-bound cleanup lifetime; awaiting them here keeps that scope
        separate from the surrounding RPC work. Synchronous stores remain supported for
        direct adapter use and tests.
        """
        result = getattr(self._store, method)(*args)
        if inspect.isawaitable(result):
            return await result
        return result

    async def _quarantine(self, generation: int | None, reason: str) -> CycleResult:
        self._pending = ()
        current = await self._store_call("read_checkpoint", self._cfg.stream)
        if current is None:
            # Before initialization there is no durable checkpoint row to quarantine.
            # Preserve the observed chain fault instead of translating the provider's
            # expected stale-row result into STALE_GENERATION.
            raise ChainIndexFault(reason)
        if generation is None:
            generation = current.generation
        try:
            result = await self._store_call(
                "quarantine", self._cfg.stream, generation, reason
            )
        except CommitOutcomeUnknown:
            observed = await self._store_call("read_checkpoint", self._cfg.stream)
            if observed is None or observed.quarantine_reason != reason or observed.generation <= generation:
                raise ChainIndexFault("QUARANTINE_OUTCOME_UNRESOLVED") from None
            result = QuarantineResult.QUARANTINED
        if result is QuarantineResult.STALE_CHECKPOINT:
            raise ChainIndexFault("STALE_GENERATION")
        raise ChainIndexFault(reason)

    async def _block(self, number: int | None) -> FinalizedBlock:
        requested = "latest" if number is None else hex(number)
        raw = await self._rpc.request(self._cfg.block_by_number_method, [requested, False])
        if not isinstance(raw, Mapping):
            raise ChainIndexFault("MALFORMED_BLOCK")
        actual_number = _quantity(raw.get("number"))
        block_hash = _hex(raw.get("hash"), 32)
        parent_hash = _hex(raw.get("parentHash"), 32)
        timestamp = _quantity(raw.get("timestamp"))
        if number is not None and actual_number != number:
            raise ChainIndexFault("BLOCK_NUMBER_MISMATCH")
        return FinalizedBlock(actual_number, block_hash, parent_hash, timestamp)

    async def _bounded_logs(self, first: int, last: int) -> tuple[_Log, ...]:
        out: list[_Log] = []
        async def fetch(lo: int, hi: int) -> None:
            result = await self._rpc.get_logs({
                "address": "0x" + self._cfg.stream.contract.hex(),
                "fromBlock": hex(lo), "toBlock": hex(hi),
                "topics": [ ["0x" + topic.hex() for topic in self._cfg.event_topics] ],
            })
            if type(result) is not list:
                raise ChainIndexFault("MALFORMED_LOG_RANGE")
            for raw in result:
                if not isinstance(raw, Mapping):
                    raise ChainIndexFault("MALFORMED_LOG_RANGE")
                number = _quantity(raw.get("blockNumber"))
                if number < lo or number > hi:
                    raise ChainIndexFault("LOG_OUTSIDE_REQUESTED_RANGE")
                removed = raw.get("removed", False)
                if type(removed) is not bool:
                    raise ChainIndexFault("MALFORMED_LOG_REMOVED_FLAG")
                if removed:
                    raise _RemovedFinalizedLog("REMOVED_FINALIZED_LOG")
            if len(result) > self._cfg.max_logs_per_range:
                if lo == hi:
                    raise ChainIndexFault("BLOCK_LOG_LIMIT_EXCEEDED")
                mid = (lo + hi) // 2
                await fetch(lo, mid)
                await fetch(mid + 1, hi)
                return
            for raw in result:
                try:
                    out.append(_decode_log(raw, self._cfg))
                except _RemovedFinalizedLog:
                    raise
                except ChainIndexFault as exc:
                    if self._cfg.domain_contract is None:
                        raise
                    raise _MalformedFinalizedLog(exc.reason) from None
        await fetch(first, last)
        out.sort(key=lambda x: (x.block_number, x.event.log_index))
        return tuple(out)


def _quantity(value: object) -> int:
    if type(value) is not str or not re.fullmatch(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)", value):
        raise ChainIndexFault("MALFORMED_QUANTITY")
    try:
        number = int(value[2:], 16)
    except ValueError:
        raise ChainIndexFault("MALFORMED_QUANTITY") from None
    if number < 0 or number >= 1 << 63:
        raise ChainIndexFault("CHAIN_INTEGER_OUT_OF_RANGE")
    return number


def _hex(value: object, size: int) -> bytes:
    if (type(value) is not str or not value.startswith("0x")
            or not re.fullmatch(rf"[0-9a-fA-F]{{{size * 2}}}", value[2:])):
        raise ChainIndexFault("MALFORMED_BYTES")
    try:
        return bytes.fromhex(value[2:])
    except ValueError:
        raise ChainIndexFault("MALFORMED_BYTES") from None


def _word_address(word: bytes) -> bytes:
    if len(word) != 32 or any(word[:12]):
        raise ChainIndexFault("MALFORMED_ADDRESS_TOPIC")
    return word[12:]


def _decode_log(raw: Mapping[str, object], config: IndexerConfig) -> _Log:
    removed = raw.get("removed", False)
    if type(removed) is not bool:
        raise ChainIndexFault("MALFORMED_LOG_REMOVED_FLAG")
    if removed:
        raise _RemovedFinalizedLog("REMOVED_FINALIZED_LOG")
    topics_raw = raw.get("topics")
    if not isinstance(topics_raw, list) or not 1 <= len(topics_raw) <= 4:
        raise ChainIndexFault("MALFORMED_TOPICS")
    topics = tuple(_hex(value, 32) for value in topics_raw)
    kind = config.event_topics.get(topics[0])
    if kind is None:
        if config.domain_contract is None:
            raise ChainIndexFault("UNKNOWN_EVENT_TOPIC")
        kind = "Other"
    block_number = _quantity(raw.get("blockNumber"))
    block_hash = _hex(raw.get("blockHash"), 32)
    tx_hash = _hex(raw.get("transactionHash"), 32)
    log_index = _quantity(raw.get("logIndex"))
    data = _hex_data(raw.get("data"))
    if (
        config.domain_contract is None
        and _hex(raw.get("address"), 20) != config.stream.contract
    ):
        raise ChainIndexFault("LOG_ADDRESS_MISMATCH")
    values = [int.from_bytes(data[i:i + 32], "big") for i in range(0, len(data), 32)]
    escrow_id = topics[1] if len(topics) > 1 else None
    if kind != "Other" and (escrow_id is None or escrow_id == bytes(32)):
        raise ChainIndexFault("MALFORMED_ESCROW_ID")
    change: EscrowChange | None = None
    action_id = action_digest = None
    if kind == "Funded":
        if len(topics) != 4 or len(values) != 2 or values[1] == 0 or values[1] >= 1 << 64:
            raise ChainIndexFault("MALFORMED_FUNDED")
        change = EscrowChange(escrow_id, tx_hash, log_index, Funded(_word_address(topics[2]), _word_address(topics[3]), values[0], values[1]))
    elif kind == "Bound":
        if len(topics) != 3 or len(values) != 1:
            raise ChainIndexFault("MALFORMED_BOUND")
        action_id, action_digest = topics[2], data
        change = EscrowChange(escrow_id, tx_hash, log_index, Bound())
    elif kind in {"Paid", "Refunded"}:
        if len(topics) != 4 or len(values) != 2 or values[0] == 0:
            raise ChainIndexFault("MALFORMED_TERMINAL_EVENT")
        _word_address(topics[2])
        action_id, action_digest = topics[3], data[32:]
        change = EscrowChange(escrow_id, tx_hash, log_index, Paid() if kind == "Paid" else Refunded())
    elif kind == "Reclaimed":
        if len(topics) != 3 or len(values) != 1 or values[0] == 0:
            raise ChainIndexFault("MALFORMED_RECLAIMED")
        _word_address(topics[2])
        change = EscrowChange(escrow_id, tx_hash, log_index, Refunded())
    raw_copy = dict(raw)
    raw_copy["topics"] = tuple(topics_raw)
    return _Log(
        block_number,
        FinalizedEvent(tx_hash, log_index, block_number, block_hash, topics, data, action_id, action_digest),
        change,
        MappingProxyType(raw_copy),
    )


def _hex_data(value: object) -> bytes:
    if type(value) is not str or not value.startswith("0x") or not re.fullmatch(r"(?:[0-9a-fA-F]{2})*", value[2:]):
        raise ChainIndexFault("MALFORMED_DATA")
    try:
        return bytes.fromhex(value[2:])
    except ValueError:
        raise ChainIndexFault("MALFORMED_DATA") from None
