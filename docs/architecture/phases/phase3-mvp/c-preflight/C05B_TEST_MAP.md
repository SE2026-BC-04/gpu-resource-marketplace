# C05B (C-PREFLIGHT): test to obligation map

Status: **PREPARATION.** C-PREFLIGHT and C-ACC stay BLOCKED until the integrated prerequisites exist. Base: the
JobEscrow and C04C revision `dd574fe78d62e37617c10fb19cc8968df36ddb1b` (PR #248). Every value in the tests is a test
value. No validator, signer, ABI, contract or production parameter is added or changed.

`INV-xx` are the invariants of `c-abi/CONTRACTS.md` section 8. Task C05B carries the groups B03, B04 and B07
(Phase 3 README).

## Added: `contracts/test/PreflightCrossContract.t.sol` and `JobEscrowDrain.t.sol`

| Obligation | Test |
|---|---|
| INV-10, roles table (CONTRACTS section 2): a service role acts on no other function or contract | `test_a_service_role_acts_on_no_other_function_or_contract` |
| INV-15, CONTRACTS section 10.2: the scope of an action ID is one contract | `test_one_action_id_is_consumed_per_contract` |
| INV-11, CONTRACTS section 7: a funding pause stops `fund` and `bind` only, across the four contracts | `test_a_funding_pause_stops_only_fund_and_bind` |
| CONTRACTS sections 11.2 and 11.3, ROLES_DEPLOYMENT section 2: exits after every service role is revoked; a `BOUND` deposit waits for a replacement settlement key | `test_after_every_service_role_is_revoked_only_the_payer_exit_and_transfers_remain` |
| CONTRACTS section 6: anchoring and settlement are independent | `test_anchoring_and_settlement_do_not_depend_on_each_other` |
| INV-12, INV-14: a provider wallet that is restored does not revive an older version (ABA) | `test_a_restored_provider_wallet_does_not_revive_an_old_version` |
| ROLES_DEPLOYMENT section 1.2: after a `JobEscrow` admin handover the old governance cannot resume or grant, and a settler granted by the new one settles | `test_an_escrow_governance_handover_moves_resume_and_grant_rights` |
| ROLES_DEPLOYMENT section 3: redeploy isolation | `test_a_quote_funds_only_the_version_it_was_signed_for`, `test_new_version_starts_without_roles_allowance_or_records`, `test_action_ids_are_scoped_to_one_version` |
| ROLES_DEPLOYMENT section 3, proposed drain order, on-chain part of steps 2, 4 and 5 | `test_old_escrow_drains_in_order_after_its_quotes_expire` |
| Exits under an early pause, before quotes expire (not the drain order) | `test_old_obligations_drain_while_the_new_version_takes_funds` |

## Added: `contracts/test/PreflightSignedTxCalldata.t.sol` (PASS)

Command, from `contracts/`: `forge test --match-contract PreflightSignedTxCalldataTest` (10 passed, 0 failed), and the
full `forge test` on this tree (25 suites, 200 passed, 0 failed, 0 skipped; `forge fmt --check`, `forge build`,
`node tools/check_abi.mjs` and `node tools/check_digests.mjs` all ok). Foundry v1.10.1.

The test reads `test/fixtures/signed-tx/positive_cases.json`, a byte copy of
`signed-tx-vectors/positive_cases.json` (`fs_permissions` allow only `./test/fixtures`; the vector file is not
changed). The four contracts are built at the pinned addresses, deployment ID and chain ID, and the stored calldata of
each case is sent by the pinned role holder of its lane. Per case: the calldata equals the selector and arguments
re-encoded from the case; the call is accepted; `actionDigestOf` equals `stored.expectedDigest`; the state effect
holds; the holder of every other lane and a stranger are refused with `AccessControlUnauthorizedAccount`; the same
calldata sent again is refused (`ClaimAlreadyMinted` or `ActionIdUsed`). It does not run the transaction envelope
(RLP, signature, gas), which is the relay validator's part.

| Obligation | Test |
|---|---|
| Calldata of PV-001 `MINT_CLAIM` (AD-001) on `ComputeToken` | `test_PV001_mint_claim` |
| Calldata of PV-002..PV-005, the four provider kinds (AD-002..AD-005) on `GPURegistry` | `test_PV002_register_provider`, `test_PV003_update_provider`, `test_PV004_deactivate_provider`, `test_PV005_reactivate_provider` |
| Calldata of PV-006 `BIND` (AD-006) on `JobEscrow` | `test_PV006_bind` |
| Calldata of PV-007 `SETTLE` decision 1, PAY (AD-007): payee paid, `PAID`, nothing held | `test_PV007_settle_pay` |
| Calldata of PV-008 `SETTLE` decision 2, REFUND (no AD case): payer refunded, `REFUNDED`, nothing held; a second settle of the terminal escrow is refused | `test_PV008_settle_refund` |
| Calldata of PV-009 `PUBLISH` (AD-008) on `ResultAnchor` | `test_PV009_publish` |
| The fixture holds exactly PV-001..PV-009 in order | `test_fixture_holds_the_nine_positive_cases` |
| Negative role and replay at the contract, for each of the nine calldata | the same tests |

## Reused, not repeated

| Obligation | Existing tests |
|---|---|
| Quote signature: each altered field, domain, chain ID, high `s`, `v`, length | `JobEscrowVectors.t.sol` `test_quote_signature_cases` (Q-001..Q-022) |
| Quote expiry and TTL boundaries (INV-13) | `test_quote_time_cases`, `test_expiry_boundary`, `test_ttl_boundary` |
| INV-03 to INV-08, conservation and one terminal state | `JobEscrow.invariant.t.sol`, `JobEscrow.t.sol` |
| INV-01, INV-02 | `ComputeToken.t.sol`, `ComputeToken.invariant.t.sol` |
| INV-09, AD-008 | `ResultAnchor.t.sol`, `ResultAnchor.invariant.t.sol` |
| INV-16, action digest vectors AD-001..AD-008 | `ActionDigestVectors.t.sol`, `ActionDigestMutations.t.sol`, `JobEscrowVectors.t.sol` |
| INV-17 | `JobEscrowSignerTest`, `invariant_retired_signers_stay_retired` |
| Wallet proof and anchor commitment vectors (off chain) | `backend/tests/chain_accounts/test_siwe_v1.py`, `backend/tests/anchoring/test_commitment_v1.py` |

## Added: relay validator and signer boundary (Python)

Command: `pytest backend/tests/test_relay_signed_tx_negative_matrix.py backend/tests/test_relay_signer_boundary.py`.

| Obligation | Test |
|---|---|
| Signed-transaction negatives of `signed-tx-vectors/negative_cases.json`: 302 of 313 against the relay validator, each refused for the mutated property; 7 and 4 are listed under NOT_RUN | `test_relay_signed_tx_negative_matrix.py` |
| A signer replaced in the manifest cannot open, resend or fee-bump; a new lane does not adopt the old lane attempt; another key, role or lane is refused | `test_relay_signer_boundary.py` |
| Unrecognized send answer or consumed nonce after an unknown send: no new signature, no outcome recorded | `test_relay_signer_boundary.py` |
| Output of the Python settle builder accepted by `settle` (earlier recorded run, not repeated) | `test_builders_anvil_native.py` `test_07_settle_from_the_settlement_lane_conserves_the_deposit` |

## NOT_RUN

| Case | Missing prerequisite |
|---|---|
| N-20 and the gas or fee part of N-22: the 7 vectors marked `NOT_RUN` | approved fee parameters (`PENDING_PARAMS`) |
| N-23 `obligationId` swap for BIND, SETTLE and PUBLISH (PV-006..PV-009, 4 vectors): the pure validator accepts it, because it takes an obligation readback only for mint and provider kinds | a composition-level check, or a decision that the stored action is the authority for these kinds (relay owner) |
| Wallet binding identity against the registry payee | integrated C-WALLET and provider registration |
| Quote composed from price, snapshot and the API quote signer | D-QUOTE and custody integration |
| Anchor commitment from canonical custody to `publish` | the custody and publisher path (the `publish` calldata of PV-009 is run above) |
| Finality, reorg, unknown outcome and readback; Anvil, relay and indexer integration | relay, indexer and database integration; no Anvil run in this change |
| Drain order steps 1, 3, 6 and 7: stopping quote issuance, finality of bindings, keeping lanes until reconciled, proof before retiring | off-chain quote issuer, relay, indexer and operations |
| Static analysis | ERROR/BLOCKED: pinned Slither 0.11.6 (CACC-SLITHER-V1, DEC-P3-CACC-STATIC-01) compiled and scanned the real project; 11 High/Medium findings unresolved (1 first-party Medium unused-return `JobEscrow.sol:259`, 10 OpenZeppelin `Math.sol`), no TV1 waiver; not PASS. See `docs/development/handoffs/phase3/TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md`; tool, lock, config, wrapper and gate tests in `contracts/tools/static-analysis/`; CI integration (TV5) NOT_RUN |
| Fuzz calibration | open question whether it belongs to C05B or A07B |
