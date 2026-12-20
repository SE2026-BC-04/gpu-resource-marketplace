from __future__ import annotations

import asyncio

import pytest

from gpu_marketplace.common.a_rpc_manifest import load_cabi_artifacts
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.chain_index.indexer import (
    BoundedEscrowIndexer,
    ChainIndexFault,
    IndexerConfig,
    _hex,
    _quantity,
    _decode_log,
    domain_event_topics_for_cabi,
    event_topics_from_cabi,
)
from gpu_marketplace.chain_index.domain_events import DomainContract, domain_event_topics_from_cabi
from gpu_marketplace.chain_index.ports import (
    ApplyResult, BatchReadback, Bound, Checkpoint, EscrowChange,
    EscrowState, FinalizedBlock, InitializationProof, InitializationReadback, Paid,
    QuarantineResult, StartResult, expected_initialization_proof,
    initial_escrow_projections, initialization_applied,
)


T_FUND = bytes.fromhex("63cae80cc4541de4a37d810d00a443300dead56fa9efff73ca8b0fa0a38d1959")
T_BOUND = bytes.fromhex("198cd5aaf5d839c90a9da3754b800116e6a2737eaa6a3fa3b845cf024e9d9091")
T_PAID = bytes.fromhex("9465c3ae57b54440b22ec997d9354188b77eb9e7a71b35f6a3db1b885ab1f5e9")
T_REFUNDED = bytes.fromhex("400c02415ccb75291cb0e59a4704fdd6ae8343d3edccfe02fcec68685666aac1")
T_RECLAIMED = bytes.fromhex("1121a860343683cd1a6d81d4cc79e0fb0cbcc156c95a5ef94a6c9368cb278df2")
CONTRACT = bytes.fromhex("22" * 20)
STREAM = DeploymentKey(31337, CONTRACT, bytes.fromhex("dd" * 32))


def hx(raw: bytes) -> str:
    return "0x" + raw.hex()


def word(n: int) -> bytes:
    return n.to_bytes(32, "big")


def config(**kwargs):
    values = dict(
        stream=STREAM, deploy_block=1, finality_depth=1,
        max_block_span=8, max_logs_per_range=100, max_batches_per_cycle=4,
        event_topics={T_FUND: "Funded", T_BOUND: "Bound", T_PAID: "Paid",
                      T_REFUNDED: "Refunded", T_RECLAIMED: "Reclaimed"},
        block_by_number_method=object(),
    )
    values.update(kwargs)
    return IndexerConfig(**values)


def log(topic: bytes, number: int, topics: list[bytes], data: bytes = b"") -> dict:
    return {
        "address": hx(CONTRACT), "blockNumber": hex(number), "blockHash": hx(word(number)),
        "transactionHash": hx(word(100 + number)), "logIndex": "0x0",
        "topics": [hx(topic), *(hx(x) for x in topics)], "data": hx(data),
    }


class Rpc:
    def __init__(self, logs=(), head=4):
        self.logs = list(logs)
        self.head = head
        self.filters = []
        self.block_requests = []

    async def get_chain_id(self):
        return 31337

    async def request(self, method, params):
        self.block_requests.append(params[0])
        number = self.head if params[0] == "latest" else int(params[0], 16)
        return {"number": hex(number), "hash": hx(word(number)), "parentHash": hx(word(max(0, number-1))), "timestamp": hex(1000+number)}

    async def get_logs(self, filter_):
        self.filters.append(filter_)
        lo, hi = int(filter_["fromBlock"], 16), int(filter_["toBlock"], 16)
        return [entry for entry in self.logs if lo <= int(entry["blockNumber"], 16) <= hi]


class Store:
    def __init__(self):
        self.checkpoint = None
        self.initialization_proof = None
        self.current_escrows = ()
        self.start_calls = []
        self.initialization_reads = []
        self.calls = []
        self.quarantines = []
        self.quarantine_calls = []
        self.unknown_once = False

    def read_checkpoint(self, stream):
        return self.checkpoint

    @property
    def initialization(self):
        return InitializationReadback(self.checkpoint, self.initialization_proof)

    def read_initialization(self, stream, deploy_block, escrow_ids):
        self.initialization_reads.append((stream, deploy_block, escrow_ids))
        return self.initialization

    def start_stream(self, stream, block, events, projection_changes):
        self.start_calls.append((stream, block, events, projection_changes))
        if initialization_applied(
            self.initialization, stream, block, events, projection_changes
        ):
            return StartResult.ALREADY_RECORDED
        if self.checkpoint is not None or self.initialization_proof is not None:
            return StartResult.CONFLICT
        checkpoint = Checkpoint(stream, block.number, block.block_hash, 0, None)
        self.checkpoint = checkpoint
        self.initialization_proof = expected_initialization_proof(
            stream, block, events, projection_changes
        )
        self.current_escrows = self.initialization_proof.escrow_projections
        return StartResult.CREATED

    def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
        self.calls.append((blocks, events, projection_changes))
        if self.unknown_once:
            self.unknown_once = False
            raise CommitOutcomeUnknown()
        self.checkpoint = Checkpoint(stream, blocks[-1].number, blocks[-1].block_hash, expected_generation, None)
        return ApplyResult.APPLIED

    def read_batch(self, stream, first_block, last_block):
        return BatchReadback(self.checkpoint, (), ())

    def quarantine(self, stream, expected_generation, reason):
        self.quarantine_calls.append((stream, expected_generation, reason))
        cp = self.checkpoint
        if cp is None:
            return QuarantineResult.STALE_CHECKPOINT
        if cp.generation != expected_generation:
            return QuarantineResult.STALE_CHECKPOINT
        self.quarantines.append(reason)
        self.checkpoint = Checkpoint(stream, cp.block_number, cp.block_hash, cp.generation + 1, reason)
        return QuarantineResult.QUARANTINED


class AwaitableStore:
    """Test bridge matching Manager's per-operation async store facade."""

    _METHODS = {
        "read_checkpoint", "start_stream", "read_initialization", "apply_finalized",
        "read_batch", "quarantine",
    }

    def __init__(self, store, *, unknown_after=None):
        self.store = store
        self.unknown_after = unknown_after
        self.calls = []
        self.active_calls = 0
        self.max_active_calls = 0

    def __getattr__(self, name):
        target = getattr(self.store, name)
        if name not in self._METHODS:
            return target

        async def invoke(*args):
            self.calls.append(name)
            self.active_calls += 1
            self.max_active_calls = max(self.max_active_calls, self.active_calls)
            try:
                await asyncio.sleep(0)
                result = target(*args)
                if self.unknown_after == name:
                    self.unknown_after = None
                    raise CommitOutcomeUnknown()
                return result
            finally:
                self.active_calls -= 1

        return invoke


class ExactBatchReadbackStore(Store):
    def read_batch(self, stream, first_block, last_block):
        blocks, events, _ = self.calls[-1]
        return BatchReadback(
            self.checkpoint,
            tuple(block for block in blocks if first_block <= block.number <= last_block),
            tuple(event for event in events if first_block <= event.block_number <= last_block),
        )

def test_fetch_is_bounded_and_only_finalized_blocks_are_applied():
    fund = log(T_FUND, 2, [word(1), word(2), word(3)], word(500) + word(2000))
    paid = log(T_PAID, 3, [word(1), word(2), word(7)], word(500) + word(8))
    rpc, store = Rpc([fund, paid]), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config(max_block_span=2, max_logs_per_range=1))
    result = asyncio.run(indexer.run_once())
    assert result.checkpoint == 3
    assert [int(c["toBlock"], 16)-int(c["fromBlock"], 16)+1 for c in rpc.filters] == [1, 2, 1, 1]
    assert all(int(c["toBlock"], 16) <= 3 for c in rpc.filters)
    assert [e.block_number for e in store.calls[0][1]] == [2, 3]
    assert len(store.calls[0][2]) == 2


def test_run_once_stops_at_its_batch_budget_and_next_cycle_resumes_from_checkpoint():
    rpc, store = Rpc(head=6), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config(max_block_span=1, max_batches_per_cycle=2))

    first = asyncio.run(indexer.run_once())

    assert first.checkpoint == 3
    assert first.applied_batches == 2
    assert first.finalized_backlog_from == 4
    assert first.pending_from == 6
    assert [call[0][0].number for call in store.calls] == [2, 3]

    store.calls.clear()
    second = asyncio.run(indexer.run_once())

    assert second.checkpoint == 5
    assert second.applied_batches == 2
    assert second.finalized_backlog_from is None
    assert second.pending_from == 6
    assert [call[0][0].number for call in store.calls] == [4, 5]


def test_run_once_batch_budget_applies_across_one_multi_block_batch():
    rpc, store = Rpc(head=6), Store()
    indexer = BoundedEscrowIndexer(
        rpc, store, config(max_block_span=2, max_batches_per_cycle=1)
    )

    result = asyncio.run(indexer.run_once())

    assert result.checkpoint == 3
    assert result.applied_batches == 1
    assert result.finalized_backlog_from == 4
    assert [call[0][0].number for call in store.calls] == [2]
    assert [call[0][-1].number for call in store.calls] == [3]


@pytest.mark.parametrize("budget", [0, -1, True, 1.5])
def test_batch_budget_must_be_a_positive_explicit_integer(budget):
    with pytest.raises(ValueError, match="max_batches_per_cycle"):
        config(max_batches_per_cycle=budget)


def test_log_outside_the_requested_rpc_range_is_rejected_without_projection():
    stray = log(T_FUND, 3, [word(1), word(2), word(3)], word(5) + word(6))

    class OutOfRangeRpc(Rpc):
        async def get_logs(self, filter_):
            self.filters.append(filter_)
            if filter_["fromBlock"] == "0x1":
                return []
            return [stray]

    rpc, store = OutOfRangeRpc(), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config(max_block_span=1))

    with pytest.raises(ChainIndexFault, match="LOG_OUTSIDE_REQUESTED_RANGE"):
        asyncio.run(indexer.run_once())

    assert store.calls == []
    assert store.checkpoint.block_number == 1
    assert rpc.filters[1]["fromBlock"] == rpc.filters[1]["toBlock"] == "0x2"


@pytest.mark.parametrize("response", [None, (), {}])
def test_non_list_log_response_fails_closed_without_projection(response):
    class MalformedRangeRpc(Rpc):
        async def get_logs(self, filter_):
            self.filters.append(filter_)
            if filter_["fromBlock"] == "0x1":
                return []
            return response

    rpc, store = MalformedRangeRpc(), Store()

    with pytest.raises(ChainIndexFault, match="MALFORMED_LOG_RANGE"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert store.calls == []
    assert store.checkpoint.block_number == 1


def test_removed_log_in_a_finalized_range_quarantines_without_applying():
    removed = log(T_FUND, 2, [word(1), word(2), word(3)], word(5) + word(6))
    removed["removed"] = True
    rpc, store = Rpc([removed]), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config())

    with pytest.raises(ChainIndexFault) as caught:
        asyncio.run(indexer.run_once())

    assert caught.value.reason == "REMOVED_FINALIZED_LOG"
    assert store.calls == []
    assert store.quarantines == ["REMOVED_FINALIZED_LOG"]
    assert store.checkpoint.quarantine_reason == "REMOVED_FINALIZED_LOG"
    assert indexer.pending_observations == ()


@pytest.mark.parametrize("removed", [None, 1, "true"])
def test_removed_log_flag_must_be_a_boolean(removed):
    item = log(T_FUND, 2, [word(1), word(2), word(3)], word(5) + word(6))
    item["removed"] = removed

    with pytest.raises(ChainIndexFault, match="MALFORMED_LOG_REMOVED_FLAG"):
        _decode_log(item, config())


def test_partial_cycle_failure_keeps_committed_checkpoint_for_next_run():
    second_batch_log = log(T_FUND, 3, [word(1), word(2), word(3)], word(5) + word(6))

    class FailSecondRangeOnceRpc(Rpc):
        failed = False

        async def get_logs(self, filter_):
            lo = int(filter_["fromBlock"], 16)
            if lo == 3 and not self.failed:
                self.failed = True
                raise RuntimeError("temporary RPC failure")
            return await super().get_logs(filter_)

    rpc, store = FailSecondRangeOnceRpc([second_batch_log]), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config(max_block_span=1, max_batches_per_cycle=2))

    with pytest.raises(RuntimeError, match="temporary RPC failure"):
        asyncio.run(indexer.run_once())

    assert store.checkpoint.block_number == 2
    assert len(store.calls) == 1

    resumed = asyncio.run(indexer.run_once())

    assert resumed.checkpoint == 3
    assert resumed.applied_batches == 1
    assert store.checkpoint.block_number == 3
    assert [call[0][0].number for call in store.calls] == [2, 3]


def test_unknown_commit_is_reconciled_by_exact_range_then_same_batch_retry():
    rpc, store = Rpc(), Store()
    store.unknown_once = True
    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    assert result.checkpoint == 3
    assert len(store.calls) == 2
    assert store.calls[0] == store.calls[1]




def deployment_logs() -> list[dict]:
    escrow = word(17)
    funded = log(T_FUND, 1, [escrow, word(2), word(3)], word(500) + word(2000))
    bound = log(T_BOUND, 1, [escrow, word(99)], word(123))
    bound["transactionHash"] = hx(word(777))
    bound["logIndex"] = "0x1"
    return [bound, funded]


def test_deployment_block_initialization_persists_funding_and_binding_together():
    rpc, store = Rpc(deployment_logs(), head=2), Store()

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 1
    assert result.applied_batches == 0
    assert len(store.start_calls) == 1
    _, block, events, changes = store.start_calls[0]
    assert block.number == 1
    assert [event.log_index for event in events] == [0, 1]
    assert [type(change.change).__name__ for change in changes] == ["Funded", "Bound"]
    projection, = store.initialization.proof.escrow_projections
    assert projection.state is EscrowState.BOUND
    assert projection.version == 2
    assert projection.funding_event == (events[0].tx_hash, 0)
    assert projection.binding_event == (events[1].tx_hash, 1)



def test_deployment_block_zero_is_initialized_without_skipping_it():
    rpc = Rpc([log(T_FUND, 0, [word(17), word(2), word(3)], word(500) + word(2000))], head=1)
    store = Store()

    result = asyncio.run(
        BoundedEscrowIndexer(rpc, store, config(deploy_block=0)).run_once()
    )

    assert result.checkpoint == 0
    assert store.start_calls[0][1].number == 0
    assert store.initialization.proof.events[0].block_number == 0
    assert store.initialization.proof.escrow_projections[0].state is EscrowState.FUNDED


@pytest.mark.parametrize(
    "fault",
    ["REMOVED_FINALIZED_LOG", "MALFORMED_DEPLOYMENT_INITIALIZATION", "FINALIZED_REORG"],
)
@pytest.mark.parametrize("awaitable", [False, True], ids=["sync-store", "awaitable-store"])
def test_preinitialization_fault_preserves_chain_reason_without_checkpoint(fault, awaitable):
    inner_store = Store()
    store = AwaitableStore(inner_store) if awaitable else inner_store
    if fault == "REMOVED_FINALIZED_LOG":
        removed = log(T_FUND, 1, [word(17), word(2), word(3)], word(500) + word(2000))
        removed["removed"] = True
        rpc = Rpc([removed], head=2)
    elif fault == "MALFORMED_DEPLOYMENT_INITIALIZATION":
        # A binding with no deployment-block funding is an invalid initialization projection.
        binding = log(T_BOUND, 1, [word(17), word(99)], word(123))
        rpc = Rpc([binding], head=2)
    else:
        class ForkedDeploymentRpc(Rpc):
            def __init__(self):
                super().__init__(head=2)
                self.deployment_reads = 0

            async def request(self, method, params):
                if params[0] == "0x1":
                    self.deployment_reads += 1
                    if self.deployment_reads == 2:
                        return {
                            "number": "0x1",
                            "hash": hx(word(999)),
                            "parentHash": hx(word(0)),
                            "timestamp": "0x3",
                        }
                return await super().request(method, params)

        rpc = ForkedDeploymentRpc()

    indexer = BoundedEscrowIndexer(rpc, store, config())
    with pytest.raises(ChainIndexFault) as caught:
        asyncio.run(indexer.run_once())

    assert caught.value.reason == fault
    assert inner_store.checkpoint is None
    assert inner_store.quarantine_calls == []
    assert inner_store.quarantines == []
    assert inner_store.start_calls == []
    assert inner_store.calls == []
    if awaitable:
        assert "quarantine" not in store.calls
        assert "start_stream" not in store.calls
        assert "apply_finalized" not in store.calls
        assert store.active_calls == 0


def test_already_recorded_with_incomplete_projection_readback_is_quarantined():
    class IncompleteAlready(Store):
        def start_stream(self, stream, block, events, projection_changes):
            self.start_calls.append((stream, block, events, projection_changes))
            checkpoint = Checkpoint(stream, block.number, block.block_hash, 0, None)
            self.checkpoint = checkpoint
            self.initialization_proof = InitializationProof(
                stream, block, events, projection_changes, ()
            )
            return StartResult.ALREADY_RECORDED

    rpc, store = Rpc(deployment_logs(), head=2), IncompleteAlready()

    with pytest.raises(ChainIndexFault, match="DEPLOYMENT_BLOCK_CONFLICT"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert len(store.start_calls) == 1
    assert store.calls == []
    assert store.quarantines == ["DEPLOYMENT_BLOCK_CONFLICT"]

def test_restart_does_not_reinitialize_or_double_apply_deployment_projection():
    rpc, store = Rpc(deployment_logs(), head=2), Store()
    asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    original_projection = store.initialization.proof.escrow_projections

    restarted = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert restarted.checkpoint == 1
    assert len(store.start_calls) == 1
    assert store.initialization.proof.escrow_projections == original_projection
    assert store.initialization.proof.escrow_projections[0].version == 2


def test_unknown_start_commit_requires_exact_block_event_and_projection_readback():
    class PersistThenUnknown(Store):
        def start_stream(self, stream, block, events, projection_changes):
            super().start_stream(stream, block, events, projection_changes)
            raise CommitOutcomeUnknown()

    rpc, store = Rpc(deployment_logs(), head=2), PersistThenUnknown()

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 1
    assert len(store.start_calls) == 1
    assert store.quarantines == []
    assert len(store.initialization_reads) == 1
    assert store.initialization.proof.escrow_projections[0].state is EscrowState.BOUND


def test_unknown_start_partial_readback_is_quarantined_without_retry():
    class PartialThenUnknown(Store):
        def start_stream(self, stream, block, events, projection_changes):
            self.start_calls.append((stream, block, events, projection_changes))
            checkpoint = Checkpoint(stream, block.number, block.block_hash, 0, None)
            self.checkpoint = checkpoint
            self.initialization_proof = None
            raise CommitOutcomeUnknown()

    rpc, store = Rpc(deployment_logs(), head=2), PartialThenUnknown()

    with pytest.raises(ChainIndexFault, match="START_OUTCOME_CONFLICT"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert len(store.start_calls) == 1
    assert store.calls == []
    assert store.quarantines == ["START_OUTCOME_CONFLICT"]


def test_already_recorded_start_requires_exact_initialization_and_prevents_duplicate_projection():
    class ConcurrentExactStart(Store):
        def start_stream(self, stream, block, events, projection_changes):
            self.start_calls.append((stream, block, events, projection_changes))
            checkpoint = Checkpoint(stream, block.number, block.block_hash, 0, None)
            self.checkpoint = checkpoint
            self.initialization_proof = expected_initialization_proof(
                stream, block, events, projection_changes
            )
            self.current_escrows = self.initialization_proof.escrow_projections
            return StartResult.ALREADY_RECORDED

    rpc, store = Rpc(deployment_logs(), head=2), ConcurrentExactStart()

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    original_projection = store.initialization.proof.escrow_projections
    repeated = Store.start_stream(store, *store.start_calls[0])

    assert result.checkpoint == 1
    assert repeated is StartResult.ALREADY_RECORDED
    assert len(store.start_calls) == 2
    assert store.initialization.proof.escrow_projections == original_projection
    assert store.initialization.proof.escrow_projections[0].version == 2


def test_conflicting_initialization_result_is_quarantined_without_applying():
    class ConflictStore(Store):
        def start_stream(self, stream, block, events, projection_changes):
            self.start_calls.append((stream, block, events, projection_changes))
            self.checkpoint = Checkpoint(stream, block.number, word(999), 0, None)
            self.initialization_proof = None
            return StartResult.CONFLICT

    rpc, store = Rpc(deployment_logs(), head=2), ConflictStore()

    with pytest.raises(ChainIndexFault, match="DEPLOYMENT_BLOCK_CONFLICT"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert len(store.start_calls) == 1
    assert store.calls == []
    assert store.quarantines == ["DEPLOYMENT_BLOCK_CONFLICT"]

def test_unknown_start_commit_exact_initialization_readback_recovers_without_restarting():
    class AppliedThenUnknownStart(Store):
        def start_stream(self, stream, block, events, projection_changes):
            super().start_stream(stream, block, events, projection_changes)
            raise CommitOutcomeUnknown()

    rpc, store = Rpc(), AppliedThenUnknownStart()
    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    assert result.checkpoint == 3
    assert store.checkpoint.block_number == 3
    assert len(store.calls) == 1


@pytest.mark.parametrize(
    "outcome", [StartResult.CREATED, StartResult.ALREADY_RECORDED, "UNKNOWN_COMMIT"]
)
def test_concurrent_initialization_readback_uses_immutable_proof_after_binding_and_settlement(outcome):
    funded = [entry for entry in deployment_logs() if entry["topics"][0] == hx(T_FUND)]

    class AdvancedBeforeReadback(Store):
        def _advance_after_initialization(self, stream, block, events, projection_changes):
            # A competing consumer binds and settles after initialization, before our readback.
            escrow_id = self.initialization_proof.escrow_projections[0].escrow_id
            later_changes = projection_changes + (
                EscrowChange(escrow_id, word(202), 0, Bound()),
                EscrowChange(escrow_id, word(303), 0, Paid()),
            )
            self.current_escrows = initial_escrow_projections(later_changes)
            self.checkpoint = Checkpoint(
                stream, block.number + 2, word(block.number + 2), 0, None
            )

        def start_stream(self, stream, block, events, projection_changes):
            if outcome == StartResult.ALREADY_RECORDED:
                # Another caller committed the exact initialization before this caller arrived.
                assert Store.start_stream(self, stream, block, events, projection_changes) is StartResult.CREATED
                self._advance_after_initialization(stream, block, events, projection_changes)
                return StartResult.ALREADY_RECORDED

            result = Store.start_stream(self, stream, block, events, projection_changes)
            assert result is StartResult.CREATED
            self._advance_after_initialization(stream, block, events, projection_changes)
            if outcome == "UNKNOWN_COMMIT":
                raise CommitOutcomeUnknown()
            return result

    rpc, store = Rpc(funded, head=4), AdvancedBeforeReadback()
    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 3
    assert len(store.start_calls) == 1
    assert len(store.initialization_reads) == 1
    # Immutable deployment proof remains exact while the live projection has advanced.
    assert store.initialization.proof.escrow_projections[0].state is EscrowState.FUNDED
    assert store.current_escrows[0].state is EscrowState.PAID
    assert store.current_escrows[0].version == 3
    assert store.calls == []
    assert store.quarantines == []


def test_unknown_start_without_conclusive_readback_does_not_retry():
    class UnresolvedStart(Store):
        def __init__(self):
            super().__init__()
            self.start_calls = 0
        def start_stream(self, stream, block, events, projection_changes):
            self.start_calls += 1
            raise CommitOutcomeUnknown()

    store = UnresolvedStart()
    with pytest.raises(ChainIndexFault, match="START_OUTCOME_UNRESOLVED"):
        asyncio.run(BoundedEscrowIndexer(Rpc(), store, config()).run_once())
    assert store.start_calls == 1
    assert store.calls == []


def test_conflicting_unknown_commit_readback_quarantines_without_retry():
    class ConflictingReadback(Store):
        def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
            self.calls.append((blocks, events, projection_changes))
            raise CommitOutcomeUnknown()
        def read_batch(self, stream, first_block, last_block):
            cp = self.checkpoint
            return BatchReadback(cp, (FinalizedBlock(first_block, word(999), word(998), 1),), ())

    store = ConflictingReadback()
    with pytest.raises(ChainIndexFault, match="UNKNOWN_COMMIT_CONFLICT"):
        asyncio.run(BoundedEscrowIndexer(Rpc(), store, config()).run_once())
    assert len(store.calls) == 1
    assert store.quarantines == ["UNKNOWN_COMMIT_CONFLICT"]


def test_stale_generation_never_advances_or_retries_batch():
    class StaleStore(Store):
        def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
            self.calls.append((blocks, events, projection_changes))
            return ApplyResult.STALE_CHECKPOINT

    store = StaleStore()
    with pytest.raises(ChainIndexFault, match="STALE_GENERATION"):
        asyncio.run(BoundedEscrowIndexer(Rpc(), store, config()).run_once())
    assert store.checkpoint.block_number == 1
    assert len(store.calls) == 1


def test_store_cannot_report_applied_without_advancing_the_checkpoint():
    class NonAdvancingStore(Store):
        def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
            self.calls.append((blocks, events, projection_changes))
            return ApplyResult.APPLIED

    rpc, store = Rpc(), NonAdvancingStore()

    with pytest.raises(ChainIndexFault, match="CHECKPOINT_DID_NOT_ADVANCE"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert store.checkpoint.block_number == 1
    assert len(store.calls) == 1


def test_unknown_commit_retry_is_limited_to_one_same_batch_submission():
    class AlwaysUnknownStore(Store):
        def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
            self.calls.append((blocks, events, projection_changes))
            raise CommitOutcomeUnknown()

    store = AlwaysUnknownStore()

    with pytest.raises(CommitOutcomeUnknown):
        asyncio.run(BoundedEscrowIndexer(Rpc(), store, config()).run_once())

    assert len(store.calls) == 2
    assert store.calls[0] == store.calls[1]
    assert store.checkpoint.block_number == 1
    assert store.quarantines == []


def test_event_block_hash_mismatch_is_quarantined_before_apply():
    item = log(T_FUND, 2, [word(1), word(2), word(3)], word(9) + word(10))
    item["blockHash"] = hx(word(999))
    rpc, store = Rpc([item]), Store()
    with pytest.raises(ChainIndexFault, match="MALFORMED_FINALIZED_BATCH"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    assert store.calls == []
    assert store.quarantines == ["MALFORMED_FINALIZED_BATCH"]


def test_single_block_over_log_limit_fails_without_persistence():
    first = log(T_FUND, 2, [word(1), word(2), word(3)], word(9) + word(10))
    second = log(T_FUND, 2, [word(4), word(2), word(3)], word(9) + word(10))
    second["transactionHash"] = hx(word(999))
    rpc, store = Rpc([first, second]), Store()
    indexer = BoundedEscrowIndexer(rpc, store, config(max_logs_per_range=1))
    with pytest.raises(ChainIndexFault, match="BLOCK_LOG_LIMIT_EXCEEDED"):
        asyncio.run(indexer.run_once())
    assert store.calls == []


def test_paid_and_refunded_decode_action_digest_word_exactly():
    action, digest = word(7), word(8)
    p = _decode_log(log(T_PAID, 2, [word(1), word(2), action], word(9)+digest), config())
    r = _decode_log(log(T_REFUNDED, 2, [word(1), word(2), action], word(9)+digest), config())
    assert p.event.action_id == action and p.event.action_digest == digest
    assert r.event.action_id == action and r.event.action_digest == digest
    assert p.change.change.__class__.__name__ == "Paid"
    assert r.change.change.__class__.__name__ == "Refunded"


@pytest.mark.parametrize(
    "topic,topics,data",
    [
        (T_PAID, [word(1), b"\x01" + bytes(31), word(7)], word(9) + word(8)),
        (T_REFUNDED, [word(1), b"\x01" + bytes(31), word(7)], word(9) + word(8)),
        (T_RECLAIMED, [word(1), b"\x01" + bytes(31)], word(9)),
        (T_PAID, [word(1), word(2), word(7)], word(0) + word(8)),
        (T_RECLAIMED, [word(1), word(2)], word(0)),
        (T_FUND, [word(1), word(2), word(3)], word(9) + word(0)),
    ],
)
def test_terminal_event_rejects_bad_counterparty_topic_or_zero_amount(topic, topics, data):
    with pytest.raises(ChainIndexFault):
        _decode_log(log(topic, 2, topics, data), config())


def test_reclaimed_projects_to_supported_refunded_state():
    reclaimed = _decode_log(log(T_RECLAIMED, 2, [word(1), word(2)], word(10)), config())
    assert reclaimed.change.change.__class__.__name__ == "Refunded"


@pytest.mark.parametrize("mutation", ["wrong_address", "bad_hash", "wrong_topic", "bad_number"])
def test_malformed_or_untrusted_logs_are_rejected(mutation):
    item = log(T_FUND, 2, [word(1), word(2), word(3)], word(1)+word(2))
    if mutation == "wrong_address": item["address"] = hx(bytes.fromhex("33"*20))
    if mutation == "bad_hash": item["blockHash"] = "0x00"
    if mutation == "wrong_topic": item["topics"][0] = hx(word(99))
    if mutation == "bad_number": item["blockNumber"] = "0xGG"
    with pytest.raises(ChainIndexFault):
        _decode_log(item, config())


def test_unknown_commit_with_exact_readback_is_not_resubmitted():
    class AppliedThenUnknown(Store):
        def __init__(self):
            super().__init__()
            self.once = True
        def apply_finalized(self, stream, expected_generation, expected_block, blocks, events, projection_changes):
            self.calls.append((blocks, events, projection_changes))
            self.checkpoint = Checkpoint(stream, blocks[-1].number, blocks[-1].block_hash, expected_generation, None)
            if self.once:
                self.once = False
                raise CommitOutcomeUnknown()
            return ApplyResult.APPLIED
        def read_batch(self, stream, first_block, last_block):
            blocks, events, _ = self.calls[-1]
            return BatchReadback(self.checkpoint, blocks, events)

    rpc, store = Rpc(), AppliedThenUnknown()
    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    assert result.checkpoint == 3
    assert len(store.calls) == 1


def test_checkpoint_reorg_is_quarantined_before_fetching_or_applying():
    class ForkedRpc(Rpc):
        async def request(self, method, params):
            if params[0] == "0x2":
                return {"number": "0x2", "hash": hx(word(99)), "parentHash": hx(word(1)), "timestamp": "0x3"}
            return await super().request(method, params)

    store = Store()
    store.checkpoint = Checkpoint(STREAM, 2, word(2), 4, None)
    rpc = ForkedRpc()
    with pytest.raises(ChainIndexFault, match="FINALIZED_REORG"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())
    assert store.quarantines == ["FINALIZED_REORG"]
    assert store.calls == []


def test_pending_height_is_never_submitted_to_persistent_store():
    rpc, store = Rpc(), Store()
    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config(finality_depth=2)).run_once())
    assert result.checkpoint == 2
    assert result.pending_from == 3
    assert store.calls[0][0][-1].number == 2
    assert store.calls[0][0][-1].number < 4


def test_unfinalized_deployment_block_does_not_initialize_checkpoint():
    class EarlyHeadRpc(Rpc):
        async def request(self, method, params):
            if params[0] == "latest":
                number = 1
                return {"number": hex(number), "hash": hx(word(number)),
                        "parentHash": hx(word(0)), "timestamp": hex(1000+number)}
            return await super().request(method, params)

    store = Store()
    result = asyncio.run(BoundedEscrowIndexer(EarlyHeadRpc(), store, config(deploy_block=2)).run_once())
    assert result.checkpoint is None
    assert result.pending_from is None
    assert store.checkpoint is None
    assert store.calls == []


def test_complete_event_inventory_comes_from_verified_cabi_shape():
    from types import SimpleNamespace
    signatures = {"contracts": {"JobEscrow": {"events": [
        {"signature": "EscrowFunded(bytes32,address,address,uint256,uint64)", "topic0": hx(T_FUND)},
        {"signature": "EscrowBound(bytes32,bytes32,bytes32)", "topic0": hx(T_BOUND)},
        {"signature": "FundingPaused(address)", "topic0": hx(word(901))},
    ]}}}
    topics = event_topics_from_cabi(SimpleNamespace(signatures=signatures))
    assert topics[T_FUND] == "Funded"
    assert topics[T_BOUND] == "Bound"
    assert topics[word(901)] == "Other"


def test_event_topics_from_actual_cabi_loader_accepts_immutable_inventory():
    from gpu_marketplace.common.a_rpc_manifest import load_cabi_artifacts

    artifacts = load_cabi_artifacts()
    events = artifacts.signatures["contracts"]["JobEscrow"]["events"]
    assert isinstance(events, tuple)

    topics = event_topics_from_cabi(artifacts)
    assert set(topics) == {
        bytes.fromhex(event["topic0"][2:])
        for event in events
    }
    assert event_topics_from_cabi() == topics


def test_supported_non_projection_event_is_retained_without_escrow_projection():
    topic = word(901)
    raw = {
        "address": hx(CONTRACT), "blockNumber": "0x2", "blockHash": hx(word(2)),
        "transactionHash": hx(word(102)), "logIndex": "0x0",
        "topics": [hx(topic), hx(word(5))], "data": "0x",
    }
    decoded = _decode_log(raw, config(event_topics={topic: "Other"}))
    assert decoded.change is None
    assert decoded.event.topics == (topic, word(5))


def test_topic_only_non_projection_event_is_retained_without_escrow_identity():
    topic = bytes.fromhex("0a6387c9ea3628b88a633bb4f3b151770f70085117a15f9bf3787cda53f13d31")
    raw = {
        "address": hx(CONTRACT), "blockNumber": "0x2", "blockHash": hx(word(2)),
        "transactionHash": hx(word(102)), "logIndex": "0x0",
        "topics": [hx(topic)], "data": "0x",
    }
    decoded = _decode_log(raw, config(event_topics={topic: "Other"}))
    assert decoded.change is None
    assert decoded.event.topics == (topic,)


@pytest.mark.parametrize("value", ["0x00", "0x 1", "0x1 ", "0xGG"])
def test_noncanonical_rpc_quantities_are_rejected(value):
    with pytest.raises(ChainIndexFault):
        _quantity(value)


def test_rpc_byte_strings_reject_embedded_whitespace():
    with pytest.raises(ChainIndexFault):
        _hex("0x" + "aa " + "a" * 61, 32)


def test_run_once_awaits_each_manager_owned_store_operation():
    rpc, inner = Rpc(), Store()
    store = AwaitableStore(inner)

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 3
    assert store.calls[0] == "read_checkpoint"
    assert "start_stream" in store.calls
    assert "read_initialization" in store.calls
    assert "apply_finalized" in store.calls
    assert store.calls[-1] == "read_checkpoint"
    assert store.max_active_calls == 1
    assert store.active_calls == 0


def test_awaitable_store_unknown_initialization_commit_uses_exact_readback_once():
    rpc, inner = Rpc(), Store()
    store = AwaitableStore(inner, unknown_after="start_stream")

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 3
    assert store.calls.count("start_stream") == 1
    assert store.calls.index("read_initialization") > store.calls.index("start_stream")
    assert len(inner.start_calls) == 1


def test_awaitable_store_unknown_batch_commit_uses_exact_readback_without_retry():
    rpc, inner = Rpc(), ExactBatchReadbackStore()
    store = AwaitableStore(inner, unknown_after="apply_finalized")

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 3
    assert store.calls.count("apply_finalized") == 1
    assert store.calls.count("read_batch") == 1
    assert store.calls.index("read_batch") > store.calls.index("apply_finalized")
    assert len(inner.calls) == 1


def test_awaitable_store_unknown_batch_rollback_readback_precedes_single_retry():
    rpc, inner = Rpc(), Store()
    inner.unknown_once = True
    store = AwaitableStore(inner)

    result = asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert result.checkpoint == 3
    apply_positions = [i for i, name in enumerate(store.calls) if name == "apply_finalized"]
    readback_position = store.calls.index("read_batch")
    assert len(apply_positions) == 2
    assert apply_positions[0] < readback_position < apply_positions[1]
    assert len(inner.calls) == 2


def test_awaitable_store_unknown_quarantine_commit_is_read_back_before_fault_returns():
    removed = log(T_FUND, 2, [word(1), word(2), word(3)], word(5) + word(6))
    removed["removed"] = True
    rpc, inner = Rpc([removed]), Store()
    store = AwaitableStore(inner, unknown_after="quarantine")

    with pytest.raises(ChainIndexFault, match="REMOVED_FINALIZED_LOG"):
        asyncio.run(BoundedEscrowIndexer(rpc, store, config()).run_once())

    assert store.calls.count("quarantine") == 1
    assert store.calls[-1] == "read_checkpoint"
    assert inner.checkpoint.quarantine_reason == "REMOVED_FINALIZED_LOG"


def test_checksumming_case_does_not_change_log_contract_identity():
    item = log(T_FUND, 2, [word(1), word(2), word(3)], word(1)+word(2))
    item["address"] = "0x" + item["address"][2:].upper()
    assert _decode_log(item, config()).change is not None


def test_funded_golden_projection_preserves_terms_and_event_identity():
    payer, payee = bytes.fromhex("11"*20), bytes.fromhex("22"*20)
    raw = log(T_FUND, 2, [word(8), b"\x00"*12+payer, b"\x00"*12+payee], word(123)+word(456))
    decoded = _decode_log(raw, config())
    change = decoded.change
    assert change.escrow_id == word(8)
    assert (change.tx_hash, change.log_index) == (word(102), 0)
    assert change.change.payer == payer
    assert change.change.payee == payee
    assert (change.change.amount, change.change.expires_at) == (123, 456)


def _domain_config(contract):
    return config(
        domain_contract=contract,
        event_topics=domain_event_topics_for_cabi(contract),
    )


def _domain_topic(contract, name):
    topics = domain_event_topics_from_cabi()[contract]
    return next(topic for topic, event_name in topics.items() if event_name == name)


class RecordingProviderRecovery:
    def __init__(self, trace=None, *, observe_error=None, reconcile_error=None, count=0):
        self.trace = trace if trace is not None else []
        self.observe_error = observe_error
        self.reconcile_error = reconcile_error
        self.count = count
        self.calls = []

    async def observe(self, stream, *, block_number, block_hash, generation):
        self.trace.append("observe")
        self.calls.append(("observe", stream, block_number, block_hash, generation))
        await asyncio.sleep(0)
        if self.observe_error is not None:
            raise self.observe_error

    async def reconcile_pending(self, stream):
        self.trace.append("reconcile")
        self.calls.append(("reconcile", stream))
        await asyncio.sleep(0)
        if self.reconcile_error is not None:
            raise self.reconcile_error
        return self.count


def _provider_registration_log(number=2):
    topic = _domain_topic(DomainContract.GPU_REGISTRY, "ProviderRegistered")
    provider_ref = word(700)
    wallet = bytes(12) + bytes.fromhex("33" * 20)
    action_id = word(701)
    digest = word(702)
    return log(topic, number, [provider_ref, wallet, action_id], word(3) + digest)


def test_gpu_registry_runner_persists_decoded_event_then_observes_and_reconciles():
    trace = []

    class TracingStore(Store):
        def apply_finalized(self, *args):
            trace.append("apply")
            return super().apply_finalized(*args)

    rpc, store = Rpc([_provider_registration_log()]), TracingStore()
    provider = RecordingProviderRecovery(trace, count=1)
    indexer = BoundedEscrowIndexer(
        rpc, store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    result = asyncio.run(indexer.run_once())

    assert result.checkpoint == 3
    persisted = store.calls[0][1]
    assert len(persisted) == 1
    event = persisted[0]
    assert event.topics[0] == _domain_topic(DomainContract.GPU_REGISTRY, "ProviderRegistered")
    assert event.action_id == word(701)
    assert event.action_digest == word(702)
    assert (event.block_number, event.block_hash, event.tx_hash, event.log_index) == (
        2, word(2), word(102), 0
    )
    assert trace == ["apply", "observe", "reconcile"]
    assert provider.calls == [
        ("observe", STREAM, 3, word(3), 0),
        ("reconcile", STREAM),
    ]


def test_gpu_registry_recovery_runs_on_verified_no_event_cycles_including_repeats():
    store = Store()
    store.checkpoint = Checkpoint(STREAM, 3, word(3), 7, None)
    provider = RecordingProviderRecovery(count=0)
    indexer = BoundedEscrowIndexer(
        Rpc(head=4), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    first = asyncio.run(indexer.run_once())
    second = asyncio.run(indexer.run_once())

    assert first.checkpoint == second.checkpoint == 3
    assert provider.calls == [
        ("observe", STREAM, 3, word(3), 7),
        ("reconcile", STREAM),
        ("observe", STREAM, 3, word(3), 7),
        ("reconcile", STREAM),
    ]
    assert store.quarantines == []


def test_lagging_rpc_cannot_refresh_provider_checkpoint():
    store = Store()
    store.checkpoint = Checkpoint(STREAM, 3, word(3), 7, None)
    provider = RecordingProviderRecovery()
    runner = BoundedEscrowIndexer(
        Rpc(head=3), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )
    with pytest.raises(ChainIndexFault, match="CHECKPOINT_BEYOND_FINALIZED_HEIGHT"):
        asyncio.run(runner.run_once())
    assert not provider.calls and not store.calls and not store.quarantines


def _provider_projection_log(name, number):
    provider_ref, action_id, digest = word(700), word(710 + number), word(720 + number)
    topic = _domain_topic(DomainContract.GPU_REGISTRY, name)
    if name == "ProviderUpdated":
        wallet = bytes(12) + bytes.fromhex("33" * 20)
        return log(topic, number, [provider_ref, wallet, action_id], word(4) + digest)
    if name == "ProviderDeactivated":
        return log(topic, number, [provider_ref, action_id], word(5) + digest)
    raise AssertionError(name)


def test_provider_freshness_is_not_refreshed_until_finalized_backlog_is_caught_up():
    trace = []

    class TracingStore(Store):
        def apply_finalized(self, *args):
            trace.append(("apply", args[3][-1].number))
            return super().apply_finalized(*args)

    class TracingProvider(RecordingProviderRecovery):
        async def observe(self, stream, *, block_number, block_hash, generation):
            trace.append(("observe", block_number))
            await super().observe(stream, block_number=block_number, block_hash=block_hash,
                                  generation=generation)

    rpc = Rpc([
        _provider_registration_log(2),
        _provider_projection_log("ProviderUpdated", 4),
        _provider_projection_log("ProviderDeactivated", 5),
    ], head=6)
    store = TracingStore()
    provider = TracingProvider(trace, count=1)
    indexer = BoundedEscrowIndexer(
        rpc, store,
        config(max_block_span=1, max_batches_per_cycle=2,
               domain_contract=DomainContract.GPU_REGISTRY,
               event_topics=domain_event_topics_for_cabi(DomainContract.GPU_REGISTRY)),
        provider_projection=provider,
    )

    partial = asyncio.run(indexer.run_once())
    assert partial.finalized_backlog_from == 4
    assert partial.checkpoint == 3
    assert provider.calls == []
    assert not any(entry[0] == "observe" for entry in trace if isinstance(entry, tuple))

    caught_up = asyncio.run(indexer.run_once())
    assert caught_up.finalized_backlog_from is None
    assert caught_up.checkpoint == 5
    assert [call[0] for call in provider.calls] == ["observe", "reconcile"]
    assert provider.calls[0][2] == 5
    assert trace.index(("apply", 5)) < trace.index(("observe", 5))
    applied = [event for _, events, _ in store.calls for event in events]
    assert [event.block_number for event in applied if event.topics[0] in {
        _domain_topic(DomainContract.GPU_REGISTRY, "ProviderUpdated"),
        _domain_topic(DomainContract.GPU_REGISTRY, "ProviderDeactivated"),
    }] == [4, 5]


def test_restart_after_provider_observation_failure_recovers_without_event_replay():
    store = Store()
    cfg = _domain_config(DomainContract.GPU_REGISTRY)
    failed = RecordingProviderRecovery(observe_error=CommitOutcomeUnknown())
    with pytest.raises(CommitOutcomeUnknown):
        asyncio.run(BoundedEscrowIndexer(
            Rpc([_provider_registration_log()]), store, cfg, provider_projection=failed,
        ).run_once())
    assert [c[0] for c in failed.calls] == ["observe"]
    recovered = RecordingProviderRecovery()
    asyncio.run(BoundedEscrowIndexer(
        Rpc(head=4), store, cfg, provider_projection=recovered,
    ).run_once())
    assert len(store.calls) == len(store.start_calls) == 1
    assert [c[0] for c in recovered.calls] == ["observe", "reconcile"]


def test_gpu_registry_indexer_refuses_to_start_without_recovery_port():
    with pytest.raises(ValueError, match="requires the provider recovery port"):
        BoundedEscrowIndexer(Rpc(), Store(), _domain_config(DomainContract.GPU_REGISTRY))


@pytest.mark.parametrize(
    ("contract", "event_name", "subtopics", "data", "expected_action_id", "expected_digest"),
    [
        (
            DomainContract.COMPUTE_TOKEN,
            "FaucetClaimMinted",
            [word(801), bytes(12) + bytes.fromhex("44" * 20)],
            word(900) + word(901),
            word(801),
            word(901),
        ),
        (
            DomainContract.RESULT_ANCHOR,
            "ResultAnchored",
            [word(802), word(803)],
            word(804) + word(1) + word(805),
            word(803),
            word(805),
        ),
    ],
)
def test_non_provider_domain_events_enter_the_existing_canonical_batch(
    contract, event_name, subtopics, data, expected_action_id, expected_digest
):
    topic = _domain_topic(contract, event_name)
    rpc, store = Rpc([log(topic, 2, subtopics, data)]), Store()
    result = asyncio.run(
        BoundedEscrowIndexer(rpc, store, _domain_config(contract)).run_once()
    )

    assert result.checkpoint == 3
    assert len(store.calls) == 1
    event = store.calls[0][1][0]
    assert event.topics[0] == topic
    assert event.data == data
    assert event.action_id == expected_action_id
    assert event.action_digest == expected_digest


def test_provider_reconciliation_failure_never_reports_cycle_success_or_quarantines():
    store = Store()
    provider = RecordingProviderRecovery(reconcile_error=RuntimeError("provider unavailable"))
    indexer = BoundedEscrowIndexer(
        Rpc(head=2), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        asyncio.run(indexer.run_once())

    assert [call[0] for call in provider.calls] == ["observe", "reconcile"]
    assert store.quarantines == []


def test_provider_observation_failure_stops_before_reconciliation():
    store = Store()
    provider = RecordingProviderRecovery(observe_error=RuntimeError("observation unavailable"))
    indexer = BoundedEscrowIndexer(
        Rpc(head=2), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    with pytest.raises(RuntimeError, match="observation unavailable"):
        asyncio.run(indexer.run_once())

    assert [call[0] for call in provider.calls] == ["observe"]
    assert store.quarantines == []


def test_unknown_batch_commit_exact_readback_recovers_provider_projection_without_retry():
    class PersistThenUnknown(ExactBatchReadbackStore):
        def __init__(self):
            super().__init__()
            self.unknown_raised = False

        def apply_finalized(self, *args):
            result = super().apply_finalized(*args)
            if not self.unknown_raised:
                self.unknown_raised = True
                raise CommitOutcomeUnknown()
            return result

    trace = []
    class TracingStore(PersistThenUnknown):
        def apply_finalized(self, *args):
            trace.append("apply")
            return super().apply_finalized(*args)

    store = TracingStore()
    provider = RecordingProviderRecovery(trace)
    indexer = BoundedEscrowIndexer(
        Rpc([_provider_registration_log()]), store,
        _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    result = asyncio.run(indexer.run_once())

    assert result.checkpoint == 3
    assert len(store.calls) == 1
    assert trace == ["apply", "observe", "reconcile"]
    assert provider.calls[-2:] == [
        ("observe", STREAM, 3, word(3), 0),
        ("reconcile", STREAM),
    ]


def test_gpu_registry_deployment_block_event_is_decoded_in_atomic_initialization():
    provider = RecordingProviderRecovery()
    store = Store()
    indexer = BoundedEscrowIndexer(
        Rpc([_provider_registration_log(number=1)], head=2),
        store,
        _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    result = asyncio.run(indexer.run_once())

    assert result.checkpoint == 1
    assert len(store.start_calls) == 1
    event = store.start_calls[0][2][0]
    assert event.action_id == word(701)
    assert event.action_digest == word(702)
    assert provider.calls == [
        ("observe", STREAM, 1, word(1), 0),
        ("reconcile", STREAM),
    ]


def test_provider_reconciliation_rejects_invalid_count_without_success_or_quarantine():
    store = Store()
    provider = RecordingProviderRecovery(count=True)
    indexer = BoundedEscrowIndexer(
        Rpc(head=2), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    with pytest.raises(ChainIndexFault, match="PROVIDER_RECONCILIATION_INVALID_RESULT"):
        asyncio.run(indexer.run_once())

    assert store.quarantines == []


def test_gpu_registry_refuses_incomplete_provider_recovery_port():
    class ObserveOnly:
        async def observe(self, stream, *, block_number, block_hash, generation):
            return None

    with pytest.raises(ValueError, match="requires observe and reconcile_pending"):
        BoundedEscrowIndexer(
            Rpc(), Store(), _domain_config(DomainContract.GPU_REGISTRY),
            provider_projection=ObserveOnly(),
        )


def test_domain_wrong_deployment_is_quarantined_before_batch_persistence():
    raw = _provider_registration_log()
    raw["address"] = hx(bytes.fromhex("99" * 20))
    store = Store()
    provider = RecordingProviderRecovery()
    indexer = BoundedEscrowIndexer(
        Rpc([raw]), store, _domain_config(DomainContract.GPU_REGISTRY),
        provider_projection=provider,
    )

    with pytest.raises(ChainIndexFault, match="MALFORMED_FINALIZED_BATCH"):
        asyncio.run(indexer.run_once())

    assert store.calls == []
    assert store.quarantines == ["MALFORMED_FINALIZED_BATCH"]
    assert provider.calls == []
