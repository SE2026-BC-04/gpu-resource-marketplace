# TV3 D2: disposable Anvil deployment manifest (producer and validator)

Agent-assisted TV3 note, not a human review.

- **Delivery:** C-ACC (C05C) / D2. **Decision:** DEC-P3-TV3-CACC-MANIFEST-02, section 4.
- **Owner:** TV3 (technical producer and validator). **Composes:** TV5. **Approves:** TV1.
- **Status:** evidence for review. Nothing here is approved, merged or activated.

## Read this first: what this manifest is not

**This is a synthetic disposable manifest. It is not a real manifest, not a release manifest and not a production manifest.**
It describes four contracts deployed to a throwaway local Anvil (chain 31337) with Anvil's own unlocked test accounts.
It must never be promoted, copied into a release, or used as a source for a Sepolia or production value.

- `manifestClass` is `anvil-verification`. The frozen C-ABI rules already say this class is never release-ready
  (`MANIFEST_SEMANTICS.md` section 1). The evidence file and every validator result also carry
  `SYNTHETIC_DISPOSABLE_NOT_REAL_NOT_PRODUCTION`, and the validator result has `release_ready = False` as a constant.
- Config values (token name, supply cap, faucet amounts, admin delay of 1 second, quote TTL) are the test values of
  `backend/tests/fixtures/a02a/manifest_fixture_anvil.json`. They are not candidates and no production parameter was
  chosen. `PENDING_PARAMS` stays in force for any real manifest.
- No key, mnemonic or secret is written. Transactions go through Anvil's unlocked accounts (`eth_sendTransaction`);
  addresses are read from `eth_accounts`. The Anvil start command below names Anvil's public test mnemonic only so that
  the node has accounts; it is not copied into any output.
- No public chain, no spending, no custody, no signer service and no ACL change. The producer accepts only a loopback
  HTTP endpoint whose `eth_chainId` is 31337.

## What was reused, and what was added

| Reused as is (no competing authority) | Role |
|---|---|
| `docs/architecture/phases/phase3-mvp/c-abi/manifest.schema.json`, `MANIFEST_SEMANTICS.md` | the frozen schema and rules |
| `backend/src/gpu_marketplace/common/a_rpc_manifest.py` (`load_and_validate_manifest_json`, purpose `anvil-verification`) | every offline rule |
| `backend/src/gpu_marketplace/common/a_rpc_chain_verifier.py` (`verify_manifest_snapshot`) | chain id, code hash, getters, governance state, EIP-712 separator, role-event replay with `hasRole` |
| `contracts/test/fixtures/c-abi/{pin,signatures}.json`, `contracts/package-lock.json`, forge artifacts in `contracts/out` | compiler, OpenZeppelin and ABI pins; the producer refuses an artifact that differs |
| `contracts/foundry-toolchain.txt` (Foundry v1.10.1) | toolchain for `forge build` and `anvil` |

| Added by D2 | File |
|---|---|
| Producer | `contracts/tools/produce_disposable_manifest.mjs` |
| Validator and typed result | `backend/src/gpu_marketplace/common/a_rpc_disposable_manifest.py` |
| Tests | `backend/tests/test_a_rpc_disposable_manifest.py` |

No schema, selector, ABI, digest or existing test was changed.

## How to produce one

Prerequisites: `npm ci --ignore-scripts` and `forge build` in `contracts/`; the contract sources must be committed (the
producer refuses a dirty `contracts/src`, `foundry.toml`, `package-lock.json` or `test/fixtures/c-abi`, because
`sourceCommit` is `git rev-parse HEAD`).

```text
# 1. start a disposable Anvil you own, on a free loopback port (example 18545), in its own terminal
anvil --host 127.0.0.1 --port 18545 --chain-id 31337 --hardfork cancun --accounts 10 --balance 10000 \
      --mnemonic "test test test test test test test test test test test junk"

# 2. produce (from contracts/); the out dir is yours and is not tracked by git
node tools/produce_disposable_manifest.mjs --rpc-url http://127.0.0.1:18545 --out-dir <dir>

# 3. validate, re-reading the chain (from backend/)
py -3.13 -m uv run python -m gpu_marketplace.common.a_rpc_disposable_manifest \
  --manifest <dir>/disposable-anvil-manifest.<id16>.r1.json --evidence <dir>/....r1.evidence.json \
  --ledger <dir>/deployment-ledger.jsonl --rpc-url http://127.0.0.1:18545 --forge-out-dir ../contracts/out

# 4. stop the Anvil you started (Ctrl+C in its terminal, or stop its process id)
```

The producer writes three files into `<dir>`:

| File | Content |
|---|---|
| `disposable-anvil-manifest.<deploymentId first 16 hex>.r1.json` | the manifest, schema-exact, observed values only; written once (`wx`) and set read-only |
| `....r1.evidence.json` | producer evidence outside the schema: id derivation inputs, genesis and deployment block hashes, compiled and on-chain code hashes, artifact SHA-256, role-grant transactions, read-back block and the full read-back of role membership and governance |
| `deployment-ledger.jsonl` | append-only, one line per deployment: id, manifest and evidence SHA-256, genesis hash |

What is observed rather than assumed: `eth_chainId`, every address (from the deployment receipts), on-chain runtime code
(`eth_getCode`) and its Keccak-256, the compiled runtime hash outside Solidity immutables (from the pinned artifact),
constructor inputs (decoded from what was sent), deployment tx hash and block, `defaultAdmin`, pending admin and delay
state, every immutable getter, `hasRole` for all ten accounts per role, and the EIP-712 separator. The producer aborts,
writing nothing, if any read-back differs from what it deployed.

### The deployment id: derivation, and why it cannot repeat

```text
deploymentId = keccak256( "FOXISM:DISPOSABLE-DEPLOYMENT:V1" || chainId(32) || genesisHash(32) || headHash(32)
                          || headNumber(32) || nonce(16 bytes, OS CSPRNG) || unixMs(8) )
```

- `genesisHash` changes every time Anvil is restarted or reset (the genesis block carries its start time), so an id
  never survives a reset.
- `nonce` is 128 fresh random bits per run, so two runs on the same chain state still differ (collision chance 2^-128).
- Contract addresses are deliberately not an input. A restarted Anvil repeats the deployer nonce and therefore the
  contract addresses; the test `test_reset_and_redeploy_gets_a_new_id_and_the_old_manifest_fails` shows the addresses
  repeat while the id does not.
- The id is nonzero, is checked against the ledger before use, and the validator recomputes it from the evidence.

## What the validator checks (typed, fail closed)

`validate_disposable_manifest(...)` never raises on drift. It returns a frozen `DisposableManifestValidation`
(`ok`, `failure`, `detail`, `deployment_id`, `chain_id`, `manifest_file_sha256`, `manifest_sha256`, `observed_block`,
`compiled_artifact_checked`, `readiness`, `classification`, `release_ready`). `manifest_sha256` is SHA-256 of the
RFC 8785 form, the digest shape `api/deployment_context.py` already carries.

| `failure` | Trigger |
|---|---|
| `file_unreadable`, `evidence_invalid`, `ledger_invalid` | missing or non-strict-JSON file, evidence not marked synthetic, no matching ledger entry |
| `schema_violation` | rejected by `load_and_validate_manifest_json` (the C-ABI schema and semantic rules) |
| `manifest_tampered` | manifest or evidence bytes differ from the recorded SHA-256 |
| `deployment_id_derivation` | id is zero, differs from the evidence, or does not follow from its recorded inputs |
| `deployment_id_reused` | the id appears more than once in the ledger |
| `rpc_unavailable` | endpoint unreachable, refused, or not loopback |
| `chain_id_mismatch` | `eth_chainId` differs from the manifest |
| `chain_reset` | genesis, deployment-block or read-back block hash differs from the evidence (reset, replacement, reorg) |
| `missing_code` / `code_hash_drift` | no code at a manifest address / Keccak-256 of the code differs |
| `compiled_hash_mismatch` | forge artifact differs from the recorded SHA-256 or compiled hash, or on-chain code differs from it outside immutables |
| `provenance_mismatch` | deployment tx not from the recorded deployer, not creating that address, wrong block, or failed |
| `role_holder_drift` / `onchain_state_drift` | a manifest role holder lost its role; or getters, governance state or role membership (including an extra grant) differ |
| `unexpected_error` | anything unforeseen; the text is withheld |

A pass means only: this disposable local chain currently matches this manifest. If `forge_out_dir` is not given,
`compiled_artifact_checked` is `False`; a consumer that needs the compiled-hash check must pass it.

## Limit: a reused ComputeToken is not supported

TV1 #338 comment 7985406859 defers ComputeToken reuse in disposable D2. The producer emits `reused: false` only, and
`validate_disposable_manifest` takes no `prior_manifests`, so a manifest with a reused token is refused as
`schema_violation` (`E_PRIOR_MANIFEST_MISSING`) before any chain read; `test_a_rpc_disposable_manifest_reuse.py` pins
this. The C-ABI rules for conditional reuse with a verified prior manifest are unchanged. D2 does not implement them.

## For TV5: composing one authority

Take every chain-bound value from the single validated manifest and from nowhere else. Do not accept an independent
`chain_id` setting for any component; if two components disagree with the manifest, stop.

| Component | Take from the validated manifest |
|---|---|
| Gate for all of them | `validate_disposable_manifest(...)` returned `ok` with `release_ready == False`. Missing, invalid or drifted means refuse to start (fail closed). Re-run it at start and whenever the chain is re-attached |
| Relay | `chainId`, `deploymentId`, `contracts.JobEscrow.address`, `ComputeToken`, `GPURegistry`, `ResultAnchor` addresses, and the sender lanes from `roles[].lane` (faucet, registry, binder, settlement, pauser and anchor lanes; the quote signer has none) |
| Indexer | stream key `(chainId, deploymentId)`; contract addresses; `deploy_block` = the smallest `contracts.*.provenance.deployBlock`; topics from the packaged C-ABI signatures. Its observed chain id must equal the manifest's, as `indexer.py` already requires of `stream.chain_id` |
| Wallet challenge domain | `chainId` and `deploymentId` (and the contract address the challenge targets) from the manifest, never from the browser or an environment variable |
| Quote domain | `eip712.name`, `eip712.version`, `chainId`, `contracts.JobEscrow.address` and `eip712.domainSeparator` (the validator already recomputes it from those inputs and compares it with `eip712Domain()` on chain); `quoteTypeHash` is `eip712.quoteTypeHash` |
| Deployment context / funded cap | `manifest_sha256` and `config.token.supplyCapBaseUnits` through the existing `ValidatedDeploymentContext` |

This note does not claim that the relay, indexer or wallet code already reads the manifest this way; wiring it is
TV5's integration work and is not part of D2.

## For TV1: what must be approved

1. That the producer and validator above are the accepted technical route for D2 and add no competing authority.
2. That this is the right class for the evidence: `anvil-verification`, chain 31337, labelled synthetic disposable, and
   that the manifest produced by a given run is **not** an actual or release manifest. DEC-02 says TV1 approves "the
   final actual manifest"; no such manifest exists yet, and this one must not be offered as it.
3. The id derivation and the ledger rule above, as the meaning of "new on every reset or redeploy".
4. Which Anvil-run evidence you want attached to the PR (a run produces ids that differ every time, so the manifest
   itself is not committed; the test run is the reproducible evidence).
5. Separately and not by this work: any Sepolia rehearsal, custody, signer, activation, production parameters, and the
   `release` class with its `approval`.

## Verification actually run

- `py -3.13 -m uv run pytest tests/test_a_rpc_disposable_manifest.py tests/test_a_rpc_manifest.py tests/test_a_rpc_chain_verifier.py`
  with Foundry 1.10.1 on PATH: 173 passed (16 new). The 16 new tests produce a manifest on a real Anvil and validate it,
  then break the chain and expect the matching typed failure: code hash drift, address without code, revoked role holder,
  extra role holder, chain id mismatch (second Anvil on 1337), reset and redeploy (new id, old manifest rejected),
  ledger reuse, missing ledger entry, schema violation, manifest and derivation tampering, modified compiled artifact,
  unreachable chain; plus producer refusal of a non-31337 chain and of a non-loopback endpoint.
- Without an Anvil, Node or the forge artifacts the 16 tests are skipped with one shared reason, reported as `NOT_RUN`
  (checked by running with Anvil off `PATH`: 16 skipped).
- Not covered: a Linux run, the full backend suite, `reorg` beyond a block-identity change, and finality (Anvil has none;
  the verifier says so in `finality_status`).
