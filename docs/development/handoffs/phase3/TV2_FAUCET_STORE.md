# TV2 proposal: FaucetStore, the PostgreSQL adapter for C-FAUCET

**Delivery ID:** C-FAUCET (TV2 FaucetStore adapter). **Change class:** L3 (schema, grants, transaction order).

**Status: PROPOSED, for its own scoped G3.** Nothing here is a migration, a grant or an accepted contract. The DDL below is the exact candidate for G3; the adapter and the native tests in this PR run it on a test database only. No revision number is chosen (section 2). This file does not accept C-FAUCET, does not land #269 and does not authorize a mint, a deployment or funded activation.

**Asked for by:** TV1 `DEC-P3-CFAUCET-SERVICE-01` D3 and section 3 ([#269 comment](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/269)): TV2 owns the PostgreSQL atomic reserve and enqueue, native role and ACL, cap and cooldown concurrency and reconciliation; any new faucet DDL or ACL needs its own scoped G3. The remediation closeout asks for the authoritative handoff on TV2's lane to follow the agreed port (P3-01); section 11 lists the lines of `TV2_B_FIN_SCHEMA_INTERFACE.md` section 5.3 to change at G3.

**Built on**

| Source | What it fixes |
|---|---|
| #269 at `09cd650d` (Draft): `chain_accounts/ports.py` `FaucetStore`, `ClaimRequest`, `ReserveResult`, `claim_request_fingerprint`; `faucet/service.py` | the port, the typed results, the unknown-COMMIT behaviour of the service |
| `main` at `112a42ab`: `faucet/eligibility.py`, `chain_accounts/ports.py` (`FaucetStore` without the #269 docstring changes) | the pure eligibility rule `decide(facts, limits, now)` |
| `TV2_B_FIN_SCHEMA_INTERFACE.md` section 2.1 (`faucet_claims`), 2.3, 3, 4, 5.3, 7 (FIN-06, FIN-07) | table shape, grant matrix, atomic enqueue, oracles |
| `0021_wallet_binding_schema`, `repositories/wallet.py` | `wallet_bindings`, the wallet advisory lock `wallet:{user}:{chain}`, adapter style |
| `0022_chain_relay_schema`, `repositories/chain_relay.py` `enqueue_action` | `chain_actions`, RLS (API reads and inserts `MINT_CLAIM`), the enqueue lock, the read set |
| `TV2_D_LIST_PERSISTENCE.md` section 5 (`origin/docs/p3-d-list-persistence`) | the platform lock order this proposal must stay consistent with |
| C-ABI `CONTRACTS.md` section 10.1, `SIGNING.md` section 8 | `claimId` is the action and business id; `mintClaim(claimId, recipient, claimEpoch, expiresAt)` |

## 1. Scope

In: the table `faucet_claims`, its guard, indexes and grants; the adapter `repositories/faucet.py` (`reserve_claim`, `read_claim`, `read_claim_by_id`); lock order; unknown-COMMIT readback; native tests.

Out: `finish_claim` (section 12), reconciliation of RESERVED claims, minting and relaying (A-RELAY), the HTTP route and its status mapping, claim lifetime, daily cap, cooldown and release parameter values (`PENDING_PARAMS`), gas provisioning (D2, outside C-FAUCET), any new role, login, service or second table.

## 2. Migration lane

One revision. It is not numbered here. The lane order, set by the other open slices, is D-LIST `0024` (`0024_listing_versions`), then B04B-P, B-ADMIT, B-SETTLE, B-DIS, then this one; the number and the parent are assigned at G3, from the single accepted head of `main` at that time. Provisional id: `faucet_claims_provisional`. This PR adds no file under `backend/migrations/versions/`: a revision now would be a second head and every earlier revision pins its approved heads, so the number cannot be guessed. The native tests apply the DDL of section 3 to a database upgraded to `0023_escrow_intent_schema` instead.

The revision follows the `0023` pattern: live preflight, offline SQL refused, `SET LOCAL lock_timeout`, privilege read-back before and after, exactly one row in `alembic_version` equal to the parent, one approved head.

## 3. DDL (exact candidate)

The native tests execute the SQL blocks between the two markers below, in order, as the database owner. Nothing else creates the table in the tests, so the text here is what is tested.

<!-- faucet-ddl:begin -->

```sql
CREATE TABLE public.faucet_claims (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    request_key uuid NOT NULL,
    request_fingerprint bytea NOT NULL,
    wallet_binding_id uuid NOT NULL,
    chain_id bigint NOT NULL,
    token_contract bytea NOT NULL,
    deployment_id bytea NOT NULL,
    claim_id bytea NOT NULL,
    recipient bytea NOT NULL,
    amount numeric NOT NULL,
    claim_epoch bigint NOT NULL,
    expires_at bigint NOT NULL,
    state varchar(8) NOT NULL DEFAULT 'RESERVED',
    created_at timestamptz(6) NOT NULL DEFAULT clock_timestamp(),
    version bigint NOT NULL DEFAULT 1,
    CONSTRAINT pk_faucet_claims PRIMARY KEY (id),
    CONSTRAINT fk_faucet_claims_user FOREIGN KEY (user_id) REFERENCES public.users (id) ON DELETE RESTRICT,
    CONSTRAINT fk_faucet_claims_binding FOREIGN KEY (wallet_binding_id)
        REFERENCES public.wallet_bindings (id) ON DELETE RESTRICT,
    CONSTRAINT fk_faucet_claims_action FOREIGN KEY (chain_id, token_contract, deployment_id, claim_id)
        REFERENCES public.chain_actions (chain_id, target_contract, deployment_id, action_id) ON DELETE RESTRICT,
    CONSTRAINT uq_faucet_claims_request_key UNIQUE (user_id, request_key),
    CONSTRAINT uq_faucet_claims_claim_id UNIQUE (claim_id),
    CONSTRAINT ck_faucet_claims_values CHECK (
        chain_id >= 0
        AND octet_length(token_contract) = 20 AND token_contract <> decode(repeat('00', 20), 'hex')
        AND octet_length(deployment_id) = 32 AND deployment_id <> decode(repeat('00', 32), 'hex')
        AND octet_length(claim_id) = 32 AND claim_id <> decode(repeat('00', 32), 'hex')
        AND octet_length(request_fingerprint) = 32
        AND octet_length(recipient) = 20 AND recipient <> decode(repeat('00', 20), 'hex')
        AND amount = trunc(amount) AND amount > 0
        AND amount <= 115792089237316195423570985008687907853269984665640564039457584007913129639935
        AND claim_epoch >= 0 AND version >= 1),
    CONSTRAINT ck_faucet_claims_expiry CHECK (
        claim_epoch::numeric * 86400 < expires_at AND expires_at::numeric <= (claim_epoch::numeric + 1) * 86400),
    CONSTRAINT ck_faucet_claims_state CHECK (state IN ('RESERVED', 'MINTED', 'RELEASED'))
)
```

```sql
CREATE INDEX ix_faucet_claims_account ON public.faucet_claims
    (chain_id, token_contract, deployment_id, user_id, created_at) WHERE state <> 'RELEASED'
```

```sql
CREATE INDEX ix_faucet_claims_wallet ON public.faucet_claims
    (chain_id, token_contract, deployment_id, recipient, created_at) WHERE state <> 'RELEASED'
```

```sql
CREATE INDEX ix_faucet_claims_epoch ON public.faucet_claims
    (chain_id, token_contract, deployment_id, claim_epoch) WHERE state <> 'RELEASED'
```

```sql
CREATE FUNCTION public.fn_faucet_claims_guard() RETURNS trigger
LANGUAGE plpgsql
SECURITY INVOKER
SET search_path = pg_catalog
AS $faucet$
DECLARE
    refused boolean := false;
    settled varchar;
BEGIN
    IF TG_OP = 'INSERT' THEN
        refused := NEW.state <> 'RESERVED' OR NEW.version <> 1
            OR NOT EXISTS (
                SELECT 1 FROM public.chain_actions a
                WHERE a.chain_id = NEW.chain_id AND a.target_contract = NEW.token_contract
                    AND a.deployment_id = NEW.deployment_id AND a.action_id = NEW.claim_id
                    AND a.kind = 'MINT_CLAIM' AND a.obligation_id = NEW.id AND a.state = 'PENDING')
            OR NOT EXISTS (
                SELECT 1 FROM public.wallet_bindings b
                WHERE b.id = NEW.wallet_binding_id AND b.user_id = NEW.user_id AND b.chain_id = NEW.chain_id
                    AND b.address = NEW.recipient AND b.state = 'ACTIVE')
            OR NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = NEW.user_id AND u.status = 'ACTIVE');
    ELSE
        refused := OLD.state <> 'RESERVED' OR NEW.state NOT IN ('MINTED', 'RELEASED') OR NEW.version <> OLD.version + 1
            OR (NEW.id, NEW.user_id, NEW.request_key, NEW.request_fingerprint, NEW.wallet_binding_id, NEW.chain_id,
                NEW.token_contract, NEW.deployment_id, NEW.claim_id, NEW.recipient, NEW.amount, NEW.claim_epoch,
                NEW.expires_at, NEW.created_at)
                IS DISTINCT FROM
                (OLD.id, OLD.user_id, OLD.request_key, OLD.request_fingerprint, OLD.wallet_binding_id, OLD.chain_id,
                OLD.token_contract, OLD.deployment_id, OLD.claim_id, OLD.recipient, OLD.amount, OLD.claim_epoch,
                OLD.expires_at, OLD.created_at);
        IF NOT refused THEN
            SELECT a.state INTO settled FROM public.chain_actions a
            WHERE a.chain_id = OLD.chain_id AND a.target_contract = OLD.token_contract
                AND a.deployment_id = OLD.deployment_id AND a.action_id = OLD.claim_id
                AND a.kind = 'MINT_CLAIM' AND a.obligation_id = OLD.id;
            refused := settled IS DISTINCT FROM (CASE NEW.state WHEN 'MINTED' THEN 'SUCCEEDED' ELSE 'NOT_APPLICABLE' END);
        END IF;
    END IF;
    IF refused THEN
        RAISE EXCEPTION 'faucet_claim_refused' USING ERRCODE = 'integrity_constraint_violation', CONSTRAINT = TG_NAME;
    END IF;
    RETURN NEW;
END;
$faucet$
```

```sql
REVOKE ALL ON FUNCTION public.fn_faucet_claims_guard() FROM PUBLIC
```

```sql
CREATE TRIGGER trg_faucet_claims_guard BEFORE INSERT OR UPDATE ON public.faucet_claims
    FOR EACH ROW EXECUTE FUNCTION public.fn_faucet_claims_guard()
```

```sql
GRANT SELECT (id, user_id, request_key, request_fingerprint, wallet_binding_id, chain_id, token_contract,
    deployment_id, claim_id, recipient, amount, claim_epoch, expires_at, state, created_at, version)
    ON public.faucet_claims TO gpm_api_rw, gpm_manager_rw
```

```sql
GRANT INSERT (id, user_id, request_key, request_fingerprint, wallet_binding_id, chain_id, token_contract,
    deployment_id, claim_id, recipient, amount, claim_epoch, expires_at)
    ON public.faucet_claims TO gpm_api_rw
```

```sql
GRANT UPDATE (state, version) ON public.faucet_claims TO gpm_manager_rw
```

<!-- faucet-ddl:end -->

Notes on the DDL, each a difference from or a reading of `TV2_B_FIN_SCHEMA_INTERFACE.md` section 2.1 that TV1 should confirm at G3:

- **No `action_ref` column.** The action is bound by the composite foreign key `(chain_id, token_contract, deployment_id, claim_id)` to `chain_actions (chain_id, target_contract, deployment_id, action_id)` (`uq_chain_actions_action`). `enqueue_action` draws the action's own `id` internally and does not return it, so a copied `action_ref` would need a second read. TV1's D3 and closeout already fix the identity: `claim_id` is the action and business id and `faucet_claims.id` is the `obligation_id`. Open question Q7.
- **`uq_faucet_claims_claim_id` is global**, not per deployment, because the port's `read_claim_by_id(claim_id)` and `finish_claim(claim_id, ...)` carry no deployment. Open question Q7.
- The insert guard is the database's backstop for the binding and the action, not the primary check (section 6): the claim needs a `PENDING` `MINT_CLAIM` action with this `obligation_id` and this `claim_id`, an `ACTIVE` binding of this account, chain and address, and an `ACTIVE` account. It reads only what the API login can read (the `chain_actions` read set of `0022`, `wallet_bindings`, `users`).
- The update guard allows exactly `RESERVED` to `MINTED` while the action is `SUCCEEDED` and `RESERVED` to `RELEASED` while it is `NOT_APPLICABLE`, with `version` raised by one (FIN-07). A `CONFLICT` or `PENDING` action keeps the reservation. Expiry alone never releases anything.
- Partial indexes exclude `RELEASED`, because only `RESERVED` and `MINTED` rows count against cooldown and cap.

## 4. Grant matrix

No new role and no new login. `gpm_api_rw` and `gpm_manager_rw` exist (`0002`, `0007`).

| Role | `faucet_claims` |
|---|---|
| `gpm_api_rw` (login `gpm_api_app`) | `SELECT` all columns; `INSERT` the 13 identity columns (`id`, `user_id`, `request_key`, `request_fingerprint`, `wallet_binding_id`, `chain_id`, `token_contract`, `deployment_id`, `claim_id`, `recipient`, `amount`, `claim_epoch`, `expires_at`); no `UPDATE`, no `DELETE` |
| `gpm_manager_rw` (login `gpm_manager_app`) | `SELECT` all columns; `UPDATE (state, version)`; no `INSERT`, no `DELETE` |
| `gpm_relay_rw`, `gpm_anchor_rw`, `gpm_purge_rw`, `gpm_indexer_rw` | nothing |
| `PUBLIC` | nothing |

`state`, `created_at` and `version` are set by defaults, so no role can choose them on insert. No role holds `DELETE` or `TRUNCATE`.

Deviation from the matrix of `TV2_B_FIN_SCHEMA_INTERFACE.md` section 3, which lists `S` for the Indexer: it is withheld here because no Indexer consumer of `faucet_claims` exists (Q6). A subset of the accepted matrix needs no new decision to add later.

Grants this slice relies on and does not change: `0022` gives the API `SELECT` on the `chain_actions` read set and `INSERT` of the identity columns with RLS limited to `MINT_CLAIM`, and the Manager `SELECT` of `MINT_CLAIM` rows. `0021` gives both `SELECT` on `wallet_bindings`.

## 5. Readiness pins and downgrade rule

**Readiness (at G3, in the revision and in `common/rollout_readiness.py`):** the new head by name in the approved descendants; `faucet_claims` with its constraints and the three indexes by name; `trg_faucet_claims_guard` present, enabled, `BEFORE INSERT OR UPDATE ... FOR EACH ROW`; `fn_faucet_claims_guard` with its body fingerprint, `SECURITY INVOKER`, `search_path = pg_catalog`; the privilege matrix of section 4 read back from `has_column_privilege` for every runtime login and inherited membership. Failing closed when the guard is missing or disabled is the composition root's job, as `D7_READY` is for the listing guard; no code for it is in this PR.

**Downgrade:** with `faucet_claims` locked `ACCESS EXCLUSIVE`, refuse while the table holds any row: claims are evidence, there is no override, and a later upgrade would otherwise let a deleted claim's `request_key` or `claim_id` be used again. When empty: drop the table, then the function. Order is the reverse of the lane, so it runs before the parent's downgrade.

## 6. Transaction and lock order

All calls run on the existing unit of work, `READ COMMITTED`, as `gpm_api_app` (`API_IDENTITY`) for `reserve_claim`, `read_claim` and `read_claim_by_id`. Locks are `pg_advisory_xact_lock(hashtextextended(name, 0))` as in `wallet.py` and `chain_relay.py`. No RPC, signing or sleep runs while a lock is held.

### 6.1 `reserve_claim(request, limits, action)`

| Step | What | Lock taken |
|---|---|---|
| 0 | argument checks outside the transaction: `check_claim_action`, calldata layout equals the request, `obligation_id` is a UUID | none |
| 1 | request-key lock `faucet-key:{user_id}:{request_key}` | F1 |
| 2 | read the claim of `(user_id, request_key)`, **whichever deployment**. Found: different fingerprint is `KEY_REUSED`; same fingerprint and another claim id is `ALREADY_RESERVED` with the stored claim id; same fingerprint and **this** claim id is `RESERVED` only if every stored field equals what was sent, otherwise the call fails closed (`FaucetStoreConflict` semantics). Nothing is written and no other lock is taken | none |
| 3 | not found: wallet lock `wallet:{user_id}:{chain_id}`, the key `wallet.py` takes in `consume_and_bind` and `read_binding` | F2 |
| 4 | read `users.status` and the `ACTIVE` binding of `(user_id, chain_id)`. Account not `ACTIVE`, no binding, or binding id or address different from the request: `BINDING_STALE`, nothing written | none |
| 5 | token-deployment lock `faucet:{chain_id}:{contract}:{deployment_id}` | F3 |
| 6 | `now = clock_timestamp()` after the last wait; gather `ClaimFacts` (account last claim, wallet last claim, total of the request's `claim_epoch`, all for this token deployment, `RESERVED` and `MINTED` rows only); call the injected `EligibilityRule`; `COOLDOWN` or `CAP_REACHED` is returned and nothing is written | none |
| 7 | `enqueue_action(tx, action)` (takes `chain_enqueue:` lock, inserts the `MINT_CLAIM`); anything other than `CREATED` fails closed | F4 |
| 8 | insert the `faucet_claims` row (`id = action.obligation_id`, `claim_id = action.action_id`, `amount = limits.amount`) | row |
| 9 | `COMMIT` | |

A refusal returns through `Abandon`: the transaction rolls back, so no row and no action exist.

### 6.2 Reads

- `read_claim(deployment, user_id, request_key)` takes F1, then reads the claim of the key whichever deployment reserved it. The in-doubt transaction holds F1 until it ends, so this read waits for it and **`None` means the commit did not happen** (TV3's ask 1). A lock timeout is an unavailable store, never `None`.
- `read_claim_by_id(claim_id)` is a plain read.

### 6.3 Consistency with the D-LIST order (`TV2_D_LIST_PERSISTENCE.md` section 5)

| D-LIST position | Faucet use |
|---|---|
| 1 Worker fence, 3 Listing, 4 provider registration, 6 `escrow_id`, 7 Job | never taken |
| 2 request-key advisory lock (intent) | F1 is the same kind of lock in a disjoint key space (`faucet-key:`); an intent call and a faucet call never share a name |
| 5 wallet advisory locks `wallet:{user}:{chain}` | F2, exactly one lock, the same key as `WalletStore` |
| after 5 | F3 `faucet:...` then F4 `chain_enqueue:...` then the claim row |

- **No cycle.** F1, F3 and F4 are taken only by a faucet reservation, in the order F1, F2, F3, F4. Wallet rebind takes only the nonce lock, the wallet lock and the challenge row; it never takes F1, F3 or F4. Quote, publish, release and admission take wallet locks (position 5) and never take F1, F3 or F4. A relayer takes lane, action and hash locks and no domain lock. The Manager's claim update touches only the claim row.
- **Binding rule for later slices, proposed:** no transaction takes a wallet lock after F3. A B-ADMIT or B-SETTLE transaction that enqueues a `BIND` or `SETTLE` takes `chain_enqueue:` locks for other action ids, so it does not meet F4 of a claim.
- A replay (step 2) returns before F2, so a replay never waits for a wallet rebind or for the daily-cap lock.
- `finish_claim` is out of this PR, but it is designed not to lock: it updates one claim row compare-and-set on `version` and takes none of F1 to F4, so it cannot close a cycle with a reservation (the reservation inserts the row after its locks).
- Throughput: F3 serializes all reservations of one token deployment for a few statements. No figure is claimed.

## 7. Exactly once, unknown COMMIT, replay

- **One claim per `(user_id, request_key)`**, across deployments: `uq_faucet_claims_request_key` is the guard and F1 serializes the check, so the loser of a same-key race sees the winner's committed row at step 2 (`ALREADY_RESERVED` or `KEY_REUSED`), never a unique violation in normal flow.
- **One claim row and one `MINT_CLAIM` per reservation**, in one transaction: the row's foreign key needs the action, the guard needs it `PENDING` with this `obligation_id`. A failed step 7 or 8 rolls back both. `uq_faucet_claims_claim_id` and `uq_chain_actions_action` make a repeated `claim_id` fail, not duplicate.
- **Unknown COMMIT.** The adapter raises `CommitOutcomeUnknown` and never retries. The service calls `read_claim`, which waits on F1 (section 6.2). Found with this call's claim id: the claim exists; the service compares fingerprint, binding, recipient, epoch and expiry (P2-01). Found with another claim id: a replay. `None`: rolled back, retrying with the same request key is safe.
- **Fingerprint conflict across deployments.** The fingerprint covers the whole token `DeploymentKey` (D1), so the same account and key under another deployment is `KEY_REUSED` and no second claim exists, even if the configured token changes.
- **Replay never re-evaluates.** A stored claim is answered before the account, binding, cooldown and cap checks; its recipient, epoch and expiry are history and are not compared with the current wallet or clock (D3).
- **Unique violation fallback.** If one of the three unique constraints still fires, it is reported as an unavailable store with nothing durable; the service then reads back by key.

## 8. Cooldown, cap and replay in the database

| Rule | Where it is enforced |
|---|---|
| one claim per account and request key | `uq_faucet_claims_request_key` plus F1 |
| claim id never reused | `uq_faucet_claims_claim_id`, `uq_chain_actions_action`, foreign key |
| claim bound to its action and obligation | foreign key plus guard |
| claim bound to an `ACTIVE` account and binding at insert | guard (backstop) plus F2 and step 4 |
| `RESERVED` to `MINTED` or `RELEASED` only with the matching closed action | update guard (FIN-07) |
| account cooldown, wallet cooldown, daily cap | F3 plus the facts read under it, evaluated by the injected pure rule with database time |

Cooldown and cap are **not** database constraints: the limits are the caller's configuration (`PENDING_PARAMS`, and `FaucetLimits` is passed per call), no counter table is allowed, and a constraint cannot see other rows without a lock. The lock F3 plus the facts is the protection, and the oracles FS-07 and FS-08 prove it on PostgreSQL with concurrent sessions. The stored `amount` is the amount reserved at that time, so changing the configured limits later does not rewrite what counts.

The wallet cooldown is by `recipient` within one token deployment, across accounts and across rebinds; the account cooldown is by `user_id` within it (Q4).

## 9. Interaction with the relay action outbox

- The adapter inserts the `MINT_CLAIM` through `repositories.chain_relay.enqueue_action(tx, action)` in the same unit of work as the claim, as `0022` and section 4 of the B-FIN interface require. No second enqueue path and no separate action id exists.
- The API login can insert and read only `MINT_CLAIM` rows (RLS), and cannot read `calldata`. The adapter therefore never reads the action back; it relies on the `enqueue_action` result and, for evidence, on `chain_actions` read set fields only.
- A-RELAY owns send, nonce, signed bytes, rebroadcast and the close proof. It never touches `faucet_claims`.
- Later, the Manager moves a claim to `MINTED` or `RELEASED` in its own transaction, which only reads the closed action state (update guard). `CONFLICT` or an unresolved action keeps the claim `RESERVED` and counted.
- A `MINT_CLAIM` action inserted without a claim row is possible for any code holding the API login, since `0022` grants the insert on `chain_actions` directly. The adapter is the only intended writer; a deferred constraint on `chain_actions` would close it but changes a `0022` object (Q9).

## 10. Native test plan

PostgreSQL 16, real logins `gpm_api_app` and `gpm_manager_app`, barriers rather than sleeps (the existing `_race` pattern holds a table lock so every call starts together). File: `backend/tests/test_faucet_store_postgres.py`. Status: **written, NOT_RUN**; CI is the test run, and nothing is claimed until it passes on the exact head. All start from `0023_escrow_intent_schema` plus the DDL of section 3.

| ID | Oracle | State |
|---|---|---|
| FS-01 | the grant matrix of section 4 is exact for every login and inherited membership; `PUBLIC`, relay, anchor, purge and indexer have nothing; no `DELETE` | written |
| FS-02 | the table refuses a fraction, `NaN`, zero, `2^256`, wrong lengths, an all-zero id, an expiry outside its epoch | written |
| FS-03 | a reservation creates one claim row and one `MINT_CLAIM` action, `claim_id` equals the action id, `id` equals `obligation_id`, state `RESERVED`, version 1 | written |
| FS-04 | replay: same key and fingerprint returns the original claim id and writes nothing; other fingerprint is `KEY_REUSED`; the replay holds after a rebind, after the account is disabled and after expiry, and is decided before cooldown and cap | written |
| FS-05 | two concurrent reservations with one key: one `RESERVED`, one `ALREADY_RESERVED`, one row, one action | written |
| FS-06 | binding fence: stale binding id, another recipient, revoked binding, disabled account give `BINDING_STALE` and write nothing; a rebind holding the wallet lock makes the reservation wait and then refuse | written |
| FS-07 | account cooldown and wallet cooldown (a second account on the same recipient), exactly at the boundary; `RELEASED` rows do not count | written |
| FS-08 | concurrent reservations of different accounts at the daily cap: never above the cap, `RESERVED` rows count | written |
| FS-09 | unknown COMMIT, both ways: after a real commit `read_claim` returns the claim; after a rollback it returns `None` and the same ids reserve once | written |
| FS-10 | `read_claim` waits for an in-doubt key lock and answers only after it ends | written |
| FS-11 | the update guard: `MINTED` only with a `SUCCEEDED` action, `RELEASED` only with `NOT_APPLICABLE`, never with `PENDING` or `CONFLICT`, terminal states frozen, identity columns immutable, version by one; the API cannot update | written |
| FS-12 | arguments refused before any write: a calldata that disagrees with the request, a foreign kind, `business_id` different from `action_id` | written |
| FS-13 | the same key under another deployment is `KEY_REUSED` and creates no second claim | written |
| FS-14 | a failing step 8 (a claim id already used) leaves neither a claim nor an action | written |
| FS-15 | migration lane: upgrade from the accepted parent gives one head; preflight refuses a second head; downgrade refuses with a row and then removes the table and function; readiness pins the guard and its fingerprint; offline SQL refused | NOT_RUN, needs the numbered revision at G3 |
| FS-16 | `finish_claim` against `Succeeded`, `NotApplicable`, `Conflict` and stale version | NOT_RUN, blocked (Q5) |

FS-11 sets the action states with `ALTER TABLE chain_actions DISABLE TRIGGER USER` as the table owner, a fixture bypass of A-RELAY's close proof, which `FIN-14` and `FIN-20` already cover.

## 11. Contract text to align at G3 (P3-01)

`TV2_B_FIN_SCHEMA_INTERFACE.md` section 5.3 last bullet, "`read_claim` takes the token deployment key, whose lock the in-doubt reservation holds", becomes: `read_claim` serializes on `(user_id, request_key)` across deployments. Section 2.1 `faucet_claims`: replace `action_ref` by the composite action key, state that `id` is the `obligation_id`, `claim_id` is globally unique, and the lock order of section 6. Section 4 lock order: add F1, F2, F3 as in section 6.3. This PR does not edit that file, to avoid a duplicate edit on TV2's lane; the edit lands with the G3 revision.

## 12. Implemented and blocked

| Item | State |
|---|---|
| DDL, grants, guard, downgrade rule, readiness pins (this file) | proposed, needs G3 |
| `repositories/faucet.py`: `reserve_claim`, `read_claim`, `read_claim_by_id` as `gpm_api_app` | written, NOT_RUN (CI) |
| native tests FS-01 to FS-14 | written, NOT_RUN (CI) |
| migration file, FS-15, readiness code | blocked on the lane and G3 |
| `finish_claim` | blocked: `FinishResult` has no stale-version result and the port does not say what a repeated or terminal claim returns; it needs the Manager login, so a second adapter (Q5). The method exists on the class and raises `NotImplementedError`, so no caller can mistake it for working |
| wiring into `FaucetService`, HTTP route | blocked on #269 landing and runtime composition (TV3, TV1) |

The adapter imports only what is on `main` (`chain_accounts.ports`, `chain_relay`, `faucet.eligibility`, `common.chain_values`). It imports nothing from #269's `faucet/service.py`. Until #269 lands, `FaucetService` is not exercised against it; the tests use the port types directly.

## 13. Open questions for TV1 and TV3

| ID | Question | Proposed |
|---|---|---|
| Q1 | `ReserveResult` has no value for a non-`ACTIVE` account on a new claim | `BINDING_STALE`, implemented, so the answer reveals nothing about the account |
| Q2 | Account fence. The API login has no `UPDATE` on `users`, so `SELECT ... FOR SHARE` is refused; the read of `users.status` under F2 is a statement-time read. No disable writer exists in code | the disable path takes `wallet:{user}:{chain}` for the chains it affects, or the statement-time read is accepted as linearizable before the disable |
| Q3 | cooldown, daily cap, claim lifetime, release parameters | `PENDING_PARAMS`; the adapter stores none and has no default; test values are calibrations only. Cooldown is measured from the database `created_at` of the earlier claim |
| Q4 | wallet cooldown scope | by `recipient` within the token deployment, across accounts and rebinds; account cooldown by `user_id` within it |
| Q5 | `finish_claim`: stale `expected_version`, repeated call on a terminal claim, which identity, where the closed action state is read | Manager login, one transaction, compare-and-set; terminal claim returns its state; TV3 and TV1 to confirm before code |
| Q6 | Indexer `SELECT` listed in the B-FIN matrix | withheld until a consumer exists |
| Q7 | no `action_ref` column and a global `claim_id` unique key (section 3) | as in the DDL |
| Q8 | a database-level cap backstop | not proposed: it needs limits in the database or a counter table (no 19th table) |
| Q9 | a `MINT_CLAIM` without a claim row | adapter-only today; optionally a deferred constraint trigger on `chain_actions` in the same revision, which edits a `0022` object |
| Q10 | retention and purge of `faucet_claims` against the `chain_actions` tombstone | none proposed; foreign key `RESTRICT`; `PENDING_PARAMS` |

## 14. Decisions requested

1. G3 for the DDL of section 3 and the matrix of section 4, or the changes TV1 wants (Q7, Q9 first).
2. Answers to Q1 to Q5 and Q10 (TV3 for Q4 and Q5).
3. Confirm the lock order of section 6.3 as the binding rule for the faucet and later slices.
4. Number and parent of the revision at G3, in the order D-LIST, B04B-P, B-ADMIT, B-SETTLE, B-DIS, then this one.
