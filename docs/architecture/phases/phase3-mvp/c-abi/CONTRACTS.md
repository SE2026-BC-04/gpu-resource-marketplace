# Contract interfaces

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). This is an interface description, not Solidity and not an ABI
artifact: no selector, topic hash, storage layout or bytecode is fixed here.

Source tags:

- **[plan]** the [MVP plan](../README.md), which wins over the reference where they differ.
- **[ref]** the #95 reference at `752aa30` (Phase 3C sections 3 to 10 and related files). Not merged, not normative.
- **[new]** a TV3 proposal that the reference does not contain. Error names, and indexed fields not tagged **[ref]**,
  are all **[new]**.

## 1. Common rules

- Exactly four non-upgradeable contracts: `ComputeToken`, `GPURegistry`, `JobEscrow`, `ResultAnchor`. A new version is
  a new deployment; old ones are drained. No proxy and no fifth contract. [plan] [ref]
- No arbitrary withdrawal, sweep or admin drain. [plan] [ref]
- No secret, personal data, raw receipt or internal ID on chain. [plan]
- Access control per role (OpenZeppelin `AccessControl` family, version to be pinned). No `tx.origin`. [ref]
- Random identifiers (`claimId`, `providerRef`, `escrowId`, `anchorId`, `actionId`, `deploymentId`) are non-zero
  `bytes32`. They carry no internal ID. [ref]
- A privileged action carries an `actionId`. Repeating it has no second effect; reuse with a different payload fails.
  [ref] How the contract detects this is OPEN-5.

## 2. Roles

| Role | Contract | May do | May not do | Source |
|---|---|---|---|---|
| Governance (`DEFAULT_ADMIN_ROLE`) | all four | grant and revoke roles, resume funding | move or withdraw tokens | [ref] |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | `mintClaim` | any other mint or burn | [ref] |
| `REGISTRAR_ROLE` | `GPURegistry` | register, update, deactivate | capacity, price, reputation | [ref] |
| `QUOTE_SIGNER_ROLE` | `JobEscrow` | be the recovered signer of a `Quote` | send a privileged transaction | [ref] |
| `BINDER_ROLE` | `JobEscrow` | `bind` | choose recipient or amount | [ref] |
| `SETTLEMENT_ROLE` | `JobEscrow` | `settle` a `BOUND` escrow | choose recipient or amount | [ref] |
| `PAUSER_ROLE` | `JobEscrow` | `pauseFunding` | resume, transfer | [ref] |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | `publish` | overwrite an anchor | [ref] |

Each service role has its own key and nonce lane. The application Admin holds no role. [ref] [plan]

## 3. ComputeToken

A capped ERC-20 test credit with no public burn, fee, redemption or cap setter. Initial supply is zero. [ref]
Name, symbol, decimals and cap: see [UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) section 2 (PENDING_PARAMS).

Standard ERC-20 functions and events (`transfer`, `approve`, `transferFrom`, `balanceOf`, `allowance`, `Transfer`,
`Approval`, `decimals`, `totalSupply`) plus `cap`. No EIP-2612 `permit` (assumption awaiting TV1).

| Function | Caller | Effect | Source |
|---|---|---|---|
| `mintClaim(bytes32 claimId, address recipient, uint64 claimEpoch, uint64 expiresAt)` | `FAUCET_MINTER_ROLE` | mint the fixed claim amount once | [ref] |
| `isClaimMinted(bytes32 claimId) returns (bool)` | anyone | reconciliation after an unknown outcome | [new] |
| `mintedInEpoch(uint64 epoch) returns (uint256)` | anyone | reconciliation of the daily cap | [new] |

Conditions of `mintClaim`, all enforced on chain [ref]:

1. caller has `FAUCET_MINTER_ROLE`;
2. `claimId` and `recipient` are non-zero, and `claimId` has not been used;
3. the amount is immutable (not a parameter);
4. `claimEpoch == block.timestamp / 86400` (UTC day in chain time);
5. `block.timestamp < expiresAt`, and `expiresAt` is no later than the end of that epoch;
6. the remaining daily cap and the supply cap are not exceeded.

The reference also proposes `expiresAt <= block.timestamp + 1800` at mint (PENDING_PARAMS). It is not proof of the
claim's age; the backend enforces the lifetime from issue.

| Candidate value | Status |
|---|---|
| claim amount 100 FXTC | PENDING_PARAMS ([plan] states it, to be confirmed) |
| cooldown 24 h per account and per wallet, backend | PENDING_PARAMS ([plan] states 24 h) |
| daily cap 100,000 FXTC per UTC day | PENDING_PARAMS ([ref] only) |
| claim expiry at most 30 min | PENDING_PARAMS ([ref] only) |

Event: `FaucetClaimMinted(bytes32 indexed claimId, address indexed recipient, uint256 amount)` [ref].

Errors [new]: `ZeroValue`, `ClaimAlreadyMinted`, `WrongClaimEpoch`, `ClaimExpired`, `ClaimExpiryTooLate`,
`DailyCapExceeded`; the supply cap and missing role use the library errors.

**Trust limit.** The contract knows no account. If the minter key is misused, the on-chain limits are the fixed amount
per claim, one use per claim ID, the daily cap and the supply cap; eligibility and cooldown are then not enforced,
until the role is revoked. [ref]

## 4. GPURegistry

Record per `providerRef`: `wallet`, `version` (`uint64`), `active`. The reference is random and independent of any
internal Worker ID. [ref]

| Function | Caller | Conditions | Effect | Source |
|---|---|---|---|---|
| `registerProvider(bytes32 ref, address wallet, bytes32 actionId)` | `REGISTRAR_ROLE` | new `ref`, non-zero wallet | version 1 (candidate), active | [ref] |
| `updateProvider(bytes32 ref, address wallet, uint64 expectedVersion, bytes32 actionId)` | `REGISTRAR_ROLE` | exists, version matches | new wallet, version + 1 | [ref] |
| `deactivateProvider(bytes32 ref, uint64 expectedVersion, bytes32 actionId)` | `REGISTRAR_ROLE` | active, version matches | inactive, version + 1 | [ref] |
| `getProvider(bytes32 ref) returns (address wallet, uint64 version, bool active)` | anyone | none | read | [ref] |

Events: `ProviderRegistered(bytes32 indexed ref, address indexed wallet, uint64 version, bytes32 indexed actionId)`,
`ProviderUpdated` with the same fields, `ProviderDeactivated(bytes32 indexed ref, uint64 version, bytes32 indexed actionId)`.
Names and fields [ref], indexing [new].

Errors [new]: `ZeroValue`, `ProviderExists`, `ProviderUnknown`, `ProviderInactive`, `StaleProviderVersion`.

Whether `updateProvider` is allowed on an inactive record, and how a record is reactivated, is OPEN-2. A deactivated
`ref` is never registered again and its version never resets. [ref]

Registry changes do not alter or block the exits of existing escrows. [ref]

## 5. JobEscrow

Immutable configuration: the token, the registry, `deploymentId` [ref] and `MAX_QUOTE_TTL` [new, see
UNITS_AND_AMOUNT.md section 6].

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
| `fund(Quote quote, bytes signature)` | `quote.payer` | not paused; `escrowId` is `NONE`; `amount > 0`; `deploymentId` matches; signature by a current `QUOTE_SIGNER_ROLE`; provider active with `version == providerVersion` and `wallet == payee`; `block.timestamp < expiresAt`; `expiresAt <= block.timestamp + MAX_QUOTE_TTL` [new] | `NONE` to `FUNDED`, exact token transfer in |
| `bind(bytes32 escrowId, bytes32 actionId)` | `BINDER_ROLE` | not paused; `FUNDED`; `block.timestamp < expiresAt`; same provider check as `fund` | `FUNDED` to `BOUND` |
| `reclaimExpired(bytes32 escrowId)` | stored `payer` | `FUNDED`; `block.timestamp >= expiresAt`; allowed while paused | `FUNDED` to `REFUNDED`, return `amount` |
| `settle(bytes32 escrowId, uint8 decision, bytes32 actionId)` | `SETTLEMENT_ROLE` | `BOUND`; valid decision (OPEN-1); allowed while paused | `BOUND` to `PAID` or `REFUNDED`, recipient and amount from storage |
| `getEscrow(bytes32 escrowId)` | anyone | none | state and terms |
| `totalHeld() returns (uint256)` | anyone | none | sum held in `FUNDED` and `BOUND` |
| `pauseFunding()` | `PAUSER_ROLE` | none | blocks `fund` and `bind` |
| `resumeFunding()` | governance | none | unblocks them |

Functions and conditions [ref], except the `MAX_QUOTE_TTL` condition and the choice of governance for
`resumeFunding` (the reference says a separately authorized capability).

- The signature rules are in `SIGNING.md`. The signer role is checked at `fund` only. Revoking it stops unfunded
  quotes; it does not change a `FUNDED` escrow, so `BINDER_ROLE` must not bind one that the backend rejects. [new]
- State and `totalHeld` are updated before the external token call, with reentrancy protection and `SafeERC20`; the
  received balance is checked against `amount`. [ref]
- A token sent directly to the contract is not a deposit and cannot be recovered. [ref]
- If the payer loses the key, an unbound deposit cannot be recovered by anyone else. [ref]
- A `BOUND` escrow has no timeout exit. [ref]
- `bind` repeats the provider check of `fund` against the stored terms. If the registry changes the wallet or the
  version after `fund`, `bind` reverts; the deposit then waits until `expiresAt` and the payer reclaims it. The
  double check is in the reference; the consequence is spelled out here. Whether `bind` should check only at `fund`
  is OPEN-6. [new]
- No condition relates `payer` to `payee` (OPEN-7). [new]

### 5.3 Events and errors

| Event | Source |
|---|---|
| `EscrowFunded(bytes32 indexed escrowId, address indexed payer, address indexed payee, uint256 amount, uint64 expiresAt)` | fields [ref] |
| `EscrowBound(bytes32 indexed escrowId, bytes32 indexed actionId)` | fields [ref] |
| `EscrowPaid(bytes32 indexed escrowId, address indexed payee, uint256 amount, bytes32 indexed actionId)` | fields [ref] |
| `EscrowRefunded(bytes32 indexed escrowId, address indexed payer, uint256 amount, bytes32 indexed actionId)` | fields [ref] |
| `EscrowReclaimed(bytes32 indexed escrowId, address indexed payer, uint256 amount)` | [new] |
| `FundingPaused(address indexed by)`, `FundingResumed(address indexed by)` | [new] |

The reference requires an expired-unbound reclaim to be distinguishable from a service refund without a made-up
action ID; `EscrowReclaimed` is the TV3 way to do that.

Errors [new]: `FundingIsPaused`, `EscrowAlreadyUsed`, `WrongEscrowState`, `ZeroValue`, `PayerMismatch`,
`WrongDeployment`, `InvalidQuoteSignature`, `ProviderMismatch`, `QuoteExpired`, `QuoteTtlTooLong`,
`NotYetExpired`, `InvalidDecision`, `TransferAmountMismatch`.

### 5.4 Trust limit of settlement

The contract cannot read the database and cannot tell whether a settlement decision is correct. [ref] A misused
`SETTLEMENT_ROLE` key can choose `PAID` or `REFUNDED` for every escrow that is `BOUND`. Recipient and amount come from
storage, so it cannot send funds to a third party or change an amount, and it cannot touch an escrow that is
`FUNDED` or terminal. There is no dispute or appeal window on chain: a wrong decision is final once it is finalized.
Pausing does not stop it. The response is to revoke the role, quarantine unclear actions and reconcile (section 7 and
[ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md)). The assumption is explicit: the backend settlement authority is trusted, and nothing here
claims a trustless result. [ref]

## 6. ResultAnchor

| Function | Caller | Conditions | Effect | Source |
|---|---|---|---|---|
| `publish(bytes32 anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 actionId)` | `ANCHOR_PUBLISHER_ROLE` | non-zero IDs and commitment; supported version; no conflicting record | store once | [ref] |
| `getAnchor(bytes32 anchorId) returns (bytes32 commitment, uint16 schemeVersion)` | anyone | none | read | [ref] |

Event: `ResultAnchored(bytes32 indexed anchorId, bytes32 commitment, uint16 schemeVersion, bytes32 indexed actionId)` [ref].

Errors [new]: `ZeroValue`, `UnsupportedScheme`, `AnchorConflict`.

The contract does not verify the Job, the receipt or the commitment; it trusts the publisher. An anchor shows that a
value was recorded, not that the result is true. [ref] Anchoring and settlement do not depend on each other. [plan]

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
| INV-13 | at the moment of `fund`, `expiresAt - block.timestamp <= MAX_QUOTE_TTL` | [new] |

## 9. OPEN

| ID | Question | TV3 leaning, not decided |
|---|---|---|
| OPEN-1 | Numeric codes of `settle` `decision`, and whether they carry a reason (fault, cancel, abort). | two codes only, `1` pay and `2` refund, `0` invalid; no reason on chain |
| OPEN-2 | Reactivation in `GPURegistry`, and `updateProvider` on an inactive record. | explicit `reactivateProvider(ref, wallet, expectedVersion, actionId)`; no update while inactive |
| OPEN-3 | Publishing the same anchor with the same values again: no-op or revert. A different value always reverts. | revert, the publisher reconciles with `getAnchor` |
| OPEN-4 | Faucet cooldown on chain per wallet, or backend only; format of `claimEpoch` and issue time. | backend only, with the trust limit of section 3 |
| OPEN-5 | Does each contract store used `actionId` values, and does a replay revert or no-op. | store and revert, the relayer reconciles from state |
| OPEN-6 | Keep the provider check at `bind` (a registry change after `fund` makes `bind` revert and the deposit waits until `expiresAt`), or check only at `fund`. | keep the check at both: safer for the payee side, at the cost of a later reclaim |
| OPEN-7 | Allow `payer == payee` or reject it. | allow: no value goes to a third party; any rule against self-dealing belongs to the backend |

Assumption awaiting TV1: the payer approves the exact amount and then calls `fund`; no permit.
