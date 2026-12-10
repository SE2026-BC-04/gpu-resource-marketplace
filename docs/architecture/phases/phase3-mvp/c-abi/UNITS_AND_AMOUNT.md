# Units, amount and quote fields

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). Consumers: TV4 (D-PRICE, D-QUOTE), TV5, TV2, TV1.
Decisions marked DEC-P3-CABI-01 are [TV1's](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558).

**Early D-PRICE preparation (CABI-B1, DECIDED (DEC-P3-CABI-01), in principle).** TV4 may prepare a pure integer pricing
function with isolated vectors and tests, and nothing else: no quote signing, database schema, live pricing cutover or
funding. Before any code, TV4 must ACK the exact revision of this file, naming the commit hash
(`git log -1 --format=%H -- docs/architecture/phases/phase3-mvp/c-abi/UNITS_AND_AMOUNT.md`), with the paths and scope,
and TV1 must record a scoped G3 against that revision. A later change to this file needs a new ACK. C-ABI remains a
landing predecessor of D-PRICE.

## 1. Ownership split

| Item | Owner |
|---|---|
| Base unit, money types, constraints on `amount`, amount vectors, signed quote fields | TV3, this document |
| Pricing implementation, input parser, price and listing versioning, quote policy | TV4 (D-PRICE, D-QUOTE) |
| Column types, constraints, persistence of the quote snapshot | TV2 |

The pricing rule itself comes from the [MVP plan](../README.md) section 2: a server-computed integer,
GPU count times duration times a price in base units. In the reference the unit price is per one GPU
for one second. This document does not implement it.

## 2. Token and base unit

| Parameter | Value | Status |
|---|---|---|
| Symbol | `FXTC` | design target, DECIDED (DEC-P3-CABI-01), manifest-driven |
| `token_decimals` | 18 | design target, DECIDED (DEC-P3-CABI-01), manifest-driven |
| `token_supply_cap_base_units` | `"1000000000000000000000000"` (1,000,000 FXTC, 10^24) | design target, DECIDED (DEC-P3-CABI-01), manifest-driven |
| Name | Foxism Test Credit | PENDING_PARAMS |

A design target is not an approved release parameter. No release value, token address or key is approved here.
Explicit disposable test values are allowed in isolated fixtures only.

- A base unit is the smallest ERC-20 unit. One FXTC is `10^token_decimals` base units.
- `token_symbol`, `token_decimals` and `token_supply_cap_base_units` come from the deployment manifest.
  Pricing, API and UI code must not hard-code them.
- FXTC is a test credit with no financial value.
- The legacy `mock_price_per_hour` column is not a price in this sense. No conversion and no default.

## 3. Money representation

| Place | Type |
|---|---|
| Solidity | `uint256` base units |
| Python | `int` |
| TypeScript | `bigint` |
| JSON | decimal ASCII string, never a JSON number |
| PostgreSQL | exact integer value (TV2 chooses the type and checks) |

- Never use a binary float or a JavaScript `Number` for money.
- Converting between base units and a displayed FXTC value shifts the decimal point exactly. An input with more
  fractional digits than `token_decimals` is rejected, never rounded or truncated.
- Note for TV2: PostgreSQL `NUMERIC(p,0)` rounds a fractional input instead of rejecting it, so the integer check
  must happen before the value reaches such a column. `NUMERIC(78,0)` also accepts values above `2^256 - 1`.

## 4. Constraints on an amount

An `amount_base_units` may be persisted, ABI-encoded or signed only if all of these hold:

1. It is computed by the server. A price or amount supplied by a client is never accepted.
2. It is an integer with `0 < amount_base_units <= min(2^256 - 1, token_supply_cap_base_units)`.
3. It is computed with arbitrary precision and range-checked afterwards. No wrap, clamp, truncation or rounding.
4. No division, fee, pro-rata or elapsed-time billing contributes to it.
5. Its wire form is canonical: the whole string matches `[1-9][0-9]{0,77}`.

Inputs that the vectors assume:

| Input | Constraint |
|---|---|
| `price_per_gpu_second_base_units` | canonical string as above and `<= token_supply_cap_base_units`; null means unpriced and cannot be quoted |
| `gpu_count` | integer, `1..2147483647` and `<= total_gpu_count` of the listing (total, not free capacity) |
| `duration_seconds` | integer, `1..2147483647`; no new operational maximum is introduced |

The cap bound is a sanity ceiling. It does not show that the payer has a balance, an allowance or gas, or that
the amount has been minted. In the reference the escrow contract itself checks `amount > 0`; the cap bound is
enforced by the server before signing.

The amount is snapshotted with `price_version` and `listing_version`, and the signer re-checks the snapshot before
signing. An issued quote is never repriced. A quote or a deposit reserves no GPU and creates no Job.

## 5. Quote fields

### 5.1 Signed on chain (EIP-712 `Quote`, field order as in the reference)

| # | Field | Type | Meaning |
|---|---|---|---|
| 1 | `escrowId` | `bytes32` | random, non-zero, used once; the only on-chain identifier of the intent |
| 2 | `payer` | `address` | the Client wallet; must equal the caller of `fund` |
| 3 | `payee` | `address` | the Provider wallet snapshot |
| 4 | `amount` | `uint256` | `amount_base_units` of section 4 |
| 5 | `expiresAt` | `uint64` | Unix seconds in chain time, see section 6 |
| 6 | `providerRef` | `bytes32` | opaque registry reference |
| 7 | `providerVersion` | `uint64` | registry version of that reference |
| 8 | `deploymentId` | `bytes32` | from the deployment manifest |

The domain, type hash and signature rules belong to `SIGNING.md`. There is no nonce field; replay is prevented by
the one-time `escrowId`. Price, GPU count, duration, listing identity and versions are not signed and stay off chain.

CABI-B7, DECIDED (DEC-P3-CABI-01): the eight fields are unchanged and no internal intent ID goes on chain. The backend
keeps a durable one-to-one mapping between `intent_id` and `escrowId`. An `escrowId` is never reused for a different
intent, and an issued quote is never repriced.

### 5.2 Off-chain fields a consumer needs next to the signed terms

Names are candidates; casing, DTO shape and error codes are OPEN.

| Field | Wire type | TV4 | TV5 |
|---|---|---|---|
| `intent_id`, `quote_id` | opaque string | produces | shows, retries with it |
| `listing_id`, `listing_version` | string | produces | shows |
| `price_version` | string | produces | shows |
| `price_per_gpu_second_base_units` | decimal string | produces | shows |
| `gpu_count`, `duration_seconds` | integer | validates | requests and shows |
| `amount_base_units` | decimal string | produces | shows, checks allowance |
| `token_symbol`, `token_decimals` | string, integer | reads from manifest | formats with them |
| `token_address`, `escrow_address`, `chain_id` | address, address, integer | reads from manifest | builds wallet calls |
| `admission_deadline` | UTC timestamp, DB clock | produces | shows |
| signature | `0x` hex | returns after signing | submits with `fund` |

`total_gpu_count` and `token_supply_cap_base_units` are inputs to TV4 validation.

## 6. `expiresAt`

`expiresAt` is the **deadline to fund and to bind**, in chain time. From the reference:

| Action | Condition |
|---|---|
| `fund` | `block.timestamp < expiresAt` |
| `bind` | `block.timestamp < expiresAt` |
| `reclaimExpired` (payer, escrow still `FUNDED`) | `block.timestamp >= expiresAt` |

- It is also the moment from which an unbound deposit can be taken back. It is **not** an expiry of a `BOUND`
  escrow: a bound escrow has no timeout and ends only by an authorized payout or refund.
- It is not the DB admission deadline. That one is persisted with the intent and checked with the database clock.
  The reference candidates are 30 minutes for `expiresAt` and 60 minutes for admission (PENDING_PARAMS).
  The two clocks are not compared with each other.
- A signed quote can still be funded after a Client wallet rebind or an abandoned intent, until `expiresAt`.
  Other cases are listed in [SIGNING.md](SIGNING.md) section 4.

### `MAX_QUOTE_TTL`

CABI-B3, DECIDED (DEC-P3-CABI-01). An immutable, strictly positive value on `JobEscrow` (the constructor refuses zero),
checked **only at `fund`**, in this order:

```text
require(block.timestamp < expiresAt)
require(expiresAt - block.timestamp <= MAX_QUOTE_TTL)
```

The subtraction runs only after the first check, so it cannot underflow. No addition is used, so no large value can
overflow.

- It bounds only **how much longer an unbound deposit can stay locked, counted from `fund`**, even if the quote signer
  key is misused.
- It does **not** limit the age of a quote: `Quote` has no issue time. A quote with a far `expiresAt` is refused now and
  becomes fundable once it falls inside the window. The issue-time lifetime stays a backend rule.
- It does **not** limit how long an escrow stays locked after `BOUND`. `bind`, `reclaimExpired` and settlement do not
  check it.
- Value: PENDING_PARAMS.

## 7. Payer authorization

CABI-B4, DECIDED (DEC-P3-CABI-01): the payer approves the exact amount to `JobEscrow` and then calls `fund`. No
EIP-2612 permit is used. **TV5 ACK required.**

The UI behavior below is the TV3 proposal for handling the allowance safely:

1. Read `allowance(payer, escrow)` before asking for any signature.
2. If it equals the quote amount, call `fund`; no new approval is needed.
3. If it is zero, send `approve(escrow, amount)`.
4. If it is any other non-zero value, send `approve(escrow, 0)`, wait until it is included, read the allowance again,
   then send `approve(escrow, amount)`.
5. Never request an unlimited allowance, and never more than the quote amount.
6. If `fund` is not sent or fails, show the remaining allowance and offer to set it to zero.

`JobEscrow` pulls tokens only inside `fund`, from the caller. Each step is a separate transaction that needs the payer's
confirmation and gas; the quote can expire between them, so the UI re-checks `expiresAt` before `fund`.

## 8. Amount vectors

Cap used: `1000000000000000000000000` (design target). Reason codes are descriptive, not an API contract.
Every vector assumes `total_gpu_count >= gpu_count`.

| ID | price_per_gpu_second_base_units | gpu_count | duration_seconds | Expected |
|---|---|---|---|---|
| V1 | `1` | 1 | 1 | accept `1` |
| V2 | `10000000000000000` | 2 | 60 | accept `1200000000000000000` |
| V3 | `3858024691358` | 3 | 3601 | accept `41678240740740474` |
| V4 | `1` | 2147483647 | 2147483647 | accept `4611686014132420609` |
| V5 | `1000000000000000000` | 1 | 1000000 | accept `1000000000000000000000000` |
| V6 | `9999999900000001` | 1 | 100000001 | reject `AMOUNT_ABOVE_CAP` |
| V7 | `0` | 1 | 60 | reject `PRICE_NOT_POSITIVE` |
| V8 | `115792089237316195423570985008687907853269984665640564039457584007913129639935` | 2 | 1 | reject `PRICE_ABOVE_CAP` |

V4 is above `2^53`, V5 equals the cap, V6 is the cap plus one, V8 uses `2^256 - 1`.

## 9. Not decided

- PENDING_PARAMS: token name, token address, chain ID, `deploymentId`, quote and admission lifetimes,
  `MAX_QUOTE_TTL`, admin delay, faucet daily cap and claim lifetime, wallet challenge lifetime.
- OPEN: DTO casing and error codes (TV4, TV5); database type and constraints (TV2).
- ACK required: TV4 on this revision (see the note at the top); TV5 on the allowance flow of section 7.
