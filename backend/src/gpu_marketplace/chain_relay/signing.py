"""Offline type-2 signing with an injected local account. No key loading or RPC."""

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from gpu_marketplace.common.chain_values import require, require_int

from .ports import LaneKey, NewAction, StoredAttempt
from .relay import transaction_hash, validate_action

if TYPE_CHECKING:
    from eth_account.signers.local import LocalAccount


@dataclass(frozen=True)
class OfflineSigner:
    """Use with the C-ABI vector environment (eth-account 0.14.0). Fees are supplied per attempt."""

    account: "LocalAccount" = field(repr=False)
    gas: int
    fee_cap: int
    priority_fee: int

    def __call__(
        self,
        lane: LaneKey,
        action: NewAction,
        nonce: int,
        previous: StoredAttempt | None,
    ) -> bytes:
        from eth_account import Account
        from eth_account.typed_transactions import TypedTransaction
        from hexbytes import HexBytes

        validate_action(action)
        require_int(nonce, "nonce")
        require_int(self.gas, "gas", minimum=1)
        require_int(self.fee_cap, "fee_cap", minimum=1)
        require_int(self.priority_fee, "priority_fee")
        require(self.priority_fee <= self.fee_cap, "fees")
        require(lane.chain_id == action.deployment.chain_id, "chain")
        require(bytes.fromhex(self.account.address[2:]) == lane.signer, "signer")
        fixed = {
            "chainId": lane.chain_id,
            "nonce": nonce,
            "to": action.deployment.contract,
            "data": action.calldata,
            "value": 0,
            "gas": self.gas,
        }

        def decode(raw):
            require(raw[:1] == b"\x02", "transaction_type")
            require(Account.recover_transaction(raw) == self.account.address, "sender")
            tx = TypedTransaction.from_bytes(HexBytes(raw)).as_dict()
            require(
                all(tx[k] == v for k, v in fixed.items()) and not tx["accessList"],
                "transaction",
            )
            return tx

        if previous is not None:
            require(
                previous.nonce == nonce and previous.outcome == "UNRESOLVED",
                "replacement",
            )
            require(
                transaction_hash(previous.signed_tx) == previous.tx_hash, "prior_hash"
            )
            old = decode(previous.signed_tx)
            require(
                self.fee_cap > old["maxFeePerGas"]
                and self.priority_fee > old["maxPriorityFeePerGas"],
                "fee_bump",
            )
        signed = self.account.sign_transaction(
            dict(
                fixed,
                type=2,
                maxFeePerGas=self.fee_cap,
                maxPriorityFeePerGas=self.priority_fee,
            )
        )
        raw = bytes(signed.raw_transaction)
        decoded = decode(raw)
        require(
            decoded["maxFeePerGas"] == self.fee_cap
            and decoded["maxPriorityFeePerGas"] == self.priority_fee,
            "fees",
        )
        require(transaction_hash(raw) == signed.hash, "hash")
        return raw
