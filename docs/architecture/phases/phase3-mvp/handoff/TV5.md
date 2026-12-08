# TV5 — Jobs & Worker
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | E-BASE, E-ATTACH (chuẩn bị), E-UI fixtures | Reuse Simulator/V1, attachment port, chuẩn bị UI |
| 2 | E-INTENT, E-JOB, E-DIS | Quote/funding/admission, jobs/evidence/report, dispute API |
| 3 | E-UI, E-HISTORY, E-ACC | Client funding/job/storage/dispute/history, E2E |

**Ưu tiên:** tái sử dụng execution Phase 2; chuẩn bị port và fixture khi contract được freeze. E-INTENT bàn giao sớm cho TV1; E-JOB/E-DIS không tự tạo verifier, transaction owner hoặc settlement engine. Report JSON đơn giản; core client UI trước history.

**Bàn giao TV1:** attachment, intent/admission port, cancel/refund và V1 evidence handoff, dispute projection, Client routes và regression/E2E evidence. TV1 điều phối TV2/3/4.
## Cách làm mới
- Đọc [MVP v0.2](../README.md) phần việc của mình và dependency liên quan; chỉ tra cứu #95 khi cần làm rõ kỹ thuật, không review lại toàn bộ docs.
- TV1 giao quyền theo delivery; sau đó chủ động thực hiện trong phạm vi, ưu tiên reuse, giải pháp đơn giản chạy ổn. Không cần xin duyệt từng bước.
- Các đợt chỉ là thứ tự ưu tiên. Làm song song phần độc lập đã được TV1 cho phép; nếu thiếu interface/implementation, báo TV1 và chuyển việc, không tự tạo contract hoặc adapter thay thế. Điều kiện landing vẫn theo bảng dependency MVP.
- Bàn giao một lần cho TV1 bằng link PR/HEAD, interface thực tế, test và phần còn thiếu. Không yêu cầu ACK đại trà hoặc mở PR báo cáo; TV1 điều phối các owner thực sự bị ảnh hưởng và các xác nhận bắt buộc.
- Báo TV1 khi có blocker hoặc thay đổi boundary; không chờ phản hồi để làm phần độc lập đã được giao. Không mở rộng scope tùy ý.
