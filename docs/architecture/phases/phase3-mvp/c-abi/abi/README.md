# ABI artifact (R198-05)

Status: **PROPOSED. Not frozen.** Owner: TV3 (P3C-01A).

**What this is.** The ABI JSON is output of the `solc` compiler. Its input is `declarations/*.sol`: files **written by
hand** from [CONTRACTS.md](../CONTRACTS.md) that declare functions, events and errors and contain **no function body**.
So the encoding, selectors and inherited items come from the compiler and the pinned OpenZeppelin release, and the set
of declared items is a hand-made reading of the document. It is not the ABI of any implementation: no contract exists,
no bytecode is built and nothing is deployed.

## Files

| File | Content |
|---|---|
| [ComputeToken.abi.json](ComputeToken.abi.json), [GPURegistry.abi.json](GPURegistry.abi.json), [JobEscrow.abi.json](JobEscrow.abi.json), [ResultAnchor.abi.json](ResultAnchor.abi.json) | canonical ABI JSON, one line each |
| [signatures.json](signatures.json) | for every function, event and error: canonical signature, selector or `topic0`, parameter and return shapes with tuple order and `indexed`, and where it is declared (`declared`, an OpenZeppelin contract or a library); constructor parameters; role IDs; enum values; `abiSha256` per contract |
| [pin.json](pin.json) | proposed compiler, settings and OpenZeppelin release |
| `declarations/` | the compiler input |
| [tools/build_abi.mjs](tools/build_abi.mjs) | documentation tool that writes or checks the files above |

## Pinned versions

[new], a TV3 proposal. No decision selects them; the final pin is made with the build (C-TOKEN).

| Item | Proposed | Note |
|---|---|---|
| `solc` | `0.8.34+commit.80d5c536` | EVM version `cancun`, optimizer on with 200 runs, no `viaIR`, metadata hash `ipfs` |
| `@openzeppelin/contracts` | `5.6.1` (commit `5fd1781`) | carried the npm tag `latest` when this was written; `5.7.0` (tag `dev`) was also compiled and gave byte-identical ABI files |

## Reproduce

From the repository root, in a POSIX shell. Nothing is installed into the repository. The package download needs the
network once.

```sh
ABI="$PWD/docs/architecture/phases/phase3-mvp/c-abi/abi"
WORK="$(mktemp -d)"
cp "$ABI/tools/build_abi.mjs" "$WORK/"
(cd "$WORK" && npm install --no-save solc@0.8.34 @openzeppelin/contracts@5.6.1 ethers@6.17.0 @noble/hashes@2.5.0)
node "$WORK/build_abi.mjs" "$ABI" check    # must report filesDifferent=0
```

Use `write` instead of `check` after changing a declaration. On Windows with Git Bash pass `"$(cygpath -m "$ABI")"`.
The tool refuses a compiler or library version other than the pinned one. It computes every selector and topic with
`@noble/hashes`, compares it with ethers, and requires the same value to appear in the compiler's syntax tree.

## Canonical serialization and hash

`<Contract>.abi.json` is the ABI array of the compiler with:

1. every `internalType` member removed;
2. object members sorted by name, no whitespace, no trailing newline;
3. array entries ordered by `type`, a space and the canonical signature, compared as plain strings. Parameter order
   inside an entry is never changed.

`abiSha256` in the deployment manifest is the SHA-256 of those bytes.

Solidity leaves the constructor of a declaration-only (abstract) contract out of the ABI, so constructor parameters are
listed in `signatures.json`, taken from the compiler's syntax tree, and are not part of the hash.

## Reading a record that does not exist

None of these reverts. [new]

| Call | Unknown or unused ID returns | How to recognise it |
|---|---|---|
| `getEscrow(escrowId)` | a tuple with `state = 0` (`NONE`) and every other field zero | `state == 0` |
| `getProvider(ref)` | `(address(0), 0, false)` | `version == 0`; a registered record starts at version 1 and never goes back |
| `getAnchor(anchorId)` | `(bytes32(0), 0)` | `commitment == 0`; `publish` refuses a zero commitment |
| `actionDigestOf(id)` | `bytes32(0)` | zero means unused |
| `isClaimMinted(claimId)` | `false` | |
| `isRetiredQuoteSigner(account)` | `false` | |
| `mintedInEpoch(epoch)` | `0` | |

## Version and identity getters

| Getter | Contract | Returns |
|---|---|---|
| `deploymentId()` | all four | the immutable deployment identity |
| `supportedSchemeVersion()` | `ResultAnchor` | the commitment scheme it accepts (`1`) [new] |
| `eip712Domain()` | `JobEscrow` | ERC-5267 domain, inherited from OpenZeppelin `EIP712` |
| `quoteTypeHash()` | `JobEscrow` | the `Quote` type hash [new] |
| `token()`, `registry()`, `maxQuoteTtl()` | `JobEscrow` | immutable bindings [new] |
| `cap()`, `decimals()`, `claimAmount()`, `dailyCap()` | `ComputeToken` | immutable configuration; `claimAmount` and `dailyCap` [new] |
| `defaultAdmin()`, `defaultAdminDelay()` | all four | inherited admin rules |
| `fundingPaused()` | `JobEscrow` | pause state [new] |

## Choices made in the declarations

These are not fixed by `CONTRACTS.md` before this artifact and are all [new]:

- constructor parameter order (`signatures.json`);
- public getters for the role constants, and the getters marked [new] above;
- the field order of the `Escrow` tuple: `state, payer, payee, amount, expiresAt, providerRef, providerVersion`;
- every custom error of the project takes no parameter, so its selector depends on its name only;
- `SafeERC20FailedOperation(address)` is declared so that it is in the `JobEscrow` ABI.

## Limits

- A revert raised inside the token or the registry reaches the caller with that contract's error, so a consumer decodes
  a failed `fund` with the `JobEscrow` and `ComputeToken` ABIs.
- Inherited items are listed because the declarations inherit them. An implementation that overrides or adds anything
  changes the ABI and its hash, and this artifact must then be regenerated and reviewed again.
- No behaviour is shown or tested here.
