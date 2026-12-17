/**
 * Wallet challenge and proof DTOs of DEC-P3-CWALLET-HTTP-01 (#325). Types only: the API does not mount these routes
 * yet, so nothing here calls it. Errors use the shared `{ error: { code, message, request_id } }` envelope.
 */

export interface WalletChallengeRequest {
  /** Exact EIP-55 spelling, non-zero. */
  address: string;
}

export interface WalletChallengeResponse {
  challenge_id: string;
  /** ERC-4361 text to sign with `personal_sign`, unchanged: it contains line feeds. */
  message: string;
  expires_at: string;
}

export interface WalletProofRequest {
  challenge_id: string;
  /** Byte for byte the issued message. */
  message: string;
  /** `0x` and 130 hex characters: r, s and v (27 or 28). */
  signature: string;
}

export interface WalletProofResponse {
  binding_id: string;
  version: number;
  purpose: "BIND" | "REBIND";
}

export type WalletErrorCode =
  | "UNAUTHORIZED"
  | "FORBIDDEN"
  | "INVALID_JSON"
  | "UNKNOWN_FIELD"
  | "PAYLOAD_TOO_LARGE"
  | "VALIDATION_ERROR"
  | "WALLET_PROOF_INVALID"
  | "WALLET_CHALLENGE_NOT_FOUND"
  | "WALLET_CHALLENGE_CONSUMED"
  | "WALLET_CHALLENGE_EXPIRED"
  | "WALLET_BINDING_STALE"
  | "WALLET_ADDRESS_IN_USE"
  | "RATE_LIMITED"
  | "DEPENDENCY_UNAVAILABLE"
  | "INTERNAL_ERROR";
