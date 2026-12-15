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
