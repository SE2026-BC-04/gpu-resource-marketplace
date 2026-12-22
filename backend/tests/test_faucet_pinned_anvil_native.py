"""C-FAUCET (C02B): the pinned 100e18 claim and 500e18 daily cap, round trip over the real stack.

Test only. The amounts are the pinned ones of ``fixtures/a02a/manifest_fixture_anvil.json`` (claim 100e18, daily cap 500e18,
cooldown 86400 s), read through ``LIMITS`` of the faucet harness and not scaled. The stack is the one of
``test_relay_indexer_anvil_native``: a disposable PostgreSQL migrated to ``head``, an Anvil with the four contracts, the real
``PostgresFaucetStore`` on the API and Manager logins, the real ``Relay``, the real ``BoundedEscrowIndexer`` (no
``chain_blocks``, ``chain_events`` or ``indexer_checkpoints`` row is written by a test), the real ``ClaimFinisher``, the
real ``FinishSweeper`` over ``PostgresReservedClaimDiscovery``. Played by the test, as in that module: the in-memory
signer keys, the finalized observation of the relay (Anvil head minus a test depth) and every number of the sweep. Nothing
here is a parameter proposal; the sweep numbers and the claim lifetime stay PENDING_PARAMS.

Skipped with the shared NOT_RUN reason of ``test_relay_indexer_anvil_native`` unless its environment is complete.
"""

# ruff: noqa: F811 - pytest fixtures are imported and then named as parameters

from __future__ import annotations

import os
import time
from uuid import UUID, uuid4

import pytest
from faucet.test_faucet_anvil_native import (  # noqa: F401 - fixtures
    CLAIM_LIFETIME_SECONDS,
    LIMITS,
    PINNED_CLAIM_AMOUNT,
    PINNED_DAILY_CAP,
    make_finisher,
    race,
    store,
)
from test_builders_anvil_native import DAY, ETHER, RpcError, address_word, random_address, selector, word
from test_chain_relay_postgres import engines, unit  # noqa: F401 - fixtures
from test_faucet_service_store_native_postgres import claim_row, state_of
from test_faucet_store_postgres import _LostAfterCommit, new_account
from test_relay_indexer_anvil_native import (  # noqa: F401 - fixtures
    _ENABLED,
    NOT_RUN_REASON,
    Rig,
    _Alarm,
    _SweepClock,
    chain,
    database,
    mint_events,
    mint_until_indexed,
    pending_of,
    rig,
)
from test_rollout_readiness_postgres import (  # noqa: F401 - fixtures
    Logins,
    logins,
    owner,
    rolled_out,
    script,
)

from gpu_marketplace.chain_accounts.ports import ClaimStatus, FinishResult
from gpu_marketplace.chain_relay import ports as p
from gpu_marketplace.faucet.finish import ClaimFinisher
from gpu_marketplace.faucet.finish_sweep import FinishSweeper, SweepConfig
from gpu_marketplace.faucet.service import ClaimOutcomeStatus
from gpu_marketplace.repositories.faucet_discovery import PostgresReservedClaimDiscovery

pytestmark = pytest.mark.skipif(not _ENABLED, reason=NOT_RUN_REASON)

SLOW_MS = 600_000  # a stuck claim is not asked again within a test


# --- helpers ----------------------------------------------------------------------------------------------------------------


def sweeper(
    rig: Rig,
    *,
    finisher: ClaimFinisher | None = None,
    alarm: _Alarm | None = None,
    asks: int = 10,
    page: int = 5,
    delay_ms: int = 1,
) -> FinishSweeper:
    """The real ``FinishSweeper`` over ``PostgresReservedClaimDiscovery`` (Manager login) and the real finisher."""
    config = SweepConfig(
        max_asks_per_cycle=asks,
        cycle_budget_ms=20_000,
        page_size=page,
        max_pages_per_cycle=20,
        max_tracked=100,
        max_consecutive_failures=min(5, asks),
        fast_attempts=1,
        fast_base_delay_ms=delay_ms,
        fast_max_delay_ms=delay_ms,
        fast_factor=2,
        slow_attempts=1,
        slow_period_ms=delay_ms,
        stuck_period_ms=delay_ms,
        jitter_permille=0,
        close_margin_s=60,
    )
    return FinishSweeper(
        config=config,
        deployment=rig.token,
        discovery=PostgresReservedClaimDiscovery(rig.make_finisher()),
        finisher=finisher or rig.finisher(),
        clock=_SweepClock(rig.chain),
        alarm=alarm or _Alarm(),
    )


def claim_for(rig: Rig, recipient: bytes | None = None, key: UUID | None = None, user: UUID | None = None):
    """One request of one account (a new account unless ``user`` is given). Returns ``(user, outcome)``."""
    if user is None:
        account = new_account(rig.database, recipient or random_address())
        rig.wallets.accounts[account.user] = account
        user = account.user
    return user, rig.service().claim(user, key or uuid4(), rig.chain.head_time())


def reserve(rig: Rig, recipient: bytes | None = None) -> tuple[bytes, UUID, UUID]:
    user, outcome = claim_for(rig, recipient)
    assert outcome.status is ClaimOutcomeStatus.RESERVED and outcome.claim_id is not None
    ref = pending_of(rig.relay_store(), p.ActionKind.MINT_CLAIM, outcome.claim_id).action_ref
    return outcome.claim_id, ref, user


def close_action(rig: Rig, ref: UUID) -> None:
    """Send, finalize, record, index with the real Indexer and close one MINT_CLAIM action."""
    rig.run_to_close(rig.relay(rig.relay_store(), p.SignerRole.FAUCET_MINTER), ref)


def action_count(rig: Rig) -> int:
    return rig.rows("SELECT count(*) FROM chain_actions")[0][0]


def minted_in_epoch(rig: Rig, epoch: int) -> int:
    token = rig.chain.addresses["ComputeToken"]
    return int.from_bytes(rig.chain.call(token, selector("mintedInEpoch(uint64)") + word(epoch)), "big")


def minted_sum(rig: Rig) -> int:
    return int(rig.rows("SELECT coalesce(sum(amount), 0) FROM faucet_claims WHERE state = 'MINTED'")[0][0])


def mint_call(rig: Rig, claim_id: bytes, recipient: bytes) -> bytes:
    now = rig.chain.head_time()
    return (
        selector("mintClaim(bytes32,address,uint64,uint64)")
        + claim_id
        + address_word(recipient)
        + word(now // DAY)
        + word(now + 600)
    )


# --- 1. one pinned claim, end to end ------------------------------------------------------------------------------------------


def test_1_one_100e18_claim_reserves_mints_is_indexed_and_finishes_once(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    assert (PINNED_CLAIM_AMOUNT, PINNED_DAILY_CAP) == (100 * ETHER, 500 * ETHER)
    assert (LIMITS.amount, LIMITS.daily_cap) == (100 * ETHER, 500 * ETHER)
    payer = chain.keys["payer"].address
    claim_id, ref, _store, relay = mint_until_indexed(rig)  # reserve, mint on Anvil, the real Indexer writes the rows
    assert rig.rows("SELECT amount FROM faucet_claims WHERE claim_id = :c", c=claim_id)[0][0] == 100 * ETHER
    (event,) = mint_events(rig)  # the Indexer persisted the claim id and the digest of FaucetClaimMinted
    expected = _store.read_pending(ref).action.expected_digest
    assert (bytes(event[2]), bytes(event[3])) == (claim_id, expected)
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    assert state_of(database, claim_id) == (ClaimStatus.RESERVED.value, 1)

    report = sweeper(rig).run_cycle()
    assert (report.asked, report.minted, report.failed, report.refused) == (1, 1, 0, 0)
    assert state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)
    assert chain.balance_of(payer) == 100 * ETHER == chain.total_supply()
    assert minted_in_epoch(rig, chain.head_time() // DAY) == 100 * ETHER
    done = claim_row(database, claim_id)
    assert sweeper(rig).run_cycle().asked == 0  # MINTED once: nothing is RESERVED any more
    assert claim_row(database, claim_id) == done and rig.finisher().finish(claim_id, 1) is FinishResult.MINTED


# --- 2. the daily cap of 500e18 and the cooldown ------------------------------------------------------------------------------


def test_2_five_claims_fill_the_500e18_cap_the_sixth_is_refused_and_the_amounts_sum_exactly(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    recipients = [random_address() for _ in range(5)]
    users = []
    for recipient in recipients:
        claim_id, ref, user = reserve(rig, recipient)
        users.append(user)
        close_action(rig, ref)
        assert sweeper(rig).run_cycle().minted == 1
        assert state_of(database, claim_id) == (ClaimStatus.MINTED.value, 2)
    assert [chain.balance_of(r) for r in recipients] == [100 * ETHER] * 5
    assert chain.total_supply() == 500 * ETHER == minted_sum(rig)
    epoch = chain.head_time() // DAY
    assert minted_in_epoch(rig, epoch) == 500 * ETHER
    assert action_count(rig) == 5

    _, sixth = claim_for(rig, random_address())
    assert (sixth.status, sixth.claim_id) == (ClaimOutcomeStatus.CAP_REACHED, None)
    assert action_count(rig) == 5 and rig.rows("SELECT count(*) FROM faucet_claims") == [(5,)]
    # The cooldown of the pinned rule: the same account asking again is refused before the cap is even looked at.
    _, again = claim_for(rig, user=users[0])
    assert (again.status, again.claim_id) == (ClaimOutcomeStatus.COOLDOWN, None)
    # The contract has its own cap: a sixth mint from the real minter is mined as a revert.
    token = chain.addresses["ComputeToken"]
    extra = mint_call(rig, os.urandom(32), random_address())
    assert chain.send(chain.keys["faucet_minter"], token, extra)["status"] == "0x0"
    assert chain.total_supply() == 500 * ETHER


# --- 3. concurrent claims ------------------------------------------------------------------------------------------------------


def test_3a_two_concurrent_claims_of_one_account_give_exactly_one_reservation_and_one_mint(rig: Rig) -> None:
    chain = rig.chain
    # two sessions, same account, same day, different request keys
    account = new_account(rig.database, random_address())
    rig.wallets.accounts[account.user] = account
    service, now = rig.service(), chain.head_time()
    outcomes = race([lambda: service.claim(account.user, uuid4(), now) for _ in range(2)])
    assert sorted(o.status.value for o in outcomes) == ["COOLDOWN", "RESERVED"]
    winner = next(o for o in outcomes if o.status is ClaimOutcomeStatus.RESERVED)
    assert rig.rows("SELECT count(*) FROM faucet_claims WHERE user_id = :u", u=account.user) == [(1,)]
    ref = pending_of(rig.relay_store(), p.ActionKind.MINT_CLAIM, winner.claim_id).action_ref
    close_action(rig, ref)
    assert sweeper(rig).run_cycle().minted == 1
    assert chain.balance_of(account.address) == 100 * ETHER == chain.total_supply() == minted_sum(rig)


def test_3b_six_concurrent_accounts_meet_the_500e18_cap_exactly(rig: Rig) -> None:
    chain = rig.chain
    accounts = [new_account(rig.database, random_address()) for _ in range(6)]
    for account in accounts:
        rig.wallets.accounts[account.user] = account
    service, now = rig.service(), chain.head_time()
    outcomes = race([lambda a=a: service.claim(a.user, uuid4(), now) for a in accounts])
    assert sorted(o.status.value for o in outcomes) == ["CAP_REACHED"] + ["RESERVED"] * 5
    assert action_count(rig) == 5
    winners = [(a, o) for a, o in zip(accounts, outcomes, strict=True) if o.claim_id is not None]
    for _, outcome in winners:
        close_action(rig, pending_of(rig.relay_store(), p.ActionKind.MINT_CLAIM, outcome.claim_id).action_ref)
    assert sweeper(rig).run_cycle().minted == 5
    assert all(chain.balance_of(a.address) == 100 * ETHER for a, _ in winners)
    assert chain.total_supply() == 500 * ETHER == minted_sum(rig) == minted_in_epoch(rig, now // DAY)


# --- 4. replay -------------------------------------------------------------------------------------------------------------------


def test_4_a_replayed_request_or_claim_id_never_mints_a_second_time(rig: Rig) -> None:
    chain, database = rig.chain, rig.database
    recipient = random_address()
    key = uuid4()
    user, first = claim_for(rig, recipient, key)
    assert first.status is ClaimOutcomeStatus.RESERVED
    _, again = claim_for(rig, key=key, user=user)
    assert (again.status, again.claim_id) == (ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    assert action_count(rig) == 1
    item = pending_of(rig.relay_store(), p.ActionKind.MINT_CLAIM, first.claim_id)
    close_action(rig, item.action_ref)
    assert sweeper(rig).run_cycle().minted == 1
    # the same key after the mint answers with the original claim; a new key meets the cooldown
    _, replay = claim_for(rig, key=key, user=user)
    assert (replay.status, replay.claim_id) == (ClaimOutcomeStatus.ALREADY_RESERVED, first.claim_id)
    _, other = claim_for(rig, key=uuid4(), user=user)
    assert (other.status, other.claim_id) == (ClaimOutcomeStatus.COOLDOWN, None)
    assert action_count(rig) == 1 and len(rig.sent) == 1
    # the same claim id again, with the exact stored call, from the real minter: a reverted transaction
    token, minter = chain.addresses["ComputeToken"], chain.keys["faucet_minter"]
    assert chain.reverts_with(token, item.action.calldata, minter.address) == selector("ClaimAlreadyMinted()")
    assert chain.send(minter, token, item.action.calldata)["status"] == "0x0"
    assert chain.balance_of(recipient) == 100 * ETHER == chain.total_supply() == minted_sum(rig)
    assert sweeper(rig).run_cycle().asked == 0
    assert state_of(database, first.claim_id) == (ClaimStatus.MINTED.value, 2)


# --- 5. crash between the close and the finish ---------------------------------------------------------------------------------------


def test_5a_a_restart_after_the_close_finishes_the_claim_once(rig: Rig) -> None:
    claim_id, ref, _ = reserve(rig)
    close_action(rig, ref)
    assert rig.action_state(claim_id) == ("SUCCEEDED", 2)
    assert state_of(rig.database, claim_id) == (ClaimStatus.RESERVED.value, 1)  # the crash: nobody finished it
    restarted = sweeper(rig)  # a new sweeper, new finisher, new discovery: nothing in memory
    assert restarted.run_cycle().minted == 1
    assert state_of(rig.database, claim_id) == (ClaimStatus.MINTED.value, 2)
    done = claim_row(rig.database, claim_id)
    assert (restarted.run_cycle().asked, sweeper(rig).run_cycle().asked) == (0, 0)
    assert claim_row(rig.database, claim_id) == done and rig.chain.total_supply() == 100 * ETHER


def test_5b_a_finish_whose_commit_was_lost_is_not_applied_twice_by_the_next_sweep(rig: Rig) -> None:
    claim_id, ref, _ = reserve(rig)
    close_action(rig, ref)
    lost = ClaimFinisher(rig.make_finisher(_LostAfterCommit))  # commits, the caller hears nothing
    report = sweeper(rig, finisher=lost).run_cycle()
    assert report.asked == 1 and report.failed + report.minted == 1
    assert state_of(rig.database, claim_id) == (ClaimStatus.MINTED.value, 2)
    done = claim_row(rig.database, claim_id)
    assert sweeper(rig).run_cycle().asked == 0  # no longer RESERVED
    assert claim_row(rig.database, claim_id) == done
    assert rig.finisher().finish(claim_id, 1) is FinishResult.MINTED and rig.chain.total_supply() == 100 * ETHER


# --- 6. STILL_OPEN stays open and bounded -------------------------------------------------------------------------------------------


def test_6_a_claim_indexed_but_not_finalized_stays_open_bounded_and_alarms_once(rig: Rig) -> None:
    claim_id, ref, _store, relay = mint_until_indexed(rig)  # the event is indexed, the action is not closed
    before = claim_row(rig.database, claim_id)
    alarm = _Alarm()
    sweep = sweeper(rig, alarm=alarm)
    for _ in range(6):
        report = sweep.run_cycle()
        assert (report.asked, report.still_open, report.minted, report.failed) == (1, 1, 0, 0)
        assert sweep.tracked_count == 1  # bounded: one claim, one track
        time.sleep(0.02)  # the test delays are 1 ms, so every cycle asks again
    assert claim_row(rig.database, claim_id) == before
    assert alarm.stuck == [claim_id[:4]]  # raised once, not once per cycle
    assert rig.step(relay, ref) is p.CloseResult.CLOSED
    assert sweep.run_cycle().minted == 1 and sweep.tracked_count == 0
    assert state_of(rig.database, claim_id) == (ClaimStatus.MINTED.value, 2)


# --- 7. a stuck claim does not starve newer claims ----------------------------------------------------------------------------------------


def test_7_stuck_claims_do_not_starve_newer_ones_under_a_small_ask_cap(rig: Rig) -> None:
    chain = rig.chain
    # five reservations fill the cap: two stay stuck (reserved, never relayed), three are closed
    stuck = [reserve(rig)[0] for _ in range(2)]
    ready = []
    for _ in range(3):
        claim_id, ref, _ = reserve(rig)
        close_action(rig, ref)
        ready.append(claim_id)
    # two asks and a page of one per cycle; a stuck claim is delayed far beyond the test, so it is skipped afterwards
    sweep = sweeper(rig, asks=2, page=1, delay_ms=SLOW_MS)
    minted, cycles = 0, 0
    while minted < 3 and cycles < 12:
        report = sweep.run_cycle()
        assert report.asked <= 2  # bounded by the ask cap
        minted += report.minted
        cycles += 1
    assert minted == 3, f"only {minted} finished in {cycles} cycles"
    assert all(state_of(rig.database, c) == (ClaimStatus.MINTED.value, 2) for c in ready)
    assert all(state_of(rig.database, c) == (ClaimStatus.RESERVED.value, 1) for c in stuck)
    assert chain.total_supply() == 300 * ETHER == minted_sum(rig)


# --- 8. unknown COMMIT: the send was mined but its answer was lost -----------------------------------------------------------------------


def test_8_a_lost_send_answer_resolves_without_a_second_mint(rig: Rig) -> None:
    chain = rig.chain
    claim_id, ref, _ = reserve(rig)
    recipient = bytes(rig.rows("SELECT recipient FROM faucet_claims WHERE claim_id = :c", c=claim_id)[0][0])

    def lost_answer(raw: bytes) -> bytes:
        rig.send(raw)  # the node took and mined it ...
        raise OSError("connection reset")  # ... but the caller never saw the answer

    relay = rig.relay(rig.relay_store(), p.SignerRole.FAUCET_MINTER, send=lost_answer)
    assert rig.step(relay, ref) == "SEND_UNKNOWN"
    assert chain.balance_of(recipient) == 100 * ETHER and chain.nonce_of(chain.keys["faucet_minter"].address) == 1
    rig.mine()  # finality
    store = rig.relay_store()  # the restart: new store and relay, nothing in memory
    restarted = rig.relay(store, p.SignerRole.FAUCET_MINTER)
    assert rig.step(restarted, ref) is p.RecordResult.RECORDED  # read back from the chain; nothing was sent again
    assert len(store.read_attempts(ref)) == 1 and len(rig.sent) == 1
    rig.index()
    assert rig.step(restarted, ref) is p.CloseResult.CLOSED
    assert sweeper(rig).run_cycle().minted == 1
    assert chain.balance_of(recipient) == 100 * ETHER == chain.total_supply() == minted_sum(rig)
    assert chain.nonce_of(chain.keys["faucet_minter"].address) == 1 and len(rig.sent) == 1
    with pytest.raises(RpcError):  # a blind resend of the stored bytes is refused by the node
        rig.send(store.read_attempts(ref)[0].signed_tx)
    assert chain.total_supply() == 100 * ETHER and state_of(rig.database, claim_id) == (ClaimStatus.MINTED.value, 2)
