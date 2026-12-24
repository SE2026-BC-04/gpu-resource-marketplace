Agent-assisted TV3 note, not a human review.

# C-FAUCET finish caller: which Manager process, call shape, retry bounds, gas path (APPROVED)

Delivery C-FAUCET (legacy C02B). Answers D6 of the TV3 final audit and the open question of `handoff/TV3.md` section "C-FAUCET finish": which Manager process calls `ClaimFinisher.finish`, and when a `STILL_OPEN` claim is asked again. It also declares the separate gas path as a TV1 decision.

**Status: APPROVED by DEC-P3-CFAUCET-FINISH-CALLER-01 (#338 7870903100): option A, event+sweep, G1, role-check design; all numeric parameters PENDING_PARAMS.** The approval covers the design only, not acceptance of C-FAUCET: the code is on #338 (`faucet/finish_sweep.py`, `faucet/discovery.py`, `faucet/role_check.py`), still Draft and not landed, with no composition. This note changes no source, composition, grant, migration or parameter. Every number is `PENDING_PARAMS`: a formula and a bound are given, a value is not. No latency or load figure has been measured for this path, so none is claimed.

## 1. Evidence behind the proposal

`backend/tests/faucet/test_faucet_anvil_native.py` (commit "C-FAUCET (C02B): test the reserve, relay, mintClaim and finish round trip on a disposable Anvil") drives the real pieces on a disposable Anvil and a disposable PostgreSQL 16 cluster:

- `FaucetService.claim` -> `PostgresFaucetStore.reserve_claim` (API login) -> `MINT_CLAIM` from `mint_claim_action` -> the real `Relay.step` over `PostgresRelayStore` with the real transaction validator -> a real `mintClaim` signed by a random in-memory FAUCET_MINTER key -> the owner writes the Indexer rows from the real chain -> `Relay.step` closes the action `SUCCEEDED` -> `ClaimFinisher.finish` (Manager login) returns `MINTED`.
- Also run: replay and duplicate claim, two-session cooldown race, daily-cap race (cap-many winners, one `CAP_REACHED`, the contract refuses one more), minting refused for every other account and for governance, a send whose answer was lost, an attempt stored but never sent, a finish whose commit was lost, and `STILL_OPEN` before the mint, after the mint and after the outcome is recorded.
- The digest the service computes (`mint_claim_action`) equals `actionDigestOf(claimId)` on the real contract.

Limits of that evidence, all stated in the test and in the report: Anvil has no finality, so its latest block stands for the finalized one; the Indexer rows are written by the database owner, not by an Indexer; the signer, sender and observation are written in the test, not by the Manager composition; there is no Manager loop, no timing and no CI run. Nothing here is composition evidence.

**Defect found (not fixed, STOP rule).** `PostgresFaucetStore.__init__` (`repositories/faucet.py:160`) checks `mint_amount` with `require_int(..., minimum=1)`, whose default maximum is `MAX_BIGINT` (`2**63 - 1`, about 9.22e18). The pinned deployment (`fixtures/a02a/manifest_fixture_anvil.json`) has 18 decimals and a claim amount of 100e18, so a store cannot be built for the pinned deployment. `faucet_claims.amount` is `numeric` up to uint256 and `FaucetLimits` allows uint256, so the bound is the adapter's alone. The Anvil test therefore deploys with the two faucet amounts divided by 100 (same 1:5 claim to daily-cap ratio) and carries the pinned case as a strict expected failure (`test_0`). Owner of the fix: TV2 (`repositories/faucet.py`), a one-line bound that needs its own review. It must land before any pinned-amount activation.

**Superseded (checked on #338 at the NV45 base):** the BIGINT bound above no longer holds. `PostgresFaucetStore.__init__` now bounds `mint_amount` by `MAX_UINT256` (`repositories/faucet.py`, from the C-FAUCET uint256 store change of #341, commit `d2815e5d`, which is in this branch), `test_0_the_store_accepts_the_pinned_claim_amount` is a normal test, and the pinned-amount Anvil run is the 10 PASS recorded at [comment 7925487898](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7925487898). The historical text above is kept as the record of what was found.

## 2. Which process calls `finish`

`finish_claim` is the one write that leaves `RESERVED`, and it runs on a Manager unit of work only (`MANAGER_IDENTITY`; the API login has no `UPDATE` on `faucet_claims`). So the caller is a Manager process. The Worker Simulator cannot be the caller (it has no database), and the API process must not be (wrong login, and a request thread is not a place for an unbounded poll).

| Option | What it is | Cost | Verdict |
|---|---|---|---|
| A (proposed) | A bounded tail step of the existing RELAYER group cycle (`Phase3ManagerGroup.RELAYER`): after the cycle's one `Relay.resume`, run a finish sweep, in the same Manager process | No new group, no new service, no new lane. The relay lane and the Manager login are already admitted there | Default for the MVP |
| B | A new `Phase3ManagerGroup` member (for example a faucet finisher) with its own runner, drain and health | Touches the enum, `resource_admission` lanes and `composition.py`, which are TV1's. Cleaner failure and health isolation | Only if TV1 wants separate health and drain for this work |
| C | The INDEXER or STORAGE_MAINTENANCE group | Wrong ownership: the Indexer has no `faucet_claims` grant and must get none | Rejected |

Option A is safe only if the finish sweep cannot delay or fail the relay cycle (section 6). The relay cycle contract ("exactly one `Relay.resume`") is not changed: the sweep is a separate, later call after it returns.

## 3. Call shape

One claim at a time, no batching of writes:

1. Input: `claim_id` (32 bytes) and `expected_version` (the version of the `RESERVED` claim, read by `read_claim_by_id`; it is 1 until the claim leaves `RESERVED`).
2. `ClaimFinisher(claims).finish(claim_id, expected_version)` where `claims` is a `PostgresFaucetStore` built on the Manager unit of work. Result is one of `FinishResult.MINTED`, `RELEASED`, `STILL_OPEN` or `FinishRefusal.NOT_FOUND`, `STALE_VERSION`.
3. Mapping of the answer by the caller:
   - `MINTED` or `RELEASED`: the claim is done. Drop it from the work set. Do nothing else (no API call, no chain call).
   - `STILL_OPEN`: schedule the next ask by section 5. Never treat it as failure.
   - `STALE_VERSION`: re-read the claim once (`read_claim_by_id`); if it is terminal, done; if it is `RESERVED` under another version, ask once more with that version; otherwise count it as one `STILL_OPEN`.
   - `NOT_FOUND`: log once at warning level with the claim id's first 4 bytes only, drop it. A claim that was listed and is gone is a store inconsistency for the operator, not a retry.
   - `FaucetUnavailable` or `FaucetStoreConflict`: the store did not answer or answered something that cannot be true. Count as one transient failure, apply the same schedule, and raise the alarm path of section 7 after the bounded count. Never ask the chain.
4. The finisher reads no clock and never reads the chain: the closing of the action by the relay is its only input (`SUCCEEDED` -> `MINTED`, `NOT_APPLICABLE` -> `RELEASED`; a quarantined action stays `STILL_OPEN`).

### 3.1 How the caller learns which claims to ask about

`FaucetStore` has no method that lists `RESERVED` claims, and `ClaimState` carries no creation time. Two triggers are proposed; both are needed:

- **Event trigger:** when the relay step in the same process returns `CloseResult.CLOSED` for a `MINT_CLAIM` action, call `finish(action_id, version)` once for that claim. Fast, but lost on a crash between the close and the call.
- **Sweep trigger (the one that guarantees liveness):** a bounded sweep over `RESERVED` claims, oldest first, at most a bounded number per cycle. This needs one read port (for example "next `RESERVED` claim ids after a cursor, limit n") on `FaucetStore`. It needs no DDL and, if the Manager keeps the `SELECT` it already holds on `faucet_claims`, no new grant. It is a TV2 port decision and is **not in the repository today**. Without it, a crash between close and finish leaves a `RESERVED` claim whose action is already terminal, and its reservation counts against the cap and cooldown until someone asks. Expiry alone releases nothing (D4 of `handoff/TV3.md`).

**Superseded (NV45):** the read port now exists as the `ReservedClaimDiscovery` Protocol (`faucet/discovery.py`, `list_reserved(deployment, after, limit)`) with the uint256 store page read and discovery adapter from #341 (`d2815e5d`, TV2, Draft). The sentence "not in the repository today" is outdated; #341 stays a dependency until TV2 and TV1 accept it, and nothing here wires it into the Manager.

## 4. Bounded retry schedule for `STILL_OPEN`

The schedule is a function of the number of consecutive `STILL_OPEN` answers `n` for one claim in this process, not a stored counter (no column exists for it and none is requested).

```
fast phase  (n = 1 .. FAST_ATTEMPTS):   delay(n) = min(FAST_MAX_DELAY, FAST_BASE_DELAY * FACTOR^(n - 1)) + jitter
slow phase  (n > FAST_ATTEMPTS):        delay(n) = SLOW_PERIOD + jitter
stop:       n > FAST_ATTEMPTS + SLOW_ATTEMPTS, or the claim is terminal, or the claim's own expires_at + CLOSE_MARGIN has passed
            -> STUCK: stop asking at this cadence, raise the operator alarm once, keep the claim in the sweep at SWEEP_STUCK_PERIOD
jitter:     a deterministic spread in [0, JITTER_FRACTION * delay(n)], derived from the claim id, so that claims do not wake together
```

Bounded counts and their ordering rules (all values `PENDING_PARAMS`; none is chosen here):

| Parameter | Meaning | Rule |
|---|---|---|
| `FAST_ATTEMPTS` | asks in the fast phase | integer, at least 1 and at most a small cap TV1 sets |
| `FAST_BASE_DELAY`, `FAST_MAX_DELAY`, `FACTOR` | exponential growth bounds | `FAST_BASE_DELAY <= FAST_MAX_DELAY`; `FACTOR > 1` |
| `SLOW_PERIOD`, `SLOW_ATTEMPTS` | steady phase | `SLOW_PERIOD >= FAST_MAX_DELAY`; `SLOW_ATTEMPTS` finite |
| `CLOSE_MARGIN` | time after `expires_at` within which the relay must have closed the action (finality depth, reconcile interval and `finish_due`-like slack) | must be at least the PENDING_PARAMS finality depth and relay cycle time; set from measurement |
| `SWEEP_STUCK_PERIOD` | cadence for a `STUCK` claim | `>= SLOW_PERIOD`; never zero |
| `JITTER_FRACTION` | spread | `0 <= x < 1` |
| `MAX_ASKS_PER_CYCLE` | claims asked in one RELAYER cycle | finite; the sweep ends at this count or at the cycle's time budget, whichever is first |

Why the claim's `expires_at` bounds the useful window: the contract refuses a mint at or after `expiresAt` (`ClaimExpired`) and the relay can close the action `NOT_APPLICABLE` with `CLAIM_EXPIRED` once no attempt can still mine, so a healthy claim is `MINTED` or `RELEASED` shortly after `expires_at + CLOSE_MARGIN`. A claim still `STILL_OPEN` beyond that point is not waiting for time; it is waiting for a person (a quarantined action, a lane held, an indexer behind). That is why `STUCK` raises an alarm and stops fast asking.

Nothing is unbounded: there is no "0 means no limit", no infinite retry and no wait without a ceiling. The only unbounded thing is the slow `SWEEP_STUCK_PERIOD` presence of a `STUCK` claim, which costs one bounded read per period and exists so that a quarantined action that an operator later clears is still finished.

## 5. Idempotence

- `finish_claim` takes the claim lock and the row lock, writes `RESERVED` to `MINTED`/`RELEASED` at most once, and answers a terminal claim from its stored state without a write (the native `test_2` cases of `test_faucet_service_store_native_postgres.py`: a terminal replay leaves the row's `xmin` unchanged). Calling the finisher twice, from two processes, or after a restart is therefore safe.
- After an unknown COMMIT the finisher reads back once and concludes; it never asks for the write a second time (existing `test_finish.py`, `test_faucet_service_store_native_postgres.py`, and the Anvil `test_5c`).
- The chain is never written by this step. A finish cannot cause a second mint; a second mint is refused by the contract per claim id (`ClaimAlreadyMinted`) and by the relay's one open nonce per lane.
- A sweep and an event trigger for the same claim at the same time are two ordinary `finish` calls: one writes, the other reads the terminal state.

## 6. Failure isolation

- The finish sweep runs after `Relay.resume` returns, inside its own `try`, with its own bounded time budget. An exception, a store timeout or a `FaucetUnavailable` in the sweep must not change the relay cycle's result and must not stop the next relay cycle.
- The relay's own statuses (`OPEN_UNKNOWN`, `OUTCOME_UNKNOWN`, `COMMIT_UNKNOWN`, `SEND_UNKNOWN`) stay ordinary results and are never "fixed" by the finish step.
- One claim's failure never stops the sweep for the others: the loop catches per claim, counts, and continues to the cycle bound.
- The finisher takes no domain lock over a network call and holds no connection across a wait; each `finish` is one short unit of work with the store's own lock and statement timeouts (the values are the store's, not set here).
- Errors leave the process only as fixed text: no store or driver detail, no SQL, no key, no signed bytes. Logs name the claim by a short prefix and the result by its enum name.
- If the Manager login's database pool is saturated, the sweep skips the cycle; it does not queue behind the relay.

## 7. What the Manager composition must wire (not edited here)

For TV1, listed so that nothing is implied by the code that does not exist yet:

1. A `PostgresFaucetStore` built on the **Manager** unit of work (`MANAGER_IDENTITY`) with the **manifest-pinned mint amount**, in the composition that already owns the RELAYER lane. It satisfies `ClaimFinishStore` (`finish_claim`, `read_claim_by_id`) with no adapter.
2. The finish sweep as the tail step of the RELAYER cycle (option A) or its own group (option B), with the section 4 parameters as required settings. The composition refuses to start the sweep when any is absent, zero, negative or breaks its ordering rule (no hardcoded production default).
3. The event trigger: the relay-close result must reach the sweep (an in-process queue of claim ids is enough; it is an optimization only, never the source of truth).
4. A claim discovery read (section 3.1), decided by TV2.
5. The same pinned token deployment key that the relay lane and `FaucetService` read, from the single manifest (D2 of the TV3 audit). The store refuses a claim for another deployment.
6. The relay's `verify_reservation` problem is separate and still open: the relay login has no grant on `faucet_claims`, so it cannot run `verify_reservation` itself (`TV2_FAUCET_STORE.md`). This note does not solve it; the finish caller does not depend on it.
7. A readiness check that the Manager login holds exactly the columns `0030` grants it and nothing more on `faucet_claims`.

## 8. Role isolation at runtime

The tests prove the contract refuses everyone but the FAUCET_MINTER holder. The runtime must also prove that the key in use is that holder and no more. Proposed checks, read-only (`eth_call`), run at relay start and then once per bounded interval, failing closed (the lane does not sign while a check fails):

1. `hasRole(FAUCET_MINTER_ROLE, lane.signer)` is true on the pinned deployment.
2. `hasRole(DEFAULT_ADMIN_ROLE, lane.signer)` is false on every contract of the manifest, and the lane signer is not any contract's pending or current default admin. A minter key must not be an administrator.
3. The five relay signer lanes (`FAUCET_MINTER`, `REGISTRAR`, `BINDER`, `SETTLEMENT`, `ANCHOR_PUBLISHER`, the `SignerRole` set of `RelayManifestBinding`) use five distinct holders and five distinct lanes (`RelayManifestBinding` already enforces this at validation; the runtime check re-reads the chain's role holders against the manifest). The earlier wording "six service roles, six holders, six lanes" is superseded: the sixth role, `QUOTE_SIGNER` (API process), and `PAUSER` hold no relay lane and are not part of this lane-specific check, but their separate-key and role gates in `c-abi/ROLES_DEPLOYMENT.md` are unchanged. `RoleExpectation` pins the faucet signer plus exactly the four other lane roles `REGISTRAR`, `BINDER`, `SETTLEMENT` and `ANCHOR_PUBLISHER`, and refuses an empty, incomplete or extended `other_signers` at construction.
4. The faucet signer address differs from every other lane signer and from the governance address. Whether the faucet and the settlement signer may share a machine is D3 of the audit and is a TV1 decision, not assumed here.
5. The API process and the Simulator hold no signer material and no `finish` capability.

A failed check is an alarm and a blocked lane, never an automatic repair, and never a role grant from this code (no role-granting capability exists or is requested).

## 9. The separate gas path (no owner today): TV1 decision

D2 of `handoff/TV3.md` places test gas outside C-FAUCET: the environment provides it through deployment and operations, and the service funds no gas. The audit confirms nobody owns it. The relay lane for FAUCET_MINTER needs gas on every attempt, including a replacement. **Owner: none. Declared as a TV1 decision.** Options:

| Option | Description | Consequence |
|---|---|---|
| G1 | Pre-fund the FAUCET_MINTER lane address at deployment and monitor its balance read-only (readiness and alarm, no automatic top-up) | No new signer, no new custody key, no new service. Needs an owner and a runbook for refill; a depleted lane blocks claims and shows as `STILL_OPEN` then `STUCK` |
| G2 | A Manager job that tops up the lane from a funding account | A seventh key to custody and rotate (D1), a new signing path and a new failure mode. Needs TV1 acceptance and a funding limit |
| G3 | Use a sponsored or fee-delegated path | Outside the frozen C-ABI and the relay's type-2 transaction validation. Not proposed |
| G4 | Anvil only: the environment funds the lane (`anvil_setBalance`) and Sepolia is out of MVP scope | Fine for the disposable test and a demo; says nothing for a public testnet |

TV3 proposes G1 for the MVP. The gas price, gas limit and replacement-fee bump values are `PENDING_PARAMS` (D4 of the audit). The Anvil test uses test-only fee numbers and an environment-funded lane and claims nothing about them.

## 10. Daily cap and claim lifetime

Both stay `PENDING_PARAMS`. This note adds two constraints the composition should check, not values:

- The database limits (`FaucetLimits.amount`, `daily_cap`) and the contract's constructor (`claimAmount`, `dailyCap`) are two copies of the same policy. The store refuses a limit amount different from the pinned mint amount, but nothing compares the daily cap or the cooldown to the contract. The composition should read both from the one manifest and refuse to start when they differ. The contract is the final cap (`DailyCapExceeded`, shown on Anvil); the database cap is the early, cheaper refusal.
- `claim_lifetime_seconds` is bounded by the end of the UTC day by the contract (`ClaimExpiryTooLate`) and by `FaucetConfig` (1 to 86400). Any value below the relay's end-to-end time (send, mine, finality depth, index, close) makes a valid claim expire as `RELEASED`. The lifetime must be set against the measured end-to-end path and the `CLOSE_MARGIN` of section 4. No value is proposed.

## 11. NOT_RUN and not claimed

- Any Manager composition, a running RELAYER cycle with this sweep, supervisor drain and restart, and CI: NOT_RUN.
- A sweep read port and its native test: not written; needs TV2.
- Finality depth, gas and fee numbers, schedule values: PENDING_PARAMS, nothing measured.
- Sepolia or any public chain: NOT_RUN.
- The pinned 100e18 claim amount against the real store: fails today (section 1).

## 12. Decisions requested from TV1

1. Option A or B for the finish caller (section 2).
2. Approve the event trigger plus a sweep, and ask TV2 for the discovery port (section 3.1).
3. Approve the schedule shape and set the section 4 parameter values with a measurement attached.
4. Name an owner for the gas path and choose G1 to G4 (section 9).
5. Accept the runtime role checks of section 8 and who runs them.
6. Set the daily cap and claim lifetime, and where the single manifest value for them comes from.
7. Ask TV2 to fix the `mint_amount` bound in `PostgresFaucetStore.__init__` (section 1) before any pinned-amount activation.
