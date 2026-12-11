# B-STORE attachment port for E-ATTACH (PROPOSED)

**Status:** PROPOSED. Not frozen, not ACKed, not an authorization to land code or activate storage.
**Source owner:** TV2 (B-STORE, B05B/B05C). **Consumer:** TV5 (E-ATTACH, E04A/E04B).
**Date:** 2026-12-11, revision 2. **Base:** `main@66bfc8a` (includes #204 and #206). Draft PR #216. Revision 2 answers the TV1 review points and the TV5 cross-review of `cecf056`.
**Sources:** `phase3-mvp/README.md`, issue #189, and the reference drafts of PR #95 (`PHASE3B_DATABASE_STORAGE.md` §3, §4, §7; `PHASE3_INTERFACE_CONTRACTS.md` IF-02, IF-09; `PHASE3E_JOBS_WORKER.md` §8).

The point of this document is to let TV5 prepare E-ATTACH against one port. Names and shapes may still change until TV5 ACKs and TV1 records the G3 scope. TV5 must not ship a fake storage adapter as acceptance evidence.

## 0. What TV5 can use now

| Item | Where | State |
|---|---|---|
| Types, errors, `ArtifactStore` protocol | `backend/src/gpu_marketplace/storage/ports.py` | on #216, PROPOSED |
| Pure rules (request bounds, quota, transitions, upload, finalize, delete, pin) | `backend/src/gpu_marketplace/storage/policy.py`, `backend/tests/test_storage_policy.py` | on #216, tested without database or object store |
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
    request_key: str          # printable ASCII 0x20..0x7E, 8..128, as for Job submission

@dataclass(frozen=True)
class UploadReservation:
    reservation_id: UUID
    object_id: UUID
    expires_at: datetime      # database time

@dataclass(frozen=True)
class AttachmentPin:
    intent_id: UUID
    ref: AttachmentRef        # always a TEMP_JOB object

class IntentState(StrEnum):
    PENDING, ADMITTED, ABORTED_NO_JOB

@dataclass(frozen=True)
class IntentFacts:            # read under lock, see section 5
    intent_id: UUID
    client_id: UUID
    state: IntentState
    quote_published: bool
    deadline_passed: bool     # database time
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

## 4. Lifecycle, quota, errors

`RESERVED -> STAGING -> VERIFYING -> AVAILABLE -> DELETE_PENDING -> DELETED`. Any state before `DELETED` may move to `DELETE_PENDING` (expired reservation, digest mismatch at finalize, owner delete). `DELETED` is reported only after the exact version is confirmed gone.

Quota: `used + reserved + requested <= limit`, checked atomically for the owner and purpose and for the global physical cap. Staging bytes, snapshots and delete-pending bytes stay counted until confirmed gone. Calibration candidates (not release values, all configuration): 1 GiB durable and 512 MiB temp per Client, 50 MiB per file, 30 min reservation, 24 h unattached temp.

| Error code | Meaning |
|---|---|
| `VALIDATION_ERROR` | bad size, digest, content type or request key |
| `QUOTA_EXCEEDED` | owner or global limit |
| `OBJECT_NOT_FOUND` | missing, deleted, or not yours |
| `UPLOAD_EXPIRED` | reservation expired |
| `DIGEST_MISMATCH` | received or stored bytes differ from declared size or digest |
| `OBJECT_HELD` | pinned, held or being copied, cannot delete |
| `OBJECT_VERSION_CONFLICT` | `ref` differs from the stored identity, or wrong state |
| `IDEMPOTENCY_CONFLICT` | same `request_key`, different request; or second attachment for an intent |
| `UPLOAD_IN_PROGRESS` | another upload or finalize attempt holds the object |
| `INTENT_NOT_FOUND` | intent missing or not yours |
| `INTENT_NOT_PINNABLE` | intent already quoted, decided or past its deadline |
| `STORAGE_UNAVAILABLE` | store or database failed; **the outcome may be unknown**, repeat with the same identifiers |

Every failure is `ArtifactError`, with the value in `.code` (`ArtifactErrorCode`). It carries no key, bucket, SQL or content. HTTP routes and status codes are not defined here; they need their own API contract delta.

### Per operation

| Operation | Needs | Errors | Retry / replay |
|---|---|---|---|
| `reserve_upload` | valid request | `VALIDATION_ERROR`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT`, `OBJECT_NOT_FOUND` | same key and request returns the same reservation, also after expiry; after the object is `DELETED`, `OBJECT_NOT_FOUND` (use a new key) |
| `upload` | own reservation, `RESERVED` or `STAGING`, not expired, no live attempt | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `UPLOAD_EXPIRED`, `UPLOAD_IN_PROGRESS`, `DIGEST_MISMATCH` | resend the whole content |
| `finalize_upload` | recorded complete upload | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `UPLOAD_EXPIRED`, `UPLOAD_IN_PROGRESS`, `DIGEST_MISMATCH` (object goes to `DELETE_PENDING`) | resumes an interrupted promotion; on `AVAILABLE` returns the same manifest, also after expiry |
| `get_manifest` | own finalized object, not `DELETED` | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT` (not finalized) | read only |
| `download` | own `AVAILABLE` object | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT` | read only |
| `snapshot_to_temp` | own `AVAILABLE` `DURABLE_USER` object matching `source` | `VALIDATION_ERROR`, `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT`, `UPLOAD_IN_PROGRESS` | same key and source resumes or returns the same copy; same key, other source conflicts |
| `pin_attachment` | own pinnable intent and own `AVAILABLE` `TEMP_JOB` object matching `ref` | `INTENT_NOT_FOUND`, `INTENT_NOT_PINNABLE`, `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `IDEMPOTENCY_CONFLICT` | same `(intent_id, ref)` returns the same pin, also after the quote |
| `delete` | own object, no pin, hold or running copy | `OBJECT_NOT_FOUND`, `OBJECT_HELD` | returns the current state; `OBJECT_NOT_FOUND` once `DELETED` |

Any operation may raise `STORAGE_UNAVAILABLE`. Idempotency scope is `(owner, operation, request_key)`; purpose is part of the request, not of the scope. The store never retries a write whose commit outcome is unknown.

## 5. Intent, pin and quote fingerprint

**Producer (proposed, needs TV4/TV5 ACK).** The quote/intent service (E-INTENT workflow) creates the intent; TV2 persists it (B-ADMIT intent tables). `intent_id` is a server-generated UUIDv4, bound to the authenticated `client_id`, with a scoped request key, a fixed admission deadline and the decision `PENDING` / `ADMITTED` / `ABORTED_NO_JOB`. A client-supplied UUID is never an intent. This persistence does not exist yet.

**Order.** 1. create the intent (`PENDING`, no quote), commit. 2. `pin_attachment`. 3. compute the fingerprint from the pinned `ref`. 4. sign outside locks, then publish the quote only if the intent is still `PENDING`, within its deadline, and its pin equals the fingerprinted `ref`.

**Locking.** The pin transaction locks the intent first (`PinIntentReader.lock_intent`), then quota and object. Quote publication, admission and abort lock the same row, so they serialize with the pin. A unique constraint on `intent_id` allows one pin.

**Rules.**
- At most one optional attachment per intent. A pin never changes; another attachment needs a new intent, so a new request key. A published quote is never edited.
- `pin_attachment` is a server-side step of quote preparation, not a browser call.
- At admission the pin moves to the Job; after a durable `ABORTED_NO_JOB` it is released. Both happen inside TV2's admission/abort transaction (B-ADMIT). A passed deadline or a cleanup run alone never releases a pin.
- The attachment is opaque input. It is not executed, not sent to the Simulator (`simulation_input` stays `{"workload_profile":"demo-v1"}`), and the V1 signed `result_digest` does not cover it.

**Fingerprint (proposed, TV4 owns the quote request).** The quote request fingerprint includes the key `attachment`, always present: JSON `null` without an attachment, otherwise exactly `policy.attachment_identity(ref)` = `object_id`, `content_version`, `sha256`, `size_bytes`. Serialize and hash the same way as Job submission (canonical JSON, SHA-256). The server resolves `ref` from the object it pins; values sent by the client are only compared. Same request key with a different attachment is an idempotency conflict.

## 6. Transfers, concurrency and recovery

- **Upload is all or nothing.** One attempt at a time per reservation, held by a short lease so a crashed attempt does not block forever. Each attempt writes a new version of the staging key and hashes the bytes while streaming. Only if size and SHA-256 equal the declared values is that exact `VersionId` recorded. A short, long, broken or wrong stream records nothing, leaves the object `STAGING` and may be resent. No offsets, no append.
- **Finalize uses the recorded version only,** never "latest". It marks `VERIFYING` under a lease, copies that version to the object's final key with a conditional create, verifies the final bytes, then commits `AVAILABLE` with the final `VersionId` if the state is still `VERIFYING`.
- **Finalize against delete.** Delete commits `DELETE_PENDING` first; the finalize commit then fails with `OBJECT_VERSION_CONFLICT`. Keys are per object, so the delete job removes every version under both keys, and confirms `DELETED` (releasing quota once) only after no attempt lease is live and no version remains.

| Interruption | Durable state | Recovery |
|---|---|---|
| reserve commit unknown | unknown | repeat with the same request key |
| object written, upload not recorded | `STAGING` | resend; if `finalize_upload` succeeds, the upload had been recorded |
| copied to final, commit missing or unknown | `VERIFYING` | repeat finalize: check the existing final object, commit it; never copy over it |
| snapshot copied, commit missing or unknown | snapshot not `AVAILABLE`, source held | repeat with the same key |
| versions deleted, `DELETED` not committed | `DELETE_PENDING` | delete job repeats; deleting a missing version is success |
| client gone for good | reservation expires | cleanup (B-CLEAN) moves it to `DELETE_PENDING` |

**Download.** The server sends `Content-Length` and the SHA-256, in bounded chunks (size is configuration). If the store fails or the content does not match after headers are sent, the server aborts the connection; the client treats a short body or a different hash as failed and downloads again from the start. No range requests.

## 7. HTTP delta (PROPOSED, TV4/TV5 review; routes are not implemented)

Role `CLIENT` only, bearer auth, existing error envelope and `Cache-Control: no-store`. 401 and 403 are decided before the body is read.

| Route | Request | Success |
|---|---|---|
| `POST /api/v1/artifacts/uploads` | `Idempotency-Key`; `{purpose, size_bytes, sha256, content_type}` | `201` (replay `200`) `{reservation_id, object_id, expires_at}` |
| `PUT /api/v1/artifacts/uploads/{reservation_id}/content` | `application/octet-stream`, `Content-Length` equal to `size_bytes` | `204` |
| `POST /api/v1/artifacts/uploads/{reservation_id}/finalize` | - | `200` manifest |
| `GET /api/v1/artifacts/{object_id}` | - | `200` manifest |
| `GET /api/v1/artifacts/{object_id}/content` | - | `200` stream, `Content-Length`, `Content-Disposition: attachment`, `X-Content-SHA256` |
| `POST /api/v1/artifacts/{object_id}/snapshot` | `Idempotency-Key`; `{content_version, sha256, size_bytes}` | `201` (replay `200`) manifest |
| `DELETE /api/v1/artifacts/{object_id}` | - | `202 {state}` |

Manifest body: `{object_id, content_version, sha256, size_bytes, purpose, state, content_type, created_at}`; no owner id, key or bucket. The quote request (TV4) carries only `attachment_object_id`; the client may use the attachment once the quote response reports the quote usable.

| Status | `error.code` | Client action |
|---|---|---|
| 400 | `IDEMPOTENCY_KEY_REQUIRED` | fix the request |
| 401 / 403 | `UNAUTHENTICATED` / `FORBIDDEN` | sign in; not allowed |
| 404 | `OBJECT_NOT_FOUND`, `INTENT_NOT_FOUND` | stop |
| 409 | `UPLOAD_IN_PROGRESS` | wait, retry the same call |
| 409 | `QUOTA_EXCEEDED`, `OBJECT_HELD`, `OBJECT_VERSION_CONFLICT`, `INTENT_NOT_PINNABLE` | refresh state, let the user decide |
| 409 | `IDEMPOTENCY_KEY_REUSED` (port: `IDEMPOTENCY_CONFLICT`) | new key only for a new request |
| 410 | `UPLOAD_EXPIRED` | reserve again with a new key |
| 413 | `PAYLOAD_TOO_LARGE` | file over the limit |
| 422 | `VALIDATION_ERROR`, `DIGEST_MISMATCH` | fix; for a digest mismatch resend the file |
| 503 | `STORAGE_UNAVAILABLE` | back off, repeat with the same key and ids |

## 8. Open items

ACK requested:

1. TV5: operations, retry rules (section 6) and HTTP delta (section 7) are enough for E04A/E04B.
2. TV4 and TV5: intent producer, order and fingerprint (section 5).

Needs TV1 or an owner decision before the dependent part can be built:

| Blocker | Blocks |
|---|---|
| No recorded G3 scope for B-STORE | landing any B-STORE code, and therefore E-ATTACH |
| Storage tables (candidates 34-36) have no frozen DDL; their migration follows #206 and then B-FIN-SCHEMA on the single TV2 lane | schema, repository, adapter wiring, grants, race tests |
| No intent persistence yet (E-INTENT / B-ADMIT) | a real `PinIntentReader`, so any real pin |
| HTTP delta not in the approved API contract | mounting any route |
| Global byte cap, file count, concurrent transfer limit, content type allowlist not decided | release configuration |
| NFR-D03 delta for external object deletion and D15 backup/retention policy not synchronized into the normative docs | delete saga acceptance, B-CLEAN |
