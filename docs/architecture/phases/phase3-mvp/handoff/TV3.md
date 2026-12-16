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
