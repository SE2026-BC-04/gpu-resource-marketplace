# SeaweedFS S3 compatibility gate (B-S3 / B05A)

Real-backend gate for the Phase 3 private object store. No mocks, no S3 emulator: every test talks to the
pinned SeaweedFS container started by `compose.yaml`. This directory is independent of the runtime
(nothing in `backend/`, `manager`, `simulator` or `frontend` imports it) and of the main Compose stack.

## Pins

| Item | Pin |
|---|---|
| SeaweedFS | `chrislusf/seaweedfs:4.57@sha256:ac75168c58bd25cb9a01ae7e41647373c53a20894ed5696f3aa2d17f12a29e6f` (release 4.57, 2026-12-07, linux/amd64 index digest; license Apache-2.0) |
| S3 client | `boto3` 1.44.21 / `botocore` 1.44.21 via `uv.lock` (Apache-2.0) |
| Compose | v2.39.4 in CI (same as the other jobs) |

Changing any pin is a new compatibility decision: re-run this gate; failure is HOLD, no silent fallback.

## Isolation

- Own Compose project `gpm-s3-compat-<random>`, own network and volume, host port bound to `127.0.0.1` (ephemeral).
- No dependency on PostgreSQL, API, Manager or Simulator; container limits: 1.5 GiB RAM, 2 CPUs, 512 pids.
- Identities and secrets (`backend` admin, `tenant_a`, `tenant_b`, read-only `reader`) are generated per run by
  `tests/conftest.py`, rendered into a temp `s3.json` mounted read-only. Nothing secret is committed; they are
  disposable test values. The project is removed with `down --volumes` in a `finally`.

## Run

```bash
docker info                                   # Docker Desktop must be running
uv sync --project storage/s3-compat --locked --group dev
uv run --project storage/s3-compat --locked --group dev pytest storage/s3-compat/tests -rs
```

About 3 minutes. CI job `storage-s3-compat` (Full CI only, required by `quality-gate`) runs the same command and
fails on any skipped, failed or empty result (`tools/verify_junit_evidence.py`).

## What is verified

| Area | Evidence (test module) |
|---|---|
| Authentication | wrong secret `SignatureDoesNotMatch`, unknown key `InvalidAccessKeyId`, anonymous GET/HEAD/PUT/DELETE/list all 403 (`test_auth_acl`) |
| Private bucket | default ACL has no `AllUsers` grant; tenants cannot create buckets, change ACLs or set `public-read`; no bucket-name disclosure (`test_auth_acl`) |
| Access control | prefix-scoped identities: tenant reads/writes only `staging/<t>/`, reads `final/<t>/`, cannot write `final/`, no cross-tenant read/list/copy/multipart (`test_auth_acl`, `test_versions_presign_multipart`) |
| Upload/download | roundtrip, empty/binary, range (incl. 416), 12 MiB multipart, 50 MiB file inside the container limits (`test_objects`) |
| Metadata | content type, user metadata, length, last-modified preserved; `MetadataDirective=REPLACE` (`test_objects`) |
| Digest | `x-amz-checksum-sha256` verified server-side (`BadDigest`, no object left), Content-MD5 mismatch rejected, multipart ETag is not a content digest so sha256 is the authority (`test_objects`) |
| Copy | server-side copy independent of source (delete/overwrite source), missing source fails clean, promotion staging to final is backend-only (`test_objects`) |
| Delete | idempotent, batch delete, exact-version delete removes bytes, plain delete only adds a marker, markers removed by id (`test_objects`, `test_versions_presign_multipart`) |
| Immutability | versioned overwrite keeps old version; Object Lock retention and legal hold block exact-version delete (`test_versions_presign_multipart`) |
| Presign | bound to object/method/TTL/signature and to the issuer's authority; TTL enforced within a measured grace (below); expired upload URL cannot overwrite a final object |
| Multipart | complete, abort, orphan discovery, part after abort `NoSuchUpload`, cross-tenant denied |
| Timeout | paused container: client read timeout surfaces as a transport error in <15 s and the service recovers; stopped container fails fast (`test_zz_resilience`) |
| Restart / persistence | `restart` and `down` + `up` on the same volume: bytes, sha256, metadata, versions, Object Lock, identities/ACL and an incomplete multipart upload all survive (`test_zz_resilience`) |

## Findings the B-STORE design must respect

1. **Presigned TTL is not exact.** A 1 s URL still worked at 3 s and was dead by 8 s; a 5 s URL was dead by 20 s.
   The test pins a bounded grace (dead within TTL + 12 s). Do not claim immediate revocation; use the approved
   proxy where strict access-time authorization is required.
2. **The Admin identity can publish.** `Put*Acl` with `public-read` makes an object/bucket anonymously readable
   (characterized in a scratch bucket). The backend credential must stay backend-only and the storage adapter must
   never call ACL APIs. Tenant identities cannot.
3. **Isolation is by identity prefix scope**, which this gate proves for `staging/<tenant>/` and `final/<tenant>/`.
   Ownership of the real tenant/user id mapping, and quota, are application layer (B-STORE).
4. ETag is MD5 only for single PUT; never use it as the digest.

## Not covered here (belongs to later deliveries; do not read as accepted)

- Quota reservation/global guard, manifest, attachment pin transaction: B-STORE.
- Coordinated encrypted DB + object backup/restore, retention/hold/orphan cleanup SLO: B-CLEAN.
- Concurrency of many writers, large-scale capacity, native restore of the volume: not measured.
- Single-node topology only; no replication/erasure coding claims.
