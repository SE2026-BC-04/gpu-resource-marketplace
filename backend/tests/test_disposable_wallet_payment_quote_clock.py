"""Regression for quote validity after idle time on the local demo chain."""

import json
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from gpu_marketplace.api import disposable_wallet_payment_router as payment
from gpu_marketplace.api.disposable_wallet_payment import DisposableWalletPaymentProfile
from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.identity.principal import AuthenticatedPrincipal


class WalletPaymentQuoteClockTest(unittest.TestCase):
    def test_quote_expiry_uses_next_block_time_after_anvil_idle(self) -> None:
        profile = DisposableWalletPaymentProfile(
            chain_id=31337,
            rpc_url="http://anvil:8545",
            token="0x" + "11" * 20,
            registry="0x" + "22" * 20,
            escrow="0x" + "33" * 20,
            deployment_id="0x" + "44" * 32,
            provider_ref="0x" + "55" * 32,
            quote_signer="0x" + "66" * 20,
            faucet_minter="0x" + "77" * 20,
            binder="0x" + "88" * 20,
            settlement="0x" + "99" * 20,
            amount_per_gpu_minute_base_units=5 * 10**18,
            quote_ttl_seconds=600,
        )
        uid = UUID("00000000-0000-4000-8000-000000000001")
        binding = CurrentBinding(binding_id=uid, address=b"\xaa" * 20, version=1)
        old_head_time, pending_time = 1000, 2000
        signed_expiries = []

        def rpc(_profile, method, params):
            if method == "eth_chainId":
                return "0x7a69"
            if method == "eth_getCode":
                return "0x01"
            if method == "eth_blockNumber":
                return "0x10"
            if method == "eth_getBlockByNumber":
                return {"timestamp": hex(pending_time if params[0] == "pending" else old_head_time)}
            if method == "eth_signTypedData_v4":
                signed_expiries.append(int(json.loads(params[1])["message"]["expiresAt"]))
                return "0x" + ("00" * 31 + "01") * 2 + "1b"
            self.fail(f"Unexpected RPC call: {method}")

        def contract_call(_profile, _contract, data):
            def selected(signature):
                return data[2:10] == payment.transaction_hash(signature.encode())[:4].hex()

            if selected("deploymentId()"):
                return bytes.fromhex(profile.deployment_id[2:])
            if selected("token()"):
                return bytes.fromhex(profile.token[2:]).rjust(32, b"\0")
            if selected("registry()"):
                return bytes.fromhex(profile.registry[2:]).rjust(32, b"\0")
            if selected("getProvider(bytes32)"):
                return (b"\xbb" * 20).rjust(32, b"\0") + (1).to_bytes(32, "big") * 2
            return (1).to_bytes(32, "big")

        request = payment.WalletPaymentIntentRequest(
            listing_id=str(uid), gpu_count=1, duration_seconds=120, idempotency_key="local-quote-clock",
        )
        store = Mock()
        store.read_binding.return_value = binding
        with patch.object(payment, "_rpc", side_effect=rpc), patch.object(payment, "_call", side_effect=contract_call):
            response, _, _ = payment._issue_quote(
                profile=profile, wallet_store=store, principal=AuthenticatedPrincipal(uid, "CLIENT"), request=request,
            )

        self.assertEqual(response.expires_at, pending_time + profile.quote_ttl_seconds)
        self.assertEqual(signed_expiries, [response.expires_at])
        self.assertEqual(response.amount_base_units, str(10 * 10**18))


if __name__ == "__main__":
    unittest.main()