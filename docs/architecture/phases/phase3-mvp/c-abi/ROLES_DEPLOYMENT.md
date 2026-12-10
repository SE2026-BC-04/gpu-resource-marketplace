# Roles, threats and deployment

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). Source tags as in [CONTRACTS.md](CONTRACTS.md): **[plan]**,
**[ref]**, **[new]**, **[TV1]** ([DEC-P3-CABI-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558)). This document describes; it deploys nothing, holds no
key and sets no production value. Values marked PENDING_PARAMS are candidates.

## 1. Roles and holders

| Role | Contract | Holder | Key and lane |
|---|---|---|---|
| Governance (`DEFAULT_ADMIN_ROLE`) | all four | Sepolia: 2-of-3 multisig; Anvil: one disposable EOA | one holder per contract; not a service key; never given to the relayer or the application Admin |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | Gateway signer | own account, own nonce lane |
| `REGISTRAR_ROLE` | `GPURegistry` | Gateway signer | own account, own nonce lane |
| `BINDER_ROLE` | `JobEscrow` | Gateway signer | own account, own nonce lane |
| `SETTLEMENT_ROLE` | `JobEscrow` | Gateway signer | own account, own nonce lane |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | Gateway signer | own account, own nonce lane |
| `QUOTE_SIGNER_ROLE` | `JobEscrow` | API process | dedicated key that only signs quotes, never sends a transaction, separate from every lane above |
| `PAUSER_ROLE` | `JobEscrow` | a dedicated pause-only operator | own key, no other role; not the application Admin |

- One unresolved transaction per signer account at a time. A signer account is used for one role. [ref]
- A process that holds several keys is not isolation against compromise. Document who can reach each key and what it
  may sign; check that a privileged call cannot choose an arbitrary recipient, ABI or contract. [ref]
- The application Admin (read-only in the database) has no role on any contract. [plan] [ref]
- The pause operator can only pause. It cannot resume, settle or use any other service role; only governance resumes.
  [TV1]
- The user wallet, the Worker Ed25519 key and the secp256k1 service keys are different keys. [plan]

### 1.1 Quote signer custody

- The API process holds one key that is used for nothing but `Quote` signatures. No new service. [TV1]
- Its code exposes one typed operation: sign this `Quote`. The domain comes from pinned configuration. There is no
  operation that signs a caller-chosen digest, personal message or transaction. [TV1]
- The address is not a relayer account, holds no other role, and needs no gas or tokens. [TV1] [new]
- The key reaches the process by protected injection and is not written to the database, logs or artifacts.
- **Compromise boundary.** The typed operation limits what the application can be asked to sign; it does not protect the
  key. Whoever controls the API process, or reads the key, can sign any `Quote`, and with the raw key anything else for
  that address. The on-chain limits are then those of section 2.

### 1.2 Admin graph

Each of the four contracts uses OpenZeppelin `AccessControlDefaultAdminRules`, with a pinned release. [TV1] The proposed
release is `5.6.1` ([abi/pin.json](abi/pin.json)) [new]; the final pin is fixed with the build (C-TOKEN).

```text
DEFAULT_ADMIN_ROLE (one governance account per contract, its own admin)
  ComputeToken : FAUCET_MINTER_ROLE
  GPURegistry  : REGISTRAR_ROLE
  JobEscrow    : QUOTE_SIGNER_ROLE, BINDER_ROLE, SETTLEMENT_ROLE, PAUSER_ROLE
  ResultAnchor : ANCHOR_PUBLISHER_ROLE
```

No other role is the admin of a role (`_setRoleAdmin` is never called).

- Constructor: each contract passes `(uint48 initialAdminDelay, address initialGovernance)` to the library, next to its
  own parameters. `initialGovernance` is not zero. The delay is PENDING_PARAMS.
- Admin handover has two steps: `beginDefaultAdminTransfer(newAdmin)`, then, after the delay,
  `acceptDefaultAdminTransfer()` by the new account. `grantRole` and `revokeRole` revert for `DEFAULT_ADMIN_ROLE`.
- Granting and revoking a **service** role is immediate. The delay never applies to an emergency revocation. [TV1]
- The library also allows the admin to be renounced after the delay, which leaves a contract with no admin. The runbook
  never does that.

| Inherited | Names |
|---|---|
| `AccessControl` functions | `hasRole`, `getRoleAdmin`, `grantRole`, `revokeRole`, `renounceRole`, `supportsInterface`, `DEFAULT_ADMIN_ROLE` |
| Admin rules functions | `owner`, `defaultAdmin`, `pendingDefaultAdmin`, `defaultAdminDelay`, `pendingDefaultAdminDelay`, `defaultAdminDelayIncreaseWait`, `beginDefaultAdminTransfer`, `cancelDefaultAdminTransfer`, `acceptDefaultAdminTransfer`, `changeDefaultAdminDelay`, `rollbackDefaultAdminDelay` |
| Events | `RoleAdminChanged`, `RoleGranted`, `RoleRevoked`, `DefaultAdminTransferScheduled`, `DefaultAdminTransferCanceled`, `DefaultAdminDelayChangeScheduled`, `DefaultAdminDelayChangeCanceled` |
| Errors | `AccessControlUnauthorizedAccount`, `AccessControlBadConfirmation`, `AccessControlInvalidDefaultAdmin`, `AccessControlEnforcedDefaultAdminRules`, `AccessControlEnforcedDefaultAdminDelay` |

Exact signatures, selectors and topics are in [abi/signatures.json](abi/signatures.json).

### 1.3 Secrets

- Secrets reach a process by protected injection. Each process gets only the credential of its own role. [TV1]
- No key, mnemonic, JWT or signed transaction bytes in Git, logs, UI or artifacts. [ref] [TV1]
- Local keys are disposable. No mainnet credential exists. [ref] [TV1]
- Naming real custodians, provisioning real keys and deploying to Sepolia each need a separate authorization. [TV1]

## 2. What a misused key can and cannot do

"Misused" means leaked or controlled by an attacker. Each row assumes the other keys are safe.

| Role | Can | Cannot | Response |
|---|---|---|---|
| Governance | grant roles to anyone, including itself; resume funding | withdraw tokens directly, change the cap, upgrade a contract (none is upgradeable) | granting itself a role is the way to act, so the multisig and its rotation are the control |
| `FAUCET_MINTER_ROLE` | mint to any recipient with fresh claim IDs: the fixed amount per claim, until the daily cap and the supply cap stop it | mint a different amount, reuse a claim ID, exceed either cap | revoke; account eligibility and cooldown were never enforced on chain; section 6 |
| `REGISTRAR_ROLE` | register providers with any wallet, change a wallet, deactivate a provider (blocks new `fund` and `bind` for it) | move tokens, change an existing escrow's payee | revoke; reconcile registry events against the database |
| `QUOTE_SIGNER_ROLE` | sign any terms for any registered active provider and any amount | fund anything: the payer must send `fund` and `payee` must match the registry | revoke and rotate to a never-used address (section 5.1). Revocation stops its quotes only while the address lacks the role, so it is never granted again. `MAX_QUOTE_TTL` bounds only the remaining lock time of an unbound deposit, not the age of a quote or a `BOUND` escrow |
| `BINDER_ROLE` | bind any `FUNDED` escrow before its expiry, which removes the payer's own reclaim until a settlement refunds it | choose recipient or amount, bind after expiry | revoke; this is a liveness harm, not a theft; refund through `settle` |
| `SETTLEMENT_ROLE` | choose `PAID` or `REFUNDED` for any `BOUND` escrow, with no on-chain appeal | pay a third party, change an amount, touch a `FUNDED` or terminal escrow | revoke, quarantine, reconcile (section 5); pause does not help |
| `PAUSER_ROLE` | block `fund` and `bind` | resume, block `reclaimExpired`, settlement, transfers or anchors | governance resumes |
| `ANCHOR_PUBLISHER_ROLE` | record any commitment under a new anchor ID | overwrite a recorded anchor; make a false commitment checkable | revoke; recorded values stay |
| Deployer | nothing after setup if all roles are renounced | | verify the renouncement (section 4) |

Combinations: sending a deposit to an attacker wallet needs a registered attacker wallet (registrar), a signed quote
(quote signer) and a payer who funds it. Paying out a `BOUND` escrow to the attacker needs the same registered wallet
as `payee` before `fund`. [new]

Not recoverable: a deposit whose payer key is lost while the escrow is `FUNDED`; tokens sent straight to the escrow;
anything finalized before a role was revoked. [ref]

## 3. Pause, exits and version drain

- `pauseFunding` blocks only `fund` and `bind`. Transfers, `reclaimExpired`, `settle` and anchoring continue. Only
  governance can lift it with `resumeFunding`. [ref] [TV1]
- There is no pause for settlement. A misused settlement key is answered by revoking the role. [ref]
- The contracts are not upgradeable. A new version is deployed, a new manifest and `deploymentId` are pinned, and the
  old one is drained. Old ABI, address, roles, signer lanes and the minimum records that prevent replay are kept; old
  manifests are never overwritten. [ref]
- Drain order for an old escrow (proposal [new]):
  1. stop issuing quotes for it;
  2. wait until every quote already issued has expired;
  3. let bindings in progress finish and be finalized;
  4. pause funding;
  5. let `FUNDED` escrows be reclaimed at `expiresAt`, and `BOUND` ones be settled;
  6. keep the old anchor and settlement lanes until everything is reconciled;
  7. retire only after proof that no obligation is open.
- `ComputeToken` is reused when compatible, so the supply cap and the daily cap do not reset. A new token needs its
  own review of supply, caps, allowances and escrows; it is not proposed here. [ref]

## 4. Deployment order (description only)

The deployer is a throwaway account on each environment. It never receives a role: every constructor is given the
governance account as `initialGovernance` and the admin delay (section 1.2). [new]

Before a Sepolia rehearsal, which needs its own approval, the external multisig is pinned (product, version, address,
code hash) and its threshold (2) and three owners are read from the chain and checked. It is a dependency, not a fifth
contract of this project. [TV1]

A random non-zero `deploymentId` is generated first and passed to every contract deployed in this run.

1. `ComputeToken` (name, symbol, decimals, cap, claim amount, daily cap), or reuse of the existing one, which keeps its
   own `deploymentId`.
2. `GPURegistry`.
3. `JobEscrow` with the token, the registry and a positive `MAX_QUOTE_TTL` (PENDING_PARAMS).
4. `ResultAnchor`.
5. Governance grants each service role to its holder (section 1).
6. Read `defaultAdmin` and `hasRole` on every contract to confirm that governance is the admin, that each service role
   has exactly its intended holder and that the deployer has none.
7. Write the manifest and compare each contract's deployed code with the build: the manifest records `chainId`, each
   address, the ABI hash, the runtime bytecode hash, the compiler and settings, `deploymentId` and the role holders.
   Its schema is [manifest.schema.json](manifest.schema.json), with an example in section 8.

Rules:

- The consumers (relayer, indexer, UI) accept only the allowlisted chains and the addresses of the current manifest.
  A different chain or an unknown address is refused, and mainnet is never allowed. [plan] [ref]
- An Anvil reset, or any redeployment on the same chain ID and address, gets a new `deploymentId`. Signed terms of the
  old one are never reused. [ref]
- Sepolia needs a separate approval, recorded in the manifest, before any deployment or rehearsal. [plan] [ref]
- Nothing here approves a deployment.

## 5. Revoking a misused role (runbook draft)

Order matters; none of these steps undoes an effect that is already finalized. [ref]

1. Stop the relayer lane of that role. No new transaction is signed with the key.
2. Governance revokes the role on every affected contract, old versions included. A revoke can lose a race with a
   transaction already in the mempool; test it.
3. For a quote or binder key, pause funding too.
4. Quarantine the actions of that lane whose outcome is unknown. Reconcile each one by `actionDigestOf` at a finalized
   block ([CONTRACTS.md](CONTRACTS.md) section 10.3) before anything is sent again; `getEscrow`, `getAnchor` and
   `getProvider` alone do not prove which call ran. A used ID with an unexpected digest is a conflict.
5. For a settlement key, compare every escrow settled since the suspected start with the database decisions. A wrong
   final settlement is handled outside the chain.
6. Create a new key at an address that has never been used, with a new nonce lane where the role sends transactions,
   grant the role, and record the change in the manifest history.
7. Resume funding only by a governance decision.

If a safe recovery cannot be shown, the affected operation stays on hold. [ref] The incident response for the separate
Phase 2 Ed25519 keys is unchanged. [ref]

### 5.1 Quote signer rotation

Why a revoked address is never granted again: [SIGNING.md](SIGNING.md) section 1.5. A new address is checked against the
retired-key history and, on every known deployment, against `RoleGranted` events and `isRetiredQuoteSigner`.

**Planned rotation** (no compromise suspected):

1. Generate the new key; grant it the role; wait until the grant is finalized. Both addresses now hold the role.
2. The API signs with the new key only. The old key signs nothing more.
3. Wait until a finalized block is at or after the latest `expiresAt` ever issued with the old key. Until then its issued
   quotes remain fundable, as intended.
4. Revoke the old address. Destroy the old key and record it as retired.

Any doubt about the old key during these steps turns it into the compromise case: do not wait.

**Compromise or suspected compromise:**

1. Stop signing with the key. Pause funding.
2. Governance revokes the role at once, without delay, on every affected contract. Until the revocation is included, a
   quote signed with the key can still be funded.
3. Wait until the revocation is finalized and note that block.
4. Grant the role to a new, never-used address.
5. Reconcile every quote the backend issued with the old key, and every `EscrowFunded` from the suspected start up to the
   revocation block, reading `getEscrow` at a finalized block at or after it:

   | State of the `escrowId` | Handling |
   |---|---|
   | `NONE` | the old quote can no longer be funded; close the intent as superseded |
   | `FUNDED`, every term equal to a quote the backend persisted | genuine terms; the normal checks decide whether to bind |
   | `FUNDED`, unknown or different terms | never bind; the payer reclaims at `expiresAt` |
   | `BOUND`, matching | normal settlement |
   | `BOUND`, unknown or different terms | quarantine; operator decision |
   | `PAID` or `REFUNDED` | record it; the chain effect cannot be undone |

6. **Replacement.** A Client who still wants the purchase gets a new intent, a new `escrowId` and a new quote from the
   new key, and only after the old `escrowId` is shown to be `NONE` at that finalized block. An old `escrowId` is never
   signed again and an issued quote is never edited.
7. Resume funding by a governance decision.

An escrow that is already `BOUND` is not affected by the rotation, and `MAX_QUOTE_TTL` puts no limit on how long it
stays bound.

**Retired-key history.** Kept in the manifest history and in the operations record, never deleted: address, chain ID,
`deploymentId`, contract, grant and revocation transactions and blocks, reason (planned or compromise), suspected start,
and the latest `expiresAt` issued. The manifest schema has no field for it yet (R198-01).

## 6. Faucet

From the reference, section 3, and DEC-P3-CABI-01. The claim amount (100 FXTC) and the 24 h cooldown are design targets;
the daily cap and the claim lifetime are PENDING_PARAMS.

- On chain, `mintClaim` enforces: the minter role, non-zero recipient and claim ID, one use per claim ID, a fixed
  amount, the UTC epoch of the chain clock, an expiry inside that epoch, a daily cap and the supply cap.
- Backend only: account eligibility, cooldown per account and per wallet, pending reservations, the lifetime of a
  claim from issue. The contract knows no account. [TV1]
- Risk: if the minter key is compromised, the on-chain limits are the fixed amount per claim, one use per claim ID, the
  daily cap and the supply cap. The cooldown is not one of them. With the target amount and cap and the candidate daily
  cap, the key can mint up to 1,000 claims a day, and the supply cap is reached in 10 days, until the role is revoked.
  That also exhausts the faucet for honest users. FXTC has no financial value.
- An expired claim is reconciled with `isClaimMinted` before its reservation is released; no blind second mint.
- The cap belongs to one token deployment, so a new token resets it. [ref]

## 7. Decided questions

All five were open in revision `bccd636`.

| ID | Question | State | Decision |
|---|---|---|---|
| RD-OPEN-1 | Where the quote signer runs | DECIDED (DEC-P3-CABI-01) | the API process with a dedicated quote-signing-only key, separate from relayer accounts, narrow typed signing (section 1.1) |
| RD-OPEN-2 | Governance account | DECIDED (DEC-P3-CABI-01) | Sepolia: 2-of-3 multisig, pinned and checked before a separately approved rehearsal; Anvil: disposable EOA; no fifth project contract (sections 1 and 4) |
| RD-OPEN-3 | Holder of `PAUSER_ROLE` | DECIDED (DEC-P3-CABI-01) | a dedicated pause-only operator key; only governance resumes (section 1) |
| RD-OPEN-4 | Admin transfer delay and role graph | DECIDED (DEC-P3-CABI-01) | pinned OpenZeppelin `AccessControlDefaultAdminRules`, delayed two-step transfer, no delay on service role revocation; delay PENDING_PARAMS (section 1.2) |
| RD-OPEN-5 | Key provisioning and access | DECIDED (DEC-P3-CABI-01) | protected injection, least access per role, no secret in repository, logs or artifacts (section 1.3) |

## 8. Example manifest

Every value below is a placeholder: the addresses and hashes are repeated digits, the chain ID, dates, versions and
commits are invented, and `maxQuoteTtlSeconds` is the smallest allowed value. `decimals` and `supplyCapBaseUnits` repeat
the design targets of [UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md). `quoteTypeHash` and `commitment.domain`
are the constants of [SIGNING.md](SIGNING.md). No address is used twice: the four contracts, the deployer and each
holder are different. The one exception is the governance account (a disposable EOA here, because the environment is
`anvil`), which is listed once per contract because it holds `DEFAULT_ADMIN_ROLE` on all four. Hashes are distinct too.
The schema does not yet carry the admin delay or the faucet settings; completing it is R198-01, not done.

The schema forbids chain ID 1 and any environment other than `anvil` and `sepolia`; `sepolia` also requires
`approval`. A schema cannot express the following, so a consumer must check them as well:

- no `roles` holder is the deployer, and no holder is a contract address of the manifest;
- no two entries share the same (`role`, `contract`) pair, so no role has two holders;
- each hash matches the build and the chain.

```json
{
  "manifestVersion": 1,
  "deploymentId": "0xdddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd",
  "previousDeploymentId": null,
  "environment": "anvil",
  "chainId": 999999999,
  "createdAt": "2000-01-01T00:00:00Z",
  "deployer": {
    "address": "0xeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
    "rolesRenounced": true
  },
  "build": {
    "sourceCommit": "0123456789abcdef0123456789abcdef01234567",
    "compiler": {
      "name": "solc",
      "version": "0.0.0-placeholder",
      "evmVersion": "placeholder",
      "optimizer": {
        "enabled": true,
        "runs": 0
      }
    },
    "dependencies": [
      {
        "name": "openzeppelin-contracts",
        "version": "0.0.0-placeholder",
        "commit": "89abcdef0123456789abcdef0123456789abcdef"
      }
    ]
  },
  "contracts": {
    "ComputeToken": {
      "address": "0x1111111111111111111111111111111111111111",
      "version": "placeholder-1",
      "deployTxHash": "0x1111111111111111111111111111111111111111111111111111111111111111",
      "deployBlock": 1,
      "abiSha256": "0x5555555555555555555555555555555555555555555555555555555555555555",
      "runtimeBytecodeKeccak256": "0x9999999999999999999999999999999999999999999999999999999999999999",
      "reused": false
    },
    "GPURegistry": {
      "address": "0x2222222222222222222222222222222222222222",
      "version": "placeholder-1",
      "deployTxHash": "0x2222222222222222222222222222222222222222222222222222222222222222",
      "deployBlock": 2,
      "abiSha256": "0x6666666666666666666666666666666666666666666666666666666666666666",
      "runtimeBytecodeKeccak256": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    },
    "JobEscrow": {
      "address": "0x3333333333333333333333333333333333333333",
      "version": "placeholder-1",
      "deployTxHash": "0x3333333333333333333333333333333333333333333333333333333333333333",
      "deployBlock": 3,
      "abiSha256": "0x7777777777777777777777777777777777777777777777777777777777777777",
      "runtimeBytecodeKeccak256": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    },
    "ResultAnchor": {
      "address": "0x4444444444444444444444444444444444444444",
      "version": "placeholder-1",
      "deployTxHash": "0x4444444444444444444444444444444444444444444444444444444444444444",
      "deployBlock": 4,
      "abiSha256": "0x8888888888888888888888888888888888888888888888888888888888888888",
      "runtimeBytecodeKeccak256": "0xcccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
    }
  },
  "config": {
    "token": {
      "name": "Foxism Test Credit",
      "symbol": "FXTC",
      "decimals": 18,
      "supplyCapBaseUnits": "1000000000000000000000000"
    },
    "escrow": {
      "maxQuoteTtlSeconds": 1
    }
  },
  "eip712": {
    "name": "Foxism Job Escrow",
    "version": "1",
    "domainSeparator": "0xffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff",
    "quoteTypeHash": "0x241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8"
  },
  "commitment": {
    "domain": "0x0a9baef3d3f005b25319ac120ed9de248c53a3ce907699ae8b113e4042efe563",
    "schemeVersion": 1
  },
  "roles": [
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "ComputeToken",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "eoa"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "GPURegistry",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "eoa"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "JobEscrow",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "eoa"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "ResultAnchor",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "eoa"
    },
    {
      "role": "FAUCET_MINTER_ROLE",
      "contract": "ComputeToken",
      "holder": "0x8888888888888888888888888888888888888888",
      "holderKind": "eoa",
      "lane": "faucet-lane"
    },
    {
      "role": "REGISTRAR_ROLE",
      "contract": "GPURegistry",
      "holder": "0x9999999999999999999999999999999999999999",
      "holderKind": "eoa",
      "lane": "registry-lane"
    },
    {
      "role": "QUOTE_SIGNER_ROLE",
      "contract": "JobEscrow",
      "holder": "0x5555555555555555555555555555555555555555",
      "holderKind": "eoa"
    },
    {
      "role": "BINDER_ROLE",
      "contract": "JobEscrow",
      "holder": "0x6666666666666666666666666666666666666666",
      "holderKind": "eoa",
      "lane": "binder-lane"
    },
    {
      "role": "SETTLEMENT_ROLE",
      "contract": "JobEscrow",
      "holder": "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
      "holderKind": "eoa",
      "lane": "settlement-lane"
    },
    {
      "role": "PAUSER_ROLE",
      "contract": "JobEscrow",
      "holder": "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
      "holderKind": "eoa",
      "lane": "pauser-key"
    },
    {
      "role": "ANCHOR_PUBLISHER_ROLE",
      "contract": "ResultAnchor",
      "holder": "0xcccccccccccccccccccccccccccccccccccccccc",
      "holderKind": "eoa",
      "lane": "anchor-lane"
    }
  ]
}
```
