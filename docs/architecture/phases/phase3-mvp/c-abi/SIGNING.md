# Signing and commitments

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A). Source tags as in [CONTRACTS.md](CONTRACTS.md):
**[plan]**, **[ref]**, **[new]**, **[TV1]** ([DEC-P3-CABI-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7579484558)). Vectors: `quote.json`, `siwe.json` and
`anchor.json` are written (section 6).

| Message | Signer | Scheme | Verified by |
|---|---|---|---|
| `Quote` | quote signer key | EIP-712 | `JobEscrow.fund` |
| Wallet proof (bind, rebind) | Client or Provider wallet | ERC-4361 text, ERC-191 `personal_sign` | backend |
| Result commitment | none (a hash) | SHA-256, then Keccak-256 | owner of a retained proof |
| Action digest | none (a hash) | Keccak-256 of `abi.encode` | computed by the contract, compared by the relayer |

The `fund` and `reclaimExpired` transactions are signed by the payer's wallet as ordinary transactions. User JWTs,
Worker Ed25519 keys and secp256k1 keys stay separate. [ref] [plan]

## 1. EIP-712 Quote

### 1.1 Domain and type

| Domain field | Value |
|---|---|
| `name` | `Foxism Job Escrow` [ref] |
| `version` | `1` [ref] |
| `chainId` | from the deployment manifest, equal to the chain's ID |
| `verifyingContract` | the `JobEscrow` address |

No domain `salt`. [new]

```text
EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)
Quote(bytes32 escrowId,address payer,address payee,uint256 amount,uint64 expiresAt,bytes32 providerRef,uint64 providerVersion,bytes32 deploymentId)
```

| Constant | Keccak-256 |
|---|---|
| domain type hash | `0x8b73c3c69bb8fe3d512ecc4cf759cc79239f7b179b0ffacaa9a75d522b39400f` |
| `Quote` type hash | `0x241b0d7102c2c91a1a4371d419320863f254fe4a3ad9745598bf98c0be7a52c8` |

Computed from the strings above with pycryptodome 4.7.0 and `@noble/hashes` 2.5.0, same results. They change if a
name, type or the order changes. The field list and meaning are in
[UNITS_AND_AMOUNT.md](UNITS_AND_AMOUNT.md) section 5.1.

```text
digest = keccak256(0x19 0x01 || domainSeparator || hashStruct(quote))
```

### 1.2 Signature rules

| Rule | Source |
|---|---|
| The recovered address holds `QUOTE_SIGNER_ROLE` at the time of `fund` | [ref] |
| Canonical `s` only (`s <= secp256k1n / 2`) and a non-zero recovered address | [ref] (reviewed canonicality checks) |
| Exactly 65 bytes `r \|\| s \|\| v` with `v` 27 or 28; the 64-byte EIP-2098 form is rejected | [new] |
| EOA signer only; no EIP-1271 contract signature | [ref] (ECDSA recovery) |
| `msg.sender == quote.payer` | [ref] |

There is no nonce. Replay is stopped by the one-time `escrowId` in storage, the domain (chain and contract),
`deploymentId` and `expiresAt`. The domain alone would not be enough. Signature bytes are never used as an identifier.
[ref]

A redeployment, or an Anvil reset that reuses a chain ID and address, needs a new `deploymentId`. [ref]

### 1.3 Issuing

The intent and quote snapshot are committed first; signing happens outside database locks; the quote is returned only
after a fenced re-check of the snapshot. The same request returns the same quote, and an issued quote is never
repriced. The signer signs terms and never sends a transaction for the payer. [ref] [TV1]

The quote signer is the API process with a dedicated key that only signs quotes, separate from every relayer account;
no new service. The signing code takes the typed `Quote` fields and builds the domain from pinned configuration: it
offers no way to sign a caller-chosen digest, message or transaction. Custody and the limit of this boundary are in
[ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 1.1. [TV1]

A misused quote signer key can produce arbitrary terms. It cannot move funds by itself: the payer must send `fund`,
and `payee` must match the registry. The wallet and UI must show amount, payee and expiry. `MAX_QUOTE_TTL` bounds only
how much longer an unbound deposit stays locked after `fund`; it does not limit how old a signed quote can be, and it
does not limit a `BOUND` escrow. [new]

### 1.4 The intent identifier

CABI-B7, DECIDED (DEC-P3-CABI-01). The [MVP plan](../README.md) section 2 asks for an "opaque intent ID" in the quote.
That identifier is `escrowId`:

- random and non-zero, and the **only** identifier of the intent on chain; the internal `intent_id` never goes on chain;
- the backend keeps a durable one-to-one mapping `intent_id` - `escrowId` (persistence: TV2);
- an `escrowId` is never reused for a different intent, and an issued quote is never silently repriced: new terms need
  a new intent with a new `escrowId`;
- the `Quote` keeps its eight fields, domain and type hash.

### 1.5 What revoking the signer does, and rotation

The contract accepts a quote when the **recovered address holds the role at the time of `fund`**. A signature itself
never expires with the key: revoking the role stops it only while that address does not hold the role. If the same
address were granted the role again, every unfunded quote it ever signed, including quotes signed by an attacker, would
verify again.

Waiting does not remove that risk. Whoever holds the key chooses `expiresAt`, and `MAX_QUOTE_TTL` does not limit the age
of a quote: a quote prepared today with a far `expiresAt` becomes fundable when that time comes near.

Therefore [TV1]:

- after a suspected compromise the new signer is a **new address that has never been used**;
- every retired signer address is recorded durably and is never used again, on this or a later deployment.

TV3 additionally proposes that `JobEscrow` enforce this for itself: an address that has lost `QUOTE_SIGNER_ROLE` can
never receive it again on that contract ([CONTRACTS.md](CONTRACTS.md) section 5.5). [new] Only with that guard is
revocation permanent on the contract. Without it, it holds only as long as governance never grants the address again.

A later deployment has another `verifyingContract` and `deploymentId`, so old signatures do not verify there. A reused
compromised key could still sign **new** quotes for it, which is why the rule also covers later deployments.

No ninth `Quote` field is added: the rule is about which address may sign, and the role and the guard express it without
a key epoch in the message. The procedure is in [ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 5.1.

## 2. Wallet proof (SIWE and ERC-191)

Direct EOA only. It adds a wallet link to an existing JWT account; it is not a login, an approval or consent to
spend. [ref] [plan]

### 2.1 Message

The server builds the exact text and stores it with the challenge. [ref]

| ERC-4361 part | Content |
|---|---|
| domain, URI | trusted server configuration, never from the request |
| address | the wallet being linked, EIP-55 form |
| statement | fixed server text naming the purpose, `BIND` or `REBIND` [new] |
| Version | `1` |
| Chain ID | the configured chain |
| Nonce | at least 128 bits from a CSPRNG, alphanumeric (32 hex characters is a candidate) |
| Issued At, Expiration Time | from the trusted clock; lifetime 5 minutes (PENDING_PARAMS) |
| Request ID | opaque challenge ID [new use of a [ref] option] |

The signature is `personal_sign` over this text:
`keccak256("\x19Ethereum Signed Message:\n" || byte length || message)`. The account is bound by the stored challenge
and the authenticated principal; no internal account ID is put in the message. [ref]

### 2.2 Verification

1. Authenticate the JWT; load the challenge of this account.
2. Require the submitted message to equal the stored text byte for byte.
3. Recover the address outside database locks and require it to equal the challenged address; apply the signature
   form of section 1.2.
4. In one transaction re-check account, purpose, chain, expiry with the database clock, unused state and the
   **expected binding version** (section 2.3), consume the challenge and write the binding with the next version. A
   challenge is valid while the database clock is before `Expiration Time` and is refused at or after it. [new]

`BIND` and `REBIND` are not interchangeable. A reused nonce, a changed context or a concurrent proof fails closed.
Contract wallets are not supported, and `address.code.length` is not a safe way to detect them (delegated-code EOAs).
[ref] One active wallet per account and chain, and one account per active address and chain. [ref]

### 2.3 Rebind and binding version

R198-04. An ordinary rebind needs all of these, and nothing from the old wallet: [TV1]

1. a valid JWT of the account;
2. a fresh `REBIND` proof signed by the **new** wallet;
3. the expected binding version, checked atomically.

No proof from the old key is required in the MVP. This is **not account recovery**: whoever holds a valid session of the
account can move the binding to a wallet they control, and nothing here detects or undoes that. [TV1]

**Version and race checks** (persistence: TV2) [new]

- A binding of one account on one chain has a version. No binding is version 0; every change adds one; a number is never
  reused.
- The challenge stores the binding version that was current when it was issued.
- The consuming transaction locks the account's binding and requires that stored version to equal the current one. It
  also requires that the new address is not actively bound to another account on that chain.
- Of two concurrent proofs that expect the same version, exactly one commits. The other fails and needs a new challenge.
- After an unknown COMMIT, read the binding and the challenge back; do not submit a second change blindly.

**Intents that are not admitted yet** [ref] [TV1]

Each intent snapshots the payer address and the binding version. Issuing the quote, the fenced re-check before it is
returned, binding and admission all require the snapshot version to still be current. A stale intent is refused: no
signature, no bind, no Job. A quote already handed out can still be funded on chain by the old wallet (section 4); the
payer then reclaims it at `expiresAt`, or, if it was already bound and no Job exists, it is refunded through `settle`.

**Escrows that are already admitted** keep their snapshot. `payer` and `payee` are immutable on chain: a later refund
goes to the old payer wallet and a later payout to the old payee wallet. A rebind moves nothing. [ref] [TV1]

## 3. Result commitment, version 1

The signed result format is unchanged ([ADR-004](../../../decisions/ADR-004-signed-result.md): 11 fields, RFC 8785,
Ed25519). Only an accepted, verified receipt of a funded Job is committed. [plan] [ref]

```text
M              = SIGNED_RESULT_V1_PREFIX || payload_jcs_raw
                 // "GPU-MARKETPLACE:SIGNED-RESULT:V1" || 0x0A || JCS(payload): the bytes the Worker signed
evidenceDigest = SHA256("FOXISM:EVIDENCE:V1" || 0x0A || uint32_be(len(M)) || M || signature_raw)
commitmentDomain = keccak256("FOXISM:RESULT-ANCHOR:V1")
commitment     = keccak256(abi.encode(
                     bytes32 commitmentDomain,
                     uint16  schemeVersion,      // 1
                     uint256 chainId,
                     address anchorContract,
                     bytes32 deploymentId,
                     bytes32 anchorId,
                     bytes32 salt,
                     bytes32 evidenceDigest))
```

- `SIGNED_RESULT_V1_PREFIX` is the constant in `result_verification/verifier_v1.py` (33 bytes, ending in the line
  feed). `payload_jcs_raw` and `signature_raw` are what `extract_signed_parts_v1` in `result_verification/wire_v1.py`
  returns: the JCS payload **without** the prefix, and the 64 raw Ed25519 signature bytes, not their base64url text.
- `len(M)` is the byte length of `M`.
- `abi.encode`, not `encodePacked`. Keccak-256, not NIST SHA3-256.
- `commitmentDomain` is `0x0a9baef3d3f005b25319ac120ed9de248c53a3ce907699ae8b113e4042efe563`.
- The two `FOXISM` domain strings are proposed by the reference and **not frozen**.

### 3.1 What the anchor is bound to

R198-04. [TV1]

- **The exact accepted bytes.** The inputs are the immutable signed parts of the receipt that the verifier accepted. They
  are not rebuilt from database columns or from a re-parsed object. If the stored parts differ from what
  `extract_signed_parts_v1` returns for the stored original envelope, nothing is published and an alert is raised. The
  order of members and the whitespace of the HTTP envelope are not part of `M` (vectors A-019 and A-020).
- **Two independent random values.** `anchorId` and `salt` are separate draws of 32 bytes from a CSPRNG, non-zero. Neither
  is derived from the other, from `escrowId`, from the Job or from the result. They are fixed once and reused on every
  retry. [ref]
- **One pinned target.** `chainId`, `anchorContract` and `deploymentId` come from the pinned manifest, and the publisher
  checks them against the chain and `ResultAnchor.deploymentId()` before it computes the commitment. A commitment made for
  one chain, contract or deployment is not valid for another.
- **Nothing private on chain.** Only `anchorId`, `commitment`, `schemeVersion`, the action ID and the action digest.
  Neither the salt nor the receipt is ever public.
- **An anchor is not a verification.** It shows that the publisher recorded a value. It does not show that the signature
  verifies, that the result is true or that the Job ran. Checking a proof needs `M`, the signature, the salt and the
  Ed25519 verification against the registered Worker key. [ref]

The anchor obligation, with enough material to compute the commitment, is persisted in the same transaction as the
accepted terminal result. No chain call there. [plan] [ref]

D15-01 to D15-05 (section 7) are accepted for fields, semantics and direction of access, including what is kept after
detail purge. They grant no new access to the proof. The retention horizon, how long a tombstone is kept and backup
coverage are still PENDING_PARAMS.

## 4. Can an old quote still be funded?

Yes, in some cases. A signed quote cannot be recalled by a database change.

| Event after signing | Can `fund` still succeed before `expiresAt`? |
|---|---|
| Client rebinds the wallet | yes, from the old `payer` wallet |
| Intent abandoned or aborted, listing paused or repriced | yes |
| Provider wallet change or deactivation | only until the registry transaction takes effect on chain |
| Funding paused | no, while paused |
| Quote signer role revoked | no, while that address does not hold the role; with the guard of section 1.5 it never holds it again on this contract |
| Quote signer rotated as planned, old role not yet revoked | yes |

Handling [ref]: the backend never admits a Job for a stale or aborted intent and should not bind it. It keeps watching
until the expiry has passed with finality. An unbound deposit is reclaimed by the payer from `expiresAt`. A deposit
already `BOUND` for an intent proven to have no Job is refunded through `settle`. Unclear or reorganized state is
reconciled before any transfer. The intent never gets a second `escrowId` or a second quote: new terms are a new intent.
A funded `escrowId` is consumed for good.

## 5. Two clocks

| Decision | Clock |
|---|---|
| `fund`, `bind`, `reclaimExpired`, faucet epoch and expiry | `block.timestamp` |
| Admission deadline, wallet challenge expiry, dispute window, retention | database clock |
| Countdown on screen | browser clock, display only |

- The two authorities are not compared as if synchronized. A bind made in time can be admitted after `expiresAt`, if
  it is finalized and still valid before the admission deadline. At the deadline or later there is no admission. [ref]
- How the backend derives `expiresAt` is pending. At the time of `fund`, `expiresAt - block.timestamp` must not exceed
  `MAX_QUOTE_TTL`, so the issued lifetime needs a margin below it for the difference between the clocks, or `fund` is
  refused. [new]
- `MAX_QUOTE_TTL` is checked only against the chain clock at `fund`. It is not the age of the quote, and nothing limits
  the time an escrow stays `BOUND`. [TV1]

## 6. Vectors in `vectors/`

| File | Cases |
|---|---|
| [quote.json](vectors/quote.json) | 22 signature cases and 5 stateful entries, bound to the 8-field type hash of section 1.1. Q-001 valid digest and signature; Q-002 to Q-009 each of the 8 fields altered (`deploymentId` is Q-009); Q-010 to Q-013 wrong domain name, version, chain ID, contract; Q-014 wrong signer; Q-015 high `s`; Q-016 to Q-019 `v` = 0, 1, 26, 29; Q-020 64-byte EIP-2098 form; Q-021 64 raw bytes (`r \|\| s`); Q-022 66 bytes. T-001 `block.timestamp` = `expiresAt - 1`; T-002 at `expiresAt`; T-003 one second after; T-004 `expiresAt - block.timestamp` at the `MAX_QUOTE_TTL` limit; T-005 one second beyond. `MAX_QUOTE_TTL` there is the placeholder 3600, not a candidate |
| [siwe.json](vectors/siwe.json) | 13 signature cases and 6 stateful entries. S-001 valid `BIND`, S-002 valid `REBIND`, S-003 purpose swapped, S-004 to S-007 wrong domain, URI, chain ID, address, S-008 and S-009 altered text, S-010 wrong signer, S-011 high `s`, S-012 wrong `v`, S-013 64-byte signature. T-001 to T-003 expiry boundary (1 second before, at, 1 second after), T-004 reused nonce, T-005 stale binding version, T-006 two concurrent rebinds |
| [anchor.json](vectors/anchor.json) | 20 cases. A-001 valid `M`, `evidenceDigest` and commitment; A-002 payload altered; A-003 signature altered; A-004 to A-010 `schemeVersion`, `chainId`, `anchorContract`, `deploymentId`, `anchorId`, `salt`, domain string altered; A-011 `evidenceDigest` altered; A-012 and A-013 missing line feed (evidence prefix, signed-result prefix); A-014 missing length prefix; A-015 base64url text as signature; A-016 and A-017 SHA3-256 for the commitment and for `commitmentDomain`; A-018 `abi.encodePacked`; A-019 the public sample of ADR-004 section 3.4; A-020 the same sample in a reordered envelope |

Every value was computed by program with two independent library sets and compared byte for byte, signatures included.
How to reproduce them, with pinned versions: [vectors/README.md](vectors/README.md). Checking the vectors in Solidity
belongs to the later contract slices. Time, nonce and binding version cases also need stateful tests; a vector alone does
not prove them, and the `stateful` entries only restate the rule.

[action_digest.json](vectors/action_digest.json) covers the digest of section 8: 8 cases, one per function of
[CONTRACTS.md](CONTRACTS.md) section 10.1 (AD-001 is `mintClaim`), and 43 negative cases that change one argument,
`deploymentId`, the target or the selector and must give another digest. Its Keccak-256 is computed with `pycryptodome`
and checked with `@noble/hashes`.

## 7. D15: durable actions, replay protection and access

D15-01 to D15-05 are **accepted design decisions** of TV1
([DEC-P3-CABI-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7593063902)). They set
semantics, fields and the direction of access. They are not a schema, a grant or a freeze: TV2 fixes the exact DDL,
constraints, ports and access rules. They grant no access to evidence and create no retention exception. Retention
numbers are **not** decided (end of this section).

### D15-01 Action and attempt records

One immutable action for each intended effect, identified by chain ID, target contract, `deploymentId` and `actionId`.

| Record | Keeps |
|---|---|
| Action | function and selector, typed arguments (the `decision` of `settle` included), expected digest, reference to the domain obligation |
| Each transaction attempt | signer account, nonce, exact signed bytes, transaction hash, which attempt it replaces; outcome and finality provenance: block number and hash, receipt status, and transaction hash and log index of the matching event when there is one |

- A record is committed before its bytes are sent. After an unknown database COMMIT it is read back first.
- One unresolved nonce lane per chain and signer account, across all target contracts.
- A replacement has the same nonce, target and calldata. A retry with a new nonce happens only as
  [CONTRACTS.md](CONTRACTS.md) section 10.3 allows. Neither creates a new `actionId`.
- Everything needed to reconcile is kept until all related attempts are resolved. Signed bytes may be deleted only after
  that, and as the approved retention and hold policy allows.
- Signed bytes and private data are never logged. No private key is stored. No RPC call runs under a domain database lock.

### D15-02 An action that can no longer succeed

It closes as `NOT_APPLICABLE`, under the conditions of [CONTRACTS.md](CONTRACTS.md) section 10.3.

### D15-03 Replay tombstone

After reconciliation, and once the approved policy allows deletion, only this minimum remains:

- chain ID, target contract, `deploymentId`, `actionId`, expected digest;
- the opaque business ID if needed: `escrowId`, `anchorId`, `claimId` or `providerRef`;
- the terminal disposition and the minimal provenance of the finalized reconciliation.

`salt`, `evidenceDigest`, the detailed internal links and the signed bytes are deleted as that policy says. Identifiers
stay unique and are not reused, across restores and deployments. A tombstone is not used to rebuild a link to a person or
to Job detail. The used digest on chain is permanent; the off-chain tombstone is not kept forever by default. Expired
data also disappears with the approved backup rotation. After a restore, canonical chain state is reconciled before
anything is sent again.

### D15-04 Access to `salt`

Least privilege **enforced by the database**, not only by code.

- The anchoring path has its own database role or capability, and only that path reads `salt`, within its scope.
- The writer of the accepted terminal result writes the anchor obligation and `salt` atomically, with no `SELECT` on
  `salt` (`RETURNING` included).
- The API, the Admin, public projections, logs and unrelated runtime roles cannot read it. The generic relayer and
  reconciliation work from the prepared commitment, calldata, digest and metadata.
- TV2 designs the role, the exact grants (inherited and `PUBLIC` grants checked) and negative tests with real logins. No
  new service or user actor is needed. The role, its login and access list and the migration still need change control,
  source and consumer ACK and L3 review. **No production grant is given here**, and no new proof access or recovery
  right.

### D15-05 Faucet and registry actions

D15-01 to D15-03 apply, with the same reconciliation, conflict and quarantine rules, to `mintClaim` and to
`registerProvider`, `updateProvider`, `deactivateProvider` and `reactivateProvider`
([ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 6). Records needed for a cooldown or an active wallet binding have
their own lifecycle; D15 does not extend the retention of personal data or audit logs.

### Domain obligations

The records that an action refers to. A TV3 field list [new]; TV2 fixes the schema.

| Obligation | Minimal fields | Purpose |
|---|---|---|
| Escrow | internal intent ID, `escrowId`, `deploymentId`, chain ID, contract, `payer`, `payee`, `amount`, `expiresAt`, `providerRef`, `providerVersion`, state | finish or prove the one payout or refund |
| Anchor | `anchorId`, `salt`, `evidenceDigest`, `schemeVersion`, chain ID, contract, `deploymentId`, `commitment` | publish once, retry with the same values, recompute the commitment |

Not part of an obligation: the receipt bytes, the signature, the simulated output, a dispute reason, or any personal
data. With these fields alone the backend can recompute `commitment`, but linking it to a receipt still needs the receipt
from whoever lawfully holds it.

### Not decided: retention

**PENDING_PARAMS, not set by this document:** the retention horizon, how long a tombstone is kept, backup coverage for
unresolved obligations and any exception that keeps data past its time. They need stakeholder and normative approval.
The existing rules apply unchanged: the 23-day Job detail policy, the independent holds of ADR-006, signed result and
evidence access, and the D05 hold. An action record is no reason to keep or to delete a raw receipt, a signature, the
simulation reference data or the Job records. If an unresolved obligation needs data beyond the approved horizon, that
is reported as a blocker and decided before the affected function is activated; retention is not extended, and the means
to reconcile are not deleted, without that decision.

## 8. Action digest

Binds an action ID to one function, one contract of one deployment and one set of arguments
([CONTRACTS.md](CONTRACTS.md) section 10). It is not a signature.

```text
ACTION_DOMAIN = keccak256("FOXISM:ACTION:V1")
actionDigest  = keccak256(abi.encode(
                    bytes32 ACTION_DOMAIN,
                    bytes32 deploymentId,     // deploymentId() of the target contract
                    address target,           // address(this)
                    bytes4  selector,         // bytes4(keccak256(canonical function signature))
                    ...arguments))            // the columns of CONTRACTS.md section 10.1, in order
```

- `abi.encode`, not `encodePacked`. Every argument listed is a static type, so each takes one 32-byte word; `bytes4` is
  padded on the right.
- The action ID itself is not hashed: it is the key under which the digest is stored.
- The arguments are the typed values as the contract receives them. There is no JSON or string form.
- The chain is bound through `deploymentId`, which is random per deployment and pinned together with the chain ID in the
  manifest.
- For `mintClaim` the action ID is `claimId`.
- The domain string is **[new]** and not frozen. Vectors: [vectors/action_digest.json](vectors/action_digest.json);
  selectors: [abi/signatures.json](abi/signatures.json).
