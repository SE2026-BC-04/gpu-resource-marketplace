# TV3 C05B / C-ACC static-analysis evidence (CACC-SLITHER-V1)

Agent-assisted TV3 note, not a human review. Decision: DEC-P3-CACC-STATIC-01 (TV1, D9, issue comment 7872290616).
Verdict: **ERROR/BLOCKED for acceptance.** The pinned scanner compiled and analyzed the real project, but the gate has
11 unresolved High/Medium findings (1 first-party Medium, 1 vendor High, 9 vendor Medium). Static analysis is NOT PASS.
No waiver was taken: the decision requires TV1 approval after independent reviewer input.

## 1. Run record

| Item | Value |
|---|---|
| Base (merge-base with origin/main) | `6f16290dc5b3a143069f9f3b1548c40f703276d3` |
| Tested HEAD | `ee768ecb6b89eada8dff484603b46cf064d477f7` (branch `wip/tv3-w28-slither`; the tool commit on top of `6db2a86d7d218e3f0d43c0046599e0fdc562d802`) |
| Tested tree | `0d842290b90cb84e0db46c2a24f4d980996bddbb`; `contracts/src` tree `c0132ac0adb6fe89d2bc34ec686fe1733f3d2f1d` (unchanged from `6db2a86d`) |
| Scanner | slither-analyzer 0.11.6 on Python 3.13.17, crytic-compile 0.4.2, solc-select 1.2.0 (installed, not used for compiling) |
| Tool lock | `contracts/tools/static-analysis/requirements.lock` (uv 0.13.4, `--universal --generate-hashes`, 50 pinned packages, every one hashed; file sha256 `3900843c713c7cc19e0d28bd6fcdde5b08eb78c7c9f4f219eda4b0392f8f3dda1`); installed with `uv pip install --require-hashes --no-deps` into a throwaway venv outside the repo |
| Compiler | forge 1.10.1 (`7c15a1dd`) runs `forge build --build-info`; solc 0.8.34, Cancun, optimizer 200 runs, remappings of `foundry.toml`; OpenZeppelin 5.6.1 from `npm ci --ignore-scripts`. `forge` auto-detect is off, so solc came from Foundry's own pinned download; build-info reports `solcVersion` 0.8.34 and the wrapper fails on any other value |
| Config | `contracts/tools/static-analysis/slither.config.json` (sha256 `5dae761ad63512ee3ec8d2b422ea2ab5ec3cb225df85cd4ef2c953c0cc8242fa`): all detectors, no exclude/include list, no severity exclusions, no path filter, no inline suppression; `--fail-none` is passed so the wrapper, not Slither's exit code, decides |
| Command | `node tools/static-analysis/run_slither.mjs --slither <venv>/Scripts/slither.exe --report tools/static-analysis/reports/cacc-slither-v1.json` (run in `contracts/`, forge on PATH) |
| Exit status | 1 (gate FAIL, unresolved High/Medium); 0 would be PASS, 2 is ERROR |
| Scope | 5 first-party files compiled and checked against `src/**/*.sol`: ActionDigest, ComputeToken, GPURegistry, JobEscrow, ResultAnchor; 35 sources in total, 34 contracts analyzed, inherited/imported OpenZeppelin resolved |
| Detectors | 101 shipped by `--list-detectors-json`; Slither's own run line reports 102 detectors. The extra one is not named by the listing (unexplained upstream difference); the wrapper requires ran >= shipped. Inventory below |
| Report | `contracts/tools/static-analysis/reports/cacc-slither-v1.json` (sanitized: relative paths, no absolute paths, no timestamps) |

Detector inventory (101): abiencoderv2-array, arbitrary-send-erc20, array-by-reference, encode-packed-collision,
incorrect-shift, msg-value-in-nonpayable, multiple-constructors, name-reused, protected-vars, public-mappings-nested, rtlo,
shadowing-state, suicidal, uninitialized-state, uninitialized-storage, unprotected-upgrade, arbitrary-send-erc20-permit,
arbitrary-send-eth, controlled-array-length, controlled-delegatecall, delegatecall-loop, incorrect-exp, incorrect-return,
msg-value-loop, reentrancy-balance, reentrancy-eth, return-leave, storage-array, unchecked-transfer, weak-prng,
domain-separator-collision, enum-conversion, erc20-interface, erc721-interface, incorrect-equality, locked-ether,
mapping-deletion, pyth-deprecated-functions, pyth-unchecked-confidence, pyth-unchecked-publishtime, shadowing-abstract,
tautological-compare, tautology, write-after-write, boolean-cst, chronicle-unchecked-price, constant-function-asm,
constant-function-state, divide-before-multiply, gelato-unprotected-randomness, out-of-order-retryable, reentrancy-no-eth,
reused-constructor, tx-origin, unchecked-lowlevel, unchecked-send, uninitialized-local, unused-return,
chainlink-feed-registry, incorrect-modifier, optimism-deprecation, shadowing-builtin, shadowing-local,
uninitialized-fptr-cst, variable-scope, void-cst, calls-loop, events-access, events-maths, incorrect-unary,
missing-zero-check, reentrancy-benign, reentrancy-events, return-bomb, timestamp, assembly, assert-state-change,
boolean-equal, cyclomatic-complexity, deprecated-standards, erc20-indexed, function-init-state, incorrect-using-for,
low-level-calls, missing-inheritance, naming-convention, pragma, redundant-statements, solc-version,
unimplemented-functions, unindexed-event-address, unused-state, costly-loop, dead-code, reentrancy-unlimited-gas,
too-many-digits, cache-array-length, constable-states, external-function, immutable-states, var-read-using-this.

## 2. Counts (83 findings)

| Scope | High | Medium | Low | Informational | Optimization |
|---|---|---|---|---|---|
| First-party (`src/`) | 0 | 1 | 4 | 1 | 0 |
| Vendor only (`node_modules/@openzeppelin`) | 1 | 9 | 9 | 58 | 0 |
| Unclassified | 0 | 0 | 0 | 0 | 0 |
| Total | 1 | 10 | 13 | 59 | 0 |

## 3. Triage

### 3.1 Unresolved High/Medium (BLOCKERS, not waived)

| ID | Detector, impact/confidence | Location | Assessment | Disposition |
|---|---|---|---|---|
| `96bc6818` | unused-return, Medium/Medium | `contracts/src/JobEscrow.sol:257-263`, call at line 259 (`_checkSignature`) | `ECDSA.tryRecover` returns `(recovered, err, errArg)`; line 259 binds the first two and drops `errArg`, a bytes32 that only qualifies `InvalidSignatureS`/`InvalidSignatureLength`. `err` is checked on the next line and any non-`NoError` reverts `InvalidQuoteSignature`. Probable false positive, no exploit seen. | BLOCKER: unresolved until TV1 approves a narrow disposition after independent review. No change to `contracts/src` (C-ABI frozen). |
| `cb31e5c0` | incorrect-exp, High/Medium | vendor `Math.sol` `mulDiv` lines 206-277 (xor at 259) | OpenZeppelin `mulDiv` seeds its Newton-Raphson inverse with `(3 * denominator) ^ 2`; the xor is intended (Remco Bloemen's algorithm). Probable upstream false positive; not verified against first-party call paths. | BLOCKER: unresolved until TV1 approval. |
| `321d1fef`, `46101a43`, `65314471`, `684a2449`, `7a163fd4`, `b635b994`, `d92beaa2`, `df415df7` | divide-before-multiply, Medium/Medium (8) | vendor `Math.sol` `mulDiv` lines 206-277 (division at 244, multiplications at 247-274) | Full-precision 512-bit mulDiv: the division produces `denominator / twos` and the later multiplications look like exact modular steps. Probable false positive, not proven here. | BLOCKER each: unresolved until TV1 approval. |
| `3e21bbc4` | divide-before-multiply, Medium/Medium | vendor `Math.sol` `invMod` lines 317-363 (division 339, multiplication 341) | Extended Euclid step, quotient used exactly. Probable false positive, not proven here. | BLOCKER: unresolved until TV1 approval. |

A vendor-only High/Medium finding is classified separately as vendor, but the wrapper still counts it as unresolved
because the decision allows an exception only with detector, exact location, reasoning, a regression or proof, and TV1
approval. `contracts/tools/static-analysis/dispositions.json` ships empty. An entry counts only if it names the finding id
and detector and has non-empty rationale, `approved_by` and `approval_ref`.

### 3.2 First-party Low and Informational

| ID | Detector, impact/confidence | Location | Rationale | Disposition |
|---|---|---|---|---|
| `1cf861ba` | timestamp, Low/Medium | `JobEscrow.sol` `fund`, lines 133-159 (checks at 141, 142) | Quote expiry and TTL ceiling are wall-clock deadlines by design. A validator can move `block.timestamp` by seconds only; the TTL is minutes or more. Existing expiry tests were not re-read for this note. | NO_ACTION, by design; for reviewer confirmation. |
| `08ff68d9` | timestamp, Low/Medium | `JobEscrow.sol` `bind`, 161-177 (check at 170) | Same: binding refused at or after `expiresAt`. | NO_ACTION, by design. |
| `f8035f2d` | timestamp, Low/Medium | `JobEscrow.sol` `reclaimExpired`, 180-191 (check at 184) | Same: reclaim only after `expiresAt`; early reclaim is refused. | NO_ACTION, by design. |
| `f0c26f91` | timestamp, Low/Medium | `ComputeToken.sol` `mintClaim`, 54-72 (checks at 61, 62) | Claim epoch is `block.timestamp / 86400` and expiry is a deadline; a few seconds of drift can only move a claim across the epoch edge, which the claim-epoch rule already treats as the authoritative boundary. | NO_ACTION, by design. |
| `3b017a98` | pragma, Informational/High | all five `src/*.sol` pragma lines plus OpenZeppelin pragmas | First-party files use the exact `0.8.34`; OpenZeppelin uses ranges. The project compiles with the single pinned solc, so the mix is informational. | NO_ACTION. |

### 3.3 Vendor Low and Informational (OpenZeppelin 5.6.1, not a first-party finding)

| Detector | Count, impact | Rationale | Disposition |
|---|---|---|---|
| timestamp | 9, Low | `AccessControlDefaultAdminRules` delay logic uses `block.timestamp` by design | NO_ACTION (vendor) |
| assembly | 45, Informational | inline assembly in audited OpenZeppelin libraries | NO_ACTION (vendor) |
| too-many-digits | 7, Informational | long masks in `Bytes`, `Math`, `ShortStrings` | NO_ACTION (vendor) |
| solc-version | 4, Informational | OpenZeppelin version ranges, not our pin | NO_ACTION (vendor) |
| naming-convention | 2, Informational | `EIP712._EIP712Name`, `_EIP712Version` names | NO_ACTION (vendor) |

No Optimization findings. No detector flagged reentrancy, delegatecall, arbitrary send, tx-origin, weak PRNG, unchecked
transfer or low-level call in first-party code.

## 4. Gate checks of the wrapper

`node --test tools/static-analysis/run_slither.test.mjs`: 13 tests, 13 pass. Positive control (a synthetic High finding
fails), Medium of any confidence fails, vendor Medium fails, Low/Informational/Optimization alone pass, a disposition
without approver and approval reference does not resolve a finding, a malformed or failed report is an error, and with a
fake scanner: clean scan exit 0, High exit 1, compile error exit 2, exit 0 with no report exit 2, malformed JSON exit 2,
skipped detector exit 2, source missing from the build exit 2, wrong solc exit 2. No vulnerable production code exists.

## 5. Limits and next gate

- Run on Windows only, one scan; the lock is `--universal` but a Linux run was not made. TV5 owns CI integration into the
  existing contracts job (not done here, shared workflow untouched). The CI job needs Python 3.13 and `uv pip install
  --require-hashes --no-deps -r contracts/tools/static-analysis/requirements.lock`.
- The scan must be re-run on the final integrated candidate and the exact RC; independent review is still required.
- Needed from TV1: a decision on the 11 unresolved findings, or a `contracts/src` change that removes the first-party one
  (which would be a new deployment under the C-ABI freeze, not made here). The vendor findings need either an approved
  disposition or an approved scope rule, not a baseline.
- The 102 versus 101 detector count difference is recorded, not explained.
- Fuzz 512 and invariant 256 x 64 minimums are unchanged.
