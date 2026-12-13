# TV2 B-DIS-SCHEMA (`0016_dispute_schema`)

Schema only. Issue #189, legacy IDs `B01B` and `B01C`. Applying the revision to a deployment, activating Disputes and
recovery are not authorized by this change.

## What the database enforces

- One Dispute per Job, citing a receipt and a Client of that same Job.
- The shape of `OPEN` and `RESOLVED`; identity and filing time never change; a `RESOLVED` Dispute never changes.
- An `OPEN` Dispute is never deleted. The cascade from `jobs` is refused with it, so the Phase 2 purge keeps the whole
  Job graph and reports `GUARD_REFUSED`. A `RESOLVED` Dispute is purged with its Job; the Worker aggregate stays.
- One retention exception per Dispute with fixed one hour and 24 hour clocks; a `CLOSED` one never changes.
- The shape of a correction on a contribution and its link to a Dispute of the same Job.

The Phase 2 invariant "no correction exists" holds at `0015_job_purge` and is still tested at that revision. Results
recorded under it are evidence for Phase 2 only, not for the correction rules of this revision.

## What it does not enforce (later delivery obligations)

The constraints above do not prove any of these. Each needs its own implementation, tests and authorization.

| Obligation | Owner of the later work |
|---|---|
| Only an eligible Job accepts a filing; the half-open seven day window `[terminal_at, terminal_at + 7 days)` by the database clock | `B-DIS` (`TX-OPEN-DISPUTE`) |
| Listing then Job lock order, and the Client's authenticated ownership at filing time | `B-DIS` |
| The cited receipt is the accepted evidence the Dispute is about | `B-DIS`, `C-COMPARE` |
| A correction only after `UPHELD`, exactly once, with the aggregate adjusted once | `B-DIS` |
| Writing, repairing and escalating the retention exception marker | Manager retention work |
| Held Worker, resolution (`D02`, fence delta 3.4.1): take the shared Worker lock first, read the hold in a later statement, and leave the Dispute `OPEN` while held, with no decision, reputation adjustment or purge. Both commit orders need tests | `B-DIS` (`TX-RESOLVE-DISPUTE`) |
| Held Worker, cleanup (`D01`, ADR-006 addendum): the hold overrides the 3600 second post-resolution bound; for expired evidence the bound starts when the last applicable hold ceases and the evidence is otherwise eligible | Manager retention work |
| Adjudication identity and its grants | Not approved; needs the TV3 ACL decision |

Until then nothing may activate Disputes or write a correction. In particular the schema does not enforce `D01` or
`D02`: an owner session can resolve a Dispute and write a correction while the Worker is held.

## Runtime privileges

- `gpm_api_rw`: `INSERT` on `disputes (job_id, signed_result_id, client_id, reason)`; `SELECT` on `id`, `job_id`,
  `signed_result_id`, `client_id`, `reason`, `status`, `decision`, `filed_at`, `resolved_at`, `decision_reason`.
- `gpm_manager_rw`: `SELECT`, `INSERT` and the progress `UPDATE` columns of `retention_exceptions`.
- `gpm_purge_rw`: unchanged from `0015_job_purge`.
- No new role, no `DELETE`, no resolution column and nothing on `simulation_references`.

Reads still missing and deliberately not granted here: the API cannot read `signed_results` for a filing (it already
reads `jobs.terminal_at` through its table `SELECT` on `jobs`), and the Manager cannot read `disputes` for the retention
monitor.

## Rollout readiness

The Phase 2 pin stays `0015_job_purge`. `0016_dispute_schema` is accepted by exact id, and then the probe also checks its
grants, its three guard functions and triggers and its constraints and foreign keys. The migration runs the same check
before it commits. This is a targeted check, not a schema audit.

## Open before landing

- `B-BASE` acceptance. A merged #111 is not that acceptance.
- TV3 security compatibility is `ACK_WITH_ACTIONS` for `318b1ee` (an assisted review, not a human approval).
- Two independent human reviews (L2).
