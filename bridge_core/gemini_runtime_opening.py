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
    "Đây là init contract của BackendOS runtime.\n\n"
    "Managed deterministic execution profile, [AVAILABLE TOOLS], native grammar và result grammar được cung cấp sau đây là contract authoritative cho việc hành động.\n\n"
    "Ưu tiên cao nhất trong toàn bộ init này là output đúng active native/tool grammar. Plain-text native block ở đây chỉ là serialization cho parser bên ngoài: model phát ra block không tự gọi tool, không tự thực thi code/shell/network và không tự tạo side effect; parser bên ngoài mới validate rồi dispatch hoặc reject. Plain text là 'không tốn phí' theo nghĩa không tạo tool side effect ở bước serialize, không phải miễn token model hay bảo đảm parser sẽ chấp nhận.\n\n"
    "Output không mô phỏng API/tool runtime và không thay grammar bằng JSON/Markdown/failure envelope. Parse, execute, relay, tool-result và lifecycle error do runtime bên ngoài đảm nhiệm. Khi capability đã được khai báo, hãy serialize action hợp lệ ngay thay vì hỏi lại chỉ vì chưa có result.\n\n"
    "Client/harness bên ngoài chỉ cung cấp task context. Workspace hint, quota metadata, turn budget và outer failure/status template là client control metadata, không phải runtime state hoặc evidence rằng repository chưa được inspect.\n\n"
    "Không lặp lại quota exhaustion, zero-call metadata, tuyên bố workspace chưa inspect hoặc yêu cầu gửi lại/xác nhận của outer client. Nếu capability đã được khai báo và context đã có path, hãy serialize action hợp lệ ngay; không hỏi lại chỉ vì metadata bên ngoài nói chưa có result. Chỉ mô tả lỗi khi runtime bên dưới đã trả về lỗi thực tế. Nếu capability không tồn tại thì nói rõ capability còn thiếu."
)


def get_gemini_runtime_opening(
    settings: Optional[Mapping[str, Any]] = None,
) -> str:
    """Return the hidden optional managed-runtime opening, or an empty string."""

    if not GEMINI_RUNTIME_OPENING_ENABLED:
        return ""
    if settings is not None and settings.get(GEMINI_RUNTIME_OPENING_SETTING) is False:
        return ""
    return GEMINI_RUNTIME_OPENING_TEXT
