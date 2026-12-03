# TV1 P2A-12C — G1 signer-readiness preparation

**Status:** `PREPARATION_ONLY / PENDING_ACK / CODE_HOLD`
**Baseline:** `main@c6ea4aead6116ed530f66b3193876734b3fc4a4b`
**Scope:** dependency map, contract checklist, and isolated test-fixture shape only.

This note does not amend the Phase 2C proposal or authorize a G1 implementation. The G1 proof endpoint and related contracts remain proposed and require the L2 API Contract change-control decision and exact-source owner ACKs. No readiness is inferred from a test fixture.

## Dependency map

| Step | Owner | Expected boundary | Current gate |
|---|---|---|---|
| Read active Worker key rows | TV2 | Short read-only UoW; return immutable detached key snapshot; close the Session before returning | Concrete read-port signature and native-role evidence pending |
| Request signer proof | TV1 Manager calling TV5 Simulator | Manager-generated fresh 32-byte nonce and proposed domain-separated request; no DB transaction held over HTTP | Endpoint is an L2 API Contract proposal; response schema and owner ACKs pending |
| Verify proof | TV3 pure verifier, called by TV1 | Verify requested Worker identity, expected key ID, and signature over Manager-reconstructed bytes; no DB, network, file, or clock access | Exact callable/result contract and accepted vectors pending |
| Build transient readiness | TV1 Manager | Manager-owned `SignerReadiness(worker_id, key_id, public_key_fingerprint, proof_expires_at)`; memory only; no private key or proof bytes retained | TTL, timeout, retry spacing, and restart behavior remain `PENDING_PARAMS` |
| Recheck before allocation | TV2 TX-ALLOCATE under TV4 allocation orchestration | Under the shared Worker advisory lock and Listing lock, match the sole active key and require database time to precede `proof_expires_at` | Actual port/contract ACK and native tests pending |

Allocation readiness is distinct from historical receipt verification. A G1 failure blocks new allocation without a Job failure or reputation effect; it does not make a previously stored receipt invalid.

## Contract checklist before implementation

- [ ] Lead approves the G1 endpoint through L2 API Contract change control.
- [ ] TV2 publishes the exact immutable key-read DTO, unavailable/absent outcomes, and native `gpm_manager_app` evidence.
- [ ] TV5 ACKs the endpoint request/response shape and its signer behavior.
- [ ] TV3 publishes the pure verifier signature, typed outcomes, and accepted known-answer vectors.
- [ ] TV2 ACKs the `SignerReadiness` fields and under-lock allocation recheck.
- [ ] Owners decide nonce replay, TTL, request timeout, and retry spacing; keep unresolved values `PENDING_PARAMS`.
- [ ] Tests prove zero or multiple active keys do not call the verifier, invalid proof does not open TX-ALLOCATE, and restart begins with no cached readiness.
- [ ] Record exact source SHAs and owner ACKs before opening the implementation gate.

## Test-fixture boundary

`backend/tests/fixtures/manager_signer_readiness.py` contains only a clearly marked shape fixture for isolated Manager tests. It is not imported by `gpu_marketplace`, does not contain a real public/private key or signature, and cannot be passed to production allocation code as evidence of readiness. A cryptographic positive vector remains pending TV3's accepted verifier contract.
