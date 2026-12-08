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
