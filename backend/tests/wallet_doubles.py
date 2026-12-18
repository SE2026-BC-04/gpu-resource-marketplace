"""TEST DOUBLES for the limiter port of ``chain_accounts/wallet_router.py``. Not production code.

``ContractTransport`` is the production ``WalletHttpTransport`` of DEC-P3-CWALLET-HTTP-01 (#325 comment 7811006055);
``test_wallet_transport.py`` holds the literal wire values. The limiters here are simple stand-ins for tests that need
only an always-admit or never-resetting count: the production R2 limiter is ``wallet_limiter.py``.
"""

from __future__ import annotations

import threading
from uuid import UUID

from gpu_marketplace.chain_accounts.wallet_router import WalletOperation
from gpu_marketplace.chain_accounts.wallet_transport import WalletHttpTransport

CHALLENGE_PATH = "/api/v1/wallet/challenges"
PROOF_PATH = "/api/v1/wallet/bindings"
CURRENT_PATH = "/api/v1/wallet/bindings/current"

# The wire contract is the production transport; its literal values are asserted in test_wallet_transport.py.
ContractTransport = WalletHttpTransport


class AlwaysAdmitLimiter:
    """TEST DOUBLE of option R1."""

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        return True


class CountingLimiter:
    """TEST DOUBLE of option R2: a count per account and operation in this process that never resets."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._counts: dict[tuple[UUID, WalletOperation], int] = {}
        self._lock = threading.Lock()

    def admit(self, user_id: UUID, operation: WalletOperation) -> bool:
        with self._lock:
            count = self._counts.get((user_id, operation), 0)
            if count >= self._limit:
                return False
            self._counts[user_id, operation] = count + 1
            return True
