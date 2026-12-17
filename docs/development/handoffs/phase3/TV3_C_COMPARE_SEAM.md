# C-COMPARE (C04A) provider seam: missing capabilities

**Status: PROPOSAL for TV1. Nothing here is DDL, a grant, a role or an accepted contract.** Direction:
[DEC-P3-CCOMPARE-EVIDENCE-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/291#issuecomment-7811008288).
TV2's schema, ACL and fence proposal:
[#291 comment 7811377723](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/291#issuecomment-7811377723).

## What exists

`backend/src/gpu_marketplace/disputes/verdict_provider.py`: the comparison over one evidence snapshot, an opaque
`evidence_version`, typed refusals, and `ResolverVerdictAdapter` for the port of PR #291. There is no protected source.
The default answers `CAPABILITY_UNAVAILABLE`, so resolution stays deferred. Tests use in-memory input only.

## What is missing

1. **Protected reader.** A dedicated identity, separate from the Manager and API logins, with column `SELECT` only and
   no write:
   - `simulation_references (job_id, algorithm_version, expected_outcome, expected_failure_reason, expected_digest,
     evidence_version)`, never `seed_value`;
   - `signed_results (result_id, job_id, outcome, failure_reason, result_digest)`;
   - `disputes (id, job_id, signed_result_id, status)`.
2. **Database-maintained evidence version.** Not derived from protected content, new on every insert, update, deletion
   and replacement or repair, never reused.
3. **Comparison-rule revision.** The decision requires the version to be bound to it. The seam carries none today.
4. **Lock-time recheck** of the version by the resolver, under a lock or fence shared with evidence writers (TV2). The
   seam's own confirmation ends before the resolver takes its locks and does not replace it.
5. **One typed port.** `ResolverVerdictAdapter.verdict` returns the exact `ProtectedVerdict` or `Refused` and drops the
   version; `pinned` returns it beside the verdict. This is interim. TV2 proposes extending `ProtectedVerdict` in place;
   until the resolver receives and rechecks the version, no protected source may be wired through the adapter.

## NOT_RUN

Real protected source, real grants and isolation, evidence immutability or version, lock-time recheck, resolver
integration on PostgreSQL, R291-03.
