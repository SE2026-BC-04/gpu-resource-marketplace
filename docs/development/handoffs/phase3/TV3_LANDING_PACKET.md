# TV3 landing packet for #338, 2026-12-24

Agent-assisted evidence, not a human review, approval, acceptance or activation authority. It answers TV1 `8031686563` and
`8033823840` (D9 to D12) and supersedes the status in `TV3_FINAL_CLOSURE_PACKET.md` where the two differ.

## 1. Revisions

| Item | Value |
|---|---|
| main / base | `6f16290dc5b3a143069f9f3b1548c40f703276d3` |
| code revision of this packet | `3bc09b4c`, tree `e8e90b05` (this document is committed on top of it) |
| previous revision with green CI | `421aa557`, tree `7e2002e3` |
| producer #337 | `e2635919`, tree `742e7860`; **not merged into #338**, it lands first (D9 final direction) |

The final HEAD and its CI runs are reported on #338, because a document cannot name the commit that contains it.

## 2. What changed after `28a75b36`

| Commit | Change |
|---|---|
| `421aa557` | ordinary merge of NV47 `5f76bf40`: Python 3.12.16, Node 24.24.0, frontend runtime on `debian:bookworm-slim` with only the node binary and its licence; no lock, SQL or D5 change |
| `048436d6` | Faucet finish sweeper (TV2 `8006229529`): unsettled evidence recorded on the sweep thread, one alarm for a repeated unknown close, an admission refusal is left to the next scan. `StuckAlarm` gains the required `claim_unsettled` |
| `d70c1f73`, `3bc09b4c` | D11: `read_current_pin` is the public pin reader; `chain_relay/pinned_manifest.py` derives the four stream keys from the pinned bytes, with the same authority, no default and no fallback; D9 isolation tests |

## 3. Evidence

| Check | Revision | Result |
|---|---|---|
| Full CI `51580984287` | `421aa557` | SUCCESS; backend shards 3312, 2951, 3227, 3144 passed, 0 failed |
| Concurrency CI `51580984293` | `421aa557` | SUCCESS |
| Faucet unit and native PostgreSQL | `048436d6` | 164 unit PASS; 8 of 8 native PASS |
| Pin derivation, stream, composition and boundary tests | `3bc09b4c` | 103 PASS, 3 SKIP (one POSIX file-mode case, two PostgreSQL cases NOT_RUN locally) |
| Inert checks with the built API app, and API auth mount tests | this revision | 27 PASS |
| Real reader with 0031, approved `gpm_evidence_app`, real rollout inspection | local `fe722d36`, tree `d5850a6f` (#338 + #337 `e2635919` + TV3 reader cases) | 60 of 60 PASS on PostgreSQL 16.15, cluster cleanup PASS, log SHA-256 prefix `f6939676bdfe1538` |

The reader cases need migration 0031, so they are **not** in #338. They are merged with an ordinary merge after #337 lands, and CI
runs again then. Until then this is local evidence on a combined tree, not CI evidence for #338.

## 4. D9 inert surfaces

`backend/tests/test_phase3_inert_surfaces.py` checks the shipped source:

- nothing calls `FaucetService`, the finish sweeper factory, the finish-tail cycle, the disposable Faucet binding loader,
  `PostgresDisputeResolution`, the HTTP verdict client or `read_pinned_manifest`;
- `FinishSweeper` and the reader application are built only inside their own modules;
- the Manager process passes `phase3_runner_factories=None`;
- no API module imports Faucet, reader, resolver or pin modules, and the two runtime compose files start none of them;
- with no evidence source the verdict provider answers `CAPABILITY_UNAVAILABLE`, not a verdict;
- the API application, built the way the service builds it, serves no Faucet or evidence-reader route;
- no Dockerfile or compose file launches the reader or Faucet.

These are source, application-object and default-value checks. They are not a proof about a deployed system.

| Deferred | State | Owner |
|---|---|---|
| Faucet mount | HOLD: verdict before `MINT_CLAIM` (Option A), `test_4b` and the `NO_OWNERSHIP_ACQUIRED` wrapper are not published | TV5 |
| N=4 indexer (D12) | HOLD: the fix with per-cause classification and isolation regression is not published; TV5 patch tree `1fc9bb8f` predates D12 | TV5, TV3 reviews and integrates |
| Manifest pin consumer | inert: the authority and reader exist; `QuoteDeploymentPins` and its construction are not wired | TV4 (contract), TV5 (composition) |
| Reader | inert: no listener mounted, no login provisioned; production provisioning is deployment work | TV2, TV5 |
| Funded E2E | **NOT_RUN**: BIND writer, authoritative BOUND, committed Job readback, finality and quote pins | TV2, TV4, TV5 |

## 5. Security (D10)

The images CI built for `421aa557` were inspected (checksum of the transport archive verified):

- against the images built for `b9202471`, before NV47, no package is added or removed in any image; versions only move forward;
- npm, npx, corepack and yarn are in no layer of any image;
- the matched scan has 291 Critical/High rows before and 190 after (185 High, 5 Critical); every remaining row was already in the
  baseline scan, so **this PR introduces none**;
- all 190 remaining rows (33 CVEs) name a package that is in the built image at the scanned version. This is a package join, **not a new
  scan**: the scan covers tree `9036f7ce`, and findings published later are not covered;
- the Critical rows are `CVE-2023-45853` (zlib1g, three images) and `CVE-2025-7458` (libsqlite3-0, backend and simulator);
  `CVE-2026-146838` stays High and open in all three images;
- the private register now has a row for every open identity (8 rows added for `CVE-2026-144713` and `CVE-2026-144715`, krb5);
- the eight historical High rows without a name stay unresolved.

### Can anything be fixed now?

No open finding has a fixed version in Debian bookworm, including `bookworm-security` (public Debian tracker, read on
2026-12-24), so no version change within the current base closes one. 19 of the 33 CVEs are marked resolved in trixie. Moving the
base distribution is a larger change than the NV47 remediation and is not in this PR; TV3 proposes it before a public release.

### Individual proposed disposition (33 CVEs)

Evidence is static: installed packages and files of the images of `421aa557`, the `DT_NEEDED` links of their ELF files, import
statements and the launch commands. It does not see `dlopen`, an operator running a tool inside a container, or a future code path.
The services run only `python` (which starts only `python` children) and `node`. Nothing here is a confirmed disposition; TV1
decides. The per-row file is private.

| Group | Proposal | CVEs |
|---|---|---|
| 1. Debian states the flawed code is not built (1 Critical) | NOT_AFFECTED | `CVE-2023-45853` (contrib/minizip) |
| 2. The configuration the flaw needs is absent (1 High) | NOT_AFFECTED | `CVE-2026-146838` (glibc): needs a CP1255 or CP1258 locale; images carry only `C.utf8` |
| 3. The flawed program is not installed (17 High) | NOT_AFFECTED | krb5 KDC and kadmind: `CVE-2026-112315` to `-112323`, `-118380`, `-137717`, `-71200`, `-144715`; sqlite3 shell `-119586`; systemd-homed `-16742`; `Archive::Tar` `-9538`; `dpkg-source` `-91094` |
| 4. Present, but nothing running uses it (1 Critical, 13 High) | DEFER to public release, stays OPEN | libkrb5 (only via the unimported `nis` module): `CVE-2026-107364`, `-119079`, `-71199`, `-144713`; libsqlite3 (only via `_sqlite3`, not imported by first-party code): `CVE-2025-7458`, `CVE-2026-11822`, `-11824`, `-119373`, `-119379`, `-154739`, `-154740`; `infocmp` `CVE-2025-69720`; gzip `-41992`; libacl `-54369` |

Not covered by the Debian package scan: the libraries `psycopg-binary` bundles inside its wheel (libpq, OpenSSL, krb5, LDAP and
others). The wheel version is the same as on main.

**Decision needed (D10):** confirm groups 1 to 3 as NOT_AFFECTED and group 4 as deferred to the public-release gate. All 33 exist on
main already, this PR removes others and adds none, and no fix exists to apply in bookworm. The eight historical unnamed High rows
stay unresolved.

## 6. Licences and SBOM

| Gate | State | Blocks |
|---|---|---|
| G-SBOM-1 | per-image CycloneDX lists (89, 151, 131 components) generated from the built images, kept with the private evidence; format and completeness not accepted | public release |
| G-SBOM-2 | not satisfied by these lists alone | public release |
| G-LGPL-1 | open: `psycopg` and `psycopg-binary` LGPL-3.0, bundled `keyutils` and `libxcrypt`; source, notice and relink duties not shown; O1/O3 trials NOT_RUN (no Linux image builder here) | public release |
| G-MPL-1 | open: `certifi` at runtime; `lightningcss` is build-only | public release |
| G-LIC-1, G-LIC-2 | open: allowed-licence list and MPL acceptance are TV1's | public release |
| G-LIC-3 | open: the repository has no root `LICENSE`; TV3 does not choose one | TV1 decides whether it blocks landing |
| G-DEP-2 | open: `uv==0.13.4` installed without hashes | reproducibility |
| G-REL-1 | public image release HOLD | public release |

The frontend ships `app/dist/THIRD_PARTY_NOTICES.txt` and the Node licence. The Python images carry licence files in their distribution
metadata (not checked package by package) and no consolidated notices file. Every Debian package has a copyright file, or, for
`libgcc-s1`, `libstdc++6` and `libncursesw6`, a link to the directory of its sibling package.

Proposed order for closure, owner approval needed for each: TV1 picks the G-LGPL-1 option and the licence list; TV5 runs the relink or
rebuild trial and a new matched scan on final images; TV3 writes the notices file and the per-row dispositions; release stays HOLD
until TV1 approves.

## 7. Landing order and what is still owed

1. #337 final CI, review and landing (TV2, TV1).
2. #338: ordinary merge of main, then of the TV3 reader cases; rerun Full CI, Concurrency CI and the native reader cases (about one
   CI cycle).
3. Independent human review, and a non-author native replay of D1.
4. TV1 decisions: section 5, G-LIC-3, acceptance of the D9 deferrals of section 4.

Activation, mounting, funded E2E acceptance and public image release stay separate HOLD gates. No self-merge.
