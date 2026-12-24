# TV3 final landing packet for #338, 2026-12-24

Agent-assisted evidence, not a human review, approval, acceptance or activation authority. It answers TV1 `8031686563` and
`8033823840` (D9 to D12) and `8034051954` (D13 to D16), and supersedes the status in `TV3_FINAL_CLOSURE_PACKET.md` where the two differ.

## 1. Revisions

| Item | Value |
|---|---|
| main / base | `2ac606ceb7b5`, tree `742e7860`: #337 landed; same tree as its head `e2635919` |
| code HEAD | `fec3c131`, tree `7929e8e34eed39a1a29b9552a7da3d4d185f5cb5` (this document is committed on top of it) |
| integration | `edd50df0` ordinary merge of main; `fec3c131` ordinary merge of the TV3 real-reader cases. No conflict, no rebase or cherry-pick; #337 ancestry is kept |
| previous #338 head with green CI | `d4678636`: Full CI `51593437835` (19/19 jobs), concurrency `51593437812` |

The final HEAD and its CI runs are reported on #338, because a document cannot name the commit that contains it.

## 2. What changed after `28a75b36`

| Commit | Change |
|---|---|
| `421aa557` | ordinary merge of NV47 `5f76bf40`: Python 3.12.16, Node 24.24.0, frontend runtime on `debian:bookworm-slim` with only the node binary and its licence; no lock, SQL or D5 change |
| `048436d6` | Faucet finish sweeper (TV2 `8006229529`): unsettled evidence recorded on the sweep thread, one alarm for a repeated unknown close, an admission refusal is left to the next scan. `StuckAlarm` gains the required `claim_unsettled` |
| `d70c1f73`, `3bc09b4c` | D11: `read_current_pin` is the public pin reader; `chain_relay/pinned_manifest.py` derives the four stream keys from the pinned bytes, with the same authority, no default and no fallback; D9 isolation tests |
| `b4904313` | D13: one stuck alarm per claim across expiry, unknown closes and the retry schedule. Six regression cases; four failed before the fix |
| `eb9e8406` | D14: smoke test of the composition the Manager process builds |
| `fec3c131` | the real-reader cases run on migration 0031 behind the real rollout inspection with the approved `gpm_evidence_app` login, replacing the no-op readiness; 14 membership drifts, database errors, unreachable and blocked reader |

## 3. Evidence

| Check | Revision | Result |
|---|---|---|
| Full CI `51580984287` | `421aa557` | SUCCESS; backend shards 3312, 2951, 3227, 3144 passed, 0 failed |
| Concurrency CI `51580984293` | `421aa557` | SUCCESS |
| Faucet unit and native PostgreSQL | `048436d6` | 164 unit PASS; 8 of 8 native PASS |
| Pin derivation, stream, composition and boundary tests | `3bc09b4c` | 103 PASS, 3 SKIP (one POSIX file-mode case, two PostgreSQL cases NOT_RUN locally) |
| Inert checks with the built API app, and API auth mount tests | `1d2327b4` | 27 PASS |
| Faucet sweep, unknown-report and finish tests after D13 | `b4904313` | 171 PASS |
| Default-composition smoke test (D14) | `eb9e8406` | 3 PASS |
| **Native Reader acceptance** on the integrated tree | `fec3c131` | **60 of 60 PASS**, PostgreSQL 16.15, cluster cleanup PASS, log SHA-256 prefix `3c144986b1bd1bb5` |
| Inert, Faucet, pin and reader unit tests on the same tree (`7929e8e3`, built locally before the merge) | tree `7929e8e3` | 587 PASS, 1 SKIP |
| 0031 and resolver suites with TV2's login rule | local `fe722d36` (#338 before D13 + `e2635919`) | 426 PASS, 0 skipped, 0 failed; hosted CI on the final HEAD covers them again |

The reader cases are part of #338. Their runner is `backend/tests/disputes/run_reader_0031_native.py`, which needs a local
PostgreSQL 16 and owns a throwaway cluster.

## 4. D9 and D14: inert surfaces

`backend/tests/test_phase3_inert_default_composition.py` builds the Manager composition the way the process does, from the
runtime profile, and builds the supervisor so that every runner factory runs. The constructors of the Faucet service, claim
finisher, finish sweeper and store, the Dispute resolver, both reference providers, the HTTP verdict client and the verdict
provider are trapped. Result: only the three Phase 2 runner groups, no Phase 3 factory or resource lane, no trap hit. The
entrypoint without a profile passes no composition at all. No database, chain or Reader is contacted.

`backend/tests/test_phase3_inert_surfaces.py` adds source and application checks:

- nothing in the shipped source calls the deferred factories or `read_pinned_manifest`;
- the built API application serves no Faucet or evidence-reader route;
- no Dockerfile or compose file launches the reader or Faucet;
- with no evidence source the verdict provider answers `CAPABILITY_UNAVAILABLE`, not a verdict.

This is evidence about the default composition and the shipped source, not about a deployed system.

| Deferred | State | Owner |
|---|---|---|
| Faucet mount | HOLD: verdict before `MINT_CLAIM` (Option A), `test_4b` and the `NO_OWNERSHIP_ACQUIRED` wrapper are not published | TV5 |
| N=4 indexer (D12) | HOLD: the fix with per-cause classification and isolation regression is not published; TV5 patch tree `1fc9bb8f` predates D12 | TV5, TV3 reviews and integrates |
| Manifest pin consumer | inert: the authority and reader exist; `QuoteDeploymentPins` and its construction are not wired | TV4 (contract), TV5 (composition) |
| Reader | inert: no listener mounted, no login provisioned; production provisioning is deployment work | TV2, TV5 |
| Funded E2E | **NOT_RUN**: BIND writer, authoritative BOUND, committed Job readback, finality and quote pins | TV2, TV4, TV5 |

## 5. Security (D10, D15)

All 190 Critical/High rows (185 High, 5 Critical, 33 CVEs) are **OPEN**. None is marked NOT_AFFECTED. Public image release is
HOLD until a fresh matched scan on final images and closure.

### D15 conditions for internal code landing

| Condition | Evidence |
|---|---|
| no introduced exposure | all 190 rows are on the baseline side of the matched scan as well; 291 rows before, 190 after |
| no worsened exposure | against the images built for `b9202471` (same Dockerfiles and Python locks as main): no package added or removed, versions only move forward, no executable, setuid or setgid file added; the frontend loses an entrypoint script |
| no new reachable vulnerable path | no new ELF file links a flagged library, no new file imports `sqlite3`, `curses`, `readline`, `zipfile`, `ctypes`, `subprocess` or `tarfile`, and the source diff from main adds no such import |
| explicit disposition per finding | private per-row file (190 rows: severity, version, OPEN, fix state, reachability note, release gate); summary below |

Limits: the scan covers tree `9036f7ce`, not these images, so this is a package join and not a new scan, and later advisories are
not covered. Images of main itself are no longer available from CI. Reachability is static (installed files, `DT_NEEDED` links,
imports, launch commands); it does not see `dlopen`, an operator running a tool in a container, or a future code path. The
libraries `psycopg-binary` bundles in its wheel are outside the Debian package scan; the wheel version is the same as on main.

### Fix state

No open finding has a fixed version in Debian bookworm, including `bookworm-security` (public Debian tracker, 2026-12-24).
19 of the 33 CVEs are marked resolved in trixie; moving the base distribution is outside this PR and is proposed before a public
release.

### Reachability notes (all stay OPEN)

| Note | CVEs |
|---|---|
| Debian states the flawed code is not built (1 Critical) | `CVE-2023-45853` (contrib/minizip) |
| the configuration the flaw needs is absent (1 High) | `CVE-2026-146838` (glibc): needs a CP1255 or CP1258 locale; images carry only `C.utf8` |
| the flawed program is not installed (17 High) | krb5 KDC and kadmind: `CVE-2026-112315` to `-112323`, `-118380`, `-137717`, `-71200`, `-144715`; sqlite3 shell `-119586`; systemd-homed `-16742`; `Archive::Tar` `-9538`; `dpkg-source` `-91094` |
| present, nothing running uses it (1 Critical, 13 High) | libkrb5, only via the unimported `nis` module: `CVE-2026-107364`, `-119079`, `-71199`, `-144713`; libsqlite3, only via `_sqlite3`, not imported by first-party code: `CVE-2025-7458`, `CVE-2026-11822`, `-11824`, `-119373`, `-119379`, `-154739`, `-154740`; `infocmp` `CVE-2025-69720`; gzip `-41992`; libacl `-54369` |

The eight historical unnamed High rows stay unresolved.

## 6. Licences and SBOM

| Gate | State | Blocks |
|---|---|---|
| G-SBOM-1 | per-image CycloneDX lists (89, 151, 131 components) generated from the built images, kept with the private evidence; format and completeness not accepted | public release |
| G-SBOM-2 | not satisfied by these lists alone | public release |
| G-LGPL-1 | open: `psycopg` and `psycopg-binary` LGPL-3.0, bundled `keyutils` and `libxcrypt`; source, notice and relink duties not shown; O1/O3 trials NOT_RUN (no Linux image builder here) | public release |
| G-MPL-1 | open: `certifi` at runtime; `lightningcss` is build-only | public release |
| G-LIC-1, G-LIC-2 | open: allowed-licence list and MPL acceptance are TV1's | public release |
| G-LIC-3 | open: the repository has no root `LICENSE`; TV3 does not choose one. Does not block internal merge (D16) | public distribution |
| G-DEP-2 | open: `uv==0.13.4` installed without hashes | reproducibility |
| G-REL-1 | public image release HOLD | public release |

The frontend ships `app/dist/THIRD_PARTY_NOTICES.txt` and the Node licence. The Python images carry licence files in their distribution
metadata (not checked package by package) and no consolidated notices file. Every Debian package has a copyright file, or, for
`libgcc-s1`, `libstdc++6` and `libncursesw6`, a link to the directory of its sibling package.

Proposed order for closure, owner approval needed for each: TV1 picks the G-LGPL-1 option and the licence list; TV5 runs the relink or
rebuild trial and a new matched scan on final images; TV3 writes the notices file and the per-row dispositions; release stays HOLD
until TV1 approves.

## 7. Source-use rights (D16)

Evidence: the repository tracks no vendored directory, minified bundle, font or media file, and no source file says it was
copied from an outside project. Third-party code enters through the package managers and their locks. The licence headers in
first-party contracts are `UNLICENSED`. TV3 cannot confirm rights for other members' contributions; TV1 confirms. No licence is
selected and no public distribution is authorised.

## 8. What is still owed before merge

1. Full CI and Concurrency CI green on the final HEAD (reported on #338).
2. **D1 native replay by a non-author (TV2): NOT_RUN.** TV3 wrote D1 and does not count its own run. From `backend/`, with a
   disposable PostgreSQL 16 and Anvil configured as for the other native tests:
   `python -m pytest tests/test_recovery_reconciler_anvil_native.py tests/test_recovery_reconciler_block_proof.py tests/test_recovery_inventory.py -rs`
3. Final independent review.
4. TV1: confirm the members' source-use rights (section 7), accept the deferrals of sections 4 and 5, and approve the merge.
   TV3 does not merge or mark the pull request ready.

Activation, mounting, funded E2E acceptance and public image release stay separate HOLD gates. No self-merge.
