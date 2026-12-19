# TV3 C-WALLET (C03A): frontend wallet adapter

Status: local branch `wip/tv3-w16-wallet`, base `898dcf69`. Agent-assisted TV3 note, not a human review. Files:
`frontend/src/api/wallet.ts`, `frontend/src/api/wallet.test.ts`. Wire: API Contract v0.11 section 14.7
(`DEC-P3-CWALLET-HTTP-01`), types from `frontend/src/api/wallet.types.ts` (unchanged). No new dependency.

## Exports (`frontend/src/api/wallet.ts`)

- `createWalletAdapter({ provider, send, now? })` returns `{ linkWallet, currentBinding }`.
  - `provider`: an injected EIP-1193 object (`Eip1193Provider`), or `null`/`undefined`. `window.ethereum` is never read.
  - `send`: the shared `AuthorizedFetch` (Bearer, `credentials: "omit"`, `no-store`).
- `linkWallet({ address, expectedChainId?, signal? })`: `eth_requestAccounts`, `eth_chainId`, `POST /api/v1/wallet/challenges`,
  local checks of the issued text, `personal_sign(message, account)`, `POST /api/v1/wallet/bindings`. Resolves with
  `WalletProofResponse` (the server chooses `BIND` or `REBIND`).
- `currentBinding(signal?)`: `GET /api/v1/wallet/bindings/current`; `null` on `404 NOT_FOUND`.
- `WalletAdapterError { code, status, requestId?, outcomeUnknown }` with fixed public text, and `WalletAdapterErrorCode`
  (adapter codes plus every `WalletErrorCode` of the types file).

## Behaviour that matters

- The signed string is the server `message` unchanged (it has line feeds): the test compares the `personal_sign`
  argument and the proof body with the challenge `message` byte for byte.
- Before asking for a signature the adapter checks, without altering the text: line 2 equals the requested address,
  `Request ID` equals `challenge_id`, `Chain ID` equals `eth_chainId`, `expires_at` is in the future. These are
  conveniences; the server stays the authority.
- The caller passes the EIP-55 address (the adapter has no keccak, so it cannot compute the checksum). It is compared
  with the wallet account case-insensitively (`ACCOUNT_MISMATCH`) and sent as given.
- `4001` becomes `USER_REJECTED`; other provider errors become `PROVIDER_ERROR` with no provider text.
- Chain: `expectedChainId` is only compared. No `wallet_switchEthereumChain` or `wallet_addEthereumChain` is ever sent.
- `outcomeUnknown` is true after the proof was sent and the answer is `5xx`, a network loss or an unreadable body.
  The caller must then call `currentBinding()` before offering a retry (section 14.7: no automatic rebind).
  `WALLET_CHALLENGE_CONSUMED` alone does not show that the intended wallet is current.
- The signature and message exist only in locals of one call; nothing is stored, logged or put into an error.

## How TV5 E-UI (E02D) consumes it

Build one adapter per screen from the existing session: `createWalletAdapter({ provider: window.ethereum ?? null, send })`
where `send = createAuthorizedFetch(session)`; the `window.ethereum` read belongs to the UI layer, not to this module.
Show `error.message` (fixed text) and branch on `error.code`; for `WALLET_CHALLENGE_EXPIRED`, `WALLET_BINDING_STALE`,
`CHALLENGE_EXPIRED_LOCAL` and `WALLET_PROOF_INVALID` offer a new challenge as a new user action. After
`outcomeUnknown`, call `currentBinding()` first. Chain id comes from deployment configuration.

## Evidence (run from `frontend/`)

`npm ci --ignore-scripts` PASS; `npm run typecheck` PASS; `npx vitest run src/api/wallet.test.ts` PASS 30/30;
`npm test` PASS 319/319; `npm run build` PASS. Test bodies are built from `wallet.types.ts` DTOs and the message layout of
`siwe_v1.siwe_message` and `vectors/siwe.json` S-001; they are not captured from a running server.

## Remaining

- Route mounting and activation: TV1 (routes are not mounted in `api/app.py`); section 14.7 values stay `PENDING_PARAMS`.
- Browser run with a real wallet or a test wallet against a running API: NOT_RUN.
- Backend verification of the signature is not exercised here (fake provider returns a format-valid signature).
- UI screen and `window.ethereum` discovery (EIP-6963) are E02D's.
