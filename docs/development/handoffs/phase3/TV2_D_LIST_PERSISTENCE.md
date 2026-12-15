# TV2 proposal: D-LIST persistence and the commercial fence

**Delivery ID:** D-LIST (persistence slice). **Change class:** L3 (schema, grants, transaction order).

**Status: PROPOSED, for a scoped G3. Design decisions closed by TV1 in `DEC-P3-DLIST-COMMERCIAL-FENCE-02` (#277); exact DDL and ACL still need G3, which this does not grant.** No migration, grant, port or adapter change exists for this proposal. It authorizes none, and it is not acceptance of D-LIST or D-QUOTE.

**Asked for by:** `DEC-P3-EINTENT-CONTRACT-02` D2 ([#272 comment 7704569197](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/272#issuecomment-7704569197)): persistence for the authoritative funded unit price, `listing_version` and `price_version`; the locked current commercial, provider and payee checks at quote commit, publication, release and admission; typed refusal and replay behaviour; lock order.

**Built on:**

| Source | What it fixes |
|---|---|
| `TV2_B_FIN_SCHEMA_INTERFACE.md` §2.2.1, version contract (D2, D3 of `DEC-P3-BFIN-INTERFACE-04`) | types, start value, bump rule, `expected_listing_version` |
| `UNITS_AND_AMOUNT.md` (C-ABI) | base units, `uint256`, amount inputs; price, GPU count, duration and versions stay off chain |
| `SIGNING.md` §1.3, §2.3, §4 | sign outside locks, fenced re-check, issued quote never repriced |
| #272 `escrow_intents/ports.py`, #273 `0023_escrow_intent_schema` and `repositories/escrow_intents.py` | the one intent and quote store. Landed on `main` at `112a42ab` (#273); read at `e6068229` before landing |
| TV4 [#272 comment 7704455971](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/272#issuecomment-7704455971) | commercial terms come from one trusted Listing snapshot with the merged D-PRICE calculator |

## 1. Scope

In: three columns on `gpu_listings`, their constraints, version trigger and grants; a commit-time guard on `escrow_intents`; the locked checks, refusals and lock order.

Out: `provider_registrations` (B04B-P, §6), admission, funded `BIND`, Job funding link, HTTP route or DTO, quote signing, manifest loading, any new table, role or login, any second Listing or quote store.

## 2. Migration

One revision on TV2's single lane, provisionally `0024_listing_versions`, parent `0023_escrow_intent_schema`. The parent is re-verified at implementation time against the single accepted head of `main`. At `112a42ab`, `0022` (#271) and `0023` (#273) are both on `main`, so this revision has a landed parent and a single head to be reviewed against. It follows the `0023` pattern: live preflight, offline SQL refused, `lock_timeout = '10s'`, privilege read-back before and after.

### 2.1 Columns and constraints

```sql
ALTER TABLE public.gpu_listings
    ADD COLUMN price_per_gpu_second_base_units numeric,
    ADD COLUMN listing_version bigint NOT NULL DEFAULT 1,
    ADD COLUMN price_version bigint NOT NULL DEFAULT 1,
    ADD CONSTRAINT ck_gpu_listings_price_base_units CHECK (
        price_per_gpu_second_base_units IS NULL
        OR (price_per_gpu_second_base_units > 0
            AND price_per_gpu_second_base_units <= 115792089237316195423570985008687907853269984665640564039457584007913129639935
            AND scale(price_per_gpu_second_base_units) = 0)),
    ADD CONSTRAINT ck_gpu_listings_versions CHECK (listing_version > 0 AND price_version > 0);
```

- `numeric` without precision or scale, so nothing is rounded before the check. A fraction, `1.0`, zero, a negative value, `2^256`, `NaN` and `Infinity` are refused (`NaN` and `Infinity` compare above the upper bound).
- Backfill is the column default: every existing Listing gets version 1 and 1 and a null price. No row is updated, so `updated_at` does not move. `mock_price_per_hour` is not converted or touched.
- The database bound is `uint256` only. The token supply cap comes from the deployment manifest and is checked by the application.

### 2.2 Version trigger

The database owns both versions. No runtime role can write them, so the existing v1 writers bump them without any code change and cannot forget to.

```sql
CREATE FUNCTION public.fn_gpu_listings_versions() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $versions$
DECLARE
    refused text;
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.listing_version IS DISTINCT FROM 1 OR NEW.price_version IS DISTINCT FROM 1 THEN
            refused := 'ck_gpu_listings_version_managed';
        END IF;
    ELSIF NEW.listing_version IS DISTINCT FROM OLD.listing_version
            OR NEW.price_version IS DISTINCT FROM OLD.price_version THEN
        refused := 'ck_gpu_listings_version_managed';
    ELSE
        IF (NEW.gpu_model, NEW.vram_gb, NEW.total_gpu_count, NEW.status, NEW.price_per_gpu_second_base_units)
                IS DISTINCT FROM
                (OLD.gpu_model, OLD.vram_gb, OLD.total_gpu_count, OLD.status, OLD.price_per_gpu_second_base_units) THEN
            IF OLD.listing_version = 9223372036854775807 THEN
                refused := 'ck_gpu_listings_version_overflow';
            ELSE
                NEW.listing_version := OLD.listing_version + 1;
            END IF;
        END IF;
        IF refused IS NULL
                AND NEW.price_per_gpu_second_base_units IS DISTINCT FROM OLD.price_per_gpu_second_base_units THEN
            IF OLD.price_version = 9223372036854775807 THEN
                refused := 'ck_gpu_listings_version_overflow';
            ELSE
                NEW.price_version := OLD.price_version + 1;
            END IF;
        END IF;
    END IF;
    IF refused IS NOT NULL THEN
        RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = refused, SCHEMA = 'public', TABLE = 'gpu_listings',
            MESSAGE = 'Listing version refused.';
    END IF;
    RETURN NEW;
END;
$versions$;

REVOKE ALL ON FUNCTION public.fn_gpu_listings_versions() FROM PUBLIC;

CREATE TRIGGER trg_gpu_listings_versions
    BEFORE INSERT OR UPDATE ON public.gpu_listings
    FOR EACH ROW EXECUTE FUNCTION public.fn_gpu_listings_versions();
```

Bump rule, as accepted:

| Change | `listing_version` | `price_version` |
|---|---|---|
| `gpu_model`, `vram_gb`, `total_gpu_count` or `status` really changes | +1 | unchanged |
| funded price set, changed or cleared | +1 | +1 |
| `allocated_gpu_count`, `mock_price_per_hour`, `updated_at`, or a write of equal values | unchanged | unchanged |

A new trigger is added; `fn_gpu_listings_guard_update` and its fingerprint in `0014` and readiness are not changed. The result matches TV4's `plan_legacy_change` and `plan_versioned_change` in `listings/commercial_versions.py`, which stay the application's precondition check. A native test must compare the two.

### 2.3 Commit-time guard on `escrow_intents`

A backstop so that no writer can store quote terms that differ from the current Listing, the adapter included.

```sql
CREATE FUNCTION public.fn_escrow_intents_guard_listing() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $fence$
BEGIN
    PERFORM 1 FROM public.gpu_listings l
        WHERE l.id = NEW.listing_id
          AND l.status = 'ACTIVE'
          AND l.listing_version = NEW.listing_version
          AND l.price_version = NEW.price_version
          AND l.price_per_gpu_second_base_units = NEW.price_per_gpu_second_base_units
          AND NEW.requested_gpu_count <= l.total_gpu_count
          AND NEW.amount = NEW.price_per_gpu_second_base_units * NEW.requested_gpu_count * NEW.duration_seconds
        FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION USING ERRCODE = '23514', CONSTRAINT = 'trg_escrow_intents_guard_listing',
            SCHEMA = 'public', TABLE = 'escrow_intents', MESSAGE = 'escrow_intent_listing_stale';
    END IF;
    RETURN NEW;
END;
$fence$;

REVOKE ALL ON FUNCTION public.fn_escrow_intents_guard_listing() FROM PUBLIC;

CREATE TRIGGER trg_escrow_intents_guard_listing
    BEFORE UPDATE ON public.escrow_intents
    FOR EACH ROW WHEN (OLD.quote_committed_at IS NULL AND NEW.quote_committed_at IS NOT NULL)
    EXECUTE FUNCTION public.fn_escrow_intents_guard_listing();
```

`quote_committed_at` can only go from null to a value (`fn_escrow_intents_guard_update`), and `INSERT` on the quote columns is not granted, so this covers every runtime commit. Publication, release and admission have no equivalent trigger; they rely on §4.

### 2.4 Grants

| Role | Change on `gpu_listings` |
|---|---|
| `gpm_api_rw` | `UPDATE (price_per_gpu_second_base_units)`. `SELECT` already covers the table, so the three new columns become readable |
| `gpm_manager_rw`, `gpm_indexer_rw`, `gpm_purge_rw`, relay and anchor groups | nothing |

No `INSERT` on the price column (decision P1). No `INSERT` or `UPDATE` on `listing_version` or `price_version` for any role. No new role, no `DELETE`, no change on `escrow_intents` or `storage_attachment_pins` grants. The privilege matrix read-back includes the new column grant.

### 2.5 Readiness and downgrade

- Readiness gains the new head by name, both new triggers and their body fingerprints.
- The funded price write in the Listing adapter fails closed when `trg_gpu_listings_versions` is missing or disabled, as `D7_READY` does today for the identity guard.
- Downgrade refuses, with both tables locked `ACCESS EXCLUSIVE`, while any Listing has a non-null funded price, a `listing_version` or `price_version` other than 1, or any intent has committed quote terms. Versions never decrease (P2-01 of TV1's review): a downgrade and upgrade would restart them at 1, so an old `expected_listing_version` or stored quote could match again. Only a pristine database (no edit, no price, no quote since the upgrade) can downgrade. A rollback that must keep versions is a separate mechanism and is not proposed here.

## 3. Listing writers

- Every commercial write keeps the current shape: `get_for_update` (Listing row `FOR UPDATE`), checks, one `UPDATE`, audit, one `COMMIT`.
- The funded price write compares `expected_listing_version` with the locked row before the `UPDATE`. A stale value rejects every field of the request. No new lock and no second unit of work.
- v1 Create and `PATCH` are unchanged and need no precondition. A real commercial change through them, pause and resume included, now moves `listing_version`.
- DTO, route and error mapping belong to TV4 and are not defined here.

## 4. Locked checks on the quote path

All in the existing `PostgresEscrowIntentStore` unit of work (`READ COMMITTED`, `gpm_api_app`). No RPC and no signing happens while a lock is held.

### 4.1 Listing condition

Read from the locked Listing row named by `intent.listing_id`, compared with the terms (passed at commit, stored afterwards):

0. The Listing's Worker is not under `security_hold`, else `LISTING_UNAVAILABLE`. This applies to commit, publish, release and admission, with the same typed refusal and no quote, signature, Job or allocation.
1. `status = 'ACTIVE'` and the funded price is not null, else `LISTING_UNAVAILABLE`.
2. `listing_version`, `price_version` and the unit price are equal to the terms, else `LISTING_CHANGED`.
3. At commit only: `requested_gpu_count <= total_gpu_count` and `amount = price x count x duration`, else `LISTING_CHANGED`. Later steps are covered by version equality and the immutable row.

This checks no free capacity; a quote reserves nothing.

### 4.2 Per step

| Step | Listing check | On refusal |
|---|---|---|
| `commit_quote`, nothing stored | 4.1 | nothing written, intent stays `PENDING` |
| `commit_quote`, equal terms stored | 4.1 | no quote returned |
| `publish_quote` | 4.1 against stored terms | no signature stored, no quote returned |
| `release_quote` | 4.1 against stored terms | no quote returned; stored terms and signature stay |
| `publish_quote` on an already published intent | 4.1 | no quote returned |
| `read_intent`, `read_intent_by_key` | none | evidence only, never a signature (unchanged); a Worker hold does not block it |
| `create_intent` | existence only (unchanged) | decision P6 |
| admission (B-ADMIT) | Worker hold, 4.1 against stored terms, plus `total_gpu_count` | no Job, no allocation; funds are handled by the existing bind and settle rules |

Admission is specified here as a requirement on B-ADMIT only. A replay of an already decided intent returns its decision and re-checks nothing.

### 4.3 Typed refusals and replay

Two new `QuoteResult` values in the #272 port: `LISTING_UNAVAILABLE`, `LISTING_CHANGED`. Each returns no quote and writes nothing. The order of refusal becomes:

`INTENT_NOT_FOUND`, `QUOTE_CONFLICT` (commit), `NOT_PENDING`, `DEADLINE_PASSED`, `PAYER_BINDING_STALE`, then the Worker hold (typed `LISTING_UNAVAILABLE`, so the hold flag is not exposed), `LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE`, then `PIN_MISMATCH`, `NOT_COMMITTED` or `NOT_PUBLISHED` as today.

- Stored terms are never rewritten. A committed or published quote whose Listing changed stays stored for audit and is unusable; new terms need a new intent.
- A refusal is not sticky in the database, but a version never goes back, so `LISTING_CHANGED` on stored terms is permanent. `LISTING_UNAVAILABLE` after a pause is followed by `LISTING_CHANGED` after resume, because both writes moved the version.
- `LISTING_CHANGED` with nothing stored lets TV4 read the Listing again and commit fresh terms on the same intent (decision P5).
- `CommitOutcomeUnknown` is unchanged: read back first, never resend blindly.
- The guard of §2.3 is never the normal refusal path. If it fires, the store raises `IntentStoreUnavailable` with nothing durable.
- A released quote says nothing about a change after that `COMMIT`. A signature already handed out can still be funded on chain (`SIGNING.md` §4); admission is what stops it from becoming a Job.

## 5. Lock order

Decided in TV1's `DEC-P3-DLIST-COMMERCIAL-FENCE-02` (P7), `READ COMMITTED`:

| Order | Lock | Taken by |
|---|---|---|
| 1 | Worker fence, shared advisory `gpm:worker-key:`, through `worker_fence.lock_worker_shared` | commit, publish, release, admission, and the Manager's provider preparation (shared). The Indexer takes no Worker lock. The `worker_id` is the Listing's immutable locator, read without a row lock |
| 2 | request-key advisory lock (create and readback by key), else the `escrow_intents` row `FOR UPDATE` | every intent call |
| 3 | `gpu_listings` row `FOR UPDATE`; the `worker_id` locator is compared again under it | commit, publish, release, admission |
| 4 | registry stream fence, advisory `chain_index:{chain}:{contract}:{deployment}`: shared for quote, publish, release and admission; exclusive for the Indexer, quarantine and the Manager's registry writes (after B04B-P). No provider-row lock | same |
| 5 | wallet advisory locks `wallet:{user}:{chain}` of the payer and of the provider's account, identical keys taken once, the others in one fixed common order (sorted by key text). The provider's wallet binding (id, version, address) is read after these locks | same |
| 6 | `escrow_id` advisory lock | first commit |
| 7 | Job and later rows | admission |

- The Worker hold is read by `worker_is_held` in a statement after the fence and the Listing lock. The database clock and every current binding are read after the last lock wait.
- **Why no cycle:** Listing writers, TX-SUBMIT, allocation and settlement take the Listing lock and never an intent lock. A wallet rebind takes only wallet and challenge locks. The hold setter and key writers take the Worker lock exclusively and no intent lock. Binding rules for later slices: no transaction that already holds a Worker row, Listing or Job lock may take an intent lock; wallet rebind and registry writers take no intent or Listing lock after a wallet lock, and the Manager takes the Worker fence (shared) before the exclusive stream fence, never the reverse. The Indexer never waits on positions 1 to 3.
- `FOR UPDATE` is the mode every other Listing path uses. Quote calls on one Listing serialize with each other and with allocation for a few statements. No throughput figure is claimed.
- No signing, chain RPC or nested independent unit of work while a lock is held.
- A hold never blocks signature-free readback, an already-decided outcome, or a safe exit of an escrow admitted earlier; those paths are not changed by it. A disclosed signature and an admitted escrow snapshot are never rewritten.

Native competing-lock tests with barriers, both commit orders, are required for: hold set against commit, publish, release and admission; payer rebind and provider rebind against the same calls (the two wallet keys in both orders); registry write against a quote; Listing edit against each call.

Position 4 and the binding read follow `DEC-P3-B04BP-PREPARATION-01` (B04B-P, `TV2_B04B_P_PROVIDER_REGISTRATION.md` �5.1 and �6), which replaced the earlier provider-row lock by the registry stream fence.

This also answers the open lock order in `TV2_B_FIN_SCHEMA_INTERFACE.md` §2.2.1.

## 6. Provider and payee check: blocked on B04B-P

`provider_registrations` does not exist: it is designed in §2.1 of the B-FIN interface, has no approved DDL or grants, and its projection (B04B-P) is a separate delivery with TV2 and TV3, in the single migration lane. Terms carry `provider_ref`, `provider_version` and `payee` as the caller states them, and this revision cannot fence them.

TV1 decided what the check requires (a new usable quote and every funded admission), at the same four points and under the lock of position 4:

- the registry deployment key (chain ID, registry contract, deployment ID) is the pinned GPURegistry one. It is **not** compared with the JobEscrow `DeploymentKey` of the terms: both come from one validated manifest, same chain and generation, with distinct contract addresses;
- the Worker is the locked Listing's Worker; its authorized account comes from authoritative ownership, never from caller input;
- a finalized, active registry row matches `provider_ref`, `provider_version` and the quoted `payee` (the projected wallet);
- the row's `wallet_binding_id` is that account's `ACTIVE` binding on the same chain, checked by binding ID, version and address (no ABA after a rebind), holding the provider's wallet lock together with the payer's;
- a missing, quarantined, stale or unverifiable projection or binding refuses with `PROVIDER_STALE`.

An escrow already admitted keeps its payer and payee snapshot; a changed binding after admission does not strand a safe exit. The on-chain check at `fund` and `bind` stays.

### 6.1 What consumers can rely on (handoff for TV4 and TV5)

Proposed, for TV2 and TV4 to agree and TV5 to consume; no port or adapter exists for it yet. Direction recorded by TV1 in [#189 comment 7735341464](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7735341464) and `DEC-P3-DLIST-DESIGN-CLOSEOUT-03` (R277-01).

- **One narrowly typed provisional preparation snapshot**, or an equivalent seam from the same authoritative store (no second provider store), that TV4's pure mapper reads to prepare terms. It carries only what the mapper needs and nothing a caller could substitute:
  - the locked Listing and Worker identity: `listing_id`, `worker_id`, `listing_version`, `price_version`, the funded unit price, `status` and `total_gpu_count`;
  - the finalized registry identity: the pinned GPURegistry deployment key, `provider_ref`, `provider_version` and the projected payee wallet;
  - the current `ACTIVE` provider binding: binding ID, binding version and address on the same chain.
- No caller-supplied authority: a caller never supplies a Worker, wallet, binding or registry value, and there is no separate read port that returns provider or payee state for the mapper to trust beyond this snapshot.
- The registry deployment key and the JobEscrow `DeploymentKey` are separate, both pinned from one validated manifest (same chain and generation, distinct contracts). The snapshot carries the registry key; the mapper takes the escrow key from the manifest.
- **The snapshot is not issuance authorization.** Every commercial, provider, payer, Worker hold and deadline predicate is revalidated under the decided transaction fences at commit, publish, release and admission (sections 4 and 5). The store re-checks the terms against the locked rows and refuses on any mismatch.
- Unavailable, stale, quarantined or unverifiable provider or binding state refuses with `PROVIDER_STALE`; an unreadable store or projection is a dependency failure (�9, 503), never a Client validation error.
- The minimal typed input (field names and types) is agreed by TV2 and TV4 together before B04B-P; this file does not fix it. No change to the frozen C-ABI or the #279 fingerprint.

### 6.2 State of the inert slice

The inert Listing slice (#289, `0024` and the store changes of section 7) fences the Listing only. Provider and payee are not fenced and there is no provider-registration projection, so the store can return committed and published outcomes (including in its tests) without a provider fence. It does not refuse every funded quote.

**No funded route or runtime may consume this incomplete store.** B04B-P and admission remain mandatory gates for funded activation; the inert slice authorizes neither.

## 7. Work that follows G3 (not authorized by this file)

TV1 asks for the inert Listing slice now that #273 has landed (`112a42ab`) and once exact G3 closes. Pure preparation by TV4 and TV5 may start now; nothing here lets a funded runtime run before the locked fences.

1. Migration, ORM columns, privilege matrix and readiness pins.
2. `ports.py`: two `QuoteResult` values and the updated "not fenced yet" text.
3. `repositories/escrow_intents.py`: Listing lock and condition. #273 tests that commit quotes against an unpriced Listing need real priced fixtures.
4. `repositories/listings.py`: read the new columns and add the gated price write; DTO with TV4.
5. Native PostgreSQL tests with real logins, barriers rather than sleeps (all `NOT_RUN`):

| ID | Oracle |
|---|---|
| DL-01 | upgrade gives one head, versions 1 and null price on existing rows, `updated_at` unchanged; downgrade refuses with a priced Listing, a committed quote, or any Listing edited once since the upgrade (including an unpriced one); a pristine downgrade is allowed |
| DL-02 | `1.0`, a fraction, zero, negative, `2^256`, `NaN` and `Infinity` are refused; `2^256 - 1` is stored exactly |
| DL-03 | each row of the bump table; the API login cannot write either version; overflow refuses the whole write |
| DL-04 | price edit and `commit_quote` in both commit orders: the quote holds the current price or is refused |
| DL-05 | price edit or pause and `publish_quote` or `release_quote` in both orders: no signature leaves after the edit committed |
| DL-06 | a direct quote `UPDATE` with a stale version, price or amount is refused by the guard |
| DL-07 | allocation, mock-price edit and a concurrent quote: versions unchanged, no deadlock |
| DL-08 | Worker hold against commit, publish, release and admission in both orders; readback and a decided outcome stay available |
| DL-09 | payer and provider wallet rebind, and a registry write, against the same calls in both orders (after B04B-P); no rebind ABA |

## 8. Decisions

Closed by TV1 in `DEC-P3-DLIST-COMMERCIAL-FENCE-02` (#277), with TV4's response to P1 to P9. This is design closure for preparation, not a G3 for DDL or ACL.

| ID | Outcome |
|---|---|
| T1 | scoped G3 still to be granted on exact SQL; `0023` has landed (`112a42ab`) |
| T2, T3 | database-owned versions and the commit guard accepted |
| T4 | inert Listing slice may land; B04B-P stays mandatory before funded activation |
| T5 | order of §5 accepted, with the extended P7 form |
| T6 | stale Listing terms withhold release and replay of a published signature; history is retained |
| T7 | admission refuses on any changed commercial version, even after funding; no Job, recovery by the existing no-Job, reclaim and settle rules |
| T8 | downgrade as §2.5 (P2-01) |
| P1 | funded price by the versioned write only; no `INSERT` grant |
| P2 | database bounds `uint256`; the application checks canonical syntax and the manifest cap, and fails closed if the cap is absent |
| P3 | typed names of §4.3; public mapping in §9 |
| P4 | `amount = price x GPU count x duration`, enforced by the guard as a backstop |
| P5 | fresh terms on the same intent only while none are committed |
| P6 | `create_intent` checks existence only |
| P7 | Worker hold fails closed at commit, publish, release and admission; fence first (§5) |
| P8 | pause and resume each bump `listing_version`; stored terms stay but cannot be released |
| P9 | contract of §9 |
| payee | finalized projection and the Worker account's `ACTIVE` binding must both match (§6) |

## 9. Public contract direction (TV1, for TV4 and TV5 to align; no implementation authority)

- Separate Worker-owned `PATCH /api/v1/gpu-listings/{listing_id}/funded-price`. Required canonical decimal-string `expected_listing_version`; required nullable canonical decimal-string `price_per_gpu_second_base_units` (null clears). No client-written versions, owner or capacity fields, no conversion from the mock price. The response returns both versions and the nullable price as strings. v1 Create, `PATCH` and the mock price are unchanged.
- Errors, existing envelope with `request_id`: `409 STALE_LISTING_VERSION`, `409 LISTING_VERSION_EXHAUSTED` (managed overflow, nothing partially written), `422 VALIDATION_ERROR` (malformed, noncanonical, out of range or above the cap), `404 LISTING_NOT_FOUND` for a missing or foreign target.
- Client quote calls: `409 LISTING_UNAVAILABLE`, `LISTING_CHANGED`, `PROVIDER_STALE` (generic text; a held Worker maps to unavailable or not ready without revealing the hold), `409 PAYER_BINDING_STALE` and the existing state, deadline, conflict and pin refusals, `404 INTENT_NOT_FOUND`, `422 VALIDATION_ERROR` for user input only, `503 DEPENDENCY_UNAVAILABLE` for an unavailable trusted store, configuration, projection or fence, or an integrity failure. Malformed trusted state is never a Client validation error.
- The Client need not own the Listing. The port and store results stay typed and independent of HTTP; no SQL, private registry or wallet ID, or incident detail leaves.
