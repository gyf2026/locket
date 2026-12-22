"""管理业务层:网页管理后台和 MCP 管理工具共用。

身份分两级:
- admin:带 admin 范围的令牌(Agent)。可以查看配置、开关和暂停输入源、在已确认的服务商之间切换、管理设备。
- owner:本机管理后台的用户本人。另外可以填写密钥、首次确认云端隐私风险、登录 OpenRouter、管理令牌。

每次修改:写配置文件(先校验)-> 运行时生效 -> 记录操作。运行时生效失败时恢复原文件。
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import shutil
import sqlite3
import sys
import threading
import wave
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import json

import httpx

from . import model_routes
from .agent import MemoryAgent
from .memory_rules import fetch_repository_rules, rule_overrides
from .context_rules import merged_rules as merged_context_rules
from .context_rules import rule_overrides as context_rule_overrides
from .context_rules import fetch_repository_rules as fetch_context_repository_rules
from .config import (
    ESP32_CACHE_MAX_MINUTES,
    Config,
    ConsentRequired,
    Endpoint,
    hash_password,
    in_container,
    is_local_url,
    public_https_origin,
    summary_vocabulary,
    verify_password,
)
from .autostart import AutostartError
from .autostart import current as autostart_current
from .client_detect import (
    apply_mcp_config,
    detect_local_clients as scan_local_clients,
    install_skill_for_client,
    preflight_client_config,
    remove_mcp_config,
    remove_skill_for_client,
)
from .connect import (
    CLIENTS,
    LOCAL_CLIENTS,
    ONLINE_CLIENT_META,
    ONLINE_CLIENTS,
    base_url,
    client_setups,
    client_supports,
    connection_prompt,
    is_skill_only_client,
    mcp_url,
    skill_api_url,
)
from .asr_models import (
    CATALOG,
    LANGUAGE_CATALOG,
    MIRRORS,
    SENSEVOICE,
    SENSEVOICE_LANGUAGES,
    ModelDownloads,
    catalog_names,
    is_sherpa_asr,
    mirror_url,
    model_info,
    model_label,
    model_supports_language,
    official_url,
    recommend_models,
)
from .hardware import detect_hardware, evaluate_asr_fit
from .doctor import run_doctor as _run_doctor
from .llm import LLMError, OpenAICompatClient, pick_model
from .network import Tailscale, TailscaleError, lan_addresses
from .providers import (
    ASR_PROVIDERS,
    DEFAULT_LLM,
    LLM_PROVIDERS,
    LoginError,
    OpenRouterLogin,
    Provider,
    asr_provider,
    infer_provider,
    llm_provider,
    provider_base_url,
)
from .permissions import DELEGATED, INFO_CATEGORIES, expand_scopes, has_any_read, validate_scopes
from .recording_api import VOICE_SAMPLE_TEXT
from .service import InvalidInput, MemoryService, PermissionDenied
from .settings import (
    SettingsError,
    _atomic_write,
    config_target,
    env_overrides,
    env_target,
    prepare_config,
    patch_config,
    save_secret,
    secret_status,
)
from .sources import SourceManager
from .store import Principal, Store, TokenInfo, new_access_token
from .timeutil import utcnow
from .work_store import MAX_HISTORY_BACKFILL_DAYS, build_initial_sync_plan, initial_sync_status

OWNER = Principal("owner", frozenset({"read", "write", "delete", "admin", "owner"}))
MODULES = (
    {"id": "audio", "name": "音频", "state": "available", "detail": "电脑麦克风、流式接入(ESP32、手机)、音频文件"},
    {"id": "image", "name": "图片", "state": "planned", "detail": "暂未开放"},
    {"id": "video", "name": "视频", "state": "planned", "detail": "暂未开放"},
)
TOKEN_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
BATCH_DELETE_PASSWORD_THRESHOLD = 10  # WP10(c):超过 10 条的批量/范围删除需二次密码
SERVER_DIR = Path(__file__).resolve().parents[2]
TEST_PROMPT = "只回复 OK 两个字母。"
BACKUP_NAME = re.compile(r"^[A-Za-z0-9._-]+\.sqlite3$")


def _rules_signature(overrides: dict[str, Any]) -> str:
    """上下文整理规则覆盖的稳定签名,写入 app_kv 供 policy_version 使用(WP8)。"""
    raw = json.dumps({str(k): str(v) for k, v in sorted(overrides.items())}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class OwnerOnly(PermissionDenied):
    """只有用户本人能在管理后台完成的操作。"""


class UpstreamError(Exception):
    """依赖的上游服务(模型、云端识别)失败。接口按 503 upstream_error 返回。"""


class RuntimeControl(Protocol):
    cfg: Config
    sources: SourceManager | None

    def enabled(self, feature: str) -> bool: ...
    def apply(self, new: Config) -> list[str]: ...
    def pending_restart(self) -> list[str]: ...
    def request_restart(self, mode: str = "reload") -> bool: ...


class ConfigOnlyRuntime:
    """stdio 模式的 MCP 进程:只写配置文件,改不了正在运行的 serve。"""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.sources: SourceManager | None = None

    def enabled(self, feature: str) -> bool:
        return feature in self.cfg.features.resolve(self.cfg)

    def apply(self, new: Config) -> list[str]:
        self.cfg = new
        return ["已写入配置文件;stdio 模式改不了正在运行的 serve,需要重启 serve 才会生效"]

    def pending_restart(self) -> list[str]:
        return []

    def request_restart(self, mode: str = "reload") -> bool:
        return False


class LLMProbe(Protocol):
    def list_models(self) -> list[str]: ...
    def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Any: ...


MakeClient = Callable[[str, str | None, str], LLMProbe]


_UNSET: Any = object()
_TASK_LABELS = {
    "ask": "记忆问答",
    "summary": "记忆摘要",
    "organize": "事实整理",
    "dimensions": "单条线索提取",
    "insights": "主动洞察",
}


def _same_origin(url_a: str, url_b: str) -> bool:
    """比较两个 HTTP(S) URL 的 (scheme, hostname, port)，归一化默认端口 80/443。"""
    if not url_a or not url_b:
        return False
    a, b = urlparse(url_a), urlparse(url_b)
    if not a.scheme or not b.scheme or not a.hostname or not b.hostname:
        return False
    pa = a.port or (443 if a.scheme.lower() == "https" else 80 if a.scheme.lower() == "http" else None)
    pb = b.port or (443 if b.scheme.lower() == "https" else 80 if b.scheme.lower() == "http" else None)
    return (a.scheme.lower(), a.hostname.lower(), pa) == (b.scheme.lower(), b.hostname.lower(), pb)


def _close_probe_client(client: Any) -> None:
    closer = getattr(client, "close", None)
    if callable(closer):
        closer()


def _fallback_view(fb: Endpoint | None, primary: Endpoint | None) -> dict[str, Any]:
    if fb is None or not fb.configured:
        return {
            "enabled": False,
            "provider": "",
            "base_url": "",
            "model": "",
            "host": "",
            "is_local": None,
            "consent": False,
            "key": {"set": False, "hint": ""},
            "same_endpoint": False,
            "context_window": 0,
            "output_tokens": 0,
        }
    same_endpoint = bool(
        primary is not None
        and primary.configured
        and fb.base_url.rstrip("/") == primary.base_url.rstrip("/")
        and fb.api_key_env == primary.api_key_env
    )
    return {
        "enabled": True,
        "provider": fb.provider or infer_provider(fb.base_url),
        "base_url": fb.base_url,
        "model": fb.model,
        "host": fb.host,
        "is_local": fb.is_local,
        "consent": bool(fb.consent),
        "key": secret_status(fb.api_key_env),
        "same_endpoint": same_endpoint,
        "context_window": int(fb.context_window),
        "output_tokens": int(fb.output_tokens),
    }


def _clear_endpoint_changes(prefix: str) -> dict[str, Any]:
    return {
        f"{prefix}provider": "",
        f"{prefix}base_url": "",
        f"{prefix}model": "",
        f"{prefix}api_key_env": "",
        f"{prefix}consent": False,
        f"{prefix}context_window": 0,
        f"{prefix}output_tokens": 0,
    }


def _default_client(url: str, key: str | None, model: str) -> LLMProbe:
    return OpenAICompatClient(url, model, api_key=key, timeout_s=30.0)


def _serialize_connection_changes(method: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(method)
    def locked(self: AdminService, *args: Any, **kwargs: Any) -> Any:
        with self._connection_lock:
            return method(self, *args, **kwargs)

    return locked


class AdminService:
    def __init__(
        self,
        store: Store,
        runtime: RuntimeControl,
        make_client: MakeClient | None = None,
        login: OpenRouterLogin | Any | None = None,
        tailscale: Tailscale | None = None,
        lan: Callable[[], list[str]] | None = None,
        embedder: Any | None = None,
        downloads: ModelDownloads | None = None,
        autostart: Callable[[], Any] | None = None,
    ) -> None:
        self.store = store
        self._connection_lock = threading.RLock()
        self.rt = runtime
        self._make_client = make_client or _default_client
        self._login = login or OpenRouterLogin()
        self._tailscale = tailscale
        self._lan = lan or lan_addresses
        self._embedder = embedder
        self._downloads = downloads
        self._autostart = autostart or (lambda: autostart_current(self.rt.cfg.server.port, self.rt.cfg.data_dir))
        self._audio_download = threading.Lock()
        self._speaker_job: threading.Thread | None = None
        self._speaker_failed = False
        from .preparation import Preparation
        self.preparation = Preparation(self)
        self._feature_lock = threading.Lock()
        self._model_lock = threading.RLock()
        self._pending_asr: dict[str, tuple[Principal, str | None]] = {}  # 下载完成后要切换的模型

    @property
    def downloads(self) -> ModelDownloads:
        if self._downloads is None:
            self._downloads = ModelDownloads(self.rt.cfg.models_dir)
        return self._downloads

    @property
    def tailscale(self) -> Tailscale:
        if self._tailscale is None:
            self._tailscale = Tailscale()  # 第一次用到时才查找命令
        return self._tailscale

    # ---- 权限 ----

    @staticmethod
    def _admin(p: Principal) -> None:
        if "admin" not in p.scopes:
            raise PermissionDenied(f"{p.name} 没有 admin 权限")

    def _owner(self, p: Principal, what: str = "这项操作") -> None:
        self._admin(p)
        if "owner" not in p.scopes:
            raise OwnerOnly(f"{what}只能由用户本人在管理后台完成:{self.admin_url()}")

    def admin_url(self) -> str:
        return f"http://localhost:{self.rt.cfg.server.port}/"

    # ---- 读取 ----

    def asr_recommendation(self, p: Principal, language: str) -> dict[str, Any]:
        """按识别语言给出本地模型推荐;前端切换语言时调用,不再自己维护推荐规则(需求 28.7)。"""
        self._admin(p)
        return recommend_models(language)

    def console_overview(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        now = utcnow()
        segments, syncs = self.store.recent_record_counts(now - timedelta(hours=24), now)
        tokens = [token for token in self.store.list_tokens() if not token.revoked_at]
        devices = self.store.list_devices()
        device_names = {device.name for device in devices}
        recorder_names = {
            token.name for token in tokens
            if token.client in {"macos", "windows", "phone", "recorder"}
            or (not token.client and token.name.startswith("phone") and set(token.scopes) == {"write"})
        }
        agents = sum(
            token.name not in device_names and token.name not in recorder_names
            and token.client != "desktop-console" and "owner" not in token.scopes
            and ("owner" in p.scopes or token.created_by == p.name)
            for token in tokens
        )

        ingest = getattr(self.rt, "ingest", None)
        live = [
            source for source in ingest.sources_status() if source["kind"] in {"mic", "device"}
        ] if ingest is not None else []
        configured = recorder_names | {device.name for device in devices if device.approved}
        configured.update(source["name"] for source in live if source["online"])
        if self.rt.cfg.mic.enabled:
            configured.add("mic")
        recording = {source["name"] for source in live if source["recording"]}

        return {
            "agents": {"configured": agents, "syncs_24h": syncs},
            "transcripts": {
                "segments_24h": segments,
                "queued": ingest.pipeline.stats()["queued"] if ingest is not None else 0,
                "failed": self.store.transcription_failure_count(),
            },
            "sources": {"configured": len(configured), "recording": len(recording)},
            "voiceprints": {"people": self.store.enrolled_voice_people()},
        }

    def get_settings(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        cfg = self.rt.cfg
        mic_status = self.rt.sources.status() if self.rt.sources else None
        return {
            "modules": [dict(m) for m in MODULES],
            "sources": {
                "inputs": self._inputs(),
                "mic": {
                    "enabled": cfg.mic.enabled,
                    "auto_start": cfg.mic.auto_start,
                    "device": cfg.mic.device,
                    "status": mic_status,
                },
                "merge": {"enabled": cfg.merge.enabled, "min_similarity": cfg.merge.min_similarity},
                "network": {"enabled": cfg.network_enabled, "path": "/ws/audio"},
                "phone": {"path": "/record", "requires": "HTTPS 隧道和录音上传令牌"},
                "esp32": {"enabled": cfg.xiaozhi.enabled, "setup_path": "/api/admin/devices/setup"},
            },
            "asr": self._asr_view(cfg),
            "llm": self._llm_view(cfg),
            "model_configured": model_routes.configured_tasks(cfg),
            "tts": {"provider": cfg.tts.provider, "cloud_host": cfg.tts.cloud.host},
            "speaker": {
                "enabled": cfg.speaker.enabled,
                "threshold": cfg.speaker.threshold,
                "source_thresholds": dict(cfg.speaker.source_thresholds),
                "enrolled": self.store.get_voiceprint("me") is not None,
                **self._speaker_model_meta(cfg),
            },
            "search": {"semantic": cfg.search.semantic, "min_score": cfg.search.min_score},
            "general": {
                "timezone": cfg.timezone,
                "summarize_interval_minutes": cfg.summarize_interval_minutes,
                "audio_hours": cfg.audio_hours,
                "data_dir": str(cfg.data_dir),
                "config_path": str(config_target(cfg)),
            },
            "summarize": {
                "interval_minutes": cfg.summarize_interval_minutes,
                "vocabulary": list(cfg.summary_vocabulary),
                "focus": cfg.summary_focus,
                "ignore": cfg.summary_ignore,
                "window_gap_minutes": cfg.summary_gap_minutes,
                "settle_minutes": cfg.summary_settle_minutes,
            },
            "env_overrides": env_overrides(),
            "restart_needed": self.rt.pending_restart(),
            "in_container": in_container(),
            "admin_url": self.admin_url(),
        }

    def _llm_view(self, cfg: Config) -> dict[str, Any]:
        presets = []
        for prov in LLM_PROVIDERS.values():
            presets.append({
                **prov.to_dict(),
                "base_url": provider_base_url(prov, in_container()) if prov.base_url else "",
                "key": secret_status(prov.key_env) if prov.auth != "none" else {"set": False, "hint": ""},
                "consented": prov.id in cfg.llm.consented,
            })  # fmt: skip
        return {
            "enabled": cfg.llm.enabled,
            "provider": cfg.llm.provider,
            "base_url": cfg.llm.base_url,
            "model": cfg.llm.model,
            "is_local": cfg.llm.is_local if cfg.llm.base_url else None,
            "consent": cfg.llm.consent,
            "consented": list(cfg.llm.consented),
            "key": secret_status(cfg.llm.api_key_env),
            "presets": presets,
            "default": DEFAULT_LLM,
            "context_window": int(cfg.llm.context_window),
            "output_tokens": int(cfg.llm.output_tokens),
            "fallback": _fallback_view(cfg.llm.fallback, cfg.llm),
            "existing_endpoints": self._existing_endpoints(cfg),
        }

    def _existing_endpoints(self, cfg: Config) -> list[dict[str, Any]]:
        """返回去重后的已有可用接入点（不含密钥明文），供备用模型勾选复用。"""
        items: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def add(
            entry_id: str,
            label: str,
            provider: str,
            base_url: str,
            api_key_env: str,
            consent: bool,
        ) -> None:
            norm_url = base_url.rstrip("/")
            if not norm_url:
                return
            key_sig = (norm_url, api_key_env)
            if key_sig in seen:
                return
            seen.add(key_sig)
            key_info = secret_status(api_key_env)
            items.append({
                "id": entry_id,
                "label": label,
                "provider": provider or infer_provider(norm_url),
                "base_url": norm_url,
                "host": urlparse(norm_url).hostname or "",
                "is_local": is_local_url(norm_url),
                "consent": bool(consent),
                "has_key": bool(key_info["set"]),
                "key_hint": str(key_info["hint"]),
            })

        if cfg.llm.configured:
            add(
                "llm",
                f"默认主模型 ({cfg.llm.host})",
                cfg.llm.provider,
                cfg.llm.base_url,
                cfg.llm.api_key_env,
                cfg.llm.consent,
            )
        if cfg.llm.fallback is not None and cfg.llm.fallback.configured:
            fb = cfg.llm.fallback
            add("llm_fallback", f"默认备用模型 ({fb.host})", fb.provider, fb.base_url, fb.api_key_env, fb.consent)
        for task in model_routes.TASKS:
            ep = cfg.routes.get(task)
            if ep is None:
                continue
            task_label = _TASK_LABELS.get(task, task)
            if ep.configured:
                add(f"route:{task}", f"{task_label} ({ep.host})", ep.provider, ep.base_url, ep.api_key_env, ep.consent)
            if ep.fallback is not None and ep.fallback.configured:
                fb = ep.fallback
                add(
                    f"route:{task}:fallback",
                    f"{task_label} 备用 ({fb.host})",
                    fb.provider,
                    fb.base_url,
                    fb.api_key_env,
                    fb.consent,
                )
        for prov in LLM_PROVIDERS.values():
            if prov.id == "custom" or not prov.base_url:
                continue
            has_key = bool(prov.key_env and os.environ.get(prov.key_env))
            if not prov.local and not has_key:
                continue
            url = provider_base_url(prov, in_container())
            add(
                f"preset:{prov.id}",
                prov.name,
                prov.id,
                url,
                prov.key_env if (prov.auth != "none" and has_key) else "",
                prov.id in cfg.llm.consented,
            )
        return items

    def _resolve_existing_endpoint(self, reuse_id: str) -> tuple[str, str, str, str | None, bool]:
        """按 reuse_id 解析已有接入点，返回 (provider, base_url, api_key_env, api_key_value, consent)。"""
        cfg = self.rt.cfg
        rid = reuse_id.strip()
        ep: Endpoint | None = None
        if rid == "llm":
            ep = cfg.llm if cfg.llm.configured else None
        elif rid == "llm_fallback":
            ep = cfg.llm.fallback if (cfg.llm.fallback and cfg.llm.fallback.configured) else None
        elif rid.startswith("route:"):
            parts = rid.split(":")
            if len(parts) == 2 and parts[1] in cfg.routes:
                cand = cfg.routes[parts[1]]
                ep = cand if cand.configured else None
            elif len(parts) == 3 and parts[2] == "fallback" and parts[1] in cfg.routes:
                cand = cfg.routes[parts[1]].fallback
                ep = cand if (cand and cand.configured) else None
        elif rid.startswith("preset:"):
            pid = rid.split(":", 1)[1]
            prov = LLM_PROVIDERS.get(pid)
            if prov is None or prov.id == "custom" or not prov.base_url:
                raise InvalidInput(f"未知的已有接入点: {rid}")
            url = provider_base_url(prov, in_container())
            key_env = prov.key_env if prov.auth != "none" else ""
            key_val = os.environ.get(key_env) if key_env else None
            if prov.auth == "api_key" and not key_val:
                raise InvalidInput(f"{prov.name} 尚未配置 API Key")
            return prov.id, url, key_env if key_val else "", key_val, (prov.id in cfg.llm.consented)
        else:
            raise InvalidInput(f"未知的已有接入点: {rid}")
        if ep is None:
            raise InvalidInput(f"所选已有接入点未配置: {rid}")
        return ep.provider or infer_provider(ep.base_url), ep.base_url, ep.api_key_env, ep.api_key(), bool(ep.consent)

    def _fallback_changes(
        self,
        prefix: str,
        fallback: dict[str, Any] | None,
        *,
        primary_endpoint: tuple[str, str, str, bool],
        existing_fb: Endpoint | None,
        custom_key_env: str,
        consented: list[str] | None = None,
        label: str = "备用模型",
    ) -> dict[str, Any]:
        if fallback is None:
            return _clear_endpoint_changes(prefix)
        if not isinstance(fallback, dict):
            raise InvalidInput("fallback 应为对象或 null")
        enabled = fallback.get("enabled")
        raw_model = str(fallback.get("model") or "").strip()
        if enabled is False or (enabled is None and not raw_model):
            return _clear_endpoint_changes(prefix)
        if enabled is not None and not isinstance(enabled, bool):
            raise InvalidInput("fallback.enabled 应为布尔值")
        model = _check_model(raw_model)
        ctx_window = fallback.get("context_window", 0)
        out_tokens = fallback.get("output_tokens", 0)
        if ctx_window is None:
            ctx_window = 0
        if out_tokens is None:
            out_tokens = 0
        if type(ctx_window) is not int or ctx_window < 0:
            raise InvalidInput("fallback.context_window 应为非负整数")
        if type(out_tokens) is not int or out_tokens < 0:
            raise InvalidInput("fallback.output_tokens 应为非负整数")
        reuse_id = str(fallback.get("reuse_endpoint") or "").strip()
        if reuse_id:
            if reuse_id == "primary":
                fb_provider, fb_url, fb_key_env, fb_consent = primary_endpoint
                fb_local = is_local_url(fb_url)
                if not fb_local and not fb_consent:
                    raise ConsentRequired(f"{label}将向 {urlparse(fb_url).hostname} 发送文本，请先确认隐私风险。")
                final_consent = not fb_local and bool(fb_consent)
            else:
                fb_provider, fb_url, fb_key_env, _, existing_consent = self._resolve_existing_endpoint(reuse_id)
                fb_local = is_local_url(fb_url)
                effective_consent = existing_consent or bool(fallback.get("consent"))
                if not fb_local and not effective_consent:
                    raise ConsentRequired(
                        f"{label}将向 {urlparse(fb_url).hostname} 发送文本，请勾选同意后再保存。"
                    )
                if consented is not None and not fb_local and fb_provider in LLM_PROVIDERS and fb_provider not in consented:
                    consented.append(fb_provider)
                final_consent = not fb_local and effective_consent
        else:
            preset = _llm_preset(str(fallback.get("provider") or "custom"))
            api_key = fallback.get("api_key")
            api_key_str = api_key.strip() if isinstance(api_key, str) else ""
            if preset.id == "custom":
                fb_url = _check_url(str(fallback.get("base_url") or "") or None)
                fb_local = is_local_url(fb_url)
                if not fb_local and not bool(fallback.get("consent")):
                    raise ConsentRequired(
                        f"{label}将向 {urlparse(fb_url).hostname} 发送文本，请勾选同意后再保存。"
                    )
                if api_key_str:
                    self._save_key(custom_key_env, api_key_str)
                    fb_key_env = custom_key_env
                elif existing_fb and existing_fb.base_url.rstrip("/") == fb_url.rstrip("/") and existing_fb.api_key_env:
                    fb_key_env = existing_fb.api_key_env
                elif self.rt.cfg.llm.base_url.rstrip("/") == fb_url.rstrip("/") and self.rt.cfg.llm.api_key_env:
                    fb_key_env = self.rt.cfg.llm.api_key_env
                else:
                    fb_key_env = ""
                fb_provider = "custom"
                final_consent = not fb_local and bool(fallback.get("consent"))
            else:
                fb_url = provider_base_url(preset, in_container())
                fb_local = is_local_url(fb_url)
                if not fb_local and not bool(fallback.get("consent")):
                    raise ConsentRequired(
                        f"{label}（{preset.name}）将向 {urlparse(fb_url).hostname} 发送文本，请勾选同意后再保存。"
                    )
                fb_key_env = preset.key_env if preset.auth != "none" else ""
                if api_key_str and fb_key_env:
                    self._save_key(fb_key_env, api_key_str)
                has_key = bool(fb_key_env and os.environ.get(fb_key_env))
                if preset.auth == "api_key" and not has_key:
                    raise InvalidInput(f"{preset.name} 需要 API Key")
                if not has_key:
                    fb_key_env = ""
                if consented is not None and not fb_local and preset.id not in consented:
                    consented.append(preset.id)
                fb_provider = preset.id
                final_consent = not fb_local and bool(fallback.get("consent"))
        return {
            f"{prefix}provider": fb_provider,
            f"{prefix}base_url": fb_url,
            f"{prefix}model": model,
            f"{prefix}api_key_env": fb_key_env,
            f"{prefix}consent": final_consent,
            f"{prefix}context_window": ctx_window,
            f"{prefix}output_tokens": out_tokens,
        }

    def _asr_view(self, cfg: Config) -> dict[str, Any]:
        cloud = cfg.asr.cloud
        downloads = self.downloads.states()
        hw = detect_hardware()
        pipeline_asr = getattr(getattr(self.rt, "ingest", None), "pipeline", None)
        active_asr = getattr(pipeline_asr, "asr", None) if pipeline_asr is not None else None
        active_device = getattr(active_asr, "active_device", None)
        models = [
            {
                "name": m.name,
                "label": model_label(m.name),
                "size_mb": m.size_mb,
                "slow_on_cpu": m.slow_on_cpu,
                "family": m.family,
                "recommended": m.recommended,
                "summary": m.summary,
                "languages": m.languages,
                "min_ram_gb": m.min_ram_gb,
                "recommended_vram_gb": m.recommended_vram_gb,
                "gpu_recommended": m.gpu_recommended,
                "requirements": m.requirements,
                "runtime": m.runtime,
                **{
                    "fit": fit["fit"],
                    "target_device": fit["target_device"],
                    "fit_notice": fit["notice"],
                },
                "official_url": official_url(m.name),
                "mirror_url": mirror_url(m.name),
                "downloaded": self.downloads.is_downloaded(m.name),
            }
            for m in CATALOG
            for fit in (evaluate_asr_fit(m, hw),)
        ]
        return {
            "provider": cfg.asr.provider,
            "model": "custom" if Path(cfg.asr.model).is_absolute() else cfg.asr.model,
            "language": cfg.asr.language,
            "models": models,
            "hardware": {
                "cpu_cores": hw["cpu_cores"],
                "ram_gb": hw["ram_gb"],
                "gpu_name": hw["gpu_name"],
                "gpu_vram_gb": hw["gpu_vram_gb"],
                "cuda_available": hw["cuda_available"],
                "apple_silicon": hw["apple_silicon"],
                "platform": hw["platform"],
            },
            "active_device": active_device,
            "downloads": downloads,
            "pending": next(iter(self._pending_asr), None),
            "mirror": cfg.asr.mirror,
            "mirrors": list(MIRRORS),
            "recommended_for_language": recommend_models(cfg.asr.language),
            "language_catalog": list(LANGUAGE_CATALOG),
            "cloud": {
                "provider": cloud.provider,
                "base_url": cloud.base_url,
                "model": cloud.model,
                "consent": cloud.consent,
                "configured": cloud.configured,
                "key": secret_status(cloud.api_key_env),
            },
            "cloud_presets": [{**p.to_dict(), "key": secret_status(p.key_env)} for p in ASR_PROVIDERS.values()],
        }

    def admin_log(self, p: Principal, limit: int = 50, offset: int = 0) -> list[dict[str, str]]:
        self._admin(p)
        return self.store.admin_log(max(1, min(limit, 200)), max(0, offset))

    # ---- 修改的公共流程 ----

    def settings_version(self):
        path = config_target(self.rt.cfg)
        return hashlib.sha256(path.read_bytes() if path.is_file() else b"").hexdigest()

    def _patch(self, p: Principal, action: str, changes: dict[str, Any], detail: str = "") -> dict[str, Any]:
        with self._model_lock:
            had_voice = self.rt.enabled("voiceprint")
            result = self._apply_settings(p, action, changes, detail)
            added_voice = not had_voice and self.rt.enabled("voiceprint")
            if action != "prepare_features" and "owner" in p.scopes and (
                added_voice or changes.get("speaker.enabled") is True or "speaker.model_url" in changes
            ):
                self._prepare_speaker(p)
            if "asr.provider" in changes or "asr.model" in changes:
                self._pending_asr.clear()
            return result

    def _apply_settings(self, p, action, changes, detail):
        path = config_target(self.rt.cfg)
        old_text = path.read_text(encoding="utf-8") if path.exists() else None
        try:
            new = patch_config(path, changes)
        except SettingsError as err:
            raise InvalidInput(str(err)) from None
        try:
            notes = self.rt.apply(new)
        except Exception as err:  # noqa: BLE001 - 新组件建不起来时恢复原文件,原配置继续运行
            _restore(path, old_text)
            raise InvalidInput(f"新配置无法生效,已恢复原配置: {type(err).__name__}: {err}") from None
        self.store.add_admin_log(p.name, action, detail)
        return {"ok": True, "restart_needed": notes}

    def _env_path(self) -> Path:
        return env_target(config_target(self.rt.cfg))

    def _save_key(self, name: str, value: str) -> None:
        try:
            save_secret(self._env_path(), name, value)
        except SettingsError as err:
            raise InvalidInput(str(err)) from None

    # ---- 输入源 ----

    def set_mic(
        self,
        p: Principal,
        enabled: bool | None = None,
        device: str | None = None,
        auto_start: bool | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        changes: dict[str, Any] = {}
        if enabled is not None:
            changes["sources.mic.enabled"] = bool(enabled)
        if auto_start is not None:
            changes["sources.mic.auto_start"] = bool(auto_start)
        if device is not None:
            if len(device) > 200:
                raise InvalidInput("设备名称太长")
            changes["sources.mic.device"] = device
        if not changes:
            raise InvalidInput("请给出 enabled、auto_start 或 device")
        return self._patch(p, "set_mic", changes, _detail(changes))

    def input_sources(self, p: Principal) -> list[dict[str, Any]]:
        """全部输入源和各自是否暂停:电脑麦克风(mic)加上连过或连着的手机、设备(需求 26)。"""
        self._admin(p)
        return self._inputs()

    def _inputs(self) -> list[dict[str, Any]]:
        ingest = getattr(self.rt, "ingest", None)
        live = {s["name"]: s for s in ingest.sources_status()} if ingest is not None else {}
        paused = ingest.paused_names() if ingest is not None else set()
        mgr = self.rt.sources
        verified_map = self.store.get_recorder_verified_map()
        names = {s.name: s.kind for s in self.store.list_sources() if s.kind in {"device", "mic"}}
        names.update({d.name: "device" for d in self.store.list_devices(approved_only=True)})
        for tok in self.store.list_tokens():
            if not tok.revoked_at and tok.client in {"macos", "windows", "phone", "recorder"}:
                names.setdefault(tok.name, "device")
        names.update({n: s["kind"] for n, s in live.items()})
        out: list[dict[str, Any]] = []
        mic_status = mgr.status() if mgr is not None else None
        out.append({
            "name": "mic", "kind": "mic", "online": bool(mic_status and mic_status["state"] == "listening"),
            "paused": bool(mic_status and mic_status["paused"]), "muted": False, "mode": None,
            "state": mic_status["state"] if mic_status else "disabled",
            "local_client": mic_status.get("local_client") if mic_status else None,
            "last_audio_at": live.get("mic", {}).get("last_audio_at"),
            "enabled": bool(mic_status and mic_status["enabled"]),
        })  # fmt: skip
        stored = {r[0]: r[1] for r in self.store._query(
            "SELECT s.name, max(a.started_at) FROM sources s JOIN audio a ON a.source_id=s.id GROUP BY s.id")}
        transcripts = {r[0]: r[1] for r in self.store._query(
            "SELECT s.name, max(t.started_at) FROM sources s JOIN segments t ON t.source_id=s.id GROUP BY s.id")}
        for name in sorted(n for n in names if n != "mic"):
            s = live.get(name, {})
            last_contact_at = s.get("last_contact_at") or verified_map.get(name)
            verified_at = s.get("verified_at") or verified_map.get(name) or s.get("last_audio_at")
            out.append({
                "name": name, "kind": names[name], "online": bool(s.get("online")), "paused": name in paused,
                "muted": bool(s.get("muted")), "mode": s.get("mode"), "last_audio_at": s.get("last_audio_at"),
                "stored_at": stored.get(name), "transcribed_at": transcripts.get(name),
                "last_contact_at": last_contact_at, "verified_at": verified_at,
                "verified": bool(verified_at or last_contact_at), "enabled": True,
            })  # fmt: skip
        return out

    def pause_listening(self, p: Principal, paused: bool, source: str | None = None) -> dict[str, Any]:
        """暂停或恢复收音。source 为空时对全部输入源;为 mic 时只暂停电脑麦克风(关闭音频流,系统指示灯熄灭);
        其他名字是手机或设备,服务端丢弃它的音频并通知它。设备接收暂停持续到手动恢复。"""
        if "device:manage" not in p.scopes:
            self._admin(p)
        if self.rt.sources is None or getattr(self.rt, "ingest", None) is None:
            raise InvalidInput("暂停只能在 serve 运行时进行,请通过 HTTP 模式的 MCP 或管理后台操作")
        inputs = [i["name"] for i in self._inputs()]
        if source is not None and source not in inputs:
            raise InvalidInput(f"没有这个输入源 {source}。可选: {', '.join(inputs)}")
        targets = inputs if source is None else [source]
        for name in targets:
            if name == "mic":
                self.rt.sources.pause() if paused else self.rt.sources.resume()
            else:
                self.rt.ingest.set_paused(name, bool(paused))
        self.store.add_admin_log(p.name, "pause_listening", f"paused={bool(paused)} source={source or 'all'}")
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed()
        return {"ok": True, "mic": self.rt.sources.status(), "sources": self._inputs()}

    def set_merge(self, p: Principal, enabled: bool | None = None, min_similarity: float | None = None) -> dict[str, Any]:
        """多个输入源同时收音时,同一段话被重复听到是否合并成一份(需求 27.2)。"""
        self._admin(p)
        changes: dict[str, Any] = {}
        if enabled is not None:
            changes["sources.merge.enabled"] = bool(enabled)
        if min_similarity is not None:
            try:
                value = round(float(min_similarity), 3)
            except (TypeError, ValueError):
                raise InvalidInput("相似度阈值应为数字") from None
            if not 0.3 <= value <= 0.95:
                raise InvalidInput("相似度阈值应在 0.3 到 0.95 之间")
            changes["sources.merge.min_similarity"] = value
        if not changes:
            raise InvalidInput("没有要修改的项")
        return self._patch(p, "set_merge", changes, _detail(changes))

    def set_network(self, p: Principal, enabled: bool) -> dict[str, Any]:
        self._admin(p)
        return self._patch(p, "set_network", {"sources.network.enabled": bool(enabled)}, f"enabled={bool(enabled)}")

    def list_audio_devices(self, p: Principal) -> list[dict[str, Any]]:
        if "device:manage" not in p.scopes:
            self._admin(p)
        return self.rt.sources.list_devices() if self.rt.sources else []

    # ---- 语音识别 ----

    def set_asr_local(
        self, p: Principal, model: str, language: str | None = None, mirror: str | None = None,
    ) -> dict[str, Any]:
        """模型已下载时立即切换;未下载时先在后台下载,完成后才切换,下载期间继续用原来的模型。"""
        self._admin(p)
        from importlib.util import find_spec
        if not find_spec("faster_whisper") or (is_sherpa_asr(model) and not find_spec("sherpa_onnx")):
            raise InvalidInput("请先安装 asr 或 sensevoice 转写运行库")
        if model not in catalog_names():
            raise InvalidInput(f"本地模型只能是 {', '.join(catalog_names())}")
        if language is not None:
            language = language.strip().lower()
            if language in {"auto", "other"}:
                language = ""
            if not re.fullmatch(r"[a-z]{0,3}", language):
                raise InvalidInput("language 为语言代码(如 zh、en),留空为自动识别")
        if mirror is not None:
            self.set_asr_mirror(p, mirror)
        if language is None and model in self._pending_asr:
            language = self._pending_asr[model][1]  # 重复点击时沿用之前选的语言
        selected_language = self.rt.cfg.asr.language if language is None else language
        if not model_supports_language(model, selected_language):
            info = model_info(model)
            supported = info.languages if info and info.languages else "zh / en"
            raise InvalidInput(f"{model_label(model)} 支持语言：{supported}，留空为自动识别。其他语言可选 Whisper。")
        if not self.downloads.is_downloaded(model):
            self._pending_asr = {model: (p, language)}  # 只保留最后一次选择
            self.downloads.start(model, self.rt.cfg.asr.mirror, on_done=self._downloaded,
                                 on_error=lambda msg, m=model: self._download_failed(m, msg))  # fmt: skip
            self.store.add_admin_log(p.name, "asr_download_start", f"model={model}")
            return {"ok": True, "downloading": True, "model": model}
        return self._switch_asr(p, model, language)

    def _switch_asr(self, p: Principal, model: str, language: str | None) -> dict[str, Any]:
        changes: dict[str, Any] = {"asr.provider": "local", "asr.model": model}
        if language is not None:
            changes["asr.language"] = language
        return self._patch(p, "set_asr_local", changes, _detail(changes))

    def _downloaded(self, model: str) -> None:
        """在下载线程里调用:用户最后一次选的就是这个模型时才切换。"""
        with self._model_lock:
            pending = self._pending_asr.pop(model, None)
            self.store.add_admin_log(pending[0].name if pending else "locket", "asr_download_done", f"model={model}")
            if pending is not None:
                self._switch_asr(pending[0], model, pending[1])

    def _download_failed(self, model: str, message: str) -> None:
        pending = self._pending_asr.pop(model, None)
        self.store.add_admin_log(pending[0].name if pending else "locket", "asr_download_failed",
                                 f"model={model}")  # fmt: skip

    def set_asr_mirror(self, p: Principal, mirror: str) -> dict[str, Any]:
        self._admin(p)
        mirror = (mirror or "").strip().rstrip("/")
        if mirror not in {"", "auto", "official"} and (urlparse(mirror).scheme != "https" or not urlparse(mirror).hostname):
            raise InvalidInput("下载源必须是 auto、official、留空或 https:// 开头的地址")
        detail = mirror if mirror in {"auto", "official"} else (urlparse(mirror).hostname or "huggingface")
        return self._patch(p, "set_asr_mirror", {"asr.mirror": mirror}, f"mirror={detail}")

    def use_asr(self, p: Principal, provider: str) -> dict[str, Any]:
        """在本地和已配置好的云端 ASR 之间切换。"""
        self._admin(p)
        if provider == "local":
            if not self.rt.cfg.asr.model:
                raise InvalidInput("尚未选择本地语音识别模型，请先从推荐列表中选择并下载")
            return self._patch(p, "use_asr", {"asr.provider": "local"}, "provider=local")
        if provider != "cloud":
            raise InvalidInput("provider 只能是 local 或 cloud")
        cloud = self.rt.cfg.asr.cloud
        if not cloud.configured:
            raise OwnerOnly(f"云端 ASR 还没有配置,请用户在管理后台配置:{self.admin_url()}")
        if not cloud.is_local and not cloud.consent:
            raise OwnerOnly(f"云端 ASR 需要用户本人在管理后台确认隐私风险:{self.admin_url()}")
        if not cloud.is_local and not cloud.api_key():
            raise OwnerOnly(f"云端 ASR 还没有 API Key,请用户在管理后台填写:{self.admin_url()}")
        return self._patch(p, "use_asr", {"asr.provider": "cloud"}, "provider=cloud")

    def configure_asr_cloud(
        self,
        p: Principal,
        provider: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        consent: bool = False,
    ) -> dict[str, Any]:
        self._owner(p, "配置云端 ASR")
        preset = _asr_preset(provider)
        url = _check_url(base_url or preset.base_url)
        model = _check_model(model)
        if not is_local_url(url) and not consent:
            raise ConsentRequired(f"云端 ASR 会把录音发送到 {urlparse(url).hostname}。请勾选确认后再保存。")
        if api_key:
            self._save_key(preset.key_env, api_key)
        has_key = bool(os.environ.get(preset.key_env))
        if preset.auth == "api_key" and not has_key:
            raise InvalidInput(f"{preset.name} 需要 API Key")
        changes = {
            "asr.provider": "cloud",
            "asr.cloud.provider": preset.id,
            "asr.cloud.base_url": url,
            "asr.cloud.model": model,
            "asr.cloud.api_key_env": preset.key_env if has_key else "",
            "asr.cloud.consent": bool(consent),
        }
        return self._patch(p, "configure_asr_cloud", changes, f"provider={preset.id} model={model}")

    # ---- 记忆整理(LLM) ----

    def configure_llm(
        self,
        p: Principal,
        provider: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        consent: bool = False,
        fallback: Any = _UNSET,
        context_window: int | None = None,
        output_tokens: int | None = None,
    ) -> dict[str, Any]:
        self._owner(p, "配置记忆整理模型和密钥")
        if context_window is not None and (type(context_window) is not int or context_window < 0):
            raise InvalidInput("context_window 应为非负整数")
        if output_tokens is not None and (type(output_tokens) is not int or output_tokens < 0):
            raise InvalidInput("output_tokens 应为非负整数")
        preset = _llm_preset(provider)
        url = _check_url(base_url if preset.id == "custom" else provider_base_url(preset, in_container()))
        model = _check_model(model)
        local = is_local_url(url)
        if not local and not consent:
            raise ConsentRequired(
                f"{preset.name} 是云端服务,转写文本、摘要和画像会发送到 {urlparse(url).hostname}。请勾选确认后再保存。"
            )
        key_env = preset.key_env
        if api_key and key_env:
            self._save_key(key_env, api_key)
        has_key = bool(key_env and os.environ.get(key_env))
        if preset.auth == "api_key" and not has_key:
            raise InvalidInput(f"{preset.name} 需要 API Key(或先登录)")
        consented = list(self.rt.cfg.llm.consented)
        if not local and preset.id not in consented:
            consented.append(preset.id)
        primary_key_env = key_env if has_key else ""
        changes: dict[str, Any] = {
            "llm.provider": preset.id,
            "llm.base_url": url,
            "llm.model": model,
            "llm.api_key_env": primary_key_env,
            "llm.consent": not local,
            "llm.consented": consented,
        }
        if context_window is not None:
            changes["llm.context_window"] = context_window
        if output_tokens is not None:
            changes["llm.output_tokens"] = output_tokens
        if fallback is not _UNSET:
            changes.update(
                self._fallback_changes(
                    "llm.fallback.",
                    fallback,
                    primary_endpoint=(preset.id, url, primary_key_env, not local),
                    existing_fb=self.rt.cfg.llm.fallback,
                    custom_key_env="LOCKET_LLM_FALLBACK_API_KEY",
                    consented=consented,
                    label="默认备用模型",
                )
            )
            changes["llm.consented"] = consented
        return self._patch(p, "configure_llm", changes, f"provider={preset.id} model={model}")

    def use_llm(self, p: Principal, provider: str, model: str | None = None) -> dict[str, Any]:
        """Agent 切换服务商:只能切到用户确认过且有密钥的云端服务商,或本地服务商。"""
        self._admin(p)
        cfg = self.rt.cfg
        preset = _llm_preset(provider)
        if preset.id == "custom":
            if cfg.llm.provider != "custom":
                raise OwnerOnly(f"自定义地址需要用户在管理后台填写:{self.admin_url()}")
            url = cfg.llm.base_url
        else:
            url = provider_base_url(preset, in_container())
        local = is_local_url(url)
        key_env = preset.key_env if preset.auth != "none" else ""
        key = os.environ.get(key_env) if key_env else None
        if not local:
            if preset.id not in cfg.llm.consented:
                raise OwnerOnly(f"{preset.name} 还没有经用户确认隐私风险,请用户在管理后台确认:{self.admin_url()}")
            if preset.auth == "api_key" and not key:
                raise OwnerOnly(f"{preset.name} 还没有 API Key,请用户在管理后台填写或登录:{self.admin_url()}")
        if not model and cfg.llm.provider == preset.id:
            model = cfg.llm.model
        model = model or self._suggest(url, key, preset)
        changes = {
            "llm.provider": preset.id,
            "llm.base_url": url,
            "llm.model": _check_model(model),
            "llm.api_key_env": key_env if key else "",
            "llm.consent": not local,
        }
        return self._patch(p, "use_llm", changes, f"provider={preset.id} model={model}")

    def _suggest(self, url: str, key: str | None, preset: Provider) -> str:
        if not preset.suggested:
            raise InvalidInput("请指定 model,可以用 list_llm_models 查看可用模型")
        models = self._models(url, key)
        chosen = pick_model(models, preset.suggested)
        if not chosen:
            raise InvalidInput(f"没有找到推荐模型 {preset.suggested},请指定 model")
        return chosen

    def list_llm_models(
        self,
        p: Principal,
        provider: str,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        reuse_endpoint: str | None = None,
        fallback: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        if base_url or api_key:
            self._owner(p, "用新的地址或密钥查询模型")
        if reuse_endpoint:
            resolved_provider, url, _, key, _ = self._resolve_existing_endpoint(reuse_endpoint)
            preset = LLM_PROVIDERS.get(resolved_provider)
        else:
            preset = _llm_preset(provider)
            url, key = self._llm_endpoint_for_probe(preset, base_url, api_key, fallback=fallback)
            resolved_provider = preset.id
        models = sorted(self._models(url, key))
        suggested = pick_model(models, preset.suggested) if (preset and preset.suggested) else None
        return {"provider": resolved_provider, "models": models, "suggested": suggested}

    def test_llm(
        self,
        p: Principal,
        provider: str,
        model: str,
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        reuse_endpoint: str | None = None,
        fallback: bool = False,
    ) -> dict[str, Any]:
        """发一条不含个人数据的测试消息。不写任何文件。"""
        self._owner(p, "测试模型")
        if reuse_endpoint:
            _, url, _, key, _ = self._resolve_existing_endpoint(reuse_endpoint)
        else:
            preset = _llm_preset(provider)
            url, key = self._llm_endpoint_for_probe(preset, base_url, api_key, fallback=fallback)
        client = self._make_client(url, key, _check_model(model))
        try:
            reply = client.chat([{"role": "user", "content": TEST_PROMPT}])
        except LLMError as err:
            raise InvalidInput(f"测试失败: {err}") from None
        finally:
            _close_probe_client(client)
        return {"ok": True, "reply": (reply.content or "").strip()[:60]}

    def _llm_endpoint_for_probe(
        self, preset: Provider, base_url: str | None, api_key: str | None, *, fallback: bool = False
    ) -> tuple[str, str | None]:
        if fallback and preset.id == "custom":
            cfg = self.rt.cfg
            fb = cfg.llm.fallback
            url = _check_url(
                base_url
                or (fb.base_url if fb and fb.provider == "custom" else (cfg.llm.base_url if cfg.llm.provider == "custom" else ""))
            )
            stored: str | None = None
            if fb and _same_origin(fb.base_url, url) and fb.api_key_env:
                stored = fb.api_key()
            elif cfg.llm.base_url and _same_origin(cfg.llm.base_url, url) and cfg.llm.api_key_env:
                stored = cfg.llm.api_key()
            # 仅当目标与已配置端点同源时才复用旧密钥，防止探测新地址时泄漏密钥
            return url, api_key or stored or None
        return self._endpoint(preset, base_url, api_key)

    def disable_llm(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "关闭记忆整理")
        changes = {
            "llm.provider": "",
            "llm.base_url": "",
            "llm.model": "",
            "llm.api_key_env": "",
            "llm.consent": False,
            **_clear_endpoint_changes("llm.fallback."),
        }
        return self._patch(p, "disable_llm", changes)

    def _route_endpoint(
        self,
        task: str,
        mode: str,
        provider: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        fallback: bool = False,
    ) -> tuple[str, str | None, str, str]:
        """Resolve (url, key, resolved_provider, key_env_candidate) for a task route."""
        cfg = self.rt.cfg
        if task not in model_routes.TASKS:
            raise InvalidInput(f"未知任务路由: {task}")
        if mode == "same_endpoint":
            if not cfg.llm.configured:
                raise InvalidInput("请先配置默认记忆整理模型")
            return cfg.llm.base_url, api_key or cfg.llm.api_key(), cfg.llm.provider, cfg.llm.api_key_env
        if mode != "custom":
            raise InvalidInput("mode 只能是 default、same_endpoint 或 custom")
        preset = _llm_preset(provider or "custom")
        existing = cfg.routes.get(task)
        existing_fb = existing.fallback if existing else None
        if preset.id == "custom":
            if fallback:
                fallback_url = (
                    existing_fb.base_url
                    if existing_fb and existing_fb.provider == "custom"
                    else (existing.base_url if existing and existing.provider == "custom" else (cfg.llm.base_url if cfg.llm.provider == "custom" else ""))
                )
                url = _check_url(base_url or fallback_url)
                stored: str | None = None
                key_env = f"LOCKET_ROUTE_{task.upper()}_FALLBACK_API_KEY"
                if existing_fb and _same_origin(existing_fb.base_url, url) and existing_fb.api_key_env:
                    stored = existing_fb.api_key()
                    key_env = existing_fb.api_key_env
                elif existing and _same_origin(existing.base_url, url) and existing.api_key_env:
                    stored = existing.api_key()
                    key_env = existing.api_key_env
                elif cfg.llm.base_url and _same_origin(cfg.llm.base_url, url) and cfg.llm.api_key_env:
                    stored = cfg.llm.api_key()
                    key_env = cfg.llm.api_key_env
                return url, api_key or stored or None, "custom", key_env
            fallback_url = (
                existing.base_url
                if existing and existing.provider == "custom"
                else (cfg.llm.base_url if cfg.llm.provider == "custom" else "")
            )
            url = _check_url(base_url or fallback_url)
            stored = None
            key_env = f"LOCKET_ROUTE_{task.upper()}_API_KEY"
            if existing and _same_origin(existing.base_url, url) and existing.api_key_env:
                stored = existing.api_key()
                key_env = existing.api_key_env
            elif cfg.llm.base_url and _same_origin(cfg.llm.base_url, url) and cfg.llm.api_key_env:
                stored = cfg.llm.api_key()
                key_env = cfg.llm.api_key_env
            return url, api_key or stored or None, "custom", key_env
        url = provider_base_url(preset, in_container())
        key_env = preset.key_env if preset.auth != "none" else ""
        stored = os.environ.get(key_env) if key_env else None
        return url, api_key or stored or None, preset.id, key_env

    def list_route_models(
        self,
        p: Principal,
        task: str,
        mode: str = "same_endpoint",
        provider: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        reuse_endpoint: str | None = None,
        fallback: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        if base_url or api_key:
            self._owner(p, "用新的地址或密钥查询任务路由模型")
        if task not in model_routes.TASKS:
            raise InvalidInput(f"未知任务路由: {task}")
        if reuse_endpoint:
            resolved_provider, url, _, key, _ = self._resolve_existing_endpoint(reuse_endpoint)
        else:
            url, key, resolved_provider, _ = self._route_endpoint(
                task, mode, provider, base_url, api_key, fallback=fallback
            )
        models = sorted(self._models(url, key))
        preset = _llm_preset(resolved_provider) if resolved_provider in LLM_PROVIDERS else None
        suggested = pick_model(models, preset.suggested) if (preset and preset.suggested) else None
        return {"task": task, "provider": resolved_provider, "models": models, "suggested": suggested}

    def test_route_model(
        self,
        p: Principal,
        task: str,
        mode: str,
        model: str,
        provider: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        *,
        reuse_endpoint: str | None = None,
        fallback: bool = False,
    ) -> dict[str, Any]:
        self._owner(p, "测试任务路由模型")
        if task not in model_routes.TASKS:
            raise InvalidInput(f"未知任务路由: {task}")
        if reuse_endpoint:
            _, url, _, key, _ = self._resolve_existing_endpoint(reuse_endpoint)
        else:
            url, key, _, _ = self._route_endpoint(
                task, mode, provider, base_url, api_key, fallback=fallback
            )
        client = self._make_client(url, key, _check_model(model))
        try:
            reply = client.chat([{"role": "user", "content": TEST_PROMPT}])
        except LLMError as err:
            raise InvalidInput(f"测试失败: {err}") from None
        finally:
            _close_probe_client(client)
        return {"ok": True, "reply": (reply.content or "").strip()[:60]}

    def configure_model_route(
        self,
        p: Principal,
        task: str,
        mode: str,
        *,
        provider: str = "",
        model: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        consent: bool = False,
        context_window: int = 0,
        output_tokens: int = 0,
        fallback: Any = _UNSET,
    ) -> dict[str, Any]:
        self._owner(p, "配置任务路由模型")
        if task not in model_routes.TASKS:
            raise InvalidInput(f"未知任务路由: {task}")
        if mode not in ("default", "same_endpoint", "custom"):
            raise InvalidInput("mode 只能是 default、same_endpoint 或 custom")
        if type(context_window) is not int or context_window < 0:
            raise InvalidInput("context_window 应为非负整数")
        if type(output_tokens) is not int or output_tokens < 0:
            raise InvalidInput("output_tokens 应为非负整数")
        prefix = f"routes.{task}."
        if mode == "default":
            changes: dict[str, Any] = {
                **_clear_endpoint_changes(prefix),
                **_clear_endpoint_changes(f"{prefix}fallback."),
            }
            self._patch(p, "configure_route", changes, f"task={task} mode=default")
            return {"ok": True, "routes": model_routes.describe(self.rt.cfg), "features": self.feature_status(p)}
        existing = self.rt.cfg.routes.get(task)
        existing_fb = existing.fallback if existing else None
        if mode == "same_endpoint":
            cfg = self.rt.cfg
            if not cfg.llm.configured:
                raise InvalidInput("请先配置默认记忆整理模型")
            checked_model = _check_model(model)
            changes = {
                f"{prefix}provider": cfg.llm.provider,
                f"{prefix}base_url": cfg.llm.base_url,
                f"{prefix}model": checked_model,
                f"{prefix}api_key_env": cfg.llm.api_key_env,
                f"{prefix}consent": bool(cfg.llm.consent),
                f"{prefix}context_window": context_window,
                f"{prefix}output_tokens": output_tokens,
            }
            if fallback is not _UNSET:
                changes.update(
                    self._fallback_changes(
                        f"{prefix}fallback.",
                        fallback,
                        primary_endpoint=(cfg.llm.provider, cfg.llm.base_url, cfg.llm.api_key_env, bool(cfg.llm.consent)),
                        existing_fb=existing_fb,
                        custom_key_env=f"LOCKET_ROUTE_{task.upper()}_FALLBACK_API_KEY",
                        label=f"任务 {task} 备用模型",
                    )
                )
            self._patch(p, "configure_route", changes, f"task={task} mode=same_endpoint model={checked_model}")
            return {"ok": True, "routes": model_routes.describe(self.rt.cfg), "features": self.feature_status(p)}
        # mode == "custom"
        preset = _llm_preset(provider or "custom")
        checked_model = _check_model(model)
        if preset.id == "custom":
            url = _check_url(base_url)
            local = is_local_url(url)
            if not local and not consent:
                raise ConsentRequired(
                    f"任务 {task} 将向 {urlparse(url).hostname} 发送文本，请勾选同意后再保存。"
                )
            key_env = f"LOCKET_ROUTE_{task.upper()}_API_KEY"
            if api_key and api_key.strip():
                self._save_key(key_env, api_key.strip())
                final_key_env = key_env
            elif existing and existing.base_url.rstrip("/") == url.rstrip("/") and existing.api_key_env:
                final_key_env = existing.api_key_env
            elif self.rt.cfg.llm.base_url.rstrip("/") == url.rstrip("/") and self.rt.cfg.llm.api_key_env:
                final_key_env = self.rt.cfg.llm.api_key_env
            else:
                final_key_env = ""
        else:
            url = provider_base_url(preset, in_container())
            local = is_local_url(url)
            if not local and not consent:
                raise ConsentRequired(
                    f"任务 {task} 将向 {urlparse(url).hostname} 发送文本，请勾选同意后再保存。"
                )
            final_key_env = preset.key_env if preset.auth != "none" else ""
            if api_key and api_key.strip() and final_key_env:
                self._save_key(final_key_env, api_key.strip())
            has_key = bool(final_key_env and os.environ.get(final_key_env))
            if preset.auth == "api_key" and not has_key:
                raise InvalidInput(f"{preset.name} 需要 API Key")
            if not has_key:
                final_key_env = ""
        primary_consent = not local and bool(consent)
        changes = {
            f"{prefix}provider": preset.id,
            f"{prefix}base_url": url,
            f"{prefix}model": checked_model,
            f"{prefix}api_key_env": final_key_env,
            f"{prefix}consent": primary_consent,
            f"{prefix}context_window": context_window,
            f"{prefix}output_tokens": output_tokens,
        }
        if fallback is not _UNSET:
            changes.update(
                self._fallback_changes(
                    f"{prefix}fallback.",
                    fallback,
                    primary_endpoint=(preset.id, url, final_key_env, primary_consent),
                    existing_fb=existing_fb,
                    custom_key_env=f"LOCKET_ROUTE_{task.upper()}_FALLBACK_API_KEY",
                    label=f"任务 {task} 备用模型",
                )
            )
        self._patch(p, "configure_route", changes, f"task={task} mode=custom model={checked_model}")
        return {"ok": True, "routes": model_routes.describe(self.rt.cfg), "features": self.feature_status(p)}

    def _endpoint(self, preset: Provider, base_url: str | None, api_key: str | None) -> tuple[str, str | None]:
        cfg = self.rt.cfg
        if preset.id == "custom":
            url = _check_url(base_url or (cfg.llm.base_url if cfg.llm.provider == "custom" else ""))
            stored = (
                cfg.llm.api_key()
                if cfg.llm.provider == "custom" and _same_origin(cfg.llm.base_url, url)
                else None
            )
            return url, api_key or stored or None
        url = provider_base_url(preset, in_container())
        stored = os.environ.get(preset.key_env) if preset.key_env else None
        return url, api_key or stored or None

    def _models(self, url: str, key: str | None) -> list[str]:
        client = self._make_client(url, key, "")
        try:
            return client.list_models()
        except LLMError as err:
            raise InvalidInput(f"读取模型列表失败: {err}") from None
        finally:
            _close_probe_client(client)

    # ---- OpenRouter 登录 ----

    def openrouter_start(self, p: Principal, callback_url: str | None) -> dict[str, str]:
        self._owner(p, "登录 OpenRouter")
        url, state = self._login.start(callback_url)
        return {"url": url, "state": state}

    def openrouter_finish(self, p: Principal, state: str, code: str) -> dict[str, Any]:
        self._owner(p, "登录 OpenRouter")
        try:
            key = self._login.finish(state, code)
        except LoginError as err:
            raise InvalidInput(str(err)) from None
        name = LLM_PROVIDERS["openrouter"].key_env
        self._save_key(name, key)
        self.store.add_admin_log(p.name, "openrouter_login", "已取得密钥")
        return {"ok": True, "key": secret_status(name)}

    # ---- 令牌 ----

    def list_tokens(self, p: Principal) -> list[dict[str, Any]]:
        return self.list_connections(p)

    def add_token(self, p: Principal, name: str, scopes: list[str]) -> dict[str, Any]:
        """旧接口:本机接入、客户端「其他」。"""
        return self.create_connection(p, "other", scopes, "local", name)

    def revoke_token(self, p: Principal, name: str) -> dict[str, Any]:
        return self.revoke_connection(p, name, purge_unused=False)

    # ---- MCP OAuth 2.1 客户端管理 ----

    def _oauth_admin(self, p: Principal, action: str) -> None:
        self._admin(p)
        if p.bounded:
            raise PermissionDenied(f"项目受限接入不能{action}")

    def list_oauth_clients(self, p: Principal) -> dict[str, Any]:
        self._oauth_admin(p, "管理 OAuth 客户端")
        if "owner" in p.scopes:
            return {"items": self.store.list_oauth_clients()}
        return {"items": self.store.list_oauth_clients(created_by=p.name)}

    def create_oauth_client(self, p: Principal, name: str, redirect_uris: list[str]) -> dict[str, Any]:
        from .oauth_mcp import MAX_CLIENT_NAME_LEN, MAX_REDIRECT_URIS, validate_redirect_uri
        from .store import OAuthError

        self._oauth_admin(p, "创建 OAuth 客户端")
        cleaned_name = (name or "").strip()
        if not cleaned_name or len(cleaned_name) > MAX_CLIENT_NAME_LEN:
            raise InvalidInput(f"客户端名称需为 1 到 {MAX_CLIENT_NAME_LEN} 个字符")
        if not isinstance(redirect_uris, list) or not redirect_uris:
            raise InvalidInput("请至少填写一个重定向 URI")
        if len(redirect_uris) > MAX_REDIRECT_URIS:
            raise InvalidInput(f"最多填写 {MAX_REDIRECT_URIS} 个重定向 URI")
        validated: list[str] = []
        for raw in redirect_uris:
            try:
                uri = validate_redirect_uri(raw)
            except OAuthError as err:
                raise InvalidInput(err.description) from None
            if uri not in validated:
                validated.append(uri)
        record = self.store.create_oauth_client(
            cleaned_name,
            validated,
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method="client_secret_post",
            scope="mcp",
            source="manual",
            created_by=p.name,
        )
        self.store.add_admin_log(p.name, "create_oauth_client", f"client_id={record['client_id']} name={cleaned_name}")
        return {
            "client_id": record["client_id"],
            "client_secret": record.get("client_secret", ""),
            "client_name": record["client_name"],
            "redirect_uris": record["redirect_uris"],
            "created_by": record.get("created_by", ""),
            "created_at": record["created_at"],
        }

    def delete_oauth_client(self, p: Principal, client_id: str) -> dict[str, Any]:
        self._oauth_admin(p, "删除 OAuth 客户端")
        cid = (client_id or "").strip()
        if not cid:
            raise InvalidInput("缺少 client_id")
        existing = self.store.get_oauth_client(cid)
        if existing is None:
            raise InvalidInput("找不到该 OAuth 客户端")
        if "owner" not in p.scopes and existing.get("created_by") != p.name:
            raise PermissionDenied("只能删除你自己创建的 OAuth 客户端")
        self.store.delete_oauth_client(cid)
        self.store.add_admin_log(p.name, "delete_oauth_client", f"client_id={cid}")
        return {"ok": True}

    # ---- MCP 接入管理(需求 25) ----

    def connection_options(self, p: Principal, client: str | None = None) -> dict[str, Any]:
        """各种接入方式的地址和是否可用;不可用时给出原因和要去的页面。"""
        self._admin(p)
        st = self.access_status(p)
        port, ts = st["port"], st["tailscale"]
        ts_url = ts.get("url") if ts.get("mode") in {"serve", "funnel"} else None
        public = ts_url if ts.get("mode") == "funnel" and st["require_access_token"] else None
        custom = st["public_url"] if st["require_access_token"] else None
        options = [{"via": "local", "available": True, "url": mcp_url(f"http://127.0.0.1:{port}"), "stdio": not st["in_container"]}]
        lan: dict[str, Any] = {"via": "lan", "available": False, "page": "access"}
        if not st["lan_enabled"]:
            lan["reason"] = "先在「网络接入」页打开「允许局域网设备接入」并重启服务"
        elif st["lan_urls"]:
            urls = [mcp_url(entry["base"]) for entry in st["lan_urls"]]
            lan |= {"available": True, "url": urls[0], "other_urls": urls[1:],
                    "warning": "局域网地址是 http,令牌在局域网里明文传输;只在你信任的网络里使用"}  # fmt: skip
        elif st["in_container"]:
            lan["reason"] = "请先在「网络接入」页填写 Docker 宿主机的局域网地址"
        else:
            lan["reason"] = "没有找到这台电脑的局域网地址"
        options.append(lan)
        options.append({"via": "tailscale", "available": True, "url": mcp_url(ts_url)} if ts_url and ts.get("mode") == "serve" else
                       {"via": "tailscale", "available": False, "page": "access",
                        "reason": "先在「网络接入」页开启 Tailscale Serve(只有你 tailnet 里的设备能访问)"})  # fmt: skip
        options.append({"via": "public", "available": True, "url": mcp_url(public)} if public else
                       {"via": "public", "available": False, "page": "access",
                        "reason": "先在「网络接入」页开启 Tailscale Funnel"})  # fmt: skip
        options.append({"via": "custom", "available": True, "url": mcp_url(custom)} if custom else
                       {"via": "custom", "available": False, "page": "access",
                        "reason": "先在「网络接入」页启用令牌鉴权并填写自定义公网 HTTPS 地址"})  # fmt: skip
        for o in options:
            o.setdefault("stdio", False)
            if client and o["available"]:
                ok, why = client_supports(client, o["url"])
                if not ok:
                    o.update(available=False, reason=why)
            if o["available"] and is_skill_only_client(client):
                o["url"] = skill_api_url(o["url"])
                o["stdio"] = False
        return {"options": options, "default": "local"}

    def _option(self, p: Principal, client: str, via: str) -> dict[str, Any]:
        options = {o["via"]: o for o in self.connection_options(p, client)["options"]}
        found = options.get(via)
        if found is None:
            raise InvalidInput("via 只能是 local、lan、tailscale、public 或 custom")
        # Previous versions stored custom HTTPS connections as public.
        if via == "public" and not found["available"] and options["custom"]["available"]:
            return options["custom"]
        if not found["available"]:
            raise InvalidInput(found["reason"])
        return found

    def _check_grant(self, p: Principal, scopes: list[str]) -> frozenset[str]:
        """本人不受限(仍须满足 delete:any 必须配 admin);Agent 不能授予管理或跨来源删除权限,也不能超过自己的权限(需求 25.6)。"""
        if not isinstance(scopes, list) or not scopes:
            raise InvalidInput("请至少选择一项权限")
        try:
            scope_set = validate_scopes(scopes, allow_owner=False)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        if "owner" in p.scopes:
            return scope_set
        if "admin" in scope_set or "delete:any" in scope_set or scope_set.intersection(DELEGATED):
            raise OwnerOnly("创建带管理或跨来源删除权限的接入只能由用户本人在管理后台完成")
        if not expand_scopes(scope_set) <= expand_scopes(p.scopes):
            raise PermissionDenied(f"不能授予超过你自己的权限({', '.join(sorted(p.scopes))})")
        return scope_set

    def _require_batch_password(self, p: Principal, body: dict[str, Any], count: int) -> None:
        """WP10(c):范围/批量删除超过 10 条时需要二次输入控制台密码。

        尚未设置控制台密码时(首次初始化)不拦截,避免锁死;设置后凭 password 字段校验 password_hash。
        """
        if count <= BATCH_DELETE_PASSWORD_THRESHOLD:
            return
        stored = str(getattr(self.rt.cfg, "password_hash", "") or "")
        if not stored:
            return
        password = body.get("password")
        if not isinstance(password, str) or not verify_password(password, stored):
            raise InvalidInput("删除超过 10 条记录需要输入控制台访问密码", code="password_required")

    def _mine(self, p: Principal, name: str) -> TokenInfo:
        found = [t for t in self.store.list_tokens() if t.name == name and not t.revoked_at]
        if not found:
            raise InvalidInput(f"没有找到有效的接入 {name}")
        if "owner" not in p.scopes and found[0].created_by != p.name:
            raise PermissionDenied("只能操作你自己创建的接入")
        if "owner" in found[0].scopes:
            raise InvalidInput(f"{name} 是本人令牌,只能用命令行管理")
        return found[0]

    def _resolve_mcp_target(
        self, p: Principal, client: str | None = None, via: str | None = None,
    ) -> tuple[str, bool]:
        """解析该接入当前对应的 MCP 地址与 stdio 支持情况，远端不可用时回退到本地地址。"""
        safe_client = client if client in CLIENTS else None
        opts = self.connection_options(p, safe_client)["options"]
        target_via = via or "local"
        for opt in opts:
            if opt.get("via") == target_via and opt.get("url"):
                return str(opt["url"]), bool(opt.get("stdio"))
        if target_via in {"public", "tailscale"}:
            fallback = "custom" if target_via == "public" else "public"
            custom_opt = next((opt for opt in opts if opt["via"] == fallback and opt["available"]), None)
            if custom_opt:
                return str(custom_opt["url"]), False
        local_opt = next((opt for opt in opts if opt.get("via") == "local" and opt.get("url")), None)
        if local_opt:
            return str(local_opt["url"]), bool(local_opt.get("stdio"))
        fallback_url = mcp_url(f"http://127.0.0.1:{self.rt.cfg.server.port}")
        if is_skill_only_client(safe_client):
            fallback_url = skill_api_url(fallback_url)
        return fallback_url, False

    def get_global_instructions(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return self.store.get_global_instructions()

    def set_global_instructions(
        self, p: Principal, zh: str | None = None, en: str | None = None,
    ) -> dict[str, Any]:
        self._owner(p, "修改全局 Agent 指令")
        if zh is None and en is None:
            raise InvalidInput("请至少提供 zh 或 en")
        for label, val in (("zh", zh), ("en", en)):
            if val is not None and len(val) > 4000:
                raise InvalidInput(f"{label} 最多 4000 个字符")
        res = self.store.set_global_instructions(zh=zh, en=en)
        self.store.add_admin_log(p.name, "set_global_instructions", f"zh={len(res['zh'])} en={len(res['en'])}")
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed(None)
        return res

    def _build_prompts(
        self,
        scopes: Iterable[str],
        sync_config: dict[str, Any] | None = None,
        *,
        url: str,
        stdio: bool = False,
        name: str | None = None,
        client: str | None = None,
    ) -> tuple[dict[str, str], dict[str, str]]:
        global_inst = self.store.get_global_instructions()
        gz = (global_inst.get("zh") or "").strip()
        ge = (global_inst.get("en") or "").strip()
        repo = (getattr(self.rt.cfg.updates, "repo", "") or "").strip() or "gyf2026/locket-memory"
        generated = connection_prompt(
            scopes,
            sync_config,
            url=url,
            name=name,
            server_dir=SERVER_DIR if stdio and not is_skill_only_client(client) else None,
            client=client,
            repo=repo,
        )
        if gz:
            generated["zh"] += f"\n\n【全局规则】\n{gz}"
        if ge:
            generated["en"] += f"\n\n[Global Rules]\n{ge}"
        zh_custom = ((sync_config or {}).get("custom_prompt_zh") or "").strip()
        en_custom = ((sync_config or {}).get("custom_prompt_en") or "").strip()
        eff_zh = f"{zh_custom}\n\n【全局规则】\n{gz}" if (zh_custom and gz) else (zh_custom or generated["zh"])
        eff_en = f"{en_custom}\n\n[Global Rules]\n{ge}" if (en_custom and ge) else (en_custom or generated["en"])
        effective = {
            "zh": eff_zh,
            "en": eff_en,
        }
        return generated, effective

    @_serialize_connection_changes
    def create_connection(
        self,
        p: Principal,
        client: str,
        scopes: list[str],
        via: str = "local",
        name: str = "",
        confirm: bool = False,
        sync_policy: dict[str, Any] | None = None,
        custom_prompt: dict[str, Any] | None = None,
        projects: dict | None = None, new_project: str = "",
        display_name: str | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        if projects is not None or new_project:
            self._owner(p, "设置项目范围")
            if projects is None:
                raise InvalidInput("请先限定项目范围")
        if client not in CLIENTS:
            raise InvalidInput(f"客户端只能是 {'、'.join(CLIENTS)}")
        scope_set = self._check_grant(p, scopes)
        opt = self._option(p, client, via)
        if via in {"public", "custom"} and ("admin" in scope_set or "delete:any" in scope_set) and not confirm:
            raise InvalidInput("公网接入带管理或跨来源删除权限:任何拿到令牌的人都能改你的 Locket 设置。确认风险后再创建(confirm)")
        name = (name or "").strip() or ("agent" if client == "other" else client)
        if not TOKEN_NAME.fullmatch(name):
            raise InvalidInput("名称只能包含字母、数字、点、下划线和短横线,最多 40 个字符")
        policy_args = _parse_sync_policy(sync_policy)
        prompt_args = _parse_custom_prompt(custom_prompt)
        name = self.store.free_token_name(name, mcp=True)
        token = self.store.add_token(name, scope_set, client=client, via=via, created_by=p.name,
                                     projects=projects, new_project=new_project.strip(), display_name=display_name)
        if policy_args or prompt_args:
            sync_config = self.store.upsert_sync_config(name, **policy_args, **prompt_args)
        else:
            sync_config = self.store.upsert_sync_config(name, sync_on_turn=False, sync_scheduled=False)
        self.store.add_admin_log(
            p.name, "create_connection", f"name={name} client={client} via={via} scopes={','.join(sorted(scope_set))}",
        )
        return self._connection_info(name, token, client, via, sorted(scope_set), opt, sync_config=sync_config)

    def _connection_info(
        self,
        name: str,
        token: str,
        client: str,
        via: str,
        scopes: Iterable[str],
        opt: dict[str, Any],
        sync_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        sorted_scopes = sorted(scopes)
        repo = (getattr(self.rt.cfg.updates, "repo", "") or "").strip() or "gyf2026/locket-memory"
        http_endpoint = mcp_url(base_url(opt["url"]))
        clients = client_setups(token, http_endpoint, SERVER_DIR, stdio=opt["stdio"], name=name, repo=repo)
        notes = [opt["warning"]] if opt.get("warning") else []
        stored_sync = sync_config if sync_config is not None else self.store.get_sync_config(name)
        sync = self._connection_sync_status(stored_sync, sorted_scopes)
        generated, effective = self._build_prompts(
            sorted_scopes, sync, url=opt["url"], stdio=bool(opt.get("stdio")), name=name, client=client,
        )
        return {
            "name": name, "token": token, "client": client, "via": via, "url": opt["url"], "scopes": sorted_scopes,
            "setup": clients[client], "clients": clients, "generated_prompt": generated, "prompt": effective,
            "sync_config": sync, "notes": notes,
            "mcp_stdio": clients["other"].get("stdio"), "mcp_http": http_endpoint,
        }  # fmt: skip

    @staticmethod
    def _connection_sync_status(sync: dict[str, Any], scopes: Iterable[str]) -> dict[str, Any]:
        return {**sync, **initial_sync_status(sync, build_initial_sync_plan(scopes))}

    def list_connections(self, p: Principal) -> list[dict[str, Any]]:
        """本人看到全部;Agent 只看到自己创建的。"""
        self._admin(p)
        devices = {d.name for d in self.store.list_devices()}
        sync_map = self.store.list_sync_configs()
        return [
            {"name": t.name, "display_name": t.display_name or t.name, "scopes": t.scopes,
             "client": t.client, "via": t.via, "created_by": t.created_by,
             "created_at": t.created_at, "revoked": bool(t.revoked_at), "device": t.name in devices,
             "sync_config": self._connection_sync_status(
                 sync_map.get(t.name, self.store._default_sync_config(t.name)), t.scopes,
             )}  # fmt: skip
            for t in self.store.list_tokens()
            if "owner" in p.scopes or t.created_by == p.name
        ]

    def connection_progress(self, p: Principal, name: str) -> dict[str, Any]:
        """Read evidence for this credential without network discovery or generating secrets."""
        from .agent_access import verification_with_principal

        self._admin(p)
        self._mine(p, name)
        evidence, principal = verification_with_principal(self.store, name)
        scopes = MemoryService.sync_principal(principal).scopes if principal else ()
        sync = self._connection_sync_status(self.store.get_sync_config(name), scopes)
        return {
            "active": evidence["active"],
            "connected": bool(evidence.get("first_success")),
            "policy_confirmed": bool(evidence.get("confirmed_policy")),
            "pending_read": sync["initial_sync_required"],
            "pending_write": sync["initial_history_backfill_required"],
            "history_days": sync["history_backfill_days"],
            "has_receipt": bool(sync.get("initial_sync_completed_at") or sync.get("initial_history_backfill_completed_at")),
        }

    def get_connection_detail(self, p: Principal, name: str) -> dict[str, Any]:
        """读取单个接入的权限、同步策略与提示词,无需旋转令牌。"""
        self._admin(p)
        from .agent_access import verification
        info = self._mine(p, name)
        sync = self._connection_sync_status(self.store.get_sync_config(info.name), info.scopes)
        url, stdio = self._resolve_mcp_target(p, info.client, info.via)
        generated, effective = self._build_prompts(info.scopes, sync, url=url, stdio=stdio, name=info.name, client=info.client)
        return {
            "name": info.name,
            "verification": verification(self.store, info.name),
            "client": info.client,
            "via": info.via,
            "url": url,
            "scopes": info.scopes,
            "created_at": info.created_at,
            "created_by": info.created_by,
            "sync_config": sync,
            "generated_prompt": generated,
            "prompt": effective,
            "llm_is_cloud": bool(self.rt.cfg.llm.enabled and not self.rt.cfg.llm.is_local),
        }

    def _manageable_grants(self, p: Principal):
        """Only ordinary MCP targets. Never expose tokens, prompts or private sync notes."""
        self._admin(p)
        if p.projects is not None:
            raise PermissionDenied("项目受限接入不能委派权限")
        devices = {d.name for d in self.store.list_devices()}
        ceiling = expand_scopes(p.scopes)
        for row in self.store._query(
            "SELECT id,name,client,created_by,created_at,scopes,coalesce(a.revision,0) AS revision,"
            " a.expires_at,a.paused_until,a.projects FROM tokens LEFT JOIN agent_access a ON a.token_id=tokens.id"
            " WHERE revoked_at IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM ctx_fact_grants g WHERE g.token_id=tokens.id"
            " AND NOT EXISTS (SELECT 1 FROM ctx_fact_grants mine WHERE mine.fact_id=g.fact_id AND mine.token_id=?))"
            " ORDER BY name", (p.token_id,)
        ):
            scopes = row["scopes"].split(",")
            if (row["name"] == p.name or row["name"] in devices or row["client"] not in CLIENTS
                    or set(scopes) & (DELEGATED | {"admin", "owner", "delete:any"})
                    or not expand_scopes(scopes) <= ceiling):
                continue
            sync = self.store.get_sync_config(row["name"])
            identity = (row["id"], row["created_at"], row["scopes"], row["revision"], sync.get("updated_at"))
            policy = {k: sync.get(k) for k in (
                "sync_on_turn", "sync_scheduled", "sync_profile_auto", "schedule_times", "history_backfill_days",
            )}
            version = hashlib.sha256(json.dumps([identity, policy]).encode()).hexdigest()[:24]
            yield {"name": row["name"], "client": row["client"], "scopes": scopes,
                   "created_by_me": row["created_by"] == p.name, "sync_policy": policy, "version": version,
                   "expires_at": row["expires_at"], "paused_until": row["paused_until"],
                   "project_restricted": row["projects"] is not None}, identity

    def list_agent_grants(self, p: Principal) -> dict[str, Any]:
        return {"items": [item for item, _ in self._manageable_grants(p)]}

    @_serialize_connection_changes
    def update_connection(
        self,
        p: Principal,
        name: str,
        scopes: list[str] | None = None,
        sync_policy: dict[str, Any] | None = None,
        custom_prompt: dict[str, Any] | None = None,
        new_name: str | None = None,
        *, grant_version: str | None = None, display_name: str | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        if display_name is not None:
            self._owner(p, "修改接入显示名称")
            display_name = display_name.strip()
            if not display_name or len(display_name) > 40 or not display_name.isprintable():
                raise InvalidInput("显示名称需为 1 到 40 个可打印字符")
        expected = None
        if grant_version is not None:
            found = next(((item, key) for item, key in self._manageable_grants(p) if item["name"] == name), None)
            if not found or found[0]["version"] != grant_version:
                raise PermissionDenied("目标不可管理或版本已变化，请重新调用 list_agent_grants")
            item, expected = found
            if new_name is not None or (custom_prompt is not None and not item["created_by_me"]):
                raise PermissionDenied("不能重命名或改写其他人创建的接入提示词")
            if not item["created_by_me"] and scopes and any(
                s.strip().startswith("sensitive:") and s.strip() not in item["scopes"] for s in scopes
            ):
                raise PermissionDenied("向其他人创建的接入增加敏感权限需本人操作")
            if not (scopes is not None or sync_policy or custom_prompt or display_name is not None):
                raise InvalidInput("请指定要调整的授权或同步策略")
            info = next((t for t in self.store.list_tokens() if t.name == name and not t.revoked_at), None)
            if not info:
                raise InvalidInput("接入已失效，请刷新")
        else:
            info = self._mine(p, name)
        if display_name is not None and info.client not in CLIENTS:
            raise InvalidInput("仅支持修改 Agent 接入显示名称")
        display_only = (display_name is not None and new_name is None and scopes is None
                        and sync_policy is None and custom_prompt is None)
        target_name = name if new_name is None else new_name.strip()
        if target_name != name and not TOKEN_NAME.fullmatch(target_name):
            raise InvalidInput("名称只能包含字母、数字、点、下划线和短横线,最多 40 个字符")
        if target_name != name and info.client in {"macos", "windows", "desktop-console"}:
            raise InvalidInput("桌面录音令牌不能在这里修改标志")
        scope_set = self._check_grant(p, scopes) if scopes is not None else None
        effective_scopes = info.scopes if scope_set is None else scope_set
        added = expand_scopes(effective_scopes) - expand_scopes(info.scopes)
        scopes_expanded = any(scope.endswith((":read", ":write")) for scope in added)
        plan = build_initial_sync_plan(effective_scopes)
        reset_initial_sync = plan["full_sync_enabled"] and bool(
            added.intersection(plan["baseline_read_scopes"])
        )
        if "sync:initial" in added:
            reset_initial_sync = True
        if plan["full_sync_enabled"] and "admin" in added:
            synced = self.store.get_sync_config(name)["initial_sync_scopes"]
            reset_initial_sync = reset_initial_sync or not set(plan["baseline_read_scopes"]).issubset(synced)
        policy_args = _parse_sync_policy(sync_policy)
        prompt_args = _parse_custom_prompt(custom_prompt)
        if grant_version is None and not display_only:
            url, stdio = self._resolve_mcp_target(p, info.client, info.via)
        try:
            sync = self.store.update_mcp_connection(
                name, target_name, scope_set, reset_initial_sync=reset_initial_sync,
                sync_changes={**policy_args, **prompt_args}, expected_grant=expected, display_name=display_name,
            )
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        if display_only:
            self.store.add_admin_log(p.name, "update_connection_display_name", f"name={name}")
            return {"ok": True, "name": name, "display_name": display_name}
        detail = f"name={name}"
        if target_name != name:
            detail += f" new_name={target_name}"
        self.store.add_admin_log(p.name, "update_connection", f"{detail} scopes={','.join(sorted(effective_scopes))}")
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed(name)
            if target_name != name:
                self.rt.mcp_notifier.notify_changed(target_name)
        if grant_version is not None:
            return {"ok": True, "name": target_name, "scopes": sorted(effective_scopes),
                    "sync_policy": {k: sync.get(k) for k in item["sync_policy"]}, "scopes_expanded": scopes_expanded}
        generated, effective = self._build_prompts(
            effective_scopes, sync, url=url, stdio=stdio, name=target_name, client=info.client,
        )
        return {
            "ok": True,
            "name": target_name,
            "scopes": sorted(effective_scopes),
            "sync_config": {**sync, **initial_sync_status(sync, plan)},
            "generated_prompt": generated,
            "prompt": effective,
            "scopes_expanded": scopes_expanded,
        }

    def preview_connection_prompt(
        self,
        p: Principal,
        scopes: list[str],
        sync_policy: dict[str, Any] | None = None,
        client: str | None = None,
        via: str | None = None,
        name: str | None = None,
    ) -> dict[str, str]:
        self._admin(p)
        if not isinstance(scopes, list):
            raise InvalidInput("scopes 应为字符串列表")
        if name and not TOKEN_NAME.fullmatch(name):
            raise InvalidInput("名称只能包含字母、数字、点、下划线和短横线,最多 40 个字符")
        if scopes:
            try:
                validate_scopes(scopes, allow_owner=False)
            except ValueError as err:
                raise InvalidInput(str(err)) from None
        policy_args = _parse_sync_policy(sync_policy)
        fake_sync = {**self.store._default_sync_config("preview"), **policy_args}
        url, stdio = self._resolve_mcp_target(p, client, via)
        generated, _ = self._build_prompts(scopes, fake_sync, url=url, stdio=stdio, name=name, client=client)
        return generated

    @_serialize_connection_changes
    def rotate_connection(
        self, p: Principal, name: str, via: str | None = None, *, replacement: str | None = None,
    ) -> dict[str, Any]:
        """重新获取接入信息:生成新令牌,旧令牌立即失效。可以顺便换接入方式。"""
        self._admin(p)
        info = self._mine(p, name)
        if name in {d.name for d in self.store.list_devices()}:
            raise InvalidInput("ESP32 设备的令牌不能在这里重新生成,请让设备重新配对")
        if info.client in {"macos", "windows"}:
            raise InvalidInput("桌面录音令牌不能在这里重新生成,请在桌面端重新配置录音接入")
        # WP6:非 owner 轮换不得越权——新令牌权限必须仍是调用者权限的子集。
        if "owner" not in p.scopes:
            self._check_grant(p, list(info.scopes))
        client = info.client if info.client in CLIENTS else "other"
        target = via or info.via or "local"
        opt = self._option(p, client, target)
        if "owner" in p.scopes and info.client in LOCAL_CLIENTS and not in_container():
            # Record legacy installations before the credential in their config stops matching.
            try:
                config_hashes = preflight_client_config(info.client).get("token_hashes", set())
            except InvalidInput:
                config_hashes = set()
            if config_hashes:
                self.store.remember_local_mcp_binding(name, matching_hashes=config_hashes)
        token = self.store.rotate_token(name, replacement=replacement)
        if target != info.via:
            self.store.set_token_via(name, target)
        self.store.add_admin_log(p.name, "rotate_connection", f"name={name} via={target}")
        return self._connection_info(name, token, client, target, info.scopes, opt)

    def get_connection_token(self, p: Principal, name: str) -> dict[str, Any]:
        """WP6:回环 owner 在小眼睛处查看令牌明文;旧版仅哈希的返回 no_secret 提示。

        访问控制(仅回环 + owner + X-Locket-Admin)由路由层保证;这里只做业务校验,不写任何日志。
        """
        self._admin(p)
        if "owner" not in p.scopes:
            raise OwnerOnly("只有用户本人可以查看令牌明文")
        found = [t for t in self.store.list_tokens() if t.name == name and not t.revoked_at]
        if not found:
            raise InvalidInput(f"没有找到有效的接入 {name}")
        secret = self.store.get_token_secret(name)
        if not secret:
            raise InvalidInput("该令牌是旧版仅哈希保存,无法查看,请重新生成")
        return {"ok": True, "name": name, "token": secret, "client": found[0].client, "via": found[0].via}

    @_serialize_connection_changes
    def cleanup_orphan_tokens(self, p: Principal) -> dict[str, Any]:
        """WP6:清理重复的本机接入令牌(同一 client+local 只保留最新一份)。"""
        self._owner(p, "清理孤儿令牌")
        revoked = self.store.cleanup_orphan_tokens()
        self.store.add_admin_log(p.name, "cleanup_orphan_tokens", f"revoked={len(revoked)}")
        return {"ok": True, "revoked": revoked}

    def verify_connection(self, p: Principal, token: str | None = None) -> dict[str, Any]:
        """WP7:回显真实 principal / scopes / allowed_tools,供控制台「测试连接」。

        token 为空时验证当前调用者;否则验证传入的令牌(用于检查某个接入的实际权限)。
        """
        self._admin(p)
        if token:
            found = self.store.verify_token(token)
            if found is None:
                raise InvalidInput("令牌无效或已吊销")
            principal = found
        else:
            principal = p
        perms = self.rt.service.mcp_permissions(principal)
        return {
            "ok": True,
            "principal": principal.name,
            "scopes": sorted(principal.scopes),
            "access": perms["access"],
            "effective_scopes": perms["effective_scopes"],
            "allowed_tools": perms["allowed_tools"],
            "categories": perms["categories"],
            "delete": perms["delete"],
            "admin": perms["admin"],
        }

    @_serialize_connection_changes
    def revoke_connection(self, p: Principal, name: str, *, purge_unused: bool = True) -> dict[str, Any]:
        self._admin(p)
        info = self._mine(p, name)
        was_desktop = info.client in {"macos", "windows"}
        was_device = any(d.name == name for d in self.store.list_devices())
        removed: dict[str, Any] | None = None
        if purge_unused and "owner" in p.scopes and info.client in LOCAL_CLIENTS and not in_container():
            removed = remove_mcp_config(info.client, token_hashes=self.store.local_mcp_binding_hashes(name))

        try:
            if was_desktop or was_device or not purge_unused:
                self.store.revoke_token(name)
            else:
                self.store.delete_mcp_connection(name)
        except Exception:
            if removed and removed["removed"]:
                self._rollback_applied_config({**removed, "auto_written": True})
            raise
        if was_desktop:
            if self.store.token_client_type(f"{name}-ui") == "desktop-console":
                self.store.revoke_token(f"{name}-ui")
            self.store.clear_recorder_verified(name)
            if getattr(self.rt, "ingest", None) is not None:
                self.rt.ingest.clear_source_state(name)
            if self.rt.sources is not None:
                self.rt.sources.set_local_client(self.store.active_local_desktop_recorder())
        self.store.add_admin_log(p.name, "revoke_connection", f"name={name}")
        return {"ok": True, "config_removed": bool(removed and removed["removed"])}

    def detect_local_clients(self, p: Principal) -> dict[str, Any]:
        """探测本机已安装的 AI 客户端与 IDE 及其配置/Skill 状态。"""
        self._admin(p)
        supported = not in_container()
        local_clients = scan_local_clients() if supported else []
        online_clients = [dict(ONLINE_CLIENT_META[cid]) for cid in ONLINE_CLIENTS]
        return {
            "supported": supported,
            "local_clients": local_clients,
            "online_clients": online_clients,
        }

    def _rollback_applied_config(self, written: dict[str, Any] | None) -> None:
        """把 apply_mcp_config 写入的配置文件还原到备份;原本不存在则删除新文件。"""
        if not written or not written.get("auto_written"):
            return
        config_path = written.get("config_path")
        if not config_path:
            return
        path = Path(config_path)
        backup = written.get("backup_path")
        try:
            if backup and Path(backup).is_file():
                shutil.copy2(backup, path)
            elif not backup and path.exists():
                path.unlink()
        except OSError:
            pass

    @_serialize_connection_changes
    def apply_local_connection(
        self,
        p: Principal,
        client: str,
        name: str = "",
        scopes: list[str] | None = None,
        sync_policy: dict[str, Any] | None = None,
        install_skill: bool = True,
        via: str = "local",
        confirm: bool = False,
        projects: dict | None = None, new_project: str = "",
        display_name: str | None = None,
    ) -> dict[str, Any]:
        """为本机 AI 客户端创建接入、安全合并 MCP 配置并可选安装 Skill。"""
        self._owner(p, "本机一键配置 AI 客户端")
        if in_container():
            raise InvalidInput("容器中无法直接写入本机客户端配置文件，请使用手动接入配置")
        if client not in CLIENTS:
            raise InvalidInput(f"客户端只能是 {'、'.join(CLIENTS)}")
        if client not in LOCAL_CLIENTS:
            raise InvalidInput(f"{client} 为线上客户端，请使用常规创建接入流程")
        target_scopes = scopes if scopes is not None else ["read", "write"]
        opt = self._option(p, client, via)
        preflight = preflight_client_config(client)
        if not preflight["can_auto_write"]:
            raise InvalidInput(preflight.get("reason") or "无法自动写入该客户端，请手动导入配置")
        disk_hashes = preflight.get("token_hashes", set())
        tokens = self.store.list_tokens()
        # 只复用配置文件实际引用的接入，避免轮换同客户端的其他令牌。
        reused = next(
            (
                t for t in tokens
                if disk_hashes and not t.revoked_at and "owner" not in t.scopes and t.client == client
                and self.store.local_mcp_binding_hashes(t.name).intersection(disk_hashes)
            ),
            None,
        )
        # An explicitly named connection can already exist after a config path change.
        existing = next((
            t for t in tokens
            if t.name == name.strip() and t.client == client
            and t.via == via and not t.revoked_at and "owner" not in t.scopes
        ), None)
        existing_secret = (
            self.store.get_token_secret(existing.name)
            if existing is not None and (reused is None or reused.name != existing.name)
            else None
        )
        target = existing if existing_secret else reused
        replacement = None
        if target is not None and (projects is not None or new_project):
            raise InvalidInput("已有接入，请在授权管理中修改项目范围后再重新配置")
        if target is not None:
            token = existing_secret or new_access_token()
            if not existing_secret:
                replacement = token
            conn = self._connection_info(target.name, token, client, via, target.scopes, opt)
        else:
            conn = self.create_connection(
                p, client, target_scopes, via=via, name=name, confirm=confirm, sync_policy=sync_policy,
                projects=projects, new_project=new_project, display_name=display_name,
            )
        written: dict[str, Any] | None = None
        try:
            # GUI launches may have no uv on PATH. Use native HTTP for Codex and
            # the installed interpreter (with working stdio) for Claude Desktop.
            desktop_entry = None
            if client == "claude-desktop" and opt.get("stdio"):
                interpreter = Path(sys.executable).absolute()
                if interpreter.name.lower() == "pythonw.exe":
                    interpreter = interpreter.with_name("python.exe")
                if not interpreter.is_file():
                    raise InvalidInput("找不到 Locket 的 Python 解释器，请检查服务端安装")
                env = {"LOCKET_TOKEN": conn["token"], "LOCKET_DATA_DIR": str(self.rt.cfg.data_dir.resolve())}
                if self.rt.cfg.config_path:
                    env["LOCKET_CONFIG"] = str(self.rt.cfg.config_path.resolve())
                desktop_entry = {"command": str(interpreter), "args": ["-m", "locket_server", "mcp"], "env": env}
            written = apply_mcp_config(
                client, conn["token"], conn["url"], server_dir=SERVER_DIR,
                stdio=client != "codex" and bool(opt.get("stdio")), desktop_entry=desktop_entry,
            )
            if not written["auto_written"]:
                raise InvalidInput(written.get("note") or "无法自动写入该客户端，请手动导入配置")
            skill_path = install_skill_for_client(client) if install_skill else None
            target_name = conn["name"] if display_name is not None else (name.strip() or conn["name"])
            if target is not None and (scopes is not None or sync_policy is not None
                                       or target_name != target.name or display_name is not None):
                self.update_connection(p, target.name, scopes, sync_policy=sync_policy, new_name=target_name,
                                       display_name=display_name)
                info = self._mine(p, target_name)
                conn = self._connection_info(info.name, conn["token"], client, via, info.scopes, opt)
            self.store.remember_local_mcp_binding(conn["name"])
            if replacement:
                # Keep the old credential valid until the new config and Skill have been written.
                conn = self.rotate_connection(p, conn["name"], via, replacement=replacement)
        except Exception:
            # Restore the config and clean up a newly created connection.
            self._rollback_applied_config(written)
            if target is None:
                self.store.delete_mcp_connection(conn["name"])
            raise
        if client == "codex":
            conn["setup"] = client_setups(conn["token"], conn["url"], SERVER_DIR, False, name=conn["name"])[client]
            conn["clients"][client] = conn["setup"]
        elif desktop_entry:
            block = json.dumps({"mcpServers": {"locket": desktop_entry}}, ensure_ascii=False, indent=2)
            conn["setup"]["json"] = conn["setup"]["stdio"] = block
        self.store.add_admin_log(
            p.name,
            "apply_local_connection",
            f"name={conn['name']} client={client} config={written.get('config_path') or 'manual'} skill={bool(skill_path)}",
        )
        return {
            "ok": True,
            "connection": conn,
            "applied": {
                "config_path": written["config_path"],
                "backup_path": written["backup_path"],
                "auto_written": written["auto_written"],
                "skill_installed": skill_path is not None,
                "skill_path": str(skill_path) if skill_path is not None else None,
                "note": written.get("note"),
            },
        }

    @_serialize_connection_changes
    def remove_local_connection(
        self,
        p: Principal,
        client: str,
        *,
        revoke_tokens: bool = True,
        remove_skill: bool = False,
    ) -> dict[str, Any]:
        """撤销本机 AI 客户端接入：从配置文件安全移除 Locket MCP 条目，并可选吊销令牌及清理 Skill。"""
        self._owner(p, "撤销本机 AI 客户端接入")
        if in_container():
            raise InvalidInput("容器中无法直接修改本机客户端配置文件，请在对应平台手动移除")
        if client not in CLIENTS:
            raise InvalidInput(f"客户端只能是 {'、'.join(CLIENTS)}")
        if client not in LOCAL_CLIENTS:
            raise InvalidInput(f"{client} 为线上客户端，请在下方接入列表中直接吊销令牌")

        removed = remove_mcp_config(client)
        revoked_tokens: list[str] = []
        removed_hashes = removed.get("token_hashes", set())
        if revoke_tokens and removed_hashes:
            for tok in self.store.list_tokens():
                if (
                    not tok.revoked_at and "owner" not in tok.scopes and tok.client == client
                    and self.store.local_mcp_binding_hashes(tok.name).intersection(removed_hashes)
                ):
                    self.store.delete_mcp_connection(tok.name)
                    revoked_tokens.append(tok.name)

        skill_res: dict[str, Any] = {
            "skill_removed": False,
            "skill_path": None,
            "skill_kept_reason": None,
        }
        if remove_skill:
            skill_res = remove_skill_for_client(client)

        self.store.add_admin_log(
            p.name,
            "remove_local_connection",
            f"client={client} removed={removed.get('removed')} revoked={len(revoked_tokens)} skill_removed={skill_res.get('skill_removed')}",
        )
        return {
            "ok": True,
            "client": client,
            "removed": {
                "config_path": removed.get("config_path"),
                "backup_path": removed.get("backup_path"),
                "config_removed": bool(removed.get("removed")),
                "revoked_tokens": revoked_tokens,
                "skill_removed": bool(skill_res.get("skill_removed")),
                "skill_path": skill_res.get("skill_path"),
                "skill_kept_reason": skill_res.get("skill_kept_reason"),
                "note": removed.get("note"),
            },
        }

    # ---- 设备 ----

    def list_devices(self, p: Principal) -> list[dict[str, Any]]:
        if "device:manage" not in p.scopes:
            self._admin(p)
        recording_uploads = self.store.recording_upload_sources()
        return [asdict(d) | {"recording_http": d.name in recording_uploads} for d in self.store.list_devices()]

    def set_esp32_cache_minutes(self, p: Principal, minutes: int) -> dict[str, Any]:
        self._owner(p, "设置 ESP32 离线缓存")
        if "xiaozhi.cache_minutes" in env_overrides():
            raise InvalidInput("ESP32 离线缓存由 LOCKET_XIAOZHI_CACHE_MINUTES 固定")
        return self._patch(p, "set_esp32_cache_minutes", {"xiaozhi.cache_minutes": minutes}, f"minutes={minutes}")

    def create_device_setup(self, p: Principal, base: str) -> dict[str, Any]:
        self._owner(p, "生成 ESP32 配网地址")
        if not self.rt.cfg.xiaozhi.enabled:
            raise InvalidInput("请先启用 ESP32 设备接入")
        if base not in self.access_status(p)["xiaozhi_setup_bases"]:
            raise InvalidInput("请从已启用的局域网或公网接入地址中选择")
        secret = self.store.create_device_setup_link()
        self.store.add_admin_log(p.name, "create_device_setup")
        return {"url": f"{base}/xiaozhi/setup/{secret}/ota/", "setup_id": hashlib.sha256(secret.encode()).hexdigest()}

    def device_setup_status(self, p: Principal, setup_id: str) -> dict[str, Any]:
        self._owner(p, "查看配网进度")
        if not re.fullmatch(r"[0-9a-f]{64}", setup_id):
            raise InvalidInput("配网编号无效")
        result = self.store.device_setup_status(setup_id)
        if result["state"] != "paired":
            return result
        ingest = getattr(self.rt, "ingest", None)
        sources = ingest.sources_status() if ingest else []
        current = next((s for s in sources if s["name"] == result["name"]), {})
        audio = current.get("last_audio_at")
        return {**result, "online": bool(current.get("online")),
                "audio_received": bool(audio and audio >= result["approved_at"])}

    def remove_device(self, p: Principal, name: str) -> dict[str, Any]:
        if "device:manage" not in p.scopes:
            self._admin(p)
        if not self.store.remove_device(name):
            raise InvalidInput(f"没有找到设备 {name}")
        self.store.add_admin_log(p.name, "remove_device", f"name={name}")
        return {"ok": True}

    # ---- 声纹 ----

    def _enrollable_desktop_tokens(self) -> list[TokenInfo]:
        return [
            t for t in self.store.list_tokens()
            if not t.revoked_at and t.client in {"macos", "windows"}
        ]

    def _speaker_model_meta(self, cfg: Config) -> dict[str, Any]:
        from .speaker import (
            SPEAKER_MODELS,
            model_path,
            segmentation_model_path,
            speaker_model_id_for_url,
            speaker_model_name_for_url,
        )

        active_id = speaker_model_id_for_url(cfg.speaker.model_url)
        active_name = speaker_model_name_for_url(cfg.models_dir, cfg.speaker.model_url)
        seg_url = getattr(cfg.speaker, "segmentation_model_url", "")
        seg_path = segmentation_model_path(cfg.models_dir, seg_url) if seg_url else None
        seg_ready = bool(seg_path and str(seg_path) and seg_path.is_file() and seg_path.stat().st_size > 0)
        models = []
        for m in SPEAKER_MODELS:
            p = model_path(cfg.models_dir, m.url)
            downloaded = p.is_file() and p.stat().st_size > 0
            models.append({
                "id": m.id,
                "label": m.label,
                "size_mb": m.size_mb,
                "dim": m.dim,
                "recommended": m.recommended,
                "summary": m.summary,
                "languages": m.languages,
                "downloaded": downloaded,
                "active": m.id == active_id,
            })
        return {
            "active_model_id": active_id,
            "active_model_name": active_name,
            "models": models,
            "segmentation_enabled": bool(seg_url),
            "segmentation_ready": seg_ready,
            "model_state": self._speaker_state(),
        }

    def voice_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        vp = self.store.get_voiceprint("me")
        samples = self.store.voice_samples()
        meta = self._speaker_model_meta(self.rt.cfg)
        active_name = meta["active_model_name"]
        approved_devices = self.store.list_devices(approved_only=True)
        desktop_tokens = self._enrollable_desktop_tokens()
        ingest = getattr(self.rt, "ingest", None)
        live = {s["name"]: s for s in ingest.sources_status()} if ingest is not None else {}
        device_items_by_name: dict[str, dict[str, Any]] = {}
        for d in approved_devices:
            device_items_by_name.setdefault(
                d.name,
                {"name": d.name, "kind": "xiaozhi", "online": bool(live.get(d.name, {}).get("online")), "via": ""},
            )
        for t in desktop_tokens:
            device_items_by_name.setdefault(
                t.name,
                {"name": t.name, "kind": t.client, "online": bool(live.get(t.name, {}).get("online")), "via": t.via},
            )
        recordings = [
            {key: row[key] for key in ("id", "source", "started_at", "duration_s")}
            | {"voice_only": bool(row["voice_only"])}
            for row in self.store.voice_recordings(MAX_PCM_BYTES / 32000)
            if (self.store.audio_dir / row["path"]).is_file()
        ] if "owner" in p.scopes else []
        if "owner" in p.scopes:
            from .context.propagation import get_pending_voiceprint_meta

            vp_meta = get_pending_voiceprint_meta(self.store)
            pending_voiceprints = [
                {
                    **{k: v for k, v in row.items() if k != "path"},
                    "audio_available": (self.store.audio_dir / row["path"]).is_file(),
                    **{
                        mk: vp_meta[str(row["id"])][mk]
                        for mk in ("origin", "suggested_person", "evidence", "confidence", "anonymous", "memory_id", "confirmed_person")
                        if str(row["id"]) in vp_meta and vp_meta[str(row["id"])].get(mk) not in (None, "")
                    },
                }
                for row in self.store.list_pending_voiceprints()
            ]
        else:
            pending_voiceprints = []
        sample_rows = [
            {
                "id": x.id,
                "label": x.label,
                "created_at": x.created_at,
                "person": x.person,
                "source": x.source,
                "model": x.model,
                "compatible": x.model == active_name,
            }
            for x in samples
        ]
        return {
            "enrolled": vp is not None,
            "created_at": vp[3] if vp else None,
            "samples": sample_rows,
            "compatible_samples": sum(1 for s in sample_rows if s["compatible"]),
            "total_samples": len(sample_rows),
            "devices": list(device_items_by_name.keys()),
            "device_items": list(device_items_by_name.values()),
            "active_captures": self.store.active_voice_captures(utcnow()) if "owner" in p.scopes else {},
            "pending_voiceprints": pending_voiceprints,
            "sample_text": VOICE_SAMPLE_TEXT,
            "recordings": recordings,
            "max_samples": MAX_VOICE_SAMPLES,
            "threshold": self.rt.cfg.speaker.threshold,
            "enabled": self.rt.cfg.speaker.enabled,
            "enroll_command": "locket voice enroll",
            "min_seconds": 8,
            **meta,
        }

    def start_voice_capture(self, p: Principal, device: str) -> dict[str, Any]:
        self._owner(p, "开始设备声纹录音")
        allowed = {d.name for d in self.store.list_devices(approved_only=True)} | {
            t.name for t in self._enrollable_desktop_tokens()
        }
        if device not in allowed:
            raise InvalidInput("请选择已配对的录音设备")
        now = utcnow()
        self.store.start_voice_capture(device, now, now + timedelta(seconds=45))
        return self.voice_status(p)

    def confirm_pending_voiceprint(
        self, p: Principal, pending_id: Any, owner_type: str, person: str = "", label: str = "",
    ) -> dict[str, Any]:
        import numpy as np

        from .speaker import EnrollError, add_voice_sample, enroll

        self._owner(p, "确认待登记声纹")
        if isinstance(pending_id, bool):
            raise InvalidInput("pending_id 应为整数")
        try:
            pid = int(pending_id)
        except (TypeError, ValueError):
            raise InvalidInput("pending_id 应为整数") from None
        if not 0 < pid < 2**63:
            raise InvalidInput("pending_id 无效")
        row = self.store.get_pending_voiceprint(pid)
        if row is None:
            raise InvalidInput("找不到待确认的声纹记录，可能已处理或已过期")
        if owner_type not in {"me", "other"}:
            raise InvalidInput("owner_type 只能是 me 或 other")
        if owner_type == "me":
            target_person = "me"
        else:
            if not (person or "").strip():
                raise InvalidInput("选择「其他人」时请填写姓名或备注")
            target_person = self._voice_person(person)
        clean_label = (label or "").strip()[:40]
        if row["vector"] and int(row["dim"]) > 0:
            vector = np.frombuffer(row["vector"], dtype="<f4").copy()
            model_name = str(row["model"] or self.embedder.model_name)
        else:
            base = self.store.audio_dir.resolve()
            resolved = (self.store.audio_dir / row["path"]).resolve()
            if not resolved.is_relative_to(base) or not resolved.is_file():
                raise InvalidInput("录音原件不存在或已过期")
            try:
                with wave.open(str(resolved), "rb") as audio:
                    if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
                        raise InvalidInput("录音应为 16kHz、16bit 单声道 PCM")
                    pcm = audio.readframes(MAX_PCM_BYTES // 2 + 1)
                    if len(pcm) > MAX_PCM_BYTES:
                        raise InvalidInput("录音太长,请控制在 2 分钟以内")
            except (OSError, EOFError, wave.Error):
                raise InvalidInput("设备录音已过期或无法读取") from None
            try:
                vector = enroll(pcm, self.embedder, min_seconds=3.0)
            except EnrollError as err:
                raise InvalidInput(str(err)) from None
            model_name = str(self.embedder.model_name)
        sample_id = add_voice_sample(
            self.store,
            vector,
            model_name,
            clean_label,
            person=target_person,
            source=str(row["source"]),
            limit=MAX_VOICE_SAMPLES,
        )
        if sample_id is None:
            raise InvalidInput(f"同一人每个来源最多保存 {MAX_VOICE_SAMPLES} 份声音样本")
        self.store.set_pending_voiceprint_status(pid, "confirmed")
        from .context.propagation import update_pending_voiceprint_meta_tx
        from .timeutil import to_iso

        with self.store._tx() as c:
            update_pending_voiceprint_meta_tx(c, pid, {"confirmed_person": target_person}, to_iso(utcnow()))
        self.store.add_admin_log(
            p.name, "confirm_pending_voiceprint", f"id={pid} person={target_person} source={row['source']}",
        )
        return {"ok": True, **self.voice_status(p)}

    def dismiss_pending_voiceprint(self, p: Principal, pending_id: Any) -> dict[str, Any]:
        self._owner(p, "忽略待确认声纹")
        if isinstance(pending_id, bool):
            raise InvalidInput("pending_id 应为整数")
        try:
            pid = int(pending_id)
        except (TypeError, ValueError):
            raise InvalidInput("pending_id 应为整数") from None
        if not 0 < pid < 2**63:
            raise InvalidInput("pending_id 无效")
        if not self.store.set_pending_voiceprint_status(pid, "dismissed"):
            raise InvalidInput("找不到待确认的声纹记录，可能已处理或已过期")
        self.store.add_admin_log(p.name, "dismiss_pending_voiceprint", f"id={pid}")
        return {"ok": True, **self.voice_status(p)}

    def voice_recording_audio(self, p: Principal, audio_id: Any) -> Path:
        self._owner(p, "试听声纹录音")
        if isinstance(audio_id, bool):
            raise InvalidInput("录音编号应为整数")
        try:
            int_id = int(audio_id)
        except (TypeError, ValueError):
            raise InvalidInput("录音编号应为整数") from None
        if not 0 < int_id < 2**63:
            raise InvalidInput("录音编号无效")
        rows = self.store.voice_recordings(MAX_PCM_BYTES / 32000, (int_id,))
        if rows:
            rel_path = rows[0]["path"]
        else:
            vp_rows = self.store._query(
                "SELECT a.path FROM pending_voiceprints p JOIN audio a ON a.id = p.audio_id"
                " WHERE p.audio_id = ? LIMIT 1",
                (int_id,),
            )
            if not vp_rows:
                raise InvalidInput("找不到所选设备录音，可能已过期")
            rel_path = str(vp_rows[0][0])
        base = self.store.audio_dir.resolve()
        resolved = (self.store.audio_dir / rel_path).resolve()
        if not resolved.is_relative_to(base) or not resolved.is_file():
            raise InvalidInput("录音原件不存在或已过期")
        return resolved

    @property
    def embedder(self) -> Any:
        if hasattr(self.rt, "enabled") and not self.rt.enabled("voiceprint"):
            raise InvalidInput("请先启用声纹组件")
        if self._embedder is None:
            from .speaker import SherpaEmbedder

            cfg = self.rt.cfg
            self._embedder = SherpaEmbedder(cfg.models_dir, cfg.speaker.model_url)
        return self._embedder

    def enroll_voice(self, p: Principal, pcm: bytes, label: str = "", person: str = "") -> dict[str, Any]:
        self._owner(p, "录入声纹")
        return self._enroll_voice(p, pcm, label, person)

    def enroll_voice_recording(
        self, p: Principal, audio_id: Any, label: str = "", person: str = "", *, audio_ids: Any = None,
    ) -> dict[str, Any]:
        """设备专用声纹继承服务器保存的录音来源。"""
        self._owner(p, "录入设备声纹")
        if audio_ids is None:
            try:
                audio_ids = [int(audio_id)]
            except (TypeError, ValueError, OverflowError):
                raise InvalidInput("请选择设备录音") from None
        if not isinstance(audio_ids, list) or not 1 <= len(audio_ids) <= 50 or any(
            type(item) is not int or not 0 < item < 2**63 for item in audio_ids
        ):
            raise InvalidInput("请选择 1 至 50 条设备录音")
        ids = tuple(dict.fromkeys(audio_ids))
        rows = self.store.voice_recordings(MAX_PCM_BYTES / 32000, ids)
        if len(rows) != len(ids):
            raise InvalidInput("找不到所选设备录音，可能已过期")
        sources = {row["source"] for row in rows}
        if len(sources) != 1:
            raise InvalidInput("每次录入声纹请选择同一设备的录音")
        pcm = bytearray()
        try:
            for row in rows:
                with wave.open(str(self.store.audio_dir / row["path"]), "rb") as audio:
                    if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
                        raise InvalidInput("录音应为 16kHz、16bit 单声道 PCM")
                    pcm.extend(audio.readframes((MAX_PCM_BYTES - len(pcm)) // 2 + 1))
                    if len(pcm) > MAX_PCM_BYTES:
                        raise InvalidInput("所选录音过长，请减少片段数量")
        except (OSError, EOFError, wave.Error):
            raise InvalidInput("设备录音已过期或无法读取") from None
        return self._enroll_voice(p, bytes(pcm), label, person, rows[0]["source"])

    def _voice_person(self, person: str) -> str:
        person = (person or "").strip()
        if len(person) > 40 or any(ord(char) < 32 for char in person):
            raise InvalidInput("姓名最多 40 个字符，请使用单行文字")
        if person.casefold() in {"", "me", "我"}:
            return "me"
        return next((s.person for s in self.store.voice_samples() if s.person.casefold() == person.casefold()), person)

    def label_segments(self, p: Principal, ids: list[str], person: str) -> dict[str, Any]:
        self._owner(p, "标记说话人")
        self._validate_speaker_selection(ids, person)
        person = self._voice_person(person)
        count = self.store.set_segment_speaker(ids, person)
        self.store.add_admin_log(p.name, "label_segments", f"segments={count}")
        return {"updated": count, "person": person, "pending": self.store.summary_refresh_count()}

    @staticmethod
    def _validate_speaker_selection(ids: list[str], person: str) -> None:
        if not person.strip() or not 1 <= len(ids) <= 500:
            raise InvalidInput("请输入说话人姓名并选择 1 至 500 条转写")

    def enroll_voice_segments(
        self, p: Principal, ids: list[str], person: str, consent: bool,
    ) -> dict[str, Any]:
        from collections import defaultdict

        from .timeutil import from_iso

        self._owner(p, "从转写录入设备声纹")
        self._validate_speaker_selection(ids, person)
        person = self._voice_person(person)
        if not consent:
            raise ConsentRequired("请确认已取得说话人同意，并且选中的录音只有该人发言")
        rows = self.store.voice_segments(ids, person)
        total_chars = sum(len("".join(str(row["text"]).split())) for row in rows)
        if total_chars <= 15:
            raise InvalidInput("请至少选择超过 15 个字的单人清晰长句片段")
        sources = {row["voice_source"] or row["source_id"] for row in rows}
        if len(sources) != 1:
            raise InvalidInput("每次录入声纹请选择同一设备的转写")
        intervals: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for row in rows:
            audio_at = from_iso(row["audio_at"])
            start, end = ((from_iso(row[key]) - audio_at).total_seconds() for key in ("started_at", "ended_at"))
            start_frame, end_frame = max(0, round(start * 16000)), max(0, round(end * 16000))
            if end_frame <= start_frame:
                continue
            spans = intervals[row["path"]]
            if spans and start_frame <= spans[-1][1]:
                spans[-1] = (spans[-1][0], max(spans[-1][1], end_frame))
            else:
                spans.append((start_frame, end_frame))
        pcm = bytearray()
        try:
            for path, spans in intervals.items():
                with wave.open(str(self.store.audio_dir / path), "rb") as audio:
                    if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (16000, 1, 2):
                        raise InvalidInput("录音应为 16kHz、16bit 单声道 PCM")
                    for start, end in spans:
                        end = min(end, audio.getnframes())
                        if end <= start:
                            continue
                        if len(pcm) + (end - start) * 2 > MAX_PCM_BYTES:
                            raise InvalidInput("所选片段太长，请减少选中的转写")
                        audio.setpos(start)
                        pcm.extend(audio.readframes(end - start))
        except (OSError, EOFError, wave.Error):
            raise InvalidInput("设备录音已过期或无法读取") from None
        return self._enroll_voice(p, bytes(pcm), "转写确认", person, rows[0]["voice_source"], min_seconds=2.5)

    def _enroll_voice(
        self, p: Principal, pcm: bytes, label: str, person: str, source: str = "", *, min_seconds: float | None = None,
    ) -> dict[str, Any]:
        from .speaker import EnrollError, add_voice_sample, enroll

        _check_pcm(pcm)
        person = self._voice_person(person)
        label = (label or "").strip()[:40]
        try:
            vector = enroll(pcm, self.embedder) if min_seconds is None else enroll(pcm, self.embedder, min_seconds=min_seconds)
        except EnrollError as err:
            raise InvalidInput(str(err)) from None
        sample_id = add_voice_sample(
            self.store, vector, self.embedder.model_name, label, person=person, source=source, limit=MAX_VOICE_SAMPLES,
        )
        if sample_id is None:
            raise InvalidInput(f"同一人每个来源最多保存 {MAX_VOICE_SAMPLES} 份声音样本")
        self.store.add_admin_log(p.name, "enroll_voice", f"seconds={len(pcm) // 32000}")
        return {"ok": True, **self.voice_status(p)}

    def delete_voice_sample(self, p: Principal, sample_id: Any) -> dict[str, Any]:
        self._admin(p)
        try:
            sid = int(sample_id)
        except (TypeError, ValueError):
            raise InvalidInput("id 应为整数") from None
        if not self.store.delete_voice_sample(sid):
            raise InvalidInput("没有找到这份样本")
        self.store.add_admin_log(p.name, "delete_voice_sample", f"id={sid}")
        return {"ok": True, **self.voice_status(p)}

    def test_voice(self, p: Principal, pcm: bytes, source: str = "") -> dict[str, Any]:
        """一段声音与声纹的相似度,用于校准阈值。不保存这段声音。"""
        from .speaker import ME, samples_for_source, voiced_windows

        self._admin(p)
        _check_pcm(pcm)
        row = self.store.get_voiceprint(ME)
        if row is None:
            raise InvalidInput("还没有录入声纹")
        import numpy as np

        available = [x for x in self.store.voice_samples(ME) if x.model == self.embedder.model_name]
        if not available:
            raise InvalidInput("声纹由另一个模型生成,请重新录入")
        windows = voiced_windows(pcm)
        if not windows:
            raise InvalidInput("没有检测到语音")
        vectors = np.vstack([self.embedder.embed(w) for _, _, w in windows])
        samples = samples_for_source([x for x in available if x.dim == vectors.shape[1]], source)
        if not samples:
            raise InvalidInput("声纹维度与当前模型不兼容，请重新录入")
        prints = np.vstack([np.frombuffer(x.vector, dtype=np.float32, count=x.dim) for x in samples])
        similarities = prints @ vectors.T
        scores = similarities.max(axis=0).tolist()
        per_sample = similarities.mean(axis=1)
        best = samples[int(np.argmax(per_sample))]
        threshold = self.rt.cfg.speaker.threshold
        mean = float(np.mean(scores))
        return {"mean": round(mean, 3), "min": round(min(scores), 3), "max": round(max(scores), 3),
                "windows": len(scores), "threshold": threshold, "verdict": "me" if mean >= threshold else "other",
                "best_label": best.label, "best_id": best.id}  # fmt: skip

    def set_speaker(
        self, p: Principal, threshold: float | None = None, enabled: bool | None = None, model: str | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        changes: dict[str, Any] = {}
        if threshold is not None:
            try:
                value = round(float(threshold), 3)
            except (TypeError, ValueError):
                raise InvalidInput("阈值应为数字") from None
            if not 0.3 <= value <= 0.95:
                raise InvalidInput("阈值应在 0.3 到 0.95 之间")
            changes["speaker.threshold"] = value
        if enabled is not None:
            changes["speaker.enabled"] = bool(enabled)
        if model is not None:
            self._owner(p, "切换声纹模型")
            from .speaker import speaker_model_preset

            preset = speaker_model_preset(str(model).strip())
            if preset is None:
                raise InvalidInput("不支持的声纹模型预设")
            changes["speaker.model_url"] = preset.url
            self._speaker_failed = False
        if not changes:
            raise InvalidInput("没有要修改的项")
        with self._feature_lock:
            if enabled is not None and not enabled and self.rt.enabled("transcription"):
                raise InvalidInput("语音转写需要自动区分说话人，无法单独关闭声纹处理")
            if enabled and "owner" in p.scopes and not self.rt.enabled("voiceprint"):
                changes["features.enabled"] = [*self.rt.cfg.features.enabled, "voiceprint"]
            return self._patch(p, "set_speaker", changes, _detail(changes))

    # ---- 语义检索(需求 23) ----

    def _semantic(self) -> Any:
        return getattr(self.rt, "semantic", None)

    def search_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        sem = self._semantic()
        return sem.status() if sem is not None else {"state": "unavailable", "enabled": self.rt.cfg.search.semantic}

    def switch_search_model(self, p, directory, version):
        self._owner(p, "切换本地向量模型")
        with self._model_lock:
            if version != self.settings_version():
                raise InvalidInput("请重新读取配置版本")
            if not directory or not Path(directory).is_absolute() or not self.rt.cfg.search.semantic:
                raise InvalidInput("请先启用语义检索并指定本地模型绝对路径")
            result = self._patch(p, "switch_search_model", {"search.model_dir": directory})
            return {**result, "settings_version": self.settings_version(), "effective": self.rt.semantic.status()}

    def set_search(self, p: Principal, enabled: bool) -> dict[str, Any]:
        self._admin(p)
        result = self._patch(p, "set_search", {"search.semantic": bool(enabled)}, f"semantic={bool(enabled)}")
        return result

    def failed_materials(self, service, p, ignored=False, offset=0):
        self._admin(p)
        result = service.context.material_stats(p, ignored=ignored, offset=offset)
        result.pop("last_failed_error", None)
        result["failed_samples"] = [
            {k: row[k] for k in ("id", "source_type", "occurred_at", "retry_at", "version")}
            for row in result["failed_samples"]
        ]
        return result

    def feature_status(self, p):
        self._owner(p)
        from .features import runtime_report
        report = runtime_report(self.rt, self._embedder)
        report["preparation"] = dict(self.preparation.job)
        voice = report["components"].get("voiceprint")
        if voice and voice["selected"]:
            voice["model_state"] = self._speaker_state()
            voice["configured"] = voice["model_state"] == "ready"
            if voice["state"] in ("unconfigured", "standby"):
                voice["state"] = "standby" if voice["configured"] else "unconfigured"
        return report

    def set_features(self, p, scenes, enabled, narrators, insights=None, disabled=None):
        self._owner(p)
        changes = {"features." + k: v for k, v in (
            ("scenes", scenes), ("enabled", enabled), ("disabled", disabled), ("narrators", narrators), ("insights", insights)) if v is not None}
        if not changes:
            raise InvalidInput("请选择场景、功能或播报终端")
        if narrators is not None:
            known = {"desktop", *self.rt.cfg.features.narrators}
            if set(narrators) - known:
                raise InvalidInput("请选择已配对的终端")
        with self._feature_lock:
            self._patch(p, "set_features", changes)
            return self.feature_status(p)

    def narrate(self, p, text):
        self._owner(p)
        try:
            return self.rt.narration.desktop(text)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        except Exception as err:
            raise InvalidInput(f"播报不可用，请检查语音组件和模型（{type(err).__name__}）") from None

    def _speaker_state(self) -> str:
        from .speaker import model_path
        cfg = self.rt.cfg
        path = model_path(cfg.models_dir, cfg.speaker.model_url)
        if path.is_file() and path.stat().st_size:
            return "ready"
        if Path(cfg.speaker.model_url).is_absolute():
            return "local_missing"
        if self._speaker_job and self._speaker_job.is_alive():
            return "downloading"
        return "failed" if self._speaker_failed else "missing"

    def _prepare_speaker(self, p: Principal) -> None:
        """Only an explicit owner action may start an outbound model download."""
        self._owner(p)
        with self._model_lock:
            if not self.rt.enabled("voiceprint"):
                return
            state = self._speaker_state()
            if state == "local_missing" or state == "downloading":
                return
            from .speaker import segmentation_model_path
            cfg = self.rt.cfg
            seg_url = getattr(cfg.speaker, "segmentation_model_url", "")
            seg_missing = bool(
                seg_url
                and not Path(cfg.speaker.model_url).is_absolute()
                and not Path(seg_url).is_absolute()
                and not (
                    (sp := segmentation_model_path(cfg.models_dir, seg_url)).is_file()
                    and sp.stat().st_size > 0
                )
            )
            if state == "ready" and not seg_missing:
                return
            self._speaker_failed = False

            def run():
                from .local_models import download_audio
                try:
                    download_audio(cfg, "speaker", self._audio_download)
                    self.store.add_admin_log(p.name, "download_audio_model", "speaker")
                except (InvalidInput, OSError, sqlite3.Error):
                    self._speaker_failed = True

            self._speaker_job = threading.Thread(target=run, name="speaker-model", daemon=True)
            self._speaker_job.start()

    def audio_model_download(self, p: Principal, kind: str, *, background: bool = False) -> dict[str, Any]:
        from .local_models import download_audio
        self._owner(p, "下载本地语音模型")
        if background and kind == "speaker":
            self._prepare_speaker(p)
            return {"ok": True, "model_state": self._speaker_state()}
        result = download_audio(self.rt.cfg, kind, self._audio_download)
        self.store.add_admin_log(p.name, "download_audio_model", kind)
        return result

    def download_search_model(self, p: Principal) -> dict[str, Any]:
        """开始(或重试)下载语义检索模型。已下载或正在下载时什么都不做。"""
        self._admin(p)
        from .features import installed
        if not installed(self.rt.cfg, "semantic"):
            raise InvalidInput("请先安装 semantic 运行库")
        sem = self._semantic()
        if sem is None:
            raise InvalidInput("当前进程不负责下载模型,请在管理后台操作")
        sem.start_download(self.rt.cfg.asr.mirror)
        return self.search_status(p)

    # ---- 开机自动运行(需求 24.3) ----

    def autostart_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        auto = self._autostart()
        return auto.status() if auto is not None else {"supported": False, "installed": False, "running": False}

    def set_autostart(self, p: Principal, enabled: bool) -> dict[str, Any]:
        """只登记或取消登记,不启动也不停止:正在回应这个请求的就是服务自己。"""
        self._owner(p, "设置开机自动运行")
        auto = self._autostart()
        if auto is None:
            raise InvalidInput("这个环境不支持开机自动运行(容器里请用 Docker 的重启策略)")
        try:
            auto.install() if enabled else auto.uninstall(stop=False)
        except AutostartError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "set_autostart", f"enabled={bool(enabled)}")
        return auto.status()

    def forget_voiceprint(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        removed = self.store.delete_voiceprint("me")
        self.store.add_admin_log(p.name, "forget_voiceprint", f"removed={removed}")
        return {"ok": True, "removed": removed}

    def correct_memory(self, p: Principal, service: MemoryService, memory_id: str, note: str) -> dict[str, Any]:
        self._owner(p, "用自然语言纠正记忆")
        summarizer = getattr(self.rt, "summarizer", None)
        chat = summarizer.chat if summarizer is not None else None
        if chat is None:
            raise InvalidInput("请先在「记忆整理」里启用模型")
        return service.correct_memory(p, memory_id, note, chat)

    def _prepare_ask(
        self,
        p: Principal,
        service: MemoryService,
        question: str,
        history: list[dict[str, str]] | None = None,
    ) -> tuple[MemoryAgent, str]:
        if not has_any_read(p):
            raise PermissionDenied(f"令牌 {p.name} 没有 read 权限")
        q = question.strip() if isinstance(question, str) else ""
        if not 1 <= len(q) <= 2000:
            raise InvalidInput("请输入 1 至 2000 字的问题")
        chat = getattr(self.rt, "ask_chat", None) or getattr(self.rt, "chat", None)
        if chat is None:
            raise InvalidInput("请先在「模型与检索」里启用记忆整理模型")
        clean_history: list[dict[str, Any]] = []
        if history is not None:
            if not isinstance(history, list):
                raise InvalidInput("history 应为消息列表")
            for msg in history:
                if (
                    isinstance(msg, dict)
                    and msg.get("role") in {"user", "assistant"}
                    and isinstance(msg.get("content"), str)
                ):
                    clean_history.append({"role": msg["role"], "content": msg["content"][:4000]})
            clean_history = clean_history[-24:]
        agent = MemoryAgent(service, p, chat)
        agent.history = clean_history
        return agent, q

    def ask(
        self,
        p: Principal,
        service: MemoryService,
        question: str,
        history: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        """用自然语言向记忆助手提问(只生成待确认删除清单,不会直接删除)。"""
        agent, q = self._prepare_ask(p, service, question, history)
        res = agent.ask(q)
        if res.error:
            raise UpstreamError(f"模型调用失败:{res.error}")
        return {
            "answer": res.answer,
            "citations": res.citations,
            "pending_delete": res.pending_delete,
            "pending_range": res.pending_range,
        }

    def ask_stream(
        self,
        p: Principal,
        service: MemoryService,
        question: str,
        history: list[dict[str, str]] | None = None,
    ) -> Iterator[dict[str, Any]]:
        agent, q = self._prepare_ask(p, service, question, history)
        return agent.ask_stream(q)

    def archive_export(self, p: Principal, scopes: list[str], since: str, until: str) -> dict:
        from .portable import export_archive

        self._owner(p, "导出迁移档案")
        archive = export_archive(self.store, self.rt.cfg, scopes, since, until)
        self.store.add_admin_log(p.name, "archive_export", ",".join(scopes))
        return archive

    def archive_import(
        self, p: Principal, raw: bytes, scopes: list[str] | None, confirm_cloud: bool, consent_voice: bool,
    ) -> dict:
        from .portable import import_records, read_archive, settings_changes

        self._owner(p, "导入迁移档案")
        sections = read_archive(raw)
        if scopes is not None and not set(scopes) <= sections.keys():
            raise InvalidInput("档案中没有所选的导入范围")
        changes, cloud = {}, []
        settings_error = ""
        if "settings" in sections and (scopes is None or "settings" in scopes):
            try:
                changes, cloud = settings_changes(self.rt.cfg, sections["settings"])
                if changes:
                    prepare_config(config_target(self.rt.cfg), changes)
            except (ValueError, ConsentRequired) as err:
                if scopes is not None:
                    raise
                settings_error = str(err)
                changes, cloud = {}, []
        if scopes is None:
            memories = sections.get("memories", {})
            return {"scopes": list(sections), "memories": len(memories.get("memories", [])),
                    "segments": len(memories.get("segments", [])), "voiceprints": len(sections.get("voiceprints", [])),
                    "settings": sorted(changes), "endpoints": {
                        k: v for k, v in changes.items() if k.endswith((".base_url", "_url"))
                    }, "cloud": cloud, "settings_error": settings_error}
        if cloud and not confirm_cloud:
            raise ConsentRequired("请确认导入后云端服务可接收相应数据：" + "、".join(cloud))
        if "voiceprints" in scopes and not consent_voice:
            raise ConsentRequired("导入他人的声纹前，请先确认你已经取得他们的同意")
        counts = import_records(self.store, sections, scopes)
        if changes:
            try:
                counts.update(self._patch(p, "archive_settings", changes))
            except (InvalidInput, ConsentRequired) as err:
                # Records are committed separately from configuration and are idempotent on retry.
                counts["settings_error"] = str(err)
        self.store.add_admin_log(p.name, "archive_import", ",".join(scopes))
        return {"ok": True, **counts}

    # ---- 立即整理(需求 3.8) ----

    def failed_transcriptions(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return {"items": self.rt.ingest.pipeline.failed_transcriptions()}

    def retry_transcription(self, p: Principal, audio_id: int) -> dict[str, Any]:
        from .ingest import SourceUnavailable

        self._admin(p)
        if not 0 < audio_id < 2**63:
            raise InvalidInput("录音编号无效")
        try:
            queued = self.rt.ingest.pipeline.retry_transcription(audio_id)
        except (ValueError, SourceUnavailable) as err:
            raise InvalidInput(str(err)) from None
        return {"queued": queued}

    def _queue(self):
        from .llm_queue import LLMTaskQueue

        q = getattr(self.rt, "llm_queue", None)
        if q is None:
            q = LLMTaskQueue()
            try:
                self.rt.llm_queue = q
            except Exception:  # noqa: BLE001
                pass
        return q

    def organize_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        summarizer = getattr(self.rt, "summarizer", None)
        context_organizer = getattr(self.rt, "context_organizer", None)
        health = self.store.get_status().get("organize_health", {}).get("value", {})
        qsnap = self._queue().snapshot()
        return {
            "pending": summarizer.pending() if summarizer else 0,
            "materials_pending": self.store.pending_context_material_count(),
            "materials_paused": bool(getattr(context_organizer, "probe_at", None)),
            "materials_failed": self.store._query(
                "SELECT count(*) FROM ctx_materials WHERE organize_state='failed'"
                " AND id NOT IN (SELECT material_id FROM ctx_material_ignores)")[0][0],
            "last_attempt_at": health.get("last_attempt_at"),
            "last_success_at": health.get("last_success_at"),
            "error": health.get("error"),
            "refresh_pending": self.store.summary_refresh_count(),
            "busy": bool(qsnap["running"] > 0)
            or bool(summarizer and summarizer.lock.locked())
            or bool(context_organizer and context_organizer.lock.locked()),
            "enabled": bool((summarizer and summarizer.chat) or (context_organizer and context_organizer.chat))
            if (summarizer or context_organizer)
            else (self.rt.cfg.llm.enabled or "summary" in self.rt.cfg.routes or "organize" in self.rt.cfg.routes),
            "queue": qsnap,
        }

    def _run_rebuild(self, actor: str, mode: str) -> dict[str, Any]:
        from .timeutil import file_stamp, utcnow

        summary = getattr(self.rt, "summarizer", None)
        context = getattr(self.rt, "context_organizer", None)
        proactive = getattr(self.rt, "proactive_insights", None)
        proactive_lock = getattr(proactive, "_lock", None)
        if not summary or not summary.chat or not context or not context.chat:
            raise InvalidInput("请先配置记忆和材料整理模型")
        if not summary.lock.acquire(blocking=False):
            raise InvalidInput("正在整理，请稍后重试")
        try:
            if not context.lock.acquire(blocking=False):
                raise InvalidInput("正在整理，请稍后重试")
            try:
                if proactive_lock is not None and not proactive_lock.acquire(blocking=False):
                    raise InvalidInput("正在生成主动洞察，请稍后重试")
                try:
                    tag = "preserve" if mode == "preserve_user" else "full"
                    backup_dest = self.rt.cfg.backups_dir / f"before-rebuild-{tag}-{file_stamp(utcnow())}.sqlite3"
                    self.store.backup(backup_dest)
                    with self.store._tx() as c:
                        mem_stats = summary.prepare_rebuild(c, mode=mode)
                        ctx_stats = context.prepare_rebuild(c, mode=mode)
                    summary.flush_next_tick = True
                finally:
                    if proactive_lock is not None:
                        proactive_lock.release()
            finally:
                context.lock.release()
        finally:
            summary.lock.release()
        if summary.wake_history:
            summary.wake_history()
        if context.ctx.wake_organizer:
            context.ctx.wake_organizer()
        self.store.add_admin_log(actor, f"rebuild_{tag}", f"backup={backup_dest.name}")
        return {"ok": True, "queued": True, "mode": mode, "backup": backup_dest.name, **mem_stats, **ctx_stats}

    def reorganize_all(self, p: Principal, *, mode: str = "preserve_user", async_mode: bool = False) -> dict[str, Any]:
        self._admin(p)
        if mode not in ("preserve_user", "full"):
            raise InvalidInput("重建模式只能是 preserve_user 或 full")
        summary = getattr(self.rt, "summarizer", None)
        context = getattr(self.rt, "context_organizer", None)
        if not summary or not summary.chat or not context or not context.chat:
            raise InvalidInput("请先配置记忆和材料整理模型")
        if not async_mode:
            return self._run_rebuild(p.name, mode)
        q = self._queue()
        kind = "rebuild_preserve" if mode == "preserve_user" else "rebuild_full"
        label = "重建记忆库" if mode == "preserve_user" else "完全重建"
        def _run(ctrl) -> dict[str, Any]:
            res = self._run_rebuild(p.name, mode)
            ctrl.set_progress(f"已备份 {res['backup']}，正在后台重新整理")
            return res

        task = q.submit(
            kind,
            label,
            _run,
            exclusive=True,
            trigger="manual",
        )
        if task is None:
            raise InvalidInput("整理队列已停止，请稍后重试")
        return {"ok": True, "queued": True, "mode": mode, "task": task.to_dict(), "queue": q.snapshot()}

    def organize_now(self, p: Principal, *, scope: str = "all", async_mode: bool = False) -> dict[str, Any]:
        """不等定时任务，立即整理指定范围（all、materials 或 transcripts）。"""
        from .llm_queue import TaskCancelled
        from .timeutil import utcnow

        self._admin(p)
        if scope not in ("all", "materials", "transcripts"):
            raise InvalidInput("整理范围只能是 all、materials 或 transcripts")
        summarizer = getattr(self.rt, "summarizer", None)
        wo = getattr(self.rt, "work_organizer", None)
        co = getattr(self.rt, "context_organizer", None)
        if scope in ("all", "transcripts"):
            if summarizer is None:
                raise InvalidInput("立即整理只能在 serve 运行时进行，请使用在线服务的 HTTP MCP 接入")
            if summarizer.chat is None:
                raise InvalidInput("还没有配置记忆整理模型,请先在「记忆整理」页配置")
        if scope == "materials" and not (
            (co is not None and co.chat is not None) or (wo is not None and wo.chat is not None)
        ):
            raise InvalidInput("还没有配置材料整理模型,请先在「记忆整理」页配置")

        def _execute(ctrl) -> dict[str, Any]:
            now = utcnow()
            result: dict[str, Any] = {"summaries": 0, "profile": 0, "recent_focus": 0}
            if scope in ("all", "transcripts") and summarizer is not None:
                ctrl.checkpoint()
                ingest = getattr(self.rt, "ingest", None)
                if ingest is not None and ingest.pipeline.enabled:
                    ingest.pipeline.flush_upload_queue(force=True)
                    ingest.pipeline.drain(15.0)
                result = summarizer.organize_now(now, control=ctrl)
                if result["summaries"] is None:
                    raise InvalidInput("调用记忆整理模型失败,请在「记忆整理」页发送测试消息检查")
                if scope == "transcripts" and co is not None:
                    from .context.organizer import sync_voice_memories

                    sync_voice_memories(self.rt.service.context)
                    wake = getattr(self.rt.service.context, "wake_organizer", None)
                    if wake:
                        wake()
            if scope in ("all", "materials"):
                ctrl.checkpoint()
                if wo is not None and wo.chat is not None:
                    work_res = wo.tick(now, control=ctrl)
                    result["work_projects"] = work_res.get("organized")
                    result["merge_suggestions"] = work_res.get("suggestions")
                if co is not None and co.chat is not None:
                    from .context.organizer import sync_voice_memories

                    if scope == "materials" and getattr(co, "probe_at", None):
                        co.unpause()
                    sync_voice_memories(self.rt.service.context)
                    ctx_res = co.tick(now, control=ctrl)
                    if scope == "materials" and ctx_res.get("busy"):
                        raise InvalidInput("正在整理，请稍后重试")
                    result["context_materials"] = ctx_res.get("organized")
                    result["context_failed"] = ctx_res.get("failed")
            self.store.add_admin_log(
                p.name, "organize_now",
                f"scope={scope} summaries={result.get('summaries')} profile={result.get('profile')}",
            )
            return {
                "ok": True,
                **result,
                "scope": scope,
                "pending": summarizer.pending() if summarizer else 0,
                "materials_pending": self.store.pending_context_material_count(),
            }

        conflicts = {"materials", "transcripts"} if scope == "all" else {scope}
        label = {"materials": "整理新材料", "transcripts": "整理录音转写", "all": "立即整理全部"}[scope]
        q = self._queue()
        task = q.submit(scope, label, _execute, conflicts=conflicts, trigger="manual")
        if task is None:
            raise InvalidInput("整理队列已停止，请稍后重试")
        if async_mode:
            return {"ok": True, "queued": True, "scope": scope, "task": task.to_dict(), "queue": q.snapshot()}
        try:
            return q.wait(task)
        except TaskCancelled:
            raise InvalidInput("整理任务已取消", code="cancelled") from None

    def reorganize_memory(self, p: Principal, memory_id: str, *, async_mode: bool = False) -> dict[str, Any]:
        """重新整理单条录音摘要记忆对应的所有原始转写，必要时拆分为多条记忆。"""
        from .llm_queue import TaskCancelled
        from .timeutil import utcnow

        self._admin(p)
        raw_id = (memory_id or "").strip()
        if not raw_id.startswith("m:") or not raw_id[2:].isdigit() or int(raw_id[2:]) <= 0:
            raise InvalidInput("请提供有效的录音摘要记忆 ID")
        mid = int(raw_id[2:])
        summarizer = getattr(self.rt, "summarizer", None)
        if summarizer is None:
            raise InvalidInput("立即整理只能在 serve 运行时进行，请使用在线服务的 HTTP MCP 接入")
        if summarizer.chat is None:
            raise InvalidInput("还没有配置记忆整理模型,请先在「记忆整理」页配置")
        found = self.store.get_items([f"m:{mid}"])
        existing = found[0] if found else None
        if existing is None:
            raise InvalidInput("没有找到这条记忆")
        if existing.kind not in ("summary", "conversation"):
            raise InvalidInput("仅支持重新整理录音摘要记忆")

        def _execute(ctrl) -> dict[str, Any]:
            res = summarizer.reorganize_memory(mid, utcnow(), editor=p.name, control=ctrl)
            if res == "busy":
                raise InvalidInput("正在整理，请稍后重试")
            if res == "not_found":
                raise InvalidInput("没有找到这条记忆")
            if res == "no_segments":
                raise InvalidInput("这条记忆没有关联的原始录音转写，无法重新整理")
            if res == "conflict":
                raise InvalidInput("这条记忆的转写状态刚发生变化，请刷新后重试")
            if res is None:
                raise InvalidInput("调用记忆整理模型失败,请在「记忆整理」页发送测试消息检查")
            wake = getattr(self.rt.service.context, "wake_organizer", None)
            if wake:
                wake()
            self.store.add_admin_log(p.name, "reorganize_memory", f"id=m:{mid} count={len(res)}")
            return {
                "ok": True,
                "memory_id": f"m:{mid}",
                "memory_ids": [f"m:{x}" for x in res],
                "count": len(res),
                "split": len(res) > 1,
            }

        title = (existing.title or f"m:{mid}").strip()[:32]
        q = self._queue()
        task = q.submit(
            "reorganize_memory",
            f"重新整理：{title}",
            _execute,
            conflicts={f"memory:m:{mid}"},
            target=f"m:{mid}",
            trigger="manual",
        )
        if task is None:
            raise InvalidInput("整理队列已停止，请稍后重试")
        if async_mode:
            return {"ok": True, "queued": True, "memory_id": f"m:{mid}", "task": task.to_dict(), "queue": q.snapshot()}
        try:
            return q.wait(task)
        except TaskCancelled:
            raise InvalidInput("整理任务已取消", code="cancelled") from None

    def pause_organize_queue(
        self, p: Principal, *, task_id: str | None = None, all_tasks: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        q = self._queue()
        if task_id and not all_tasks:
            item = q.pause_task(task_id.strip())
            if item is None:
                raise InvalidInput("没有找到对应的整理任务")
            self.store.add_admin_log(p.name, "queue_pause", f"id={task_id}")
            return {"ok": True, "task": item, "queue": q.snapshot()}
        snap = q.pause_all()
        self.store.add_admin_log(p.name, "queue_pause_all")
        return {"ok": True, "queue": snap}

    def resume_organize_queue(
        self, p: Principal, *, task_id: str | None = None, all_tasks: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        q = self._queue()
        if task_id and not all_tasks:
            item = q.resume_task(task_id.strip())
            if item is None:
                raise InvalidInput("没有找到对应的整理任务")
            self.store.add_admin_log(p.name, "queue_resume", f"id={task_id}")
            return {"ok": True, "task": item, "queue": q.snapshot()}
        snap = q.resume_all()
        summarizer = getattr(self.rt, "summarizer", None)
        if summarizer and summarizer.wake_history:
            summarizer.wake_history()
        co = getattr(self.rt, "context_organizer", None)
        if co and co.ctx.wake_organizer:
            co.ctx.wake_organizer()
        self.store.add_admin_log(p.name, "queue_resume_all")
        return {"ok": True, "queue": snap}

    def cancel_organize_queue(
        self, p: Principal, *, task_id: str | None = None, all_tasks: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        q = self._queue()
        if task_id and not all_tasks:
            item = q.cancel_task(task_id.strip())
            if item is None:
                raise InvalidInput("没有找到对应的整理任务")
            self.store.add_admin_log(p.name, "queue_cancel", f"id={task_id}")
            return {"ok": True, "task": item, "queue": q.snapshot()}
        snap = q.cancel_all()
        self.store.add_admin_log(p.name, "queue_cancel_all")
        return {"ok": True, "queue": snap}

    # ---- 跨客户端工作项目与合并建议 ----

    def list_projects(self, p: Principal, status: str | None = None, query: str = "") -> dict[str, Any]:
        self._admin(p)
        try:
            items = self.store.list_projects(status=status or None, query=query, limit=100, include_latest_summary=True)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        pending_count = len(self.store.list_merge_suggestions(status="pending"))
        summaries = self.store.work_project_display_summaries([item["id"] for item in items])
        return {
            "items": [{**item, **self.store.project_provenance(item["id"]),
                       "display_summary": summaries.get(item["id"], "")} for item in items],
            "pending_suggestions_count": pending_count,
        }

    def get_project_detail(self, p: Principal, project_id: Any, *, limit: int = 100, offset: int = 0) -> dict[str, Any]:
        self._admin(p)
        key = str(project_id).strip() if project_id is not None else ""
        if not key:
            raise InvalidInput("请提供项目 id")
        history = self.store.project_history_page(key, limit=limit + 1, offset=offset)
        if history is None:
            raise InvalidInput(f"没有找到项目 {key}")
        project, updates = history
        project["display_summary"] = self.store.work_project_display_summaries([project["id"]]).get(project["id"], "")
        displays = self.store.work_update_display_summaries([row["id"] for row in updates[:limit]])
        for row in updates[:limit]:
            if row["source_name"] == "owner":
                row.update(display_title=row["title"], display_summary=row["summary"])
            else:
                row.update(displays.get(row["id"], {"display_title": "", "display_summary": ""}))
        facts = self.store.list_profile_facts(
            status="active", scope_project_id=project["id"], include_global=False, limit=100,
        )
        return {"project": project, "updates": updates[:limit], "facts": facts, "has_more": len(updates) > limit}

    def update_project(
        self,
        p: Principal,
        project_id: int,
        *,
        name: str | None = None,
        display_name: str | None = None,
        goal: str | None = None,
        status: str | None = None,
        stage: str | None = None,
        where_to_resume: str | None = None,
        next_steps: list[str] | None = None,
        blockers: list[str] | None = None,
        decisions: list[dict[str, Any]] | None = None,
        current_summary: str | None = None,
        aliases: list[str] | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        try:
            proj = self.store.update_project_fields(
                project_id,
                name=name,
                display_name=display_name,
                goal=goal,
                status=status,
                stage=stage,
                where_to_resume=where_to_resume,
                next_steps=next_steps,
                blockers=blockers,
                decisions=decisions,
                current_summary=current_summary,
                aliases=aliases,
            )
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "update_project", f"id={project_id}")
        return {"project": {**proj, **self.store.project_provenance(proj["id"])}}

    def merge_projects(self, p: Principal, source_id: int, target_id: int) -> dict[str, Any]:
        self._admin(p)
        try:
            proj = self.store.merge_projects(source_id, target_id)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "merge_projects", f"source={source_id} target={target_id}")
        return {"project": proj}

    def list_project_merges(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return {"items": self.store.list_project_merges()}

    def undo_project_merge(self, p: Principal, merge_id: int) -> dict[str, Any]:
        self._admin(p)
        try:
            result = self.store.undo_project_merge(merge_id)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "undo_project_merge", f"id={merge_id}")
        return result

    def journal_review_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        def last_review(name: str) -> str | None:
            job = self.store.get_job(name)
            return job.last_run_at if job else None

        return {"profile": last_review("profile_review"), "commitments": last_review("commitment_review")}

    def list_merge_suggestions(self, p: Principal, status: str = "pending") -> dict[str, Any]:
        self._admin(p)
        clean_status = (status or "pending").strip()
        if clean_status not in {"pending", "accepted", "dismissed", "all"}:
            raise InvalidInput("status 只能是 pending、accepted、dismissed 或 all")
        return {"items": self.store.list_merge_suggestions(status=clean_status)}

    def resolve_merge_suggestion(
        self, p: Principal, suggestion_id: int, action: str, target_id: int | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        try:
            res = self.store.resolve_merge_suggestion(suggestion_id, action, target_id=target_id)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "resolve_merge_suggestion", f"id={suggestion_id} action={action}")
        return res

    def organize_projects_now(self, p: Principal, *, async_mode: bool = False) -> dict[str, Any]:
        from .llm_queue import TaskCancelled
        from .timeutil import utcnow

        self._admin(p)
        wo = getattr(self.rt, "work_organizer", None)
        llm_enabled = bool(self.rt.cfg.llm.enabled or (wo is not None and wo.chat is not None))
        if wo is None or wo.chat is None:
            return {"organized": 0, "suggestions_created": 0, "llm_enabled": False}

        def _execute(ctrl) -> dict[str, Any]:
            res = wo.organize_now(utcnow(), control=ctrl)
            self.store.add_admin_log(
                p.name, "organize_projects", f"organized={res['organized']} suggestions={res['suggestions_created']}",
            )
            return {
                "organized": res["organized"],
                "suggestions_created": res["suggestions_created"],
                "llm_enabled": llm_enabled,
            }

        q = self._queue()
        task = q.submit("projects", "整理工作项目", _execute, conflicts={"projects"}, trigger="manual")
        if task is None:
            raise InvalidInput("整理队列已停止，请稍后重试")
        if async_mode:
            return {"ok": True, "queued": True, "task": task.to_dict(), "queue": q.snapshot()}
        try:
            return q.wait(task)
        except TaskCancelled:
            raise InvalidInput("整理任务已取消", code="cancelled") from None

    # ---- 结构化用户画像与偏好 ----

    def list_profile_facts(
        self,
        p: Principal,
        category: str | None = None,
        status: str | None = "active",
        project_id: int | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        try:
            items = self.store.list_profile_facts(
                category=category or None,
                status=status or "active",
                scope_project_id=project_id,
                include_global=(project_id is None),
                limit=200,
            )
            conflicts = self.store.list_profile_facts(
                category=category or None,
                status="conflict",
                scope_project_id=project_id,
                include_global=(project_id is None),
                limit=100,
            )
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        return {"items": items, "conflicts": conflicts}

    def upsert_profile_fact(
        self,
        p: Principal,
        *,
        fact_id: int | None = None,
        category: str,
        statement: str,
        fact_key: str = "",
        scope_project_id: int | None = None,
        confidence: float | None = None,
        verified_by_owner: bool | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        is_owner = "owner" in p.scopes
        conf = (1.0 if is_owner else 0.8) if confidence is None else float(confidence)
        try:
            res = self.store.upsert_profile_fact(
                fact_id=fact_id,
                category=category,
                fact_key=fact_key,
                statement=statement,
                source_name=p.name,
                scope_project_id=scope_project_id,
                confidence=conf,
                is_owner=is_owner,
            )
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        if is_owner and verified_by_owner is False and res.get("fact"):
            res["fact"] = self.store.verify_profile_fact(res["fact"]["id"], False)
        self.store.add_admin_log(p.name, "upsert_profile_fact", f"category={category} id={res['fact']['id']}")
        return res

    def verify_profile_fact(self, p: Principal, fact_id: int, verified: bool) -> dict[str, Any]:
        self._admin(p)
        try:
            fact = self.store.verify_profile_fact(fact_id, verified)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "verify_profile_fact", f"id={fact_id} verified={bool(verified)}")
        return {"fact": fact}

    def resolve_profile_conflict(self, p: Principal, conflict_id: int, action: str) -> dict[str, Any]:
        self._admin(p)
        try:
            res = self.store.resolve_profile_conflict(conflict_id, action)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "resolve_profile_conflict", f"id={conflict_id} action={action}")
        return res

    def delete_profile_fact(self, p: Principal, fact_id: int) -> dict[str, Any]:
        self._admin(p)
        deleted = self.store.delete_profile_fact(fact_id)
        self.store.add_admin_log(p.name, "delete_profile_fact", f"id={fact_id} deleted={deleted}")
        return {"deleted": deleted}

    # ---- 网络接入(需求 19) ----

    def access_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        cfg = self.rt.cfg
        port = cfg.server.port
        lan_on = cfg.server.host not in {"127.0.0.1", "localhost", "::1"}
        container = in_container()
        docker_lan_url = cfg.docker_lan_url if container else ""
        lan_bases = ([docker_lan_url] if docker_lan_url else []) if container else [
            f"http://{ip}:{port}" for ip in self._lan()
        ]
        lan_urls = [
            {"ip": urlparse(base).hostname, "base": base, "ws": f"ws://{base[7:]}/ws/audio",
             "ota": f"{base}/xiaozhi/ota/"}
            for base in lan_bases
        ]
        try:
            ts = self.tailscale.status(port)
        except TailscaleError as err:
            ts = {"installed": True, "running": False, "mode": "off", "url": None, "error": str(err)}
        ts_mode, ts_url = ts.get("mode"), ts.get("url")
        custom = cfg.public_url if cfg.require_access_token else ""
        https = (ts_url if ts_mode != "funnel" or cfg.require_access_token else None) or custom or None
        setup_bases = lan_bases.copy() if lan_on else []
        desktop_bases = [{"url": f"http://127.0.0.1:{port}", "via": "local"}] if not container else []
        desktop_bases.extend({"url": base, "via": "lan"} for base in setup_bases)
        if ts_url and ts_mode == "serve":
            desktop_bases.append({"url": ts_url, "via": "tailscale"})
        elif ts_url and ts_mode == "funnel" and cfg.require_access_token:
            setup_bases.append(ts_url)
            desktop_bases.append({"url": ts_url, "via": "public"})
        if custom:
            setup_bases.append(custom)
            desktop_bases.append({"url": custom, "via": "custom"})
        return {
            "port": port,
            "host": cfg.server.host,
            "lan_enabled": lan_on,
            "network_enabled": cfg.network_enabled,
            "host_locked": "server.host" in env_overrides(),
            "in_container": container,
            "docker_lan_url": docker_lan_url,
            "docker_lan_locked": "access.docker_lan_url" in env_overrides(),
            "lan_addresses": [entry["ip"] for entry in lan_urls],
            "lan_urls": lan_urls,
            "tailscale": ts,
            "public_url": cfg.public_url,
            "require_access_token": cfg.require_access_token,
            "https_url": https,
            "desktop_bases": list({item["url"]: item for item in desktop_bases}.values()),
            "phone_url": f"{https}/record" if https else None,
            "xiaozhi_enabled": cfg.xiaozhi.enabled,
            "xiaozhi_setup_bases": list(dict.fromkeys(setup_bases)) if cfg.xiaozhi.enabled else [],
            "esp32_cache_minutes": cfg.xiaozhi.cache_minutes,
            "esp32_cache_max_minutes": ESP32_CACHE_MAX_MINUTES,
            "esp32_cache_locked": "xiaozhi.cache_minutes" in env_overrides(),
            "restart_needed": self.rt.pending_restart(),
        }

    def set_lan_access(self, p: Principal, enabled: bool) -> dict[str, Any]:
        self._owner(p, "打开或关闭局域网接入")
        if "server.host" in env_overrides():
            raise InvalidInput("监听地址被环境变量 LOCKET_SERVER_HOST 固定(容器里固定为 0.0.0.0),这里不能修改")
        host = "0.0.0.0" if enabled else "127.0.0.1"
        return self._patch(p, "set_lan_access", {"server.host": host}, f"host={host}")

    def set_docker_lan_url(self, p: Principal, url: str) -> dict[str, Any]:
        self._owner(p, "设置 Docker 宿主机地址")
        if not in_container():
            raise InvalidInput("此设置仅适用于 Docker 部署")
        if "access.docker_lan_url" in env_overrides():
            raise InvalidInput("宿主机地址由 LOCKET_ACCESS_DOCKER_LAN_URL 固定")
        return self._patch(p, "set_docker_lan_url", {"access.docker_lan_url": url})

    def shutdown_local(self, p: Principal) -> dict[str, bool]:
        self._owner(p, "关闭本地后端")
        if in_container():
            raise InvalidInput("请通过容器管理工具关闭服务")
        if self.rt.updater and self.rt.updater.summary()["state"] in {"running", "restarting"}:
            raise InvalidInput("正在更新，请稍后再试")
        if not self.rt.request_restart("exit"):
            raise InvalidInput("当前进程不支持自动关闭")
        self.store.add_admin_log(p.name, "shutdown_local", "desktop")
        return {"stopping": True}

    def restart(self, p: Principal, mode: str = "reload") -> dict[str, Any]:
        self._owner(p, "重启服务")
        clean_mode = (mode or "reload").strip()
        if clean_mode not in {"reload", "process"}:
            raise InvalidInput("restart mode 只能是 reload 或 process")
        self.store.add_admin_log(p.name, "restart", f"mode={clean_mode}")
        ok = self.rt.request_restart() if clean_mode == "reload" else self.rt.request_restart(clean_mode)
        if not ok:
            raise InvalidInput("当前进程不支持自动重启,请在终端里停止 locket serve 后重新运行")
        return {"ok": True, "restarting": True, "mode": clean_mode}

    def _require_updater(self):
        updater = getattr(self.rt, "updater", None)
        if updater is None:
            raise InvalidInput("当前运行模式不支持版本检查与更新")
        return updater

    def update_status(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return self._require_updater().detail()

    def check_update(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return self._require_updater().check_now(force=True)

    def apply_update(self, p: Principal, *, scope: str = "all") -> dict[str, Any]:
        self._owner(p, "在线更新 Locket")
        updater = self._require_updater()
        try:
            with self.preparation.lock:
                if self.preparation.thread and self.preparation.thread.is_alive():
                    raise InvalidInput("正在准备组件，暂不能升级")
                detail = updater.start_update(scope=scope or "all")
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "apply_update", f"target={detail.get('latest_version') or ''} scope={scope}")
        return detail

    def cancel_update(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "取消更新")
        updater = self._require_updater()
        try:
            return updater.cancel_update()
        except ValueError as err:
            raise InvalidInput(str(err)) from None

    def rollback_update(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "回退 Locket 版本")
        updater = self._require_updater()
        try:
            with self.preparation.lock:
                if self.preparation.thread and self.preparation.thread.is_alive():
                    raise InvalidInput("正在准备组件，暂不能回退")
                updater.rollback_last()
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "rollback_update", "")
        return updater.detail()

    def set_update_settings(
        self, p: Principal, check_enabled: bool | None = None, mirror: str | None = None,
    ) -> dict[str, Any]:
        self._owner(p, "修改更新设置")
        changes: dict[str, Any] = {}
        if check_enabled is not None:
            changes["updates.check_enabled"] = bool(check_enabled)
        if mirror is not None:
            clean = mirror.strip().rstrip("/")
            if clean:
                parsed = urlparse(clean)
                if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                    raise InvalidInput("下载镜像地址必须以 http:// 或 https:// 开头")
            changes["updates.mirror"] = clean
        if not changes:
            raise InvalidInput("请给出 check_enabled 或 mirror")
        return self._patch(p, "set_update_settings", changes, _detail(changes))

    def set_tailscale(self, p: Principal, mode: str, confirm: bool = False) -> dict[str, Any]:
        self._owner(p, "开启或关闭 Tailscale 访问")
        if in_container():
            raise InvalidInput("请在 Docker 宿主机上配置 Tailscale")
        port = self.rt.cfg.server.port
        if mode == "funnel" and not confirm:
            raise ConsentRequired("Funnel 会让 Locket 可以从公网访问。所有请求仍然需要令牌。请勾选确认后再开启。")
        if mode == "funnel" and not self.rt.cfg.require_access_token:
            raise InvalidInput("开启 Funnel 前，请先启用 access.require_token 并使用 owner 令牌登录。")
        try:
            st = self.tailscale.disable(port) if mode == "off" else self.tailscale.enable(mode, port)
        except TailscaleError as err:
            raise InvalidInput(str(err)) from None
        self.store.add_admin_log(p.name, "set_tailscale", f"mode={mode}")
        return {"ok": True, "tailscale": st}

    def doctor(self, p: Principal, *, probe: bool = False) -> dict[str, Any]:
        self._admin(p)
        return _run_doctor(self.rt.cfg, self.store, probe_llm=probe, probe_tailscale=probe)

    def run_doctor(self, p: Principal, *, probe: bool = False) -> dict[str, Any]:
        return self.doctor(p, probe=probe)

    def set_public_url(self, p: Principal, url: str) -> dict[str, Any]:
        self._owner(p, "设置公网地址")
        try:
            url = public_https_origin(url or "")
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        if url and not self.rt.cfg.require_access_token:
            raise InvalidInput("保存自定义公网地址前，请先启用访问令牌鉴权")
        if "access.public_url" in env_overrides():
            raise InvalidInput("公网地址由 LOCKET_ACCESS_PUBLIC_URL 固定")
        return self._patch(p, "set_public_url", {"access.public_url": url}, f"url={urlparse(url).hostname or ''}")

    def require_access_authentication(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "启用访问令牌")
        if "access.require_token" in env_overrides() and not self.rt.cfg.require_access_token:
            raise InvalidInput("请先将 LOCKET_ACCESS_REQUIRE_TOKEN 设为 true 并重启服务")
        return self._patch(p, "require_access_authentication", {"access.require_token": True})

    def enable_access_protection(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "一键启用访问令牌鉴权")
        if self.rt.cfg.require_access_token:
            raise InvalidInput("访问令牌鉴权已开启")
        if "access.require_token" in env_overrides():
            raise InvalidInput("请先将 LOCKET_ACCESS_REQUIRE_TOKEN 设为 true 并重启服务")
        token_name = self.store.free_token_name("console-owner")
        token = self.store.add_token(token_name, ["owner"], allow_owner=True, created_by=p.name)
        try:
            self._patch(p, "enable_access_protection", {"access.require_token": True}, f"name={token_name}")
        except Exception:
            self.store.revoke_token(token_name)
            raise
        return {"ok": True, "name": token_name, "token": token}

    def _free_token_name(self, base: str) -> str:
        """名称在表里唯一(含已吊销的令牌),被占用时依次加 -2、-3……"""
        return self.store.free_token_name(base)

    def create_recorder_pairing(self, p: Principal, name: str, base: str) -> dict[str, Any]:
        self._owner(p, "添加通用录音设备")
        name = name.strip()
        if name and not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", name):
            raise InvalidInput("设备名称只能包含字母、数字、下划线和短横线，最多 24 个字符")
        via = next((b["via"] for b in self.access_status(p)["desktop_bases"] if b["url"] == base), None)
        if not via:
            raise InvalidInput("请选择一个已启用的客户端接入地址")
        secret = self.store.create_desktop_pairing_link(
            platform="recorder", name=name, base=base, via=via, console=False, created_by=p.name)
        self.store.add_admin_log(p.name, "create_recorder_pairing", f"via={via}")
        return {"url": f"{base}/api/recordings/pair/{secret}", "expires_in_minutes": 10}

    def phone_return_qr(self, p: Principal, base: str) -> dict[str, str]:
        self._owner(p, "获取浏览器录音回访地址")
        if not base.startswith("https://") or not any(
            item["url"] == base for item in self.access_status(p)["desktop_bases"]
        ):
            raise InvalidInput("请选择已启用的 HTTPS 接入地址")
        return {"qr": _qr_data_uri(f"{base}/record")}

    def add_phone(self, p: Principal, name: str, base: str = "") -> dict[str, Any]:
        """手机链接仅携带限时单次兑换码。"""
        self._owner(p, "添加手机")
        access = self.access_status(p)
        https = base.strip() or access["https_url"]
        if base and not any(item["url"] == https and https.startswith("https://") for item in access["desktop_bases"]):
            raise InvalidInput("请选择已启用的 HTTPS 接入地址")
        if not https:
            raise InvalidInput("手机浏览器只能在 HTTPS 下录音。请先开启 Tailscale 访问,或填写其他隧道的公网地址。")
        custom_name = name.strip()
        name = custom_name or "phone"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", name):
            raise InvalidInput("名称只能包含字母、数字、下划线和短横线,最多 30 个字符")
        token_name = self._free_token_name(name if name.startswith("phone") else f"phone-{name}")
        secret = self.store.create_desktop_pairing_link(
            platform="phone", name=custom_name, base=https, via="remote", console=False, created_by=p.name)
        self.store.add_admin_log(p.name, "add_phone", f"name={token_name}")
        url = f"{https}/record#pair={secret}"
        return {"ok": True, "name": token_name, "url": url, "qr": _qr_data_uri(url), "expires_in_minutes": 10}

    def cancel_phone(self, p: Principal, secret: str) -> dict[str, bool]:
        self._owner(p, "取消手机配对")
        return {"ok": self.store.claim_desktop_pairing_link(secret, phone=True) is not None}

    def _validate_desktop_target(
        self, platform: str, name: str, base: str,
    ) -> tuple[str, str, str, bool]:
        if platform not in {"macos", "windows"}:
            raise InvalidInput("请选择 macOS 或 Windows")
        clean_name = name.strip()
        if clean_name and not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", clean_name):
            raise InvalidInput("设备名称只能包含字母、数字、下划线和短横线，最多 24 个字符")
        access = self.access_status(OWNER)
        via = next((entry["via"] for entry in access["desktop_bases"] if entry["url"] == base), None)
        if not via:
            raise InvalidInput("请选择一个已启用的客户端接入地址")
        return platform, clean_name, via, bool(access["require_access_token"])

    def add_desktop_recorder(
        self, p: Principal, platform: str, name: str, base: str, *, console: bool = False,
    ) -> dict[str, Any]:
        self._owner(p, "生成桌面录音客户端配置")
        platform, clean_name, via, require_token = self._validate_desktop_target(platform, name, base)
        try:
            config = self.store.issue_desktop_recorder_config(
                platform=platform,
                name=clean_name,
                base=base,
                via=via,
                console=console,
                require_token=require_token,
                created_by=p.name,
            )
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        if via == "local" and self.rt.sources is not None:
            self.rt.sources.set_local_client(config["name"])
        self.store.add_admin_log(
            p.name, "add_desktop_recorder", f"name={config['name']} via={via} console={console}",
        )
        return config

    def create_desktop_pairing(
        self, p: Principal, platform: str, name: str, base: str, *, console: bool = False,
    ) -> dict[str, Any]:
        self._owner(p, "生成桌面录音客户端配对链接")
        platform, clean_name, via, _ = self._validate_desktop_target(platform, name, base)
        secret = self.store.create_desktop_pairing_link(
            platform=platform,
            name=clean_name,
            base=base,
            via=via,
            console=console,
            created_by=p.name,
        )
        self.store.add_admin_log(p.name, "create_desktop_pairing", f"platform={platform} via={via} console={console}")
        return {"url": f"{base}/api/recordings/pair/{secret}", "expires_in_minutes": 10}

    def revoke_desktop_recorder(self, p: Principal, name: str) -> dict[str, Any]:
        self._owner(p, "移除桌面录音客户端")
        if self.store.token_client_type(name) not in {"macos", "windows"}:
            raise InvalidInput("没有找到桌面录音客户端")
        self.store.revoke_token(name)
        if self.store.token_client_type(f"{name}-ui") == "desktop-console":
            self.store.revoke_token(f"{name}-ui")
        self.store.clear_recorder_verified(name)
        if getattr(self.rt, "ingest", None) is not None:
            self.rt.ingest.clear_source_state(name)
        if self.rt.sources is not None:
            self.rt.sources.set_local_client(self.store.active_local_desktop_recorder())
        self.store.add_admin_log(p.name, "revoke_desktop_recorder", f"name={name}")
        return {"ok": True}

    # ---- 通用 ----

    def change_general(self, p, interval, hours, timezone, expected_version=None):
        with self._model_lock:
            if expected_version is not None and expected_version != self.settings_version():
                raise InvalidInput("配置已变化，请重新读取 get_settings")
            result = self.set_general(p, interval, hours, timezone)
            live = not isinstance(self.rt, ConfigOnlyRuntime)
            general = self.get_settings(p)["general"]
            return {**result, "settings_version": self.settings_version(), "desired": general,
                    "effective": general if live else None, "mode": "serve" if live else "config_only"}

    def set_general(
        self,
        p: Principal,
        summarize_interval_minutes: int | None = None,
        audio_hours: int | None = None,
        timezone: str | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        changes: dict[str, Any] = {}
        if summarize_interval_minutes is not None:
            changes["summarize.interval_minutes"] = _int_in(summarize_interval_minutes, 1, 1440, "整理间隔(分钟)")
        if audio_hours is not None:
            changes["retention.audio_hours"] = _int_in(audio_hours, 1, 24 * 365, "录音保留时长(小时)")
        if timezone is not None:
            if timezone:
                try:
                    ZoneInfo(timezone)
                except (ZoneInfoNotFoundError, ValueError):
                    raise InvalidInput(f"未知的时区: {timezone}") from None
            changes["timezone"] = timezone
        if not changes:
            raise InvalidInput("没有要修改的项")
        return self._patch(p, "set_general", changes, _detail(changes))

    def model_rules(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        return {"rules": self.rt.cfg.memory_rules, "custom": list(self.rt.cfg.custom_memory_rules)}

    def save_model_rules(self, p: Principal, rules: object, *, reorganize_history: bool = False) -> dict[str, Any]:
        self._admin(p)
        try:
            overrides = rule_overrides(rules)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        saved = self.rt.cfg.custom_memory_rules | overrides
        self._patch(p, "save_model_rules", {"summarize.model_rules": json.dumps(saved, ensure_ascii=False)})
        if reorganize_history:
            self.rt.summarizer.queue_rule_history(set(overrides))
        return self.model_rules(p)

    def _sync_updater_rules_state(self, kind: str, digest: str) -> None:
        updater = getattr(self.rt, "updater", None)
        if updater is not None and hasattr(updater, "mark_rules_synced"):
            updater.mark_rules_synced({kind: digest})

    def _call_rules_fetch(fn: Any, ucfg: Any) -> Any:
        mirror = getattr(ucfg, "mirror", "") or ""
        repo = getattr(ucfg, "repo", "") or "gyf2026/locket-memory"
        if mirror or repo != "gyf2026/locket-memory":
            return fn(mirror=mirror, repo=repo)
        return fn()

    def check_cloud_rules(self, cfg: Any | None = None) -> dict[str, Any]:
        """检查仓库中的三组云端规则（MCP / 上下文整理 / 记忆整理）是否有更新，互不阻断。"""
        from .context_rules import current_mcp_rules, fetch_mcp_rules, rules_digest as ctx_rules_digest
        from .memory_rules import DEFAULT_MEMORY_RULES, rules_digest as mem_rules_digest
        from .timeutil import to_iso

        ucfg = cfg if cfg is not None else self.rt.cfg.updates
        items: dict[str, dict[str, Any]] = {}
        updatable: list[str] = []
        errors: list[str] = []

        # 1. MCP reporting/handoff/sync rules
        mcp_cur = current_mcp_rules(self.store)[1]
        try:
            _, mcp_lat = AdminService._call_rules_fetch(fetch_mcp_rules, ucfg)
            mcp_avail = mcp_lat != mcp_cur
            if mcp_avail:
                updatable.append("mcp")
            items["mcp"] = {"current": mcp_cur, "latest": mcp_lat, "available": mcp_avail, "error": None}
        except (ValueError, httpx.HTTPError) as err:
            msg = str(err) or "检查失败"
            errors.append(f"mcp: {msg}")
            items["mcp"] = {"current": mcp_cur, "latest": None, "available": False, "error": msg}

        # 2. Context organization repository base rules (ignores user custom overrides)
        ctx_cur = ctx_rules_digest(merged_context_rules(self.rt.cfg.context_repository))
        try:
            ctx_remote = AdminService._call_rules_fetch(fetch_context_repository_rules, ucfg)
            ctx_lat = ctx_rules_digest(ctx_remote)
            ctx_avail = ctx_lat != ctx_cur
            if ctx_avail:
                updatable.append("context")
            items["context"] = {"current": ctx_cur, "latest": ctx_lat, "available": ctx_avail, "error": None}
        except (ValueError, httpx.HTTPError) as err:
            msg = str(err) or "检查失败"
            errors.append(f"context: {msg}")
            items["context"] = {"current": ctx_cur, "latest": None, "available": False, "error": msg}

        # 3. Memory organization repository base rules (ignores user custom overrides)
        mem_cur = mem_rules_digest(DEFAULT_MEMORY_RULES | self.rt.cfg.memory_repository)
        try:
            mem_remote = AdminService._call_rules_fetch(fetch_repository_rules, ucfg)
            mem_lat = mem_rules_digest(mem_remote)
            mem_avail = mem_lat != mem_cur
            if mem_avail:
                updatable.append("memory")
            items["memory"] = {"current": mem_cur, "latest": mem_lat, "available": mem_avail, "error": None}
        except (ValueError, httpx.HTTPError) as err:
            msg = str(err) or "检查失败"
            errors.append(f"memory: {msg}")
            items["memory"] = {"current": mem_cur, "latest": None, "available": False, "error": msg}

        return {
            "available": bool(updatable),
            "updatable": updatable,
            "checked_at": to_iso(utcnow()),
            "error": "; ".join(errors) if len(errors) == 3 else None,
            "items": items,
        }

    def apply_cloud_rules(self, p: Principal, kinds: list[str] | None = None) -> dict[str, Any]:
        """一键同步云端规则（免重启，保留用户自定义规则覆盖）。需要 owner 身份。"""
        self._owner(p, "一键同步云端规则")
        allowed = ("mcp", "context", "memory")
        updater = getattr(self.rt, "updater", None)
        if kinds is None or len(kinds) == 0:
            cached = updater.rules_update() if updater is not None and hasattr(updater, "rules_update") else None
            cached_updatable = [k for k in (cached or {}).get("updatable", []) if k in allowed]
            targets = cached_updatable or list(allowed)
        else:
            targets = []
            for raw in kinds:
                k = str(raw).strip()
                if k not in allowed:
                    raise InvalidInput(f"不支持的规则类型: {k}")
                if k not in targets:
                    targets.append(k)
        updated: list[str] = []
        for kind in targets:
            if kind == "mcp":
                self.refresh_mcp_rules(p)
            elif kind == "context":
                self.reset_context_rules(p, keep_custom=True)
            elif kind == "memory":
                self.reset_model_rules(p, keep_custom=True)
            updated.append(kind)
        self.store.add_admin_log(p.name, "apply_cloud_rules", ",".join(updated))
        return {
            "ok": True,
            "updated": updated,
            "rules_update": updater.rules_update() if updater is not None and hasattr(updater, "rules_update") else None,
            "update": updater.detail() if updater is not None else None,
        }

    def reset_model_rules(self, p: Principal, *, section: str | None = None, keep_custom: bool = False) -> dict[str, Any]:
        self._admin(p)
        if section is not None and section not in self.model_rules(p)["rules"]:
            raise InvalidInput("无效的整理规则分区")
        ucfg = self.rt.cfg.updates
        try:
            rules = AdminService._call_rules_fetch(fetch_repository_rules, ucfg)
        except (ValueError, httpx.HTTPError):
            raise InvalidInput("无法获取仓库最新规则，请稍后重试。") from None
        with self._model_lock:
            custom = dict(self.rt.cfg.custom_memory_rules) if keep_custom else {}
            if section is not None:
                rules = self.rt.cfg.memory_repository | {section: rules[section]}
                custom = dict(self.rt.cfg.custom_memory_rules)
                custom.pop(section, None)
            changes = {"summarize.repository_rules": json.dumps(rules, ensure_ascii=False)}
            if not keep_custom:
                changes["summarize.model_rules"] = json.dumps(custom, ensure_ascii=False)
            self._patch(p, "refresh_model_rules" if keep_custom else "reset_model_rules", changes, section or "")
        from .memory_rules import DEFAULT_MEMORY_RULES, rules_digest as mem_rules_digest
        self._sync_updater_rules_state("memory", mem_rules_digest(DEFAULT_MEMORY_RULES | self.rt.cfg.memory_repository))
        return self.model_rules(p)

    # ---- WP2:上下文整理规则(读/存/从仓库重置) ----

    def context_rules(self, p: Principal) -> dict[str, Any]:
        self._admin(p)
        overrides = dict(self.rt.cfg.context_rule_overrides)
        from .context_rules import current_mcp_rules
        defaults = merged_context_rules(self.rt.cfg.context_repository)
        return {"rules": defaults | overrides, "custom": list(overrides), "defaults": defaults,
                "mcp_version": current_mcp_rules(self.store)[1]}

    def save_context_rules(self, p: Principal, rules: object, *, reorganize_history: bool = False) -> dict[str, Any]:
        self._admin(p)
        try:
            overrides = context_rule_overrides(rules)
        except ValueError as err:
            raise InvalidInput(str(err)) from None
        saved = dict(self.rt.cfg.context_rule_overrides) | overrides
        self._patch(p, "save_context_rules", {"summarize.context_rules": json.dumps(saved, ensure_ascii=False)})
        self.store.set_context_rules_signature(_rules_signature(self.rt.cfg.context_repository | self.rt.cfg.context_rule_overrides))
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed()
        if reorganize_history:
            self.rt.context_organizer.queue_rule_history(projects="project_guidance" in overrides)
        return self.context_rules(p)

    def refresh_mcp_rules(self, p: Principal) -> dict[str, Any]:
        from .context_rules import fetch_mcp_rules
        from .timeutil import to_iso
        self._owner(p, "更新 MCP 规则")
        ucfg = self.rt.cfg.updates
        try:
            rules, version = AdminService._call_rules_fetch(fetch_mcp_rules, ucfg)
        except (ValueError, httpx.HTTPError):
            raise InvalidInput("无法获取兼容的 MCP 规则，已保留当前版本。") from None
        with self.store._tx() as c:
            c.execute("INSERT OR REPLACE INTO app_kv(key,value,updated_at) VALUES('mcp_rules',?,?)",
                      (json.dumps(rules, ensure_ascii=False), to_iso(utcnow())))
        self.store.add_admin_log(p.name, "refresh_mcp_rules", version)
        self._sync_updater_rules_state("mcp", version)
        if getattr(self.rt, "mcp_notifier", None):
            self.rt.mcp_notifier.notify_changed()
        return self.context_rules(p)

    def reset_context_rules(self, p: Principal, *, keep_custom: bool = False, section: str | None = None) -> dict[str, Any]:
        self._admin(p)
        if section is not None and section not in self.context_rules(p)["rules"]:
            raise InvalidInput("无效的整理规则分区")
        ucfg = self.rt.cfg.updates
        try:
            rules = AdminService._call_rules_fetch(fetch_context_repository_rules, ucfg)
        except (ValueError, httpx.HTTPError):
            raise InvalidInput("无法获取仓库最新规则，请稍后重试。") from None
        with self._model_lock:
            custom = {}
            if section is not None:
                rules = self.rt.cfg.context_repository | {section: rules[section]}
                custom = dict(self.rt.cfg.context_rule_overrides)
                custom.pop(section, None)
            changes = {"summarize.context_repository": json.dumps(rules, ensure_ascii=False)}
            if not keep_custom:
                changes["summarize.context_rules"] = json.dumps(custom, ensure_ascii=False)
            self._patch(p, "refresh_context_rules" if keep_custom else "reset_context_rules", changes, section or "")
        from .context_rules import rules_digest as ctx_rules_digest
        self.store.set_context_rules_signature(_rules_signature(self.rt.cfg.context_repository | self.rt.cfg.context_rule_overrides))
        self._sync_updater_rules_state("context", ctx_rules_digest(merged_context_rules(self.rt.cfg.context_repository)))
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed()
        return self.context_rules(p)

    # ---- WP10(a):控制台访问密码 ----

    def set_access_password(self, p: Principal, password: str) -> dict[str, Any]:
        """设置/重置控制台访问密码;写入 [access].password_hash(加盐 PBKDF2)。需要 owner 身份。"""
        self._owner(p, "设置控制台访问密码")
        text = str(password or "")
        if len(text) < 6:
            raise InvalidInput("控制台密码至少 6 个字符")
        if len(text) > 200:
            raise InvalidInput("控制台密码不能超过 200 个字符")
        self._patch(p, "set_access_password", {"access.password_hash": hash_password(text)})
        self.store.add_admin_log(p.name, "set_access_password", "updated")
        return {"ok": True, "password_set": True}

    def set_summarize_rules(
        self,
        p: Principal,
        vocabulary: list[str] | None = None,
        focus: str | None = None,
        ignore: str | None = None,
        window_gap_minutes: int | None = None,
        settle_minutes: int | None = None,
        interval_minutes: int | None = None,
        *, reorganize_history: bool = False,
    ) -> dict[str, Any]:
        self._admin(p)
        changes: dict[str, Any] = {}
        if vocabulary is not None:
            try:
                changes["summarize.vocabulary"] = list(summary_vocabulary(vocabulary))
            except ValueError as err:
                raise InvalidInput(str(err)) from None
        if focus is not None:
            text = str(focus).strip()
            if len(text) > 500:
                raise InvalidInput("focus 不能超过 500 个字符")
            changes["summarize.focus"] = text
        if ignore is not None:
            text = str(ignore).strip()
            if len(text) > 500:
                raise InvalidInput("ignore 不能超过 500 个字符")
            changes["summarize.ignore"] = text
        if window_gap_minutes is not None:
            changes["summarize.window_gap_minutes"] = _int_in(window_gap_minutes, 5, 120, "分段静默间隔(分钟)")
        if settle_minutes is not None:
            changes["summarize.settle_minutes"] = _int_in(settle_minutes, 1, 30, "静默收束时间(分钟)")
        if interval_minutes is not None:
            changes["summarize.interval_minutes"] = _int_in(interval_minutes, 1, 1440, "后台整理检查周期(分钟)")
        if not changes:
            raise InvalidInput("没有要修改的项")
        result = self._patch(p, "set_summarize_rules", changes, _detail(changes))
        if reorganize_history:
            self.rt.summarizer.queue_rule_history({"summary"})
        return result

    # ---- 快照备份 ----

    def list_backups(self, p: Principal) -> dict[str, Any]:
        self._owner(p, "查看数据库备份")
        return {"items": self.store.list_backups(self.rt.cfg.backups_dir)}

    def create_backup(self, p: Principal) -> dict[str, Any]:
        from .timeutil import file_stamp, utcnow

        self._owner(p, "创建数据库备份")
        dest = self.rt.cfg.backups_dir / f"manual-{file_stamp(utcnow())}.sqlite3"
        self.store.backup(dest)
        self.store.add_admin_log(p.name, "create_backup", dest.name)
        return {"ok": True, "name": dest.name, "items": self.store.list_backups(self.rt.cfg.backups_dir)}

    def backup_file(self, p: Principal, name: str) -> Path:
        self._owner(p, "下载数据库备份")
        clean = (name or "").strip()
        if not BACKUP_NAME.match(clean):
            raise InvalidInput("备份文件名无效")
        base = self.rt.cfg.backups_dir.resolve()
        target = (base / clean).resolve()
        if target.parent != base or not target.is_file():
            raise InvalidInput("找不到指定的备份文件")
        return target

    # ---- 本地资料来源、跨源证据关联与主动洞察（M2 / M3 薄委派）----

    def _images_enabled(self) -> bool:
        fn = getattr(self.rt, "images_enabled", None)
        if callable(fn):
            return bool(fn())
        from .features import ImageSelection
        return bool(ImageSelection(self.rt.cfg, self.store)())

    def _insights_enabled(self) -> bool:
        reg = getattr(self.rt, "registry", None)
        if reg is not None and reg.get("insights") is not None:
            return bool(self.rt.enabled("insights"))
        from .features import LiveSelection
        return LiveSelection(self.rt.cfg, self.store).enabled("insights")

    def _make_inputs(self) -> Any:
        from .inputs import Inputs
        return Inputs(self.store, enabled=self._images_enabled)

    def _make_evidence_graph(self) -> Any:
        try:
            from .evidence_graph import EvidenceGraph
        except ImportError:
            return None
        return EvidenceGraph(self.store)

    @staticmethod
    def _make_source_ref(kind: str, item_id: str) -> Any:
        try:
            from .evidence_graph import SourceRef
            return SourceRef(kind, item_id)
        except ImportError:
            return _FallbackSourceRef(kind, item_id)

    def _make_insight_engine(self) -> Any:
        try:
            from .insights import InsightEngine
        except ImportError:
            return None
        try:
            return InsightEngine(self.store, enabled=self._insights_enabled, images_enabled=self._images_enabled)
        except TypeError:
            return InsightEngine(self.store)

    def _agent_token_list(self, p: Principal) -> list[dict[str, Any]]:
        devices = {d.name for d in self.store.list_devices()}
        rows = self.store._query(
            "SELECT id, name, scopes, client, created_by FROM tokens WHERE revoked_at IS NULL ORDER BY id"
        )
        agents: list[dict[str, Any]] = []
        for row in rows:
            scopes = [s for s in str(row["scopes"] or "").split(",") if s]
            client = str(row["client"] or "")
            name = str(row["name"] or "")
            if "owner" in scopes or name in devices or client in {"macos", "windows", "phone", "recorder", "desktop-console"}:
                continue
            if not client and name.startswith("phone") and set(scopes) == {"write"}:
                continue
            if "owner" not in p.scopes and str(row["created_by"] or "") != p.name:
                continue
            agents.append({
                "token_id": int(row["id"]),
                "name": name,
                "client": client,
                "scopes": scopes,
            })
        return agents

    def list_input_roots(self, p: Principal) -> dict[str, Any]:
        """返回音频输入源（items）以及本地资料目录/受管参考库（roots）与可选 Agent 令牌（agents）。"""
        self._admin(p)
        roots_rows = self.store._query(
            "SELECT r.id, r.path, r.enabled, "
            "(SELECT COUNT(*) FROM input_assets a WHERE a.root=r.id AND a.present=1) AS asset_count, "
            "(SELECT COUNT(*) FROM input_events e "
            " JOIN input_versions v ON v.id=e.version "
            " JOIN input_assets a ON a.id=v.asset AND a.current_version=v.id "
            " WHERE a.root=r.id AND a.present=1 "
            " AND NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id)) AS event_count "
            "FROM input_roots r ORDER BY r.rowid DESC"
        )
        grant_rows = self.store._query(
            "SELECT g.root, g.token AS token_id, t.name, g.action "
            "FROM input_grants g JOIN tokens t ON t.id=g.token "
            "WHERE t.revoked_at IS NULL ORDER BY g.root, t.id, g.action"
        )
        grants_by_root: dict[str, dict[int, dict[str, Any]]] = {}
        for g in grant_rows:
            rid = str(g["root"])
            tid = int(g["token_id"])
            entry = grants_by_root.setdefault(rid, {}).setdefault(
                tid, {"token_id": tid, "name": str(g["name"]), "actions": []},
            )
            entry["actions"].append(str(g["action"]))
        order = {"summary": 0, "original": 1}
        roots: list[dict[str, Any]] = []
        for r in roots_rows:
            rid = str(r["id"])
            root_grants = []
            for entry in grants_by_root.get(rid, {}).values():
                entry["actions"] = sorted(entry["actions"], key=lambda act: (order.get(act, 99), act))
                root_grants.append(entry)
            roots.append({
                "id": rid,
                "path": str(r["path"]),
                "enabled": bool(r["enabled"]),
                "source_kind": "managed" if rid.startswith("managed:") else "directory",
                "asset_count": int(r["asset_count"] or 0),
                "event_count": int(r["event_count"] or 0),
                "grants": root_grants,
            })
        return {
            "items": self._inputs(),
            "roots": roots,
            "agents": self._agent_token_list(p),
            "images_enabled": self._images_enabled(),
        }

    def register_input_root(self, p: Principal, path: str) -> dict[str, Any]:
        self._owner(p, "登记本地资料目录")
        raw = (path or "").strip()
        if not raw:
            raise InvalidInput("请提供本地目录路径")
        api = self._make_inputs()
        if self.rt.cfg.features.scenes != ("auto",):
            api.require_enabled()
        try:
            root_id = api.register(Path(raw).expanduser())
        except (OSError, sqlite3.IntegrityError) as exc:
            raise InvalidInput("目录不存在、不可访问或已被登记") from exc
        self.store.add_admin_log(p.name, "register_input_root", f"root={root_id}")
        return {"ok": True, "id": root_id}

    def scan_input_root(self, p: Principal, root_id: str) -> dict[str, Any]:
        self._owner(p, "扫描资料来源")
        rid = (root_id or "").strip()
        if not rid:
            raise InvalidInput("缺少来源 id")
        try:
            result = self._make_inputs().scan(rid)
        except OSError as exc:
            raise InvalidInput(str(exc)) from exc
        self.store.add_admin_log(p.name, "scan_input_root", f"root={rid} files={result.get('files', 0)}")
        return {"ok": True, "id": rid, **result}

    def toggle_input_root(self, p: Principal, root_id: str, enabled: bool) -> dict[str, Any]:
        self._owner(p, "暂停或恢复资料来源")
        rid = (root_id or "").strip()
        if not rid:
            raise InvalidInput("缺少来源 id")
        self._make_inputs().enable(rid, bool(enabled))
        self.store.add_admin_log(p.name, "toggle_input_root", f"root={rid} enabled={bool(enabled)}")
        return {"ok": True, "id": rid, "enabled": bool(enabled)}

    def grant_input_root(self, p: Principal, root_id: str, token_id: int, actions: list[str]) -> dict[str, Any]:
        self._owner(p, "管理资料来源授权")
        rid = (root_id or "").strip()
        if not rid:
            raise InvalidInput("缺少来源 id")
        if not self.store._query("SELECT 1 FROM input_roots WHERE id=?", (rid,)):
            raise InvalidInput("来源不存在")
        tok = self.store._query("SELECT id, scopes FROM tokens WHERE id=? AND revoked_at IS NULL", (token_id,))
        if not tok:
            raise InvalidInput("Agent 令牌不存在或已吊销")
        if "owner" in str(tok[0]["scopes"] or "").split(","):
            raise InvalidInput("不能对 owner 令牌设置来源授权")
        cleaned = [str(a).strip() for a in actions]
        self._make_inputs().grant(rid, int(token_id), cleaned)
        if getattr(self.rt, "mcp_notifier", None) is not None:
            self.rt.mcp_notifier.notify_changed(None)
        order = {"summary": 0, "original": 1}
        normalized = sorted(set(cleaned), key=lambda act: (order.get(act, 99), act))
        self.store.add_admin_log(p.name, "grant_input_root", f"root={rid} token={token_id} actions={','.join(normalized)}")
        return {"ok": True, "root_id": rid, "token_id": int(token_id), "actions": normalized}

    def remove_input_root(self, p: Principal, root_id: str) -> dict[str, Any]:
        self._owner(p, "移除资料来源")
        rid = (root_id or "").strip()
        if not rid:
            raise InvalidInput("缺少来源 id")
        self._make_inputs().remove(rid)
        self.store.add_admin_log(p.name, "remove_input_root", f"root={rid}")
        return {"ok": True, "id": rid}

    def list_input_root_events(self, p: Principal, root_id: str, limit: int = 50) -> dict[str, Any]:
        self._owner(p, "查看资料来源事件")
        rid = (root_id or "").strip()
        if not rid:
            raise InvalidInput("缺少来源 id")
        if not self.store._query("SELECT 1 FROM input_roots WHERE id=?", (rid,)):
            raise InvalidInput("来源不存在")
        lim = max(1, min(int(limit), 100))
        from . import input_dimensions

        with self.store._tx() as c:
            rows = c.execute(
                "SELECT e.id, e.version, e.kind, e.processor, e.occurred_at, e.time_basis, "
                "e.confidence, e.received_at, e.body, a.id AS asset_id, a.path AS relative_path, "
                "v.received_at AS imported_at, t.state AS task_state, t.error AS task_error "
                "FROM input_events e "
                "JOIN input_versions v ON v.id=e.version "
                "JOIN input_assets a ON a.id=v.asset AND a.current_version=v.id "
                "LEFT JOIN input_tasks t ON t.version=v.id AND t.processor=e.processor "
                "WHERE a.root=? AND a.present=1 "
                "AND NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id) "
                "ORDER BY COALESCE(e.occurred_at, e.received_at) DESC, e.id DESC LIMIT ?",
                (rid, lim),
            ).fetchall()
            items: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["confirmed"] = item["kind"] == "confirmation"
                item["needs_confirmation"] = item["kind"] != "confirmation" or item["occurred_at"] is None
                items.append(item)
            input_dimensions.attach(c, items)
            pending_rows = c.execute(
                "SELECT a.id AS asset_id, a.path AS relative_path, v.id AS version, "
                "v.received_at AS imported_at, t.state AS task_state, t.error AS task_error "
                "FROM input_assets a "
                "JOIN input_versions v ON v.id=a.current_version "
                "LEFT JOIN input_tasks t ON t.version=v.id "
                "WHERE a.root=? AND a.present=1 "
                "AND NOT EXISTS(SELECT 1 FROM input_events e WHERE e.version=v.id) "
                "ORDER BY v.received_at DESC LIMIT ?",
                (rid, lim),
            ).fetchall()
            pending_assets = [dict(r) for r in pending_rows]
        return {"root_id": rid, "items": items, "pending_assets": pending_assets}

    def confirm_input_event(
        self, p: Principal, event_id: str, text: str, occurred_at: str | None = None,
    ) -> dict[str, Any]:
        self._owner(p, "确认资料事件")
        eid = (event_id or "").strip()
        if not eid:
            raise InvalidInput("缺少事件 id")
        when = occurred_at.strip() if isinstance(occurred_at, str) and occurred_at.strip() else None
        new_id = self._make_inputs().annotate(eid, text, occurred_at=when)
        self.store.add_admin_log(p.name, "confirm_input_event", f"event={eid} new={new_id}")
        return {"ok": True, "id": new_id, "replaces": eid}

    def list_evidence_links(self, p: Principal, kind: str = "", item_id: str = "") -> dict[str, Any]:
        self._admin(p)
        k = (kind or "").strip()
        iid = (item_id or "").strip()
        if bool(k) != bool(iid):
            raise InvalidInput("请同时提供 kind 和 id")
        graph = self._make_evidence_graph()
        if graph is None:
            return {"items": [], "available": False}
        if k and iid:
            ref = self._make_source_ref(k, iid)
            if "owner" in p.scopes and hasattr(graph, "list_links"):
                items = graph.list_links(ref)
            elif hasattr(graph, "resolve_linked"):
                items = graph.resolve_linked(p, ref, images_enabled=self._images_enabled)
            else:
                items = graph.list_links(ref)
            return {"items": list(items), "available": True}
        if "owner" not in p.scopes:
            raise InvalidInput("请提供 kind 和 id 查询参数")
        if hasattr(graph, "list_all_links"):
            items = graph.list_all_links()
        else:
            items = [dict(r) for r in self.store._query("SELECT * FROM evidence_links ORDER BY created_at DESC LIMIT 100")]
        return {"items": list(items), "available": True}

    def create_evidence_link(
        self,
        p: Principal,
        src_kind: str,
        src_id: str,
        dst_kind: str,
        dst_id: str,
        relation: str = "references",
        note: str = "",
    ) -> dict[str, Any]:
        self._admin(p)
        sk, si = (src_kind or "").strip(), (src_id or "").strip()
        dk, di = (dst_kind or "").strip(), (dst_id or "").strip()
        if not (sk and si and dk and di):
            raise InvalidInput("请填写完整的源节点与目标节点")
        graph = self._make_evidence_graph()
        if graph is None:
            raise InvalidInput("跨源证据关联模块尚未就绪", code="module_unavailable")
        src = self._make_source_ref(sk, si)
        dst = self._make_source_ref(dk, di)
        origin = "user" if "owner" in p.scopes else "agent"
        res = graph.link(
            p, src, dst, relation=(relation or "references").strip() or "references",
            origin=origin, state="confirmed", note=(note or "").strip(),
        )
        self.store.add_admin_log(p.name, "create_evidence_link", f"{sk}:{si}->{dk}:{di}")
        if isinstance(res, dict):
            return {"ok": True, **res}
        return {"ok": True, "id": res}

    def delete_evidence_link(self, p: Principal, link_id: str) -> dict[str, Any]:
        self._admin(p)
        lid = (link_id or "").strip()
        if not lid:
            raise InvalidInput("缺少关联 id")
        graph = self._make_evidence_graph()
        if graph is None:
            raise InvalidInput("跨源证据关联模块尚未就绪", code="module_unavailable")
        res = graph.unlink(p, lid)
        self.store.add_admin_log(p.name, "delete_evidence_link", lid)
        if isinstance(res, dict):
            return {"ok": True, **res}
        return {"ok": True, "deleted": bool(res) if res is not None else True, "id": lid}

    def list_insights(self, p: Principal, entity_id: int | None = None, limit: int = 10, *, offset: int = 0, overview_tz: ZoneInfo | None = None) -> dict[str, Any]:
        self._admin(p)
        lim = max(1, min(int(limit), 50))
        engine = self._make_insight_engine()
        if engine is None or not self._insights_enabled():
            return {"items": [], "available": False}
        if overview_tz is not None:
            analyzer = getattr(self.rt, "proactive_insights", None)
            run_info = analyzer.last_run_info() if analyzer is not None else {"ran_at": None}
            route_info = model_routes.describe(self.rt.cfg).get("insights", {})
            return {
                **engine.get_insights(p, entity_id=entity_id, limit=lim, overview_tz=overview_tz, offset=offset),
                "available": True,
                "last_analyzed_at": run_info.get("ran_at"),
                "interval_hours": 2,
                "model": route_info.get("model") or "",
            }
        res = engine.get_insights(p, entity_id=entity_id, limit=lim)
        if isinstance(res, dict):
            return {**res, "items": list(res.get("items", [])), "available": True}
        return {"items": list(res), "available": True}

    def refresh_insights(self, p: Principal, *, async_mode: bool = False) -> dict[str, Any]:
        from .llm_queue import TaskCancelled

        self._admin(p)
        if not self._insights_enabled():
            raise InvalidInput("主动洞察功能已停用", "feature_disabled")
        analyzer = getattr(self.rt, "proactive_insights", None)
        if analyzer is None:
            raise InvalidInput("主动洞察分析器尚未就绪", code="module_unavailable")

        def _execute(_ctrl) -> dict[str, Any]:
            result = analyzer.run_once(force=True)
            if result.get("skipped") == "no_model":
                raise InvalidInput("请先在模型设置中配置默认模型或值得留意专用模型")
            self.store.add_admin_log(
                p.name, "refresh_insights",
                f"ran={result.get('ran')} generated={result.get('generated', 0)} skipped={result.get('skipped', '')}",
            )
            listing = self.list_insights(p, limit=20, overview_tz=self.rt.cfg.tzinfo())
            return {"ok": True, **result, **listing}

        q = self._queue()
        task = q.submit("insights", "更新值得留意", _execute, conflicts={"insights"}, trigger="manual")
        if task is None:
            raise InvalidInput("整理队列已停止，请稍后重试")
        if async_mode:
            return {"ok": True, "queued": True, "task": task.to_dict(), "queue": q.snapshot()}
        try:
            return q.wait(task)
        except TaskCancelled:
            raise InvalidInput("整理任务已取消", code="cancelled") from None

    def respond_insight(
        self,
        p: Principal,
        insight_id: str,
        action: str,
        reason: str = "",
        suppressed_until: str | None = None,
    ) -> dict[str, Any]:
        self._admin(p)
        iid = (insight_id or "").strip()
        if not iid:
            raise InvalidInput("缺少洞察 id")
        act = (action or "").strip()
        if act not in {"confirm", "dismiss", "complete", "suppress"}:
            raise InvalidInput("action 只能是 confirm、dismiss、complete 或 suppress")
        engine = self._make_insight_engine()
        if engine is None:
            raise InvalidInput("主动洞察引擎尚未就绪", code="module_unavailable")
        kwargs: dict[str, Any] = {"reason": (reason or "").strip()}
        if suppressed_until is not None:
            kwargs["suppressed_until"] = suppressed_until
        res = engine.respond(p, iid, act, **kwargs)
        self.store.add_admin_log(p.name, "respond_insight", f"id={iid} action={act}")
        if isinstance(res, dict):
            return {"ok": True, **res}
        return {"ok": True, "id": iid, "action": act, "result": res}


# ---- 小工具 ----


@dataclass(frozen=True)
class _FallbackSourceRef:
    kind: str
    id: str


def _llm_preset(provider: str) -> Provider:
    try:
        return llm_provider(provider)
    except ValueError as err:
        raise InvalidInput(str(err)) from None


def _asr_preset(provider: str) -> Provider:
    try:
        return asr_provider(provider)
    except ValueError as err:
        raise InvalidInput(str(err)) from None


def _check_url(url: str | None) -> str:
    url = (url or "").strip().rstrip("/")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise InvalidInput("Base URL 应以 http:// 或 https:// 开头")
    return url


def _check_model(model: str | None) -> str:
    model = (model or "").strip()
    if not model or len(model) > 200:
        raise InvalidInput("请选择模型")
    return model


def _int_in(value: Any, low: int, high: int, name: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise InvalidInput(f"{name} 应为整数") from None
    if not low <= number <= high:
        raise InvalidInput(f"{name} 应在 {low} 到 {high} 之间")
    return number


def _detail(changes: dict[str, Any]) -> str:
    return " ".join(f"{k}={v}" for k, v in changes.items())


MAX_VOICE_SAMPLES = 10
MAX_PCM_BYTES = 4 * 1024 * 1024  # 约 2 分钟的 16kHz 单声道


def _check_pcm(pcm: bytes) -> None:
    if not pcm or len(pcm) % 2:
        raise InvalidInput("音频应为 16kHz、16bit 单声道 PCM")
    if len(pcm) > MAX_PCM_BYTES:
        raise InvalidInput("录音太长,请控制在 2 分钟以内")


def _qr_data_uri(text: str) -> str:
    import segno

    buf = io.BytesIO()  # 完整 SVG 文档(带 xmlns);svg_inline 没有命名空间,<img> 显示不出来
    segno.make(text, error="m").save(buf, kind="svg", scale=6, border=2, dark="#000", light="#fff", xmldecl=False)
    return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _parse_sync_policy(sync_policy: Any) -> dict[str, Any]:
    if sync_policy is None:
        return {}
    if not isinstance(sync_policy, dict):
        raise InvalidInput("sync_policy 应为对象")
    out: dict[str, Any] = {}
    days = sync_policy.get("history_backfill_days")
    if days is not None:
        if type(days) is not int or not 1 <= days <= MAX_HISTORY_BACKFILL_DAYS:
            raise InvalidInput(f"history_backfill_days 应为 1 到 {MAX_HISTORY_BACKFILL_DAYS} 之间的整数")
        out["history_backfill_days"] = days
    for key in ("sync_on_turn", "sync_scheduled", "sync_profile_auto"):
        if key in sync_policy and sync_policy[key] is not None:
            val = sync_policy[key]
            if not isinstance(val, bool):
                raise InvalidInput(f"{key} 应为 true 或 false")
            out[key] = val
    if "schedule_times" in sync_policy and sync_policy["schedule_times"] is not None:
        raw_times = sync_policy["schedule_times"]
        if not isinstance(raw_times, list):
            raise InvalidInput("schedule_times 应为时间字符串列表")
        cleaned: list[str] = []
        for item in raw_times[:12]:
            if not isinstance(item, str):
                raise InvalidInput("schedule_times 的每项应为 HH:MM 字符串")
            m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", item)
            if not m:
                raise InvalidInput(f"定时时间格式应为 HH:MM,收到: {item}")
            hh, mm = int(m.group(1)), int(m.group(2))
            if not (0 <= hh <= 23 and 0 <= mm <= 59):
                raise InvalidInput(f"定时时间超出范围: {item}")
            norm = f"{hh:02d}:{mm:02d}"
            if norm not in cleaned:
                cleaned.append(norm)
        out["schedule_times"] = cleaned
    return out


def _parse_custom_prompt(custom_prompt: Any) -> dict[str, str]:
    if custom_prompt is None:
        return {}
    if not isinstance(custom_prompt, dict):
        raise InvalidInput("custom_prompt 应为对象")
    out: dict[str, str] = {}
    for lang, key in (("zh", "custom_prompt_zh"), ("en", "custom_prompt_en")):
        if lang in custom_prompt:
            val = custom_prompt[lang]
            if val is None:
                out[key] = ""
            elif isinstance(val, str):
                out[key] = val.strip()[:4000]
            else:
                raise InvalidInput(f"custom_prompt.{lang} 应为字符串")
    return out


def _restore(path: Path, old_text: str | None) -> None:
    if old_text is None:
        path.unlink(missing_ok=True)
    else:
        _atomic_write(path, old_text, mode=None)
