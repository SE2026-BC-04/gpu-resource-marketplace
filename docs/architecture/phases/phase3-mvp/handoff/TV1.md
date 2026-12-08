# TV1 — System Integration & Team Coordination
Trạng thái: kế hoạch MVP đã được TV1 chọn; chỉ triển khai phạm vi được giao riêng, giữ điều kiện dependency/landing và chưa nghiệm thu tích hợp.

| Đợt | Delivery | Kết quả |
|---|---|---|
| 1 | A-BASE, A-SUP, A-RPC, A-UI | Baseline Phase 2, supervisor, RPC/Anvil, shell chung |
| 2 | A-RELAY, A-IDX, A-RUN, A-OPS | Relayer, indexer, admission/maintenance, health/CI |
| 3 | A-COMP, A-ADMIN, A-ACC, A-RC | Tích hợp, Admin, benchmark/recovery, RC |

Ưu tiên bàn giao RPC/projection/runtime contract cho TV2/3/4/5 và shell cho TV4/5. Tích hợp sau khi các predecessor tương ứng đủ; không đợi cả đợt nếu delivery độc lập đã sẵn sàng.

## Điều phối mới
- Dùng một bảng tiến độ chung: owner, delivery, trạng thái, dependency, PR/HEAD, blocker, quyết định. Không tạo thêm PR quản lý.
- Giao phạm vi đủ lớn một lần; chốt interface tối thiểu, quyền sửa path và việc tiếp theo. Ưu tiên ABI, pricing, persistence, storage, wallet và admission để mở đường cho nhóm.
- Khi có blocker, chọn một hướng: làm rõ interface, giao owner sửa, đổi thứ tự hoặc thu gọn phần không bắt buộc. Chỉ gọi người bị ảnh hưởng; không yêu cầu cả nhóm review docs/ACK.
- Thành viên tự xử lý chi tiết trong phạm vi đã giao. TV1 tập trung quyết định cross-owner, integration và landing, không duyệt từng test/commit.
- Mỗi ngày hoặc khi có thay đổi đáng kể: cập nhật tiến độ và giao việc tiếp theo; nếu có blocker khẩn, xử lý ngay. Chốt các xác nhận bắt buộc qua một lần bàn giao, không lặp thủ tục.
