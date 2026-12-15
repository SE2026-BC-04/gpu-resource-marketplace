"""B-SETTLE tests that cannot run yet. Every one is skipped with the dependency that blocks it; none passes.

The ids are those of ``TV2_B_SETTLE_PREPARATION.md`` section 11. When the dependency lands, the body is written then,
against the accepted interface, and the skip is removed in the same change.
"""

import pytest

B_ADMIT = "B-ADMIT: no funded Job link, funded marker or BIND/SETTLE insert grant exists on main (migration 0023 has no decision columns)"
B_DIS = "B-DIS: no TX-OPEN-DISPUTE / TX-RESOLVE-DISPUTE adapter, and the Manager has no SELECT on disputes"
G3 = "needs a scoped G3 for the exact DDL and ACL"
C_ABI = "C-ABI is PROPOSED, not frozen (FREEZE_RECORD.md); the owner of the settle calldata and digest builder is open (Q6)"
C_ANCHOR = "C-ANCHOR: no anchor_obligations / anchor_salts DDL and no gpm_anchor_rw role exist"


def blocked(reason):
    return pytest.mark.skip(reason=f"BLOCKED by {reason}")


@blocked(f"{C_ABI}")
def test_bset_a_01_settle_action_matches_the_action_digest_vectors():
    """SETTLE calldata, selector and expected digest equal AD vectors for ``settle(bytes32,uint8,bytes32)``."""


@blocked(f"{B_ADMIT}; {B_DIS}; {G3}")
def test_bset_n_01_decide_for_job_takes_worker_listing_job_dispute_locks_in_order():
    """Native PostgreSQL, real gpm_manager_app: lock order of section 5.1, both commit orders against TX-RESOLVE-DISPUTE."""


@blocked(f"{B_ADMIT}; {B_DIS}; {G3}")
def test_bset_n_02_two_deciders_one_settle_action_per_obligation():
    """Two sessions race on one Job: one ENQUEUED, the other ALREADY_RECORDED; unique (kind, obligation_id) holds."""


@blocked(f"{B_ADMIT}; {B_DIS}; {G3}")
def test_bset_n_03_dispute_filing_races_the_decision_at_the_window_cutoff():
    """A filing and a decision at terminal_at + 168h: the sampled database time after the Job lock decides, never both."""


@blocked(f"{B_ADMIT}; {B_DIS}; {G3}")
def test_bset_n_04_lost_commit_is_settled_by_readback_under_the_job_lock():
    """Connection lost at COMMIT, both outcomes: read_settlement is conclusive and no second action id is drawn."""


@blocked(f"{B_ADMIT}; {G3}")
def test_bset_n_05_unfunded_legacy_job_gets_no_settle_action():
    """NOT_FUNDED: no chain_actions row, no anchor obligation, Phase 2 terminal behaviour unchanged."""


@blocked(f"{B_DIS}; {G3}")
def test_bset_n_06_open_dispute_blocks_the_decision_and_resolution_releases_it():
    """HELD while OPEN; after TX-RESOLVE-DISPUTE the decision uses the corrected effective category exactly once."""


@blocked(f"{B_ADMIT}; {B_DIS}; {G3}")
def test_bset_n_07_held_worker_effect_on_settlement_follows_the_answer_to_q3():
    """Both commit orders of a security hold against the decision, once Q3 is answered."""


@blocked(f"{B_ADMIT}; {G3}")
def test_bset_n_08_no_job_abort_refund_is_enqueued_once():
    """A BOUND escrow with an ABORTED_NO_JOB intent gets one refund SETTLE, owner per Q7."""


@blocked(f"{B_ADMIT}; {C_ANCHOR}; {G3}")
def test_bset_n_09_terminal_transaction_writes_result_anchor_obligation_and_salt_atomically():
    """FIN-22 and FIN-26 on the real terminal writer: obligation and salt commit together, or neither."""


@blocked(f"{B_ADMIT}; {C_ANCHOR}; {G3}")
def test_bset_n_10_terminal_transaction_enqueues_unsigned_refunds_atomically_if_q2_chooses_it():
    """Cancel, SYSTEM_FAULT and no-Job abort: terminal state and its refund SETTLE commit together (Q2 option A)."""


@blocked("B-CLEAN: purge guard for a funded Job whose SETTLE action does not exist yet")
def test_bset_n_11_purge_refuses_a_funded_job_with_no_settle_action():
    """Retention never deletes the facts a pending decision still needs."""


@blocked(f"{B_ADMIT}; {G3}; A-RELAY adapter on main with a SETTLE inserting role")
def test_bset_n_12_real_logins_matrix_for_settle_rows():
    """Manager inserts and reads SETTLE only; API and Anchor cannot; relay closes it. FIN-15 extended."""
