# TV3 — Security & Blockchain
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | C-ABI, C-TOKEN, C-WALLET, C-ANCHOR | ABI/roles, Foundry, FXTC/Registry, wallet, commitment/anchor |
| 2 | C-FAUCET, C-COMPARE, C-ESCROW, C-PREFLIGHT | Faucet, scoped comparison, escrow/safe exits, vectors/invariants |
| 3 | C-ACC | Security integration thực tế |

**Ưu tiên:** ABI và manifest trước để TV1/2/4/5 làm song song; wallet adapter trước faucet; scoped comparison bàn giao sớm cho TV2. Giữ đủ ComputeToken, GPURegistry, JobEscrow, ResultAnchor trên Anvil/Sepolia; không xây framework blockchain tổng quát.

**Bàn giao TV1:** ABI/event/role manifest, wallet/signing adapter, EIP-712 vectors, escrow/anchor interface, scoped comparison và kết quả security. TV1 điều phối consumer.
## C-ESCROW: narrow gate amendment of DEC-P3-CESCROW-SOURCE-LANDING-04
Recorded from [TV1 on #248](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/248#issuecomment-7748771256). It amends DEC-P3-CESCROW-SLICE1-LANDING-03 for #248 only.

- **Scope.** The isolated, unwired contracts-and-tests source landing of #248. For that landing, the accepted C-FAUCET service source landing (#269), the consolidated C04C evidence and the applicable reviews and CI on the exact candidate are sufficient; FaucetStore (#293) and native mint integration are not prerequisites.
- **Unchanged.** Full C-ESCROW delivery, integration and activation still need the original C-FAUCET predecessor and every mandatory safety and evidence gate. The frozen C-ABI and the delivery dependency table are not changed.
- **Order.** #269 lands before #248.
- **Review coverage.** TV2's review of `dd574fe7` read the contract source, not the test files. The remaining test and invariant review is still open.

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

## C-FAUCET finish: orchestration over `FaucetStore.finish_claim` (proposed, not accepted)

Basis: [DEC-P3-FAUCETSTORE-HANDOFF-03](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/293#issuecomment-7760464497). `FaucetStore.finish_claim` is the one finish authority and `FinishResult` its answer. `faucet/finish.py` has no write path and no action read of its own: `ClaimFinishStore` is `finish_claim` and `read_claim_by_id` of that port, with the same signatures. The adapter is #293's (read at `5149c5fb`, not on main): it matches the action and obligation and keeps a quarantined action's claim `RESERVED`, inside the writing transaction.

**Mapping, to agree once with TV2.**

| Seen by `ClaimFinisher.finish(claim_id, expected_version)` | Store call | Answer |
|---|---|---|
| no claim | none | `NOT_FOUND` |
| claim `MINTED` or `RELEASED` | `finish_claim`, a replay without a write | that `FinishResult` |
| `RESERVED` under another version | none | `STALE_VERSION` |
| `RESERVED` under the expected version | `finish_claim` | the store's: `MINTED`, `RELEASED` or `STILL_OPEN` |
| `CommitOutcomeUnknown` on a claim read `RESERVED` | one `read_claim_by_id` | terminal at a higher version: that state; `RESERVED`: `STILL_OPEN`; no answer: `FaucetUnavailable` |
| `CommitOutcomeUnknown` on a replay | one `read_claim_by_id` | the unchanged claim: that state; anything else: `FaucetStoreConflict` |

- `read_claim_by_id` must wait on the claim lock of an in-doubt close (the adapter's `faucet-claim:` lock). Without that, `RESERVED` proves no rollback.
- The adapter's `ClaimNotFound` and `ClaimVersionStale` are not part of the port. The finisher answers both cases from the readback; if the adapter still raises, the finisher reports `FaucetUnavailable` and does not retry.
- The Manager needs no grant for this module beyond what the adapter itself needs.

**Open question for TV1:** which Manager process calls `finish`, and when does it retry a `STILL_OPEN` claim? No schedule is set here.

**Local trial (not part of the branch, not CI):** this finisher over #293's adapter at `5149c5fb` on disposable PostgreSQL 16.15, 18 passed. Actions were closed by an owner-only test fixture, so it is not relay or chain evidence.

**NOT_RUN:** native coverage in this branch, A-RELAY's close, chain, FS-15/16, runtime composition, CI.
