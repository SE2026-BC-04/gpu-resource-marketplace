# TV3 Phase 2C delivery report (TV3-P2C-17)

**Updated at main `05f342f15a6e919ee664bb2dea74336548a5b9f6`, 2026-12-02.** Docs only. SHAs, CI results and reviews were read from the GitHub API; test counts come from runs on this SHA. This report is not an approval, an owner ACK, a coding authorization or a runtime activation. Dates are UTC.

**Closeout, 2026-12-02:** updated after the [TV1 review of #117](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593) (AI-assisted lead record, not an independent human review). Evidence stays as of main `05f342f`. This report can land incrementally; it does **not** claim final TV3-P2C-17 acceptance.

**Levels:** `ISOLATED_PASS` = pure unit/contract tests ran in CI. `NATIVE NOT_RUN` = never run against real PostgreSQL, HTTP between services or Compose. `BLOCKED` = a port, owner decision or gate is missing. **No TV3 slice has native evidence.**

## [TV3 Phase2C delivery]

| Template field | Value |
|---|---|
| Design / source docs | `Phase_2C_v0.9.md`, SHA-256 of the blob on this main: `a9a8534f47b9a79236c250350ebbd7fc963d561b7ec3286b22d590fccaa2d0a1`; `HANDOFF_TV3_Phase2C_v1.1.md`; ADR-004; `tv2-p2b-precode/P2B_UOW_INTERFACES.md` |
| Branch / PR, HEAD, base, migration | `docs/p2c-17-tv3-delivery-report` (HEAD: see the PR); base `05f342f`; Alembic head `0006_phase2b_schema` (down `0005_listing_d7`, from #70, not a TV3 slice). The slices' own files include no migration |
| Pre-code ACK, owner decisions | Section 3. Cold-restart cache conflict (D-16): Option B, `APPROVED_DESIGN` (#53, `DEC-P2-L2-SOURCE-SYNC-01`), tests pending. Key compromise (`C-IF-09`): `NEEDS_OWNER_DECISION` |
| API callback / token auth / status / bounds | Handler on main, **not mounted**. 202 `STORED`/`DUPLICATE`; 401; 404; 409; 422; 503. `max_bytes`/`max_depth` are required arguments; 16,384 / 4 are `PENDING_PARAMS` |
| Verifier types / vectors / retained key | `VerifiedV1Receipt`, `RejectedV1Receipt` (four codes); ADR-004 section 3.4 vector; a retired key still verifies (pure tests only; no registry adapter) |
| Parser / Ed25519 verdicts | Section 2 |
| PostgreSQL races / COMMIT recovery / cold restart | `NOT_RUN` for every TV3 scenario (22 `C16-*` rows, all `BLOCKED`) |
| Oracle / secret / SQL credential leakage | Source scan in section 2. Native role and oracle isolation: `NOT_RUN` |
| CI, human reviewer, consumer ACK, merge disposition | Section 1. All ten merged by @thangSy221105; only #68 has a GitHub approval on its merged head. Nine: `LEAD_LANDING_RECORDED / EXACT_HEAD_REVIEW_EVIDENCE_GAP` |
| Outstanding blockers, next owner | Sections 4 and 7 |

## 1. Slices P2C-07..16

All ten show `MERGED` (directly or through a stacked branch). "CI" is the run on the PR head. `merged_by` is @thangSy221105 for all ten.

| Task / PR | Head / head tree | Merge commit, merged at | CI | Level and reason |
|---|---|---|---|---|
| 07 / #68 | `bea8cb3a14132d00abdc0335a9615c0dbfe0f8bc` / `dc582d8260086184e208e9f0f8a6e3c619fc01b1` | `04635585466861a856f1389fc6414eaa364f6076`, 11-29 15:58 | [46033773878](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46033773878) | ISOLATED_PASS; NATIVE NOT_RUN |
| 08 / #72 | `57cd0ad8a4b354cc80cddb49037083222517afe6` / `3b61d167be1ab1c16da9940853e6351706972b97` | `c9d3b1bf9e7892edd56f67f0ee17cc070700168e`, 12-02 13:17 | [46856987665](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46856987665) | ISOLATED_PASS; activation BLOCKED (G1: TV2/TV5/TV1) |
| 09 / #106 | `f67884c743745daa6711053a95990f764fb67032` / `0f84ea64d58dbcf73159cd29ed09bab2ca0d94d4` | `d9b7e687bdeb63d19f509f306aeef8b71cd2baa9`, 12-02 14:39 | [46901506146](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46901506146) | ISOLATED_PASS; BLOCKED (Compose provisioning, composition: TV1/TV5) |
| 10 / #107 | `8dd40f0d051367e9ccd8a63c1f55c1154ad52977` / `41cbe7114235e6e2008e7a5d13b362d7d55a5de8` | `95d8b0758fbb755905eba7aa76d53800a12e987f`, 12-02 14:39 | [46901886426](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46901886426) | ISOLATED_PASS; BLOCKED (mount: TV1; limits `PENDING_PARAMS`) |
| 11 / #109 | `e3d31cee9cef02c6031bb2fa45c8a70a7fc520b9` / `01cf8299938805913d1a0f3521457089b3d5bcd7` | `05f342f15a6e919ee664bb2dea74336548a5b9f6`, 12-02 14:39 | [46902428440](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46902428440) (attempt 2) | ISOLATED_PASS (test double); BLOCKED (ingest provider: TV2) |
| 12 / #104 | `6f2c50204ef3b6352d267f873c7e6ab50d6fd20d` / `4b1ed64d2b745c3ac5b08793593588d5261b846b` | `b46eaa5a0a0c758398509b018a1da788e8acd0a7`, 12-02 14:39 | [46901677367](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46901677367) | ISOLATED_PASS; BLOCKED (trusted read provider: TV2) |
| 13 / #102 | `be00465046ba7568cce2f9e13adac8ff896efe19` / `60ae93cd5c018664640479bebb4bb48dc0e6fd18` | `f9140d21d0a7e939f3a2d8ad75ad3a1d9163d6e9`, 12-02 13:17 | [46863788694](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46863788694) | ISOLATED_PASS; BLOCKED (Gate A, `finalize_one`) |
| 14 / #103 | `2b90ceb06895e0a3ce61d34d2ef3eb5f5a6f808a` / `7eab6824d6fe5db2ce6bf2831fb1d775fec9f490` | `7533b66766c422a87dfd1b4c5ea8bbf23abdd061`, 12-02 13:17 | [46863813131](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46863813131) | ISOLATED_PASS; BLOCKED (G1, rotation: TV1/TV2/TV4/TV5) |
| 15 / #105 | `9c345fb26b457dba9f7a3aa80ca0bebedc2e3956` / `a944fa628b44dbab0a1efc98e06a354623464904` | `5cf681331bb186df40748530efb8eaad8e668e35`, 12-02 13:18 | [46864206216](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46864206216) | Isolated part ISOLATED_PASS; other rows NOT_RUN / BLOCKED |
| 16 / #114 | `da8ff12d048875957313d3233352fd0a8616c97e` / `ccdfa45292bc2ed5b28e24bd588f304998dfe015` | `bdbc2f96e26fc6e862a7c60ee2c8cdf979c42971`, 12-02 13:18 | [46884536349](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46884536349) | Fixtures ISOLATED_PASS; 22 scenarios NOT_RUN / BLOCKED |

**CI jobs.** #68: `python`, `frontend`, `compose`, `local-setup-powershell` all success. The other nine: Validate source/locks/Compose, Backend and PostgreSQL tests, Simulator regression, Frontend, PowerShell local setup, Compose smoke and image build, Download/restore/verify images and Required technical quality gate all success; publish, retain and deploy jobs, where listed, skipped. A green PostgreSQL job covers the repository's existing tests, not TV3 native scenarios.

**Files per slice** (the slice's own files; a stacked PR's API file list also repeats its parents' files):

| PR | Files |
|---|---|
| #68 | `result_verification/__init__.py`, `result_verification/wire_v1.py`, `test_signed_v1_wire.py`, `backend/pyproject.toml`, `backend/uv.lock` |
| #72 | `verifier_v1.py`, `test_signed_v1_verifier.py`, `backend/pyproject.toml`, `backend/uv.lock` |
| #106 | `common/config.py`, `internal_auth/__init__.py`, `internal_auth/callback_token.py`, `service_token_fixtures.py`, `test_callback_service_token.py`, `test_config_and_imports.py` |
| #107 | `result_ingress/__init__.py`, `callback_router.py`, `ports.py`, `test_callback_route_handler.py`, `test_config_and_imports.py` |
| #109 | `callback_router.py`, `http_mapping.py`, `ports.py`, `test_callback_ingest_contract.py` |
| #104 | `trusted_snapshot_v1.py`, `test_trusted_snapshot_v1.py` |
| #102 | `test_signed_v1_receipt_contract.py` |
| #103 | `key_fixtures_v1.py`, `test_signed_v1_key_lifecycle.py` |
| #105 | `test_signed_v1_negative_suite.py`, `TV3_P2C15_NEGATIVE_MATRIX.md` |
| #114 | `fixtures_p2c16.py`, `test_fixtures_p2c16.py`, `TV3_P2C16_CROSS_OWNER_MATRIX.md` |

### Reviews and TV1 decisions

Common authorization: [`DEC-PHASE2-BATCH-CODE-01 / TV3`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#issuecomment-7341529451) (coding, not merge; asks for two independent human L2 reviews on security-sensitive slices). P2C-07/08 also: [`CODE_AUTHORIZED` on #49](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/49#issuecomment-7222192995).

| PR | GitHub `APPROVED` | Other reviews (not approvals) | TV1 comments |
|---|---|---|---|
| #68 | @thangSy221105, [`bea8cb3`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/68#pullrequestreview-6098534299), 11-28, **current head** | @TranVu2005 (scoped); @NguyenDucThang-tb (AI-assisted); @VietNguyen865 | [one-time exception to the second reviewer](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/68#issuecomment-7241106899) |
| #72 | @thangSy221105, [`fb58642`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#pullrequestreview-6109586149), 11-30, **stale** (head moved to `57cd0ad`) | all at `f349972` or `fb58642`, stale: TV2 (the later one AI-assisted), TV5 (AI-assisted) | [landing conditions](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#issuecomment-7332790497) |
| #106 | none | none submitted | [AI-assisted technical feedback](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/106#issuecomment-7346702013) |
| #107 | none | none submitted | [AI-assisted technical feedback](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/107#issuecomment-7346731618) |
| #109 | none | none submitted | [feedback](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/109#issuecomment-7346780745); [`DEC-P2C-INGRESS-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/109#issuecomment-7346989818), made at `def7124`, before the final head |
| #104 | none | none submitted | [feedback](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/104#issuecomment-7346809033); [`DEC-P2C-TRUSTED-READ-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/104#issuecomment-7347005821), made at `7195609`, before the final head |
| #102, #103, #105, #114 | none | none submitted | none on the PR |

Automated review-bot summaries on some PRs are advisory and are not counted.

**Landing record ([TV1, section 1](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593)):** #72, #102, #103, #104, #105, #106, #107, #109 and #114 are `LEAD_LANDING_RECORDED / EXACT_HEAD_REVIEW_EVIDENCE_GAP`. The landing actions are attributable to @thangSy221105 and responsibility for the landing decision rests with TV1, not TV3. Only #68 has an approval on its merged head; the one-time exception to its second reviewer applies to #68 only. The #72 approval is stale (`fb58642`, merged head `57cd0ad`). No pre-merge human approval, completed L2 review, historical waiver or other exception is recorded or implied. The review policy is unchanged.

**Still required:** an independent, targeted post-merge human review of the landed security-sensitive source, scheduled by TV1, before integrated acceptance or activation.

Platform setting, read from the GitHub branch-protection API for `main` on 2026-12-02: required check `Required technical quality gate`, required approving review count 0. Platform enforcement is not the team review policy.

**Other merge note:** #107 shows `draft=true` and `MERGED`; its merge commit `95d8b07` is a branch merge into the #109 branch, and it reached main through #109.

## 2. Test results

### Local, Windows, main `05f342f`

`py -3.13 -m uv run --project backend --locked --group dev pytest backend/tests -q -rs -p no:cacheprovider`: **2365 passed, 571 skipped, 16 failed**, 2 warnings.

- Failures: `test_cd_delivery.py` 13, `test_cd_final_remediation.py` 3 (confirmed per file). Treated as a Windows environment limitation because the Linux CI job on the same SHA reports no failure; root cause not analysed here.
- Skips include PostgreSQL tests with no disposable database configured: `NOT_RUN` locally.

| TV3 test file (run alone) | Passed |
|---|---|
| `test_signed_v1_wire.py` | 249 |
| `test_signed_v1_verifier.py` | 176 |
| `test_signed_v1_receipt_contract.py` | 25 |
| `test_signed_v1_key_lifecycle.py` | 49 |
| `test_signed_v1_negative_suite.py` | 154 |
| `test_trusted_snapshot_v1.py` | 67 |
| `test_fixtures_p2c16.py` | 18 |
| `test_callback_service_token.py` | 49 |
| `test_callback_route_handler.py` | 98 |
| `test_callback_ingest_contract.py` | 46 |
| **Total** | **931 passed, 0 failed** |

### CI on main `05f342f`

[Run 46905213067](https://github.com/SE2026-BC-04/gpu-resource-marketplace/actions/runs/46905213067) (push): **success**. Validate source/locks/Compose, Backend and PostgreSQL tests (**2970 passed**), Simulator regression, Frontend, PowerShell local setup, Compose smoke and image build, image restore/verify, Required technical quality gate and image retention succeeded; publish and deploy skipped.

### Secret scan (`git grep` on tracked files)

| Pattern and scope | Result |
|---|---|
| `BEGIN ... PRIVATE KEY`, whole repository | no match |
| Standalone 43-character Base64url token; `backend/src`, `simulator/src`, `docs` | no match |
| 64 hex characters; same scope | matches: the ten public small-order encodings in `verifier_v1.py`; digests, document hashes and the ADR-004 public test key in docs. No private key identified (manual reading and keyword filter, not a proof) |
| Test directories | 43-character strings and deterministic Ed25519 seeds exist (for example `fixtures_p2c16.py`, `simulator/tests/test_signed_v1.py`): test fixtures, not deployment secrets |

Git history and CI logs were not scanned.

## 3. Interface ACK

**`C-IF-01..11`:** no complete exact-SHA ACK set was found. `C-IF-01..08`, `10`, `11` stay `PENDING` (design directions behind `06/07/08/10` are `APPROVED_DESIGN_DIRECTION_CONDITIONAL`; TV5's [matrix](tv5-p2e-precode/TV5_INTERFACE_ACK_MATRIX.md) records "compatible with actions", which is not a freeze). `C-IF-09`: `NEEDS_OWNER_DECISION`. Scoped ACKs are on [#49](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/49).

| Code interface | Who, where | State |
|---|---|---|
| `VerifiedV1Receipt` / `RejectedV1Receipt` | TV2 scoped review ([`f349972`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#pullrequestreview-6098189936)); TV5 AI-assisted documentation ACK with actions ([`fb58642`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#pullrequestreview-6103388118)) | PENDING: nothing at the final head; Manager and finalizer use not ACKed |
| `read_signed_key_id_v1` | requested by TV2; TV5 AI-assisted interface ACK ([`fb58642`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#pullrequestreview-6103388118)); TV2 re-review ([`fb58642`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#pullrequestreview-6103588808)) | ACKED, scoped, at `fb58642` |
| `ingest_signed_result` and result types | [`DEC-P2C-INGRESS-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/109#issuecomment-7346989818) | TV1_ARCHITECTURE_ACCEPTED + PROVIDER_CONFORMANCE_PENDING |
| `read_verification_snapshot` and DTOs | [`DEC-P2C-TRUSTED-READ-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/104#issuecomment-7347005821) | TV1_ARCHITECTURE_ACCEPTED + PROVIDER_CONFORMANCE_PENDING |
| Callback token guard | [`DEC-P2C-CALLBACK-AUTH-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593) records the #106 contract at `f67884c`; [TV1 feedback](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/106#issuecomment-7346702013); no TV5 ACK found | TV1 decision recorded 2026-12-02; TV5 ACK PENDING. The record does not prove an earlier exchange outside GitHub |

**[`DEC-P2C-CALLBACK-AUTH-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593)** (recorded 2026-12-02):

- No configured server token (`None`): `503 DEPENDENCY_UNAVAILABLE`, redacted diagnostic, body not read.
- Valid token configured, credential missing, malformed, duplicated, wrong or of the wrong direction (with distinct provisioning): uniform `401 UNAUTHENTICATED` with `WWW-Authenticate: Bearer`, body not read.
- Matching credential: proceed to bounded body handling.
- Empty or non-canonical configured value: `Settings` validation fails at startup; neither a working server nor 401.
- Constant-time comparison and no token or header leakage stay. Distinct values, entropy, provisioning, Compose verification and route mounting stay separately gated.

**Subsequent lead decisions** (after the main SHA above; no provider, landed grant or native evidence follows from them, all remain PENDING):

- [`DEC-P2B-R2-SCOPED-ACK-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/112#issuecomment-7349305070): scoped R2 grants and a narrow `B-IF-07` SQL erratum for #112; TV1-delegated acceptance, not TV3/TV4/TV5 signatures; #112 held.
- [`DEC-P2B-UOW-OWNERSHIP-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/113#issuecomment-7349326148): shared unit-of-work contract accepted with actions for #113; #113 held.

## 4. Open dependencies and gates

| Item | Owner | State |
|---|---|---|
| Gate A: locked re-check or re-derivation of every persisted/scored field, including `finished_at_wire`, before `finalize_one` | TV3 + TV5 (TV2 adapter) | HOLD |
| Gate B ([#66](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/66#issuecomment-7316172475)): durable fence or fail-closed restart classification | TV1 + TV2 + TV5 | HOLD |
| G1 key admission: reject off-curve, non-canonical and small-order keys before activation; the proof endpoint needs an L2 change request | TV2 + TV5 + TV1 + TV3 | HOLD; not implemented |
| Limits 16,384 bytes / depth 4, TTL, timeouts, budgets | TV1 (+TV3/TV5) | `PENDING_PARAMS` |
| Providers: ingest, trusted read, key read; R2 grants (#112) and shared UoW (#113) | TV2 | not on main |
| Mount route, composition (#111 Draft), Compose/env `GPU_MARKETPLACE_SIMULATOR_CALLBACK_TOKEN` | TV1 + TV5 | no compose file sets it. Behaviour is fixed by [`DEC-P2C-CALLBACK-AUTH-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593) (section 3): unset gives 503 per request, empty or non-canonical fails startup. Provisioning and mount stay open |
| [#65 F1/F2](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/65#issuecomment-7346460544) (head `05f673e`, Draft): a per-row verifier fault is not contained to its Job; the fault category is lost. The #56 condition is **not met** | TV1 | open |
| Poison `PENDING` row with an unusable key: recovery rule | TV2 + lead | open, `NEEDS_OWNER_DECISION` |
| `D-03/S-10` provisioning identity, `D-19` repair, `C-IF-09` | TV2 / TV1 / lead | open |

## 5. Open security findings

Severity is TV3's proposal unless a review already gave one.

| ID | Finding | Severity | Evidence | Proposed owner | Close when |
|---|---|---|---|---|---|
| SF-1 | `repr()` of parsed envelope objects shows raw envelope and signature; wire errors keep the input in `__context__`. Handled in the callback handler only. Reproduced on this main | P2 hardening | [#105 F1/F2](TV3_P2C15_NEGATIVE_MATRIX.md) | TV3 (TV1 decides on touching #68/#72) | objects redact and drop the context, with tests; or a recorded acceptance plus a rule for every consumer |
| SF-2 | A refused `jwt_secret`, `listing_cursor_secret` or `jobs_cursor_secret` appears in `ValidationError.errors()` and `.json()` (not in `str`). Reproduced on this main with synthetic values. #106 masked the callback token only | P2 | [#106](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/106); `common/config.py` | TV3 + TV1 | same masking for the three settings, with tests |
| SF-3 | Simulator `signed_v1` has no size or depth bound; the backend requires one | P3 | [#60 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/60#issuecomment-7344665778) | TV5 | client/composition bound no looser than the approved backend limit, with a test |
| SF-4 | An off-curve 32-byte key gives a permanent `INVALID_SIGNATURE` for a genuine receipt; only G1 admission can stop it | activation gate | [#72](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72#issuecomment-7257636525) | TV2 + TV5 + TV1 | admission refuses it, with native evidence |
| SF-5 | #65 F1: one bad row can stop the supervisor groups | P2 (P1 if wired as documented) | [#65](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/65#issuecomment-7346460544) | TV1 | contained per Job, with a second-Job test |
| SF-6 | #65 F2: the report loses the fault category | P2 | same | TV1 | closed non-secret category reported |
| SF-7 | Poison `PENDING` row (`TrustedKeyError`) has no recovery rule | P3 | [#66 review](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/66#pullrequestreview-6109093102) | TV1 + TV2 | recorded decision and test |

Integration assertions: [TV3_P2C17_INTEGRATION_SECURITY_ASSERTIONS.md](TV3_P2C17_INTEGRATION_SECURITY_ASSERTIONS.md).

### Follow-up ownership ([TV1, section 4](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593))

| Finding | Next step |
|---|---|
| SF-2 (first), SF-1 | TV3 proposes two separate L2 hardening PRs and waits for TV1 coding authorization; no production code in #117 |
| SF-3 | TV5: bound conformance once approved bounds exist |
| SF-4 | gated by G1 admission |
| SF-5, SF-6 | TV1: #65 containment and category |
| SF-7 | TV1/TV2: poison-row recovery decision |

No real secret exposure is inferred from the synthetic reproductions.

## 6. Handoff section 9 checklist

| Item | State | Evidence or gap |
|---|---|---|
| `SIGNED_V1_CONTRACT_CHECKLIST.md` | PARTIAL | no such file; content in the spec and ADR-004, vector tests in [#68](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/68) and [#72](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/72) |
| `INTERNAL_AUTH_MATRIX.md`, `THREAT_MODEL_CALLBACK.md` | PARTIAL | no such files; spec sections and [#106](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/106) fixtures |
| `CALLBACK_HTTP_CONTRACT.md`, `WIRE_BOUND_PARAMS.md` ACKed by TV1/TV2/TV5 | PARTIAL | handler and mapping on main ([#109](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/109)); no such files, ACK incomplete, limits pending |
| `VERIFIED_RECEIPT_PORT.md` ACKed | PARTIAL | types on main ([#102](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/102)); no such file, ACK incomplete, Gate A open |
| `SIGNER_KEY_LIFECYCLE.md`, K1/K2 plan, provisioning path | PARTIAL | spec sections, [#103](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/103) tests; provisioning path and incident policy open |
| `TV3_PHASE2_TEST_MATRIX.md` (DRT, KEY, SIGN) | PARTIAL | no such file; [P2C-15](TV3_P2C15_NEGATIVE_MATRIX.md) and [P2C-16](TV3_P2C16_CROSS_OWNER_MATRIX.md) matrices |
| Code: parser, verifier, token/route, receipt, negative suite, integrated PG/HTTP/Compose | PARTIAL | isolated parts on main (section 1); integrated part NOT_DONE |
| `TV3_DELIVERY_REPORT.md` with HEAD, schema revision, CI, verdicts, evidence digests, ACK, independent reviewer | PARTIAL | this file; per-test raw evidence digests, full ACK and independent reviewer are missing |

## 7. Outstanding blockers and next owner

| Next step | Owner |
|---|---|
| Schedule the targeted post-merge human review of the landed security-sensitive source | TV1 (@thangSy221105) |
| R2 grants, shared UoW, ingest and trusted-read providers, conformance ACK | TV2 (@TranVu2005) |
| Fix #65 F1/F2; composition, mount, limits; Gate B (with TV2/TV5) | TV1 |
| Gate A decision and tests | TV3 with TV5 (@NguyenDucThang-tb) |
| Compose token provisioning, signer/sender composition, size bound | TV5 |
| Readiness and rotation against allocation | TV4 (@VietNguyen865) with TV1/TV2 |
| G1 admission, `D-03/S-10`, `C-IF-09` | lead with TV2/TV3/TV5 |
| SF-2 then SF-1 proposals; code only after authorization | TV3, then TV1 |

[`DEC-P2C-CALLBACK-AUTH-01`](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/117#issuecomment-7349701593) governs the callback token behaviour in any later composition.

The checklist stays `PARTIAL`, the 22 `C16-*` scenarios `BLOCKED` and the 26 `SA-*` rows `NOT_RUN`. Neither final TV3-P2C-17 acceptance nor Phase 2C acceptance is claimed.
