# TV4 — Marketplace & Resource
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | D-BASE, D-PRICE, D-LIST (chuẩn bị) | Reuse FIFO, exact pricing, versioned listing |
| 2 | D-QUOTE, D-CATALOG, D-UI (chuẩn bị) | Provider readiness, quote, catalog/reputation |
| 3 | D-UI, D-ACC | Marketplace/provider/network UI, browser/race/perf evidence |

**Ưu tiên:** D-PRICE trước để TV2/3 dùng; D-LIST land trước D-QUOTE, rồi D-CATALOG theo dependency. Không chờ tất cả UI để bàn giao quote cho TV5. UI ưu tiên thao tác đầy đủ, bảng và trạng thái đơn giản.

**Bàn giao TV1:** pricing/version/eligibility contract, listing/readiness/quote API và route UI, regression/race evidence. TV1 điều phối TV2/3/5.
## Cách làm mới
- Đọc [MVP v0.2](../README.md) phần việc của mình và dependency liên quan; chỉ tra cứu #95 khi cần làm rõ kỹ thuật, không review lại toàn bộ docs.
- TV1 giao quyền theo delivery; sau đó chủ động thực hiện trong phạm vi, ưu tiên reuse, giải pháp đơn giản chạy ổn. Không cần xin duyệt từng bước.
- Các đợt chỉ là thứ tự ưu tiên. Làm song song phần độc lập đã được TV1 cho phép; nếu thiếu interface/implementation, báo TV1 và chuyển việc, không tự tạo contract hoặc adapter thay thế. Điều kiện landing vẫn theo bảng dependency MVP.
- Bàn giao một lần cho TV1 bằng link PR/HEAD, interface thực tế, test và phần còn thiếu. Không yêu cầu ACK đại trà hoặc mở PR báo cáo; TV1 điều phối các owner thực sự bị ảnh hưởng và các xác nhận bắt buộc.
- Báo TV1 khi có blocker hoặc thay đổi boundary; không chờ phản hồi để làm phần độc lập đã được giao. Không mở rộng scope tùy ý.

## D-QUOTE fingerprint V1 handoff

TV1 froze the exact `quote_fingerprint.py` encoding and golden vector at commit
`0677cdc` in [DEC-P3-DQUOTE-FINGERPRINT-V1-01](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/279#issuecomment-7725970692).
It is SHA-256 over the ASCII domain `GPU-MARKETPLACE:QUOTE-REQUEST:V1\n`
(including its final LF), followed in this order by:

1. Raw UUIDs: `intent_id`, `client_id`; strict UTF-8 `request_key` with a
   4-byte big-endian byte length; raw `listing_id` UUID; 4-byte unsigned
   `requested_gpu_count` and `duration_seconds`; nullable source object UUID
   with a `00`/`01` presence marker.
2. 32-byte unsigned funded unit price; 8-byte unsigned `price_version`,
   `listing_version`, `chain_id`; 20-byte contract and 32-byte `deployment_id`;
   32-byte random `escrow_id`; 20-byte payer and payee; 32-byte unsigned amount;
   8-byte unsigned chain `expires_at`; 32-byte `provider_ref`; 8-byte unsigned
   `provider_version`; raw payer-binding UUID and 8-byte unsigned binding version.
3. Nullable full pinned `AttachmentRef`, separately marked `00`/`01`: raw object
   UUID, strict UTF-8 `content_version` with 4-byte byte length, 32 raw SHA-256
   bytes, and 8-byte unsigned size. A TEMP_JOB pin may have a different object
   ID from the Client-selected source object. No Unicode normalization occurs.

The fingerprint deliberately excludes server-owned `created_at` and `admit_by`,
the fingerprint field itself and signature bytes. The chain `expires_at` **is**
included and is checked independently from the database admission deadline.
The frozen 468-byte vector hashes to
`4ca8bf47e5954884ccb78432cb96363e030d669caf4348f7da81fd0362977be3`.
This fingerprint binds values; it does not prove that they came from trusted
Listing, wallet, registry or pin providers, and it differs from the EIP-712
signing digest. TV2 owns locked persistence/currentness checks, TV4 owns the
trusted snapshot-to-`QuoteTerms` policy and typed signer, and TV5 owns
create/commit/publish/release recovery. No funded route is enabled before the
Listing and provider/payee fences, payer binding, provenance and separate
deadlines are enforced.

### Provisional preparation seam and refusals

`prepare_quote_terms` consumes one TV2-authoritative
`TrustedQuotePreparationSnapshot`: Listing ID, immutable Worker/account ID and
current commercial facts; finalized GPURegistry provider ref/version/active
payee and registration wallet-binding ID/version; and that Worker's current
ACTIVE binding, scoped to the same account and chain. The separate payer
binding is an ACTIVE account-and-chain-scoped read for the authenticated Client.
The `QuoteDeploymentPins` registry and JobEscrow keys come from one validated
manifest and must share chain ID and deployment ID but use their own distinct
contract addresses. The provider projection is checked against the exact
registry key; `QuoteTerms.deployment` is the exact escrow key. The mapper
checks the provider binding ID, version and address, including rebinds to the
same address. A `CurrentBinding` value alone does not prove account or chain;
the authoritative read scope and later locked recheck establish that.

For the TV5 consumer, internal `QuoteTermsRefusal` values map through the
decided public contract in [DEC-P3-DLIST-COMMERCIAL-FENCE-02](https://github.com/SE2026-BC-04/gpu-resource-marketplace/pull/277#issuecomment-7727447563):

| Preparation result | Safe public direction |
|---|---|
| Paused/unpriced Listing → `LISTING_UNAVAILABLE`; mismatched Listing ID/current terms → `LISTING_CHANGED` | `409` with the same code and a generic message |
| Missing/stale provider, registration or Worker binding → `PROVIDER_STALE`; missing/stale payer binding → `PAYER_BINDING_STALE`; missing/mismatched pin → `PIN_MISMATCH` | `409` with a generic message; never expose wallet/binding/incident details |
| Invalid Client-controlled dimensions or amount over cap → `VALIDATION_ERROR` | `422` after the authoritative request and price policy check |
| Malformed trusted Listing/provider/config/manifest facts → `DEPENDENCY_UNAVAILABLE` | `503`; never present trusted-state corruption as Client input error |
| Non-owned intent → `INTENT_NOT_FOUND`; committed/decided intent → `USE_COMMITTED_TERMS` | Preserve store owner/state/refusal precedence; recover committed terms or a decided historical outcome instead of recomputing |

This pure snapshot is only a preparation candidate. The store and admission
must recheck Listing, Worker hold, provider, both wallet bindings, pin lineage
and deadlines under the canonical locks. Pin presence does not prove provenance;
chain expiry and database `admit_by` are separate trusted checks. TV5 commits
terms first, signs the *stored* terms outside locks, publishes under the fence,
and releases only after a fresh authoritative recheck. No capacity is reserved
and no signature leaves from preparation or historical readback.
