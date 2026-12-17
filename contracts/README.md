# Contracts (C-TOKEN, C-ANCHOR, C-ESCROW)

`ComputeToken` and `GPURegistry`, written against the C-ABI interface of
[PR #198](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198), which is **PROPOSED and not frozen**.
Authorized scope: C01B (Foundry scaffold), C02A (`ComputeToken`), C03B (`GPURegistry`), under
[DEC-P3-G3-CTOKEN-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7592967150).

`ResultAnchor` (C-ANCHOR, legacy C03D) is written against the same interface at
`fda5047c311d6fe30d6fd130f45959d771e5baa4`, under the scoped preparation of
[DEC-P3-PARALLEL-EXECUTION-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7657516984).

`JobEscrow` (C-ESCROW slice 1, legacy C02C, C02D and C04B) is written against C-ABI frozen at
`26240d0b366cf02d55961deaed22a7b107434d14`, under
[DEC-P3-CESCROW-SLICE1-G3-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/issues/189#issuecomment-7673080209).

Nothing here is deployed. The tests run in Foundry's in-memory EVM. This is not an ABI acceptance, not a runtime
acceptance and not a release.

## Build and test

Needs Foundry v1.10.1 ([foundry-toolchain.txt](foundry-toolchain.txt)) and Node 24 with npm. The first build downloads
`solc` 0.8.34.

```sh
cd contracts
npm ci                      # OpenZeppelin, from package-lock.json
forge build
forge test                  # unit, fuzz, invariant, golden vectors, executed digest mutations
node tools/check_abi.mjs    # after forge build: ABI hash, ABI bytes, constructor, compiler, settings, OpenZeppelin
node tools/check_digests.mjs # recomputes every action digest vector from its raw inputs
forge fmt --check
```

## CI

Job `contracts-foundry` ("Contracts Foundry build, tests, ABI and digest checks") of
`.github/workflows/ci-cd.yml` installs the Foundry release of `foundry-toolchain.txt` (archive SHA-256 and commit are
checked) and Node 24, then runs in this directory:

```sh
npm ci
npm audit --package-lock-only
forge fmt --check
forge build
forge test
node tools/check_abi.mjs
node tools/check_digests.mjs
```

It runs in every Full CI run, and the required technical quality gate fails unless it succeeds. Draft Fast CI skips it;
a push that changes `contracts/` or `.github/` is never routed to Fast CI.

## Layout

| Path | Content |
|---|---|
| `src/ComputeToken.sol` | capped ERC-20 test credit; the only mint is `mintClaim` |
| `src/GPURegistry.sol` | provider wallet records with a version that only increases |
| `src/ResultAnchor.sol` | write-once record of result commitments; it does not verify them |
| `src/JobEscrow.sol` | escrow of job payments: `fund`, `bind`, `settle`, `reclaimExpired`, funding pause |
| `src/ActionDigest.sol` | domain constant of the action digest |
| `test/ComputeToken.t.sol`, `test/GPURegistry.t.sol` | unit, fuzz and negative authorization tests |
| `test/ResultAnchor.t.sol` | unit, fuzz and negative tests of `ResultAnchor`, vector AD-008 and its executable mutations |
| `test/JobEscrow.t.sol` | unit, fuzz and negative tests of `JobEscrow`, with hostile tokens for reentrancy and exact transfer |
| `test/JobEscrowVectors.t.sol` | `quote.json` and the `JobEscrow` cases of `action_digest.json`, through the real contract |
| `test/*.invariant.t.sol` | invariant tests (INV-01, INV-02, INV-09, INV-10, INV-14, INV-15, INV-16) |
| `test/ActionDigestVectors.t.sol` | C-ABI action digest vectors of these two contracts |
| `test/ActionDigestMutations.t.sol` | executed mutations: one input changed, real call, stored digest compared |
| `test/fixtures/mutations.json` | the one mutation input that C-ABI has no executable vector for (`claimEpoch`) |
| `test/utils/` | the few cheatcodes and assertions used; `forge-std` is not a dependency |
| `test/fixtures/c-abi/` | byte copies of C-ABI files, test input only |
| `tools/check_abi.mjs` | compares the build output with the copies |
| `tools/check_digests.mjs` | independent recomputation of the action digest vectors |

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
| `@noble/hashes` (digest checker only) | `2.5.0`, development dependency, no dependencies of its own |
| Fuzz | 512 runs |
| Invariant | 256 runs, depth 64, `fail_on_revert` |

OpenZeppelin is not vendored and is not a submodule: `package-lock.json` pins it, and `foundry.toml` remaps it into
`node_modules/`. The compiler pin is the one of C-ABI `abi/pin.json`.

## C-ABI source

Copied from commit `63f4f47aef173da65e6f85fbee548de9c01850a6` (head of the branch of PR #198 when this was written,
directory `docs/architecture/phases/phase3-mvp/c-abi/`). That branch is not merged into this one. TV1's authorization
names `f51d3b69df976c90db60d5216d1c3f23a22a8a2d`. Of the files below, only `action_digest.json` differs between the two:
commit `1a041f67e4a4877eeab8ef96e6f92a9cb3e25941` corrected vector AD-001.

All five copies were compared again, by SHA-256, with commit `1d7626a85dea9d1b3aaaedc4e71c2784588597fe` (reviewed by
TV1 in
[DEC-P3-CABI-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649)) and with
the later head `7ab0304f6a5220ae604b264def977690a6985d7b`, which changes manifest documents and vectors only. They are
identical at both.

| Copy in `test/fixtures/c-abi/` | Source file | SHA-256 |
|---|---|---|
| `ComputeToken.abi.json` | `abi/ComputeToken.abi.json` | `ab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `GPURegistry.abi.json` | `abi/GPURegistry.abi.json` | `6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |
| `signatures.json` | `abi/signatures.json` | `e0aa57d91576dccef67af226541e40019e074cf68c644a7f39199524231e23de` |
| `pin.json` | `abi/pin.json` | `d7df10decf3990e6d22501a8db22671b31fb0b04f667fb6e45e007b8327d6b6d` |
| `action_digest.json` | `vectors/action_digest.json` | `6dc510ab99e876db6e2d4d09e3254a727eac8680913c69f92c835084737bd7fc` |

`ResultAnchor.abi.json` was copied from `main` at `ed48b129a33c4ca632df453e2c730fcd2844cb38`, SHA-256
`e7489cf5f43360fef153e07c0191d026d4a4d1980c1be401a4a802a0da59f76b`. The `signatures.json`, `pin.json` and
`action_digest.json` copies above are identical to the files in git at that commit.

AD-001 to AD-005, the positive vectors of these two contracts, each go through the real function and
`actionDigestOf`. AD-001 mints at the first second of its claim epoch, with the vector's `expiresAt`.

### Negative digest cases

`tools/check_digests.mjs` recomputes preimage and digest of all 8 positive and 43 negative cases, and checks that each
negative case differs from its base in the one input it names. A negative case with a changed selector uses the selector
it records. The checker takes keccak-256 from `@noble/hashes` and does its own ABI encoding.

`test/ActionDigestMutations.t.sol` executes the changed inputs: it runs the base call and the changed call on the real
contract and requires the stored digest to differ and to equal the checked value. Nothing is expected to revert.

| Changed input | Executed cases |
|---|---|
| `deploymentId` (second instance) | AD-N004, N009, N015, N020, N026 |
| target (instance at another address) | AD-N005, N010, N016, N021, N027 |
| selector (`updateProvider` against `reactivateProvider`, same arguments) | AD-N017, N028 |
| `recipient`, `expiresAt` | AD-N001, N003 |
| `claimEpoch` | AD-M001 of `test/fixtures/mutations.json`; AD-N002 cannot be minted |
| `ref` | AD-N007, N012, N018, N023 |
| `wallet` | AD-N008, N013, N024 |
| `expectedVersion` | AD-N014, N019, N025 |

AD-N006, N011 and N022 pair a selector with arguments that no function takes, so only the checker covers them.

## JobEscrow (C-ESCROW slice 1)

Copies added from commit `26240d0b366cf02d55961deaed22a7b107434d14`:

| Copy in `test/fixtures/c-abi/` | Source file | SHA-256 |
|---|---|---|
| `JobEscrow.abi.json` | `abi/JobEscrow.abi.json` | `3dd77bd5b1f3d65c11f0f8a641ea2d453d12540b6d3a9eff809f714654902660` |
| `quote.json` | `vectors/quote.json` | `8c2b8cc641c49674117cebc8b09a7b6eb46188bbec7088383d120a63cedf61cd` |

`abiSha256` is `0x3dd77bd5b1f3d65c11f0f8a641ea2d453d12540b6d3a9eff809f714654902660`, the SHA-256 of the copy.
`signatures.json` above already lists `JobEscrow`.

Constructor, in this order:
`JobEscrow(address token_, address registry_, bytes32 deploymentId_, uint64 maxQuoteTtl_, uint48 initialAdminDelay, address initialGovernance)`.
A zero `token_`, `registry_`, `deploymentId_` or `maxQuoteTtl_` reverts with `ZeroValue`; a zero governance account is
refused by the library. No value of `MAX_QUOTE_TTL` or of the admin delay is chosen here.

| Role | ID |
|---|---|
| `QUOTE_SIGNER_ROLE` | `0x5ad4c58af6038875a8389a5a539d5aa4662d7168cd0c214c7c203da21c0a0d4f` |
| `BINDER_ROLE` | `0xc7fb4d86ae6684d33d924529843f233a4fb7219ed34aa8553fa9217fa1baff1f` |
| `SETTLEMENT_ROLE` | `0x300f9ae985dc711960f7a4d1dd013f9c19ecf40bff149522ab7523b2187a3846` |
| `PAUSER_ROLE` | `0x65d7a28e3265b37a6474929f336521b332c1681b933f6cb9f3376673440d862a` |

`pauseFunding` and `resumeFunding` are idempotent for their role: without a change of state they succeed and emit
nothing. The pause blocks `fund` and `bind` only.

### Order of checks

A call that reverts changes no state, balance or action digest. CONTRACTS.md section 10.2 fixes the order of `bind` and
`settle` up to the unused action ID, and UNITS_AND_AMOUNT.md section 6 puts expiry before the remaining lifetime. The
rest of the order below is a choice of this implementation, not part of the interface:

| Function | Order |
|---|---|
| `fund` | caller is `payer`, pause, non-zero `escrowId` and `amount`, unused `escrowId`, signature, `deploymentId`, provider, expiry, lifetime, transfer |
| `bind` | role, action ID, pause, state, expiry, provider |
| `reclaimExpired` | caller is the stored `payer`, state, expiry. An unused `escrowId` therefore gives `PayerMismatch` |
| `settle` | role, action ID, state, decision |

`fund`, `bind`, `reclaimExpired` and `settle` are `nonReentrant`.

The signature is checked before `deploymentId` because vector Q-009 expects `InvalidQuoteSignature`.

`fund` requires that the contract's balance grows by exactly `amount`. The exits use `SafeERC20` only.

### Not executed

AD-N032 and AD-N037 pair a selector with arguments that no function takes; only `tools/check_digests.mjs` covers them.
Q-010 to Q-013 change the signing domain, which a deployed contract cannot: the test signer signs the vector's digest
for the changed domain and the contract refuses it.

The invariant tests of `JobEscrow` (INV-03 to 08, 10 to 13, 15 to 17) are C04C and are not written. INV here is covered
by unit, negative and fuzz tests only.

## Handoff to A02C

### ABI

| Contract | Committed callable ABI | Build artifact after `forge build` | `abiSha256` |
|---|---|---|---|
| `ComputeToken` | `test/fixtures/c-abi/ComputeToken.abi.json` | `out/ComputeToken.sol/ComputeToken.json` | `0xab6af90f7170a2fe26a966f828351ff7d5c5d6ac95e058ce62518e80caad79c1` |
| `GPURegistry` | `test/fixtures/c-abi/GPURegistry.abi.json` | `out/GPURegistry.sol/GPURegistry.json` | `0x6fd013c232a0aeb37ebb3deaaff93e68c63b6d6e319d72a163c9f88047c7d64d` |
| `ResultAnchor` | `test/fixtures/c-abi/ResultAnchor.abi.json` | `out/ResultAnchor.sol/ResultAnchor.json` | `0xe7489cf5f43360fef153e07c0191d026d4a4d1980c1be401a4a802a0da59f76b` |

`abiSha256` is the SHA-256 of the callable ABI: functions, events and errors only, in the canonical form of C-ABI
`abi/README.md` (R198-06). The constructor is left out and checked separately; no contract has `receive` or
`fallback`. `tools/check_abi.mjs` derives it from the build artifact and requires the committed file byte for byte.
`out/` is not committed.

### Constructors

In this order:

- `ComputeToken(string name_, string symbol_, uint8 decimals_, uint256 cap_, uint256 claimAmount_, uint256 dailyCap_, bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)`
- `GPURegistry(bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)`
- `ResultAnchor(bytes32 deploymentId_, uint48 initialAdminDelay, address initialGovernance)`

`cap_`, `claimAmount_`, `dailyCap_`, `deploymentId_` and `initialGovernance` must not be zero. No release value is
chosen here; every number in the tests is a test value.

The chain does not check `claimAmount <= dailyCap <= cap`. Manifest and pre-deployment validation must check it before
any deployment.

### Role IDs

| Role | Contract | ID |
|---|---|---|
| `DEFAULT_ADMIN_ROLE` | all three | `0x0000000000000000000000000000000000000000000000000000000000000000` |
| `FAUCET_MINTER_ROLE` | `ComputeToken` | `0x74f09bd271cfb0c08815be5204c329997e7c420150ac3c8ef27d76f60000f244` |
| `REGISTRAR_ROLE` | `GPURegistry` | `0xedcc084d3dcd65a1f7f23c65c46722faca6953d28e43150a467cf43e5c309238` |
| `ANCHOR_PUBLISHER_ROLE` | `ResultAnchor` | `0x3fee884d6b2b039e84d491382c1255be620db85c5c2126dca90926cee60ba01b` |

No constructor grants a service role. Governance grants it afterwards.

### Bytecode

Keccak-256, from the pinned build:

| Contract | Creation bytecode, without constructor arguments | Deployed bytecode template, immutables zeroed |
|---|---|---|
| `ComputeToken` | `0x7b5bd5789137e1ab7ce45cd9fc464514c45ae4a209b2a4e57005ba9d968b1729` (7840 bytes) | `0x1755516cb5db1be8ab824603665e83a2b956006a8b251e5e54462f2fcd191391` (6432 bytes) |
| `GPURegistry` | `0x16d7a9aa17f7adbfb6f9daa9691aa2bf55765cbe3fb4de8f3111d6006a7eea60` (6810 bytes) | `0xd3ca67577fb2fbbf87ffafba7ca01c6024a8adab1a6e57d52852166eb35a056c` (6216 bytes) |
| `ResultAnchor` | `0x7452a5a67f1e76dfa1953aba7eca3f1b8410dda4cc4cab785f6679a33db53cc7` (4708 bytes) | `0x0eed02294d76207e82c406c7784a782616e80157afdb3cc04ef22812eaf1e676` (4135 bytes) |

```sh
cast keccak "$(forge inspect ComputeToken bytecode)"
cast keccak "$(forge inspect ComputeToken deployedBytecode)"
cast keccak "$(forge inspect GPURegistry bytecode)"
cast keccak "$(forge inspect GPURegistry deployedBytecode)"
cast keccak "$(forge inspect ResultAnchor bytecode)"
cast keccak "$(forge inspect ResultAnchor deployedBytecode)"
```

The metadata hash covers the source text and the compiler settings, so any change of a source file, a comment included,
changes the values of the contracts that use it.

**The template hash is not the hash of deployed code.** The constructor writes immutables into the runtime code, so
`runtimeBytecodeKeccak256` of the deployment manifest depends on the constructor values:

- `ComputeToken`: `cap_`, `decimals_`, `claimAmount_`, `dailyCap_`, `deploymentId_`;
- `GPURegistry`: `deploymentId_`;
- `ResultAnchor`: `deploymentId_`.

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

## Decided by TV1 in DEC-P3-CABI-04

The C-ABI documents did not settle these.
[DEC-P3-CABI-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/198#issuecomment-7607125649) does:

1. The `ComputeToken` constructor refuses a zero `claimAmount_` or `dailyCap_`: yes.
2. The chain enforces `claimAmount <= dailyCap <= cap`: no. Manifest and pre-deployment validation must check it.
3. `deactivateProvider` keeps the stored wallet: yes.

## Not done

- `JobEscrow` invariant tests (C04C).
- Commitment V1 module (C03C), anchor relayer, salt storage and the database side of anchoring. `ResultAnchor` computes
  no commitment.
- Faucet workflow and persistence (C02B): eligibility, cooldown, reservations.
- Wallet adapter.
- Any deployment, deployment script or manifest; no Anvil or Sepolia run; no check against deployed code.
- Production parameters, keys, governance account and activation.
- The manifest and pre-deployment check of `claimAmount <= dailyCap <= cap`: C-ABI (#198, `7ab0304`) requires it;
  nothing in this directory runs it.
