# TV2 Worker key provisioning role: handoff

**Owner:** TV2 · **Writer and CLI:** TV3 · **Deployment and credentials:** TV1 · **Date:** 2026-12-05
**Authorization:** `DEC-P2C-KEY-LIFECYCLE-CLOSEOUT-01` (PR #167 comment 7429273789, KL-D02 and KL-D03); TV2 queue in issue #159 comment 7429432197; retire lock order in `DEC-P2C-SECURITY-CLOSEOUT-03` (issue #159 comment 7430402200).
**Status:** implemented and tested on a disposable database; no login, credential or deployment. It sits on top of PR #169 (`0011_worker_key_raw_unique`, merged into this branch at `a6705f9`). TV1 review `DEC-P2B-PROVISION-FENCE-LANDING-12` (issue #159 comment 7441786859) accepted the direction and required revisions R172-01 to R172-06; section 6 tracks them. Merging does not authorize applying the revision to a deployment.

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
- Upgrade and downgrade refuse unless `alembic_version`, `workers`, `jobs` and `worker_public_keys` resolve to schema `public` (a shadowing `search_path` or temporary table is refused before any lock) and bound every lock wait (the session's `lock_timeout`, or `10s` when it has none, as `0010` and `0011` do); a timeout rolls the transaction back and changes nothing.
- The privilege check (`provisioning_problems`, read-only, catalog only) judges, for the group and for the login when it exists: effective privileges on the relations of schema `public`; schema, database and parameter privileges; functions the role can call outside `pg_catalog` and `information_schema` (`PUBLIC` holds `EXECUTE` by default, so the effective privilege is read); `CREATE` on a tablespace; ownership of any public relation, schema `public` or this database; and any recorded grant, default privilege or ownership elsewhere in this database. It also reads the ACL entries themselves: the group holds column grants only (a table-wide grant is a finding even when its columns equal the matrix), nothing with grant option, and after the revision `CONNECT`, `USAGE` on schema `public` and every matrix column as its own entries, not borrowed from `PUBLIC`. Before the revision the group may hold `CONNECT` and nothing else. The login holds no entry at all and has its privileges by membership alone.
- No runtime privilege changes. `0008` to `0011` name the new head in `APPROVED_HEADS`.
- The rollout readiness probe expects `0012`, lists the new guard as mandatory and runs the same `provisioning_problems` as the Manager (catalog reads only, no new privilege): `ROLE_MISSING` for an absent group, `ROLE_DEFINITION` for a drifted group or login, `PROVISIONING_PRIVILEGES` for any privilege finding. An absent reserved login is not a problem (provisioning disabled); a login that exists is judged as strictly as the group, so a login outside the group, with an extra attribute or a direct grant is reported. The report carries the closed code only; run `provisioning_problems` as the owner for the findings.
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

## 6. TV1 revisions R172-01 to R172-06

| Item | State |
|---|---|
| R172-01 synchronize accepted #169 and `main`, one head | `main` `4baf065` was merged earlier; the #169 branch at `a6705f9` (bounded `0011`, `public` resolution, key uniqueness readiness) is merged here; head still `0012_key_provisioning_grants`, one head. #169 is not yet accepted by TV1. |
| R172-02 bounded lock waits and `public` / `search_path` preflight, both directions | Done: `require_public_resolution`, `bound_lock_waits`, `run_downgrade_guard`; native timeout and shadowing refusals with no partial change. |
| R172-03 exact effective privilege verification | Done: ACL-entry level, ownership, grant options, `CONNECT` / `USAGE`, callable functions, tablespace and parameter grants. No new grant. |
| R172-04 readiness detects provisioning ACL drift | Done: same function, read-only; absent login distinguished from an active misconfigured one. |
| R172-05 role names, PR description and handoff | Names unchanged (`gpm_provision_rw` `NOLOGIN`, `gpm_provision_app`); handoff synced here; the PR description is updated only with the user's approval. A real login or credential is not authorized. |
| R172-06 native tests and full CI on the exact synchronized head | Native tests in this change; CI on the final head is read after the push. `N-13` / `N-14` writer serialization stays separate acceptance. |

Run table (disposable PostgreSQL `16.15`, timezone `Asia/Bangkok`): new tests before the change, 53 failed, 80 passed of the selected ones (the session-own lock timeout cases already held); `test_key_provisioning_role_postgres.py` after, 114 passed; readiness files after, 184 passed; full `backend/tests tests` on the revised tree: 5708 passed, 14 xfailed, 18 failed, the known Windows-host and browser failures below and nothing else.
