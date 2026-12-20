# TV3 C05B finding 96bc6818 packet (JobEscrow.sol:259, unused-return)

Agent-assisted TV3 note, not a human review. Decision: DEC-P3-TV3-CACC-MANIFEST-02 section 1, option A (TV1, issue comment 7881129337).

**Status: candidate false positive. This is NOT an approved waiver.** No change to `contracts/src`, no inline suppression, no deployment change, no baseline or exclusion entry. The finding stays in the C05B report and stays unresolved until TV1 confirms a disposition after independent review.

## 1. Finding identity

| Field | Value |
|---|---|
| Scanner / gate | Slither 0.11.6, ruleset CACC-SLITHER-V1 (all detectors, fail-closed) |
| Detector | `unused-return` |
| Impact / confidence | Medium / Medium |
| Finding id | `96bc6818` |
| Location | `contracts/src/JobEscrow.sol:259` inside `_checkSignature` (lines 257-263); source tree unchanged from the scanned `contracts/src` tree `c0132ac0adb6fe89d2bc34ec686fe1733f3d2f1d` |
| Statement | `(address recovered, ECDSA.RecoverError err,) = ECDSA.tryRecover(digest, signature);` |
| What is unused | the third return value `errArg` (bytes32) |
| First recorded | `docs/development/handoffs/phase3/TV3_C05B_STATIC_ANALYSIS_EVIDENCE.md` line 58 |

## 2. ECDSA.tryRecover semantics (OpenZeppelin 5.6.1, `contracts/node_modules/@openzeppelin/contracts/utils/cryptography/ECDSA.sol`, package.json version 5.6.1)

| Lines | Behavior |
|---|---|
| 61-64 | `tryRecover(bytes32 hash, bytes memory signature) returns (address recovered, RecoverError err, bytes32 errArg)` (the overload `JobEscrow` calls) |
| 65-76 | exactly 65 bytes: loads r, s, v and calls the (hash, v, r, s) overload |
| 78 | any other length: `(address(0), InvalidSignatureLength, bytes32(signature.length))`; `errArg` is the length |
| 185-187 | `s` above `0x7FFF...5D576E7357A4501DDFE92F46681B20A0` (half the curve order): `(address(0), InvalidSignatureS, s)`; `errArg` is `s` |
| 190-193 | `ecrecover` returns `address(0)` (bad v, bad r, bad s, no point): `(address(0), InvalidSignature, bytes32(0))`; `errArg` is zero |
| 195 | success: `(signer, NoError, bytes32(0))`; `errArg` is zero |

Conclusion from the pinned source: `errArg` carries no acceptance information. It is a diagnostic payload that exists so `_throwError` (the reverting `recover` variant) can build the matching custom error. `err` alone tells accepted (`NoError`) from rejected (everything else), and on every error path `recovered` is `address(0)`.

## 3. Code path

`fund(Quote calldata, bytes calldata)` (`JobEscrow.sol:133`) is the only caller of `_checkSignature` (line 138). Order inside `fund`: payer equals `msg.sender`, not paused, non-zero escrow id and amount, escrow unused, then `_checkSignature`, then deployment id, provider, expiry, TTL, then state writes (line 144 onward) and the token pull. `_checkSignature` computes the EIP-712 digest (line 258), calls `tryRecover` (line 259) and reverts `InvalidQuoteSignature` when `err != NoError` or the recovered address does not hold `QUOTE_SIGNER_ROLE` now (lines 260-262). A signer that lost the role is marked retired by `_revokeRole` (line 251-254) and fails `hasRole`, so it is refused too. Nothing the check discards can change the outcome: acceptance needs `err == NoError` and a role holder, and neither depends on `errArg`.

## 4. Tests

New file `contracts/test/JobEscrowQuoteSignature.t.sol` (existing tests untouched). Every refusal asserts: exact revert selector `InvalidQuoteSignature`, no log emitted (recorded logs length 0), full state snapshot unchanged (escrow record, `totalHeld`, action digest, balances of escrow/payer/payee, allowance, pause flag), escrow state `NONE`. Each refusal test then funds with the genuine signature on the same quote to show the refusal was caused by the tampered signature only.

| Test | Covers |
|---|---|
| `test_valid_authorized_signature_funds` | valid signature of the authorized signer succeeds, `EscrowFunded` emitted |
| `test_signature_length_is_exactly_65`, `test_empty_signature`, `test_signature_one_byte_short_and_long`, `test_erc2098_compact_signature_is_refused` | lengths 0, 1, 64, 66, 97, 130, 1024, empty, 65+65, 64-byte ERC-2098 form |
| `test_high_s_malleable_twin_is_refused`, `test_s_at_the_boundary` | high-s twin (control: raw `ecrecover` recovers the real signer from it), s = n/2+1, max, n |
| `test_invalid_recovery_id` | v in 0, 1, 2, 26, 29, 255, and the opposite valid v |
| `test_zero_recovered_address`, `test_garbage_r_and_s` | `ecrecover` zero address (r=s=0, r=n), garbage r and s |
| `test_valid_signature_by_unauthorized_signer`, `test_valid_signature_by_a_non_signer_role_holder` | valid signature without `QUOTE_SIGNER_ROLE`, including a `BINDER_ROLE` holder |
| `test_valid_signature_by_retired_signer` | role revoked; stays refused after a replacement signer is granted |
| `test_error_result_is_refused_even_if_the_zero_address_held_the_role` | governance misgrant of the role to `address(0)`: failed recoveries are still refused, so the `err` check is load-bearing |
| `test_each_quote_field_is_bound_by_the_signature` | mutation of each of the 8 Quote fields after signing |
| `testFuzz_any_non_canonical_signature_is_refused` (bytes) | arbitrary bytes other than the canonical signature |
| `testFuzz_any_65_byte_signature_other_than_the_canonical_one_is_refused` | arbitrary r, s, v |
| `testFuzz_a_flipped_byte_of_the_genuine_signature_is_refused` | one flipped byte anywhere in the genuine signature |
| `testFuzz_signature_of_any_non_authorized_key_is_refused` | genuine signature of any other key |

Results (forge 1.10.1, solc 0.8.34, each fuzz test 512 runs per `foundry.toml`):

| Command | Result |
|---|---|
| `forge fmt --check` | PASS (exit 0) |
| `forge build` | PASS (exit 0) |
| `forge test --match-path test/JobEscrowQuoteSignature.t.sol` | PASS, 19 passed, 0 failed |
| `forge test` (full) | PASS, 26 suites, 219 passed, 0 failed, 0 skipped |

Mutation checks, run locally and reverted (`git diff` of `contracts/src` empty afterwards): removing the `err != NoError` term makes `test_error_result_is_refused_even_if_the_zero_address_held_the_role` fail ("next call did not revert as expected"), so the tests detect loss of the `err` check. This was a throwaway local edit, not a proposed change.

## 5. Candidate false-positive argument

1. `errArg` is diagnostic only (section 2): it is `bytes32(0)` on the success path and on the zero-address path, the length on the length error, and `s` on the S error. It is never needed to decide acceptance.
2. The code consumes the two values that matter: `err` is compared with `NoError`, and `recovered` is checked against `QUOTE_SIGNER_ROLE`. Every non-`NoError` result reverts `InvalidQuoteSignature`; no error kind is silently accepted.
3. On every error path `recovered` is `address(0)`. The explicit `err` check matters even so: a mistaken role grant to `address(0)` would otherwise authorize all failed recoveries (test above).
4. The unused value cannot cause state change, fund loss or authorization bypass: the call is `view`, runs before any state write in `fund`, and a refusal reverts the whole transaction.
5. Slither's `unused-return` rule flags any dropped return value and cannot know that the dropped one is a diagnostic payload. In the reverting `recover` variant OpenZeppelin forwards `errArg` to `_throwError`; here the failure is intentionally the single C-ABI error `InvalidQuoteSignature`, which carries no argument.

Residual risk: none identified for this finding. Not claimed: this is not an audit of the rest of `JobEscrow`, and it does not cover the other ten unresolved High/Medium findings in the C05B report.

## 6. Review requests

1. TV5 (independent): review the exact finding (id, detector, line), the OpenZeppelin 5.6.1 lines in section 2, the code path in section 3 and the tests in section 4, including re-running `forge test --match-path test/JobEscrowQuoteSignature.t.sol` and the full suite on the exact candidate.
2. TV2 (optional): a second technical reading of sections 2 and 5.
3. TV1: after independent review, confirm or reject the narrow disposition for `96bc6818`. Until then the finding remains unresolved and the C05B result stays BLOCKED.

Not requested and not done: source rewrite, `slither-disable` comment, detector exclusion, baseline entry, severity downgrade, deployment or ABI/bytecode change.
