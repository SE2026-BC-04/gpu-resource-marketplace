# TV3 D3: custody role matrix, key provenance, rotation and revocation notes

Agent-assisted TV3 note, not a human review.

- **Delivery:** C-PREFLIGHT. **Decision:** DEC-P3-CACC-DISPOSITION-03 D1/D3.
- **Owner:** TV3 (preparation only). **Decides:** TV1. **Status:** evidence for review. Nothing here approves, grants,
  rotates or activates anything.
- **Not in this note:** real credentials, any key or mnemonic, any public chain or Sepolia value, a release manifest,
  production custody, a signer service, an ACL or production parameter (`PENDING_PARAMS` stays).

All contract references are to the landed sources under `contracts/src` at commit `250170ad`. The access-control base is
OpenZeppelin `AccessControlDefaultAdminRules` 5.6.1 (`contracts/node_modules/@openzeppelin/contracts/access/extensions/AccessControlDefaultAdminRules.sol`,
cited as OZ). Disposable holders are read from the observed manifest in
[artifacts/](artifacts/README.md), a disposable test artifact that is not a release manifest.

## 1. Roles x contracts x functions

Every role below has `DEFAULT_ADMIN_ROLE` as its admin (no `_setRoleAdmin` in the four contracts), so only the admin
holder can grant or revoke it.

| Role | Contract (declaration) | Functions it gates (file:line) | Manifest lane | Disposable holder in the observed run |
|---|---|---|---|---|
| `DEFAULT_ADMIN_ROLE` (ADMIN, "governance") | all four, inherited from OZ | `resumeFunding` `JobEscrow.sol:225`; `grantRole` OZ:81, `revokeRole` OZ:91, `beginDefaultAdminTransfer` OZ:195, `cancelDefaultAdminTransfer` OZ:211, `changeDefaultAdminDelay` OZ:255, `rollbackDefaultAdminDelay` OZ:271 | none | account 9 `0xa0ee...9720`, on all four contracts |
| `FAUCET_MINTER_ROLE` | `ComputeToken.sol:15` | `mintClaim` `ComputeToken.sol:54` (mint of the fixed claim amount, bounded by daily cap and supply cap) | `faucet-lane` | account 1 `0x7099...79c8` |
| `REGISTRAR_ROLE` | `GPURegistry.sol:13` | `registerProvider` `:60`, `updateProvider` `:76`, `deactivateProvider` `:98`, `reactivateProvider` `:119` | `registry-lane` | account 2 `0x3c44...93bc` |
| `QUOTE_SIGNER_ROLE` | `JobEscrow.sol:50` | no function call; it is the identity whose EIP-712 quote signature `fund` accepts, checked in `_checkSignature` `JobEscrow.sol:256-260` (`fund` at `:133`) | none (signs off chain) | account 3 `0x90f7...b906` |
| `BINDER_ROLE` (relay lane BIND) | `JobEscrow.sol:51` | `bind` `JobEscrow.sol:161` (FUNDED to BOUND, refused while funding is paused) | `binder-lane` | account 4 `0x15d3...6a65` |
| `SETTLEMENT_ROLE` (relay lane SETTLE) | `JobEscrow.sol:52` | `settle` `JobEscrow.sol:194` (BOUND to PAID or REFUNDED; open while paused) | `settlement-lane` | account 5 `0x9965...a4dc` |
| `PAUSER_ROLE` | `JobEscrow.sol:53` | `pauseFunding` `JobEscrow.sol:218` (resume is admin only, `:225`) | `pauser-lane` | account 6 `0x976e...0aa9` |
| `ANCHOR_PUBLISHER_ROLE` (relay lane PUBLISH) | `ResultAnchor.sol:13` | `publish` `ResultAnchor.sol:51` | `anchor-lane` | account 7 `0x14dc...9955` |

The deployer (account 0 `0xf39f...2266`) and account 8 hold no role; the producer aborts if the deployer holds one, and the
observed read-back confirms it. Role membership cannot be listed on chain; the evidence file records `hasRole` for all ten
accounts per role.

Function names for the relay lanes: BIND is `bind`, SETTLE is `settle`, PUBLISH is `publish`. The pauser is `pauseFunding`.
Public paths with no role: `fund`, `reclaimExpired` (payer only, `JobEscrow.sol:180`) and every view.

## 2. What each key may and may not do

| Holder | May | May not (enforced on chain) | Not enforced on chain, so a custody control |
|---|---|---|---|
| ADMIN | grant or revoke every service role; start, cancel and accept an admin transfer after the delay; change the delay; `resumeFunding` | hold a second admin; be granted or revoked as admin by `grantRole` or `revokeRole` (OZ routes admin through the transfer functions); skip the delay | which address is admin, whether it is a person, multisig or contract; how it is stored; who may ask it to sign |
| FAUCET_MINTER | `mintClaim` once per claim id, inside its UTC day, within daily and supply caps | mint twice for one claim id, mint above caps, mint for a past or future epoch | that the recipient is a real eligible user (backend rule) |
| REGISTRAR | register, update, deactivate, reactivate a provider record | move funds; settle; change roles | that the wallet bound to a provider reference is the right one (backend rule) |
| QUOTE_SIGNER | sign quotes that `fund` accepts | send any transaction through this role; be re-granted after retirement | quote content policy (amount, payee, expiry) lives in the backend |
| BINDER | `bind` a FUNDED escrow while funding is not paused | settle, refund, pause, mint | which escrow is bound is a backend decision |
| SETTLEMENT | `settle` a BOUND escrow to payee or payer, once | settle a state other than BOUND; pick a decision other than pay or refund | the payee/payer decision itself is backend and dispute logic |
| PAUSER | `pauseFunding` (idempotent) | resume, bind, settle, or reach funds | when to pause is an operational policy |
| ANCHOR_PUBLISHER | `publish` one anchor per anchor id with the supported scheme version | overwrite an anchor; reuse an action id | what commitment is published is a backend decision |

Whoever holds `SETTLEMENT_ROLE` can direct escrowed funds to either side of any BOUND escrow, and whoever holds the admin
role can re-grant any role, so those two are the highest-impact keys. Treat that as a risk statement for the TV1 decision,
not as a recommendation of a holder.

## 3. Key provenance for the disposable accounts (TEST only)

- The ten accounts of the observed run are derived by Anvil from its public test mnemonic, named in the Anvil start
  command in [artifacts/README.md](artifacts/README.md). The addresses are in the manifest (`roles[].holder`) and the evidence file
  (`accounts`). **No private key, mnemonic or seed is written in any committed file**, and none was copied from Anvil's
  start banner. Transactions used Anvil's unlocked accounts (`eth_sendTransaction`).
- Index map (producer `SERVICE_ROLES` order, `produce_disposable_manifest.mjs:35-43,252-253`): 0 deployer, 1 faucet, 2 registry, 3 quote
  signer, 4 binder, 5 settlement, 6 pauser, 7 anchor, 8 unused, 9 governance and admin.
- Label: every one is **TEST**. These accounts are public worldwide and hold no value anywhere; anything on a public chain
  at these addresses would be taken. They must never be reused, funded or proposed as a real holder.
- One-time disposable test accounts: for a new rehearsal, start a fresh Anvil (a restart changes the genesis hash and
  therefore the deployment id; the addresses repeat) and use accounts 1 to 9 for that run only. Discard the node and the
  output directory at the end. A run's identity is its `deploymentId`, never an address.
- Real holders (a production or Sepolia deployment) have no provenance here. Their generation, custody and storage are
  TV1 decisions (section 6, items 1 to 6) and none is made or implied.

## 4. Rotation and revocation runbook (plain words, for the TV1 decision)

This is a procedure to approve, not one that has been run. All calls are sent by the admin holder unless stated.
Anything below that changes a real chain needs the separate TV1 approval of section 6 first.

### 4.1 Rotate a service holder (FAUCET_MINTER, REGISTRAR, BINDER, SETTLEMENT, PAUSER, ANCHOR_PUBLISHER)

1. Generate the replacement key in the approved custody (open item 2) and confirm its address out of band.
2. Pause funding first when the lane touches escrow (BINDER, SETTLEMENT): `pauseFunding` by the pauser. Note `settle` stays
   open while paused, so pausing does not stop SETTLEMENT; stop the relay lane in the backend instead.
3. Stop the relay lane that uses the old key and let in-flight transactions finish or fail (the backend nonce lane owns this).
4. `grantRole(role, newHolder)` on the contract that owns the role (section 1). The new holder now works in parallel.
5. Verify: `hasRole(role, newHolder)` is true, and a read-only dry run of the lane's function succeeds from the new holder.
6. Move the relay lane to the new key, confirm one real call succeeds.
7. `revokeRole(role, oldHolder)`. Verify `hasRole(role, oldHolder)` is false. Do this last, so there is never a window with
   no holder for a role.
8. Update the manifest as a new revision (never edit a written manifest) and re-run the validator over the new chain state.
   Check the `RoleGranted` and `RoleRevoked` events match what was intended and nothing else.

### 4.2 Rotate or revoke the quote signer (extra rule)

`JobEscrow` retires a quote signer on revoke or renounce (`_revokeRole` `JobEscrow.sol:251-254`) and refuses ever to grant
that account again (`_grantRole` `JobEscrow.sol:245-247`, error `QuoteSignerRetired`). So:

1. Always use a fresh address for the new signer; the old address is permanently unusable for the role.
2. `grantRole(QUOTE_SIGNER_ROLE, newSigner)`, verify `hasRole`, then switch the signing service to the new key.
3. `revokeRole(QUOTE_SIGNER_ROLE, oldSigner)`. Verify `hasRole` is false and `isRetiredQuoteSigner(oldSigner)` is true.
4. Quotes signed by the old key no longer pass `fund` once revoked; quotes already funded are unaffected. Record the old
   signer in the manifest `quoteSigners` list as the C-ABI manifest rules require.

### 4.3 Emergency revocation (suspected key compromise of a service holder)

1. `revokeRole(role, compromisedHolder)` immediately; this is one admin call and takes effect in that block.
2. If the compromised key was BINDER or the quote signer, `pauseFunding` (by the pauser) stops new `fund` and `bind` calls.
   It does not stop `settle` or `reclaimExpired`. If SETTLEMENT is compromised, revoke it first and stop the backend lane.
3. Verify with `hasRole` for every account the operator knows, and review the `RoleGranted` events since the last good block
   for any grant the admin did not make (an admin compromise means a grant to an attacker may already exist).
4. Then follow 4.1 or 4.2 with a fresh key. `resumeFunding` (admin only) after the new holder is verified.

### 4.4 Rotate the ADMIN (governance)

The admin is a single holder per contract and four contracts need four separate transfers; a half-finished set leaves
different admins on different contracts.

1. On each contract, current admin: `beginDefaultAdminTransfer(newAdmin)`. This starts the delay (the disposable run uses 1 second;
   a real value is a TV1 decision and `PENDING_PARAMS`).
2. After the delay, from the new admin: `acceptDefaultAdminTransfer()`. Until then the old admin can
   `cancelDefaultAdminTransfer()`.
3. Verify on each contract: `defaultAdmin()` is the new address, `pendingDefaultAdmin()` is empty, `hasRole(DEFAULT_ADMIN_ROLE, old)` is false.
4. Service roles are not moved by an admin transfer; they keep their holders. Re-check them, then record a new manifest revision.
5. `changeDefaultAdminDelay` and `rollbackDefaultAdminDelay` change the delay itself and are themselves delayed; do not mix them with a transfer.

### 4.5 After every procedure

Re-run the validator over the new chain state (it recomputes role events with `hasRole`, getters, governance state and the
EIP-712 separator); confirm no unexpected holder; keep the transaction hashes with the TV1 record; discard any key that was
retired. A pass of the validator for a disposable chain is not evidence for a real one.

### 4.6 Rehearsal result (disposable Anvil 1.10.1, chain 31337)

Rehearsed by `backend/tests/test_custody_rotation_anvil_native.py` (10 test items, 8 cases) against the real
`ComputeToken`, `GPURegistry`, `JobEscrow` and `ResultAnchor` artifacts, as required by DEC-P3-TV3-CUSTODY-SBOM-READER-04 D3
items 7 and 8. This is a rehearsal, not a real chain operation: no public chain, no real key, no release manifest, no
production parameter. Each step is followed by a read-back (`hasRole`, state, balances) and each refusal is checked with the
contract's own custom error, on a dry run and as a mined transaction.

- 4.1 BINDER and SETTLEMENT planned rotation: drain (latest and pending nonce equal), grant, `hasRole`, switch, revoke, `hasRole`.
  The new key signs only after the switch, the old key signs nothing after it, and its next call is refused with
  `AccessControlUnauthorizedAccount`. Funds are conserved. PASS.
- 4.2 QUOTE_SIGNER rotation to a fresh address: the old signer's quote is refused (`InvalidQuoteSignature`) after the revoke, the
  new signer's quote is accepted, a quote funded earlier is unaffected, `isRetiredQuoteSigner(old)` is true. The test helper
  refuses a retired or current holder as a candidate before any transaction; a re-grant is only attempted as a negative
  control and the contract refuses it with `QuoteSignerRetired`. PASS.
- 4.3 Compromise: the key is revoked first with no replacement existing, the lane has no holder and the old key is refused
  (BINDER, SETTLEMENT and QUOTE_SIGNER each). `pauseFunding` blocks `fund` and `bind` (`FundingIsPaused`); `settle` and
  `reclaimExpired` keep working while paused. `resumeFunding` is admin only. PASS.
- PAUSER is pause-only: refused for bind, settle, grant, revoke, admin transfer, resume and another payer's reclaim; a repeat pause is
  an idempotent no-op. PASS.
- 4.4 ADMIN transfer on all four contracts: begin, pending state read back on each, accept at the schedule refused
  (`AccessControlEnforcedDefaultAdminDelay`), accept by a stranger refused, accept after the delay on each, old admin refused
  afterwards, service roles unchanged. A mixed state (partial begin, or two contracts accepted and two pending) is refused by the
  test's check function as fail-closed. PASS.

What is simulated: governance is ONE impersonated address, not the 2-of-3 multisig; the admin-transfer delay is 1 second moved
with `evm_setNextBlockTimestamp` and `evm_increaseTime`, not the proposed 48 hours; one node, automine; keys are random
in-memory test keys. The 4.1 pause-first step was not used because the drain check models the quiet lane.

Stays NOT_RUN: real 2-of-3 multisig and its quorum, the real delay, real key generation, storage, backup and access control
(custody), a real or public chain, the backend nonce lane that owns the drain in production, and any production parameter
(`PENDING_PARAMS` stays pending).

## 5. Notes tied to this repository

- The role matrix of the manifest (`MANIFEST_SEMANTICS.md` section 3.1) is the schema authority; this note only adds the
  function-level view read from the sources.
- The producer grants roles with the governance account and renounces nothing else; it is test machinery, not the custody
  procedure of section 4.
- The 4.1 ordering (grant new, switch, revoke old) is TV3's proposal for review; it has not been rehearsed on a node in this work.

## 6. Decisions TV1 must still make (all OPEN)

| # | Decision | Status |
|---|---|---|
| 1 | Who is the admin/governance holder on each contract, and is it an EOA, multisig or contract; where its key is stored | OPEN |
| 2 | Key generation and storage for each service lane (faucet, registry, binder, settlement, pauser, anchor) and for the quote signer, and whether any is shared across lanes | OPEN |
| 3 | Who may trigger a signature (approvals, limits, two-person rule) for SETTLEMENT and the admin, given section 2 | OPEN |
| 4 | Admin transfer delay and any other production parameter | OPEN, `PENDING_PARAMS` |
| 5 | Rotation cadence and the trigger list for emergency revocation; who may order 4.3 | OPEN |
| 6 | Backup, recovery and destruction of retired keys; audit trail kept per procedure | OPEN |
| 7 | Whether PAUSER may be a separate lower-trust key from BINDER and SETTLEMENT | OPEN |
| 8 | Approval of the section 4 ordering, after a rehearsal on a disposable node if wanted | OPEN |
| 9 | Any Sepolia rehearsal, the `release` manifest class and its `approval`, activation | OPEN, separate decision, not prepared here |
| 10 | Whether the disposable observed manifest in `artifacts/` is accepted as the D3 evidence of an observed deployment, and where it is stored | OPEN |
