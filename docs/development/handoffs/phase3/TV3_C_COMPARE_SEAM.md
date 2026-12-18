# C-COMPARE (C04A) provider seam: missing capabilities

**Status: PROPOSAL for TV1. Nothing here is DDL, a grant, a role or an accepted contract.** Direction:
[DEC-P3-CCOMPARE-EVIDENCE-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/291#issuecomment-7811008288).
TV2's schema, ACL and fence proposal:
[#291 comment 7811377723](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/291#issuecomment-7811377723).

## What exists

`backend/src/gpu_marketplace/disputes/verdict_provider.py`: the comparison over one evidence snapshot, typed refusals
and the provider. There is no protected source. The default answers `CAPABILITY_UNAVAILABLE`, so resolution stays
deferred. Tests use in-memory input only.

The port is `ProtectedVerdict` in `resolution_ports.py`, extended in place (no parallel contract): `subject`,
`comparison`, `expected_category`, `evidence: EvidenceVersion`, `rule_revision: str`, no defaults. `EvidenceVersion`
wraps a `uuid.UUID`: equality and hash only, no ordering, no accessor, `repr` shows only the type. The source attests it;
the provider passes it on unchanged and never creates, defaults, derives or rotates one. A refusal is a plain `Refused`
and carries no version. `COMPARISON_RULE_REVISION = "c04a-1"` lives in `disputes/comparison.py`.

## What is missing

1. **Protected reader.** A dedicated identity, separate from the Manager and API logins, with column `SELECT` only and
   no write:
   - `simulation_references (job_id, algorithm_version, expected_outcome, expected_failure_reason, expected_digest,
     evidence_version)`, never `seed_value`;
   - `signed_results (result_id, job_id, outcome, failure_reason, result_digest)`;
   - `disputes (id, job_id, signed_result_id, status)`.
2. **Database-maintained evidence version.** Not derived from protected content, new on every insert, update, deletion
   and replacement or repair, never reused.
3. **Comparison-rule revision.** The seam now carries `rule_revision` beside the version and passes the source's value
   on unchanged once it equals `COMPARISON_RULE_REVISION` exactly; any other value is refused `REFERENCE_UNSUPPORTED` with no version.
4. **Lock-time recheck** of the version by the resolver, under a lock or fence shared with evidence writers (TV2). The
   seam's own confirmation ends before the resolver takes its locks and does not replace it.
5. **One typed port: done.** `ProtectedVerdict` carries the version and the revision, so the former `Pinned*` types and
   `ResolverVerdictAdapter` are removed. The resolver still has to receive the version and recheck it under its locks
   (item 4) before any protected source is wired in.

## NOT_RUN

Real protected source, real grants and isolation, evidence immutability or version, lock-time recheck, resolver
integration on PostgreSQL, R291-03.
