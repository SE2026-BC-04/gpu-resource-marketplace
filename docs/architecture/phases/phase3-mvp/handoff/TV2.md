# TV2 — Database & Storage
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | B-BASE, B-S3, B-FIN-SCHEMA, B-DIS-SCHEMA, B-STORE | Baseline, tương thích S3, schema/grants, quota/manifest |
| 2 | B-ADMIT, B-DIS, B-SETTLE | Admission, dispute/reputation, settlement/anchor obligations |
| 3 | B-CLEAN, B-ACC | Retention/restore, real-role/race acceptance |

**Ưu tiên:** financial schema/action persistence và storage để TV1/3/5 tiếp tục; B-ADMIT bàn giao sớm cho TV4/5, không gộp với B-SETTLE. TV2 giữ một migration lane, không để các thành viên khác tự bổ sung migration.

**Bàn giao TV1:** schema/grants và transaction ports, projection/action/nonce, storage manifest/attachment, admission/settlement và evidence. TV1 chuyển cho consumer tương ứng.
## Cách làm mới
- Đọc [MVP v0.2](../README.md) phần việc của mình và dependency liên quan; chỉ tra cứu #95 khi cần làm rõ kỹ thuật, không review lại toàn bộ docs.
- TV1 giao quyền theo delivery; sau đó chủ động thực hiện trong phạm vi, ưu tiên reuse, giải pháp đơn giản chạy ổn. Không cần xin duyệt từng bước.
- Các đợt chỉ là thứ tự ưu tiên. Làm song song phần độc lập đã được TV1 cho phép; nếu thiếu interface/implementation, báo TV1 và chuyển việc, không tự tạo contract hoặc adapter thay thế. Điều kiện landing vẫn theo bảng dependency MVP.
- Bàn giao một lần cho TV1 bằng link PR/HEAD, interface thực tế, test và phần còn thiếu. Không yêu cầu ACK đại trà hoặc mở PR báo cáo; TV1 điều phối các owner thực sự bị ảnh hưởng và các xác nhận bắt buộc.
- Báo TV1 khi có blocker hoặc thay đổi boundary; không chờ phản hồi để làm phần độc lập đã được giao. Không mở rộng scope tùy ý.
