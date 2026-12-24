"""Pure comparison between a quote payee and a caller-resolved active wallet binding."""

from __future__ import annotations

from uuid import UUID

from gpu_marketplace.chain_accounts.ports import CurrentBinding
from gpu_marketplace.chain_accounts.siwe_v1 import parse_eip55


def payee_matches_wallet(
    binding: CurrentBinding | None,
    payee: bytes | str,
    *,
    worker_user_id: UUID | None = None,
    binding_user_id: UUID | None = None,
) -> bool:
    """Return true only for the exact nonzero payee of the worker's current wallet binding.

    ``binding`` and its optional owner IDs must come from an authoritative current-binding read. This helper performs
    no database lookup and must not accept a client-supplied binding as authority.
    """
    if binding is None or not isinstance(binding, CurrentBinding):
        return False
    if (worker_user_id is None) != (binding_user_id is None):
        return False
    if worker_user_id is not None and (
        not isinstance(worker_user_id, UUID)
        or not isinstance(binding_user_id, UUID)
        or worker_user_id != binding_user_id
    ):
        return False
    if not isinstance(binding.binding_id, UUID) or type(binding.version) is not int or binding.version < 1:
        return False
    if type(binding.address) is not bytes or len(binding.address) != 20 or binding.address == bytes(20):
        return False
    try:
        wanted = parse_eip55(payee) if isinstance(payee, str) else payee
    except (TypeError, ValueError):
        return False
    return type(wanted) is bytes and len(wanted) == 20 and wanted != bytes(20) and wanted == binding.address
