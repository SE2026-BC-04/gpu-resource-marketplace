"""Offline local-demo cancellation tests with the actual bind and settle ABI builders."""

import unittest
from dataclasses import replace
from unittest.mock import patch
from uuid import UUID

import anyio
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from gpu_marketplace.api import disposable_wallet_refunds as refunds
from gpu_marketplace.api.disposable_wallet_payment import DisposableWalletPaymentProfile
from gpu_marketplace.chain_relay.bind import bind_action
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.common.chain_values import DeploymentKey


def address(n):
    return "0x" + f"{n:040x}"


def word(n):
    return n.to_bytes(32, "big")


JOB = UUID("2e5a9635-d534-4953-b1f0-66f6aa4ceceb")
ESCROW = bytes.fromhex("1cdff85392447488c38a5bdef8f468a3988506e2a2837e4374303dc5c18127eb")
BIND = transaction_hash(b"FOXISM:LOCAL-TEST:JOB-BIND:" + ESCROW + JOB.bytes)
PROFILE = DisposableWalletPaymentProfile(
    31337, "http://127.0.0.1:28545", address(1), address(2), address(3),
    "0x" + word(4).hex(), "0x" + word(5).hex(), address(6), address(7),
    address(8), address(9), 5 * 10**18, 90,
)


class LocalRefundTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        self.addCleanup(engine.dispose)
        self.sessions = sessionmaker(engine)
        with engine.begin() as con:
            con.execute(text("CREATE TABLE jobs(id TEXT, requested_gpu_count INT, duration_seconds INT, "
                             "status TEXT, started_at TEXT, terminal_at TEXT)"))
            con.execute(text("INSERT INTO jobs VALUES (:id,1,60,'CANCELLED',NULL,'now')"), {"id": str(JOB)})
        self.state = 2
        self.sent = []
        self.pending = 0
        self.action = BIND
        self.lose_response = False
        self.deployment = DeploymentKey(31337, bytes.fromhex(PROFILE.escrow[2:]), word(4))
        self.bind_digest = bind_action(self.deployment, ESCROW, BIND, JOB).expected_digest
        self.refund_digest = bytes(32)
        self.worker = refunds.LocalRefunds(self.sessions, PROFILE)
        self.fake_rpc = self.enterContext(patch.object(refunds.payments, "_rpc", side_effect=self.rpc))
        self.enterContext(patch.object(refunds.payments, "_call", side_effect=self.call))
        self.verify = self.enterContext(patch.object(refunds.payments, "_verify_deployment",
                                                    return_value=(word(10)[12:], 1)))

    def call(self, profile, contract, data):
        if data == refunds._DIGEST + BIND.hex():
            return self.bind_digest
        if data.startswith(refunds._DIGEST):
            return self.refund_digest
        if data == "0x" + transaction_hash(b"getEscrow(bytes32)")[:4].hex() + ESCROW.hex():
            return b"".join(map(word, [self.state, 11, 10, 5 * 10**18, 0, 5, 1]))
        raise AssertionError("unexpected call")

    def rpc(self, profile, method, params):
        if method == "eth_getLogs":
            if self.action is None or profile.escrow != PROFILE.escrow:
                return []
            return [{"address": profile.escrow, "topics": [refunds._BOUND_TOPIC, "0x" + ESCROW.hex(),
                                                           "0x" + self.action.hex()]}]
        if method == "web3_clientVersion":
            return "anvil/test"
        if method == "eth_getTransactionCount":
            return hex(self.pending if params[-1] == "pending" else 0)
        if method == "eth_sendTransaction":
            self.sent.append(params[0])
            self.state = 4
            if self.lose_response:
                raise refunds.payments.AnvilProfileUnavailable
            return "0x" + word(88).hex()
        raise AssertionError(method)

    def test_refund_to_stored_payer_and_restart(self):
        self.worker.sweep()
        self.assertNotIn(JOB, self.worker.confirmed)
        self.worker.sweep()
        self.assertIn(JOB, self.worker.confirmed)
        refunds.LocalRefunds(self.sessions, PROFILE).sweep()
        data = transaction_hash(b"settle(bytes32,uint8,bytes32)")[:4] + ESCROW + word(2)
        data += transaction_hash(b"FOXISM:LOCAL-TEST:CANCEL-REFUND:" + ESCROW + JOB.bytes)
        self.assertEqual(self.sent, [{"from": PROFILE.settlement, "to": PROFILE.escrow,
                                      "nonce": "0x0", "data": "0x" + data.hex()}])

    def test_only_cancelled_before_start(self):
        for status, start, end in [("RUNNING", "now", None), ("QUEUED", None, None),
                                   ("CANCELLED", "now", "now"), ("CANCELLED", None, None),
                                   ("FAILED", None, "now"), ("COMPLETED", "now", "now")]:
            with self.sessions.begin() as session:
                session.execute(text("UPDATE jobs SET status=:s,started_at=:a,terminal_at=:e"),
                                {"s": status, "a": start, "e": end})
            self.worker.sweep()
        self.fake_rpc.assert_not_called()

    def test_no_duplicate_on_lost_response(self):
        self.lose_response = True
        self.worker.sweep()
        self.worker.sweep()
        self.assertIn(JOB, self.worker.confirmed)
        self.assertEqual(len(self.sent), 1)

    def test_skip_pending_nonce(self):
        self.pending = 1
        self.worker.sweep()
        self.assertEqual(self.sent, [])
        self.pending = 0
        self.worker.sweep()
        self.assertEqual(len(self.sent), 1)

    def test_missing_or_mismatched_binding_then_late_bind(self):
        for self.action in (None, word(9)):
            self.worker.sweep()
        self.assertEqual(self.sent, [])
        self.action = BIND
        self.worker.sweep()
        self.assertEqual(len(self.sent), 1)

    def test_no_resend_paid_or_refunded(self):
        for self.state in (3, 4):
            self.worker.sweep()
        self.assertEqual(self.sent, [])
        self.assertIn(JOB, self.worker.confirmed)

    def test_mismatched_amount(self):
        with self.sessions.begin() as session:
            session.execute(text("UPDATE jobs SET duration_seconds=120"))
        self.worker.sweep()
        self.assertEqual(self.sent, [])

    def test_conflicting_digests(self):
        self.refund_digest = word(42)
        self.worker.sweep()
        self.refund_digest = bytes(32)
        self.bind_digest = word(43)
        self.worker.sweep()
        self.assertEqual(self.sent, [])

    def test_old_payment_uses_original_deployment(self):
        current = replace(PROFILE, escrow=address(99), previous_payment=PROFILE)
        refunds.LocalRefunds(self.sessions, current).sweep()
        self.assertEqual(self.sent[0]["to"], PROFILE.escrow)

    def test_invalid_deployment(self):
        self.verify.side_effect = refunds.payments.AnvilProfileUnavailable
        self.worker.sweep()
        self.assertEqual(self.sent, [])

    def test_background_recovery_without_browser(self):
        async def run():
            async with refunds.local_refunds(self.sessions, PROFILE):
                with anyio.fail_after(3):
                    while not self.sent:
                        await anyio.sleep(0.01)
        anyio.run(run)
        self.assertEqual(len(self.sent), 1)


if __name__ == "__main__":
    unittest.main()
