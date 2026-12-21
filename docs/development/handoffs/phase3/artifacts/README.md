# DISPOSABLE TEST ARTIFACT: observed Anvil manifest (not a release manifest, do not promote)

Agent-assisted TV3 note, not a human review.

- **Delivery:** C-PREFLIGHT. **Decision:** DEC-P3-CACC-DISPOSITION-03 D3.
- **This is not a release manifest, not a production manifest and not an approval.** It must not be promoted, copied into
  a release, or used as a source for any Sepolia or production value. `PENDING_PARAMS` stays in force for any real manifest.
- It is a REAL observation of a throwaway local Anvil (chain 31337): addresses, code hashes, role holders and
  governance state were read back from the node by the repository's own producer. It replaces the synthetic
  placeholder as evidence only; it is `manifestClass` `anvil-verification`, which the C-ABI rules never treat as release-ready.
- Keys: only Anvil's well-known public dev accounts (the public test mnemonic named in the Anvil command below). No key,
  mnemonic or secret is stored in any file here. These accounts are never production material.

## Acceptance scope (TV1, D3 item 10)

Per [DEC-P3-TV3-CUSTODY-SBOM-READER-04](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/338#issuecomment-7915193004) (section "D3", item 10), TV1 accepted these files as a **D3 observed-deployment TEST artifact only** (Anvil chain
31337, `releaseReady=false`).

- It is **not** the final D2 or release manifest, and must not be promoted to one.
- It is **not** custody acceptance and **not** release acceptance. Custody item 9 (Sepolia, release manifest class, real
  keys, live grant/rotation/deploy/activation) stays HOLD.
- The original Anvil node is gone, so no live revalidation is claimed; the validation result below was taken while the node ran.
- Immutable storage: the manifest, evidence and ledger are kept byte-exact with the hashes and provenance in the table below.
  The bytes of these three files were not changed by this note.
- Scoped `-text` rule: `.gitattributes` in this directory sets `-text` for the hash-bound bytes, so no checkout, autocrlf or
  eol conversion can alter them. Do not remove or widen it; any change to a file here changes its hash and needs a new run
  and a new revision.
- Negative controls are reported in the validation section below.

| Item | Value |
|---|---|
| Produced (UTC) | 2026-12-21T11:27:11Z (manifest `createdAt`) |
| Source commit (producer `git rev-parse HEAD`, equals manifest `sourceCommit`) | `250170ada1bf5dc83fc7f51c8fcfe73965653231` |
| Node client | `anvil/v1.10.1` (commit 7c15a1dd), forge 1.10.1, Node v24.21.0 |
| Pinned compiler / OpenZeppelin | solc 0.8.34+commit.80d5c536 / 5.6.1 |
| deploymentId | `0x93048ad177ba0a7c7e19f69ac21d18edb93a372971252dd55b071aabcb188f5d` |
| Manifest file SHA-256 | `427d07f2f2d079c2f5be3ffa99f693477a64f8866160b333976a671fb8b4a2d2` |
| Manifest JCS SHA-256 (validator) | `a3bf8596ddc6796db8ed75c1f5642ca883d190e774129e1fcda98936917df68a` |
| Evidence file SHA-256 | `f13ad94ffc369407832a56a49a2e6c4ca2b24cf5433321c5147deac5d85e2837` |
| Ledger SHA-256 | `4e775497fc8b6550663091c9311259bed70e9f8658b1ac1b7d6d712b06d255d3` |

The JSON files are byte-exact output of the producer (hash-bound to the evidence and ledger); `.gitattributes` here sets
`-text` so a CRLF checkout cannot change the bytes. They were validated against the live node that produced them. That
node is stopped and its state is gone, so re-validation against this chain is not possible; a new run gives a new id.

## Command lines (as run, from the worktree at the commit above)

```text
# contracts/: npm ci --ignore-scripts ; forge build
anvil --host 127.0.0.1 --port 18649 --chain-id 31337 --hardfork cancun --accounts 10 --balance 10000 \
      --mnemonic "test test test test test test test test test test test junk"
node tools/produce_disposable_manifest.mjs --rpc-url http://127.0.0.1:18649 --out-dir <dir>      # from contracts/
py -3.13 -m uv run python -m gpu_marketplace.common.a_rpc_disposable_manifest --manifest <dir>/<manifest>.json \
  --evidence <dir>/<manifest>.evidence.json --ledger <dir>/deployment-ledger.jsonl \
  --rpc-url http://127.0.0.1:18649 --forge-out-dir ../contracts/out                               # from backend/
```

## Validation result (live node, before it was stopped)

Positive: `ok=true`, `compiledArtifactChecked=true`, `classification=SYNTHETIC_DISPOSABLE_NOT_REAL_NOT_PRODUCTION`,
`releaseReady=false`.

Negative controls (copies of the manifest edited; each run twice: raw, and with evidence and ledger digests recomputed
so the deeper checks are reached). Every one was refused:

| Control | raw edit | digests recomputed |
|---|---|---|
| Tampered JobEscrow address (last hex digit) | `schema_violation` (E_EIP712_DOMAIN_SEPARATOR) | `schema_violation` (same) |
| Wrong chain id (1) | `schema_violation` (E_CHAIN_NOT_ALLOWED) | `schema_violation` (same) |
| Missing role (QUOTE_SIGNER_ROLE row removed) | `schema_violation` (E_ROLE_MISSING) | `schema_violation` (same) |
| Wrong code hash (ComputeToken runtime keccak) | `manifest_tampered` | `code_hash_drift` |

Four-contract layout in this run: ComputeToken `0x5fbd...0aa3` (block 1), GPURegistry `0xe7f1...0512` (2),
ResultAnchor `0x9fe4...a6e0` (3), JobEscrow `0xcf7e...0fc9` (4); governance and `DEFAULT_ADMIN_ROLE` holder
`0xa0ee...9720` (Anvil account 9); deployer `0xf39f...2266` (account 0) holds no role.
