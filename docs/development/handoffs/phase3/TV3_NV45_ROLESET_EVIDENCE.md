# NV45 role-set fix: reproducible evidence

Scope: the Faucet `RoleExpectation` role-set completeness fix (TV5 review 7937221238, P2) and the section 8 item 3 documentation correction (P3). Engineering evidence only: not a human approval, not acceptance. Faucet P1 (production caller and Manager composition) remains OPEN; no SQL, ACL, parameter or activation change.

## Objects

- NV45 commit `105290ac6ab8076ba3c78007368b127d5cc5c340`, tree `d8e18eec26621386f92164ed3e9dc5f24e09ab0d`, parent `b9f96b2fdcd6223be3ebdbfc2d8739d41b7b6f44`. Integrated by an ordinary merge on top of remote `db82218aa0a564aa7e5e2ed88633a6f58436d880`.
- Patch hashes: `git diff 105290ac^ 105290ac | sha256sum` = `b3ccf28ea9451dd951db573ea45e647a437d5de43f9d5cee8975548bb7b3f213`; `git format-patch -1 105290ac --stdout | sha256sum` = `2b697024e349a524bb05cb18ec29a0dcef1a15f968c64dfe6501d66a02133935`.
- Tested integrated HEAD `0b1d3a1c3b4449147564d9077a2d8754f1f3ab66` (this evidence file is added by the following docs-only commit; code and tests are identical). The tree of the tested HEAD is in the pushed history: `git rev-parse 0b1d3a1c3b4449147564d9077a2d8754f1f3ab66^{tree}`.

## Commands (Windows, Python 3.13 host, uv-locked backend environment, Python 3.12 interpreter; run from the repository root of the tested HEAD)

```
py -3.13 -m uv run --project backend --locked --group dev pytest backend/tests/faucet/test_role_check.py -v -p no:cacheprovider
py -3.13 -m uv run --project backend --locked --group dev pytest backend/tests/faucet/test_role_check.py backend/tests/faucet/test_finish.py backend/tests/faucet/test_finish_sweep.py backend/tests/faucet/test_service.py backend/tests/faucet/test_eligibility.py backend/tests/faucet/test_discovery_port.py -q -p no:cacheprovider
py -3.13 -m uv run --project backend --locked --group dev pytest backend/tests/test_manifest_streams.py backend/tests/test_relay_manifest_binding.py backend/tests/test_a_relay.py backend/tests/test_sbom_blob_hash.py -q -p no:cacheprovider
```

## Results (log SHA-256 of the full local log files)

| Run | Result | Log SHA-256 |
|---|---|---|
| role check | 42 passed | `eb34ec6a59b9e1f89cf37de730e6df7e736cfffc60b305f3dbe0fc64bf3980b1` |
| Faucet unit suite (6 files, no database, no chain) | 321 passed | `c5b62399e6b4e592312be0cb5c150c151540da13bb3a35a196c4398a5832f99f` |
| adjacent: manifest streams, relay binding, relay, blob hash | 154 passed | `237b26aa514994ca45c579bd0d845c242fa7ec2065191add3baf302f866b36d5` |

Environment record SHA-256 `86345512d29490789b3da33f2bf93c6b44874b98af28c09581b7bcc298c3802c`. Not run: native Faucet (PostgreSQL and Anvil), ruff (not installed in the locked dev group). Nothing here executes the pinned-amount native run recorded at comment 7925487898.

## Role-check test names (log of the first command)

```
test_a_clean_deployment_passes_and_only_reads PASSED [  2%]
test_wrong_chain_fails PASSED   [  4%]
test_signer_without_the_minter_role_fails PASSED [  7%]
test_signer_holding_admin_anywhere_fails[\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1\xa1] PASSED [  9%]
test_signer_holding_admin_anywhere_fails[\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2\xa2] PASSED [ 11%]
test_signer_holding_admin_anywhere_fails[\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3\xa3] PASSED [ 14%]
test_signer_as_current_admin_fails PASSED [ 16%]
test_signer_as_pending_admin_fails PASSED [ 19%]
test_admin_drift_from_governance_fails PASSED [ 21%]
test_pending_admin_transfer_to_someone_else_fails PASSED [ 23%]
test_incompatible_privilege_fails PASSED [ 26%]
test_another_service_holding_the_minter_role_fails PASSED [ 28%]
test_holder_or_lane_collisions_fail_before_any_read[override0] PASSED [ 30%]
test_holder_or_lane_collisions_fail_before_any_read[override1] PASSED [ 33%]
test_holder_or_lane_collisions_fail_before_any_read[override2] PASSED [ 35%]
test_holder_or_lane_collisions_fail_before_any_read[override3] PASSED [ 38%]
test_holder_or_lane_collisions_fail_before_any_read[override4] PASSED [ 40%]
test_holder_or_lane_collisions_fail_before_any_read[override5] PASSED [ 42%]
test_holder_or_lane_collisions_fail_before_any_read[override6] PASSED [ 45%]
test_holder_or_lane_collisions_fail_before_any_read[override7] PASSED [ 47%]
test_an_unreadable_chain_fails_closed_without_detail[chain_id] PASSED [ 50%]
test_an_unreadable_chain_fails_closed_without_detail[has_role] PASSED [ 52%]
test_an_unreadable_chain_fails_closed_without_detail[default_admin] PASSED [ 54%]
test_an_unreadable_chain_fails_closed_without_detail[pending] PASSED [ 57%]
test_a_non_boolean_answer_is_unreadable PASSED [ 59%]
test_a_reader_without_the_methods_fails_closed PASSED [ 61%]
test_a_malformed_expectation_is_refused_at_construction[override0] PASSED [ 64%]
test_a_malformed_expectation_is_refused_at_construction[override1] PASSED [ 66%]
test_a_malformed_expectation_is_refused_at_construction[override2] PASSED [ 69%]
test_a_malformed_expectation_is_refused_at_construction[override3] PASSED [ 71%]
test_a_malformed_expectation_is_refused_at_construction[override4] PASSED [ 73%]
test_a_malformed_expectation_is_refused_at_construction[override5] PASSED [ 76%]
test_a_malformed_expectation_is_refused_at_construction[override6] PASSED [ 78%]
test_a_malformed_expectation_is_refused_at_construction[override7] PASSED [ 80%]
test_the_required_role_set_is_the_relay_lane_roles_other_than_the_faucet PASSED [ 83%]
test_the_complete_valid_role_set_is_accepted_and_every_role_is_read PASSED [ 85%]
test_an_empty_or_incomplete_role_set_is_refused_at_construction[other_signers0] PASSED [ 88%]
test_an_empty_or_incomplete_role_set_is_refused_at_construction[other_signers1] PASSED [ 90%]
test_an_empty_or_incomplete_role_set_is_refused_at_construction[other_signers2] PASSED [ 92%]
test_an_empty_or_incomplete_role_set_is_refused_at_construction[other_signers3] PASSED [ 95%]
test_an_unknown_or_extra_role_is_refused_at_construction PASSED [ 97%]
test_a_role_that_holds_the_minter_role_is_found_for_each_of_the_four_roles PASSED [100%]
============================= 42 passed in 0.17s ==============================
```

## Compatibility and gates

- `RoleExpectation` has no production caller; the only constructor outside `role_check.py` is the test fixture, now a complete four-role map. The change adds a construction check only: the read-only chain path and its fail-closed mapping (`UNREADABLE`, non-boolean answers, reader without methods) are unchanged, as are the admin-drift, signer-is-admin, minter-exclusivity and incompatible-privilege checks.
- The canonical set equals `{role.value for role in SignerRole} - {FAUCET_MINTER}` (asserted by a test); `QUOTE_SIGNER` and `PAUSER` hold no relay lane and keep their separate-key and role gates (`c-abi/ROLES_DEPLOYMENT.md`).

## Addendum: patch hash reconciliation (TV5 comment 7937871284)

The published hashes `b3ccf28e...` (`git diff 105290ac^ 105290ac`) and `2b697024...` (`git format-patch -1 105290ac --stdout`) were produced with Git 2.45.1.windows.1 in a repository where the automatic `core.abbrev` is 8 characters. TV5 got `b6df01b7...` and `f4fa26b9...` with Git 2.43.0 in a clean worktree. The cause is output rendering, not content: with `-c core.abbrev=8` the diff hash is `b3ccf28e...`, with `-c core.abbrev=7` it is `b6df01b7...`; `git format-patch` also ends with the Git version trailer, and with abbrev 7 and the trailer set to `2.43.0` it is `f4fa26b9...`. `core.autocrlf` (false, input, true) does not change these outputs and the patch contains no CR bytes. The published hashes are kept as recorded.

Canonical, abbreviation-independent patch: `git diff --full-index --no-color --no-ext-diff 105290ac^ 105290ac | sha256sum` = `7ddb1d3961242e64830fbfda9e5d0679107fb969729e7aaecfa7bc974f4af744` (13,542 bytes; identical to `git show --full-index --format= 105290ac`).
