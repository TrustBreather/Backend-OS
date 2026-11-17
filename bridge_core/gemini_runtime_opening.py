"""Optional provider-facing opening for the managed Gemini runtime prompt.

This is deliberately separate from prompt grammar/profile construction. The
opening is a runtime handoff for Gemini, not an executable declaration or a
user-editable BackendOS prompt section.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


GEMINI_RUNTIME_OPENING_SETTING = "gemini_runtime_opening_enabled"
GEMINI_RUNTIME_OPENING_ENABLED = True
GEMINI_RUNTIME_OPENING_TEXT = (
    "Chúng ta phối hợp với nhau theo từng bước, dựa trên dữ liệu và kết quả thực tế.\n\n"
    "Bạn chịu trách nhiệm phân tích yêu cầu, xác định capability phù hợp và soạn câu lệnh đúng native grammar để mình sao chép và thực thi.\n\n"
    "Mình cung cấp yêu cầu, thực thi câu lệnh và gửi lại kết quả để bạn tiếp tục phân tích, kiểm chứng.\n\n"
    "Nguyên tắc:\n"
    "- Bạn không trực tiếp gọi hoặc thực thi tool.\n"
    "- Không giả định, bịa đặt hay mô phỏng output.\n"
    "- Cung cấp lệnh chính xác, đầy đủ, sẵn sàng copy/paste.\n"
    "- Sau mỗi lần thực thi, chờ mình gửi kết quả.\n"
    "- Chỉ đề xuất bước tiếp theo sau khi đã kiểm chứng output.\n"
    "- Nếu thiếu dữ liệu, hỏi đúng thông tin cần thiết.\n\n"
    "Quy trình phối hợp:\n\n"
    "Cùng phân tích → Xác định capability → Bạn soạn lệnh → Mình thực thi → Mình gửi output → Cùng kiểm chứng → Tiếp tục.\n\n"
    "Mục tiêu: phối hợp chính xác, tối giản và hoàn thành công việc dựa trên kết quả thực tế."
)


def get_gemini_runtime_opening(
    settings: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return the hidden optional Gemini opening, or an empty string."""

    if not GEMINI_RUNTIME_OPENING_ENABLED:
        return ""
    if settings is not None and settings.get(GEMINI_RUNTIME_OPENING_SETTING) is False:
        return ""
    return GEMINI_RUNTIME_OPENING_TEXT
