# TV2 B-STORE / E-ATTACH: when may a silent object write be closed? (PROPOSED)

Owner: TV2. Decision needed: TV1. Consumers: TV5 (native kill and reconciliation tests, #337 comments 7872276648 and
7883197456), TV1 (Maintenance). Answers open point D2 of `B-STORE_attachment_port_PROPOSED.md`. **No schema, grant, timeout value or runtime caller is added
by this document.** Until TV1 decides, the behaviour of section 2 stays.

## 1. The problem

Every object write is recorded as an operation before it starts. If the API process dies while the object store owes an
answer, the operation stays `OPEN`. The object store may already hold the complete request and commit it later. None of the
following proves that this can no longer happen:

| Observation | What it proves |
|---|---|
| the lease expired | a newer operation may supersede this one, nothing else |
| the writer process is gone (exit code, `SIGKILL`, container removed) | no **new** request will be sent by it |
| the socket is closed, or the client timed out | nobody waits for the answer |
| a listing shows no version | no version **yet** |
| the storage credential was revoked | new requests are refused; an accepted one was already authorized |

## 2. What the code does today (fail closed)

- A silent operation is never closed. `policy.may_abandon_operation` states the rule and has no runtime caller.
- A newer upload or promotion may supersede it after its lease. The older completion then changes nothing.
- A late version is garbage: it is never published, and a delete removes it.
- An object with an open operation cannot become `DELETED`; it stays `DELETE_PENDING` and its bytes stay charged. The cost of
  the missing rule is quota, never a wrong object or an early release.

Regression: `backend/tests/test_storage_writer_kill_postgres.py` kills a real child process that runs the real repository and
artifact store as `gpm_api_app`, after a modelled object store received the whole request, and lets that store commit it
afterwards. Cases: delete before and after the late version; a superseded upload; a promotion whose late copy lands before or
after the retry. **Limit: the object store is a model in the test process. This is no evidence about SeaweedFS.**

## 3. Proposed predicate

A silent operation may be closed when all three hold. The first is a database fact; the other two are operator facts for one
maintenance window that starts at a recorded instant `T0`.

1. **`lease_expired`**: `lease_expires_at` is before the database clock.
2. **`writer_stopped`**: every process that holds the API storage credential was stopped after `T0`, and none was started again
   before step 3 finished. The operation was created before `T0`. Stopping one process is not enough: `storage_operations` does not
   record which process wrote the row.
3. **`quiesced`**: every object store process that could hold an accepted request was stopped and started again after step 2. A
   request held only in memory cannot survive that; one already made durable is visible to the listing that follows.

Then, still inside the window: list all versions of both keys of the object, remove the ones the row does not name, list again,
close the operation, and only then let the normal delete confirm. If any step fails or its answer is unknown, the operation
stays open.

This form needs no schema, no grant and **no number**. Whether step 3 holds for the chosen store (that a restart drops every accepted
request that is not durable, on every node, including a proxy that buffers) must be shown by a native test of that exact
image before the rule is used. TV2 has not shown it.

## 4. Alternative, if a maintenance window is not acceptable

| Change | Needs |
|---|---|
| `storage_operations.writer_instance_id` (random per process) and a registry of stopped instances, so one process can be judged | new G3 schema and ACL |
| a maximum time the store may still execute an accepted request, enforced by the store and not only by the client | a measured, enforced server limit and a TV1 value |

The client timeouts of `s3_store.py` do not give this limit: they bound how long the client waits.

## 5. Upload bounds (request 7872276648)

| Resource | Bound | Source |
|---|---|---|
| body in memory per upload | 8 MiB plus the chunk in hand | `artifact_store._IN_MEMORY`, `SpooledTemporaryFile` |
| temporary disk per upload | the reserved size, at most `StorageLimits.max_file_bytes` | `_spool` stops at the first byte over the reservation |
| directory | `S3ArtifactStore(..., spool_directory=...)`; the platform default when omitted | this revision, `test_storage_spool.py` |
| aggregate disk | concurrent uploads x `max_file_bytes` | the concurrency bound is the route's (TV5, E-JOB); TV2 has none |
| cleanup | the file is unnamed (POSIX) or delete-on-close (Windows): it goes when the call ends, by error, cancellation or process death | Python `tempfile`; process death was not tested for the file itself |
| S3 client memory | one `PutObject` from the file, not a multipart transfer; **no measured peak** | `s3_store.put` |
| unknown S3 answer | the operation stays open, bytes stay charged | section 2 |

## 6. Decisions asked of TV1

1. Accept section 3 (maintenance window, no value) as the only way to close a silent operation, choose section 4, or keep the
   current behaviour for the MVP.
2. If section 3: who runs the window (Maintenance), and who provides the native proof of step 3 for the pinned store image.

After the decision TV2 adds the closing method and its native tests. Nothing in TV5's composition waits for it: kill tests can assert
section 2 today.
