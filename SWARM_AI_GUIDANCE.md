# SWARM AI AGENT GUIDANCE (CHỈ DẪN CHO AI AGENT)

Tài liệu này cung cấp kiến thức nền tảng để các AI Agent (như ChatGPT, Gemini, hoặc Coding Assistants) hiểu và điều phối hệ thống Swarm của Backend-OS một cách chính xác.

## 1. Kiến trúc Tổng quan (System Overview)
Hệ thống Swarm là một Orchestrator phân tán, cho phép Hub (OpenAI/Cloud AI) điều phối các Worker (Browser Extensions) thực hiện các tác vụ trình duyệt phức tạp.

- **Hub**: Bộ não điều phối (gọi endpoint `/v1/swarm/dispatch`).
- **Engine**: Lõi xử lý trạng thái (SwarmEngine).
- **Worker**: Các Tab trình duyệt thực thi lệnh (Inject Prompt).

## 2. Giao thức Mission-First (Cực kỳ quan trọng)
Để tránh lỗi Race Condition (tranh chấp thời gian), hệ thống bắt buộc phải tuân theo luồng **Mission-First**.

### Vấn đề cần hiểu:
Khi một Worker mới được cấp phát (Provision), tốc độ nó online và hỏi việc (`/pending_tasks`) thường nhanh hơn tốc độ Hub xử lý xong request. Nếu Mission chưa được tạo trong Engine, Worker sẽ thấy trống không.

### Giải pháp Mission-First:
1. **Mission Creation First**: Hệ thống tạo `SwarmMission` cùng các `SwarmTask` (ở trạng thái pending) ngay khi nhận request từ Hub.
2. **Synchronous Blocking**: Backend chặn request của Hub và chờ Worker đăng ký (`/register`).
3. **Lazy Binding**: Khi Worker xuất hiện, Engine khớp Tab ID vào Mission đã chờ sẵn.
4. **Immediate Injection**: Đảm bảo Worker lấy được Instruction ngay lần truyền tin đầu tiên.

## 3. Chỉ dẫn Điều phối (Orchestration Rules)
Khi bạn (AI Agent) đóng vai trò là Hub, hãy tuân thủ các quy tắc sau:

- **Sử dụng `auto_provision: true`**: Khi bạn muốn mở một vai trò mới (Role) mà chưa có Tab ID cụ thể. Backend sẽ treo request cho đến khi Tab đó online (Tối đa 30s).
- **Role-based Assignment**: Giao việc qua Role Name (ví dụ: `"tab_id": "researcher"`) thay vì số cứng nếu không chắc chắn về Tab ID.
- **Đọc `resolved_ids`**: Phản hồi HTTP sẽ trả về bản đồ ánh xạ `Role -> Tab ID`. Hãy lưu lại các ID này để điều phối chính xác trong các bước (Step) tiếp theo.
- **Xử lý Timeout**: Nếu nhận được `status: ok` nhưng `tasks_queued_immediate: 0`, có nghĩa là Worker chưa kịp online trong 30s. Hãy thử Dispatch lại hoặc thông báo lỗi cho người dùng.

## 4. Cấu trúc Dispatch chuẩn
```json
{
  "mission_id": "uuid_unique",
  "auto_provision": true,
  "assignments": [
    {
      "tab_id": "role_name_here",
      "instruction": "Detailed prompt for worker",
      "submit_enabled": true
    }
  ]
}
```

---
*Tài liệu này giúp các Agent hiểu cách "bắt tay" (handshake) với Backend-OS Swarm một cách tin cậy nhất.*
