# Deployment manifest: semantic rules (R198-01)

Status: **PROPOSED. Not frozen.** Owner: TV3 for the schema, these rules and the vectors. The runtime validator belongs
to A-RPC (TV1) and is not written. Nothing here approves a deployment or a parameter value.

[manifest.schema.json](manifest.schema.json) checks structure. This document lists what a consumer must check in
addition. [vectors/tools/validate_manifest.py](vectors/tools/validate_manifest.py) is a reference implementation of the
offline rules, a documentation tool only.

## 1. Fixture and release

| | Fixture | Release |
|---|---|---|
| `manifestKind` | `fixture` | `release` |
| Values | disposable samples, isolated tests only | approved values only. None exists, so [vectors/manifest_release_template.json](vectors/manifest_release_template.json) says `PENDING_PARAMS` |
| Runtime readiness | **never** | only after every offline rule of section 3 and every chain check of section 5 passes |

A release is refused while any value is `PENDING_PARAMS`, and while any address or 32-byte value consists of one byte
repeated, which is how the samples are written. Passing the offline rules is not readiness.

The sample is [vectors/manifest_fixture_anvil.json](vectors/manifest_fixture_anvil.json). Its numbers are test values:
the daily cap, `maxQuoteTtlSeconds` and `adminDelaySeconds` in it are **not** candidates.

## 2. Chains

| `environment` | `chainId` | `governance.kind` |
|---|---|---|
| `anvil` | `31337` (the default local Anvil chain) [new] | `eoa`, disposable |
| `sepolia` | `11155111` | `multisig`, threshold 2 of 3 distinct owners; `approval` required |

Every other chain ID is refused, mainnet included.

## 3. Offline rules

The checks run in the order of the stages; a failing stage stops the later ones, and within stage 6 every failure is
reported. The codes are labels of this reference, not an API contract.

| Stage | Code | Rule |
|---|---|---|
| 1 | `E_PENDING_PARAMS` | no value is `PENDING_PARAMS` |
| 2 | `E_MISSING_IMMUTABLE` | every constructor parameter of section 4 is present, and the backend cooldown |
| 3 | `E_AMOUNT_NOT_CANONICAL` | each amount is a string matching `[1-9][0-9]*`: no number type, sign, leading zero or exponent |
| 3 | `E_AMOUNT_UINT256_OVERFLOW` | each amount is at most `2^256 - 1` |
| 4 | `E_CHAIN_NOT_ALLOWED` | `chainId` is in the allowlist |
| 4 | `E_CHAIN_ENVIRONMENT_MISMATCH` | `chainId` is the one of `environment` |
| 5 | `E_SCHEMA` | the manifest matches the schema |
| 6 | `E_FIXTURE_NOT_RELEASE` | a release check gets a release manifest |
| 6 | `E_PLACEHOLDER_VALUE` | a release has no sample address or hash |
| 6 | `E_CONTRACT_ADDRESS_DUPLICATE` | the four contract addresses differ |
| 6 | `E_ROLE_MISSING`, `E_ROLE_DUPLICATE`, `E_ROLE_UNEXPECTED` | `roles` is exactly the matrix of section 3.1, each row once |
| 6 | `E_ROLE_HOLDER_REUSED` | the seven service holders differ from each other and from governance |
| 6 | `E_DEPLOYER_HOLDS_ROLE` | the deployer holds no role and is not governance |
| 6 | `E_HOLDER_IS_CONTRACT` | no holder is one of the four contracts |
| 6 | `E_ADMIN_MISMATCH` | the admin of each contract is `governance.address` |
| 6 | `E_HOLDER_KIND` | service holders are `eoa`; admin entries have `governance.kind` |
| 6 | `E_LANE_MISSING`, `E_LANE_REUSED`, `E_LANE_NOT_ALLOWED` | each sending role has its own lane; the quote signer and governance have none |
| 6 | `E_GOVERNANCE_KIND`, `E_MULTISIG_CONFIG` | governance as in section 2; no multisig owner is a service holder or the deployer |
| 6 | `E_ADMIN_DELAY_ZERO` | the admin delay is positive [new] |
| 6 | `E_ZERO_PARAMETER` | `maxQuoteTtlSeconds` and the backend cooldown are positive |
| 6 | `E_UINT_RANGE` | admin delay fits `uint48`, `maxQuoteTtlSeconds` fits `uint64`, `decimals` fits `uint8` |
| 6 | `E_AMOUNT_COHERENCE` | claim amount <= daily cap <= supply cap |
| 6 | `E_TOKEN_BINDING`, `E_REGISTRY_BINDING` | the escrow's `token_` and `registry_` are the addresses of this manifest |
| 6 | `E_DEPLOYMENT_ID` | registry, escrow and anchor carry the manifest's `deploymentId`; so does the token unless `reused`, in which case it carries an earlier one and `previousDeploymentId` is set; `previousDeploymentId` differs from `deploymentId` |
| 6 | `E_ANCHOR_BINDING` | `commitment.anchorContract` is the `ResultAnchor` address and `commitment.deploymentId` the manifest's |
| 6 | `E_COMMITMENT_DOMAIN`, `E_QUOTE_TYPE_HASH`, `E_EIP712_DOMAIN_SEPARATOR` | the constants of [SIGNING.md](SIGNING.md), and the separator computed from this chain ID and escrow address |
| 6 | `E_ABI_HASH` | each `abiSha256` is that of the [ABI artifact](abi/README.md): SHA-256 of the canonical callable ABI (functions, events and errors; no constructor; `receive` and `fallback` forbidden) |
| 6 | `E_BUILD_PIN` | compiler version and settings and the OpenZeppelin release and commit equal [abi/pin.json](abi/pin.json) |
| 6 | `E_RETIRED_SIGNER` | neither the current nor the outgoing quote signer is in `quoteSigners.retired` |

`E_ROLE_HOLDER_REUSED` also covers an outgoing signer that is the current signer, another service holder, governance or
the deployer.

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
| `deploymentId_` | all four | `contracts.<name>.deploymentId` |
| `initialAdminDelay` | all four | `governance.adminDelaySeconds` |
| `initialGovernance` | all four | `governance.address` |

Not constructor parameters:

- **Faucet cooldown** (`config.faucet.backendCooldownSeconds`) is a backend rule. DEC-P3-CABI-01 (OPEN-4) keeps it off
  chain, so no getter exists for it.
- **A claim lifetime bound** (`expiresAt <= block.timestamp + n` at mint) is not adopted. If it is, it becomes a
  constructor parameter, a manifest field and a getter.
- `JobEscrow` fixes its EIP-712 name and version in code.

ABI serialization and hashing: [abi/README.md](abi/README.md). `abiSha256` covers the callable ABI only, so it is the
same for the declarations and for a matching build; the constructor of a build artifact is compared separately with the
parameter types, names and order pinned in `abi/signatures.json`. Compiler settings recorded in `build.compiler`: version
with commit, EVM version, optimizer, `viaIR` and metadata hash type, with the source commit and dependency commits.

## 5. Chain checks (runtime, A-RPC)

Run at a finalized block against the pinned RPC. The reference validator compares them only with a **synthetic**
observation in the vectors; nothing has been read from a chain.

| Code | Check |
|---|---|
| `E_OBSERVED_CHAIN_ID` | `eth_chainId` equals `chainId` |
| `E_OBSERVED_CODE_HASH` | Keccak-256 of the code at each address equals `runtimeBytecodeKeccak256` |
| `E_OBSERVED_GETTER` | every immutable getter equals the manifest: `deploymentId`, `defaultAdmin`, `defaultAdminDelay` on all four; `name`, `symbol`, `decimals`, `cap`, `claimAmount`, `dailyCap`; `token`, `registry`, `maxQuoteTtl`, `quoteTypeHash` and the separator derived from `eip712Domain()`; `supportedSchemeVersion` |
| `E_OBSERVED_ROLE_MEMBERSHIP` | the members of every role are exactly the expected ones, no extra grant |
| `E_DEPLOYER_HOLDS_ROLE` | the deployer is a member of no role |

`AccessControl` cannot list the members of a role. The consumer replays `RoleGranted` and `RoleRevoked` of each contract
from its `deployBlock`, then confirms the result with `hasRole`.

Also required and not covered by the reference: the deployment transaction exists, was sent by the deployer and created
that address at that block; the runtime code corresponds to a build of `sourceCommit`; the callable ABI of that build has
the recorded `abiSha256` and its constructor equals the pinned one; on Sepolia the multisig's code
hash, threshold and owners match `governance.multisig`, and the approval reference is checked by a person.

## 6. Vectors

[vectors/manifest_negative.json](vectors/manifest_negative.json): 65 cases, 60 negative and 5 positive. Each negative
case breaks one rule and expects exactly its code. Run: [vectors/README.md](vectors/README.md).
