# B-STORE attachment port for E-ATTACH (PROPOSED)

**Status:** PROPOSED. Not frozen, not ACKed, not an authorization to land code or activate storage.
**Source owner:** TV2 (B-STORE, B05B/B05C). **Consumer:** TV5 (E-ATTACH, E04A/E04B).
**Date:** 2026-12-11, revision 3. **Base:** `main@b862f52`. Draft PR #216. Revision 2 answered the review of `cecf056`; revision 3 answers TV1 R216-06..09 and TV5 R223-02 on `e6170e2`.
**Sources:** `phase3-mvp/README.md`, issue #189, and the reference drafts of PR #95 (`PHASE3B_DATABASE_STORAGE.md` §3, §4, §7; `PHASE3_INTERFACE_CONTRACTS.md` IF-02, IF-09; `PHASE3E_JOBS_WORKER.md` §8).

**Nothing here is frozen.** Every type, code, rule, route and number below is PROPOSED. The only accepted points are TV1's direction acceptance of 2026-12-11 and TV5's `ACK_WITH_ACTIONS` on the backend-streaming, `intent_id`, `AttachmentRef` and snapshot seams. A consumer ACK should name the commit it ACKs.

The point of this document is to let TV5 prepare E-ATTACH against one port. Names and shapes may still change until TV5 ACKs and TV1 records the G3 scope. TV5 must not ship a fake storage adapter as acceptance evidence.

## 0. What TV5 can use now

| Item | Where | State |
|---|---|---|
| Types, errors, `ArtifactStore` protocol | `backend/src/gpu_marketplace/storage/ports.py` | on #216, PROPOSED |
| Pure rules (input validation, quota, transitions, upload, finalize, delete, fencing, pin and snapshot replay) | `backend/src/gpu_marketplace/storage/policy.py`, `backend/tests/test_storage_policy.py` | on #216, tested without database or object store |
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
    def find_snapshot(self, *, principal, source_object_id: UUID, request_key: str) -> ObjectManifest | None: ...
    def snapshot_to_temp(self, *, principal, source: AttachmentRef, request_key: str) -> ObjectManifest: ...
    def pin_attachment(self, *, principal, intent_id: UUID, ref: AttachmentRef) -> AttachmentPin: ...
    def delete(self, *, principal, object_id: UUID) -> ArtifactState: ...
```

- Bytes go through the backend (bounded streaming) in both directions. No presigned URL, key, bucket or S3 credential ever reaches a client. This is the proposal because B-S3 measured that presigned TTL is not exact and a presigned URL cannot be revoked.
- `finalize_upload` takes nothing from the client about content. The server hashes one exact staged version, copies that `VersionId` to a new final key with a conditional create, and records the final version. ETag is not a content digest.
- `snapshot_to_temp` is the only way a `DURABLE_USER` object becomes an attachment: a separately charged `TEMP_JOB` copy. Deleting the durable original does not affect the snapshot.
- After the original is deleted its `AttachmentRef` can no longer be read, so a retry that still has to pin asks `find_snapshot` first, with the original's object ID and the same request key, and pins the returned `ref`. It answers only for a finished copy, raises `IDEMPOTENCY_CONFLICT` for another source and `OBJECT_NOT_FOUND` once the copy itself is deleted.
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
| `INTENT_NOT_PINNABLE` | no pin yet, and the intent is quoted, decided or past its deadline |
| `ATTACHMENT_TRANSFERRED` | same pin, but the intent is `ADMITTED`: the Job owns the object now |
| `ATTACHMENT_RELEASED` | same pin, but the intent is `ABORTED_NO_JOB`: it was released |
| `STORAGE_UNAVAILABLE` | store or database failed; **the outcome may be unknown**, repeat with the same identifiers |

Every failure is `ArtifactError`, with the value in `.code` (`ArtifactErrorCode`). It carries no key, bucket, SQL or content. HTTP routes and status codes are not defined here; they need their own API contract delta.

### Per operation

| Operation | Needs | Errors | Retry / replay |
|---|---|---|---|
| `reserve_upload` | valid request | `VALIDATION_ERROR`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT`, `OBJECT_NOT_FOUND` | same key and request returns the same reservation, also after expiry; after the object is `DELETED`, `OBJECT_NOT_FOUND` (use a new key) |
| `upload` | own reservation, `RESERVED` or `STAGING`, not expired, no live attempt, attempts left | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `UPLOAD_EXPIRED`, `UPLOAD_IN_PROGRESS`, `DIGEST_MISMATCH`, `QUOTA_EXCEEDED` (physical), `VALIDATION_ERROR` | resend the whole content; attempts are limited, then `UPLOAD_EXPIRED` |
| `finalize_upload` | recorded complete upload | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `UPLOAD_EXPIRED`, `UPLOAD_IN_PROGRESS`, `DIGEST_MISMATCH` (object goes to `DELETE_PENDING`) | resumes an interrupted promotion; on `AVAILABLE` returns the same manifest, also after expiry |
| `get_manifest` | own finalized object, not `DELETED` | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT` (not finalized) | read only |
| `download` | own `AVAILABLE` object | `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT` | read only |
| `snapshot_to_temp` | new key: own `AVAILABLE` `DURABLE_USER` object matching `source` | `VALIDATION_ERROR`, `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `QUOTA_EXCEEDED`, `IDEMPOTENCY_CONFLICT`, `UPLOAD_IN_PROGRESS`, `UPLOAD_EXPIRED` | see snapshot replay below |
| `pin_attachment` | new pin: own pinnable intent and own `AVAILABLE` `TEMP_JOB` object matching `ref` | `INTENT_NOT_FOUND`, `INTENT_NOT_PINNABLE`, `ATTACHMENT_TRANSFERRED`, `ATTACHMENT_RELEASED`, `OBJECT_NOT_FOUND`, `OBJECT_VERSION_CONFLICT`, `IDEMPOTENCY_CONFLICT` | see pin replay in section 5 |
| `delete` | own object, no pin, hold or running copy | `OBJECT_NOT_FOUND`, `OBJECT_HELD` | returns the current state; `OBJECT_NOT_FOUND` once `DELETED` |

Any operation may raise `STORAGE_UNAVAILABLE`. Idempotency scope is `(owner, operation, request_key)`; purpose is part of the request, not of the scope. The store never retries a write whose commit outcome is unknown.

**Input types.** `purpose` must be an `ArtifactPurpose` member (the router converts the wire string), `size_bytes` an `int` (not `bool` or float), `sha256`, `request_key`, `content_type` and `content_version` strings. `content_type` is a `type/subtype` token of at most 127 characters; no allowlist is decided. Any other input is `VALIDATION_ERROR`, never a crash (`policy.validate_reserve`, `validate_ref`, `validate_request_key`).

**Snapshot replay.** Order: authenticate the owner, look up `(owner, snapshot, request_key)`, then decide (`policy.check_snapshot_replay`). The source is checked only for a new key.

| Recorded state for the key | Same full `source` | Different `source` |
|---|---|---|
| none | check the source, copy | - |
| target `AVAILABLE` | return that manifest, even if the durable source has since been deleted | `IDEMPOTENCY_CONFLICT` |
| target `DELETE_PENDING` or `DELETED` | `OBJECT_NOT_FOUND`; never copy again under this key | `IDEMPOTENCY_CONFLICT` |
| unfinished, reservation expired | `UPLOAD_EXPIRED`; use a new key | `IDEMPOTENCY_CONFLICT` |
| unfinished, live attempt | `UPLOAD_IN_PROGRESS` | `IDEMPOTENCY_CONFLICT` |
| unfinished or unknown, no live attempt | reconcile the existing copy, never a second target | `IDEMPOTENCY_CONFLICT` |

A consumer must therefore not require the source to be `AVAILABLE` before calling `snapshot_to_temp` again.

## 5. Intent, pin and quote fingerprint

**Producer (proposed, needs TV4/TV5 ACK).** The quote/intent service (E-INTENT workflow) creates the intent; TV2 persists it (B-ADMIT intent tables). `intent_id` is a server-generated UUIDv4, bound to the authenticated `client_id`, with a scoped request key, a fixed admission deadline and the decision `PENDING` / `ADMITTED` / `ABORTED_NO_JOB`. A client-supplied UUID is never an intent. This persistence does not exist yet.

**Order.** 1. create the intent (`PENDING`, no quote), commit. 2. `pin_attachment`. 3. compute the fingerprint from the pinned `ref`. 4. sign outside locks, then publish the quote only if the intent is still `PENDING`, within its deadline, and its pin equals the fingerprinted `ref`.

**Pin replay (`policy.check_pinnable`).** The pin row is kept after the decision as history. Order: owner of the intent (`INTENT_NOT_FOUND`), then the recorded pin: another `ref` is `IDEMPOTENCY_CONFLICT` in every state; the same `ref` follows the intent decision.

| Intent decision | Pin | Same-`ref` replay | Quote consumer |
|---|---|---|---|
| `PENDING` (quoted or not, also past deadline) | active obligation | the same `AttachmentPin` | publishing still rechecks deadline and pin |
| `ADMITTED` | transferred to the Job | `ATTACHMENT_TRANSFERRED` | read the intent's Job; do not pin again |
| `ABORTED_NO_JOB` | released | `ATTACHMENT_RELEASED` | start a new intent |

An `AttachmentPin` is only ever returned for an active pin. A released pin is never recreated.

**Locking.** The pin transaction locks the intent first (`PinIntentReader.lock_intent`), then quota and object. Quote publication, admission and abort lock the same row, so they serialize with the pin. A unique constraint on `intent_id` allows one pin.

**Rules.**
- At most one optional attachment per intent. A pin never changes; another attachment needs a new intent, so a new request key. A published quote is never edited.
- `pin_attachment` is a server-side step of quote preparation, not a browser call.
- At admission the pin moves to the Job; after a durable `ABORTED_NO_JOB` it is released. Both happen inside TV2's admission/abort transaction (B-ADMIT). A passed deadline or a cleanup run alone never releases a pin.
- The attachment is opaque input. It is not executed, not sent to the Simulator (`simulation_input` stays `{"workload_profile":"demo-v1"}`), and the V1 signed `result_digest` does not cover it.

**Fingerprint (proposed, TV4 owns the quote request).** The quote request fingerprint includes the key `attachment`, always present: JSON `null` without an attachment, otherwise exactly `policy.attachment_identity(ref)` = `object_id`, `content_version`, `sha256`, `size_bytes`. Serialize and hash the same way as Job submission (canonical JSON, SHA-256). The server resolves `ref` from the object it pins; values sent by the client are only compared. Same request key with a different attachment is an idempotency conflict.

## 6. Transfers, concurrency and recovery

**Operation identity.** Every object write (upload attempt, promotion copy, snapshot copy, removal) is recorded before it starts as an operation with its own id, the object, a per-object `generation` that increases on each new operation, a lease and the bytes charged. It stays *open* until the writer reports a definite result or reconciliation closes it.

**Stale completion.** A finished write changes the object only by compare-and-set on `generation` and expected state (`policy.completion_applies`). A superseded writer, or one that finishes after `DELETE_PENDING`, changes nothing: it closes its own operation, its version is garbage to remove, and the caller gets `OBJECT_VERSION_CONFLICT`.

**A lease is not proof.** Expiry only allows a newer operation to supersede (one with a higher generation). It does not close the old one. A silent operation is closed only when the lease is expired, the writing process is known to have stopped, and a quiescence period longer than the longest request the store can still be executing has passed (`policy.may_abandon_operation`). How the last two are established is open (section 9, D2). Until then the operation stays open, and the object can neither become `DELETED` nor release the bytes.

- **Upload is all or nothing.** One attempt at a time per reservation, held by a short lease so a crashed attempt does not block forever. Each attempt writes a new version of the staging key and hashes the bytes while streaming. Only if size and SHA-256 equal the declared values is that exact `VersionId` recorded. A short, long, broken or wrong stream records nothing, leaves the object `STAGING` and may be resent. No offsets, no append.
- **Finalize uses the recorded version only,** never "latest". It marks `VERIFYING` under a lease, copies that version to the object's final key with a conditional create, verifies the final bytes, then commits `AVAILABLE` with the final `VersionId` if the state is still `VERIFYING`.
- **Finalize against delete.** Delete commits `DELETE_PENDING` first; the finalize commit then fails with `OBJECT_VERSION_CONFLICT`. Keys are per object, so the delete job removes every version under both keys, and confirms `DELETED` only when no operation of the object is open **and** a listing of both keys shows no version (`policy.may_confirm_deleted`). A version that a late write creates is therefore always seen: `DELETED` cannot have been reported while that write was open.

| Interruption | Durable state | Recovery |
|---|---|---|
| reserve commit unknown | unknown | repeat with the same request key |
| object written, upload not recorded | `STAGING` | resend; if `finalize_upload` succeeds, the upload had been recorded |
| copied to final, commit missing or unknown | `VERIFYING` | repeat finalize: check the existing final object, commit it; never copy over it |
| snapshot copied, commit missing or unknown | snapshot not `AVAILABLE`, source held | repeat with the same key |
| versions deleted, `DELETED` not committed | `DELETE_PENDING` | delete job repeats; deleting a missing version is success |
| writer silent after lease expiry | operation open, bytes charged | superseded by a new generation; closed only by the rule above |
| client gone for good | reservation expires | cleanup (B-CLEAN) moves it to `DELETE_PENDING` |

### Physical quota

Two accounts, both checked atomically.

- **Logical** (owner and purpose): the declared size once per object, `reserved` until `AVAILABLE`, then `used`; released when the object is `DELETED`. A snapshot is a separate `TEMP_JOB` object and is charged again.
- **Physical** (global): every version that may exist in the store, charged **before** the write that can create it.

| Event | Physical bytes |
|---|---|
| `reserve_upload` | charge `2 * size`: one staging version and the final copy |
| further upload attempt | charge `size` more, or `QUOTA_EXCEEDED` and the attempt does not start |
| `snapshot_to_temp` | charge `size` for the copy |
| superseded, failed, silent or unknown write | stays charged |
| staging and orphan versions after finalize | stay charged until a listing shows them gone |
| `DELETE_PENDING` | stays charged |
| release | only when the operation is closed and that version is confirmed absent (`policy.may_release_bytes`) |

Attempts per reservation are bounded (`policy.check_attempts`), so one object can hold at most `(max_attempts + 1) * size`. No database state change alone releases physical bytes. A periodic listing compares the store with the operation records; versions without a record are removed and reported.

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
| 409 | `ATTACHMENT_TRANSFERRED`, `ATTACHMENT_RELEASED` (surface through the TV4 quote API; pin has no route) | read the Job, or start a new intent |
| 413 | `PAYLOAD_TOO_LARGE` | file over the limit |
| 422 | `VALIDATION_ERROR`, `DIGEST_MISMATCH` | fix; for a digest mismatch resend the file |
| 503 | `STORAGE_UNAVAILABLE` | back off, repeat with the same key and ids |

## 8. Proposed values, open items and ACK

Nothing below is frozen.

| Value | Proposal | Decides |
|---|---|---|
| durable / temp quota per Client, max file | 1 GiB / 512 MiB / 50 MiB (calibration) | TV1 / stakeholders |
| upload reservation, unattached temp TTL | 30 min / 24 h (calibration) | TV1 |
| global physical cap, file count, concurrent transfers | not proposed | TV1, with sizing |
| attempts per reservation, lease, quiescence period | not proposed (3 attempts as a starting point) | TV1 |
| content type allowlist | not proposed | TV1 / TV5 |
| provider download read bound | `DOWNLOAD_CHUNK_BYTES` = 64 KiB per chunk and per store read; `DOWNLOAD_PROVIDER_PEAK_BYTES` = 128 KiB allocated by one advance, chunks the caller keeps not included (`storage/ports.py`; the S3 adapter's existing read size, now public). Closing the iterator closes the store response; nothing past `size_bytes` is yielded; one attempt per request, client connect/read timeouts, no total deadline inside the provider (PR #304 P2) | TV1 / TV5 |

ACK requested, naming the commit:

1. TV5: operations, error codes (including the two new pin codes), snapshot and pin replay, retry rules and HTTP delta are enough for E04A/E04B.
2. TV4 and TV5: intent producer, order and fingerprint (section 5).

Still blocking:

| Blocker | Blocks |
|---|---|
| No G3 authorization (section 9 is a proposal) | schema, adapter or any other implementation; landing this branch |
| No intent persistence (`escrow_intents`, #215, TV4 not yet confirmed) | pin storage and any real pin |
| HTTP delta not in the approved API contract | mounting any route |
| NFR-D03 delta for external object deletion, D15 backup and retention not synchronized | delete acceptance, B-CLEAN |

## 9. G3 proposal: smallest independent storage slice

**Request only. Not authorized.** Class L3, owner TV2.

### Scope

| In | Out |
|---|---|
| One migration: `storage_quotas`, `storage_objects` (reservation columns included), `storage_operations` | pins, `job_artifacts`, any reference to an intent or Job table |
| Grants and guards for `gpm_api_rw` only; no new role; no `DELETE` or `TRUNCATE` | cleanup role and scheduling (B-CLEAN), backup/restore |
| Repository and unit of work: reserve, operation open/close, compare-and-set, quota ledger, delete mark and confirm | router, mounting, `api/app.py`, HTTP delta |
| S3 adapter behind `ArtifactStore`: upload, finalize, snapshot, download, delete, reconcile (callable, not scheduled) | `pin_attachment`; changes to the production Compose topology |
| Tests on disposable PostgreSQL 16 and the pinned `storage/s3-compat` store | activation, release parameters |

`storage_operations` is one table more than the #95 candidates (34, 35); it carries R216-06/07. `pin_attachment` stays unimplemented, so no pin can exist while delete does not yet check for one. The revision that adds the pin table must add that check in the same change.

### Can this migration precede B-FIN-SCHEMA?

**Yes.** The three tables need only a `RESTRICT` foreign key to `users`. They reference no wallet, escrow, intent or Job table. #215 already lists B-STORE before B-FIN-SCHEMA on the serial lane. The pin table is different: it needs `escrow_intents` with its pre-quote row (intent id, owner, request key, deadline, decision), so it is a **second** B-STORE revision **after** B-FIN-SCHEMA.

Order on the single lane: `0016` is the head on `main`; ACL-A `0017` (#224) and then ACL-B `0018` (#225, held) come first. No id is reserved here; the revision takes the accepted head when implemented and keeps one head. If ACL-B stays held, whether this revision lands before it (ACL-B then re-parents, as #215 describes) is TV1's call. Readiness must approve the new head by name, and migration `0002`-style refusal on grant drift applies.

### Native acceptance plan (all `NOT_RUN`)

| ID | Oracle |
|---|---|
| STG-01 | upgrade from the accepted head; downgrade refuses while any row exists |
| STG-02 | real logins: `gpm_api_app` has exactly the listed columns; Manager and others are refused; readiness fails on extra privilege |
| STG-03 | two sessions with a barrier cannot exceed owner or global quota, in both commit orders |
| STG-04 | concurrent upload and finalize on one reservation: one winner; superseded completion changes nothing |
| STG-05 | finalize against delete, both orders; late copy after supersede is seen and `DELETED` waits for it |
| STG-06 | fault injected before and after each commit and each object call; unknown commit reconciled; no second target |
| STG-07 | physical ledger equals the store listing after every case above; nothing released while unconfirmed |
| STG-08 | snapshot replay table, including source deleted and target deleted |
| STG-09 | real store: exact `VersionId` copy, conditional final create, all versions removed, restart persistence, non-Admin credential |
| STG-10 | cross-owner access returns `OBJECT_NOT_FOUND` at repository and adapter level |

### Decisions for TV1

- **D1** G3 for this slice, and the third table `storage_operations`.
- **D2** What proves a silent write has stopped (writer process identity, store request timeout, quiescence period). Without a rule, such objects stay `DELETE_PENDING` and charged until an operator reconciles them. Proposal for TV1: `TV2_B_STORE_WRITER_STOP.md`.
- **D3** Add `boto3` (pinned in B-S3) as a backend dependency.
- **D4** Lane order against a held ACL-B.
- **D5** One intent table (`escrow_intents` with a pre-quote row), with TV4's confirmation; pin revision after B-FIN-SCHEMA.
- **D6** Values in section 8.
