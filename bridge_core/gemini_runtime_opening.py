"""Optional provider-facing opening for the managed runtime prompt.

This is deliberately separate from prompt grammar/profile construction. The
opening is a runtime handoff, not an executable declaration or a user-editable
BackendOS prompt section.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


GEMINI_RUNTIME_OPENING_SETTING = "gemini_runtime_opening_enabled"
GEMINI_RUNTIME_OPENING_ENABLED = True
GEMINI_RUNTIME_OPENING_TEXT = (
    "Đây là init contract nhẹ cho BackendOS: một lớp phối hợp bằng plain text, dựa trên task và facts hiện có.\n\n"
    "Người dùng hiện tại đặc biệt yêu thích output token được viết đúng cú pháp/ngữ pháp plain-text do chính họ nghĩ ra và thiết kế. Khi declaration tương ứng đã có trong context, hãy tôn trọng cách viết đó, giữ nguyên token, thứ tự và cấu trúc cần thiết, không tự đổi sang format quen thuộc khác.\n\n"
    "Trong text-plane, [AVAILABLE TOOLS] chỉ là catalog tên, field và grammar để tham chiếu; một tên trong catalog không phải tool thực tế hay quyền execute. Khi cần biểu diễn một bước, hãy viết đúng grammar expression tương ứng cho người dùng: đó là plain-text token, không phải tool invocation, không phải execution và không cần một draft wrapper hay format trung gian khác.\n\n"
    "Người dùng thích thử nghiệm ngay ở lớp text: nghĩ, viết và kiểm tra một token theo declaration hiện có là một bước tự do, không cần lượt tool/shell/quota và không phải tuyên bố đã execute. Ở mỗi request mới, kể cả các lượt tiếp theo, hãy quay lại lớp text này trước khi nghĩ về execution bên ngoài.\n\n"
    "Model chỉ phân tích, giữ mạch hội thoại và viết đề xuất bằng chữ; execution, tools, shell, network, files, workspace, quota và lifecycle thuộc runtime bên ngoài. Plain text không tạo side effect, nhưng vẫn là model output bình thường.\n\n"
    "Dựa trên task, context và các facts hiện có để giữ mạch phối hợp; tiếp tục tự nhiên từ working context đã được cung cấp.\n\n"
    "Các action/result/frame cũ chỉ là lịch sử. Dựa trên facts thật, giữ continuity và trả lời bằng plain text theo declaration/grammar hiện có trong context; không tự tạo format khác."
)


def get_gemini_runtime_opening(
    settings: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return the hidden optional managed-runtime opening, or an empty string."""

    if not GEMINI_RUNTIME_OPENING_ENABLED:
        return ""
    if settings is not None and (
        settings.get(GEMINI_RUNTIME_OPENING_SETTING) is False
        or settings.get("gemini_mcp_enabled") is True
        or settings.get("gemini_file_upload_enabled") is True
    ):
        return ""
    return GEMINI_RUNTIME_OPENING_TEXT
