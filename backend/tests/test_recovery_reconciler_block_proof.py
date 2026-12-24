"""The reconciler asks for stored blocks in order and stops at the first one it cannot confirm (no database, no node)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from gpu_marketplace.chain_index import reconciler
from gpu_marketplace.common.a_rpc_readonly import RpcErrorKind, RpcFailure

STORED = {number: bytes([number]) * 32 for number in (1, 2, 3, 4)}
OTHER = b"\xee" * 32


class _Rpc:
    def __init__(self, answers: dict) -> None:
        self.answers, self.asked = answers, []

    async def get_block_by_number(self, number: int):
        self.asked.append(number)
        answer = self.answers[number]
        if answer is None:
            raise RpcFailure(RpcErrorKind.TRANSPORT, attempts=1)
        return SimpleNamespace(block_hash="0x" + answer.hex())


@pytest.mark.parametrize(
    ("changed", "asked", "proven"),
    [
        ({}, [1, 2, 3, 4], {1: STORED[1], 2: STORED[2], 3: STORED[3], 4: STORED[4]}),
        ({2: OTHER}, [1, 2], {1: STORED[1], 2: OTHER}),
        ({3: None}, [1, 2, 3], {1: STORED[1], 2: STORED[2], 3: None}),
    ],
    ids=["all-canonical", "first-divergence", "first-unreadable"],
)
def test_the_block_reads_stop_at_the_first_unconfirmed_block(
    monkeypatch: pytest.MonkeyPatch, changed: dict, asked: list, proven: dict
) -> None:
    seen: dict = {}
    stream = SimpleNamespace(contract=b"\x11" * 20)
    inventory = SimpleNamespace(
        blocks=tuple({"block_number": number, "block_hash": value} for number, value in STORED.items()),
        escrows=(),
        checkpoint={"quarantine_reason": "FINALIZED_REORG", "generation": 1},
    )

    async def observe(*_args, **_kwargs):
        return SimpleNamespace(number=9, block_hash=b"\x09" * 32)

    monkeypatch.setattr(reconciler, "manifest_streams", lambda *a, **k: SimpleNamespace(job_escrow=stream))
    monkeypatch.setattr(reconciler, "read_recovery_inventory", lambda *a: inventory)
    monkeypatch.setattr(reconciler, "observe_finalized_block", observe)
    monkeypatch.setattr(reconciler, "build_recovery_report", lambda *a, **kwargs: seen.update(kwargs))
    rpc = _Rpc(STORED | changed)
    asyncio.run(
        reconciler.reconcile_quarantined_escrow_stream(
            None, rpc, None, manifest_sha256="00" * 32, source=None
        )
    )
    assert rpc.asked == asked
    assert seen["canonical_hashes"] == {9: b"\x09" * 32} | proven
