# TV3 — Security & Blockchain
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | C-ABI, C-TOKEN, C-WALLET, C-ANCHOR | ABI/roles, Foundry, FXTC/Registry, wallet, commitment/anchor |
| 2 | C-FAUCET, C-COMPARE, C-ESCROW, C-PREFLIGHT | Faucet, scoped comparison, escrow/safe exits, vectors/invariants |
| 3 | C-ACC | Security integration thực tế |

**Ưu tiên:** ABI và manifest trước để TV1/2/4/5 làm song song; wallet adapter trước faucet; scoped comparison bàn giao sớm cho TV2. Giữ đủ ComputeToken, GPURegistry, JobEscrow, ResultAnchor trên Anvil/Sepolia; không xây framework blockchain tổng quát.

**Bàn giao TV1:** ABI/event/role manifest, wallet/signing adapter, EIP-712 vectors, escrow/anchor interface, scoped comparison và kết quả security. TV1 điều phối consumer.
## Cách làm mới
- Đọc [MVP v0.2](../README.md) phần việc của mình và dependency liên quan; chỉ tra cứu #95 khi cần làm rõ kỹ thuật, không review lại toàn bộ docs.
- TV1 giao quyền theo delivery; sau đó chủ động thực hiện trong phạm vi, ưu tiên reuse, giải pháp đơn giản chạy ổn. Không cần xin duyệt từng bước.
- Các đợt chỉ là thứ tự ưu tiên. Làm song song phần độc lập đã được TV1 cho phép; nếu thiếu interface/implementation, báo TV1 và chuyển việc, không tự tạo contract hoặc adapter thay thế. Điều kiện landing vẫn theo bảng dependency MVP.
- Bàn giao một lần cho TV1 bằng link PR/HEAD, interface thực tế, test và phần còn thiếu. Không yêu cầu ACK đại trà hoặc mở PR báo cáo; TV1 điều phối các owner thực sự bị ảnh hưởng và các xác nhận bắt buộc.
- Báo TV1 khi có blocker hoặc thay đổi boundary; không chờ phản hồi để làm phần độc lập đã được giao. Không mở rộng scope tùy ý.

## C-FAUCET claim service: decisions of DEC-P3-CFAUCET-SERVICE-01
Recorded from [TV1 on #269](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/269#issuecomment-7704363794). No adapter, route or activation exists yet.

- **D1, request fingerprint.** The server derives it; no client value is read. Version 1 is SHA-256 of `FOXISM:FAUCET-REQUEST:V1` (ASCII), one zero byte, `chain_id` (8 bytes, big-endian), `contract` (20 bytes), `deployment_id` (32 bytes): `claim_request_fingerprint` in `chain_accounts/ports.py`. Golden vector: chain `31337`, contract `0x11` x 20, deployment `0xdd` x 32 gives `583ae2b0879705cc0f1d80fd86e3161cfec5ca702bdab5d1a368888474af1c95`. Other fields need another version. Account and request key scope idempotency on their own, so the same key for another deployment answers `KEY_REUSED`.
- **D2, test gas.** Outside C-FAUCET. The disposable Anvil or testnet environment provides it through deployment and operations. The service funds no gas.
- **D3, eligibility.** An authenticated, active account within the existing RBAC scope, with an active wallet binding for a new claim, under the account and wallet cooldown, reservation and cap rules. The caller authenticates and authorizes; the `FaucetStore` fences account and binding in its transaction. A replay returns the original claim without judging its old wallet or expiry again.
- **D4, lifetime.** `expires_at = min(chain_time + lifetime, end of the UTC day)`, with no minimum remaining lifetime. `chain_time` comes from the pinned chain; its freshness is checked at runtime composition. Daily cap and lifetime stay `PENDING_PARAMS`. Expiry alone releases no reservation.

**Open for TV2 (port contract):** `(user_id, request_key)` unique across deployments; `read_claim` serialized on that key; stored claims answered before binding, cooldown and cap; `obligation_id` as the claim row id. Atomic reserve and enqueue, roles and concurrency are `NOT_RUN` until the adapter exists; new faucet DDL/ACL needs its own G3.

## C-FAUCET finish: proposed close contract (not accepted)
Source: [#293 review, R293-03 and Q5](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/293#issuecomment-7745337929). `faucet/finish.py` is a proposal with stub tests only; no adapter, no DDL and no relay close exists for it. `FaucetStore.finish_claim`, `FinishResult` and `FaucetService` are unchanged.

**Identity to agree with TV2 and Agent B.** The action of a claim is `(token DeploymentKey, action_id = claim_id)` with `kind = MINT_CLAIM` and `business_id = claim_id`. Its `obligation_id` is the id of the `faucet_claims` row. The finisher refuses evidence unless the stored action has this deployment, `action_id`, kind and `obligation_id`, and the action state has this `action_ref`. Any other action is `EVIDENCE_MISMATCH` and the reservation stays.

**Close rule.** Evidence is `ChainActionStore.read_action` then `RelayStore.read_action_state` (`chain_relay/ports.py`); the state is `PENDING` or a `ClosedState`. `SUCCEEDED` gives MINTED, `NOT_APPLICABLE` gives RELEASED. `PENDING`, `CONFLICT`, an unknown state, a quarantine, a missing row, a failed read and claim expiry keep the reservation.

**Who does what (proposal).**
- TV3: the finisher, its narrow `ClaimCloseStore` and `CloseEvidenceReader` protocols, the pure close rule and the stub tests.
- TV2: an adapter for `ClaimCloseStore` and its DDL/ACL: compare and set on the claim version, an unknown COMMIT readback that takes the lock, a terminal claim never moved, and `obligation_id` readable from the claim row. Own G3.
- Relay / Agent B: the canonical close evidence. `close_action` is the only writer of `SUCCEEDED` and `NOT_APPLICABLE`, from a `FinalizedProof`.

**Open questions.**
1. TV2: may `read_claim_for_close` expose the claim row id as `obligation_id`? `ClaimState` carries none today.
2. Agent B: is `ActionState.state` after `close_action` enough as evidence, or must the finisher also read the `FinalizedProof` (for example its event and block)? `read_action_state` returns no proof. This module does not read one.
3. Agent B: is a lawful no-mint (`NOT_APPLICABLE` for a `MINT_CLAIM`) defined for a claim that expired unmined, and which `PreconditionCode` (`CLAIM_EXPIRED`) backs it? The finisher relies on the state only.
4. TV1: which Manager process calls `finish`, and when does it retry a `KEPT_RESERVED` claim? No schedule is set here.
5. TV2 / TV1: how `FinishStatus` is mapped, if at all, to the old `FinishResult`; the existing port is left as it is.

**Found by a local trial** (#293 at `edc7c4fe` merged on this branch, disposable PostgreSQL 16.15; not CI, not acceptance). The claim side of `FaucetService` works with the wallet and faucet adapters. For the close side:
- The Manager cannot read the evidence this module needs. `0022` grants it `state` of `chain_actions` but not `quarantine_reason` or `version`, so `PostgresRelayStore.read_action_state` is refused for that login. TV2 and Agent B: either a scoped column grant (its own G3) or another canonical read. Until then `finish` has no evidence source as the Manager. Do not drop the quarantine rule to fit the grant without a decision.
- The update guard of #293 checks the action `state` only, so the database would allow a close of a quarantined action that the finisher refuses. TV2: is that intended?
- The adapter raises its own `FaucetStoreUnavailable` and `FaucetStoreConflict`, so `FaucetService` reports an adapter conflict as plain `FaucetUnavailable` (the P3 of the #293 review).
- `finish_claim` of the `FaucetStore` port is still unimplemented in the adapter and unchanged here. TV1 Q5 asks for a separate narrow capability; which of the two is the port is for TV1 and TV2 to confirm.

**PENDING.** The adapter, the DDL, a real compare and set and competing close on PostgreSQL, integration with real relay evidence, and the orphan `MINT_CLAIM` backstop of R293-01. All are NOT_RUN.
