# Roles, threats and deployment

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). Source tags as in [CONTRACTS.md](CONTRACTS.md): **[plan]**,
**[ref]**, **[new]**. This document describes; it deploys nothing, holds no key and sets no production value.
Values marked PENDING_PARAMS are candidates.

## 1. Roles and holders

| Role | Contract | Holder (proposal) | Key and lane |
|---|---|---|---|
| Governance (`DEFAULT_ADMIN_ROLE`) | all four | Sepolia: 2-of-3 multisig; Anvil: one test account | not a service key; never given to the relayer or the application Admin |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | Gateway signer | own account, own nonce lane |
| `REGISTRAR_ROLE` | `GPURegistry` | Gateway signer | own account, own nonce lane |
| `BINDER_ROLE` | `JobEscrow` | Gateway signer | own account, own nonce lane |
| `SETTLEMENT_ROLE` | `JobEscrow` | Gateway signer | own account, own nonce lane |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | Gateway signer | own account, own nonce lane |
| `QUOTE_SIGNER_ROLE` | `JobEscrow` | API process | signing key only, never sends a transaction, separate from every lane above |
| `PAUSER_ROLE` | `JobEscrow` | a dedicated key | not the lane of any role above; holder is RD-OPEN-3 |

- One unresolved transaction per signer account at a time. A signer account is used for one role. [ref]
- A process that holds several keys is not isolation against compromise. Document who can reach each key and what it
  may sign; check that a privileged call cannot choose an arbitrary recipient, ABI or contract. [ref]
- The application Admin (read-only in the database) has no role on any contract. [plan] [ref]
- Local test keys are disposable. For Sepolia, secrets come from protected injection with governed access; no key,
  mnemonic, JWT or signed transaction bytes in Git, logs, UI or artifacts. No mainnet credential exists. [ref]
- The user wallet, the Worker Ed25519 key and the secp256k1 service keys are different keys. [plan]

## 2. What a misused key can and cannot do

"Misused" means leaked or controlled by an attacker. Each row assumes the other keys are safe.

| Role | Can | Cannot | Response |
|---|---|---|---|
| Governance | grant roles to anyone, including itself; resume funding | withdraw tokens directly, change the cap, upgrade a contract (none is upgradeable) | granting itself a role is the way to act, so the multisig and its rotation are the control |
| `FAUCET_MINTER_ROLE` | mint to any recipient with fresh claim IDs: the fixed amount per claim, until the daily cap and the supply cap stop it | mint a different amount, reuse a claim ID, exceed either cap | revoke; account eligibility and cooldown were never enforced on chain; section 6 |
| `REGISTRAR_ROLE` | register providers with any wallet, change a wallet, deactivate a provider (blocks new `fund` and `bind` for it) | move tokens, change an existing escrow's payee | revoke; reconcile registry events against the database |
| `QUOTE_SIGNER_ROLE` | sign any terms for any registered active provider and any amount | fund anything: the payer must send `fund` and `payee` must match the registry | revoke (this voids every unfunded quote); `MAX_QUOTE_TTL` bounds the lock time |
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

- `pauseFunding` blocks only `fund` and `bind`. Transfers, `reclaimExpired`, `settle` and anchoring continue. A
  separately authorized `resumeFunding` lifts it. [ref]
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

The deployer is a throwaway account on each environment.

1. `ComputeToken` (name, symbol, decimals, cap: PENDING_PARAMS), or reuse of the existing one.
2. `GPURegistry`.
3. `JobEscrow` with the token, the registry, a random non-zero `deploymentId` and `MAX_QUOTE_TTL` (PENDING_PARAMS).
4. `ResultAnchor`.
5. Grant each role to its holder (section 1).
6. The deployer renounces every role it holds; read `hasRole` on every contract to confirm none is left.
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
4. Quarantine the actions of that lane whose outcome is unknown. Read the chain state (`getEscrow`, `getAnchor`,
   `isClaimMinted`, `getProvider`) and reconcile before anything is sent again.
5. For a settlement key, compare every escrow settled since the suspected start with the database decisions. A wrong
   final settlement is handled outside the chain.
6. Create a new key and nonce lane, grant the role, and record the change in the manifest history.
7. Resume funding only by a governance decision.

If a safe recovery cannot be shown, the affected operation stays on hold. [ref] The incident response for the separate
Phase 2 Ed25519 keys is unchanged. [ref]

## 6. Faucet

All of this is from the reference, section 3 (candidate values are PENDING_PARAMS).

- On chain, `mintClaim` enforces: the minter role, non-zero recipient and claim ID, one use per claim ID, a fixed
  amount, the UTC epoch of the chain clock, an expiry inside that epoch, a daily cap and the supply cap.
- Backend only: account eligibility, cooldown per account and per wallet, pending reservations, the lifetime of a
  claim from issue. The contract knows no account.
- Risk: if the minter key is misused, the on-chain limits are the fixed amount per claim, one use per claim ID, the
  daily cap and the supply cap. The cooldown is not one of them. With the candidate values the key can mint up to 1,000
  claims a day, and the supply cap is reached in 10 days, until the role is revoked. That also exhausts the
  faucet for honest users. FXTC has no financial value.
- An expired claim is reconciled with `isClaimMinted` before its reservation is released; no blind second mint.
- The cap belongs to one token deployment, so a new token resets it. [ref]

## 7. Open

| ID | Question | TV3 leaning |
|---|---|---|
| RD-OPEN-1 | Where the quote signer runs: the API process with its own key, or a separate service. | the API process, no new service; revoking the role voids all unfunded quotes |
| RD-OPEN-2 | Sepolia governance: EOA or 2-of-3 multisig, and the compatible external multisig dependency. | 2-of-3, since settlement cannot be paused |
| RD-OPEN-3 | Who holds `PAUSER_ROLE`: a hot key or a multisig signer. | a dedicated key that can act quickly |
| RD-OPEN-4 | Admin transfer delay (for example OpenZeppelin `AccessControlDefaultAdminRules`) and the role-admin graph. | needs review |
| RD-OPEN-5 | How Sepolia keys are provisioned and who may read them. | protected injection, governed access |

## 8. Example manifest

Every value below is a placeholder: the addresses and hashes are repeated digits, the chain ID, dates, versions and
commits are invented, and `maxQuoteTtlSeconds` is the smallest allowed value. `decimals` and `supplyCapBaseUnits` repeat
the PENDING_PARAMS candidates of [UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md). `quoteTypeHash` and `commitment.domain`
are the constants of [SIGNING.md](SIGNING.md). No address is used twice: the four contracts, the deployer and each
holder are different. The one exception is the admin multisig, which is listed once per contract because it holds
`DEFAULT_ADMIN_ROLE` on all four. Hashes are distinct too.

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
      "holderKind": "multisig"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "GPURegistry",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "multisig"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "JobEscrow",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "multisig"
    },
    {
      "role": "DEFAULT_ADMIN_ROLE",
      "contract": "ResultAnchor",
      "holder": "0x7777777777777777777777777777777777777777",
      "holderKind": "multisig"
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
