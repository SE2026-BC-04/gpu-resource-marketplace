# Signed-transaction vectors (C-PREFLIGHT / C05A, slice 1)

Status: **PREPARATION, test input only.** C-PREFLIGHT stays BLOCKED. These files hold data and a data-consistency test.
They hold no validator, no signer and no relay code, and nothing here authorizes a send. They are not part of the frozen
`c-abi/` directory and no file there is changed.

Source: TV3 mapping and N-01..N-23 (issue #189, comment 7726718483), accepted as test input by
DEC-P3-ARELAY-MANIFEST-BINDING-01 (issue #189, comment 7727467784). Agent B (relay validation) and TV2 consume the
files; Agent C composes. Selectors, argument order and `abiSha256` are read from `c-abi/abi/signatures.json` and the
`c-abi/abi/*.abi.json` artifacts, not typed by hand.

| File | Content |
|---|---|
| `action_map.json` | the 8 `ActionKind` rows: signer role, on-chain role, contract, function, selector, argument order, business-ID and action-ID argument, digest arguments, matching events; the full `abiSha256` of the four contracts; the excluded functions |
| `positive_cases.json` | 9 positive cases (one per kind, `SETTLE` with decision 1 and 2) and 1 replacement base (`RV-001`) |
| `negative_cases.json` | `nCatalog` (N-01..N-23 with their checks 1-12) and 313 negative cases |

## Positive case

`arguments` (values by ABI name), `pin` (what the pinned manifest says: chain, deployment ID, four distinct contract
addresses, role holder per signer role, previous deployment), `lane`, `stored` (the stored action: calldata, business
ID, action ID, decision, expected digest, obligation, nonce, deployment key) and `tx` (the transaction fields).
Calldata is the selector followed by static 32-byte words; the expected digest follows `SIGNING.md` section 8 and equals
the `AD-001`..`AD-008` digest where an `AD` case exists (`PV-008`, `SETTLE` decision 2, has none).

`tx.rlp`, `tx.yParity`, `tx.r`, `tx.s`, `tx.recoveredSigner` and `tx.hashMatchesStored` describe the signed envelope
without raw bytes. A consumer builds the raw transaction from the fields. `tx.gasLimit`, `tx.maxFeePerGas` and
`tx.maxPriorityFeePerGas` are the symbol `PENDING_PARAMS`: no gas or fee number is set here.

## Negative case

One positive base plus one mutation `{path, from, to}`; every other field stays as in the base. `path` is a dotted path
into the base case. Calldata mutations carry an `edit` (`flip_byte`, `append_byte`, `drop_last_byte`, `drop_selector`,
`set_pad_byte`, `set_decision`, `swap_selector`, `use_calldata_of_case`) that the test recomputes. `violatedChecks` are
the checks of the mapping; `expected` is `REFUSE` with no change of stored state. A case whose mutation touches a gas
or fee field is `NOT_RUN` with reason `PENDING_PARAMS`; all others are `READY` (defined for a consumer, not executed).
Signature and RLP cases (N-01..N-03) use the base `PV-007` only, because the check does not depend on the kind.

## Consistency test

`backend/tests/test_signed_tx_vectors_consistency.py` checks: the 8 kinds and signer roles equal `ActionKind` and
`SIGNER_ROLE_OF` in `chain_relay/ports.py` (read as text, not imported); selectors and argument order equal the frozen
ABI; the four `abiSha256` values equal `signatures.json` and the SHA-256 of the ABI files; calldata and digests are
recomputed; every negative case differs from its base in exactly one point; IDs are unique; N-01..N-23 are all present.
It is not a transaction validator and does not run one.

```sh
cd backend
py -3.13 -m uv run --frozen pytest -q tests/test_signed_tx_vectors_consistency.py
```
