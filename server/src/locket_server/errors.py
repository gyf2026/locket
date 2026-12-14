"""统一的接口错误契约(需求 28.1、28.2):稳定错误码、人类可读说明、可重试标记。

所有 JSON 错误响应的形状:

    {"error": "人类可读说明", "code": "permission_denied", "params": {...}, "retry": false}

`error` 字符串保留一个版本,兼容只读它的旧客户端;新客户端按 `code` 分支和翻译。
`params` 只放可以翻译的插值参数,不放转写内容、令牌或密钥。
"""

from __future__ import annotations

from typing import Any

from fastapi.responses import JSONResponse

ERROR_HEADER = "X-Locket-Error"
RETRY_HEADER = "X-Locket-Retry"

STATUS_CODES: dict[int, str] = {
    400: "invalid_input",
    401: "token_required",
    403: "permission_denied",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "invalid_input",
    429: "rate_limited",
    500: "server_error",
    502: "upstream_error",
    503: "service_unavailable",
}

# 明确不可重试的 5xx:服务端已经暂停或关闭了这个通道,重试没有意义。
NO_RETRY_CODES = frozenset({"recording_paused", "recording_disabled"})

RECORDING_MESSAGES_EN: dict[str, str] = {
    "recording_unauthorized": "A recording upload token is required",
    "recording_forbidden": "This token has no recording upload permission",
    "recording_paused": "Recording is paused",
    "recording_disabled": "Recording is paused",
    "recording_storage_full": "Free space on the recording server to resume uploads",
    "recording_unavailable": "Recording service is temporarily unavailable",
    "invalid_recording": "Invalid recording data",
    "recording_too_large": "Recording is too long",
    "recording_conflict": "This recording was already saved",
    "pairing_expired": "The pairing link has expired",
    "pairing_conflict": "The pairing link was already used",
}

# 状态接口里 paused_reason 的取值:比错误码短,客户端直接拿来显示原因。
PAUSE_REASONS: dict[str, str] = {"recording_paused": "paused", "recording_disabled": "disabled"}


def wants_english(headers: Any) -> bool:
    """请求头 Accept-Language 以 en 开头时,说明文字用英文(需求 28.6)。"""
    try:
        value = str(headers.get("accept-language") or "")
    except AttributeError:
        return False
    return value.strip().lower().startswith("en")


def recording_message(code: str, headers: Any = None) -> str:
    """录音通道的说明文字:按请求语言选中文或英文,没有对应文案时回退到中文。"""
    if headers is not None and wants_english(headers):
        return RECORDING_MESSAGES_EN.get(code, RECORDING_MESSAGES.get(code, "Recording request failed"))
    return RECORDING_MESSAGES.get(code, "录音请求失败")

# 录音通道的错误说明。旧客户端只读状态码和 X-Locket-Error 头,这里只是给人和新客户端看的。
RECORDING_MESSAGES: dict[str, str] = {
    "recording_unauthorized": "需要录音上传令牌",
    "recording_forbidden": "令牌没有录音上传权限",
    "recording_paused": "录音接入已暂停",
    "recording_disabled": "录音接入已暂停",
    "recording_storage_full": "后端磁盘空间不足，请释放空间后重试",
    "recording_unavailable": "录音服务暂时不可用",
    "invalid_recording": "录音数据无效",
    "recording_too_large": "录音太长",
    "recording_conflict": "这段录音已经保存过",
    "pairing_expired": "配对链接已失效",
    "pairing_conflict": "配对链接已被使用",
}


class Utf8JSONResponse(JSONResponse):
    """显式声明 charset。没有 charset 时 Windows PowerShell 5 等客户端会按 Latin-1 解码中文。"""

    media_type = "application/json; charset=utf-8"


def code_for_status(status: int) -> str:
    return STATUS_CODES.get(status, "server_error" if status >= 500 else "invalid_input")


def retry_for(status: int, code: str) -> bool:
    """默认按状态码判断:4xx 不重试,5xx 和限流可以重试;明确暂停或关闭的通道不重试。"""
    if code in NO_RETRY_CODES:
        return False
    return status >= 500 or status == 429


def error_body(
    code: str,
    message: str,
    params: dict[str, Any] | None = None,
    retry: bool | None = None,
    status: int | None = None,
) -> dict[str, Any]:
    """统一的错误响应体。`status` 只用来推断 `retry`,不写进 body。"""
    resolved = retry_for(status if status is not None else 400, code) if retry is None else retry
    body: dict[str, Any] = {"error": message, "code": code, "retry": resolved}
    if params:
        body["params"] = params
    return body


def json_error(
    status: int,
    code: str,
    message: str,
    *,
    params: dict[str, Any] | None = None,
    retry: bool | None = None,
    headers: dict[str, str] | None = None,
    extra: dict[str, Any] | None = None,
) -> Utf8JSONResponse:
    """带统一 body 的错误响应。4xx 且不可重试时加 `X-Locket-Retry: no`;`extra` 合并进 body。"""
    resolved = retry_for(status, code) if retry is None else retry
    body = error_body(code, message, params, resolved)
    body.update(extra or {})
    out = dict(headers or {})
    if not resolved and status < 500:
        out[RETRY_HEADER] = "no"
    return Utf8JSONResponse(body, status_code=status, headers=out)
