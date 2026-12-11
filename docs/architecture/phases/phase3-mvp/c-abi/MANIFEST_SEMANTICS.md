# Deployment manifest: semantic rules (R198-01)

Status: **PROPOSED. Not frozen.** Owner: TV3 for the schema, these rules and the vectors. The runtime validator belongs
to A-RPC (TV1) and is not written. Nothing here approves a deployment or a parameter value.

[manifest.schema.json](manifest.schema.json) checks structure. This document lists what a consumer must check in
addition. [vectors/tools/validate_manifest.py](vectors/tools/validate_manifest.py) is a reference implementation of the
offline rules, a documentation tool only.

## 1. Three classes of manifest (R198-08)

[TV1], DEC-P3-CABI-02; the names are [new]. `manifestClass` says which one a manifest is.

| | `placeholder-fixture` | `anvil-verification` | `release` |
|---|---|---|---|
| What | documentation sample for testing the rules | manifest of a disposable local Anvil deployment | a release or rehearsal |
| Values | placeholders, mostly one byte repeated | the real addresses, code hashes and build provenance of that local deployment | approved values only. None exists, so [vectors/manifest_release_template.json](vectors/manifest_release_template.json) says `PENDING_PARAMS` |
| Chain | as section 2 | `31337` only | as section 2 |
| `approval` | as section 2 | refused | required, and separately given |
| A consumer may conclude | nothing: **never** ready | after every offline rule and chain check: this local deployment is verified over a real RPC. **Never** release-ready | readiness, only after every offline rule of section 3 and every chain check of section 6, under a separate authorization that these documents do not give |

The validator is told the use it checks for. A `placeholder-fixture` offered for `anvil-verification` or `release` is
refused, and so is an `anvil-verification` manifest offered for `release`. For both of those uses a manifest is also
refused while any value is `PENDING_PARAMS`, and while any address or 32-byte value consists of one byte repeated.
Passing the offline rules is not readiness. `anvil-verification` is what lets A-RPC prove real RPC verification locally
without claiming anything about a release.

Samples:

- [vectors/manifest_fixture_anvil.json](vectors/manifest_fixture_anvil.json), a `placeholder-fixture`. Its numbers are
  test values: the daily cap, `maxQuoteTtlSeconds` and the admin delay in it are **not** candidates.
- [vectors/manifest_synthetic_anvil_verification.json](vectors/manifest_synthetic_anvil_verification.json), the shape of
  an `anvil-verification` manifest. Its values are **synthetic** (derived from the placeholders) and the observation
  it is compared with is synthetic too. No contract was deployed and nothing was verified on any chain.

Each contract entry separates its original `provenance` from its current `governanceState` (section 5).

The sample is [vectors/manifest_fixture_anvil.json](vectors/manifest_fixture_anvil.json). Its numbers are test values:
the daily cap, `maxQuoteTtlSeconds` and the admin delay in it are **not** candidates.

## 2. Chains

| `environment` | `chainId` | `governance.kind` |
|---|---|---|
| `anvil` | `31337` (the default local Anvil chain) [new] | `eoa`, disposable |
| `sepolia` | `11155111` | `multisig`, threshold 2 of 3 distinct owners; `approval` required |

Every other chain ID is refused, mainnet included, whatever the class. An `anvil-verification` manifest is accepted on
`31337` only.

## 3. Offline rules

The checks run in the order of the stages; a failing stage stops the later ones, and within stage 6 every failure is
reported. The codes are labels of this reference, not an API contract.

| Stage | Code | Rule |
|---|---|---|
| 1 | `E_PENDING_PARAMS` | no value is `PENDING_PARAMS` |
| 2 | `E_MISSING_IMMUTABLE` | every constructor parameter of section 4 is present, and the backend cooldown |
| 3 | `E_AMOUNT_NOT_CANONICAL` | each amount is a string matching `[1-9][0-9]*`: no number type, sign, leading zero or exponent |
| 3 | `E_FAUCET_ZERO` | the claim amount and the daily cap are not `"0"` (reported instead of `E_AMOUNT_NOT_CANONICAL`) |
| 3 | `E_AMOUNT_UINT256_OVERFLOW` | each amount is at most `2^256 - 1` |
| 4 | `E_CHAIN_NOT_ALLOWED` | `chainId` is in the allowlist |
| 4 | `E_CHAIN_ENVIRONMENT_MISMATCH` | `chainId` is the one of `environment` |
| 4 | `E_VERIFICATION_CHAIN` | an `anvil-verification` manifest is on `31337` |
| 5 | `E_GOVERNANCE_AS_CONSTRUCTOR` | no `constructorArgs` states a current admin, a current delay or a pending change |
| 5 | `E_SCHEMA` | the manifest matches the schema |
| 6 | `E_FIXTURE_NEVER_READY` | a `placeholder-fixture` is not offered for `anvil-verification` or `release` |
| 6 | `E_VERIFICATION_NOT_RELEASE` | an `anvil-verification` manifest is not offered for `release` and carries no `approval` |
| 6 | `E_RELEASE_NOT_AUTHORIZED` | a `release` manifest carries an `approval` |
| 6 | `E_MANIFEST_CLASS` | an `anvil-verification` check gets an `anvil-verification` manifest |
| 6 | `E_PLACEHOLDER_VALUE` | a manifest offered for `anvil-verification` or `release` has no sample address or hash |
| 6 | `E_CONTRACT_ADDRESS_DUPLICATE` | the four contract addresses differ |
| 6 | `E_ROLE_MISSING`, `E_ROLE_DUPLICATE`, `E_ROLE_UNEXPECTED` | `roles` is exactly the matrix of section 3.1, each row once |
| 6 | `E_ROLE_HOLDER_REUSED` | the seven service holders differ from each other and from governance |
| 6 | `E_DEPLOYER_HOLDS_ROLE` | no deployer named in a provenance holds a role or is governance |
| 6 | `E_HOLDER_IS_CONTRACT` | no holder is one of the four contracts |
| 6 | `E_ADMIN_MISMATCH` | the admin role entry and `governanceState.defaultAdmin` of each contract are `governance.address` |
| 6 | `E_HOLDER_KIND` | service holders are `eoa`; admin entries have `governance.kind` |
| 6 | `E_LANE_MISSING`, `E_LANE_REUSED`, `E_LANE_NOT_ALLOWED` | each sending role has its own lane; the quote signer and governance have none |
| 6 | `E_GOVERNANCE_KIND`, `E_MULTISIG_CONFIG` | governance as in section 2; no multisig owner is a service holder or a deployer |
| 6 | `E_ADMIN_DELAY_ZERO` | the admin delay is positive, at construction and now [new] |
| 6 | `E_GOVERNANCE_UNRECORDED` | each `governanceState` is the initial one or the result of its last recorded change (section 5) |
| 6 | `E_ZERO_PARAMETER` | `maxQuoteTtlSeconds` and the backend cooldown are positive |
| 6 | `E_UINT_RANGE` | admin delays and schedules fit `uint48`, `maxQuoteTtlSeconds` fits `uint64`, `decimals` fits `uint8` |
| 6 | `E_AMOUNT_COHERENCE` | claim amount <= daily cap <= supply cap (faucet order, below); equality is valid |
| 6 | `E_TOKEN_BINDING`, `E_REGISTRY_BINDING` | the escrow's `token_` and `registry_` are the addresses of this manifest |
| 6 | `E_DEPLOYMENT_ID` | the `deploymentId_` of registry, escrow and anchor is the manifest's `deploymentId`; so is the token's unless `reused`, in which case it carries an earlier one and `previousDeploymentId` is set; `previousDeploymentId` differs from `deploymentId` |
| 6 | `E_ANCHOR_BINDING` | `commitment.anchorContract` is the `ResultAnchor` address and `commitment.deploymentId` the manifest's |
| 6 | `E_COMMITMENT_DOMAIN`, `E_QUOTE_TYPE_HASH`, `E_EIP712_DOMAIN_SEPARATOR` | the constants of [SIGNING.md](SIGNING.md), and the separator computed from this chain ID and escrow address |
| 6 | `E_ABI_HASH` | each `abiSha256` is that of the [ABI artifact](abi/README.md): SHA-256 of the canonical callable ABI (functions, events and errors; no constructor; `receive` and `fallback` forbidden) |
| 6 | `E_BUILD_PIN` | for every contract except a reused token: compiler version and settings and the OpenZeppelin release and commit equal [abi/pin.json](abi/pin.json) |
| 6 | `E_PRIOR_MANIFEST_MISSING` | a reused token names an earlier pinned manifest, and that manifest is available with that hash |
| 6 | `E_PROVENANCE_MISMATCH` | the original provenance of a reused token equals the one in that manifest; a token that is not reused names none |
| 6 | `E_RETIRED_SIGNER` | neither the current nor the outgoing quote signer is in `quoteSigners.retired` |

`E_ROLE_HOLDER_REUSED` also covers an outgoing signer that is the current signer, another service holder, governance or
a deployer.

**Faucet order has no on-chain guard.** [TV1], DEC-P3-CABI-04: `ComputeToken` does not enforce
`claimAmount <= dailyCap <= cap`; its constructor only refuses a zero claim amount or daily cap. The check of the
manifest and the check before deployment are therefore **mandatory** and are the only barrier: a deployment whose values
fail `E_AMOUNT_COHERENCE` or `E_FAUCET_ZERO` must not be sent. The values are compared as exact integers parsed from
their canonical decimal strings, never as floating-point numbers.

### 3.1 Role matrix

| Role | Contract | Holders | Lane |
|---|---|---|---|
| `DEFAULT_ADMIN_ROLE` | each of the four | the one governance account | none |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | 1 | own |
| `REGISTRAR_ROLE` | `GPURegistry` | 1 | own |
| `QUOTE_SIGNER_ROLE` | `JobEscrow` | 1, plus at most one `outgoing` during a planned rotation | none |
| `BINDER_ROLE` | `JobEscrow` | 1 | own |
| `SETTLEMENT_ROLE` | `JobEscrow` | 1 | own |
| `PAUSER_ROLE` | `JobEscrow` | 1 | own |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | 1 | own |

## 4. Every constructor parameter

The validator fails to start if this table and `abi/signatures.json` disagree.

| Constructor parameter | Contract | Manifest path |
|---|---|---|
| `name_`, `symbol_`, `decimals_` | `ComputeToken` | `config.token.name`, `.symbol`, `.decimals` |
| `cap_` | `ComputeToken` | `config.token.supplyCapBaseUnits` |
| `claimAmount_`, `dailyCap_` | `ComputeToken` | `config.faucet.claimAmountBaseUnits`, `.dailyCapBaseUnits` |
| `token_`, `registry_` | `JobEscrow` | `config.escrow.token`, `.registry` |
| `maxQuoteTtl_` | `JobEscrow` | `config.escrow.maxQuoteTtlSeconds` |
| `deploymentId_` | all four | `contracts.<name>.provenance.constructorArgs.deploymentId_` |
| `initialAdminDelay` | all four | `contracts.<name>.provenance.constructorArgs.initialAdminDelay` |
| `initialGovernance` | all four | `contracts.<name>.provenance.constructorArgs.initialGovernance` |

Not constructor parameters:

- **Faucet cooldown** (`config.faucet.backendCooldownSeconds`) is a backend rule. DEC-P3-CABI-01 (OPEN-4) keeps it off
  chain, so no getter exists for it.
- **A claim lifetime bound** (`expiresAt <= block.timestamp + n` at mint) is not adopted. If it is, it becomes a
  constructor parameter, a manifest field and a getter.
- `JobEscrow` fixes its EIP-712 name and version in code.

ABI serialization and hashing: [abi/README.md](abi/README.md). `abiSha256` covers the callable ABI only, so it is the
same for the declarations and for a matching build; the constructor of a build artifact is compared separately with the
parameter types, names and order pinned in `abi/signatures.json`. Compiler settings recorded in
`provenance.build.compiler`: version with commit, EVM version, optimizer, `viaIR` and metadata hash type, with the
source commit and dependency commits.

## 5. Original provenance and current governance (R198-07)

[TV1], DEC-P3-CABI-02; the field names are [new].

| Block of `contracts.<name>` | Says | Changes | Content |
|---|---|---|---|
| `provenance` | how this contract came to exist | never | `sourceCommit`; `build` (compiler, settings, dependencies, `abiSha256`, runtime code hash); `deployer`; `constructorArgs`; `deployTxHash` and `deployBlock` of the one deployment that created it. The other constructor arguments are the values of `config` (section 4) |
| `governanceState` | who administers it now | by governance transactions | the four values below, read at a finalized block |

| Field of `governanceState` | Read from (`AccessControlDefaultAdminRules`) |
|---|---|
| `defaultAdmin` | `defaultAdmin()` |
| `pendingDefaultAdmin`: `newAdmin`, `acceptSchedule` | `pendingDefaultAdmin()`; `null` when its schedule is 0. A schedule that has passed stays pending until accepted or canceled |
| `defaultAdminDelaySeconds` | `defaultAdminDelay()`, which returns the new delay once its schedule has passed |
| `pendingDefaultAdminDelay`: `newDelaySeconds`, `effectSchedule` | `pendingDefaultAdminDelay()`; `null` when it returns schedule 0 |

The admin and the delay are **not** immutable constructor values. `initialGovernance` and `initialAdminDelay` only
record what the constructor received. A pending transfer to the zero address, the first step of renouncing, cannot be
written in a manifest, so a chain that shows one never matches.

**Reused token.** `ComputeToken` with `reused: true` has `priorManifest`: the `deploymentId` of the earlier manifest,
its `manifestSha256` (SHA-256 of that manifest serialized with object members sorted by name, no whitespace, UTF-8) and
the `repositoryCommit` at which it is pinned. The token's address, version, whole `provenance`, `config.token`, claim
amount and daily cap must equal those of that manifest, which is of the same class. They are **not** required to match the source commit, deployer
or build pin of the contracts deployed now. Its `abiSha256` must still be that of the current artifact, since the
consumers call it with that ABI. The earlier manifest is a file the consumer is given: there is no registry or service.
It is never overwritten, and the obligations of the earlier deployment stay until reconciled
([ROLES_DEPLOYMENT.md](ROLES_DEPLOYMENT.md) section 3).

**Reconciliation fails closed.**

1. The original provenance of a reused token equals the referenced manifest.
2. Each `governanceState` equals the `resultingState` of the last `governanceChanges` entry of that contract, or, with
   no entry, the initial state: `initialGovernance`, `initialAdminDelay`, nothing pending.
3. The chain shows exactly the `governanceState` of the manifest in use.

An authorized governance change is published as the next `revision` of the manifest, with a `governanceChanges` entry
(contract, authorization reference, time, resulting state) and the new `governanceState`, `governance` and `roles`.
Earlier revisions and entries are kept. A difference between the chain and the manifest with no such revision stops the
consumer: it does not report ready, and an operator decides. A person checks the authorization reference; no validator
can.

## 6. Chain checks (runtime, A-RPC)

Run at a finalized block against the pinned RPC, for `anvil-verification` and for `release` alike. The reference
validator compares them only with the **synthetic** observations in the vectors; nothing has been read from a chain.

| Code | Check |
|---|---|
| `E_OBSERVED_CHAIN_ID` | `eth_chainId` equals `chainId` |
| `E_OBSERVED_CODE_HASH` | Keccak-256 of the code at each address equals `provenance.build.runtimeBytecodeKeccak256` |
| `E_OBSERVED_GOVERNANCE` | the four governance values of every contract equal its `governanceState` (section 5) |
| `E_OBSERVED_GETTER` | every immutable getter equals the manifest: `deploymentId` on all four; `name`, `symbol`, `decimals`, `cap`, `claimAmount`, `dailyCap`; `token`, `registry`, `maxQuoteTtl`, `quoteTypeHash` and the separator derived from `eip712Domain()`; `supportedSchemeVersion` |
| `E_OBSERVED_ROLE_MEMBERSHIP` | the members of every role are exactly the expected ones, no extra grant |
| `E_DEPLOYER_HOLDS_ROLE` | no deployer is a member of any role |

`AccessControl` cannot list the members of a role. The consumer replays `RoleGranted` and `RoleRevoked` of each contract
from its `provenance.deployBlock` (for a reused token, the original one), then confirms the result with `hasRole`.

Also required and not covered by the reference: the deployment transaction of each contract exists, was sent by the
deployer of its provenance and created that address at that block; the runtime code corresponds to a build of `sourceCommit`; the callable ABI of that build has
the recorded `abiSha256` and its constructor equals the pinned one; on Sepolia the multisig's code
hash, threshold and owners match `governance.multisig`, and the approval reference is checked by a person.

## 7. Vectors

[vectors/manifest_negative.json](vectors/manifest_negative.json): 87 cases, 79 negative and 8 positive. Each negative
case breaks one rule and expects exactly its code. Run: [vectors/README.md](vectors/README.md).
