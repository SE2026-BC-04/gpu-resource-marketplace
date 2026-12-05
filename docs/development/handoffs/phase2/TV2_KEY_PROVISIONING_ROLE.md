# TV2 Worker key provisioning role: handoff

**Owner:** TV2 · **Writer and CLI:** TV3 · **Deployment and credentials:** TV1 · **Date:** 2026-12-05
**Authorization:** `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` (PR #167 comment 7429273789, KL-D02 and KL-D03); TV2 queue in issue #159 comment 7429432197; retire lock order in `DEC-P2C-SECURITY-CLOSEOUT-03` (issue #159 comment 7430402200).
**Status:** implemented and tested on a disposable database; no login, credential or deployment. It sits on top of PR #169 (`0011_worker_key_raw_unique`). Merging does not authorize applying the revision to a deployment.

## 1. Identity

| Role | Kind | Created by | Purpose |
|---|---|---|---|
| `gpm_provision_rw` | `NOLOGIN` | role bootstrap | holds the grants |
| `gpm_provision_app` | `LOGIN`, member of the group only | nobody yet: a real operator credential on TV1's authorization | the expected role the CLI is given (`GPU_MARKETPLACE_PROVISIONING_EXPECTED_ROLE`) |

TV1 approved both names (issue #159 comment 7435571226) and TV3 confirmed them in its review of PR #172. The writer requires `current_user` and `session_user` to equal the expected role (KL-35), so the group is never the expected role. The writer takes that role from the operator and does not hard-code the reserved name. The bootstrap verifies an existing login (attributes, exactly this one membership, no member of its own) and refuses drift; it never creates it or changes its password. Operators must not grant either role to a runtime role.

## 2. Revision `0012_key_provisioning_grants`

- Grants of the group: `CONNECT`, `USAGE` on schema `public`, `SELECT(id)` on `workers`, `SELECT(worker_id, status)` on `jobs`; on `worker_public_keys` `SELECT(key_id, worker_id, public_key_raw, retired_at)`, `INSERT(key_id, worker_id, public_key_raw)`, `UPDATE(retired_at)`. `registered_at` is neither read nor written by the writer, so it is not granted.
- Guard `trg_worker_public_keys_guard_update`: only active to retired, once, with `retired_at` replaced by database time; any other update is `23514` / `ck_worker_public_keys_retire_once`, for the owner too. Offline repair of a key row therefore needs an explicit trigger disable.
- No `DELETE` guard: deletion is denied by privilege (KL-D02); retention does not delete keys.
- Preconditions and downgrade rules are in `backend/migrations/README.md`. The downgrade also revokes a `CONNECT` the group held before the upgrade; this is intended.
- The privilege check judges effective privileges on the relations of schema `public`, and any recorded grant, default privilege or ownership of either role elsewhere in this database. What `PUBLIC` may do outside those relations is not judged.
- No runtime privilege changes. `0008` to `0011` name the new head in `APPROVED_HEADS`.
- The rollout readiness probe expects `0012` and lists the new guard as mandatory. It does not audit the provisioning roles: the Manager does not depend on them.
- Revision `0013_worker_security_hold` later adds the fence columns of `workers` to this group; that `UPDATE` also permits a row lock on `workers`. See `TV2_WORKER_SECURITY_HOLD.md`.

**Rollout order:** run the role bootstrap of this revision before `alembic upgrade head`; otherwise the revision refuses with the group missing.

## 3. Lock order

`database-design.md` 11.1.2 now records the approved retirement order (Worker exclusive, `key_id` exclusive, recheck, `retired_at`), replacing the `ACCEPT-03` row. The same row in the GA-6 note on PR #140 is still the old one. Advisory locks need no grant. Native cases here show, under the provisioning login, that retirement waits for an allocation's shared Worker lock, and that while the writer holds both locks the next allocation waits and a rejection's key try-lock fails.

## 4. Evidence

Windows 11, disposable PostgreSQL `16.15` (`postgres:16.15-bookworm`, `127.0.0.1:55432`, timezone `Asia/Bangkok`). The reserved login exists only inside a test and is dropped afterwards.

| Run | Result |
|---|---|
| `test_key_provisioning_role_postgres.py` before the revision: RED | 51 failed, 16 passed (the runtime refusals that already held) |
| Provisioning, bootstrap, readiness, migration, grant and schema files together | 574 passed, 1 failed: a test query asked a sequence privilege of a non-sequence; the query and its twin in the revision now guard that with `CASE` |
| `test_key_provisioning_role_postgres.py` after that fix | 67 passed |
| Local combination of this change with PR #167 at `edfcb55`, not committed: TV3's writer under `gpm_provision_app` at head `0012` (register, rotate, retire, reused key, refused identities), plus TV3's native lifecycle, identity and unknown-`COMMIT` files | 20 passed |
| Full `backend/tests tests` | 5213 passed, 13 xfailed, 19 failed: the 18 known ones below and one D7 round-trip test whose ACL comparison did not expect the provisioning entries to leave with the downgrade |
| `test_listing_d7_postgres.py` after correcting that comparison | 21 passed |
| TV3 review of the `0012` part at `e9f31ec`, as reported on PR #172: role test file; TV3 lifecycle and identity with readiness and unique-key files | 67 passed; 191 passed |
| Check of grants beyond the public relations: RED | 6 failed, 67 passed |
| Full `backend/tests tests` after the change | 5564 passed, 13 xfailed, 18 failed: the known ones below |

Only the first four interop cases run at head `0012` under the reserved login; TV3's own files use their temporary roles on earlier revisions. This is not `N-13` / `N-14` evidence: those need the real writer against a real rejection on #140.

The 18 known local failures are 13 tests of `test_cd_delivery.py` and 3 of `test_cd_final_remediation.py` (deployment controller on a Windows host) and 2 browser end-to-end tests (frontend dependencies not installed). They are not reported as passed.

**NOT_RUN:** a local Linux run; simulator and frontend suites; browser end-to-end tests; any deployed Compose stack; an upgrade of a deployment; a real provisioning login or credential.

## 5. Open

- TV1: source review of the grant matrix; the real login, credential delivery and any deployment.
- No committed test runs `WorkerKeyLifecycleV1` under the reserved login at head `0012`; TV3 offered to add it after this lands. Then `N-13` / `N-14` on #140.
