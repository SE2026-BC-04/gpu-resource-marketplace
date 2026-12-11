# B-STORE attachment port for E-ATTACH (PROPOSED)

**Status:** PROPOSED. Not frozen, not ACKed, not an authorization to land code or activate storage.
**Source owner:** TV2 (B-STORE, B05B/B05C). **Consumer:** TV5 (E-ATTACH, E04A/E04B).
**Date:** 2026-12-11. **Base:** `main@c38a163`, which includes B-S3 (#204, merged). Draft PR #216.
**Sources:** `phase3-mvp/README.md`, issue #189, and the reference drafts of PR #95 (`PHASE3B_DATABASE_STORAGE.md` §3, §4, §7; `PHASE3_INTERFACE_CONTRACTS.md` IF-02, IF-09; `PHASE3E_JOBS_WORKER.md` §8).

The point of this document is to let TV5 prepare E-ATTACH against one port. Names and shapes may still change until TV5 ACKs and TV1 records the G3 scope. TV5 must not ship a fake storage adapter as acceptance evidence.

## 0. What TV5 can use now

| Item | Where | State |
|---|---|---|
| Types, errors, `ArtifactStore` protocol | `backend/src/gpu_marketplace/storage/ports.py` | on #216, PROPOSED |
| Pure rules (request bounds, quota, transitions, attachability) | `backend/src/gpu_marketplace/storage/policy.py`, `backend/tests/test_storage_policy.py` | on #216, tested without database or object store |
| S3 behaviour constraints | `storage/s3-compat/README.md` | on `main` |
| Adapter, tables, grants, router | - | do not exist |

Code E-ATTACH against `from gpu_marketplace.storage.ports import ...` and take the `ArtifactStore` by injection. A test double is fine for E-ATTACH's own unit tests; it is not storage acceptance evidence.

## 1. Types

Python, synchronous (same style as the existing `jobs/ports.py`). `principal` is the authenticated principal already used by Jobs (`user_id`, `role`).

```python
class ArtifactPurpose(StrEnum):
    TEMP_JOB = "TEMP_JOB"
    DURABLE_USER = "DURABLE_USER"

class ArtifactState(StrEnum):
    RESERVED, STAGING, VERIFYING, AVAILABLE, DELETE_PENDING, DELETED

@dataclass(frozen=True)
class AttachmentRef:          # immutable content identity
    object_id: UUID
    content_version: str      # opaque; the store's VersionId of the final object
    sha256: str               # 64 lowercase hex, computed by the server from the stored bytes
    size_bytes: int

@dataclass(frozen=True)
class ObjectManifest:
    ref: AttachmentRef
    owner_id: UUID
    purpose: ArtifactPurpose
    state: ArtifactState
    content_type: str
    created_at: datetime

@dataclass(frozen=True)
class ReserveUpload:
    purpose: ArtifactPurpose
    size_bytes: int
    sha256: str               # declared; verified later against stored bytes
    content_type: str
    request_key: str          # printable ASCII, 8..128

@dataclass(frozen=True)
class UploadReservation:
    reservation_id: UUID
    object_id: UUID
    expires_at: datetime      # database time

@dataclass(frozen=True)
class AttachmentPin:
    intent_id: UUID
    ref: AttachmentRef        # always a TEMP_JOB object
```

## 2. Operations

```python
class ArtifactStore(Protocol):
    def reserve_upload(self, *, principal, request: ReserveUpload) -> UploadReservation: ...
    def upload(self, *, principal, reservation_id: UUID, chunks: Iterable[bytes]) -> None: ...
    def finalize_upload(self, *, principal, reservation_id: UUID) -> ObjectManifest: ...
    def get_manifest(self, *, principal, object_id: UUID) -> ObjectManifest: ...
    def download(self, *, principal, object_id: UUID) -> Iterator[bytes]: ...
    def snapshot_to_temp(self, *, principal, source: AttachmentRef, request_key: str) -> ObjectManifest: ...
    def pin_attachment(self, *, principal, intent_id: UUID, ref: AttachmentRef) -> AttachmentPin: ...
    def delete(self, *, principal, object_id: UUID) -> ArtifactState: ...
```

- Bytes go through the backend (bounded streaming) in both directions. No presigned URL, key, bucket or S3 credential ever reaches a client. This is the proposal because B-S3 measured that presigned TTL is not exact and a presigned URL cannot be revoked.
- `finalize_upload` takes nothing from the client about content. The server hashes one exact staged version, copies that `VersionId` to a new final key with a conditional create, and records the final version. ETag is not a content digest.
- `snapshot_to_temp` is the only way a `DURABLE_USER` object becomes an attachment: a separately charged `TEMP_JOB` copy. Deleting the durable original does not affect the snapshot.
- No object I/O happens inside a database transaction.

## 3. Owner and ACL rules

- Only a `CLIENT` may create or use artifacts, and only its own. The owner comes from `principal`, never from a request field.
- A missing object and another user's object both raise `OBJECT_NOT_FOUND`.
- Worker/Provider, Admin, Manager and Simulator get no artifact content. Admin metadata access is not proposed.
- Object keys are server-generated opaque names. A user filename is never part of a key or of authority.
- The port checks the role itself: for a non-`CLIENT` principal every operation fails with `OBJECT_NOT_FOUND`. E-ATTACH's router applies the usual role check before calling it.

### Process boundary

| Caller | Port | Object store credential |
|---|---|---|
| API process (E-ATTACH router) | yes | yes, the non-Admin identity from B-S3 |
| Browser | through the API only | no, and no network path to the store |
| Manager, Simulator | no | no |
| Retention/cleanup (B-CLEAN) | its own port, not this one | its own scoped credential |

Database roles and grants for the storage tables are not decided and are not part of this handoff.

## 4. Pin and digest contract

- At most one optional attachment per Intent. `pin_attachment` requires: caller owns the object, purpose `TEMP_JOB`, state `AVAILABLE`, and `ref` equal to the stored `content_version`, `sha256` and `size_bytes`.
- Pin before the quote becomes usable. The same `(intent_id, ref)` replays to the same pin; a different `ref` for a pinned intent is a conflict. Changing the attachment needs a new intent.
- `sha256` and `content_version` belong in TV5's quote request fingerprint.
- A pinned object cannot be deleted or swept (`OBJECT_HELD`).
- Transfer of the pin to the Job at admission, and release after a durable `ABORTED_NO_JOB`, happen inside TV2's admission/abort transaction (B-ADMIT). They are not E-ATTACH calls.
- The attachment is opaque input. It is not executed, not sent to the Simulator (`simulation_input` stays `{"workload_profile":"demo-v1"}`), and the V1 signed `result_digest` does not cover it.

## 5. Lifecycle, quota, errors

`RESERVED -> STAGING -> VERIFYING -> AVAILABLE -> DELETE_PENDING -> DELETED`. Any state before `DELETED` may move to `DELETE_PENDING` (expired reservation, digest mismatch, owner delete). `DELETED` is reported only after the exact version is confirmed gone.

Quota: `used + reserved + requested <= limit`, checked atomically for the owner and purpose and for the global physical cap. Staging bytes, snapshots and delete-pending bytes stay counted until confirmed gone. Calibration candidates (not release values, all configuration): 1 GiB durable and 512 MiB temp per Client, 50 MiB per file, 30 min reservation, 24 h unattached temp.

| Error code | Meaning |
|---|---|
| `VALIDATION_ERROR` | bad size, digest, content type or request key |
| `QUOTA_EXCEEDED` | owner or global limit |
| `OBJECT_NOT_FOUND` | missing, deleted, or not yours |
| `UPLOAD_EXPIRED` | reservation expired |
| `DIGEST_MISMATCH` | stored bytes differ from declared size or digest |
| `OBJECT_HELD` | pinned or held, cannot delete |
| `OBJECT_VERSION_CONFLICT` | `ref` differs from the stored identity, or wrong state |
| `IDEMPOTENCY_CONFLICT` | same `request_key`, different request; or second attachment for an intent |
| `STORAGE_UNAVAILABLE` | retriable; no state is advanced |

Every failure is `ArtifactError`, with the value in `.code` (`ArtifactErrorCode`). It carries no key, bucket, SQL or content. HTTP routes and status codes are not defined here; they need their own API contract delta.

### Per operation

| Operation | Needs | Errors | Retry / replay |
|---|---|---|---|
| `reserve_upload` | valid request | `VALIDATION_ERROR`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT` | same `request_key` and request returns the same reservation |
| `upload` | own reservation, not expired, `RESERVED` or `STAGING` | `OBJECT_NOT_FOUND`, `UPLOAD_EXPIRED`, `OBJECT_VERSION_CONFLICT`, `DIGEST_MISMATCH` (more bytes than declared) | may be sent again until finalize |
| `finalize_upload` | uploaded bytes | `OBJECT_NOT_FOUND`, `UPLOAD_EXPIRED`, `OBJECT_VERSION_CONFLICT`, `DIGEST_MISMATCH` (object goes to `DELETE_PENDING`) | on an `AVAILABLE` object returns the same manifest |
| `get_manifest` | own object, not `DELETED` | `OBJECT_NOT_FOUND` | read only |
| `download` | own `AVAILABLE` object | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT` | read only |
| `snapshot_to_temp` | own `AVAILABLE` `DURABLE_USER` object matching `source` | `VALIDATION_ERROR`, `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT` | same `request_key` and source returns the same copy |
| `pin_attachment` | own `AVAILABLE` `TEMP_JOB` object matching `ref` | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `IDEMPOTENCY_CONFLICT` | same `(intent_id, ref)` returns the same pin |
| `delete` | own object, no pin or hold | `OBJECT_NOT_FOUND`, `OBJECT_HELD` | returns the current state; `OBJECT_NOT_FOUND` once `DELETED` |

Any operation may also raise `STORAGE_UNAVAILABLE`. After it, retry with the same identifiers; do not reserve again under a new `request_key`.

## 6. Open items

Consumer ACK requested from TV5:

1. Backend streaming (no presigned URL) fits the E-ATTACH/E-UI upload flow.
2. `intent_id` exists as a stable preparation identity before the quote is signed.
3. The operation set above is enough for E04A/E04B.

Needs TV1 or an owner decision before the dependent part can be built:

| Blocker | Blocks |
|---|---|
| No recorded G3 scope for B-STORE | landing any B-STORE code, and therefore E-ATTACH |
| Storage tables (candidates 34-36) have no frozen DDL; their migration follows #206 and then B-FIN-SCHEMA on the single TV2 lane | schema, repository, adapter wiring, grants, race tests |
| No intent persistence yet (E-INTENT / B-ADMIT) | a real `intent_id` for `pin_attachment` |
| Global byte cap, file count, concurrent transfer limit, content type allowlist not decided | release configuration |
| NFR-D03 delta for external object deletion and D15 backup/retention policy not synchronized into the normative docs | delete saga acceptance, B-CLEAN |
