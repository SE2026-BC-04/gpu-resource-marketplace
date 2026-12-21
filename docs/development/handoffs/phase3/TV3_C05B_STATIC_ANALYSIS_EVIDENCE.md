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
| Tool lock | `contracts/tools/static-analysis/requirements.lock` (uv 0.13.4, `--universal --generate-hashes`, 48 pinned packages (corrected in section 6; earlier text said 50), every one hashed; file sha256 `7db33555a219931d4d1818a9f9c10afb2fb259258ecd60491c787b014c62ea99`); installed with `uv pip install --require-hashes --no-deps` into a throwaway venv outside the repo |
| Compiler | forge 1.10.1 (`7c15a1dd`) runs `forge build --build-info`; solc 0.8.34, Cancun, optimizer 200 runs, remappings of `foundry.toml`; OpenZeppelin 5.6.1 from `npm ci --ignore-scripts`. `forge` auto-detect is off, so solc came from Foundry's own pinned download; build-info reports `solcVersion` 0.8.34 and the wrapper fails on any other value |
| Config | `contracts/tools/static-analysis/slither.config.json` (sha256 `5dae761ad63512ee3ec8d2b422ea2ab5ec3cb225df85cd4ef2c953c0cc8242fa`): all detectors, no exclude/include list, no severity exclusions, no path filter, no inline suppression; `--fail-none` is passed so the wrapper, not Slither's exit code, decides |
| Command | `node tools/static-analysis/run_slither.mjs --slither <venv>/Scripts/slither.exe --report tools/static-analysis/reports/cacc-slither-v1.json` (run in `contracts/`, forge on PATH) |
| Exit status | 1 (gate FAIL, unresolved High/Medium); 0 would be PASS, 2 is ERROR |
| Scope | 5 first-party files compiled and checked against `src/**/*.sol`: ActionDigest, ComputeToken, GPURegistry, JobEscrow, ResultAnchor; 35 sources in total, 34 contracts analyzed, inherited/imported OpenZeppelin resolved |
| Detectors | 101 listed by `--list-detectors-json`; Slither's run line reports 102 detectors. The extra one is the `backdoor` example detector, which Slither registers and runs but deliberately omits from the listing; proven in section 6.1. Inventory below is the 101 listed |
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

`node --test tools/static-analysis/run_slither.test.mjs`: 13 tests, 13 pass at the time of the first scan; 35 tests, 35 pass after the C05C additions of section 6.3. Positive control (a synthetic High finding
fails), Medium of any confidence fails, vendor Medium fails, Low/Informational/Optimization alone pass, a disposition
without approver and approval reference does not resolve a finding, a malformed or failed report is an error, and with a
fake scanner: clean scan exit 0, High exit 1, compile error exit 2, exit 0 with no report exit 2, malformed JSON exit 2,
skipped detector exit 2, source missing from the build exit 2, wrong solc exit 2. No vulnerable production code exists.

## 5. Limits and next gate

- Run on Windows only; the lock is `--universal` but a Linux run was not made (BLOCKED here, see section 6.4 for the exact CI step and the expected evidence). TV5 owns CI integration into the
  existing contracts job (not done here, shared workflow untouched). The CI job needs Python 3.13 and `uv pip install
  --require-hashes --no-deps -r contracts/tools/static-analysis/requirements.lock`.
- The scan must be re-run on the final integrated candidate and the exact RC; independent review is still required.
- Needed from TV1: a decision on the 11 unresolved findings, or a `contracts/src` change that removes the first-party one
  (which would be a new deployment under the C-ABI freeze, not made here). The vendor findings need either an approved
  disposition or an approved scope rule, not a baseline.
- The 102 versus 101 detector count difference is explained and proven in section 6.1 (`backdoor` example detector).
- Fuzz 512 and invariant 256 x 64 minimums are unchanged.

## 6. C05C reconciliation (TV1 DEC-P3-TV3-CACC-MANIFEST-02 section 3; base `2bb596f8`, Windows)

Verdict is unchanged: **BLOCKED**, 11 unresolved High/Medium, `dispositions.json` empty, no waiver, no baseline, no path
filter, no severity change, no tool version change, `contracts/src` untouched. The 10 vendor findings are packaged for
independent review in `TV3_C05B_OZ_FINDINGS_PACKET.md`; that packet and the new differential test are evidence, not a
disposition. Rerun of the real gate on this base reproduces `reports/cacc-slither-v1.json` byte for byte (same 83 findings,
same ids, exit 1).

### 6.1 Detector count 101 listed versus 102 reported: explained, none skipped

Pinned Slither 0.11.6 was reinstalled into a throwaway venv outside the repository with
`uv pip install --require-hashes --no-deps -r requirements.lock` (48 packages, `slither --version` = 0.11.6).

| Source | Count | Note |
|---|---|---|
| `slither --list-detectors-json` | 101 | `output_detectors_json` in `slither/utils/command_line.py` has an explicit `if argument == "backdoor": continue` ("dont show the backdoor example") |
| Detector classes in `slither.detectors.all_detectors` | 102 | |
| `slither.__main__.get_detectors_and_printers()` (what the CLI registers for `detectors_to_run: all`) | 102 | no duplicate `ARGUMENT` |
| Detectors instantiated and run by a real `Slither(...).run_detectors()` over this project, after registering all 102 | 102 | result groups = 102 |
| Wrapper "analyzed (34 contracts with 102 detectors)" | 102 | |

Diffs: registered minus listed = `{backdoor}`; listed minus registered = `{}`; ran minus listed = `{backdoor}`; listed
minus ran = `{}`. So every one of the 101 listed detectors ran, and the 102nd is
`slither.detectors.examples.backdoor.Backdoor` (impact High, confidence High, "Function named backdoor (detector
example)"), which reports a function whose name contains `backdoor`. It produced no finding here (no such function, and
the report's finding checks never include it). Conclusion: no detector was skipped; the difference is a hidden example
detector, not an upstream inconsistency in the run.

Wrapper change (W40, answering the TV5 P2 on `run_slither.mjs`): the old check `ran < shipped` accepted 102 ran / 101
shipped without reconciliation and could not tell a hidden extra from an unexplained one. The wrapper now fails closed in
both directions. The hidden set is pinned in the wrapper as `HIDDEN_DETECTORS = ["backdoor"]` and the run is accepted only
when `ran == shipped + hidden.length` (102 == 101 + 1); any other count (a skip, or an unexplained extra) is a GateError
`detector count mismatch`. The pinned tool exposes only the count of detectors that ran (the `analyzed (N contracts with M
detectors)` line); the raw JSON carries findings, not detector names, and `--list-detectors-json` hides `backdoor`, so
the run-time check cannot compare the full name sets and is the strictest count equality. Names are enforced where they
are visible: every finding's `check` must be a shipped detector or the pinned hidden one (`unknown detector in results`),
the listing must have unique non-empty names and must not already contain a hidden name, and an empty, missing or
malformed hidden set is a GateError. The full name-set proof (ran minus listed = `{backdoor}`, listed minus ran = `{}`) stays
the offline record in the table above. No change to the lock, tool version, `slither.config.json`, `dispositions.json`
(empty), severity handling or `contracts/src`. The real gate was NOT_RUN for this change (Slither is not installed in this
worktree); the committed report is untouched, and its figures (102 ran, 101 shipped) satisfy the new equality.

### 6.2 Hashed lock and platform markers

`requirements.lock` (sha256 `7db33555a219931d4d1818a9f9c10afb2fb259258ecd60491c787b014c62ea99`, unchanged since
`d5e1cece`) was parsed:

- 48 packages, 1850 `--hash=sha256:` entries, every package has at least one hash; no editable, VCS or URL requirement.
- `uv pip compile requirements.in --universal --generate-hashes --python-version 3.13` (uv 0.13.4) recompiled into a
  scratch file is identical to the committed lock apart from the header comment lines.
- Marker-conditioned packages: 3 of 48.

| Package | Marker |
|---|---|
| `cytoolz 1.2.0` | `implementation_name == 'cpython'` |
| `toolz 1.2.0` | `implementation_name == 'cpython' or implementation_name == 'pypy'` |
| `pywin32 312` | `sys_platform == 'win32'` |

Evaluated with `packaging.markers`: Windows/CPython installs 48, Linux/CPython installs 47 (no `pywin32`), macOS/CPython
47. The Windows venv has exactly 48 packages (`uv pip list`).

The earlier "50 packages" in section 1 and the "50 versus 48 installed on Windows" difference is a documentation
miscount, not a lock defect: the lock has had 48 packages in both commits that touched it (`ee768ecb`, `d5e1cece`), and 48
were installed. The correct figures are 48 locked, 48 installed on Windows, 47 expected on Linux.

### 6.3 Wrapper tests

`run_slither.test.mjs` only gained tests (existing 13 unchanged): 22 new, total 35. `node --test
tools/static-analysis/run_slither.test.mjs` result at C05C: 35 tests, 35 pass, 0 fail, 0 skipped (W40 adds 7 count/name regressions: 42 tests, 42 pass). New negative/control cases:
wrong scanner version, failing `--version`, unrunnable scanner binary, failing detector listing, empty and non-JSON
inventory, missing "analyzed" summary line, one extra detector run (accepted, documents section 6.1), `success: false`
report, report with a scanner error, missing `out/build-info`, no first-party Solidity, no solc pin, malformed and
non-array dispositions, absolute local path scrubbed from findings, unclassified High finding fails, mixed src/vendor
finding is first-party, wrong detector or blank/non-string disposition fields never resolve a finding, one disposition
resolves only its own id, a resolved finding stays in the report, shipped config has no exclusion/filter/baseline,
shipped dispositions are empty, and the lock has 48 hashed exact pins with exactly the 3 markers above.

### 6.4 Linux run: BLOCKED here, exact CI step and expected evidence for TV5

No Linux host is available in this environment, so the Linux scan is **NOT_RUN**. Workflows were not edited. Suggested
step for the existing contracts job (TV5 integrates; coordinate shared workflow policy with TV1; no `continue-on-error`,
no `if: always()` skip, no allowed failure):

```
- uses: actions/setup-python@<pinned sha>        # python-version: "3.13"
- name: Install pinned Slither (hash-checked)
  run: |
    python -m pip install uv==0.13.4
    uv venv "$RUNNER_TEMP/slither-venv" --python 3.13
    uv pip install --python "$RUNNER_TEMP/slither-venv/bin/python" --require-hashes --no-deps \
      -r contracts/tools/static-analysis/requirements.lock
- name: Static analysis (CACC-SLITHER-V1)
  working-directory: contracts
  run: |
    npm ci --ignore-scripts
    node --test tools/static-analysis/run_slither.test.mjs
    node tools/static-analysis/run_slither.mjs \
      --slither "$RUNNER_TEMP/slither-venv/bin/slither" \
      --report "$RUNNER_TEMP/cacc-slither-v1.linux.json"
- name: Upload sanitized report
  if: always()          # upload only; the gate step above is what fails the job
  uses: actions/upload-artifact@<pinned sha>
  with: { name: cacc-slither-v1-linux, path: ${{ runner.temp }}/cacc-slither-v1.linux.json }
```

forge 1.10.1 must be the one already installed by the job (`contracts/foundry-toolchain.txt`). The wrapper's exit status
is the job result; 0 is the only pass.

Expected evidence from the Linux run for the reviewer:

| Check | Expected |
|---|---|
| installed Python packages | 47 (the 48 minus `pywin32`); `uv pip list` count and `slither --version` = 0.11.6 |
| wrapper line | `detectors: 102 ran, 101 shipped`; `solc 0.8.34`; 5 first-party files |
| counts | first-party High 0 / Medium 1 / Low 4 / Informational 1; vendor High 1 / Medium 9 / Low 9 / Informational 58; total 83 |
| findings | same 83 ids as `reports/cacc-slither-v1.json`; the report diff against the committed Windows report should be empty (ids are content hashes, paths are repo-relative); any difference is a finding to explain, not to ignore |
| result | `RESULT: FAIL (unresolved High/Medium)`, exit 1, until TV1-approved dispositions exist; the job stays red; no acceptance |
| node tests | 35 pass |
| after approved dispositions only | exit 0, every disposition names id, detector, rationale, approver and approval reference |

The scan must also be re-run on the final integrated candidate and the exact RC.

### 6.5 Commands run for this reconciliation

| Command | Result |
|---|---|
| `npm ci --ignore-scripts` (contracts) | PASS, 0 vulnerabilities |
| `npm pack @openzeppelin/contracts@5.6.1` (scratch) integrity vs lock | PASS (match); `Math.sol` identical to installed |
| `forge fmt --check` | PASS |
| `forge build` | PASS (warnings only) |
| `forge test --match-path test/OzMathMulDivDifferential.t.sol` | PASS, 18 passed, 0 failed (fuzz runs 512 each) |
| `node --test tools/static-analysis/run_slither.test.mjs` | PASS, 35 of 35 |
| `node tools/static-analysis/run_slither.mjs` with the reinstalled Slither | exit 1 as expected (FAIL, 11 unresolved), report identical to the committed one |
| Detector listing/registration/run diff (Python, scratch) | PASS, 102 run, extra = `backdoor` |
| Lock parse and `uv pip compile` regeneration (scratch) | PASS, identical but for the header |
| Linux run | NOT_RUN (BLOCKED, no Linux host) |
| Upstream `v5.6.1` tag comparison of `Math.sol` | NOT_RUN |

## 7. Per-finding dispositions (TV1 D1)

Agent-assisted TV3 note, not a human review. This section records, and does not extend, the decision. Decision:
DEC-P3-CACC-DISPOSITION-03 D1 (TV1, thangSy221105), https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7905572099. TV1 approved eleven exact per-finding
dispositions, each `FALSE_POSITIVE`; commit `d92cd844` recorded them in `contracts/tools/static-analysis/dispositions.json`
with 45 wrapper tests. The pinned scanner, detector inventory, severities and config are unchanged. There is no blanket
exclusion, suppression or baseline: the original detector and severity stay visible in the report.

### 7.1 The eleven rows

| ID (first 8) | Detector, impact/confidence | Location | Decision | Evidence pointers |
|---|---|---|---|---|
| `321d1fef` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (247, 274) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `3e21bbc4` | divide-before-multiply, Medium/Medium | vendor `Math.sol#317-363` (339, 341-348), `invMod` | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `46101a43` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 268) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `65314471` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 259) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `684a2449` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 266) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `7a163fd4` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 267) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `96bc6818` | unused-return, Medium/Medium | first-party `src/JobEscrow.sol#257-263` (259) | FALSE_POSITIVE | `TV3_C05B_FINDING_96BC6818_PACKET.md`; `contracts/test/JobEscrowQuoteSignature.t.sol` 19/19; TV5 comment 7888041882 |
| `b635b994` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 264) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `cb31e5c0` | incorrect-exp, High/Medium | vendor `Math.sol#206-277` (259) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `d92beaa2` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 263) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |
| `df415df7` | divide-before-multiply, Medium/Medium | vendor `Math.sol#206-277` (244, 265) | FALSE_POSITIVE | `TV3_C05B_OZ_FINDINGS_PACKET.md`; `contracts/test/OzMathMulDivDifferential.t.sol` 18/18; TV5 comment 7888041882 |

Full ids are in `dispositions.json` (64 hex characters each; the first 8 characters above are unique within the 83
findings). OpenZeppelin rows also cite OpenZeppelin Contracts 5.6.1 (lock integrity `sha512-Ly6SlsVJ3mj+...`) and installed
`Math.sol` SHA-256 `bdfdbe133991c0c78042957ff5cd97167926fcaf6d15664f3835a076cb066457`. The reviewer is TV5 for every row;
the approver is TV1.

### 7.2 Revalidation on candidate `d92cd844`

| Check | Result |
|---|---|
| High/Medium ids in the offline report `reports/cacc-slither-v1.json` versus `dispositions.json` | PASS: the same 11 ids |
| High/Medium ids in the real Linux CI report (run 50778618549, artifact `cacc-slither-v1-linux`) versus `dispositions.json` | PASS: the same 11 ids; all 83 ids equal the offline report |
| Installed `Math.sol` SHA-256 after `npm ci --ignore-scripts` | PASS: `bdfdbe13...6457`, equal to the value in the dispositions (computed by TV3 on a separate checkout) |
| Lock integrity | PASS: `contracts/package-lock.json` pins OpenZeppelin Contracts 5.6.1 with the integrity value cited in the dispositions |
| Foundry in the same CI run (contracts job, before the scanner step) | 237/237 PASS, read from the CI log |

Not re-run in this documentation commit: the scanner, forge, and the wrapper tests (docs only).

### 7.3 What is NOT claimed

- A CI run with the dispositions applied on the exact head: **NOT_RUN** until a run is linked. The CI run above scanned
  without the dispositions and its gate was red, as expected.
- No acceptance of static analysis. Status stays as recorded elsewhere; TV5 has not yet independently checked the recorded
  rows against `dispositions.json`, and a TV1 or reviewer acceptance of the final candidate is separate.
- Nothing about Low or Informational findings changes (section 7.4).

### 7.4 Low and Informational review status

The review record is still section 3.2 (first-party) and section 3.3 (vendor); the dispositions do not touch them. The CI
report has 13 Low + 59 Informational = 72. Coverage check against the CI report:

| Group | In the CI report | Covered by | Status |
|---|---|---|---|
| First-party timestamp, Low | 4 | 3.2 rows `1cf861ba`, `08ff68d9`, `f8035f2d`, `f0c26f91` | covered |
| First-party pragma, Informational | 1 | 3.2 row `3b017a98` | covered |
| Vendor timestamp, Low | 9 | 3.3 | covered |
| Vendor assembly, Informational | 45 | 3.3 | covered |
| Vendor too-many-digits, Informational | 7 | 3.3 | covered |
| Vendor solc-version, Informational | 4 | 3.3 | covered |
| Vendor naming-convention, Informational | 2 | 3.3 | covered |
| Total | 72 | | 0 OPEN by count and detector; the 3.2/3.3 dispositions remain NO_ACTION for reviewer confirmation, not independently confirmed |

### 7.5 Drift rule

Any change of a finding id, the OpenZeppelin version or lock integrity, the installed `Math.sol` hash, a scanned path or
the scanner, config or detector set invalidates the affected row until it is reviewed again. A new High or Medium finding
is not covered by any row.

### 7.6 Committed offline report

`contracts/tools/static-analysis/reports/cacc-slither-v1.json` is unchanged by this commit and by `d92cd844`. It still
shows the pre-disposition scan (`gate.passed` false, 11 unresolved). It is not regenerated and not edited here; the
wrapper applies the dispositions at run time.
