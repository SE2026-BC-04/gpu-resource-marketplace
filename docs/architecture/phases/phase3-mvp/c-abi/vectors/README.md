# Vectors: how to reproduce them

Status: **PROPOSED**, like the documents they follow. What each case is: [SIGNING.md](../SIGNING.md) section 6.

| File | Cases |
|---|---|
| `quote.json` | 22 signature, 5 stateful |
| `siwe.json` | 13 signature, 6 stateful |
| `anchor.json` | 20 |
| `action_digest.json` | 8 positive, 43 negative |
| `manifest_negative.json` | 87 (79 negative, 8 positive), see the last section |

The checker also requires every positive `mintClaim` case to have `expiresAt` inside epoch `claimEpoch`, after its first second (`claimEpoch * 86400 < expiresAt < (claimEpoch + 1) * 86400`), so the case can be minted.

The two scripts in `tools/` are **documentation tools**. The application does not import them, no test or CI job runs
them, and they must not be used as runtime code. They use public Anvil test keys and a fixed test seed only.

| Script | Does | Library set (pinned) |
|---|---|---|
| [tools/generate_vectors.py](tools/generate_vectors.py) | writes `quote.json`, `siwe.json`, `anchor.json`, `action_digest.json` | Python 3.13: `pycryptodome==3.23.0`, `eth-keys==0.8.0`, `eth-account==0.14.0` (second check of the EIP-712 digest), `eth-utils==6.0.0`, `rfc8785==0.1.4`, `cryptography==50.0.2` |
| [tools/verify_vectors.mjs](tools/verify_vectors.mjs) | recomputes every value independently and compares; also checks the selectors of `action_digest.json` against `../abi/signatures.json` | Node 24: `ethers@6.17.0`, `@noble/hashes@2.5.0`, `@noble/curves@1.2.0` |

The generator also imports `extract_signed_parts_v1` and `SIGNED_RESULT_V1_PREFIX` from `backend/src`, and reads the
ADR-004 sample (public key and signature only) for cases A-019 and A-020. If the repository helper and the vectors
disagree, generation fails.

Run from the repository root, in a POSIX shell. Nothing is installed into the repository.

```sh
VECTORS="$PWD/docs/architecture/phases/phase3-mvp/c-abi/vectors"

# 1. generate
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.13 \
  --with pycryptodome==3.23.0 --with eth-keys==0.8.0 --with eth-account==0.14.0 \
  --with eth-utils==6.0.0 --with rfc8785==0.1.4 --with cryptography==50.0.2 \
  python "$VECTORS/tools/generate_vectors.py"

# 2. check with the second library set, in a temporary directory
WORK="$(mktemp -d)"
cp "$VECTORS/tools/verify_vectors.mjs" "$WORK/"
(cd "$WORK" && npm install --no-save ethers@6.17.0 @noble/hashes@2.5.0 @noble/curves@1.2.0)
node "$WORK/verify_vectors.mjs" "$VECTORS" write   # records meta.checkedWith
node "$WORK/verify_vectors.mjs" "$VECTORS"         # must report mismatches=0

# 3. regeneration must leave no difference
git diff --exit-code -- "$VECTORS"
```

On Windows with Git Bash, pass `"$(cygpath -m "$VECTORS")"` to `node`, and use `py -3.13 -m uv` if `uv` is not on the
path. `meta.generatedWith` records the exact Python patch version, so another patch version changes that line only.

## Manifest cases

`manifest_negative.json` is hand-written data (87 cases) over `manifest_fixture_anvil.json` and the synthetic
`manifest_synthetic_anvil_verification.json`, run by
[tools/validate_manifest.py](tools/validate_manifest.py), the reference validator of
[MANIFEST_SEMANTICS.md](../MANIFEST_SEMANTICS.md). It needs no network once the two packages are present, and reads no
chain.

```sh
PYTHONDONTWRITEBYTECODE=1 uv run --no-project --python 3.13 \
  --with jsonschema==4.26.0 --with pycryptodome==3.23.0 \
  python docs/architecture/phases/phase3-mvp/c-abi/vectors/tools/validate_manifest.py   # must report mismatched=0
```

Not covered: nothing here runs Solidity, a contract, a database or a chain.
