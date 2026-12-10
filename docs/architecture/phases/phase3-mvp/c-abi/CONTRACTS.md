# Contract interfaces

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). This is an interface description, not Solidity: no storage
layout or bytecode is fixed here. The ABI JSON, selectors and topics derived from it are in [abi/](abi/README.md).

Source tags:

- **[plan]** the [MVP plan](../README.md), which wins over the reference where they differ.
- **[ref]** the #95 reference at `752aa30` (Phase 3C sections 3 to 10 and related files). Not merged, not normative.
- **[new]** a TV3 proposal that the reference does not contain. Error names, and indexed fields not tagged **[ref]**,
  are all **[new]**.
- **[TV1]** decided by TV1 in [DEC-P3-CABI-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558) or
  [DEC-P3-CABI-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7587544882). A design decision, not an ABI freeze.

## 1. Common rules

- Exactly four non-upgradeable contracts: `ComputeToken`, `GPURegistry`, `JobEscrow`, `ResultAnchor`. A new version is
  a new deployment; old ones are drained. No proxy and no fifth contract. [plan] [ref]
- No arbitrary withdrawal, sweep or admin drain. [plan] [ref]
- On chain only the necessary public addresses, amounts, opaque random IDs, expiry, role and event fields and
  commitments. Never an internal identifier, raw receipt, salt, personal data or dispute reason. [plan] [TV1]
- Access control per role, with the pinned OpenZeppelin `AccessControlDefaultAdminRules` on each contract
  ([ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 1.2). No `tx.origin`. [ref] [TV1]
- Random identifiers (`claimId`, `providerRef`, `escrowId`, `anchorId`, `actionId`, `deploymentId`) are non-zero
  `bytes32`. They carry no internal ID. [ref]
- A privileged service action carries a non-zero `actionId`. Each contract stores, for every used ID, a digest of the
  function, target and arguments; any reuse reverts, with the same payload or a different one, so there is no second
  effect. An ID is consumed only by a successful transaction (section 10). [ref] [TV1]
- All four contracts have an immutable, non-zero `deploymentId` with a getter `deploymentId()`; the action digest
  includes it. A reused `ComputeToken` keeps the value it was deployed with. [new] [TV1]
- No event has a `deploymentId` field. The events of the calls that carry an action ID (`FaucetClaimMinted`, the four
  `Provider...` events, `EscrowBound`, `EscrowPaid`, `EscrowRefunded` and `ResultAnchored`) carry `actionDigest`; the
  others do not. A consumer ties an event to a deployment by the chain ID and the emitting contract of the pinned
  manifest. [TV1]

## 2. Roles

| Role | Contract | May do | May not do | Source |
|---|---|---|---|---|
| Governance (`DEFAULT_ADMIN_ROLE`) | all four, one holder per contract | grant and revoke roles, resume funding, hand over the admin in two delayed steps | move or withdraw tokens | [ref] [TV1] |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | `mintClaim` | any other mint or burn | [ref] |
| `REGISTRAR_ROLE` | `GPURegistry` | register, update, deactivate, reactivate | capacity, price, reputation | [ref] [TV1] |
| `QUOTE_SIGNER_ROLE` | `JobEscrow` | be the recovered signer of a `Quote` | send a privileged transaction | [ref] |
| `BINDER_ROLE` | `JobEscrow` | `bind` | choose recipient or amount | [ref] |
| `SETTLEMENT_ROLE` | `JobEscrow` | `settle` a `BOUND` escrow | choose recipient or amount | [ref] |
| `PAUSER_ROLE` | `JobEscrow` | `pauseFunding` only | resume, settle, transfer, hold any other service role | [ref] [TV1] |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | `publish` | overwrite an anchor | [ref] |

Each service role has its own key and nonce lane. The application Admin holds no role. [ref] [plan]

## 3. ComputeToken

A capped ERC-20 test credit with no public burn, fee, redemption or cap setter. Initial supply is zero. [ref]
Name, symbol, decimals and cap: see [UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) section 2.

Standard ERC-20 functions and events (`transfer`, `approve`, `transferFrom`, `balanceOf`, `allowance`, `Transfer`,
`Approval`, `decimals`, `totalSupply`) plus `cap`. No EIP-2612 `permit`. [TV1]

| Function | Caller | Effect | Source |
|---|---|---|---|
| `mintClaim(bytes32 claimId, address recipient, uint64 claimEpoch, uint64 expiresAt)` | `FAUCET_MINTER_ROLE` | mint the fixed claim amount once | [ref] |
| `isClaimMinted(bytes32 claimId) returns (bool)` | anyone | `actionDigestOf(claimId) != 0`; not enough alone to prove a claim (section 10) | [new] |
| `actionDigestOf(bytes32 claimId) returns (bytes32)` | anyone | the digest stored for this claim, zero if unused | [new] |
| `mintedInEpoch(uint64 epoch) returns (uint256)` | anyone | reconciliation of the daily cap | [new] |

Conditions of `mintClaim`, all enforced on chain [ref]:

1. caller has `FAUCET_MINTER_ROLE`;
2. `claimId` and `recipient` are non-zero, and `claimId` has not been used (`claimId` is the action ID of this call);
3. the amount is immutable (not a parameter);
4. `claimEpoch == block.timestamp / 86400` (UTC day in chain time);
5. `block.timestamp < expiresAt`, and `expiresAt` is no later than the end of that epoch;
6. the remaining daily cap and the supply cap are not exceeded.

The reference also proposes `expiresAt <= block.timestamp + 1800` at mint (PENDING_PARAMS). It is not proof of the
claim's age; the backend enforces the lifetime from issue.

| Value | Status |
|---|---|
| claim amount 100 FXTC | design target, DECIDED (DEC-P3-CABI-01), manifest-driven |
| cooldown 24 h per account and per wallet, backend | design target, DECIDED (DEC-P3-CABI-01) |
| daily cap 100,000 FXTC per UTC day | PENDING_PARAMS ([ref] only) |
| claim expiry at most 30 min | PENDING_PARAMS ([ref] only) |

The cooldown is enforced by the backend, per account and per wallet. On chain there is no cooldown: only the fixed
amount, the one-time `claimId`, the daily cap, the supply cap, the epoch and the expiry. [TV1]

Event: `FaucetClaimMinted(bytes32 indexed claimId, address indexed recipient, uint256 amount, bytes32 actionDigest)`
[ref], except `actionDigest` [new].

Errors [new]: `ZeroValue`, `ClaimAlreadyMinted`, `WrongClaimEpoch`, `ClaimExpired`, `ClaimExpiryTooLate`,
`DailyCapExceeded`; the supply cap and missing role use the library errors.

**Trust limit (compromised minter).** The contract knows no account. If the minter key is misused, it can mint to any
recipient with fresh claim IDs. The only on-chain limits are the fixed amount per claim, one use per claim ID, the daily
cap and the supply cap; eligibility and cooldown are then not enforced, until the role is revoked. [ref] [TV1]

## 4. GPURegistry

Record per `providerRef`: `wallet`, `version` (`uint64`), `active`. The reference is random and independent of any
internal Worker ID. [ref]

| Function | Caller | Conditions | Effect | Source |
|---|---|---|---|---|
| `registerProvider(bytes32 ref, address wallet, bytes32 actionId)` | `REGISTRAR_ROLE` | new `ref`, non-zero wallet | version 1, active | [ref], version number [new] |
| `updateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)` | `REGISTRAR_ROLE` | active, version matches, non-zero wallet | new wallet, version + 1 | [ref] [TV1] |
| `deactivateProvider(bytes32 ref, uint64 expectedVersion, bytes32 actionId)` | `REGISTRAR_ROLE` | active, version matches | inactive, version + 1 | [ref] |
| `reactivateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)` | `REGISTRAR_ROLE` | exists, **inactive**, version matches, non-zero wallet | active with `wallet`, version + 1 | [TV1] |
| `getProvider(bytes32 ref) returns (address wallet, uint64 version, bool active)` | anyone | none | read | [ref] |
| `actionDigestOf(bytes32 actionId) returns (bytes32)` | anyone | none | read; zero if unused | [new] |

Events: `ProviderRegistered(bytes32 indexed ref, address indexed wallet, uint64 version, bytes32 indexed actionId,
bytes32 actionDigest)`, `ProviderUpdated` and `ProviderReactivated` with the same fields,
`ProviderDeactivated(bytes32 indexed ref, uint64 version, bytes32 indexed actionId, bytes32 actionDigest)`. Names and
fields [ref] except `ProviderReactivated` and `actionDigest` [new], indexing [new].

Errors [new]: `ZeroValue`, `ProviderExists`, `ProviderUnknown`, `ProviderInactive`, `ProviderAlreadyActive`,
`StaleProviderVersion`, `ActionIdUsed`.

`updateProvider` works only on an active record. An inactive record comes back only through `reactivateProvider`. A
`ref` is never registered again, and its version only increases and never resets. [ref] [TV1]

Registry changes do not alter or block the exits of existing escrows. [ref]

## 5. JobEscrow

Immutable configuration: the token, the registry, `deploymentId` [ref] and a positive `MAX_QUOTE_TTL` [TV1, see
[UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) section 6].

Stored per `escrowId`: state, `payer`, `payee`, `amount`, `expiresAt`, `providerRef`, `providerVersion`. All terms are
immutable after `fund`. [ref]

### 5.1 States

| Value | State | Meaning |
|---|---|---|
| 0 | `NONE` | unused ID |
| 1 | `FUNDED` | tokens held, not bound |
| 2 | `BOUND` | tokens held, binding done on chain; not a database admission |
| 3 | `PAID` | terminal, paid to `payee` |
| 4 | `REFUNDED` | terminal, returned to `payer` |

States [ref], numeric values [new].

```text
NONE --fund--> FUNDED --bind--> BOUND --settle--> PAID
                 |                |
                 |                +---settle--> REFUNDED
                 +--reclaimExpired-----------> REFUNDED
```

### 5.2 Functions

| Function | Caller | Conditions | Effect |
|---|---|---|---|
| `fund(Quote quote, bytes signature)` | `quote.payer` | not paused; `escrowId` is `NONE`; `amount > 0`; `deploymentId` matches; signature by a current `QUOTE_SIGNER_ROLE`; provider active with `version == providerVersion` and `wallet == payee`; `block.timestamp < expiresAt`, and then `expiresAt - block.timestamp <= MAX_QUOTE_TTL` | `NONE` to `FUNDED`, exact token transfer in |
| `bind(bytes32 escrowId, bytes32 actionId)` | `BINDER_ROLE` | not paused; `FUNDED`; `block.timestamp < expiresAt`; same provider check as `fund` | `FUNDED` to `BOUND` |
| `reclaimExpired(bytes32 escrowId)` | stored `payer` | `FUNDED`; `block.timestamp >= expiresAt`; allowed while paused | `FUNDED` to `REFUNDED`, return `amount` |
| `settle(bytes32 escrowId, uint8 decision, bytes32 actionId)` | `SETTLEMENT_ROLE` | `BOUND`; `decision` is `1` (pay) or `2` (refund); allowed while paused | `BOUND` to `PAID` or `REFUNDED`, recipient and amount from storage |
| `getEscrow(bytes32 escrowId)` | anyone | none | state and terms; an unused ID returns state `NONE` (section 11.1) |
| `totalHeld() returns (uint256)` | anyone | none | sum held in `FUNDED` and `BOUND` |
| `actionDigestOf(bytes32 actionId) returns (bytes32)` | anyone | none | digest of a `bind` or `settle`, zero if unused |
| `isRetiredQuoteSigner(address account) returns (bool)` | anyone | none | read (section 5.5) |
| `pauseFunding()` | `PAUSER_ROLE` | none | blocks `fund` and `bind` |
| `resumeFunding()` | governance only | none | unblocks them |

Functions and conditions [ref], except the `MAX_QUOTE_TTL` condition [TV1] and governance as the only caller of
`resumeFunding` [TV1] (the reference says a separately authorized capability).

Settlement decision codes: `1` = `PAY`, `2` = `REFUND`. Every other value, `0` included, reverts with
`InvalidDecision`. The reason for a decision (fault, cancel, abort, dispute) stays off chain. [TV1]

`MAX_QUOTE_TTL` bounds only the remaining lock time of an unbound deposit, counted from `fund`. It does not limit the
age of a quote, and it does not limit how long an escrow stays `BOUND`. [TV1]

- The signature rules are in `SIGNING.md`. The signer role is checked at `fund` only. Revoking it stops unfunded
  quotes of that address for as long as it does not hold the role (section 5.5); it does not change a `FUNDED` escrow, so
  `BINDER_ROLE` must not bind one that the backend rejects. [new]
- State and `totalHeld` are updated before the external token call, with reentrancy protection and `SafeERC20`; the
  received balance is checked against `amount`. [ref]
- A token sent directly to the contract is not a deposit and cannot be recovered. [ref]
- If the payer loses the key, an unbound deposit cannot be recovered by anyone else. [ref]
- A `BOUND` escrow has no timeout exit. [ref]
- The provider check (active, version, wallet) runs at both `fund` and `bind`, the second time against the stored
  terms. If the registry changes after `fund`, `bind` reverts with `ProviderMismatch`; the deposit then waits until
  `expiresAt` and the payer reclaims it. Once an escrow is `BOUND`, its exits do not depend on the registry. [ref] [TV1]
- `payer == payee` is allowed by the contract. Off-chain ownership, eligibility and anti-abuse rules are unchanged by
  this. [TV1]

### 5.3 Events and errors

| Event | Source |
|---|---|
| `EscrowFunded(bytes32 indexed escrowId, address indexed payer, address indexed payee, uint256 amount, uint64 expiresAt)` | fields [ref] |
| `EscrowBound(bytes32 indexed escrowId, bytes32 indexed actionId, bytes32 actionDigest)` | fields [ref], `actionDigest` [new] |
| `EscrowPaid(bytes32 indexed escrowId, address indexed payee, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest)` | fields [ref], `actionDigest` [new] |
| `EscrowRefunded(bytes32 indexed escrowId, address indexed payer, uint256 amount, bytes32 indexed actionId, bytes32 actionDigest)` | fields [ref], `actionDigest` [new] |
| `EscrowReclaimed(bytes32 indexed escrowId, address indexed payer, uint256 amount)` | [new] |
| `FundingPaused(address indexed by)`, `FundingResumed(address indexed by)` | [new] |

The reference requires an expired-unbound reclaim to be distinguishable from a service refund without a made-up
action ID; `EscrowReclaimed` is the TV3 way to do that.

Errors [new]: `FundingIsPaused`, `EscrowAlreadyUsed`, `WrongEscrowState`, `ZeroValue`, `PayerMismatch`,
`WrongDeployment`, `InvalidQuoteSignature`, `ProviderMismatch`, `QuoteExpired`, `QuoteTtlTooLong`,
`NotYetExpired`, `InvalidDecision`, `TransferAmountMismatch`, `ActionIdUsed`, `QuoteSignerRetired`.

### 5.4 Trust limit of settlement

The contract cannot read the database and cannot tell whether a settlement decision is correct. [ref] A misused
`SETTLEMENT_ROLE` key can choose `PAID` or `REFUNDED` for every escrow that is `BOUND`. Recipient and amount come from
storage, so it cannot send funds to a third party or change an amount, and it cannot touch an escrow that is
`FUNDED` or terminal. There is no dispute or appeal window on chain: a wrong decision is final once it is finalized.
Pausing does not stop it. The response is to revoke the role, quarantine unclear actions and reconcile (section 7 and
[ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md)). The assumption is explicit: the backend settlement authority is trusted, and nothing here
claims a trustless result. [ref]

### 5.5 Retired quote signers

[new], a TV3 proposal for R198-03.

- When an account that holds `QUOTE_SIGNER_ROLE` loses it, by `revokeRole` or `renounceRole`, `JobEscrow` marks the
  account as retired in the same transaction.
- Granting `QUOTE_SIGNER_ROLE` to a retired account reverts with `QuoteSignerRetired`. The mark cannot be cleared.
- Implementation point: the internal `_revokeRole` and `_grantRole` of the access control library. No new event;
  `RoleGranted` and `RoleRevoked` are the history.

Why on chain: the rule "never reuse a retired signer" matters exactly when someone makes a mistake, for example by
restoring an old configuration, and off-chain records can be lost with it. An attacker's pre-signed quotes can carry any
future `expiresAt`, so no waiting period makes a regrant safe. The cost is one mapping, one getter and one error, and a
signer revoked by mistake has to be replaced by a new key.

Limits: it does not protect against a hostile governance, which can grant a new address that it controls, and it covers
one contract only. The durable off-chain history of retired keys is still required
([ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 5.1).

## 6. ResultAnchor

| Function | Caller | Conditions | Effect | Source |
|---|---|---|---|---|
| `publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId)` | `ANCHOR_PUBLISHER_ROLE` | non-zero IDs and commitment; supported version; `anchorId` has no record | store once | [ref] [TV1] |
| `getAnchor(bytes32 anchorId) returns (bytes32 commitment, uint16 schemeVersion)` | anyone | none | read | [ref] |
| `actionDigestOf(bytes32 actionId) returns (bytes32)` | anyone | none | read; zero if unused | [new] |

Event: `ResultAnchored(bytes32 indexed anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 indexed actionId,
bytes32 actionDigest)` [ref], except `actionDigest` [new].

Errors [new]: `ZeroValue`, `UnsupportedScheme`, `AnchorConflict`, `ActionIdUsed`.

A second `publish` for an `anchorId` always reverts, with `AnchorConflict` when the record exists: the same values
again are not a silent success, and a different value never replaces the first one. A reused `actionId` reverts with
`ActionIdUsed`. After an unknown outcome the publisher follows section 10 and reconciles from **finalized** data: `getAnchor` must return exactly its commitment and scheme version, and the
`ResultAnchored` event of the pinned contract must show where that record came from. [TV1]

The contract does not verify the Job, the receipt or the commitment; it trusts the publisher. An anchor shows that a
value was recorded, not that the result is true. [ref] Anchoring and settlement do not depend on each other. [plan]
What the commitment is bound to is in [SIGNING.md](SIGNING.md) section 3.

## 7. Pause and revoke

- Pause exists only on `JobEscrow` and only blocks `fund` and `bind`. Expired reclaim, settlement, token transfers and
  anchors continue. [ref]
- No pause is proposed for the token, the registry or the anchor; the response to a misused key there is revoking the
  role. [new]
- Pausing does not stop a misused settlement key (section 5.4). Revoke it, quarantine unclear actions and reconcile before restart.
  Revocation does not undo finalized effects. [ref]

## 8. Invariants

The IDs are those of reference Phase 3C section 10. All are NOT_RUN.

| ID | Property | Source |
|---|---|---|
| INV-01 | `totalSupply <= cap`, initial supply zero, daily mint bounded | [ref] |
| INV-02 | one claim ID mints at most once | [ref] |
| INV-03 | an escrow ID cannot be funded again | [ref] |
| INV-04 | per escrow deployment: deposited = held + paid + refunded | [ref] |
| INV-05 | the escrow's token balance is at least `totalHeld` | [ref] |
| INV-06 | never both `PAID` and `REFUNDED`; terminal at most once | [ref] |
| INV-07 | `payer`, `payee`, `amount` immutable after `fund` | [ref] |
| INV-08 | a `BOUND` escrow cannot be reclaimed as expired | [ref] |
| INV-09 | an anchor ID keeps its first commitment and scheme | [ref] |
| INV-10 | an unauthorized actor causes no privileged effect | [ref] |
| INV-11 | a funding pause keeps eligible exits open | [ref] |
| INV-12 | a registry update does not retarget an existing escrow | [ref] |
| INV-13 | at the moment of `fund`, `block.timestamp < expiresAt` and `expiresAt - block.timestamp <= MAX_QUOTE_TTL`. This says nothing about the age of the quote or the duration of a `BOUND` escrow | [TV1] |
| INV-14 | a provider `ref` is registered once and its version only increases | [ref] [TV1] |
| INV-15 | once `actionDigestOf(id)` is non-zero on a contract it never changes, and every later call with that ID reverts | [TV1] [new] |
| INV-16 | a successful action stores exactly the digest of its own function and arguments (section 10); a reverted call stores nothing | [TV1] [new] |
| INV-17 | an account that lost `QUOTE_SIGNER_ROLE` on a `JobEscrow` never holds it again there | [new] |

## 9. Decided questions

All seven were open in revision `bccd636`.

| ID | Question | State | Decision |
|---|---|---|---|
| OPEN-1 | Codes of `settle` `decision` | DECIDED (DEC-P3-CABI-01) | `1` pay, `2` refund, every other value invalid; reasons stay off chain (section 5.2) |
| OPEN-2 | Reactivation of a provider | DECIDED (DEC-P3-CABI-01) | `reactivateProvider`, inactive records only, version increases; `updateProvider` active records only (section 4) |
| OPEN-3 | Publishing an anchor again | DECIDED (DEC-P3-CABI-01) | always reverts; reconcile from finalized state and event (section 6) |
| OPEN-4 | Faucet cooldown on chain or backend | DECIDED (DEC-P3-CABI-01) | cooldown in the backend, per account and wallet; fixed amount, one-time claim, daily and total cap, epoch and expiry on chain (section 3) |
| OPEN-5 | Used `actionId` values | DECIDED (DEC-P3-CABI-01) | stored per deployment and contract; reuse reverts; a failed transaction consumes nothing (section 10) |
| OPEN-6 | Provider check at `bind` | DECIDED (DEC-P3-CABI-01) | kept at both `fund` and `bind`; `BOUND` exits do not depend on the registry (section 5.2) |
| OPEN-7 | `payer == payee` | DECIDED (DEC-P3-CABI-01) | allowed at contract level (section 5.2) |

Payer authorization (approve the exact amount, then `fund`, no permit) is DECIDED (DEC-P3-CABI-01); TV5 ACK required.

## 10. Action binding (R198-02)

A "used" flag, or the current state of the target, does not prove that the intended call ran: a later update can produce
the same state, and the same ID could have carried other arguments. So the value stored for a used action ID is a digest
of what was executed. [TV1] [new]

### 10.1 Which calls

| Contract | Function | Action ID | Arguments in the digest, in this order |
|---|---|---|---|
| `ComputeToken` | `mintClaim(bytes32,address,uint64,uint64)` | `claimId`: it **is** the action ID of this call; there is no second `actionId` | `address recipient`, `uint64 claimEpoch`, `uint64 expiresAt` |
| `GPURegistry` | `registerProvider(bytes32,address,bytes32)` | `actionId` | `bytes32 ref`, `address wallet` |
| `GPURegistry` | `updateProvider(bytes32,address,uint64,bytes32)` | `actionId` | `bytes32 ref`, `address wallet`, `uint64 expectedVersion` |
| `GPURegistry` | `deactivateProvider(bytes32,uint64,bytes32)` | `actionId` | `bytes32 ref`, `uint64 expectedVersion` |
| `GPURegistry` | `reactivateProvider(bytes32,address,uint64,bytes32)` | `actionId` | `bytes32 ref`, `address wallet`, `uint64 expectedVersion` |
| `JobEscrow` | `bind(bytes32,bytes32)` | `actionId` | `bytes32 escrowId` |
| `JobEscrow` | `settle(bytes32,uint8,bytes32)` | `actionId` | `bytes32 escrowId`, `uint8 decision` |
| `ResultAnchor` | `publish(bytes32,bytes32,uint16,bytes32)` | `actionId` | `bytes32 anchorId`, `bytes32 commitment`, `uint16 schemeVersion` |

The encoding is in [SIGNING.md](SIGNING.md) section 8. `fund` and `reclaimExpired` are the payer's own transactions and
carry no action ID; the one-time `escrowId` and its state cover them. `pauseFunding`, `resumeFunding` and the role
functions are operator and governance actions, outside the relayer; they are checked from state and events.

### 10.2 Rules on chain

- `mapping(bytes32 actionId => bytes32 digest)` in each contract. The scope is that contract of that deployment.
- Order inside a call: access control, non-zero ID, ID unused (`ActionIdUsed`, or `ClaimAlreadyMinted` for a claim),
  then the conditions of the function. The digest is written, the effect happens and the event carries the digest in one
  transaction.
- A used ID reverts whether the new arguments are the same or different.
- A call that reverts leaves nothing behind, so it does not consume the ID. An unauthorized caller cannot consume one.
- The entry is never changed or deleted.

### 10.3 How A-RELAY verifies an action

Before the first send, A-RELAY persists in one committed record: the action ID, chain ID, target contract,
`deploymentId`, function, arguments, the **expected digest** computed from them, the signer account, its nonce, the
signed transaction bytes and their hash. One intended effect has one action ID for its whole life.

Reconciliation reads the pinned contract at a **finalized** block:

| `actionDigestOf(id)` there | Further fact | Meaning and next step |
|---|---|---|
| equals the expected digest | the matching finalized event is found: pinned chain, emitting contract of the pinned manifest, same ID and `actionDigest` | **Done.** The intended call succeeded exactly once. Record the event's block and transaction. |
| equals the expected digest | that event is not found, or does not match | **Unresolved, not reconciled.** Do not advance the obligation and do not send again: the ID is used. Read again; if it persists, quarantine for an operator. |
| non-zero, not equal | | **CONFLICT, never success.** Quarantine the action, alert, do not send it again under this ID. It means a defect or a misused key. |
| zero | the account nonce at that block is not past the record's nonce | **Unknown or pending.** The transaction can still be mined. Only rebroadcast the same persisted bytes, or a replacement allowed by the relayer: same nonce, same target and same calldata, persisted before sending. |
| zero | the nonce is used, and a finalized receipt shows that our transaction reverted | **Failed, nothing consumed.** Re-check the preconditions; a new attempt keeps the same ID and arguments and takes a new nonce. If they can never hold again, see `NOT_APPLICABLE` below. |
| zero | the nonce is used by a transaction the record does not know | **Quarantine the lane** and reconcile before anything else is sent. |

- **Provenance is required.** A matching digest without the required finalized provenance must not advance an
  obligation as successfully reconciled. The chain ID and the emitting contract are checked against the pinned manifest.
  [TV1]
- **Older actions.** The check does not look at current state, so it still works after the same provider has been updated
  again, or after any later change.
- **Unknown database COMMIT** of the record: read it back first. Bytes are sent only when the committed record is seen.
- **Unknown send** (timeout, lost response): treat it as possibly sent. Same bytes only.
- **Reorg.** Anything seen only in a non-finalized block is pending, a digest included. After a reorg, run the table
  again. A change below a finalized block is quarantined for an operator.
- One nonce lane per account and one unresolved transaction per account. No blind retry, and never a new action ID for an
  effect whose first transaction can still be mined: that is the only way to get the effect twice.

**Closing an action that can no longer succeed: `NOT_APPLICABLE`.** Some actions can never succeed: a `bind` is pending,
the payer reclaims after `expiresAt`, and the `bind` can only revert. Such an action ends with the off-chain terminal
outcome `NOT_APPLICABLE`, which is neither Done nor a business success (TV2 aligns the enum name). [TV1,
[DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902) D15-02]

It is set only when all of these hold:

1. exact finalized state proves that a precondition of this immutable action can never be true again;
2. its digest has not been consumed: `actionDigestOf(id)` is zero at that finalized block;
3. every related attempt is reconciled, or finalized evidence proves that it can no longer take effect.

In the example: the escrow is `REFUNDED` at a finalized block, and every `bind` attempt is verified to have had no
effect.

A pending or unknown attempt, an expected digest without its finalized event, a conflict, an unexplained nonce or a
reorganization does not qualify: the action stays unresolved or quarantined as above.

A closed action is not sent again and gets no new action ID; there is no endless retry. Closing it removes no other
obligation, marks nothing as paid or refunded and releases no reservation just because something expired. Refund and
settlement obligations and the exits of section 11.2 remain separate.

### 10.4 Why a stored digest and not event plus transaction input

DEC-P3-CABI-01 allows either. The stored digest was chosen because the used ID needs a storage slot anyway, so the digest
costs the same slot as a flag; one read at a finalized block shows whether the stored action is the intended one, even
when the relayer does not know which replacement was mined; and the event that proves its provenance is found by contract
and ID, without decoding transaction input.

## 11. Reads and safe exits (R198-05)

### 11.1 Unknown records and getters

A read of something that does not exist **does not revert**: `getEscrow` returns state `NONE` with every other field
zero, `getProvider` returns `(address(0), 0, false)` (version 0 means unknown, a registered record starts at 1),
`getAnchor` returns `(0, 0)` and `actionDigestOf` returns zero. [new]

Beyond the functions of sections 3 to 6, the ABI has read-only getters for the immutable configuration, the supported
commitment scheme (`supportedSchemeVersion`), the quote type hash and the pause state. The list is in
[abi/README.md](abi/README.md). [new]

### 11.2 Exits

| Escrow | Exit | Caller | Event | While funding is paused |
|---|---|---|---|---|
| `FUNDED`, `block.timestamp >= expiresAt` | `reclaimExpired` | stored `payer` | `EscrowReclaimed` | open |
| `FUNDED`, not expired | none until `expiresAt` | | | |
| `BOUND`, payout | `settle(.., 1, ..)` | `SETTLEMENT_ROLE` | `EscrowPaid` | open |
| `BOUND`, service refund (fault, cancel, dispute) | `settle(.., 2, ..)` | `SETTLEMENT_ROLE` | `EscrowRefunded` | open |
| `BOUND`, abort with finalized proof that no Job exists | `settle(.., 2, ..)`, the only way | `SETTLEMENT_ROLE` | `EscrowRefunded` | open |

An expired unbound reclaim and a service refund are different functions and different events. A `BOUND` escrow has no
timeout, and no role can sweep or drain the contract. [plan] [ref] [TV1]

### 11.3 Normal drain and incident

| | Normal drain (replacing a version) | Incident (misused key or defect) |
|---|---|---|
| New quotes | stop issuing; wait until every issued quote has expired | stop at once |
| Funding | pause after bindings in progress are finalized | pause at once |
| Roles | keep the binder lane until bindings finish, and the settlement and anchor lanes until everything is reconciled | revoke the affected role at once; the replacement is a new address |
| Exits | reclaim and settle stay open | reclaim stays open; settlement needs a holder of the role, so a revoked key is replaced before `BOUND` escrows can finish |
| End | retire only after proof that no obligation is open | resume only by governance, after reconciliation |

In both cases every old obligation, its address, ABI, roles and records are kept until it is reconciled. The steps are in
[ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) sections 3 and 5. [ref] [TV1]
