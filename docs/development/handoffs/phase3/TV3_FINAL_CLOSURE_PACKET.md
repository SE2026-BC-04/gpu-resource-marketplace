# TV3 final closure checkpoint, 2026-12-24

Agent-assisted evidence; not human approval, acceptance or activation authority.

## Exact revisions and landing gates

- Live #338: `0100ccb872a963d52b53d235c4d06359d75b7a58`, tree `ee4476ed5d55db506cefd34ea9c92c161174faa6`; main/base `6f16290dc5b3a143069f9f3b1548c40f703276d3`. Full CI `51546011059` and concurrency `51546011093` both SUCCESS. They apply to this revision only.
- Existing local integration branch was fast-forwarded from `c0bcd761` to that remote revision, preserving ancestry. No pending dependency was merged.
- Corrected D1: `fee82b98e1ca5df51e5aa1e6a333a15bc5d329e4`, tree `db77d4330b4542fe6d293c536e5f7a7b1a186f39`, published to the existing `tv3/d1-finality-review-20261224` branch. Includes recovery `3c5f73f1`, provenance correction `2f87cb3f`, first-divergence/unreadable stop, report workload/disposable limits, and both settlement owners' tests (`b9202471`). Requires TV2 review of the corrected delta and exact candidate CI before integration eligibility.
- D1 verification: 31 PASS, 0 skipped, 0 failures on PostgreSQL 16 and disposable Anvil; native test asserts actual funding/binding/terminal event links, escrow version, parent hash, signer/nonce/receipt/attempt links, deterministic bytes, and unchanged DB/send state. Finality remains a simulated checkpoint; no production finality inferred. Source/test trees were unchanged between `fee82b98` and the local documentation successors used by the run. JUnit SHA-256 `535a34b3c0282c178e238278e542c2b3711f4783572abb0563916362ebd5eec7`. Cluster stopped cleanly; no test-only shim was added. Initial sandbox startup failed with restricted-token error 87; authorized execution outside the sandbox succeeded.
- N=4 TV5 patch: base `45deee431318d564f80dfdee76201118590f537e`, effective tree `1fc9bb8f448a93209367bc59c19d0ce75787d81a`; patch SHA-256 `03a66dcc4ea27c2bac2cd6f39de67e677703968d5165933f46654e98e58ab81f`. Independent 72 classification/builder/Supervisor/RPC tests plus 21 cycle/threaded-UoW tests PASS. ACK-SCOPED for the terminal RPC classification correction only; see #338 comment `8028510987`. Native Manager N=4 fault-path execution and published exact commit/hosted CI remain NOT_RUN. Separate direct native suites do not close that evidence gap.

## Security and license evidence

The received private CSV and provenance match SHA-256 `a5ab947eef7148dba413f68031d129083444047ad3c802bf7bff6d473658ec6a` and `8f7a603464c98e7499315b1c76538e40eae1da9d1e516c4bd3144682203aa29f`. Immutable local copies and a reproducible 481-row overlay are outside Git. Every candidate row remains OPEN: 5 Critical and 185 High. Exact-version delta 180/111/10; image/CVE/package delta 190/101/0. No scanner absence is classified as package removal, patched build or non-exploitability.

Six candidate CVE-2026-146838 High rows are explicitly retained (libc6/libc-bin in three images, 2.36-9+deb12u15). Debian still lists that Bookworm build vulnerable: https://security-tracker.debian.org/tracker/CVE-2026-146838 . Frontend CVE-2026-8376, CVE-2026-13221 and CVE-2026-42496 are baseline perl-base 5.36.0-7+deb12u3 rows absent from the candidate scanner results. Debian lists the source fix at 5.36.0-7+deb12u4; absence does not establish that this package was upgraded or removed. Sources: https://security-tracker.debian.org/tracker/CVE-2026-8376 , https://security-tracker.debian.org/tracker/CVE-2026-13221 , https://security-tracker.debian.org/tracker/CVE-2026-42496 . Exact package/SBOM and distributed-layer evidence remain TV5 actions; the 32-bit applicability condition of CVE-2026-8376 alone is not used to close the scanned image finding.

Scanned source patch (15,198 bytes, SHA-256 `14b26ccf86947a27caba71a1dbcfd9b9bdc85225538dfc711b29b7cc0b54fdff`) was independently applied to `a7d9810fe06feabddb85ede5f1cf0a0d5b98bfcf`, reproducing tree `9036f7ceb0f3ad5f03fdda9bb862dfd1576fe6e6`. Its backend/simulator Python 3.12.16 base and frontend Node 24.24.0 / Debian N2 runtime differ from current #338's Python 3.12.15 / Node 24.22.0 inputs. Dependency locks and .dockerignore match for the compared build-input paths. Full context trees differ. The new scan does not certify #338. Final images need matched scans, exact IDs/archive hashes/DB provenance, real image SBOM/license evidence, N2 checks across every distributed layer, Compose and required browser evidence.

The original D4 198-row register bytes (SHA-256 `6f5c06b2d92ff4aa008e50ddda764eaf6d348bab4d9aeaa55978dccc3a921804`) were not located in the inspected workspace. The private overlay marks all 481 rows as awaiting this original-register join; it does not manufacture it. Eight historical unnamed High findings remain unresolved/unmapped. TV3 needs the original register through a private transfer to finish the exact join. Do not publish the private CSV or archives.

O2 r2/r3 are preserved outside Git, archive hashes `caa1ec61c2536baf356d9cb7634556947dae6a4264901ead0e9cc37448b3ef95` / `1571e350d35fcbdf972cd1639e3f29de96a9df86051c99a2af5c74590849d60a`. D5 remains local `0836987d`, C7 PARTIAL; the new D1-D4/N2 scan does not establish the D5 wheel delta or legal/source-build equivalence. Historical lock/image SBOMs and NOTICES remain historical; none was regenerated against an unbuilt current image.

## Delivery and dependency crosswalk

| Scope | Disposition | Owner/action before closure |
|---|---|---|
| C-ABI | PASS within existing bounded vectors | preserve frozen ABI |
| C-TOKEN / C-WALLET | PARTIAL | TV2 durable writer/readback/ACL and TV5 canonical composition |
| C-FAUCET / D2 | finish-tail integrated, unmounted; P1 OPEN | fresh reservation verdict before send, corrected test_4b, all four TV2 store follow-ups; TV5 NO_OWNERSHIP_ACQUIRED masking correction, cancellation/drain; no blind mutation retry |
| C-ESCROW / recovery / D1 | source/native corrected, review pending | TV2 corrected-D1 independent review/native replay and G3 inventory/SQL-ACL contracts; finality parameters remain explicit, no fallback latest |
| C-ANCHOR | PARTIAL | TV2 obligations/persistence proposal and TV5 finalized authoritative readback |
| C-COMPARE / Reader / D3 | order-(b) six cases recognized by TV1; Reader P1 OPEN | TV2 readiness/packet test 12; real reader + 0031/R291-03 combined native evidence; TV5 listener, whole-resolve retry, drain and real failure lifecycle; fake-verdict limits retained |
| C-PREFLIGHT | PARTIAL | fee/gas/custody approved inputs and obligation gates |
| C-ACC / funded E2E | NOT_RUN as full integrated path | TV2 BIND identity/authoritative readback/effective ACL/freshness/unknown-COMMIT reconciliation and fixtures; TV5 N=4/canonical UoW/BIND→BOUND→admission/committed Job readback; TV4 quote pins/payee-fence/freshness |
| NV47 / D4 | private matched overlay complete; final-image disposition HOLD | original D4 register join, TV5 final candidate scans/package/layer/license evidence and TV1 per-finding disposition |
| NV48 / D5 / C7 | PARTIAL/BLOCKED | approved matched Linux D1-D4 vs D1-D4+D5 evidence, provenance/source obligations and owner decision |

Trusted manifest derivation uses the existing `common/manifest_streams.py` with one independently supplied JCS hash. Preserve Option A compatibility, approved stream dependencies, canonical resources and explicit finality/freshness inputs. No new finality number, grant or producer contract is inferred. Mint/approve/fund harness evidence and DB-owner-inserted BIND rows do not prove authoritative BOUND or committed Job readback.

## Remaining landing packet conditions

#337 latest observed `ecd3e2a04fdf32d25f3ed7b71bd80100f23046a6` must become eligible first. #338 remains Draft/HOLD. Corrected D1 and N=4 need their scoped owner evidence before ordinary integration; source tests and CI must then bind to the stable combined tree. No additional aggregate PR, cherry-pick, reset, SQL/ACL, main merge, activation or waiver was performed.

The earlier 17 Windows failures are not accepted as baseline-equivalent from counts alone. Original paired test identities/messages/tracebacks/root-cause evidence was not available in this packet; final comparison remains HOLD until those artifacts are supplied. Existing passing tests were not broadly rerun. Owner ETAs have not been supplied; no ETA is invented. TV1 must explicitly distinguish safe landing deferrals from mount/activation and system acceptance gates.

## Update after the D1 integration, 2026-12-24

Agent-assisted; not human approval or acceptance. This section supersedes the D1, register and Windows statements above.

- **D1 integrated.** Ordinary merge `113553db546d04d7afb3ab652591debcde318d0b` of `fee82b98` into #338 `0bfa11ae`; only the two documents conflicted, both sides kept. Backend, contract, frontend, simulator, tool and workflow trees equal `fee82b98`. That is `b9202471` (full CI `51539657224`: 12,631 passed, 248 skipped, 0 failed) plus the D1 fix (focused and native runs above). Settlement cases of both owners are kept.
- **TV2** accepted the corrected scoped delta for integration (`8028836977`): agent-assisted source read, no replay. An independent human review and a non-author native replay are still owed before landing.
- **D4 register.** The 198-row register was found and its SHA-256 matches. Joined to the 481-row scan (join file SHA-256 `cfbee8b6a0f493fc8ebf85e04ffc8e1e5199964ef64cf1520339ba0518f58177`, private): all 98 rows NV47 claims to fix are in the baseline scan and none is on the candidate scan; 101 rows are gone, of which 3 are not claimed fixed (`CVE-2026-127109`, `CVE-2026-8376`, `CVE-2026-93750`, frontend). The candidate still has 190 open rows. The join does not identify the eight historical unnamed findings.
- **Windows failures.** The 17 failing tests were rerun at `b9202471` and compared with the run at `cc8051a6`: the same 17 identities, no difference in message or deepest location. They come from Windows file mode and lock behaviour. Logs (not committed) SHA-256 prefixes `1c4a95c26d14d92a` and `8b641f506945b7a9`. This is baseline equivalence on this machine, not a Windows PASS.
- **Reader readiness** (`8029737413`). Local combined tree with #337 `036af369`: packet test 12 8/8, real reader with 0031 44/44, reader test-schema files 83/83. Open blocker: the proposed gate rejects any member of `gpm_evidence_reader`, so it defers every Dispute once a Reader login exists. Owner decision: TV1, with TV2.
- Coordination posted: `8029737413` (TV2), `8029738089` (TV5), `8029738758` (pin), `8029739435` (TV1).
