# Contracts (C-TOKEN)

`ComputeToken` and `GPURegistry`, written against the C-ABI interface of
[PR #198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198), which is **PROPOSED and not frozen**.
Authorized scope: C01B (Foundry scaffold), C02A (`ComputeToken`), C03B (`GPURegistry`), under
[DEC-P3-G3-CTOKEN-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7592967150).

Nothing here is deployed. The tests run in Foundry's in-memory EVM. This is not an ABI acceptance, not a runtime
acceptance and not a release.

## Build and test

Needs Foundry v1.10.1 ([foundry-toolchain.txt](foundry-toolchain.txt)) and Node 24 with npm. The first build downloads
`solc` 0.8.34.

```sh
cd contracts
npm ci                      # OpenZeppelin, from package-lock.json
forge build
forge test                  # unit, fuzz, invariant, golden vectors
node tools/check_abi.mjs    # after forge build: ABI hash, ABI bytes, constructor, compiler, settings, OpenZeppelin
forge fmt --check
```

No CI job runs these commands yet.

## Layout

| Path | Content |
|---|---|
| `src/ComputeToken.sol` | capped ERC-20 test credit; the only mint is `mintClaim` |
| `src/GPURegistry.sol` | provider wallet records with a version that only increases |
| `src/ActionDigest.sol` | domain constant of the action digest |
| `test/ComputeToken.t.sol`, `test/GPURegistry.t.sol` | unit, fuzz and negative authorization tests |
| `test/*.invariant.t.sol` | invariant tests (INV-01, INV-02, INV-14, INV-15) |
| `test/ActionDigestVectors.t.sol` | C-ABI action digest vectors of these two contracts |
| `test/utils/` | the few cheatcodes and assertions used; `forge-std` is not a dependency |
| `test/fixtures/c-abi/` | byte copies of C-ABI files, test input only |
| `tools/check_abi.mjs` | compares the build output with the copies |

Contracts that exist only under `test/` (the test contracts and the invariant handlers) serve the tests only.

## Pins

| Item | Value |
|---|---|
| Foundry | v1.10.1, commit `7c15a1dd0ca75f2b4d6d7961ac55aacbe5cf6378` |
| `solc` | `0.8.34+commit.80d5c536` |
| EVM version | `cancun` |
| Optimizer | enabled, 200 runs |
| `viaIR` | off |
| Metadata hash | `ipfs` |
| `@openzeppelin/contracts` | `5.6.1`, git commit `5fd1781b1454fd1ef8e722282f86f9293cacf256` |
| npm integrity | `sha512-Ly6SlsVJ3mj+b18W3R8gNufB7dTICT105fJhodGAGgyC2oqnBAhqSiNDJ8V8DLY05cCz81GLI0CU5vNYA1EC/w==` |
| Fuzz | 512 runs |
| Invariant | 256 runs, depth 64, `fail_on_revert` |

OpenZeppelin is not vendored and is not a submodule: `package-lock.json` pins it, and `foundry.toml` remaps it into
`node_modules/`. The compiler pin is the one of C-ABI `abi/pin.json`.

## C-ABI source

Copied from commit `63f4f47aef173da65e6f85fbee548de9c01850a6` (head of the branch of PR #198 when this was written,
directory `docs/architecture/phases/phase3-mvp/c-abi/`). That branch is not merged into this one. TV1's authorization
names `f51d3b69df976c90db60d5216d1c3f23a22a8a2d`. Of the files below, only `action_digest.json` differs between the two:
commit `1a041f67e4a4877eeab8ef96e6f92a9cb3e25941` corrected vector AD-001.

| Copy in `test/fixtures/c-abi/` | Source file | SHA-256 |
|---|---|---|
| `ComputeToken.abi.json` | `abi/ComputeToken.abi.json` | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `GPURegistry.abi.json` | `abi/GPURegistry.abi.json` | `6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |
| `signatures.json` | `abi/signatures.json` | `e0aa57d91576dccef67af226541e40019e074cf68c644a7f39199524231e23de` |
| `pin.json` | `abi/pin.json` | `d7df10decf3990e6d22501a8db22671b31fb0b04f667fb6e45e007b8327d6b6d` |
| `action_digest.json` | `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` |

AD-001 to AD-005, the positive vectors of these two contracts, each go through the real function and
`actionDigestOf`. AD-001 mints at the first second of its claim epoch, with the vector's `expiresAt`.

## Handoff to A02C

### ABI

| Contract | Committed callable ABI | Build artifact after `forge build` | `abiSha256` |
|---|---|---|---|
| `ComputeToken` | `test/fixtures/c-abi/ComputeToken.abi.json` | `out/ComputeToken.sol/ComputeToken.json` | `0xab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `GPURegistry` | `test/fixtures/c-abi/GPURegistry.abi.json` | `out/GPURegistry.sol/GPURegistry.json` | `0x6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |

`abiSha256` is the SHA-256 of the callable ABI: functions, events and errors only, in the canonical form of C-ABI
`abi/README.md` (R198-06). The constructor is left out and checked separately; neither contract has `receive` or
`fallback`. `tools/check_abi.mjs` derives it from the build artifact and requires the committed file byte for byte.
`out/` is not committed.

### Constructors

In this order:

- `ComputeToken(string name_, string symbol_, uint8 decimals_, uint256 cap_, uint256 claimAmount_, uint256 dailyCap_, bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)`
- `GPURegistry(bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)`

`cap_`, `claimAmount_`, `dailyCap_`, `deploymentId_` and `initialGovernance` must not be zero. No release value is
chosen here; every number in the tests is a test value.

### Role IDs

| Role | Contract | ID |
|---|---|---|
| `DEFAULT_ADMIN_ROLE` | both | `0x0000000000000000000000000000000000000000000000000000000000000000` |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | `0x74f09bd271cfb0c08815be5204c329997e7c420150ac3c8ef27d76f60000f244` |
| `REGISTRAR_ROLE` | `GPURegistry` | `0xedcc084d3dcd65a1f7f23c65c46722faca6953d28e43150a467cf43e5c309238` |

Neither constructor grants a service role. Governance grants it afterwards.

### Bytecode

Keccak-256, from the pinned build:

| Contract | Creation bytecode, without constructor arguments | Deployed bytecode template, immutables zeroed |
|---|---|---|
| `ComputeToken` | `0x7b5bd5789137e1ab7ce45cd9fc464514c45ae4a209b2a4e57005ba9d968b1729` (7840 bytes) | `0x1755516cb5db1be8ab824603665e83a2b956006a8b251e5e54462f2fcd191391` (6432 bytes) |
| `GPURegistry` | `0x16d7a9aa17f7adbfb6f9daa9691aa2bf55765cbe3fb4de8f3111d6006a7eea60` (6810 bytes) | `0xd3ca67577fb2fbbf87ffafba7ca01c6024a8adab1a6e57d52852166eb35a056c` (6216 bytes) |

```sh
cast keccak "$(forge inspect ComputeToken bytecode)"
cast keccak "$(forge inspect ComputeToken deployedBytecode)"
cast keccak "$(forge inspect GPURegistry bytecode)"
cast keccak "$(forge inspect GPURegistry deployedBytecode)"
```

The metadata hash covers the source text and the compiler settings, so any change of a source file, a comment included,
changes all four values.

**The template hash is not the hash of deployed code.** The constructor writes immutables into the runtime code, so
`runtimeBytecodeKeccak256` of the deployment manifest depends on the constructor values:

- `ComputeToken`: `cap_`, `decimals_`, `claimAmount_`, `dailyCap_`, `deploymentId_`;
- `GPURegistry`: `deploymentId_`.

To compute it for a set of values without a chain, save this as `test/tmp/CodeHash.t.sol` (do not commit it), put the
values in, run `forge test --match-path test/tmp/CodeHash.t.sol -vvvv` and read the two `CodeHash` events:

```solidity
// SPDX-License-Identifier: UNLICENSED
pragma solidity 0.8.34;

import {ComputeToken} from "../../src/ComputeToken.sol";
import {GPURegistry} from "../../src/GPURegistry.sol";

contract CodeHashTest {
    event CodeHash(string name, bytes32 runtimeKeccak256);

    function test_print() public {
        // Replace with the constructor values of the deployment to check.
        bytes32 id = keccak256("example");
        address governance = address(0xA11CE);
        ComputeToken token = new ComputeToken("Example", "EX", 18, 1000e18, 100e18, 300e18, id, 1 days, governance);
        GPURegistry registry = new GPURegistry(id, 1 days, governance);
        emit CodeHash("ComputeToken", address(token).codehash);
        emit CodeHash("GPURegistry", address(registry).codehash);
    }
}
```

For a deployed contract the same value is `cast keccak "$(cast code <address> --rpc-url <url>)"`. That has not been run:
nothing is deployed.

## Choices that the C-ABI documents do not make

Open questions for TV1, not approved:

1. The `ComputeToken` constructor reverts with `ZeroValue` when `claimAmount_` or `dailyCap_` is zero.
2. The chain does not enforce `claimAmount <= dailyCap <= cap`.
3. `deactivateProvider` keeps the stored wallet.

## Not done

- `JobEscrow` and `ResultAnchor`.
- Faucet workflow and persistence (C02B): eligibility, cooldown, reservations.
- Wallet adapter.
- Any deployment, deployment script or manifest; no Anvil or Sepolia run; no check against deployed code.
- Production parameters, keys, governance account and activation.
- A CI job for Foundry.
