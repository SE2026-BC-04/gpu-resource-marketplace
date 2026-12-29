"""Reconcile cancelled, never-started rentals on the disposable local Anvil only."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import UUID

import anyio
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from gpu_marketplace.api import disposable_wallet_payment_router as payments
from gpu_marketplace.api.disposable_wallet_payment import DisposableWalletPaymentProfile
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.common.chain_values import DeploymentKey
from gpu_marketplace.settlement.policy import Decision

_log = logging.getLogger(__name__)
_CANCELLED = text(
    "SELECT id, requested_gpu_count, duration_seconds FROM jobs "
    "WHERE status = 'CANCELLED' AND started_at IS NULL AND terminal_at IS NOT NULL"
)
_BOUND_TOPIC = "0x" + transaction_hash(b"EscrowBound(bytes32,bytes32,bytes32)").hex()
_DIGEST = "0x" + transaction_hash(b"actionDigestOf(bytes32)")[:4].hex()


def _bindings(profile: DisposableWalletPaymentProfile) -> dict[bytes, bytes]:
    logs = payments._rpc(profile, "eth_getLogs", [{
        "address": profile.escrow, "fromBlock": "0x0", "toBlock": "latest", "topics": [_BOUND_TOPIC],
    }])
    result = {}
    for event in logs:
        if event.get("removed") or event["address"].lower() != profile.escrow.lower():
            continue
        topic, escrow, action = event["topics"]
        if topic != _BOUND_TOPIC or not all(payments._BYTES32.fullmatch(v) for v in (escrow, action)):
            continue
        result[bytes.fromhex(escrow[2:])] = bytes.fromhex(action[2:])
    return result


def _refund(profile: DisposableWalletPaymentProfile, raw_id: bytes, job_id: UUID, count: int, seconds: int) -> bool:
    # Recheck the exact bind digest, terms, deployment, provider and roles, even after a lost RPC response.
    payment = payments._read_bound_payment(
        profile=profile, escrow_id="0x" + raw_id.hex(), job_id=job_id,
        gpu_count=count, duration_seconds=seconds,
    )
    if payment.escrow_state == "REFUNDED":
        return True
    if payment.escrow_state != "BOUND":
        raise payments.AnvilProfileUnavailable

    deployment = DeploymentKey(profile.chain_id, payments._address_bytes(profile.escrow),
                               bytes.fromhex(profile.deployment_id[2:]))
    action_id = transaction_hash(b"FOXISM:LOCAL-TEST:CANCEL-REFUND:" + raw_id + job_id.bytes)
    action = settle_action(deployment, raw_id, Decision.REFUND, action_id, job_id)
    if payments._call(profile, profile.escrow, _DIGEST + action_id.hex()) != bytes(32):
        raise payments.AnvilProfileUnavailable
    if not payments._rpc(profile, "web3_clientVersion", []).lower().startswith("anvil/"):
        raise payments.AnvilProfileUnavailable
    # A pending tx or a competing sweep cannot cause another transfer. The contract
    # also enforces a single terminal settlement and sends only to its stored payer.
    latest, pending = (
        int(payments._rpc(profile, "eth_getTransactionCount", [profile.settlement, tag]), 16)
        for tag in ("latest", "pending")
    )
    if latest != pending:
        return False
    payments._rpc(profile, "eth_sendTransaction", [{
        "from": profile.settlement, "to": profile.escrow, "nonce": hex(latest),
        "data": "0x" + action.calldata.hex(),
    }])
    # A hash alone is not confirmation. Only the next authoritative read can finish this job.
    return False


class LocalRefunds:
    def __init__(self, sessions: sessionmaker[Session], profile: DisposableWalletPaymentProfile):
        self.sessions = sessions
        self.profiles = [replace(profile, previous_payment=None)]
        if profile.previous_payment is not None:
            self.profiles.append(profile.previous_payment)
        self.confirmed: set[UUID] = set()

    def sweep(self) -> None:
        # Never hold a PostgreSQL transaction open during RPC. Cancellation is terminal.
        with self.sessions() as session:
            jobs = {UUID(str(key)): (count, seconds) for key, count, seconds in session.execute(_CANCELLED)}
        self.confirmed.intersection_update(jobs)
        remaining = jobs.keys() - self.confirmed
        for profile in self.profiles:
            if not remaining:
                return
            try:
                bindings = _bindings(profile)
            except Exception:
                _log.warning("local_refund_binding_scan_unavailable")
                continue
            for job_id in tuple(remaining):
                for escrow, action in bindings.items():
                    if transaction_hash(b"FOXISM:LOCAL-TEST:JOB-BIND:" + escrow + job_id.bytes) != action:
                        continue
                    remaining.remove(job_id)
                    try:
                        if _refund(profile, escrow, job_id, *jobs[job_id]):
                            self.confirmed.add(job_id)
                            _log.info("local_refund_confirmed")
                    except Exception:
                        _log.warning("local_refund_unconfirmed")
                    break


@asynccontextmanager
async def local_refunds(
    sessions: sessionmaker[Session], profile: DisposableWalletPaymentProfile,
) -> AsyncIterator[None]:
    worker = LocalRefunds(sessions, profile)

    async def reconcile() -> None:
        while True:
            try:
                await anyio.to_thread.run_sync(worker.sweep)
            except Exception:
                _log.warning("local_refund_scan_unavailable")
            await anyio.sleep(3)

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(reconcile)
        try:
            yield
        finally:
            tasks.cancel_scope.cancel()
