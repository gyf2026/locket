"""配置加载:TOML 文件加环境变量,环境变量优先。

密钥不进配置文件,配置里只写环境变量的名称,调用时再读取。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import time
import tomllib
from dataclasses import dataclass, field, replace
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .features import Selection
from .asr_models import SENSEVOICE, SENSEVOICE_LANGUAGES, model_label, model_supports_language
from .memory_rules import DEFAULT_MEMORY_RULES, rule_overrides
from .context_rules import DEFAULT_CONTEXT_RULES, rule_overrides as context_rule_overrides
from .overlap import MergeConfig
from .providers import ASR_PROVIDERS, infer_provider

ENV_PREFIX = "LOCKET_"
ESP32_CACHE_MAX_MINUTES = 360

DEFAULT_SPEAKER_MODEL_URL = (
    "https://hf-mirror.com/csukuangfj/speaker-embedding-models/resolve/main/"
    "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
)
DEFAULT_SEGMENTATION_MODEL_URL = (
    "https://hf-mirror.com/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/main/model.onnx"
)

_ENDPOINT_DEFAULTS: dict[str, Any] = {
    "provider": "",
    "base_url": "",
    "model": "",
    "api_key_env": "",
    "consent": False,
    "context_window": 0,
    "output_tokens": 0,
}

DEFAULTS: dict[str, Any] = {
    "data_dir": "data",
    "timezone": "",
    "features": {"scenes": ["auto"], "enabled": [], "disabled": [], "narrators": [], "insights": True},
    "routes": {task: {**_ENDPOINT_DEFAULTS, "fallback": dict(_ENDPOINT_DEFAULTS)}
               for task in ("ask", "summary", "organize", "dimensions", "insights")},
    "server": {"host": "127.0.0.1", "port": 8765},
    "sources": {
        "mic": {"enabled": False, "auto_start": False, "device": ""},
        "network": {"enabled": True},
        "merge": {"enabled": True, "min_similarity": 0.6},  # 多个来源听到同一段话时合并成一份(需求 27)
    },
    "asr": {
        "provider": "local",
        "model": "",  # 默认不自动下载本地语音模型，由用户在控制台按需选择 SenseVoice 或 Whisper 后下载
        "language": "",
        "models_dir": "",
        "mirror": "",  # 模型下载源:auto = 按需测速选择, 空 = 自动(或 HF_ENDPOINT), https://hf-mirror.com = 国内镜像
        "cloud": {"provider": "", "base_url": "", "model": "", "api_key_env": "", "consent": False},
    },
    "llm": {**_ENDPOINT_DEFAULTS, "consented": [], "fallback": dict(_ENDPOINT_DEFAULTS)},
    "speaker": {
        "enabled": True,
        "threshold": 0.7,
        "source_thresholds": {"xiaozhi": 0.55, "esp32-": 0.55},
        "model_url": DEFAULT_SPEAKER_MODEL_URL,
        "segmentation_model_url": DEFAULT_SEGMENTATION_MODEL_URL,
    },
    "tts": {
        "provider": "local",
        "model_url": "https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/vits-melo-tts-zh_en.tar.bz2",
        "speed": 1.0,
        "cloud": {"base_url": "", "model": "", "voice": "", "api_key_env": "", "consent": False},
    },
    "xiaozhi": {"enabled": True, "wake_words": ["小智"], "websocket_url": "", "cache_minutes": 180},
    "summarize": {"interval_minutes": 10, "settle_minutes": 3, "vocabulary": [], "focus": "", "ignore": "", "window_gap_minutes": 15,
                  "model_rules": "{}", "repository_rules": "{}", "context_rules": "{}", "context_repository": "{}"},
    "access": {"public_url": "", "docker_lan_url": "", "require_token": False, "password_hash": ""},
    "retention": {"audio_hours": 24},
    "search": {"semantic": True, "min_score": 0.35, "model_dir": ""},  # 语义检索:本地向量模型,和关键词检索合并(需求 23)
    "updates": {"check_enabled": True, "repo": "gyf2026/locket-memory", "mirror": ""},
}

LOCAL_HOSTNAMES = {"localhost", "host.docker.internal"}


class ConsentRequired(Exception):
    """启用了云端服务,但用户没有在配置里确认隐私风险。"""


@dataclass(frozen=True)
class Endpoint:
    """OpenAI 兼容的 HTTP 端点。"""

    base_url: str
    model: str
    api_key_env: str
    consent: bool
    provider: str = ""  # 预设 id,见 providers.py;空 = 自定义

    context_window: int = field(default=0, kw_only=True)
    output_tokens: int = field(default=0, kw_only=True)
    fallback: Endpoint | None = field(default=None, kw_only=True)

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model)

    @property
    def is_local(self) -> bool:
        return is_local_url(self.base_url)

    @property
    def host(self) -> str:
        return urlparse(self.base_url).hostname or ""

    def api_key(self) -> str | None:
        """从环境变量读取密钥。不缓存,不出现在 repr 中。"""
        if not self.api_key_env:
            return None
        return os.environ.get(self.api_key_env) or None


@dataclass(frozen=True)
class ServerConfig:
    host: str
    port: int


@dataclass(frozen=True)
class MicConfig:
    enabled: bool
    device: str
    auto_start: bool = False


@dataclass(frozen=True)
class ASRConfig:
    provider: str
    model: str
    language: str
    models_dir: str
    cloud: Endpoint
    mirror: str = ""


@dataclass(frozen=True)
class SpeakerConfig:
    enabled: bool
    threshold: float
    model_url: str
    source_thresholds: dict[str, float] = field(default_factory=dict)
    segmentation_model_url: str = DEFAULT_SEGMENTATION_MODEL_URL


@dataclass(frozen=True)
class TTSConfig:
    provider: str
    model_url: str
    speed: float
    cloud: Endpoint
    voice: str


@dataclass(frozen=True)
class XiaozhiConfig:
    enabled: bool
    wake_words: tuple[str, ...]
    websocket_url: str
    cache_minutes: int


@dataclass(frozen=True)
class SearchConfig:
    semantic: bool = True
    min_score: float = 0.35
    model_dir: str = ""


@dataclass(frozen=True)
class UpdateConfig:
    check_enabled: bool = True
    repo: str = "gyf2026/locket-memory"
    mirror: str = ""


@dataclass(frozen=True)
class LLMConfig(Endpoint):
    consented: tuple[str, ...] = ()  # 用户确认过隐私风险的服务商 id

    @property
    def enabled(self) -> bool:
        return self.configured


@dataclass(frozen=True)
class Config:
    data_dir: Path
    timezone: str
    server: ServerConfig
    mic: MicConfig
    network_enabled: bool
    asr: ASRConfig
    llm: LLMConfig
    speaker: SpeakerConfig
    tts: TTSConfig
    xiaozhi: XiaozhiConfig
    summarize_interval_minutes: int
    audio_hours: int
    public_url: str = ""  # 其他隧道的公网地址,只用于生成链接
    docker_lan_url: str = ""
    require_access_token: bool = False
    config_path: Path | None = field(default=None)
    summary_vocabulary: tuple[str, ...] = ()
    summary_focus: str = ""
    summary_ignore: str = ""
    summary_gap_minutes: int = 15
    summary_settle_minutes: int = 3
    memory_rules: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_MEMORY_RULES))
    memory_repository: dict[str, str] = field(default_factory=dict)
    custom_memory_rules: dict[str, str] = field(default_factory=dict)
    context_repository: dict[str, str] = field(default_factory=dict)
    context_rule_overrides: dict[str, str] = field(default_factory=dict)  # WP2 上下文整理规则的用户覆盖
    password_hash: str = ""  # WP10(a) 控制台访问密码(加盐 PBKDF2),空 = 尚未设置(允许本机初始化)
    search: SearchConfig = field(default_factory=SearchConfig)
    merge: MergeConfig = field(default_factory=MergeConfig)
    updates: UpdateConfig = field(default_factory=UpdateConfig)
    features: Selection = field(default_factory=Selection)
    routes: dict[str, Endpoint] = field(default_factory=dict)

    @property
    def project_guidance(self) -> str:
        return (DEFAULT_CONTEXT_RULES | self.context_repository | self.context_rule_overrides)["project_guidance"]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "locket.sqlite3"

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"

    @property
    def models_dir(self) -> Path:
        return Path(self.asr.models_dir).resolve() if self.asr.models_dir else self.data_dir / "models"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    def tzinfo(self) -> tzinfo:
        """用户时区。未配置时用系统时区。"""
        if self.timezone:
            return ZoneInfo(self.timezone)
        local = datetime.now().astimezone().tzinfo
        assert local is not None
        return local


def is_local_url(url: str) -> bool:
    """主机是回环、私有网段、mDNS 名称或 Docker 宿主机时视为本地。"""
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    if host in LOCAL_HOSTNAMES or host.endswith(".local"):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return addr.is_loopback or addr.is_private or addr.is_link_local


def in_container() -> bool:
    return os.environ.get("LOCKET_IN_CONTAINER") == "1" or Path("/.dockerenv").exists()


def load_config(path: Path | None = None) -> Config:
    """path 为空时按查找顺序找配置文件;给出时使用它(文件不存在则用默认值)。"""
    path = path or _find_config_file()
    load_env_file(_find_env_file(path))
    raw = _read_toml(path) if path and path.is_file() else {}
    merged = _merge(DEFAULTS, raw, prefix="")
    _apply_env(merged, path=[])
    return _build(merged, path)


def _find_config_file() -> Path | None:
    explicit = os.environ.get("LOCKET_CONFIG")
    if explicit:
        return Path(explicit)
    data_dir = Path(os.environ.get("LOCKET_DATA_DIR", DEFAULTS["data_dir"]))
    for candidate in (data_dir / "locket.toml", Path("locket.toml")):
        if candidate.is_file():
            return candidate
    return None


def _find_env_file(config_path: Path | None) -> Path | None:
    explicit = os.environ.get("LOCKET_ENV_FILE")
    if explicit:
        return Path(explicit)
    candidates = ([config_path.parent / ".env"] if config_path else []) + [Path(".env")]
    return next((c for c in candidates if c.is_file()), None)


def load_env_file(path: Path | None) -> None:
    """把 .env 中的 KEY=VALUE 放进环境变量。已存在的环境变量优先,不覆盖。"""
    if path is None or not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip().removeprefix("export ").strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _read_toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _merge(defaults: dict[str, Any], given: dict[str, Any], prefix: str) -> dict[str, Any]:
    """按默认值的结构合并,拒绝未知的键,避免拼写错误被静默忽略。"""
    unknown = set(given) - set(defaults)
    if unknown:
        names = ", ".join(sorted(prefix + k for k in unknown))
        raise ValueError(f"配置中有未知的项: {names}")
    result: dict[str, Any] = {}
    for key, default in defaults.items():
        value = given.get(key, default)
        if isinstance(default, dict):
            result[key] = _merge(default, value if isinstance(value, dict) else {}, f"{prefix}{key}.")
        else:
            result[key] = value
    return result


def _apply_env(node: dict[str, Any], path: list[str]) -> None:
    for key, value in node.items():
        if isinstance(value, dict):
            _apply_env(value, path + [key])
            continue
        env_name = ENV_PREFIX + "_".join(path + [key]).upper()
        if env_name in os.environ:
            node[key] = _coerce(os.environ[env_name], _default_type(path + [key]), env_name)


def _default_type(path: list[str]) -> type:
    node: Any = DEFAULTS
    for key in path:
        node = node[key]
    return type(node)


def _coerce(text: str, kind: type, name: str) -> Any:
    if kind is bool:
        lowered = text.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off", ""}:
            return False
        raise ValueError(f"{name} 应为布尔值")
    if kind is int:
        return int(text)
    if kind is float:
        return float(text)
    if kind is list:
        return [part.strip() for part in text.split(",") if part.strip()]
    return text


def _build(m: dict[str, Any], path: Path | None) -> Config:
    asr, llm = m["asr"], m["llm"]
    cache_minutes = m["xiaozhi"]["cache_minutes"]
    if type(cache_minutes) is not int or not 1 <= cache_minutes <= ESP32_CACHE_MAX_MINUTES:
        raise ValueError(f"ESP32 离线缓存时长应为 1 到 {ESP32_CACHE_MAX_MINUTES} 分钟的整数")
    if asr["provider"] not in {"local", "cloud"}:
        raise ValueError("asr.provider 只能是 local 或 cloud")
    model, language = str(asr["model"]), str(asr["language"])
    if model and not model_supports_language(model, language):
        model = "small"  # 保留已有配置中当前模型不支持的指定语言。
    repository = rule_overrides(json.loads(m["summarize"]["repository_rules"]))
    cfg = Config(
        data_dir=Path(m["data_dir"]).resolve(),
        timezone=str(m["timezone"]),
        server=ServerConfig(host=str(m["server"]["host"]), port=int(m["server"]["port"])),
        mic=MicConfig(
            enabled=bool(m["sources"]["mic"]["enabled"]),
            device=str(m["sources"]["mic"]["device"]),
            auto_start=bool(m["sources"]["mic"]["auto_start"]),
        ),
        network_enabled=bool(m["sources"]["network"]["enabled"]),
        asr=ASRConfig(
            provider=asr["provider"],
            model=model,
            language=language,
            models_dir=str(asr["models_dir"]),
            cloud=_endpoint(asr["cloud"], ASR_PROVIDERS),
            mirror=str(asr["mirror"]).strip().rstrip("/"),
        ),
        llm=_build_llm(llm),
        speaker=SpeakerConfig(
            enabled=bool(m["speaker"]["enabled"]),
            threshold=float(m["speaker"]["threshold"]),
            source_thresholds={str(k): float(v) for k, v in m["speaker"].get("source_thresholds", {}).items()},
            model_url=str(m["speaker"]["model_url"]),
            segmentation_model_url=str(
                m["speaker"].get("segmentation_model_url", DEFAULT_SEGMENTATION_MODEL_URL)
            ),
        ),
        tts=_build_tts(m["tts"]),
        xiaozhi=XiaozhiConfig(
            enabled=bool(m["xiaozhi"]["enabled"]),
            wake_words=tuple(str(w).strip() for w in m["xiaozhi"]["wake_words"] if str(w).strip()),
            websocket_url=str(m["xiaozhi"]["websocket_url"]),
            cache_minutes=cache_minutes,
        ),
        summarize_interval_minutes=int(m["summarize"]["interval_minutes"]),
        audio_hours=int(m["retention"]["audio_hours"]),
        public_url=public_https_origin(str(m["access"]["public_url"])),
        docker_lan_url=_docker_lan_url(str(m["access"]["docker_lan_url"])),
        require_access_token=bool(m["access"]["require_token"]),
        config_path=path,
        summary_vocabulary=summary_vocabulary(m["summarize"]["vocabulary"]),
        summary_focus=_summary_rule_text(m["summarize"].get("focus", ""), "summarize.focus"),
        summary_ignore=_summary_rule_text(m["summarize"].get("ignore", ""), "summarize.ignore"),
        memory_repository=repository,
        memory_rules=DEFAULT_MEMORY_RULES | repository
        | rule_overrides(json.loads(m["summarize"]["model_rules"])),
        custom_memory_rules=rule_overrides(json.loads(m["summarize"]["model_rules"])),
        context_repository=context_rule_overrides(json.loads(m["summarize"]["context_repository"])),
        context_rule_overrides=context_rule_overrides(json.loads(m["summarize"].get("context_rules") or "{}")),
        password_hash=str(m["access"].get("password_hash") or ""),
        summary_gap_minutes=_summary_gap_minutes(m["summarize"].get("window_gap_minutes", 15)),
        summary_settle_minutes=_summary_settle_minutes(m["summarize"].get("settle_minutes", 3)),
        search=_build_search(m["search"]),
        merge=MergeConfig(
            enabled=bool(m["sources"]["merge"]["enabled"]), min_similarity=float(m["sources"]["merge"]["min_similarity"])
        ),
        features=Selection.parse(m["features"]),
        routes={
            task: _endpoint(primary_raw, {}, fallback=(_endpoint(fb_raw, {}) if any(fb_raw.values()) else None))
            for task, raw in m["routes"].items()
            for fb_raw in (raw.get("fallback") or {},)
            for primary_raw in ({k: v for k, v in raw.items() if k != "fallback"},)
            if any(primary_raw.values()) or any(fb_raw.values())
        },
        updates=UpdateConfig(
            check_enabled=bool(m["updates"]["check_enabled"]),
            repo=str(m["updates"]["repo"]).strip() or "gyf2026/locket-memory",
            mirror=str(m["updates"]["mirror"]).strip().rstrip("/"),
        ),
    )
    # Older configurations allowed disabling speaker processing during transcription.
    if not cfg.speaker.enabled and "transcription" in cfg.features.resolve(cfg):
        cfg = replace(cfg, speaker=replace(cfg.speaker, enabled=True))
    return cfg


def summary_vocabulary(values: Any) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)) or len(values) > 200 or any(
        not isinstance(item, str) or len(item) > 40 or any(ord(char) < 32 for char in item)
        for item in values
    ):
        raise ValueError("纠错词表最多 200 项，每项为不超过 40 字的单行文字")
    return tuple(dict.fromkeys(item.strip() for item in values if item.strip()))


def _summary_rule_text(value: Any, name: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} 必须是字符串")
    text = value.strip()
    if len(text) > 500:
        raise ValueError(f"{name} 不能超过 500 个字符")
    return text


def _summary_gap_minutes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            gap = int(value)
        except (TypeError, ValueError) as err:
            raise ValueError("summarize.window_gap_minutes 必须是整数") from err
    else:
        gap = value
    if not 5 <= gap <= 120:
        raise ValueError("summarize.window_gap_minutes 应在 5 到 120 分钟之间")
    return gap


def _summary_settle_minutes(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            settle = int(value)
        except (TypeError, ValueError) as err:
            raise ValueError("summarize.settle_minutes 必须是整数") from err
    else:
        settle = value
    if not 1 <= settle <= 30:
        raise ValueError("summarize.settle_minutes 应在 1 到 30 分钟之间")
    return settle


def _build_search(s: dict[str, Any]) -> SearchConfig:
    score = float(s["min_score"])
    if not 0 < score < 1:
        raise ValueError("search.min_score 应在 0 到 1 之间")
    return SearchConfig(semantic=bool(s["semantic"]), min_score=score, model_dir=str(s.get("model_dir", "")))


def _docker_lan_url(value: str) -> str:
    url = value.strip()
    if not url:
        return ""
    message = "Docker 宿主机地址必须是可供局域网设备访问的 HTTP 地址，例如 http://192.168.1.20:8765"
    try:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port
        if (
            parsed.scheme != "http" or not host or parsed.username is not None
            or parsed.path not in ("", "/") or any(char.isspace() or char in "\\;?#" for char in url)
            or port == 0 or parsed.netloc.endswith(":")
        ):
            raise ValueError(message)
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            name = host.rstrip(".")
            if (
                name in LOCAL_HOSTNAMES or name.endswith(".localhost") or name.rsplit(".", 1)[-1].isdigit() or len(name) > 253
                or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in name.split("."))
            ):
                raise ValueError(message) from None
        else:
            if address.is_loopback or address.is_unspecified or address.is_multicast:
                raise ValueError(message)
    except ValueError:
        raise ValueError(message) from None
    return f"http://{parsed.netloc.lower()}"


def public_https_origin(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    message = "公网地址必须为 HTTPS 源地址，例如 https://locket.example.com，可指定端口"
    try:
        parsed = urlparse(url)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.path not in {"", "/"} or parsed.params
            or "?" in url or "#" in url or "\\" in url or any(ch.isspace() for ch in url)
        ):
            raise ValueError(message)
        parsed.port  # urlparse validates the port only on access.
    except ValueError:
        raise ValueError(message) from None
    return f"https://{parsed.netloc.lower()}"


def _endpoint(raw: dict[str, Any], presets: dict[str, Any], *, fallback: Endpoint | None = None) -> Endpoint:
    values = dict(raw)
    if presets:
        values["provider"] = str(values.get("provider") or infer_provider(str(values["base_url"]), presets))
    else:
        values["provider"] = str(values.get("provider") or infer_provider(str(values["base_url"])))
    if fallback is not None:
        return Endpoint(**values, fallback=fallback)
    return Endpoint(**values)


def _build_llm(raw: dict[str, Any]) -> LLMConfig:
    values = dict(raw)
    consented = tuple(str(c) for c in values.pop("consented"))
    fb_raw = values.pop("fallback", None)
    fb = _endpoint(fb_raw, {}) if isinstance(fb_raw, dict) and any(fb_raw.values()) else None
    values["provider"] = str(values["provider"] or infer_provider(str(values["base_url"])))
    return LLMConfig(**values, consented=consented, fallback=fb)


def _build_tts(t: dict[str, Any]) -> TTSConfig:
    if t["provider"] not in {"local", "cloud"}:
        raise ValueError("tts.provider 只能是 local 或 cloud")
    cloud = dict(t["cloud"])
    voice = str(cloud.pop("voice"))
    return TTSConfig(str(t["provider"]), str(t["model_url"]), float(t["speed"]), Endpoint(**cloud), voice)


def check_consent(cfg: Config) -> None:
    """云端服务未经用户确认时拒绝启动。"""
    if cfg.asr.provider == "cloud":
        ep = cfg.asr.cloud
        if not ep.configured:
            raise ValueError("asr.provider = cloud,但 [asr.cloud] 的 base_url 或 model 未配置")
        if not ep.is_local and not ep.consent:
            raise ConsentRequired(
                f"云端 ASR 会把录音发送到 {ep.host}。确认接受这一隐私风险后,"
                "在配置的 [asr.cloud] 中写入 consent = true。"
            )
    if cfg.tts.provider == "cloud":
        ep = cfg.tts.cloud
        if not ep.configured:
            raise ValueError("tts.provider = cloud,但 [tts.cloud] 的 base_url 或 model 未配置")
        if not ep.is_local and not ep.consent:
            raise ConsentRequired(
                f"云端 TTS 会把 Agent 的回答文本(可能包含你的记忆内容)发送到 {ep.host}。确认接受这一隐私风险后,"
                "在配置的 [tts.cloud] 中写入 consent = true。"
            )
    for endpoint in [cfg.llm, *cfg.routes.values()]:
        if any(type(n) is not int or n < 0 for n in (endpoint.context_window, endpoint.output_tokens)):
            raise ValueError("context_window 和 output_tokens 应为非负整数")
        if endpoint.fallback is not None:
            if any(type(n) is not int or n < 0 for n in (endpoint.fallback.context_window, endpoint.fallback.output_tokens)):
                raise ValueError("context_window 和 output_tokens 应为非负整数")
    for task, route in cfg.routes.items():
        if (not all(isinstance(value, str) for value in (route.base_url, route.model, route.api_key_env))
                or not route.configured or type(route.consent) is not bool
                or urlparse(route.base_url).scheme not in ("http", "https") or not route.host):
            raise ValueError(f"routes.{task} 需要完整的 base_url、model 和布尔授权")
        if not route.is_local and not route.consent:
            raise ConsentRequired(f"任务 {task} 将向 {route.host} 发送文本，需要单独确认 consent")
        if route.fallback is not None:
            fb = route.fallback
            if (not all(isinstance(value, str) for value in (fb.base_url, fb.model, fb.api_key_env))
                    or not fb.configured or type(fb.consent) is not bool
                    or urlparse(fb.base_url).scheme not in ("http", "https") or not fb.host):
                raise ValueError(f"routes.{task}.fallback 需要完整的 base_url、model 和布尔授权")
            if not fb.is_local and not fb.consent:
                raise ConsentRequired(f"任务 {task} 的备用模型将向 {fb.host} 发送文本，需要单独确认 consent")
    if cfg.llm.enabled and not cfg.llm.is_local and not cfg.llm.consent:
        raise ConsentRequired(
            f"云端 LLM 会把转写文本、摘要和画像发送到 {cfg.llm.host}。确认接受这一隐私风险后,"
            "在配置的 [llm] 中写入 consent = true。"
        )
    if cfg.llm.fallback is not None:
        fb = cfg.llm.fallback
        if (not all(isinstance(value, str) for value in (fb.base_url, fb.model, fb.api_key_env))
                or not fb.configured or type(fb.consent) is not bool
                or urlparse(fb.base_url).scheme not in ("http", "https") or not fb.host):
            raise ValueError("llm.fallback 需要完整的 base_url、model 和布尔授权")
        if not fb.is_local and not fb.consent:
            raise ConsentRequired(
                f"备用 LLM 会把转写文本、摘要和画像发送到 {fb.host}。确认接受这一隐私风险后,"
                "在配置的 [llm.fallback] 中写入 consent = true。"
            )


def describe_privacy(cfg: Config) -> list[str]:
    """启动时显示的本地/云端说明,不含密钥。"""
    from .i18n import tr

    if cfg.asr.provider == "local":
        if not cfg.asr.model:
            asr = tr("ASR: 未启用 (按需选择本地或云端模型)", "ASR: not set up (choose a local or cloud model when needed)")
        else:
            model = model_label(cfg.asr.model)
            asr = tr(f"ASR: 本地 ({model})", f"ASR: local ({model})")
    elif cfg.asr.cloud.is_local:
        asr = tr(f"ASR: 本地网络服务 {cfg.asr.cloud.host}", f"ASR: local network service {cfg.asr.cloud.host}")
    else:
        asr = tr(f"ASR: 云端 {cfg.asr.cloud.host} (录音会发送到该服务商)", f"ASR: cloud {cfg.asr.cloud.host} (audio is sent to this provider)")
    if not cfg.llm.enabled:
        llm = tr("LLM: 未启用 (不做总结,转写仍可检索)", "LLM: not set up (no summaries; transcripts are still searchable)")
    elif cfg.llm.is_local:
        llm = tr(f"LLM: 本地 {cfg.llm.host} ({cfg.llm.model})", f"LLM: local {cfg.llm.host} ({cfg.llm.model})")
    else:
        llm = tr(f"LLM: 云端 {cfg.llm.host} ({cfg.llm.model},转写文本会发送到该服务商)",
                 f"LLM: cloud {cfg.llm.host} ({cfg.llm.model}; transcripts are sent to this provider)")
    if cfg.llm.enabled and cfg.llm.fallback is not None:
        fb = cfg.llm.fallback
        fb_scope = tr("本地", "local") if fb.is_local else tr("云端", "cloud")
        llm += tr(f"；备用: {fb_scope} {fb.host} ({fb.model})", f"; fallback: {fb_scope} {fb.host} ({fb.model})")
    if not cfg.features.narrators:
        tts = tr("TTS: 未启用终端播报", "TTS: terminal narration off")
    elif cfg.tts.provider == "local":
        tts = tr("TTS: 本地 (sherpa-onnx MeloTTS)", "TTS: local (sherpa-onnx MeloTTS)")
    elif cfg.tts.cloud.is_local:
        tts = tr(f"TTS: 本地网络服务 {cfg.tts.cloud.host}", f"TTS: local network service {cfg.tts.cloud.host}")
    else:
        tts = tr(f"TTS: 云端 {cfg.tts.cloud.host} (回答文本会发送到该服务商)", f"TTS: cloud {cfg.tts.cloud.host} (answer text is sent to this provider)")
    routes = []
    for task, ep in cfg.routes.items():
        line = f"{task} · {ep.host} / {ep.model} · " + (tr("本地", "local") if ep.is_local else tr("云端文本处理", "cloud text processing"))
        if ep.fallback is not None and ep.fallback.configured:
            fb_scope = tr("本地", "local") if ep.fallback.is_local else tr("云端", "cloud")
            line += tr(f"；备用: {fb_scope} {ep.fallback.host} ({ep.fallback.model})", f"; fallback: {fb_scope} {ep.fallback.host} ({ep.fallback.model})")
        routes.append(line)
    return [asr, llm, tts, *routes]


# ---- WP10(a) 控制台访问密码与会话(仅标准库:hashlib / hmac / secrets) ----

PBKDF2_ALGO = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 120_000
SESSION_COOKIE = "locket_session"
SESSION_TTL_S = 7 * 24 * 3600


def hash_password(password: str) -> str:
    """用 PBKDF2-HMAC-SHA256 加随机盐生成密码哈希,格式 pbkdf2_sha256$iterations$salt_hex$hash_hex。"""
    if not isinstance(password, str) or not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{PBKDF2_ALGO}${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验密码与 hash_password 生成的哈希;格式不对或为空一律返回 False。"""
    if not password or not stored or not isinstance(stored, str):
        return False
    try:
        algo, iterations, salt_hex, hash_hex = stored.split("$")
        if algo != PBKDF2_ALGO:
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
        return hmac.compare_digest(digest.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def _session_secret(password_hash: str) -> bytes:
    """会话签名密钥:由当前密码哈希派生。改密码即自动让旧会话失效。"""
    return hashlib.sha256(("locket-session:" + password_hash).encode("utf-8")).digest()


def make_session(password_hash: str, ttl_seconds: int = SESSION_TTL_S) -> str:
    """签发签名会话串:base64url(payload).hmac_hex。payload 含 exp。"""
    if not password_hash:
        raise ValueError("尚未设置控制台密码")
    payload = json.dumps(
        {"sub": "owner", "iat": int(time.time()), "exp": int(time.time()) + int(ttl_seconds)},
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    body = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(_session_secret(password_hash), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def verify_session(token: str, password_hash: str) -> bool:
    """校验会话串签名与过期时间。"""
    if not token or not password_hash or "." not in token:
        return False
    body, _, sig = token.rpartition(".")
    try:
        raw_body = body.encode("ascii")
        expected = hmac.new(_session_secret(password_hash), raw_body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return False
        padded = body + "=" * (-len(body) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        return int(data.get("exp", 0)) > int(time.time())
    except (ValueError, TypeError, UnicodeEncodeError):
        return False
