"""MCP OAuth 2.1 Authorization Server + RFC 9728 Protected Resource Metadata.

Enables remote OAuth-only MCP clients (Gemini Web, Claude Web, ChatGPT, MCP Inspector, etc.)
to discover authorization metadata, optionally register dynamically (RFC 7591), obtain owner
consent at /oauth/authorize, and exchange PKCE-protected codes for short-lived access tokens
(`lko_...`) and rotating refresh tokens (`lkr_...`).

OAuth tokens are strictly scoped to `/mcp` (checked via `Store.verify_mcp_token`). Existing
static Bearer tokens (`lk_...`) remain 100% compatible on `/mcp` and all other APIs.
"""

from __future__ import annotations

import base64
import html
import json
import re
import secrets
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, unquote_plus, urlencode, urlparse, urlunparse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from .config import SESSION_COOKIE, SESSION_TTL_S, make_session, verify_password, verify_session
from .errors import Utf8JSONResponse
from .network import is_local_request
from .permissions import INFO_CATEGORIES, validate_scopes
from .service import InvalidInput
from .store import OAuthError, Store, _hash_token, oauth_resource_matches

if TYPE_CHECKING:
    from .admin import AdminService

LOOPBACK_NAMES = {"localhost", "127.0.0.1", "[::1]"}
CSRF_COOKIE = "locket-oauth-csrf"
MAX_FORM_BYTES = 32 * 1024
MAX_JSON_BYTES = 32 * 1024
MAX_REDIRECT_URIS = 32
MAX_REDIRECT_URI_LEN = 2048
MAX_CLIENT_NAME_LEN = 80
DEFAULT_HOST = "127.0.0.1:8765"

_HOST_RE = re.compile(r"^(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.\-]+)(?::[0-9]{1,5})?$")
_PKCE_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9\-_]{43,128}$")
_TOKEN_NAME_CLEAN_RE = re.compile(r"[^A-Za-z0-9._-]+")
_TOKEN_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, MCP-Protocol-Version",
    "Cache-Control": "no-store",
}

# Note: intentionally NO `form-action 'self'` so Chrome follows 303 redirects to external redirect_uris.
AUTHORIZE_CSP = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
AUTHORIZE_HEADERS = {
    "Content-Security-Policy": AUTHORIZE_CSP,
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

PRESET_SCOPES: dict[str, list[str]] = {
    "standard": [
        "profile:read", "profile:write",
        "work:read", "work:write",
        "commitments:read", "commitments:write",
        "memory:read", "memory:write",
        "transcript:read",
        "delete:own",
    ],
    "readonly": [
        "profile:read",
        "work:read",
        "commitments:read",
        "memory:read",
        "transcript:read",
    ],
    "work": [
        "work:read", "work:write",
        "commitments:read", "commitments:write",
    ],
}

FORBIDDEN_OAUTH_SCOPES = frozenset({"owner", "admin", "delete:any", "read", "write", "delete"})
ALLOWED_OAUTH_CUSTOM_SCOPES = frozenset(
    {f"{cat}:{action}" for cat in INFO_CATEGORIES for action in ("read", "write")}
    | {"delete:own", "sensitive:read", "sensitive:write", "sensitive:edit"}
)
DESKTOP_CLIENT_TYPES = frozenset({"macos", "windows", "desktop-console"})


# ---- Origin / URL helpers ----


def _host_without_port(host: str) -> str:
    h = host.strip().lower()
    if h.startswith("["):
        return h.split("]", 1)[0] + "]"
    return h.rsplit(":", 1)[0] if ":" in h else h


def _strip_default_port(scheme: str, host: str) -> str:
    h = host.strip().lower()
    if scheme == "https" and h.endswith(":443") and not h.startswith("["):
        return h[:-4]
    if scheme == "http" and h.endswith(":80") and not h.startswith("["):
        return h[:-3]
    if scheme == "https" and h.endswith("]:443"):
        return h[:-4]
    if scheme == "http" and h.endswith("]:80"):
        return h[:-3]
    return h


def _header_get(headers: Mapping[str, str], name: str) -> str:
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return ""


def _clean_origin(raw: str) -> str:
    if not raw:
        return ""
    parsed = urlparse(raw.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    if not _HOST_RE.fullmatch(parsed.netloc):
        return ""
    return f"{parsed.scheme}://{_strip_default_port(parsed.scheme, parsed.netloc)}"


def request_origin(
    headers: Mapping[str, str],
    scheme: str,
    netloc: str,
    *,
    fallback_public_url: str = "",
) -> str:
    """Resolve canonical public origin (`scheme://host[:port]`, no trailing slash)."""
    fallback = _clean_origin(fallback_public_url)
    raw_host = _header_get(headers, "x-forwarded-host").split(",", 1)[0].strip()
    if not raw_host:
        raw_host = _header_get(headers, "host").strip()
    if not raw_host:
        raw_host = (netloc or "").strip()

    if not raw_host or not _HOST_RE.fullmatch(raw_host):
        return fallback or f"http://{DEFAULT_HOST}"

    fwd_proto = _header_get(headers, "x-forwarded-proto").split(",", 1)[0].strip().lower()
    if fwd_proto in ("http", "https"):
        proto = fwd_proto
    elif _header_get(headers, "tailscale-funnel-request"):
        proto = "https"
    elif fallback.startswith("https://") and _strip_default_port("https", raw_host) == urlparse(fallback).netloc.lower():
        proto = "https"
    else:
        proto = scheme.lower() if scheme.lower() in ("http", "https") else "http"

    return f"{proto}://{_strip_default_port(proto, raw_host)}"


def request_origin_from_scope(scope: Mapping[str, Any], *, fallback_public_url: str = "") -> str:
    """ASGI scope wrapper for `BearerGuard`."""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    scheme = str(scope.get("scheme") or "http")
    server = scope.get("server")
    netloc = ""
    if isinstance(server, (tuple, list)) and len(server) == 2 and server[0]:
        netloc = f"{server[0]}:{server[1]}" if server[1] else str(server[0])
    return request_origin(headers, scheme, netloc, fallback_public_url=fallback_public_url)


def resource_metadata_url(origin: str) -> str:
    return f"{origin}/.well-known/oauth-protected-resource/mcp"


def validate_redirect_uri(uri: str) -> str:
    """Validate an OAuth redirect_uri: HTTPS or loopback HTTP, no fragment, <=2048 chars."""
    if not isinstance(uri, str):
        raise OAuthError("invalid_redirect_uri", "redirect_uri must be a string")
    value = uri.strip()
    if not value or len(value) > MAX_REDIRECT_URI_LEN:
        raise OAuthError("invalid_redirect_uri", "redirect_uri is empty or too long")
    parsed = urlparse(value)
    if parsed.fragment:
        raise OAuthError("invalid_redirect_uri", "redirect_uri must not contain a fragment")
    if parsed.username is not None or parsed.password is not None:
        raise OAuthError("invalid_redirect_uri", "redirect_uri must not contain userinfo")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise OAuthError("invalid_redirect_uri", "redirect_uri must include a hostname")
    if parsed.scheme == "https":
        return value
    if parsed.scheme == "http" and hostname in ("localhost", "127.0.0.1", "::1"):
        return value
    raise OAuthError("invalid_redirect_uri", "redirect_uri must use https (or http on localhost/127.0.0.1/[::1])")


def _append_query(uri: str, params: Mapping[str, str]) -> str:
    parsed = urlparse(uri)
    existing = parse_qsl(parsed.query, keep_blank_values=True)
    existing.extend((k, v) for k, v in params.items() if v is not None)
    return urlunparse(parsed._replace(query=urlencode(existing)))


def _client_redirect_uri(client: dict[str, Any], requested: str) -> str:
    registered: list[str] = list(client.get("redirect_uris") or [])
    if requested:
        if requested not in registered:
            raise OAuthError("invalid_redirect_uri", "redirect_uri is not registered for this client")
        return requested
    if len(registered) == 1:
        return registered[0]
    raise OAuthError("invalid_redirect_uri", "redirect_uri is required when client has multiple registered URIs")


def _want_en(headers: Mapping[str, str]) -> bool:
    lang = _header_get(headers, "accept-language").strip().lower()
    return lang.startswith("en")


def _sanitize_conn_name(raw: str, fallback: str = "oauth-agent") -> str:
    cleaned = _TOKEN_NAME_CLEAN_RE.sub("-", (raw or "").strip().lower()).strip("._-")
    if not cleaned:
        cleaned = _TOKEN_NAME_CLEAN_RE.sub("-", fallback.lower()).strip("._-") or "oauth-agent"
    return cleaned[:40]


def _oauth_error_response(err: OAuthError, *, cors: bool = False, extra_headers: Mapping[str, str] | None = None) -> JSONResponse:
    headers: dict[str, str] = {"Cache-Control": "no-store", "Pragma": "no-cache"}
    if cors:
        headers.update(CORS_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    return Utf8JSONResponse(
        {"error": err.error, "error_description": err.description},
        status_code=err.status,
        headers=headers,
    )


def _cors_preflight(methods: list[str]) -> Response:
    return Response(
        status_code=204,
        headers={**CORS_HEADERS, "Access-Control-Allow-Methods": ", ".join(methods)},
    )


async def _read_bounded(request: Request, max_bytes: int) -> bytes:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > max_bytes:
            raise OAuthError("invalid_request", "Request body too large", status=413)
        raw.extend(chunk)
    return bytes(raw)


async def _read_json(request: Request) -> dict[str, Any]:
    raw = await _read_bounded(request, MAX_JSON_BYTES)
    if not raw:
        raise OAuthError("invalid_client_metadata", "Request body must be a JSON object")
    try:
        data = json.loads(raw)
    except ValueError:
        raise OAuthError("invalid_client_metadata", "Request body must be valid JSON") from None
    if not isinstance(data, dict):
        raise OAuthError("invalid_client_metadata", "Request body must be a JSON object")
    return data


async def _read_form(request: Request) -> list[tuple[str, str]]:
    raw = await _read_bounded(request, MAX_FORM_BYTES)
    if not raw:
        return []
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise OAuthError("invalid_request", "Form body must be UTF-8") from None
    return parse_qsl(text, keep_blank_values=True)


def _form_dict(pairs: list[tuple[str, str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in pairs:
        out[k] = v
    return out


def _form_list(pairs: list[tuple[str, str]], key: str) -> list[str]:
    return [v for k, v in pairs if k == key]


# ---- Client auth (RFC 6749 §2.3.1) ----


def _authenticate_client(
    store: Store,
    headers: Mapping[str, str],
    form: Mapping[str, str],
) -> dict[str, Any]:
    auth_header = _header_get(headers, "authorization")
    has_basic = auth_header.lower().startswith("basic ")
    basic_id = ""
    basic_secret = ""
    if has_basic:
        encoded = auth_header[6:].strip()
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
        except Exception:  # noqa: BLE001
            raise OAuthError(
                "invalid_client", "Invalid Basic authorization header",
                status=401,
            ) from None
        if ":" not in decoded:
            raise OAuthError("invalid_client", "Invalid Basic authorization header", status=401)
        raw_id, raw_secret = decoded.split(":", 1)
        basic_id = unquote_plus(raw_id)
        basic_secret = unquote_plus(raw_secret)

    form_id = (form.get("client_id") or "").strip()
    form_secret = form.get("client_secret")

    if has_basic and form_secret is not None:
        raise OAuthError("invalid_request", "Must not supply client credentials via both Basic header and form body")
    if has_basic and form_id and form_id != basic_id:
        raise OAuthError("invalid_request", "client_id mismatch between Basic header and form body")

    client_id = basic_id if has_basic else form_id
    client_secret = basic_secret if has_basic else (form_secret or "")
    if not client_id:
        raise OAuthError("invalid_client", "client_id is required", status=401)

    client = store.get_oauth_client(client_id)
    if client is None:
        raise OAuthError("invalid_client", "Unknown or revoked client_id", status=401)

    stored_hash = client.get("client_secret_hash") or ""
    if stored_hash:
        if not client_secret or not secrets.compare_digest(_hash_token(client_secret), stored_hash):
            raise OAuthError("invalid_client", "Invalid client_secret", status=401)
    return client


# ---- HTML Consent / Error Pages (pure HTML, no JS) ----


_STYLE = """
:root{color-scheme:light dark;--bg:#f6f5f2;--card:#fff;--fg:#1c1b19;--muted:#66625b;--line:#e3dfd7;--accent:#c2571a;--accent-fg:#fff;--danger:#b42318;--soft:#f0ede6}
@media(prefers-color-scheme:dark){:root{--bg:#151412;--card:#1f1d1a;--fg:#f2efe9;--muted:#aba59a;--line:#33302b;--accent:#e07a3f;--accent-fg:#151412;--soft:#2a2723}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;padding:24px;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
main{width:100%;max-width:520px;background:var(--card);border:1px solid var(--line);border-radius:16px;padding:26px;box-shadow:0 8px 30px rgba(0,0,0,.06)}
h1{margin:0 0 6px;font-size:20px;line-height:1.3}
h2{margin:16px 0 8px;font-size:14px;color:var(--muted);font-weight:600}
p{margin:6px 0;color:var(--muted);font-size:14px}
.meta{margin:14px 0;padding:12px;border-radius:10px;background:var(--soft);font-size:13px;word-break:break-all}
.meta div{margin:2px 0}.meta b{color:var(--fg)}
.err{margin:12px 0;padding:10px 12px;border-radius:8px;border:1px solid color-mix(in srgb,var(--danger) 40%,transparent);color:var(--danger);background:color-mix(in srgb,var(--danger) 8%,transparent);font-size:13px}
label.field{display:block;margin:10px 0}
label.field span{display:block;font-size:13px;font-weight:500;margin-bottom:4px}
input[type=text],input[type=password],select{width:100%;padding:9px 11px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:inherit;font-size:14px}
fieldset{border:1px solid var(--line);border-radius:10px;padding:10px 12px;margin:12px 0}
legend{padding:0 6px;font-size:13px;color:var(--muted);font-weight:600}
label.opt{display:flex;gap:8px;align-items:flex-start;margin:6px 0;font-size:14px;cursor:pointer}
label.opt small{display:block;color:var(--muted);font-size:12px}
details{margin:8px 0 4px;padding:8px 10px;border-radius:8px;background:var(--soft)}
summary{cursor:pointer;font-size:13px;font-weight:500}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-top:8px;font-size:13px}
.grid label{display:flex;gap:6px;align-items:center}
.actions{display:flex;flex-direction:row-reverse;gap:10px;justify-content:flex-start;margin-top:20px}
button{padding:10px 18px;border-radius:10px;border:1px solid var(--line);background:var(--card);color:var(--fg);font:inherit;font-weight:600;cursor:pointer}
button.primary{background:var(--accent);color:var(--accent-fg);border-color:var(--accent)}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
"""


def _render_error_page(title: str, message: str, *, status: int = 400) -> HTMLResponse:
    body = f"""<!doctype html>
<html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)} · Locket</title><style>{_STYLE}</style></head>
<body><main>
<h1>{html.escape(title)}</h1>
<div class="err">{html.escape(message)}</div>
</main></body></html>"""
    return HTMLResponse(body, status_code=status, headers=AUTHORIZE_HEADERS)


def _render_consent_page(
    *,
    en: bool,
    origin: str,
    client: dict[str, Any],
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    scope: str,
    resource: str,
    csrf_token: str,
    is_owner_authed: bool,
    has_password: bool,
    existing_tokens: list[dict[str, str]],
    default_conn_name: str,
    error: str = "",
    status: int = 200,
) -> HTMLResponse:
    def t(zh: str, en_text: str) -> str:
        return en_text if en else zh

    client_name = str(client.get("client_name") or client["client_id"])
    redirect_host = urlparse(redirect_uri).netloc
    mcp_endpoint = f"{origin}/mcp"
    err_html = f'<div class="err" role="alert">{html.escape(error)}</div>' if error else ""

    auth_section = ""
    if not is_owner_authed:
        pw_field = ""
        if has_password:
            pw_field = (
                f'<label class="field"><span>{html.escape(t("控制台密码", "Console password"))}</span>'
                '<input type="password" name="password" autocomplete="current-password"></label>'
            )
        token_label = t("Owner 令牌（备用）", "Owner token (fallback)") if has_password else t("Owner 令牌", "Owner token")
        auth_section = f"""
<fieldset>
  <legend>{html.escape(t("验证本人身份", "Verify owner identity"))}</legend>
  <p>{html.escape(t("请输入控制台密码或 Owner 令牌以确认授权。", "Enter your console password or owner token to approve this connection."))}</p>
  {pw_field}
  <label class="field"><span>{html.escape(token_label)}</span>
    <input type="password" name="owner_token" placeholder="lk_..." autocomplete="off">
  </label>
</fieldset>"""

    existing_section = ""
    if is_owner_authed and existing_tokens:
        options = "".join(
            f'<option value="{html.escape(item["name"])}">{html.escape(item["label"])} ({html.escape(item["name"])})</option>'
            for item in existing_tokens
        )
        existing_section = f"""
  <label class="opt">
    <input type="radio" name="bind_mode" value="existing">
    <span><b>{html.escape(t("绑定已有 Agent 接入", "Bind to an existing agent connection"))}</b>
      <small>{html.escape(t("复用已有接入的权限与项目范围。", "Reuse an existing connection’s scopes and project restrictions."))}</small>
    </span>
  </label>
  <label class="field"><span>{html.escape(t("选择已有接入", "Existing connection"))}</span>
    <select name="existing_name">{options}</select>
  </label>"""

    custom_boxes = []
    for cat, zh_cat, en_cat in (
        ("profile", "画像", "Profile"),
        ("work", "工作项目", "Work"),
        ("commitments", "待办承诺", "Commitments"),
        ("memory", "记忆摘要", "Memory"),
        ("transcript", "录音转写", "Transcript"),
    ):
        for action, zh_act, en_act in (("read", "读", "read"), ("write", "写", "write")):
            sc = f"{cat}:{action}"
            custom_boxes.append(
                f'<label><input type="checkbox" name="scope" value="{sc}"> {html.escape(t(zh_cat + zh_act, en_cat + " " + en_act))}</label>'
            )
    for sc, zh_lbl, en_lbl in (
        ("delete:own", "删除自己创建", "Delete own"),
        ("sensitive:read", "敏感信息读取", "Sensitive read"),
        ("sensitive:write", "敏感信息写入", "Sensitive write"),
        ("sensitive:edit", "敏感信息修改", "Sensitive edit"),
    ):
        custom_boxes.append(
            f'<label><input type="checkbox" name="scope" value="{sc}"> {html.escape(t(zh_lbl, en_lbl))}</label>'
        )

    hidden_fields = "".join(
        f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">'
        for k, v in (
            ("client_id", client["client_id"]),
            ("redirect_uri", redirect_uri),
            ("state", state),
            ("code_challenge", code_challenge),
            ("code_challenge_method", code_challenge_method),
            ("scope_req", scope),
            ("resource", resource),
            ("csrf_token", csrf_token),
        )
    )

    body = f"""<!doctype html>
<html lang="{'en' if en else 'zh-CN'}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(t("授权连接 Locket MCP", "Authorize Locket MCP"))}</title>
<style>{_STYLE}</style></head>
<body><main>
<h1>{html.escape(t("授权连接 Locket MCP", "Authorize Locket MCP"))}</h1>
<p>{html.escape(t("请确认是否允许此应用通过 OAuth 访问你的 Locket MCP 服务。", "Confirm whether to allow this application to access your Locket MCP server via OAuth."))}</p>
<div class="meta">
  <div><b>{html.escape(t("应用名称", "Application"))}:</b> {html.escape(client_name)}</div>
  <div><b>{html.escape(t("回调域名", "Redirect host"))}:</b> <code>{html.escape(redirect_host)}</code></div>
  <div><b>{html.escape(t("MCP 地址", "MCP endpoint"))}:</b> <code>{html.escape(mcp_endpoint)}</code></div>
</div>
{err_html}
<form method="post" action="/oauth/authorize">
  {hidden_fields}
  {auth_section}
  <fieldset>
    <legend>{html.escape(t("目标接入", "Connection target"))}</legend>
    <label class="opt">
      <input type="radio" name="bind_mode" value="new" checked>
      <span><b>{html.escape(t("创建新的 Agent 接入", "Create a new agent connection"))}</b>
        <small>{html.escape(t("随时可在控制台「Agent 与令牌」中暂停或撤销。", "You can pause or revoke it anytime in the console."))}</small>
      </span>
    </label>
    <label class="field"><span>{html.escape(t("接入名称", "Connection name"))}</span>
      <input type="text" name="connection_name" maxlength="40" value="{html.escape(default_conn_name)}">
    </label>
    {existing_section}
  </fieldset>
  <fieldset>
    <legend>{html.escape(t("权限预设（新建接入时生效）", "Permissions (for new connections)"))}</legend>
    <label class="opt"><input type="radio" name="preset" value="standard" checked>
      <span><b>{html.escape(t("标准（推荐）", "Standard (recommended)"))}</b>
        <small>{html.escape(t("画像/工作/待办/记忆读写，转写只读，可删自己创建的记录。", "Read/write profile, work, commitments, memory; read transcripts; delete own."))}</small>
      </span></label>
    <label class="opt"><input type="radio" name="preset" value="readonly">
      <span><b>{html.escape(t("只读", "Read-only"))}</b>
        <small>{html.escape(t("仅读取画像、工作、待办、记忆与转写。", "Read-only access to profile, work, commitments, memory, and transcripts."))}</small>
      </span></label>
    <label class="opt"><input type="radio" name="preset" value="work">
      <span><b>{html.escape(t("仅工作与待办", "Work & commitments only"))}</b>
        <small>{html.escape(t("工作项目与待办承诺读写。", "Read/write work projects and commitments."))}</small>
      </span></label>
    <label class="opt"><input type="radio" name="preset" value="custom">
      <span><b>{html.escape(t("自定义", "Custom"))}</b>
        <small>{html.escape(t("按下方勾选授予；OAuth 不授予 owner、admin 或 delete:any。", "Use the checkboxes below. OAuth never grants owner, admin, or delete:any."))}</small>
      </span></label>
    <details>
      <summary>{html.escape(t("展开自定义权限选项", "Show custom permission checkboxes"))}</summary>
      <div class="grid">{''.join(custom_boxes)}</div>
    </details>
  </fieldset>
  <div class="actions">
    <button type="submit" name="action" value="approve" class="primary">{html.escape(t("允许授权", "Authorize"))}</button>
    <button type="submit" name="action" value="deny">{html.escape(t("拒绝", "Deny"))}</button>
  </div>
</form>
</main></body></html>"""
    return HTMLResponse(body, status_code=status, headers=AUTHORIZE_HEADERS)


def _list_bindable_tokens(store: Store) -> list[dict[str, str]]:
    device_names = {d.name for d in store.list_devices()}
    out: list[dict[str, str]] = []
    for tok in store.list_tokens():
        if tok.revoked_at:
            continue
        if "owner" in tok.scopes or tok.name in device_names or tok.client in DESKTOP_CLIENT_TYPES:
            continue
        out.append({"name": tok.name, "label": tok.display_name or tok.name})
    return out


def _resolve_oauth_scopes(preset: str, selected: list[str]) -> list[str]:
    if preset in PRESET_SCOPES:
        return list(PRESET_SCOPES[preset])
    if preset == "custom":
        cleaned = [s.strip() for s in selected if s.strip()]
        if not cleaned:
            raise ValueError("请至少选择一项自定义权限")
        if any(s in FORBIDDEN_OAUTH_SCOPES or s not in ALLOWED_OAUTH_CUSTOM_SCOPES for s in cleaned):
            raise ValueError("OAuth 授权不允许授予 owner、admin、delete:any 或旧版聚合权限")
        return sorted(validate_scopes(cleaned, allow_owner=False))
    raise ValueError("无效的权限预设")


# ---- Router factory ----


def oauth_router(
    store: Store,
    admin: AdminService,  # noqa: ARG001 - reserved for consistency with other routers
    *,
    public_url_fn: Callable[[], str],
    require_token_fn: Callable[[], bool],
    password_hash_fn: Callable[[], str],
) -> APIRouter:
    router = APIRouter()

    def _origin(request: Request) -> str:
        return request_origin(
            request.headers,
            request.url.scheme,
            request.url.netloc,
            fallback_public_url=public_url_fn() or "",
        )

    def _is_owner_authed(request: Request) -> bool:
        pw_hash = (password_hash_fn() or "").strip()
        if pw_hash and verify_session(request.cookies.get(SESSION_COOKIE, ""), pw_hash):
            return True
        if not pw_hash and not require_token_fn():
            client_host = request.client.host if request.client else None
            if is_local_request(client_host, request.headers):
                if _host_without_port(request.headers.get("host", "")) in LOOPBACK_NAMES:
                    return True
        return False

    def _validate_authz_params(
        client: dict[str, Any],
        origin: str,
        *,
        response_type: str,
        code_challenge: str,
        code_challenge_method: str,
        resource: str,
    ) -> str | None:
        """Validate redirectable authorization parameters; returns OAuth error code or None."""
        if response_type != "code":
            return "unsupported_response_type"
        require_pkce = client.get("source") == "dynamic" or client.get("token_endpoint_auth_method") == "none"
        if require_pkce and not code_challenge:
            return "invalid_request"
        if code_challenge:
            if code_challenge_method != "S256":
                return "invalid_request"
            if not _PKCE_CHALLENGE_RE.fullmatch(code_challenge):
                return "invalid_request"
        if resource and not oauth_resource_matches(f"{origin}/mcp", resource):
            return "invalid_target"
        return None

    # ---- Discovery metadata (RFC 9728 & RFC 8414) ----

    def _protected_resource_metadata(request: Request) -> Response:
        origin = _origin(request)
        return Utf8JSONResponse(
            {
                "resource": f"{origin}/mcp",
                "authorization_servers": [origin],
                "scopes_supported": ["mcp"],
                "bearer_methods_supported": ["header"],
                "resource_name": "Locket",
            },
            headers={**CORS_HEADERS, "Access-Control-Allow-Methods": "GET, OPTIONS"},
        )

    @router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    async def prm_mcp(request: Request) -> Response:
        return _protected_resource_metadata(request)

    @router.options("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    async def prm_mcp_options() -> Response:
        return _cors_preflight(["GET", "OPTIONS"])

    @router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
    async def prm_root(request: Request) -> Response:
        return _protected_resource_metadata(request)

    @router.options("/.well-known/oauth-protected-resource", include_in_schema=False)
    async def prm_root_options() -> Response:
        return _cors_preflight(["GET", "OPTIONS"])

    @router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    async def as_metadata(request: Request) -> Response:
        origin = _origin(request)
        return Utf8JSONResponse(
            {
                "issuer": origin,
                "authorization_endpoint": f"{origin}/oauth/authorize",
                "token_endpoint": f"{origin}/oauth/token",
                "registration_endpoint": f"{origin}/oauth/register",
                "revocation_endpoint": f"{origin}/oauth/revoke",
                "scopes_supported": ["mcp"],
                "response_types_supported": ["code"],
                "response_modes_supported": ["query"],
                "grant_types_supported": ["authorization_code", "refresh_token"],
                "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
                "revocation_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
                "code_challenge_methods_supported": ["S256"],
                "authorization_response_iss_parameter_supported": True,
            },
            headers={**CORS_HEADERS, "Access-Control-Allow-Methods": "GET, OPTIONS"},
        )

    @router.options("/.well-known/oauth-authorization-server", include_in_schema=False)
    async def as_metadata_options() -> Response:
        return _cors_preflight(["GET", "OPTIONS"])

    # ---- Dynamic Client Registration (RFC 7591) ----

    @router.post("/oauth/register", include_in_schema=False)
    async def register(request: Request) -> Response:
        try:
            body = await _read_json(request)
            raw_uris = body.get("redirect_uris")
            if not isinstance(raw_uris, list) or not raw_uris:
                raise OAuthError("invalid_redirect_uri", "redirect_uris must be a non-empty list")
            if len(raw_uris) > MAX_REDIRECT_URIS:
                raise OAuthError("invalid_redirect_uri", f"At most {MAX_REDIRECT_URIS} redirect_uris are allowed")
            redirect_uris: list[str] = []
            for item in raw_uris:
                validated = validate_redirect_uri(item)
                if validated not in redirect_uris:
                    redirect_uris.append(validated)

            raw_name = body.get("client_name")
            if raw_name is not None and not isinstance(raw_name, str):
                raise OAuthError("invalid_client_metadata", "client_name must be a string")
            client_name = (raw_name or "").strip()[:MAX_CLIENT_NAME_LEN] or (urlparse(redirect_uris[0]).hostname or "MCP Client")

            raw_grants = body.get("grant_types")
            if raw_grants is None:
                grant_types = ["authorization_code", "refresh_token"]
            elif (
                isinstance(raw_grants, list)
                and raw_grants
                and all(isinstance(g, str) for g in raw_grants)
                and set(raw_grants) <= {"authorization_code", "refresh_token"}
                and "authorization_code" in raw_grants
            ):
                grant_types = list(dict.fromkeys(raw_grants))
            else:
                raise OAuthError("invalid_client_metadata", "Unsupported grant_types")

            raw_responses = body.get("response_types")
            if raw_responses is None:
                response_types = ["code"]
            elif (
                isinstance(raw_responses, list)
                and raw_responses
                and all(isinstance(r, str) for r in raw_responses)
                and set(raw_responses) == {"code"}
            ):
                response_types = ["code"]
            else:
                raise OAuthError("invalid_client_metadata", "Unsupported response_types")

            auth_method = body.get("token_endpoint_auth_method")
            if auth_method is None:
                auth_method = "client_secret_basic"
            if auth_method not in ("none", "client_secret_post", "client_secret_basic"):
                raise OAuthError("invalid_client_metadata", "Unsupported token_endpoint_auth_method")

            raw_scope = body.get("scope")
            if raw_scope is not None and not isinstance(raw_scope, str):
                raise OAuthError("invalid_client_metadata", "scope must be a string")
            scope = (raw_scope or "mcp").strip() or "mcp"

            record = await run_in_threadpool(
                store.create_oauth_client,
                client_name,
                redirect_uris,
                grant_types=grant_types,
                response_types=response_types,
                token_endpoint_auth_method=auth_method,
                scope=scope,
                source="dynamic",
            )
        except OAuthError as err:
            return _oauth_error_response(err, cors=True)

        payload: dict[str, Any] = {
            "client_id": record["client_id"],
            "client_id_issued_at": record["client_id_issued_at"],
            "client_name": record["client_name"],
            "redirect_uris": record["redirect_uris"],
            "grant_types": record["grant_types"],
            "response_types": record["response_types"],
            "token_endpoint_auth_method": record["token_endpoint_auth_method"],
            "scope": record["scope"],
        }
        if "client_secret" in record:
            payload["client_secret"] = record["client_secret"]
            payload["client_secret_expires_at"] = 0
        return Utf8JSONResponse(
            payload,
            status_code=201,
            headers={**CORS_HEADERS, "Access-Control-Allow-Methods": "POST, OPTIONS"},
        )

    @router.options("/oauth/register", include_in_schema=False)
    async def register_options() -> Response:
        return _cors_preflight(["POST", "OPTIONS"])

    # ---- Authorization endpoint ----

    @router.get("/oauth/authorize", include_in_schema=False)
    async def authorize_get(request: Request) -> Response:
        en = _want_en(request.headers)
        origin = _origin(request)
        q = request.query_params
        client_id = (q.get("client_id") or "").strip()
        requested_redirect = (q.get("redirect_uri") or "").strip()
        response_type = (q.get("response_type") or "").strip()
        state = q.get("state") or ""
        code_challenge = (q.get("code_challenge") or "").strip()
        code_challenge_method = (q.get("code_challenge_method") or "").strip()
        scope = (q.get("scope") or "mcp").strip() or "mcp"
        resource = (q.get("resource") or "").strip()

        client = await run_in_threadpool(store.get_oauth_client, client_id)
        if client is None:
            return _render_error_page(
                "Invalid OAuth client" if en else "无效的 OAuth 客户端",
                "Unknown or revoked client_id." if en else "找不到该客户端或已被撤销。",
                status=400,
            )
        try:
            redirect_uri = _client_redirect_uri(client, requested_redirect)
        except OAuthError as err:
            return _render_error_page(
                "Invalid redirect URI" if en else "回调地址无效",
                err.description,
                status=400,
            )

        param_err = _validate_authz_params(
            client, origin,
            response_type=response_type,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
        )
        if param_err:
            params: dict[str, str] = {"error": param_err, "iss": origin}
            if param_err == "unsupported_response_type":
                params["error_description"] = "Only response_type=code is supported"
            elif param_err == "invalid_target":
                params["error_description"] = "Requested resource does not match this MCP server"
            elif code_challenge_method and code_challenge_method != "S256":
                params["error_description"] = "Only code_challenge_method=S256 is supported"
            else:
                params["error_description"] = "Valid PKCE S256 code_challenge is required"
            if state:
                params["state"] = state
            return RedirectResponse(_append_query(redirect_uri, params), status_code=303, headers=AUTHORIZE_HEADERS)

        is_owner = _is_owner_authed(request)
        existing = await run_in_threadpool(_list_bindable_tokens, store) if is_owner else []
        csrf = secrets.token_urlsafe(24)
        default_name = _sanitize_conn_name(str(client.get("client_name") or ""), "oauth-agent")
        resp = _render_consent_page(
            en=en,
            origin=origin,
            client=client,
            redirect_uri=redirect_uri,
            state=state,
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            scope=scope,
            resource=resource,
            csrf_token=csrf,
            is_owner_authed=is_owner,
            has_password=bool((password_hash_fn() or "").strip()),
            existing_tokens=existing,
            default_conn_name=default_name,
        )
        resp.set_cookie(
            CSRF_COOKIE,
            csrf,
            max_age=600,
            httponly=True,
            samesite="lax",
            secure=origin.startswith("https://"),
            path="/oauth/authorize",
        )
        return resp

    @router.post("/oauth/authorize", include_in_schema=False)
    async def authorize_post(request: Request) -> Response:
        en = _want_en(request.headers)
        origin = _origin(request)
        try:
            pairs = await _read_form(request)
        except OAuthError as err:
            return _render_error_page("Request error" if en else "请求错误", err.description, status=err.status)
        form = _form_dict(pairs)

        client_id = (form.get("client_id") or "").strip()
        requested_redirect = (form.get("redirect_uri") or "").strip()
        state = form.get("state") or ""
        code_challenge = (form.get("code_challenge") or "").strip()
        code_challenge_method = (form.get("code_challenge_method") or "").strip()
        scope_req = (form.get("scope_req") or "mcp").strip() or "mcp"
        resource = (form.get("resource") or "").strip()
        action = (form.get("action") or "").strip()
        csrf_form = form.get("csrf_token") or ""
        csrf_cookie = request.cookies.get(CSRF_COOKIE, "")

        client = await run_in_threadpool(store.get_oauth_client, client_id)
        if client is None:
            return _render_error_page(
                "Invalid OAuth client" if en else "无效的 OAuth 客户端",
                "Unknown or revoked client_id." if en else "找不到该客户端或已被撤销。",
                status=400,
            )
        try:
            redirect_uri = _client_redirect_uri(client, requested_redirect)
        except OAuthError as err:
            return _render_error_page(
                "Invalid redirect URI" if en else "回调地址无效",
                err.description,
                status=400,
            )

        if not csrf_cookie or not csrf_form or not secrets.compare_digest(csrf_cookie, csrf_form):
            return _render_error_page(
                "Security check failed" if en else "安全校验失败",
                "Authorization session expired. Please retry from your client." if en else "授权表单已过期或校验失败，请从客户端重新发起授权。",
                status=400,
            )

        param_err = _validate_authz_params(
            client, origin,
            response_type="code",
            code_challenge=code_challenge,
            code_challenge_method=code_challenge_method,
            resource=resource,
        )
        if param_err:
            params: dict[str, str] = {"error": param_err, "iss": origin}
            if state:
                params["state"] = state
            resp = RedirectResponse(_append_query(redirect_uri, params), status_code=303, headers=AUTHORIZE_HEADERS)
            resp.delete_cookie(CSRF_COOKIE, path="/oauth/authorize")
            return resp

        if action == "deny":
            params = {
                "error": "access_denied",
                "error_description": "The owner denied the authorization request",
                "iss": origin,
            }
            if state:
                params["state"] = state
            resp = RedirectResponse(_append_query(redirect_uri, params), status_code=303, headers=AUTHORIZE_HEADERS)
            resp.delete_cookie(CSRF_COOKIE, path="/oauth/authorize")
            return resp

        pw_hash = (password_hash_fn() or "").strip()
        is_owner = _is_owner_authed(request)
        set_session = False

        if not is_owner:
            submitted_pw = form.get("password") or ""
            submitted_token = (form.get("owner_token") or "").strip()
            if submitted_pw and pw_hash and verify_password(submitted_pw, pw_hash):
                is_owner = True
                set_session = True
            elif submitted_token:
                found = await run_in_threadpool(store.verify_token, submitted_token)
                if found is not None and "owner" in found.scopes:
                    is_owner = True

        def _re_render(err_msg: str, status: int = 400) -> HTMLResponse:
            new_csrf = secrets.token_urlsafe(24)
            default_name = _sanitize_conn_name(
                form.get("connection_name") or str(client.get("client_name") or ""),
                "oauth-agent",
            )
            page = _render_consent_page(
                en=en,
                origin=origin,
                client=client,
                redirect_uri=redirect_uri,
                state=state,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                scope=scope_req,
                resource=resource,
                csrf_token=new_csrf,
                is_owner_authed=is_owner,
                has_password=bool(pw_hash),
                existing_tokens=_list_bindable_tokens(store) if is_owner else [],
                default_conn_name=default_name,
                error=err_msg,
                status=status,
            )
            page.set_cookie(
                CSRF_COOKIE,
                new_csrf,
                max_age=600,
                httponly=True,
                samesite="lax",
                secure=origin.startswith("https://"),
                path="/oauth/authorize",
            )
            return page

        if not is_owner:
            return _re_render(
                "Invalid password or owner token." if en else "控制台密码或 Owner 令牌不正确。",
                status=401,
            )

        bind_mode = (form.get("bind_mode") or "new").strip()

        def _resolve_and_issue() -> str:
            if bind_mode == "existing":
                target_name = (form.get("existing_name") or "").strip()
                bindable = {item["name"] for item in _list_bindable_tokens(store)}
                if target_name not in bindable:
                    raise ValueError("Selected connection cannot be bound" if en else "所选已有接入不可绑定")
                rows = store._query("SELECT id FROM tokens WHERE name = ? AND revoked_at IS NULL", (target_name,))
                if not rows:
                    raise ValueError("Selected connection is inactive" if en else "所选接入已失效")
                token_id = int(rows[0]["id"])
                store.add_admin_log(
                    "owner", "oauth_authorize",
                    f"client={client_id} target={target_name} mode=existing",
                )
            else:
                preset = (form.get("preset") or "standard").strip()
                scopes = _resolve_oauth_scopes(preset, _form_list(pairs, "scope"))
                raw_conn = (form.get("connection_name") or "").strip()
                base = _sanitize_conn_name(raw_conn or str(client.get("client_name") or ""), "oauth-agent")
                conn_name = store.free_token_name(base, mcp=True)
                display = (raw_conn or str(client.get("client_name") or conn_name)).strip()[:40]
                if not _TOKEN_NAME_RE.fullmatch(conn_name):
                    conn_name = store.free_token_name("oauth-agent", mcp=True)
                try:
                    store.add_token(
                        conn_name,
                        scopes,
                        allow_owner=False,
                        client="other",
                        via="remote",
                        created_by="owner",
                        display_name=display,
                    )
                except (InvalidInput, ValueError):
                    store.add_token(
                        conn_name,
                        scopes,
                        allow_owner=False,
                        client="other",
                        via="remote",
                        created_by="owner",
                    )
                rows = store._query("SELECT id FROM tokens WHERE name = ? AND revoked_at IS NULL", (conn_name,))
                token_id = int(rows[0]["id"])
                store.add_admin_log(
                    "owner", "oauth_authorize",
                    f"client={client_id} target={conn_name} mode=new scopes={','.join(sorted(scopes))}",
                )
            return store.create_oauth_code(
                client_id,
                token_id,
                redirect_uri,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method if code_challenge else "",
                scope=scope_req,
                resource=resource or f"{origin}/mcp",
            )

        try:
            code = await run_in_threadpool(_resolve_and_issue)
        except ValueError as err:
            return _re_render(str(err), status=400)

        params = {"code": code, "iss": origin}
        if state:
            params["state"] = state
        resp = RedirectResponse(_append_query(redirect_uri, params), status_code=303, headers=AUTHORIZE_HEADERS)
        resp.delete_cookie(CSRF_COOKIE, path="/oauth/authorize")
        if set_session and pw_hash:
            resp.set_cookie(
                SESSION_COOKIE,
                make_session(pw_hash),
                max_age=SESSION_TTL_S,
                httponly=True,
                samesite="lax",
                secure=origin.startswith("https://"),
                path="/",
            )
        return resp

    # ---- Token endpoint ----

    @router.post("/oauth/token", include_in_schema=False)
    async def token_endpoint(request: Request) -> Response:
        try:
            pairs = await _read_form(request)
            form = _form_dict(pairs)
            client = await run_in_threadpool(_authenticate_client, store, request.headers, form)
            grant_type = (form.get("grant_type") or "").strip()
            resource = (form.get("resource") or "").strip()

            if grant_type == "authorization_code":
                code = (form.get("code") or "").strip()
                redirect_uri = (form.get("redirect_uri") or "").strip()
                code_verifier = (form.get("code_verifier") or "").strip()
                if not redirect_uri:
                    redirect_uri = _client_redirect_uri(client, "")
                consumed = await run_in_threadpool(
                    store.consume_oauth_code,
                    code,
                    client_id=client["client_id"],
                    redirect_uri=redirect_uri,
                    code_verifier=code_verifier,
                    resource=resource,
                )
                tokens = await run_in_threadpool(
                    store.issue_oauth_tokens,
                    consumed["token_id"],
                    client["client_id"],
                    scope=consumed["scope"],
                    resource=consumed["resource"],
                    code_hash=consumed["code_hash"],
                )
                return Utf8JSONResponse(
                    tokens,
                    headers={**CORS_HEADERS, "Pragma": "no-cache", "Access-Control-Allow-Methods": "POST, OPTIONS"},
                )

            if grant_type == "refresh_token":
                refresh_token = (form.get("refresh_token") or "").strip()
                tokens = await run_in_threadpool(
                    store.refresh_oauth_tokens,
                    refresh_token,
                    client_id=client["client_id"],
                    resource=resource,
                )
                return Utf8JSONResponse(
                    tokens,
                    headers={**CORS_HEADERS, "Pragma": "no-cache", "Access-Control-Allow-Methods": "POST, OPTIONS"},
                )

            raise OAuthError("unsupported_grant_type", f"Unsupported grant_type: {grant_type or '(missing)'}")
        except OAuthError as err:
            extra = {"WWW-Authenticate": "Basic"} if err.status == 401 and _header_get(request.headers, "authorization").lower().startswith("basic ") else None
            return _oauth_error_response(err, cors=True, extra_headers=extra)

    @router.options("/oauth/token", include_in_schema=False)
    async def token_options() -> Response:
        return _cors_preflight(["POST", "OPTIONS"])

    # ---- Revocation endpoint (RFC 7009) ----

    @router.post("/oauth/revoke", include_in_schema=False)
    async def revoke_endpoint(request: Request) -> Response:
        try:
            pairs = await _read_form(request)
            form = _form_dict(pairs)
            client = await run_in_threadpool(_authenticate_client, store, request.headers, form)
            token = (form.get("token") or "").strip()
            if token:
                await run_in_threadpool(store.revoke_oauth_token, token, client_id=client["client_id"])
            return Utf8JSONResponse(
                {},
                headers={**CORS_HEADERS, "Pragma": "no-cache", "Access-Control-Allow-Methods": "POST, OPTIONS"},
            )
        except OAuthError as err:
            extra = {"WWW-Authenticate": "Basic"} if err.status == 401 and _header_get(request.headers, "authorization").lower().startswith("basic ") else None
            return _oauth_error_response(err, cors=True, extra_headers=extra)

    @router.options("/oauth/revoke", include_in_schema=False)
    async def revoke_options() -> Response:
        return _cors_preflight(["POST", "OPTIONS"])

    return router
