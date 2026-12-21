"""C-PREFLIGHT (W59): rehearsal of the custody rotation and revocation runbook against the REAL contracts on a disposable Anvil.

Test only, and a REHEARSAL: it exercises section 4 of ``docs/development/handoffs/phase3/TV3_D3_CUSTODY_ROLE_MATRIX.md``
on a throw-away chain 31337 so TV1 can accept the runbook (DEC-P3-TV3-CUSTODY-SBOM-READER-04 D3 items 7 and 8). It is NOT a
real chain operation: no Sepolia or public chain, no real key, no release manifest and no production parameter.

It reuses the disposable-Anvil harness of ``test_builders_anvil_native`` (the exact ``ComputeToken``, ``GPURegistry``,
``JobEscrow`` and ``ResultAnchor`` artifacts from ``contracts/out`` with the pinned ``deploymentId``; every role holder
is a fresh random in-memory test key of the run) and the quote helpers of ``test_fund_anvil_native``. No PostgreSQL is
used, so the shared NOT_RUN gate of those two files applies: ``GPU_MARKETPLACE_ANVIL_BINARY`` plus ``forge build``.

What is SIMULATED, and how it differs from the runbook:

* Governance is ONE impersonated address of the node (``anvil_impersonateAccount``). The decision (D3 item 1) is a 2-of-3
  multisig; no multisig, no quorum and no second signer is rehearsed here. It stays NOT_RUN.
* The admin-transfer delay is the harness value of 1 second, moved with ``evm_setNextBlockTimestamp`` and
  ``evm_increaseTime``. The 48 hour value is a release PROPOSAL (D3 item 4); the real delay is NOT rehearsed and no
  production value is chosen here (PENDING_PARAMS stays pending).
* One node, automine, no reorg and no second observer. Keys are random test keys held only in memory and never written.
  Custody (generation, storage, backup, access control) is not rehearsed at all.
* "Drain" is modelled by the sender's nonce: the latest and the pending transaction count of the old key are equal, so
  no send is in flight. The backend nonce lane that owns that in production is not part of this test.
* A refusal is checked with the contract's own custom error (dry run, and the mined transaction's revert output from
  ``debug_traceTransaction``), then a read-back shows that nothing changed.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

from dataclasses import dataclass
from uuid import uuid4

import pytest
from test_builders_anvil_native import (  # noqa: F401 - the chain fixture
    _ENABLED,
    _STATE,
    _UNAUTHORIZED,
    ETHER,
    NOT_RUN_REASON,
    Chain,
    Key,
    _bound,
    address_word,
    chain,
    random_id,
    role,
    selector,
    topic,
    word,
)
from test_fund_anvil_native import approve, quote_of, refuse, signature_of

from gpu_marketplace.chain_relay.bind import bind_action
from gpu_marketplace.chain_relay.fund import fund_calldata
from gpu_marketplace.chain_relay.settle import settle_action
from gpu_marketplace.settlement.policy import Decision

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

ESCROW_AMOUNT = 10 * ETHER  # test value; the payer's faucet credit of the harness is 100 ETHER
CONTRACT_NAMES = ("ComputeToken", "GPURegistry", "JobEscrow", "ResultAnchor")
DEFAULT_ADMIN_ROLE = bytes(32)
ZERO_ADDRESS = bytes(20)
DELAY_SECONDS = 1  # the harness admin-transfer delay; NOT the proposed 48 hours
_ROLE_GRANTED = topic("RoleGranted(bytes32,address,address)")
_ROLE_REVOKED = topic("RoleRevoked(bytes32,address,address)")
_FUNDING_PAUSED = topic("FundingPaused(address)")
_FUNDING_RESUMED = topic("FundingResumed(address)")
_ADMIN_TRANSFER_SCHEDULED = topic("DefaultAdminTransferScheduled(address,uint48)")
_SERVICE_ROLES = {
    "ComputeToken": ("FAUCET_MINTER_ROLE",),
    "GPURegistry": ("REGISTRAR_ROLE",),
    "JobEscrow": ("QUOTE_SIGNER_ROLE", "BINDER_ROLE", "SETTLEMENT_ROLE", "PAUSER_ROLE"),
    "ResultAnchor": ("ANCHOR_PUBLISHER_ROLE",),
}
_SELECTOR_ERROR = {
    name: selector(f"{name}()") for name in ("QuoteSignerRetired", "FundingIsPaused", "InvalidQuoteSignature")
}
_ENFORCED_DELAY = selector("AccessControlEnforcedDefaultAdminDelay(uint48)")
_INVALID_ADMIN = selector("AccessControlInvalidDefaultAdmin(address)")

# --- small helpers: sends, refusals with the contract's own error, read-backs ----------------------------------------------


def fresh_key(chain: Chain) -> Key:
    """A new random test key with gas money: the replacement holder or the new admin. Never reuses an address."""
    key = Key()
    chain.rpc("anvil_setBalance", "0x" + key.address.hex(), hex(100 * ETHER))
    return key


def unauthorized(account: bytes, role_id: bytes) -> bytes:
    return _UNAUTHORIZED + address_word(account) + role_id


def revert_output(chain: Chain, receipt: dict) -> bytes:
    """The revert data of a mined, failed transaction (the contract's own custom error), from the call tracer."""
    assert receipt["status"] == "0x0"
    trace = chain.rpc("debug_traceTransaction", receipt["transactionHash"], {"tracer": "callTracer"})
    assert trace.get("error"), trace
    output = trace.get("output") or "0x"
    return bytes.fromhex(output[2:])


def governed_send(chain: Chain, contract: str, data: bytes, *, at: int | None = None) -> dict:
    """The (single, impersonated) governance account sends; the receipt may carry status 0x0. ``at`` pins block time."""
    if at is not None:
        chain.rpc("evm_setNextBlockTimestamp", hex(at))
    sent = chain.rpc(
        "eth_sendTransaction",
        {
            "from": "0x" + chain.governance.hex(),
            "to": "0x" + chain.addresses[contract].hex(),
            "data": "0x" + data.hex(),
            "gas": hex(500_000),
        },
    )
    return chain.rpc.receipt(sent)


def key_send(chain: Chain, key: Key, contract: str, data: bytes, *, at: int | None = None) -> dict:
    if at is not None:
        chain.rpc("evm_setNextBlockTimestamp", hex(at))
    return chain.send(key, chain.addresses[contract], data)


def refused_by_key(chain: Chain, key: Key, contract: str, data: bytes, error: bytes) -> None:
    """``key`` is refused with exactly ``error`` on a dry run and as a mined transaction; the caller reads state back."""
    to = chain.addresses[contract]
    assert chain.reverts_with(to, data, key.address) == error
    receipt = chain.send(key, to, data)
    assert revert_output(chain, receipt) == error


def refused_by_governance(chain: Chain, contract: str, data: bytes, error: bytes) -> None:
    to = chain.addresses[contract]
    assert chain.reverts_with(to, data, chain.governance) == error
    assert revert_output(chain, governed_send(chain, contract, data)) == error


def grant(chain: Chain, contract: str, role_name: str, holder: bytes) -> dict:
    data = selector("grantRole(bytes32,address)") + role(role_name) + address_word(holder)
    receipt = governed_send(chain, contract, data)
    assert receipt["status"] == "0x1"
    events = [e for e in receipt["logs"] if e["topics"][0] == _ROLE_GRANTED]
    assert len(events) == 1 and len(receipt["logs"]) == 1  # exactly the intended RoleGranted and nothing else
    assert events[0]["topics"][1:] == [
        "0x" + role(role_name).hex(),
        "0x" + address_word(holder).hex(),
        "0x" + address_word(chain.governance).hex(),
    ]
    return receipt


def revoke(chain: Chain, contract: str, role_name: str, holder: bytes) -> dict:
    data = selector("revokeRole(bytes32,address)") + role(role_name) + address_word(holder)
    receipt = governed_send(chain, contract, data)
    assert receipt["status"] == "0x1"
    events = [e for e in receipt["logs"] if e["topics"][0] == _ROLE_REVOKED]
    assert len(events) == 1 and len(receipt["logs"]) == 1
    assert events[0]["topics"][1:] == [
        "0x" + role(role_name).hex(),
        "0x" + address_word(holder).hex(),
        "0x" + address_word(chain.governance).hex(),
    ]
    return receipt


def holders_of(chain: Chain, contract: str, role_name: str, extra: dict[str, Key] | None = None) -> list[str]:
    """Labels of every known account that holds ``role_name`` now (a role cannot be listed on chain; the operator's
    known set is all that a ``hasRole`` sweep can check, as section 4.5 of the runbook says)."""
    known = {**chain.keys, **(extra or {})}
    return sorted(label for label, key in known.items() if chain.has_role(contract, role_name, key.address))


def lane_drained(chain: Chain, key: Key) -> bool:
    """No send in flight: the latest and the pending transaction count of the lane's key are equal."""
    holder = "0x" + key.address.hex()
    return chain.rpc("eth_getTransactionCount", holder, "latest") == chain.rpc(
        "eth_getTransactionCount", holder, "pending"
    )


def escrow_totals(chain: Chain) -> tuple[int, int, int, int]:
    return (
        chain.balance_of(chain.keys["payer"].address),
        chain.balance_of(chain.keys["payee"].address),
        chain.balance_of(chain.addresses["JobEscrow"]),
        chain.total_held(),
    )


class RotationPlanError(Exception):
    """The rotation plan is refused before any transaction is sent (the documented check of runbook 4.2)."""


def plan_quote_signer_rotation(chain: Chain, candidate: bytes, retired_ledger: set[bytes]) -> None:
    """The check an operator runs on a candidate QUOTE_SIGNER address before ``grantRole``: it must be FRESH.

    Refused: an address that already holds the role, that the contract retired, or that the operator's own ledger
    (the manifest ``quoteSigners`` list) names as retired. The contract would refuse a retired address too
    (``QuoteSignerRetired``); this check makes the procedure refuse first, so the grant is never attempted.
    """
    if chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", candidate):
        raise RotationPlanError("candidate already holds QUOTE_SIGNER_ROLE")
    retired = chain.call(
        chain.addresses["JobEscrow"], selector("isRetiredQuoteSigner(address)") + address_word(candidate)
    )
    if int.from_bytes(retired, "big") or candidate in retired_ledger:
        raise RotationPlanError("candidate is a retired quote signer; a fresh address is required")


# --- 1) planned rotation of a relay lane: BINDER and SETTLEMENT ------------------------------------------------------------


def test_01_binder_planned_rotation_has_no_dual_active_signing_and_refuses_the_old_key(chain: Chain) -> None:
    escrow = chain.addresses["JobEscrow"]
    old = chain.keys["binder"]
    first, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    second, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    third, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    # normal operation with the old key, then the lane is quiet: drain, and nothing is pending
    done_old = chain.send_ok(old, escrow, bind_action(chain.escrow, first, random_id(), uuid4()).calldata)
    assert chain.escrow_state(first) == _STATE["BOUND"]
    assert lane_drained(chain, old)
    # grant the new holder, verify with hasRole; the overlap exists on chain only, nobody signs with the new key yet
    new = fresh_key(chain)
    assert chain.nonce_of(new.address) == 0
    grant(chain, "JobEscrow", "BINDER_ROLE", new.address)
    assert chain.has_role("JobEscrow", "BINDER_ROLE", new.address) and chain.has_role(
        "JobEscrow", "BINDER_ROLE", old.address
    )
    assert holders_of(chain, "JobEscrow", "BINDER_ROLE", {"new": new}) == ["binder", "new"]
    assert chain.nonce_of(new.address) == 0  # still no send of the new key
    # switch: from now on only the new key signs; one real call succeeds
    nonce_old_at_switch = chain.nonce_of(old.address)
    done_new = chain.send_ok(new, escrow, bind_action(chain.escrow, second, random_id(), uuid4()).calldata)
    assert chain.escrow_state(second) == _STATE["BOUND"]
    # revoke the old holder last, then verify
    revoke(chain, "JobEscrow", "BINDER_ROLE", old.address)
    assert not chain.has_role("JobEscrow", "BINDER_ROLE", old.address) and chain.has_role(
        "JobEscrow", "BINDER_ROLE", new.address
    )
    assert holders_of(chain, "JobEscrow", "BINDER_ROLE", {"new": new}) == ["new"]
    assert chain.nonce_of(old.address) == nonce_old_at_switch  # the old key signed nothing after the switch
    assert int(done_old["blockNumber"], 16) < int(done_new["blockNumber"], 16)  # never interleaved
    # the old key's next call is refused with the contract's own error, and nothing moved
    before = escrow_totals(chain)
    action = bind_action(chain.escrow, third, random_id(), uuid4())
    refused_by_key(chain, old, "JobEscrow", action.calldata, unauthorized(old.address, role("BINDER_ROLE")))
    assert chain.escrow_state(third) == _STATE["FUNDED"] and chain.escrow_digest(action.action_id) == bytes(32)
    assert escrow_totals(chain) == before
    # the new holder carries the lane on; other roles were not touched
    chain.send_ok(new, escrow, bind_action(chain.escrow, third, random_id(), uuid4()).calldata)
    assert chain.escrow_state(third) == _STATE["BOUND"]
    for label, role_name in (
        ("settlement", "SETTLEMENT_ROLE"),
        ("pauser", "PAUSER_ROLE"),
        ("quote_signer", "QUOTE_SIGNER_ROLE"),
    ):
        assert holders_of(chain, "JobEscrow", role_name) == [label]


def test_02_settlement_planned_rotation_has_no_dual_active_signing_and_refuses_the_old_key(chain: Chain) -> None:
    escrow = chain.addresses["JobEscrow"]
    old = chain.keys["settlement"]
    ids = [_bound(chain, ESCROW_AMOUNT) for _ in range(3)]
    start = escrow_totals(chain)
    supply = chain.total_supply()
    done_old = chain.send_ok(
        old, escrow, settle_action(chain.escrow, ids[0], Decision.PAY, random_id(), uuid4()).calldata
    )
    assert chain.escrow_state(ids[0]) == _STATE["PAID"]
    assert lane_drained(chain, old)
    new = fresh_key(chain)
    assert chain.nonce_of(new.address) == 0
    grant(chain, "JobEscrow", "SETTLEMENT_ROLE", new.address)
    assert chain.has_role("JobEscrow", "SETTLEMENT_ROLE", new.address)
    assert holders_of(chain, "JobEscrow", "SETTLEMENT_ROLE", {"new": new}) == ["new", "settlement"]
    assert chain.nonce_of(new.address) == 0
    nonce_old_at_switch = chain.nonce_of(old.address)
    done_new = chain.send_ok(
        new, escrow, settle_action(chain.escrow, ids[1], Decision.REFUND, random_id(), uuid4()).calldata
    )
    assert chain.escrow_state(ids[1]) == _STATE["REFUNDED"]
    revoke(chain, "JobEscrow", "SETTLEMENT_ROLE", old.address)
    assert not chain.has_role("JobEscrow", "SETTLEMENT_ROLE", old.address)
    assert holders_of(chain, "JobEscrow", "SETTLEMENT_ROLE", {"new": new}) == ["new"]
    assert chain.nonce_of(old.address) == nonce_old_at_switch
    assert int(done_old["blockNumber"], 16) < int(done_new["blockNumber"], 16)
    before = escrow_totals(chain)
    action = settle_action(chain.escrow, ids[2], Decision.PAY, random_id(), uuid4())
    refused_by_key(chain, old, "JobEscrow", action.calldata, unauthorized(old.address, role("SETTLEMENT_ROLE")))
    assert chain.escrow_state(ids[2]) == _STATE["BOUND"] and chain.escrow_digest(action.action_id) == bytes(32)
    assert escrow_totals(chain) == before  # the refused call moved no token
    chain.send_ok(new, escrow, settle_action(chain.escrow, ids[2], Decision.PAY, random_id(), uuid4()).calldata)
    assert chain.escrow_state(ids[2]) == _STATE["PAID"]
    payer, payee, held_contract, held = escrow_totals(chain)
    assert held == 0 and held_contract == 0
    assert payer + payee == start[0] + start[1] + start[2]  # conservation across the rotation
    assert chain.total_supply() == supply


# --- 2) QUOTE_SIGNER: always a FRESH address, never a re-grant -------------------------------------------------------------


def test_03_quote_signer_rotates_to_a_fresh_address_and_the_retired_one_is_never_regranted(chain: Chain) -> None:
    escrow = chain.addresses["JobEscrow"]
    old = chain.keys["quote_signer"]
    payer = chain.keys["payer"]
    approve(chain)
    # a quote funded before the rotation stays funded and bindable afterwards
    quote_before = quote_of(chain)
    chain.send_ok(payer, escrow, fund_calldata(quote_before, signature_of(old, chain, quote_before)))
    assert chain.escrow_state(quote_before.escrow_id) == _STATE["FUNDED"]
    # a quote the old signer signed but nobody has used yet
    quote_old = quote_of(chain)
    signature_old = signature_of(old, chain, quote_old)
    # step 1: the candidate is fresh (the plan check passes) and a retired or current holder is refused by the plan
    new = fresh_key(chain)
    ledger: set[bytes] = set()
    plan_quote_signer_rotation(chain, new.address, ledger)
    with pytest.raises(RotationPlanError, match="already holds"):
        plan_quote_signer_rotation(chain, old.address, ledger)
    # step 2: grant the fresh address, verify, then the signing service switches to it
    grant(chain, "JobEscrow", "QUOTE_SIGNER_ROLE", new.address)
    assert chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", new.address)
    assert holders_of(chain, "JobEscrow", "QUOTE_SIGNER_ROLE", {"new": new}) == ["new", "quote_signer"]
    quote_new = quote_of(chain)
    signature_new = signature_of(new, chain, quote_new)  # the only signer used after the switch
    # step 3: revoke the old signer, verify the role is gone and the address is retired for good
    revoke(chain, "JobEscrow", "QUOTE_SIGNER_ROLE", old.address)
    assert not chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", old.address)
    assert chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", new.address)
    assert holders_of(chain, "JobEscrow", "QUOTE_SIGNER_ROLE", {"new": new}) == ["new"]
    retired = selector("isRetiredQuoteSigner(address)")
    assert int.from_bytes(chain.call(escrow, retired + address_word(old.address)), "big") == 1
    assert int.from_bytes(chain.call(escrow, retired + address_word(new.address)), "big") == 0
    ledger.add(old.address)  # the operator records it, as the manifest quoteSigners list does
    # the quote that the old signer signed is refused after the revoke; nothing moved
    before = escrow_totals(chain)
    refuse(chain, fund_calldata(quote_old, signature_old), "InvalidQuoteSignature", escrow_id=quote_old.escrow_id)
    assert escrow_totals(chain) == before
    # a fresh quote signed by the OLD key is refused as well; the new signer's quote is accepted
    quote_late = quote_of(chain)
    refuse(
        chain,
        fund_calldata(quote_late, signature_of(old, chain, quote_late)),
        "InvalidQuoteSignature",
        escrow_id=quote_late.escrow_id,
    )
    chain.send_ok(payer, escrow, fund_calldata(quote_new, signature_new))
    assert chain.escrow_state(quote_new.escrow_id) == _STATE["FUNDED"]
    # the quote funded before the rotation is unaffected
    assert chain.escrow_state(quote_before.escrow_id) == _STATE["FUNDED"]
    chain.send_ok(
        chain.keys["binder"], escrow, bind_action(chain.escrow, quote_before.escrow_id, random_id(), uuid4()).calldata
    )
    assert chain.escrow_state(quote_before.escrow_id) == _STATE["BOUND"]
    # no re-grant: the plan refuses the retired address before any transaction, and the contract would refuse it too
    with pytest.raises(RotationPlanError, match="retired"):
        plan_quote_signer_rotation(chain, old.address, ledger)
    with pytest.raises(RotationPlanError, match="retired"):
        plan_quote_signer_rotation(chain, old.address, {old.address})  # even if only the operator ledger knows it
    regrant = selector("grantRole(bytes32,address)") + role("QUOTE_SIGNER_ROLE") + address_word(old.address)
    refused_by_governance(chain, "JobEscrow", regrant, _SELECTOR_ERROR["QuoteSignerRetired"])  # negative control only
    assert not chain.has_role("JobEscrow", "QUOTE_SIGNER_ROLE", old.address)
    assert int.from_bytes(chain.call(escrow, retired + address_word(old.address)), "big") == 1


# --- 3) compromise path: revoke first through governance, then pause funding --------------------------------------------


@pytest.mark.parametrize("lane", ["binder", "settlement", "quote_signer"])
def test_04_compromise_revoke_first_before_any_replacement_exists_and_the_lane_cannot_act(
    chain: Chain, lane: str
) -> None:
    compromised = chain.keys[lane]
    role_name = {"binder": "BINDER_ROLE", "settlement": "SETTLEMENT_ROLE", "quote_signer": "QUOTE_SIGNER_ROLE"}[lane]
    funded, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    bound = _bound(chain, ESCROW_AMOUNT)
    approve(chain)
    attacker_quote = quote_of(chain)
    attacker_signature = signature_of(compromised, chain, attacker_quote)  # a quote the compromised key already signed
    before = escrow_totals(chain)
    assert holders_of(chain, "JobEscrow", role_name) == [lane]
    # governance revokes first; no replacement exists at this point and none is created in this test
    revoke(chain, "JobEscrow", role_name, compromised.address)
    assert not chain.has_role("JobEscrow", role_name, compromised.address)
    assert holders_of(chain, "JobEscrow", role_name) == []  # the lane has NO holder: it cannot act
    # the compromised key (and any other account) is refused with the contract's own error; nothing changes
    bind = bind_action(chain.escrow, funded, random_id(), uuid4())
    settle = settle_action(chain.escrow, bound, Decision.PAY, random_id(), uuid4())
    if lane == "binder":
        for key in (compromised, chain.keys["stranger"]):
            refused_by_key(chain, key, "JobEscrow", bind.calldata, unauthorized(key.address, role("BINDER_ROLE")))
    elif lane == "settlement":
        for key in (compromised, chain.keys["stranger"]):
            refused_by_key(chain, key, "JobEscrow", settle.calldata, unauthorized(key.address, role("SETTLEMENT_ROLE")))
    else:
        refuse(
            chain,
            fund_calldata(attacker_quote, attacker_signature),
            "InvalidQuoteSignature",
            escrow_id=attacker_quote.escrow_id,
        )
    assert chain.escrow_state(funded) == _STATE["FUNDED"] and chain.escrow_state(bound) == _STATE["BOUND"]
    assert chain.escrow_digest(bind.action_id) == bytes(32) and chain.escrow_digest(settle.action_id) == bytes(32)
    assert escrow_totals(chain) == before
    # the other lanes still hold exactly their own role (the revoke touched one holder only)
    for other_label, other_role in (
        ("binder", "BINDER_ROLE"),
        ("settlement", "SETTLEMENT_ROLE"),
        ("quote_signer", "QUOTE_SIGNER_ROLE"),
    ):
        assert holders_of(chain, "JobEscrow", other_role) == ([] if other_label == lane else [other_label])
    assert holders_of(chain, "JobEscrow", "PAUSER_ROLE") == ["pauser"]


def test_05_compromise_then_pause_blocks_fund_and_bind_while_settle_and_reclaim_keep_working(chain: Chain) -> None:
    escrow = chain.addresses["JobEscrow"]
    payer = chain.keys["payer"]
    compromised = chain.keys["settlement"]
    expiring, expires = chain.fund_escrow(amount=ESCROW_AMOUNT)
    bound = _bound(chain, ESCROW_AMOUNT)
    unbound, unbound_expires = chain.fund_escrow(amount=ESCROW_AMOUNT)
    supply = chain.total_supply()
    start = escrow_totals(chain)
    # the compromised SETTLEMENT key is revoked first; the lane cannot act, and pause does NOT stop SETTLEMENT by itself
    revoke(chain, "JobEscrow", "SETTLEMENT_ROLE", compromised.address)
    assert holders_of(chain, "JobEscrow", "SETTLEMENT_ROLE") == []
    refused_by_key(
        chain,
        compromised,
        "JobEscrow",
        settle_action(chain.escrow, bound, Decision.PAY, random_id(), uuid4()).calldata,
        unauthorized(compromised.address, role("SETTLEMENT_ROLE")),
    )
    assert chain.escrow_state(bound) == _STATE["BOUND"]
    # pause funding by the pauser; read it back
    receipt = chain.send_ok(chain.keys["pauser"], escrow, selector("pauseFunding()"))
    assert [e["topics"][0] for e in receipt["logs"]] == [_FUNDING_PAUSED]
    assert chain.funding_paused()
    # new fund and new bind are blocked with the contract's own error; no state or token moved
    approve(chain)
    blocked = quote_of(chain)
    before = escrow_totals(chain)
    refuse(
        chain,
        fund_calldata(blocked, signature_of(chain.keys["quote_signer"], chain, blocked)),
        "FundingIsPaused",
        escrow_id=blocked.escrow_id,
    )
    refused_by_key(
        chain,
        chain.keys["binder"],
        "JobEscrow",
        bind_action(chain.escrow, unbound, random_id(), uuid4()).calldata,
        _SELECTOR_ERROR["FundingIsPaused"],
    )
    assert chain.escrow_state(unbound) == _STATE["FUNDED"] and escrow_totals(chain) == before
    # the replacement is a FRESH key, granted and verified only now; settle keeps working while paused
    replacement = fresh_key(chain)
    grant(chain, "JobEscrow", "SETTLEMENT_ROLE", replacement.address)
    assert holders_of(chain, "JobEscrow", "SETTLEMENT_ROLE", {"replacement": replacement}) == ["replacement"]
    chain.send_ok(
        replacement, escrow, settle_action(chain.escrow, bound, Decision.REFUND, random_id(), uuid4()).calldata
    )
    assert chain.escrow_state(bound) == _STATE["REFUNDED"] and chain.funding_paused()
    # reclaimExpired keeps working while paused: the payer takes back both unbound deposits after expiry
    chain.rpc("evm_setNextBlockTimestamp", hex(max(expires, unbound_expires) + 1))
    chain.rpc("evm_mine")
    for escrow_id in (expiring, unbound):
        chain.send_ok(payer, escrow, selector("reclaimExpired(bytes32)") + escrow_id)
        assert chain.escrow_state(escrow_id) == _STATE["REFUNDED"]
    assert chain.funding_paused()
    payer_balance, payee_balance, contract_balance, held = escrow_totals(chain)
    assert held == 0 and contract_balance == 0
    assert payer_balance + payee_balance == start[0] + start[1] + start[2]  # conservation
    assert chain.total_supply() == supply
    # resume is admin only: the pauser is refused, governance resumes, read back
    resume = selector("resumeFunding()")
    refused_by_key(
        chain, chain.keys["pauser"], "JobEscrow", resume, unauthorized(chain.keys["pauser"].address, DEFAULT_ADMIN_ROLE)
    )
    assert chain.funding_paused()
    receipt = governed_send(chain, "JobEscrow", resume)
    assert receipt["status"] == "0x1" and [e["topics"][0] for e in receipt["logs"]] == [_FUNDING_RESUMED]
    assert not chain.funding_paused()
    # and a fresh quote is accepted again after the resume (the signer was never revoked in this scenario)
    fresh = quote_of(chain)
    chain.send_ok(payer, escrow, fund_calldata(fresh, signature_of(chain.keys["quote_signer"], chain, fresh)))
    assert chain.escrow_state(fresh.escrow_id) == _STATE["FUNDED"]


# --- 4) PAUSER is pause-only ----------------------------------------------------------------------------------------------


def test_06_pauser_can_only_pause_and_resume_is_admin_only(chain: Chain) -> None:
    escrow = chain.addresses["JobEscrow"]
    pauser = chain.keys["pauser"]
    bound = _bound(chain, ESCROW_AMOUNT)
    funded, _ = chain.fund_escrow(amount=ESCROW_AMOUNT)
    # the pauser holds PAUSER_ROLE on JobEscrow and nothing else, admin included
    for contract in CONTRACT_NAMES:
        for role_name in _SERVICE_ROLES[contract]:
            assert chain.has_role(contract, role_name, pauser.address) == (
                contract == "JobEscrow" and role_name == "PAUSER_ROLE"
            )
        admin = selector("hasRole(bytes32,address)") + DEFAULT_ADMIN_ROLE + address_word(pauser.address)
        assert int.from_bytes(chain.call(chain.addresses[contract], admin), "big") == 0
    before, roles_before = (
        escrow_totals(chain),
        {r: holders_of(chain, "JobEscrow", r) for r in _SERVICE_ROLES["JobEscrow"]},
    )
    # it cannot BIND, SETTLE, grant or revoke a role, start an admin transfer, resume, or reach the funds
    refusals = (
        (
            bind_action(chain.escrow, funded, random_id(), uuid4()).calldata,
            unauthorized(pauser.address, role("BINDER_ROLE")),
        ),
        (
            settle_action(chain.escrow, bound, Decision.PAY, random_id(), uuid4()).calldata,
            unauthorized(pauser.address, role("SETTLEMENT_ROLE")),
        ),
        (
            selector("grantRole(bytes32,address)") + role("BINDER_ROLE") + address_word(pauser.address),
            unauthorized(pauser.address, DEFAULT_ADMIN_ROLE),
        ),
        (
            selector("grantRole(bytes32,address)") + role("SETTLEMENT_ROLE") + address_word(pauser.address),
            unauthorized(pauser.address, DEFAULT_ADMIN_ROLE),
        ),
        (
            selector("revokeRole(bytes32,address)") + role("BINDER_ROLE") + address_word(chain.keys["binder"].address),
            unauthorized(pauser.address, DEFAULT_ADMIN_ROLE),
        ),
        (
            selector("beginDefaultAdminTransfer(address)") + address_word(pauser.address),
            unauthorized(pauser.address, DEFAULT_ADMIN_ROLE),
        ),
        (selector("resumeFunding()"), unauthorized(pauser.address, DEFAULT_ADMIN_ROLE)),
        (selector("reclaimExpired(bytes32)") + funded, selector("PayerMismatch()")),
    )
    for data, error in refusals:
        refused_by_key(chain, pauser, "JobEscrow", data, error)
    assert chain.escrow_state(bound) == _STATE["BOUND"] and chain.escrow_state(funded) == _STATE["FUNDED"]
    assert escrow_totals(chain) == before and not chain.funding_paused()
    assert {r: holders_of(chain, "JobEscrow", r) for r in _SERVICE_ROLES["JobEscrow"]} == roles_before
    # a stranger cannot pause; the pauser can, and pausing again is an idempotent success without an event
    stranger = chain.keys["stranger"]
    refused_by_key(
        chain, stranger, "JobEscrow", selector("pauseFunding()"), unauthorized(stranger.address, role("PAUSER_ROLE"))
    )
    assert not chain.funding_paused()
    first = chain.send_ok(pauser, escrow, selector("pauseFunding()"))
    assert [e["topics"][0] for e in first["logs"]] == [_FUNDING_PAUSED] and chain.funding_paused()
    again = chain.send_ok(pauser, escrow, selector("pauseFunding()"))
    assert again["logs"] == [] and chain.funding_paused()
    # while paused the pauser still cannot resume; only the admin can
    refused_by_key(
        chain, pauser, "JobEscrow", selector("resumeFunding()"), unauthorized(pauser.address, DEFAULT_ADMIN_ROLE)
    )
    assert chain.funding_paused()
    resumed = governed_send(chain, "JobEscrow", selector("resumeFunding()"))
    assert resumed["status"] == "0x1" and not chain.funding_paused()
    assert escrow_totals(chain) == before


# --- 5) ADMIN transfer across all four contracts, with a fail-closed partial-transition check ----------------------------


class PartialAdminTransition(Exception):
    """The four contracts do not agree on one governance state: the gate is closed (fail-closed)."""


class UnexpectedGovernanceState(Exception):
    """All four agree, but not on the state the procedure step expects."""


@dataclass(frozen=True)
class AdminView:
    admin: bytes
    pending: bytes
    schedule: int
    old_has_role: bool
    new_has_role: bool


def admin_view(chain: Chain, name: str, old: bytes, new: bytes) -> AdminView:
    address = chain.addresses[name]
    pending = chain.call(address, selector("pendingDefaultAdmin()"))
    return AdminView(
        chain.call(address, selector("defaultAdmin()"))[12:],
        pending[12:32],
        int.from_bytes(pending[32:], "big"),
        _holds_admin(chain, address, old),
        _holds_admin(chain, address, new),
    )


def _holds_admin(chain: Chain, address: bytes, holder: bytes) -> bool:
    data = selector("hasRole(bytes32,address)") + DEFAULT_ADMIN_ROLE + address_word(holder)
    return bool(int.from_bytes(chain.call(address, data), "big"))


def governance_state(chain: Chain, old: bytes, new: bytes) -> str:
    """One of STABLE_OLD, PENDING, DONE when all four contracts agree; MIXED for anything else."""

    def kind(view: AdminView) -> str:
        if view.admin == old and view.pending == ZERO_ADDRESS and view.old_has_role and not view.new_has_role:
            return "STABLE_OLD"
        if view.admin == old and view.pending == new and view.old_has_role and not view.new_has_role:
            return "PENDING"
        if view.admin == new and view.pending == ZERO_ADDRESS and view.new_has_role and not view.old_has_role:
            return "DONE"
        return "MIXED"

    kinds = {kind(admin_view(chain, name, old, new)) for name in CONTRACT_NAMES}
    return kinds.pop() if len(kinds) == 1 else "MIXED"


def require_governance_state(chain: Chain, old: bytes, new: bytes, expected: str) -> None:
    """The check an operator runs between and after the transfer steps. Fail-closed: a mixed state raises."""
    state = governance_state(chain, old, new)
    if state == "MIXED":
        raise PartialAdminTransition("the four contracts disagree on admin or pending admin; stop and reconcile")
    if state != expected:
        raise UnexpectedGovernanceState(f"all four contracts are {state}, expected {expected}")


def begin_transfer(chain: Chain, name: str, new: bytes) -> int:
    """Begin on one contract at a pinned block time; read back the pending admin and the acceptance schedule."""
    begun_at = chain.head_time() + 10
    receipt = governed_send(
        chain, name, selector("beginDefaultAdminTransfer(address)") + address_word(new), at=begun_at
    )
    assert receipt["status"] == "0x1"
    assert [e["topics"][0] for e in receipt["logs"]] == [_ADMIN_TRANSFER_SCHEDULED]
    pending = chain.call(chain.addresses[name], selector("pendingDefaultAdmin()"))
    assert pending[12:32] == new and int.from_bytes(pending[32:], "big") == begun_at + DELAY_SECONDS
    return begun_at + DELAY_SECONDS


def accept_refused_before_the_delay(chain: Chain, name: str, new_key: Key, schedule: int) -> None:
    """Mined exactly AT the schedule: the OZ rule needs the schedule to have PASSED, so it is refused with its own error."""
    receipt = key_send(chain, new_key, name, selector("acceptDefaultAdminTransfer()"), at=schedule)
    assert revert_output(chain, receipt) == _ENFORCED_DELAY + word(schedule)
    view = admin_view(chain, name, chain.governance, new_key.address)
    assert view.admin == chain.governance and view.pending == new_key.address and view.schedule == schedule


def accept(chain: Chain, name: str, new_key: Key) -> None:
    receipt = key_send(chain, new_key, name, selector("acceptDefaultAdminTransfer()"))
    assert receipt["status"] == "0x1"
    view = admin_view(chain, name, chain.governance, new_key.address)
    assert (view.admin, view.pending, view.old_has_role, view.new_has_role) == (
        new_key.address,
        ZERO_ADDRESS,
        False,
        True,
    )


def pass_the_delay(chain: Chain) -> None:
    chain.rpc("evm_increaseTime", hex(DELAY_SECONDS + 5))
    chain.rpc("evm_mine")


def test_07_admin_transfer_on_all_four_contracts_begin_pending_delay_then_accept(chain: Chain) -> None:
    old = chain.governance
    new = fresh_key(chain)
    stranger = chain.keys["stranger"]
    service_before = {c: {r: holders_of(chain, c, r) for r in _SERVICE_ROLES[c]} for c in CONTRACT_NAMES}
    for name in CONTRACT_NAMES:
        assert (
            int.from_bytes(chain.call(chain.addresses[name], selector("defaultAdminDelay()")), "big") == DELAY_SECONDS
        )
    require_governance_state(chain, old, new.address, "STABLE_OLD")
    # begin on each contract; the pending state is read back and the early accept is refused with the contract's error
    for name in CONTRACT_NAMES:
        accept_refused_before_the_delay(chain, name, new, begin_transfer(chain, name, new.address))
    require_governance_state(chain, old, new.address, "PENDING")
    with pytest.raises(UnexpectedGovernanceState):
        require_governance_state(chain, old, new.address, "DONE")  # not complete yet: the gate refuses to call it done
    # the old admin is still the admin everywhere during the delay
    assert holders_of(chain, "JobEscrow", "BINDER_ROLE") == ["binder"]
    # after the delay only the pending admin may accept; a stranger is refused with the contract's own error
    pass_the_delay(chain)
    for name in CONTRACT_NAMES:
        receipt = key_send(chain, stranger, name, selector("acceptDefaultAdminTransfer()"))
        assert revert_output(chain, receipt) == _INVALID_ADMIN + address_word(stranger.address)
    require_governance_state(chain, old, new.address, "PENDING")
    for name in CONTRACT_NAMES:
        accept(chain, name, new)
    require_governance_state(chain, old, new.address, "DONE")
    # the new admin governs all four; the old admin is refused everywhere; service roles did not move
    grant_data = selector("grantRole(bytes32,address)") + role("BINDER_ROLE") + address_word(stranger.address)
    for name in CONTRACT_NAMES:
        assert admin_view(chain, name, old, new.address).admin == new.address
    refused_by_governance(chain, "JobEscrow", selector("resumeFunding()"), unauthorized(old, DEFAULT_ADMIN_ROLE))
    refused_by_governance(chain, "JobEscrow", grant_data, unauthorized(old, DEFAULT_ADMIN_ROLE))
    assert chain.send_ok(new, chain.addresses["JobEscrow"], selector("resumeFunding()"))["logs"] == []  # idempotent
    assert {c: {r: holders_of(chain, c, r) for r in _SERVICE_ROLES[c]} for c in CONTRACT_NAMES} == service_before


def test_08_a_partial_admin_transition_is_detected_and_treated_as_fail_closed(chain: Chain) -> None:
    old = chain.governance
    new = fresh_key(chain)
    # (a) partial BEGIN: three contracts pending, one not begun
    schedules = {name: begin_transfer(chain, name, new.address) for name in CONTRACT_NAMES[:3]}
    assert governance_state(chain, old, new.address) == "MIXED"
    for expected in ("STABLE_OLD", "PENDING", "DONE"):
        with pytest.raises(PartialAdminTransition):
            require_governance_state(chain, old, new.address, expected)
    schedules[CONTRACT_NAMES[3]] = begin_transfer(chain, CONTRACT_NAMES[3], new.address)
    require_governance_state(chain, old, new.address, "PENDING")  # all four begun: the check opens again
    # (b) partial ACCEPT: two contracts moved to the new admin, two still pending under the old one
    pass_the_delay(chain)
    for name in CONTRACT_NAMES[:2]:
        accept(chain, name, new)
    assert governance_state(chain, old, new.address) == "MIXED"
    for expected in ("STABLE_OLD", "PENDING", "DONE"):
        with pytest.raises(PartialAdminTransition):
            require_governance_state(chain, old, new.address, expected)
    # the split is real, which is why the check must close: each admin governs only part of the system
    grant_data = (
        selector("grantRole(bytes32,address)")
        + role("FAUCET_MINTER_ROLE")
        + address_word(chain.keys["stranger"].address)
    )
    refused_by_governance(
        chain, "ComputeToken", grant_data, unauthorized(old, DEFAULT_ADMIN_ROLE)
    )  # moved: old refused
    assert not chain.has_role("ComputeToken", "FAUCET_MINTER_ROLE", chain.keys["stranger"].address)
    resume_dry_run = chain.call(chain.addresses["JobEscrow"], selector("fundingPaused()"))
    assert int.from_bytes(resume_dry_run, "big") == 0  # JobEscrow still answers to the OLD admin only
    assert admin_view(chain, "JobEscrow", old, new.address).admin == old
    assert chain.has_role("JobEscrow", "BINDER_ROLE", chain.keys["binder"].address)  # service roles untouched
    # completing the remaining accepts closes the gap and the check passes again
    for name in CONTRACT_NAMES[2:]:
        assert admin_view(chain, name, old, new.address).schedule == schedules[name]
        accept(chain, name, new)
    require_governance_state(chain, old, new.address, "DONE")
