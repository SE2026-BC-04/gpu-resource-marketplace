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

## NOT_RUN

| Case | Missing prerequisite |
|---|---|
| Signed-transaction negatives N-01..N-23 of PR #294 against a validator | a run of the #294 cases (now on main) against the manifest-bound relay validator (Agent B); none is included here |
| The calldata of the #294 positive cases executed on the contracts | a test input the Foundry `fs_permissions` allow (#294 is on main) |
| Wallet binding identity against the registry payee | integrated C-WALLET and provider registration |
| Quote composed from price, snapshot and the API quote signer | D-QUOTE and custody integration |
| Settlement builder against `settle` | the builder is not on this base |
| Anchor commitment from canonical custody to `publish` | the custody and publisher path |
| Finality, reorg, unknown outcome and readback | relay, indexer and database integration |
| Drain order steps 1, 3, 6 and 7: stopping quote issuance, finality of bindings, keeping lanes until reconciled, proof before retiring | off-chain quote issuer, relay, indexer and operations |
| Static analysis | no tool and version is approved |
| Fuzz calibration | open question whether it belongs to C05B or A07B |
