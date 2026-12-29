"""Local-only, authenticated Wallet → Anvil escrow funding route.

It creates no Job and is mounted only when an explicit disposable payment
TEST_PROFILE is supplied to ``create_app``.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from dataclasses import dataclass
from collections.abc import Callable
from threading import Lock
import time
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from gpu_marketplace.api.disposable_wallet_payment import DisposableWalletPaymentProfile
from gpu_marketplace.chain_accounts.ports import CurrentBinding, WalletStore
from gpu_marketplace.chain_relay.bind import bind_action
from gpu_marketplace.chain_relay.fund import Quote, fund_calldata, quote_typed_data
from gpu_marketplace.chain_relay.relay import transaction_hash
from gpu_marketplace.common.chain_values import CommitOutcomeUnknown, DeploymentKey
from gpu_marketplace.identity.principal import AuthenticatedPrincipal
from gpu_marketplace.jobs.models import SubmitJobRequest
from gpu_marketplace.jobs.errors import DependencyUnavailable, JobNotFound
from gpu_marketplace.jobs.projections import project_job
from gpu_marketplace.jobs.submit import JobSubmitService
from gpu_marketplace.repositories.wallet import WalletStoreUnavailable

logger = logging.getLogger(__name__)
PrincipalProvider = Callable[..., AuthenticatedPrincipal]
_ADDRESS = re.compile(r"0x[0-9a-fA-F]{40}\Z")
_BYTES32 = re.compile(r"0x[0-9a-fA-F]{64}\Z")
_HEX = re.compile(r"0x(?:[0-9a-fA-F]{2})+\Z")


_QUANTITY = re.compile(r"0x(?:0|[1-9a-fA-F][0-9a-fA-F]*)\Z")


class WalletPaymentQuoteResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    chain_id: int
    payer: str
    token_contract: str
    escrow_contract: str
    amount_base_units: str
    escrow_id: str
    provider_ref: str
    provider_version: int
    payee: str
    expires_at: int
    fund_calldata: str


class WalletFaucetResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    chain_id: int
    recipient: str
    amount_base_units: str
    claim_id: str
    already_claimed: bool


class WalletPaymentChainStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    payer: str
    latest_nonce: str
    pending_nonce: str
    balance_base_units: str | None = None
    transaction_state: Literal["unknown", "pending", "confirmed", "reverted"] = "unknown"
    transaction_nonce: str | None = None


class WalletPaymentStatusResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    job_id: str
    escrow_id: str
    escrow_state: str
    amount_base_units: str
    payer: str
    payee: str


class WalletPaymentIntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    listing_id: str
    gpu_count: int = Field(gt=0, le=2_147_483_647)
    duration_seconds: int = Field(gt=0, le=2_147_483_647)
    idempotency_key: str = Field(min_length=8, max_length=128, pattern=r"^[\x21-\x7e]+$")


class WalletPaymentConfirmationRequest(WalletPaymentIntentRequest):
    escrow_id: str
    fund_transaction_hash: str


@dataclass(frozen=True, slots=True)
class _PendingPayment:
    principal_id: UUID
    binding: CurrentBinding
    request: WalletPaymentIntentRequest
    quote: Quote
    calldata: str


class AnvilProfileUnavailable(RuntimeError):
    pass


def _address_bytes(value: str) -> bytes:
    if _ADDRESS.fullmatch(value) is None:
        raise AnvilProfileUnavailable
    return bytes.fromhex(value[2:])


def _rpc(profile: DisposableWalletPaymentProfile, method: str, params: list[object]) -> Any:
    try:
        response = httpx.post(
            profile.rpc_url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=httpx.Timeout(3.0, connect=1.0),
        )
        response.raise_for_status()
        result = response.json()
        if type(result) is not dict or result.get("jsonrpc") != "2.0" or result.get("id") != 1 or "error" in result:
            raise AnvilProfileUnavailable
        return result.get("result")
    except (httpx.HTTPError, ValueError, TypeError):
        raise AnvilProfileUnavailable from None


def _call(profile: DisposableWalletPaymentProfile, contract: str, data: str) -> bytes:
    result = _rpc(profile, "eth_call", [{"to": contract, "data": data}, "latest"])
    if type(result) is not str or _HEX.fullmatch(result) is None:
        raise AnvilProfileUnavailable
    return bytes.fromhex(result[2:])


def _word(value: bytes) -> str:
    return value.hex().rjust(64, "0")


def _hex_word(result: bytes, index: int) -> bytes:
    start = index * 32
    end = start + 32
    if len(result) < end:
        raise AnvilProfileUnavailable
    return result[start:end]


def _verify_deployment(profile: DisposableWalletPaymentProfile) -> tuple[bytes, int]:
    chain_id = _rpc(profile, "eth_chainId", [])
    if type(chain_id) is not str or int(chain_id, 16) != profile.chain_id:
        raise AnvilProfileUnavailable
    deployment_selector = "0x" + transaction_hash(b"deploymentId()")[:4].hex()
    token = profile.token
    registry = profile.registry
    escrow = profile.escrow
    for address in (token, registry, escrow):
        code = _rpc(profile, "eth_getCode", [address, "latest"])
        if type(code) is not str or _HEX.fullmatch(code) is None or code == "0x":
            raise AnvilProfileUnavailable
        observed_id = _call(profile, address, deployment_selector)
        if observed_id != bytes.fromhex(profile.deployment_id[2:]):
            raise AnvilProfileUnavailable

    token_selector = "0x" + transaction_hash(b"token()")[:4].hex()
    registry_selector = "0x" + transaction_hash(b"registry()")[:4].hex()
    if _call(profile, escrow, token_selector)[-20:] != _address_bytes(token):
        raise AnvilProfileUnavailable
    if _call(profile, escrow, registry_selector)[-20:] != _address_bytes(registry):
        raise AnvilProfileUnavailable

    get_provider_selector = "0x" + transaction_hash(b"getProvider(bytes32)")[:4].hex()
    provider = _call(profile, registry, get_provider_selector + profile.provider_ref[2:])
    payee_word = _hex_word(provider, 0)
    if payee_word[:12] != bytes(12):
        raise AnvilProfileUnavailable
    payee = payee_word[12:]
    version = int.from_bytes(_hex_word(provider, 1), "big")
    active_raw = int.from_bytes(_hex_word(provider, 2), "big")
    if not any(payee) or version < 1 or active_raw != 1:
        raise AnvilProfileUnavailable

    has_role_selector = "0x" + transaction_hash(b"hasRole(bytes32,address)")[:4].hex()
    for role_name, contract, holder in (
        (b"QUOTE_SIGNER_ROLE()", escrow, profile.quote_signer),
        (b"BINDER_ROLE()", escrow, profile.binder),
        (b"SETTLEMENT_ROLE()", escrow, profile.settlement),
        (b"FAUCET_MINTER_ROLE()", token, profile.faucet_minter),
    ):
        role_selector = "0x" + transaction_hash(role_name)[:4].hex()
        role = _call(profile, contract, role_selector)
        if len(role) != 32:
            raise AnvilProfileUnavailable
        has_role = _call(profile, contract, has_role_selector + role.hex() + _word(_address_bytes(holder)))
        if len(has_role) != 32 or int.from_bytes(has_role, "big") != 1:
            raise AnvilProfileUnavailable

    return payee, version


def _pending_block_timestamp(profile: DisposableWalletPaymentProfile) -> int:
    # Anvil's latest mined block can be older than the quote TTL after an idle period.
    block = _rpc(profile, "eth_getBlockByNumber", ["pending", False])
    timestamp = block.get("timestamp") if isinstance(block, dict) else None
    if not isinstance(timestamp, str) or _QUANTITY.fullmatch(timestamp) is None:
        raise AnvilProfileUnavailable
    return int(timestamp, 16)


def _verify_funding(profile: DisposableWalletPaymentProfile, pending: _PendingPayment, tx_hash: str) -> None:
    if _BYTES32.fullmatch(tx_hash) is None:
        raise HTTPException(status_code=422, detail="Invalid local transaction hash")
    transaction = _rpc(profile, "eth_getTransactionByHash", [tx_hash])
    receipt = _rpc(profile, "eth_getTransactionReceipt", [tx_hash])
    if type(transaction) is not dict or type(receipt) is not dict or receipt.get("status") != "0x1":
        raise HTTPException(status_code=409, detail="The local payment is not confirmed")
    if (
        transaction.get("from", "").lower() != "0x" + pending.quote.payer.hex()
        or transaction.get("to", "").lower() != profile.escrow.lower()
        or transaction.get("input", "").lower() != pending.calldata.lower()
    ):
        raise HTTPException(status_code=409, detail="The confirmed transaction does not match this quote")

    get_escrow = "0x" + transaction_hash(b"getEscrow(bytes32)")[:4].hex() + pending.quote.escrow_id.hex()
    state = _call(profile, profile.escrow, get_escrow)
    if len(state) < 7 * 32:
        raise AnvilProfileUnavailable
    state_code = int.from_bytes(_hex_word(state, 0), "big")
    payer = _hex_word(state, 1)[12:]
    payee = _hex_word(state, 2)[12:]
    amount = int.from_bytes(_hex_word(state, 3), "big")
    provider_ref = _hex_word(state, 5)
    provider_version = int.from_bytes(_hex_word(state, 6), "big")
    if (
        state_code not in (1, 2)
        or payer != pending.quote.payer
        or payee != pending.quote.payee
        or amount != pending.quote.amount
        or provider_ref != pending.quote.provider_ref
        or provider_version != pending.quote.provider_version
    ):
        raise HTTPException(status_code=409, detail="The local escrow does not match this payment")


def _read_bound_payment(
    *, profile: DisposableWalletPaymentProfile, escrow_id: str, job_id: UUID,
    gpu_count: int, duration_seconds: int,
) -> WalletPaymentStatusResponse:
    if _BYTES32.fullmatch(escrow_id) is None:
        raise HTTPException(status_code=422, detail="Invalid escrow identifier")
    raw_id = bytes.fromhex(escrow_id[2:])
    deployment = DeploymentKey(profile.chain_id, _address_bytes(profile.escrow), bytes.fromhex(profile.deployment_id[2:]))
    action_id = transaction_hash(b"FOXISM:LOCAL-TEST:JOB-BIND:" + raw_id + job_id.bytes)
    action_digest_selector = "0x" + transaction_hash(b"actionDigestOf(bytes32)")[:4].hex()
    stored_digest = _call(profile, profile.escrow, action_digest_selector + action_id.hex())
    expected_digest = bind_action(deployment, raw_id, action_id, job_id).expected_digest
    # Only a missing binding can belong to the previous local deployment.
    # A conflicting digest or unavailable RPC must still fail closed.
    if stored_digest == bytes(32) and profile.previous_payment is not None:
        return _read_bound_payment(
            profile=profile.previous_payment, escrow_id=escrow_id, job_id=job_id,
            gpu_count=gpu_count, duration_seconds=duration_seconds,
        )
    if stored_digest != expected_digest:
        raise HTTPException(status_code=404, detail="No verified local escrow is bound to this Job")

    selector = "0x" + transaction_hash(b"getEscrow(bytes32)")[:4].hex() + raw_id.hex()
    state = _call(profile, profile.escrow, selector)
    if len(state) < 7 * 32:
        raise AnvilProfileUnavailable
    state_code = int.from_bytes(_hex_word(state, 0), "big")
    payer = _hex_word(state, 1)[12:]
    payee = _hex_word(state, 2)[12:]
    amount = int.from_bytes(_hex_word(state, 3), "big")
    provider_ref = _hex_word(state, 5)
    provider_version = int.from_bytes(_hex_word(state, 6), "big")
    expected_amount = max(1, (
        profile.amount_per_gpu_minute_base_units * gpu_count * duration_seconds + 59
    ) // 60)
    expected_payee, expected_version = _verify_deployment(profile)
    if (
        state_code not in (2, 3, 4)
        or not any(payer)
        or not any(payee)
        or amount != expected_amount
        or provider_ref != bytes.fromhex(profile.provider_ref[2:])
        or provider_version != expected_version
        or payee != expected_payee
    ):
        raise HTTPException(status_code=409, detail="The local payment is not bound to a Job")
    return WalletPaymentStatusResponse(
        job_id=str(job_id),
        escrow_id=escrow_id.lower(),
        escrow_state={2: "BOUND", 3: "PAID", 4: "REFUNDED"}[state_code],
        amount_base_units=str(amount),
        payer="0x" + payer.hex(),
        payee="0x" + payee.hex(),
    )


def _read_payment_chain_status(
    profile: DisposableWalletPaymentProfile,
    binding: CurrentBinding,
    tx_hash: str | None,
) -> WalletPaymentChainStatusResponse:
    payer = "0x" + binding.address.hex()
    if _rpc(profile, "eth_chainId", []) != hex(profile.chain_id):
        raise AnvilProfileUnavailable
    latest = _rpc(profile, "eth_getTransactionCount", [payer, "latest"])
    pending = _rpc(profile, "eth_getTransactionCount", [payer, "pending"])
    if (
        not isinstance(latest, str) or _QUANTITY.fullmatch(latest) is None
        or not isinstance(pending, str) or _QUANTITY.fullmatch(pending) is None
        or int(pending, 16) < int(latest, 16)
    ):
        raise AnvilProfileUnavailable
    result = WalletPaymentChainStatusResponse(payer=payer, latest_nonce=latest, pending_nonce=pending)
    if tx_hash is None:
        balance = _call(profile, profile.token, "0x70a08231" + _word(binding.address))
        if len(balance) != 32:
            raise AnvilProfileUnavailable
        result.balance_base_units = str(int.from_bytes(balance, "big"))
        return result

    receipt = _rpc(profile, "eth_getTransactionReceipt", [tx_hash])
    transaction = receipt if receipt is not None else _rpc(profile, "eth_getTransactionByHash", [tx_hash])
    if transaction is None:
        return result
    if not isinstance(transaction, dict):
        raise AnvilProfileUnavailable
    sender, recipient = transaction.get("from"), transaction.get("to")
    if (
        not isinstance(sender, str) or sender.lower() != payer
        or not isinstance(recipient, str) or recipient.lower() not in {profile.token.lower(), profile.escrow.lower()}
    ):
        # Reflect only this client's payment transactions on the configured contracts.
        return result
    if receipt is not None:
        status = transaction.get("status")
        if transaction.get("transactionHash") != tx_hash or status not in ("0x1", "0x0"):
            raise AnvilProfileUnavailable
        result.transaction_state = "confirmed" if status == "0x1" else "reverted"
    elif transaction.get("blockNumber") is None:
        nonce = transaction.get("nonce")
        if transaction.get("hash") != tx_hash or not isinstance(nonce, str) or _QUANTITY.fullmatch(nonce) is None:
            raise AnvilProfileUnavailable
        result.transaction_state = "pending"
        result.transaction_nonce = nonce
    return result


def _claim_local_tokens(
    *, profile: DisposableWalletPaymentProfile, wallet_store: WalletStore, principal: AuthenticatedPrincipal
) -> WalletFaucetResponse:
    if type(principal) is not AuthenticatedPrincipal or principal.status != "ACTIVE" or principal.role != "CLIENT":
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        binding = wallet_store.read_binding(principal.user_id, profile.chain_id)
    except (WalletStoreUnavailable, CommitOutcomeUnknown):
        raise HTTPException(status_code=503, detail="Wallet binding is unavailable") from None
    if type(binding) is not CurrentBinding:
        raise HTTPException(status_code=409, detail="An active local wallet binding is required")

    try:
        _verify_deployment(profile)
        block_number = _rpc(profile, "eth_blockNumber", [])
        block = _rpc(profile, "eth_getBlockByNumber", [block_number, False])
        if type(block) is not dict or type(block.get("timestamp")) is not str:
            raise AnvilProfileUnavailable
        timestamp = int(block["timestamp"], 16)
        epoch = timestamp // 86_400
        claim_id = transaction_hash(b"FOXISM:LOCAL-TEST:FAUCET:" + principal.user_id.bytes + epoch.to_bytes(8, "big"))
        claim_hex = "0x" + claim_id.hex()
        minted_selector = "0x" + transaction_hash(b"isClaimMinted(bytes32)")[:4].hex()
        minted = _call(profile, profile.token, minted_selector + claim_id.hex())
        if len(minted) != 32:
            raise AnvilProfileUnavailable
        already_claimed = int.from_bytes(minted, "big") == 1
        if not already_claimed:
            expires_at = min(timestamp + 600, (epoch + 1) * 86_400)
            calldata = (
                "0x" + transaction_hash(b"mintClaim(bytes32,address,uint64,uint64)")[:4].hex()
                + claim_id.hex()
                + _word(_address_bytes("0x" + binding.address.hex()))
                + _word(epoch.to_bytes(32, "big"))
                + _word(expires_at.to_bytes(32, "big"))
            )
            tx_hash = _rpc(profile, "eth_sendTransaction", [{
                "from": profile.faucet_minter, "to": profile.token, "data": calldata,
            }])
            if type(tx_hash) is not str or _BYTES32.fullmatch(tx_hash) is None:
                raise HTTPException(status_code=503, detail="Local token claim is unconfirmed")
            receipt = None
            for _ in range(80):
                receipt = _rpc(profile, "eth_getTransactionReceipt", [tx_hash])
                if receipt is not None:
                    break
                time.sleep(0.05)
            if type(receipt) is not dict or receipt.get("status") != "0x1":
                raise HTTPException(status_code=503, detail="Local token claim did not succeed")
            minted = _call(profile, profile.token, minted_selector + claim_id.hex())
            if len(minted) != 32 or int.from_bytes(minted, "big") != 1:
                raise HTTPException(status_code=503, detail="Local token claim could not be verified")
        amount = _call(profile, profile.token, "0x" + transaction_hash(b"claimAmount()")[:4].hex())
        if len(amount) != 32 or int.from_bytes(amount, "big") < 1:
            raise AnvilProfileUnavailable
        return WalletFaucetResponse(
            chain_id=profile.chain_id,
            recipient="0x" + binding.address.hex(),
            amount_base_units=str(int.from_bytes(amount, "big")),
            claim_id=claim_hex,
            already_claimed=already_claimed,
        )
    except HTTPException:
        raise
    except (AnvilProfileUnavailable, ValueError, TypeError, OverflowError):
        raise HTTPException(status_code=503, detail="The disposable Anvil profile is unavailable") from None


def _ensure_bound(profile: DisposableWalletPaymentProfile, pending: _PendingPayment, job_id: UUID) -> None:
    deployment = DeploymentKey(profile.chain_id, _address_bytes(profile.escrow), bytes.fromhex(profile.deployment_id[2:]))
    action_id = transaction_hash(b"FOXISM:LOCAL-TEST:JOB-BIND:" + pending.quote.escrow_id + job_id.bytes)
    action = bind_action(deployment, pending.quote.escrow_id, action_id, job_id)
    selector = "0x" + transaction_hash(b"actionDigestOf(bytes32)")[:4].hex()
    stored = _call(profile, profile.escrow, selector + action_id.hex())
    if stored != bytes(32) and stored != action.expected_digest:
        raise HTTPException(status_code=409, detail="The escrow action is already used by different terms")
    if stored == bytes(32):
        tx_hash = _rpc(profile, "eth_sendTransaction", [{
            "from": profile.binder,
            "to": profile.escrow,
            "data": "0x" + action.calldata.hex(),
        }])
        if type(tx_hash) is not str or _BYTES32.fullmatch(tx_hash) is None:
            raise HTTPException(status_code=503, detail="Local escrow binding transaction is unconfirmed")
        receipt = None
        for _ in range(80):
            receipt = _rpc(profile, "eth_getTransactionReceipt", [tx_hash])
            if receipt is not None:
                break
            time.sleep(0.05)
        if type(receipt) is not dict or receipt.get("status") != "0x1":
            raise HTTPException(status_code=503, detail="Local escrow binding did not succeed")
        # Read back the authoritative action digest. A returned transaction hash alone is not proof of binding.
        stored = _call(profile, profile.escrow, selector + action_id.hex())
        if stored != action.expected_digest:
            raise HTTPException(status_code=503, detail="Local escrow binding could not be confirmed")


def _issue_quote(
    *, profile: DisposableWalletPaymentProfile, wallet_store: WalletStore, principal: AuthenticatedPrincipal,
    request: WalletPaymentIntentRequest,
) -> tuple[WalletPaymentQuoteResponse, Quote, CurrentBinding]:
    if (
        type(principal) is not AuthenticatedPrincipal
        or principal.status != "ACTIVE"
        or principal.role != "CLIENT"
    ):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        listing_id = UUID(request.listing_id)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Invalid Listing identifier") from None
    if listing_id.version != 4 or str(listing_id) != request.listing_id:
        raise HTTPException(status_code=422, detail="Invalid Listing identifier")
    try:
        binding = wallet_store.read_binding(principal.user_id, profile.chain_id)
    except (WalletStoreUnavailable, CommitOutcomeUnknown):
        raise HTTPException(status_code=503, detail="Dependency unavailable") from None
    if type(binding) is not CurrentBinding:
        raise HTTPException(status_code=409, detail="An active local wallet binding is required")

    try:
        payee, provider_version = _verify_deployment(profile)
        deployment = DeploymentKey(profile.chain_id, _address_bytes(profile.escrow), bytes.fromhex(profile.deployment_id[2:]))
        quote = Quote(
            escrow_id=secrets.token_bytes(32),
            payer=binding.address,
            payee=payee,
            amount=max(1, (
                profile.amount_per_gpu_minute_base_units * request.gpu_count * request.duration_seconds + 59
            ) // 60),
            expires_at=_pending_block_timestamp(profile) + profile.quote_ttl_seconds,
            provider_ref=bytes.fromhex(profile.provider_ref[2:]),
            provider_version=provider_version,
            deployment_id=deployment.deployment_id,
        )
        typed = quote_typed_data(deployment, quote)
        signature = _rpc(
            profile,
            "eth_signTypedData_v4",
            [profile.quote_signer, json.dumps(typed, separators=(",", ":"))],
        )
        if type(signature) is not str or _HEX.fullmatch(signature) is None or len(signature) != 132:
            raise AnvilProfileUnavailable
        calldata = fund_calldata(quote, bytes.fromhex(signature[2:]))

        # Re-read after chain validation and signature; a concurrent wallet rebind invalidates this quote.
        current = wallet_store.read_binding(principal.user_id, profile.chain_id)
        if current != binding:
            raise HTTPException(status_code=409, detail="The linked wallet changed; verify it and retry")
        response = WalletPaymentQuoteResponse(
            chain_id=profile.chain_id,
            payer="0x" + quote.payer.hex(),
            token_contract=profile.token,
            escrow_contract=profile.escrow,
            amount_base_units=str(quote.amount),
            escrow_id="0x" + quote.escrow_id.hex(),
            provider_ref="0x" + quote.provider_ref.hex(),
            provider_version=quote.provider_version,
            payee="0x" + quote.payee.hex(),
            expires_at=quote.expires_at,
            fund_calldata="0x" + calldata.hex(),
        )
        return response, quote, binding
    except HTTPException:
        raise
    except AnvilProfileUnavailable:
        raise HTTPException(status_code=503, detail="The disposable Anvil profile is unavailable") from None
    except (ValueError, TypeError, OverflowError) as exc:
        logger.error("disposable_wallet_quote_failed", extra={"exception_type": type(exc).__name__})
        raise HTTPException(status_code=503, detail="The disposable Anvil profile is unavailable") from None


def create_disposable_wallet_payment_router(
    *, profile: DisposableWalletPaymentProfile, wallet_store: WalletStore, principal_provider: PrincipalProvider,
    submit_service: JobSubmitService, jobs_read_service,
) -> APIRouter:
    router = APIRouter(prefix="/api/test-profile/wallet-payment", tags=["local Anvil wallet payment"])
    pending: dict[str, _PendingPayment] = {}
    pending_lock = Lock()

    @router.post("/quote", response_model=WalletPaymentQuoteResponse)
    async def issue_payment_quote(
        request: WalletPaymentIntentRequest,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> WalletPaymentQuoteResponse:
        response, quote, binding = await run_in_threadpool(
            _issue_quote, profile=profile, wallet_store=wallet_store, principal=principal, request=request
        )
        with pending_lock:
            pending[response.escrow_id] = _PendingPayment(principal.user_id, binding, request, quote, response.fund_calldata)
            if len(pending) > 256:
                pending.pop(next(iter(pending)))
        return response

    @router.get("/chain-status", response_model=WalletPaymentChainStatusResponse)
    async def read_payment_chain_status(
        tx_hash: str | None = None,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> WalletPaymentChainStatusResponse:
        if type(principal) is not AuthenticatedPrincipal or principal.role != "CLIENT" or principal.status != "ACTIVE":
            raise HTTPException(status_code=403, detail="Forbidden")
        if tx_hash is not None and _BYTES32.fullmatch(tx_hash) is None:
            raise HTTPException(status_code=422, detail="Invalid transaction hash")
        try:
            binding = await run_in_threadpool(wallet_store.read_binding, principal.user_id, profile.chain_id)
        except (WalletStoreUnavailable, CommitOutcomeUnknown):
            raise HTTPException(status_code=503, detail="Wallet binding is unavailable") from None
        if type(binding) is not CurrentBinding:
            raise HTTPException(status_code=409, detail="An active local wallet binding is required")
        try:
            return await run_in_threadpool(_read_payment_chain_status, profile, binding, tx_hash and tx_hash.lower())
        except AnvilProfileUnavailable:
            raise HTTPException(status_code=503, detail="The disposable Anvil profile is unavailable") from None

    @router.post("/faucet", response_model=WalletFaucetResponse)
    async def claim_local_tokens(
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> WalletFaucetResponse:
        return await run_in_threadpool(
            _claim_local_tokens, profile=profile, wallet_store=wallet_store, principal=principal
        )

    @router.post("/submit")
    async def submit_paid_job(
        request: WalletPaymentConfirmationRequest,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> dict[str, object]:
        if principal.role != "CLIENT" or principal.status != "ACTIVE":
            raise HTTPException(status_code=403, detail="Forbidden")
        if _BYTES32.fullmatch(request.escrow_id) is None:
            raise HTTPException(status_code=422, detail="Invalid escrow identifier")
        with pending_lock:
            payment = pending.get(request.escrow_id.lower())
        if payment is None or payment.principal_id != principal.user_id:
            raise HTTPException(status_code=409, detail="A fresh local payment quote is required")
        if (
            payment.request.listing_id != request.listing_id
            or payment.request.gpu_count != request.gpu_count
            or payment.request.duration_seconds != request.duration_seconds
            or payment.request.idempotency_key != request.idempotency_key
        ):
            raise HTTPException(status_code=409, detail="The payment quote does not match this Job")
        try:
            binding = wallet_store.read_binding(principal.user_id, profile.chain_id)
        except (WalletStoreUnavailable, CommitOutcomeUnknown):
            raise HTTPException(status_code=503, detail="Wallet binding is unavailable") from None
        if binding != payment.binding:
            raise HTTPException(status_code=409, detail="The linked wallet changed; verify it and retry")

        await run_in_threadpool(_verify_funding, profile, payment, request.fund_transaction_hash)
        try:
            submission = await run_in_threadpool(
                submit_service.submit,
                principal=principal,
                idempotency_key=request.idempotency_key,
                request=SubmitJobRequest(
                    listing_id=request.listing_id,
                    gpu_count=request.gpu_count,
                    duration_seconds=request.duration_seconds,
                ),
                correlation_id=uuid4(),
            )
        except Exception as exc:
            logger.warning("local_wallet_paid_job_submit_failed", extra={"exception_type": type(exc).__name__})
            raise HTTPException(status_code=503, detail="The paid local Job could not be confirmed") from None
        await run_in_threadpool(_ensure_bound, profile, payment, submission.job.id)
        with pending_lock:
            pending.pop(request.escrow_id.lower(), None)
        from gpu_marketplace.jobs.projections import project_job

        return project_job(submission.job, principal=principal).model_dump(mode="json")

    @router.get("/jobs/{job_id}", response_model=WalletPaymentStatusResponse)
    async def read_paid_job(
        job_id: str,
        escrow_id: str,
        principal: AuthenticatedPrincipal = Depends(principal_provider),  # noqa: B008
    ) -> WalletPaymentStatusResponse:
        if type(principal) is not AuthenticatedPrincipal or principal.role != "CLIENT" or principal.status != "ACTIVE":
            raise HTTPException(status_code=403, detail="Forbidden")
        try:
            parsed_job_id = UUID(job_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=404, detail="Job not found") from None
        if parsed_job_id.version != 4 or str(parsed_job_id) != job_id:
            raise HTTPException(status_code=404, detail="Job not found")
        try:
            job = await run_in_threadpool(jobs_read_service.get_job, principal=principal, job_id=parsed_job_id)
        except JobNotFound:
            raise HTTPException(status_code=404, detail="Job not found") from None
        except DependencyUnavailable:
            raise HTTPException(status_code=503, detail="Job state is unavailable") from None
        try:
            binding = await run_in_threadpool(wallet_store.read_binding, principal.user_id, profile.chain_id)
        except (WalletStoreUnavailable, CommitOutcomeUnknown):
            raise HTTPException(status_code=503, detail="Wallet binding is unavailable") from None
        if type(binding) is not CurrentBinding:
            raise HTTPException(status_code=409, detail="An active local wallet binding is required")
        try:
            result = await run_in_threadpool(
                _read_bound_payment,
                profile=profile,
                escrow_id=escrow_id,
                job_id=parsed_job_id,
                gpu_count=job.gpu_count,
                duration_seconds=job.duration_seconds,
            )
        except AnvilProfileUnavailable:
            raise HTTPException(status_code=503, detail="The disposable Anvil profile is unavailable") from None
        if result.payer.lower() != "0x" + binding.address.hex():
            raise HTTPException(status_code=404, detail="Job not found")
        return result

    return router
