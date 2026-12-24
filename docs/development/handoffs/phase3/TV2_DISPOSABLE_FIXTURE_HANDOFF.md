# TV2 handoff: disposable database, fixture, restore, hash, accounts and committed Job readback

Consumers: TV4, TV5 (#189, TV1 item 5). **Everything here is test setup.** It gives no runtime authority, grant, real login, G3, G4,
activation or acceptance. Written from the source; TV2 has not run this procedure on the revision that contains this file. The commands and
their parameters are in `benchmarks/perf736/README.md`; this page says who does what and what each step proves.

## 1. Two kinds of cluster, never shared

| | pytest | PERF736 fixture |
|---|---|---|
| database name | `gpu_marketplace_test` or `gpu_marketplace_test_<x>` | `gpu_marketplace_perf736_test_<1 to 16 of a-z0-9>` |
| behaviour | every test drops schema `public` | keeps the fixture rows |

Both: PostgreSQL 16, loopback, thrown away after use. The pytest guard refuses a cluster that holds other databases. Each person creates their own
secrets, passed by environment variable or an owner-only file outside the checkout. TV2 sends none.

## 2. Roles

| Identity | Created by | Use |
|---|---|---|
| database owner `gpu_marketplace` | whoever creates the cluster | migrate and seed: **test setup only** |
| `gpm_api_app`, `gpm_manager_app` | role bootstrap | the API and the Manager |
| `gpm_provision_app` | by hand on a disposable cluster | key registration only; it cannot seed |
| `gpm_evidence_app` | by hand, after migration 0031, in one transaction (0031 packet, section 3.6) | the protected reader only |

Never add a grant by hand: the migrations hold the exact matrix.

## 3. Create, restore, hash

1. New database; `python -m gpu_marketplace.common.db_roles`; `alembic upgrade head`. Bootstrap, migrations, fixture tools and the
   service under test come from one source SHA.
2. `generate-fixture.mjs` with a fixed `--source-revision` and `--fixture-epoch-utc`.
3. `provision_fixture.py` phase `identities`; `provision_signer_source.py`; `provision_fixture.py` phase `jobs`. API, Manager and provisioning
   writers are stopped meanwhile.

**Restore** means: a new database and the same steps. There is no dump and no repair of a used fixture. After an error or an unknown COMMIT, do not
retry in place: throw the database away.

**Hash:** `plan_sha256` identifies the plan; `fixture_sha256` is computed from rows read back from the database without volatile values. Two
restores of one plan must give one `fixture_sha256`. A difference stops the run.

## 4. Test accounts

`perf736-client-0001..0552`, `perf736-admin-001..037`, `perf736-worker-0001..`; ids and logins are derived from the plan. One shared test password
of at least 16 characters, through `--password-env`. Tokens come from a real login (`actor_token_inventory.py`), never self-signed.

## 5. Authoritative readback of committed Jobs

An HTTP 201 or a UI state is not proof. Three reads of committed state, in rising scope:

| Question | Read | Identity |
|---|---|---|
| does this Client's Job exist, and in which state | `GET /api/v1/jobs/{job_id}` as its owner | API |
| was this submission or admission committed, after a lost answer | repeat the same call: the request key (submission) or the intent (admission) returns the Job that was committed | API |
| is the whole graph consistent | `backend/tests/perf736_oracle.py`: a read-only snapshot, five violation counts that must all be 0 | any login that can read those tables |

The oracle needs `--source-revision`, `--expected-alembic-revision` and `--fixture-sha256`, and `correctness-oracle.mjs` rejects a
report from another revision or without a fixture hash. It proves consistency of the rows, not performance.

## 6. Not verified

- A recorded native run exists for SCA-1X only, on an earlier revision. SCA-5X has none.
- Restore and hash equality, test logins on the service under test, and the readback of section 5 have no recorded run on `0030` or `0031`.
  Whoever runs them first records the SHA, the plan hash, both fixture hashes and the oracle report.
- If a seed step is refused by a guard, send TV2 the revision, the phase and the error code, without URL or secret. Do not disable a trigger.
