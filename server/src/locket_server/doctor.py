"""Locket 运行环境体检：一次性按需诊断服务、存储、音频、模型、网络与配置健康状态。"""

from __future__ import annotations

import os
import shutil
import socket
import stat
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import asr_models, embed, sources
from .config import DEFAULTS, Config, _apply_env, _build, _merge, in_container
from .llm import LLMError, OpenAICompatClient
from .network import Tailscale, find_tailscale
from .providers import LLM_PROVIDERS
from .settings import config_target, env_target
from .status import build_status, storage_check
from .store import Store
from .timeutil import to_iso, utcnow

PortProbe = Callable[[str, int], bool]
DeviceLister = Callable[[], list[dict[str, Any]]]
LLMProbe = Callable[[Config], list[str]]
TailscaleFinder = Callable[[], str | None]


def _check(
    check_id: str,
    name: str,
    status: str,
    summary: str,
    *,
    detail: str = "",
    action: str = "",
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "name": name,
        "status": status,
        "summary": summary,
        "detail": detail,
        "action": action,
        "meta": meta or {},
    }


def _default_port_in_use(host: str, port: int) -> bool:
    target = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.25)
            return sock.connect_ex((target, port)) == 0
    except OSError:
        return False


def _default_llm_probe(cfg: Config) -> list[str]:
    client = OpenAICompatClient(cfg.llm.base_url, cfg.llm.model, api_key=cfg.llm.api_key, timeout_s=3.0)
    return client.list_models()


BACKLOG_WARN = 20


def _check_server(status: dict[str, Any], port_probe: PortProbe, cfg: Config) -> dict[str, Any]:
    serve = status["serve"]
    if serve["running"] and status["pipeline"].get("alive") is False and not status["pipeline"].get("idle"):
        return _check(
            "server", "服务与端口", "error", "服务仍在运行，但转写工作线程已停止。请重启服务。",
            action="console:overview", meta={"running": True, "pipeline_alive": False},
        )
    if serve["running"]:
        listen = serve.get("listen") or f"{cfg.server.host}:{cfg.server.port}"
        return _check(
            "server",
            "服务与端口",
            "ok",
            f"服务运行中 (PID {serve.get('pid')}, 监听 {listen})",
            meta={"running": True, "pid": serve.get("pid"), "listen": listen, "version": serve.get("version")},
        )
    if port_probe(cfg.server.host, cfg.server.port):
        return _check(
            "server",
            "服务与端口",
            "warn",
            f"服务未检测到心跳，但端口 {cfg.server.port} 已被占用",
            detail="可能是其他进程占用了该端口，或在命令行调整 [server] port",
            meta={"running": False, "port": cfg.server.port, "port_in_use": True},
        )
    return _check(
        "server",
        "服务与端口",
        "info",
        f"服务当前未运行（端口 {cfg.server.port} 空闲）",
        detail="运行 locket serve 启动服务",
        action="locket serve",
        meta={"running": False, "port": cfg.server.port, "port_in_use": False},
    )


def _check_storage(cfg: Config) -> dict[str, Any]:
    persistent, warning = storage_check(cfg.data_dir)
    if not persistent:
        return _check(
            "storage",
            "数据目录与持久化",
            "error",
            warning or f"数据目录 {cfg.data_dir} 未挂载持久化卷",
            detail="容器重启或重建时记忆数据可能丢失，请挂载 /data 卷",
            meta={"data_dir": str(cfg.data_dir), "persistent": False},
        )
    check_path = cfg.data_dir if cfg.data_dir.exists() else cfg.data_dir.parent
    writable = os.access(check_path, os.W_OK) if check_path.exists() else True
    if not writable:
        return _check(
            "storage",
            "数据目录与持久化",
            "error",
            f"数据目录不可写: {cfg.data_dir}",
            detail="请检查目录权限或 LOCKET_DATA_DIR 配置",
            meta={"data_dir": str(cfg.data_dir), "persistent": True, "writable": False},
        )
    free_mb: int | None = None
    try:
        usage_target = cfg.data_dir if cfg.data_dir.exists() else cfg.data_dir.parent
        if usage_target.exists():
            free_mb = shutil.disk_usage(usage_target).free // (1024 * 1024)
    except OSError:
        free_mb = None
    if free_mb is not None and free_mb < 500:
        return _check(
            "storage",
            "数据目录与持久化",
            "warn",
            f"数据目录可用磁盘空间偏低 ({free_mb} MB)",
            detail=f"目录: {cfg.data_dir}，建议保留至少 1 GB 空间用于录音与模型",
            meta={"data_dir": str(cfg.data_dir), "persistent": True, "writable": True, "free_mb": free_mb},
        )
    return _check(
        "storage",
        "数据目录与持久化",
        "ok",
        f"数据目录正常 ({cfg.data_dir})",
        meta={"data_dir": str(cfg.data_dir), "persistent": True, "writable": True, "free_mb": free_mb},
    )


def _check_mic(cfg: Config, device_lister: DeviceLister | None, dropped: float) -> dict[str, Any]:
    if dropped > 0:
        return _check(
            "mic",
            "本机麦克风",
            "warn",
            f"本机麦克风本次运行已丢弃约 {dropped:g} 秒音频",
            detail="转写跟不上采集时音频块会被丢弃,期间的记忆可能不完整;可换用更快的识别模型,或改用桌面客户端录音",
            action="#/console/devices?tab=capture",
            meta={"dropped_seconds": dropped},
        )
    if in_container():
        return _check(
            "mic",
            "本机麦克风",
            "info",
            "容器环境不访问宿主机麦克风（请使用桌面端、手机或硬件设备接入）",
            action="#/devices/phone",
            meta={"in_container": True},
        )
    lister = device_lister or sources.default_device_lister
    sd_available = True
    if device_lister is None:
        try:
            import sounddevice as _sd  # noqa: F401
        except (ImportError, OSError):
            sd_available = False
    devices = lister()
    if not sd_available and not devices:
        status = "warn" if cfg.mic.enabled else "info"
        return _check(
            "mic",
            "本机麦克风",
            status,
            "未检测到 PortAudio / sounddevice（仅使用桌面端或硬件设备可忽略）",
            detail="如需在本机直接录音，请安装 PortAudio 或使用 Locket Desktop 客户端",
            action="#/capture/sources",
            meta={"sounddevice": False, "devices": 0, "enabled": cfg.mic.enabled},
        )
    if not devices:
        status = "warn" if cfg.mic.enabled else "info"
        return _check(
            "mic",
            "本机麦克风",
            status,
            "未检测到可用的麦克风输入设备",
            detail="请检查系统麦克风权限或音频设备连接",
            action="#/capture/sources",
            meta={"sounddevice": sd_available, "devices": 0, "enabled": cfg.mic.enabled},
        )
    note = "（当前默认关闭，可按需在控制台开启）" if not cfg.mic.enabled else "（已启用）"
    return _check(
        "mic",
        "本机麦克风",
        "ok",
        f"检测到 {len(devices)} 个输入设备{note}",
        action="#/capture/sources",
        meta={"sounddevice": sd_available, "devices": len(devices), "enabled": cfg.mic.enabled},
    )


def _check_asr(cfg: Config) -> dict[str, Any]:
    if cfg.asr.provider == "cloud":
        ep = cfg.asr.cloud
        if not ep.configured:
            return _check(
                "asr",
                "语音识别 (ASR)",
                "error",
                "已选择云端 ASR，但 base_url 或 model 未配置",
                action="#/capture/asr",
            )
        if not ep.is_local and not ep.consent:
            return _check(
                "asr",
                "语音识别 (ASR)",
                "warn",
                f"云端 ASR ({ep.host}) 尚未确认隐私风险 (consent = true)",
                action="#/capture/asr",
            )
        if not ep.is_local and not ep.api_key():
            return _check(
                "asr",
                "语音识别 (ASR)",
                "warn",
                f"云端 ASR 缺少环境变量密钥 ({ep.api_key_env or '未指定'})",
                action="#/capture/asr",
            )
        return _check(
            "asr",
            "语音识别 (ASR)",
            "ok",
            f"云端 ASR 已就绪 ({ep.host} / {ep.model})",
            action="#/capture/asr",
            meta={"provider": "cloud", "model": ep.model},
        )

    if not cfg.asr.model:
        return _check(
            "asr",
            "语音识别 (ASR)",
            "warn",
            "尚未选择本地语音识别模型",
            detail="请在「语音转写」页面按识别语言选择 SenseVoice 或 Whisper 模型并下载",
            action="#/capture/asr",
            meta={"provider": "local", "model": "", "downloaded": False},
        )
    ready = asr_models.is_downloaded(cfg.asr.model, cfg.models_dir)
    if ready:
        return _check(
            "asr",
            "语音识别 (ASR)",
            "ok",
            f"本地 ASR 模型已就绪 ({cfg.asr.model})",
            action="#/capture/asr",
            meta={"provider": "local", "model": cfg.asr.model, "downloaded": True},
        )
    return _check(
        "asr",
        "语音识别 (ASR)",
        "warn",
        f"本地 ASR 模型 {cfg.asr.model} 尚未下载",
        detail="可在「语音转写」页面提前下载，或在首次转写时自动按需下载",
        action="#/capture/asr",
        meta={"provider": "local", "model": cfg.asr.model, "downloaded": False},
    )


def _check_search(cfg: Config) -> dict[str, Any]:
    if not cfg.search.semantic:
        return _check(
            "search",
            "语义检索",
            "info",
            "语义检索已关闭（当前使用关键词检索）",
            action="#/models/search",
            meta={"enabled": False, "ready": False},
        )
    if cfg.search.model_dir:
        from .local_models import local_encoder_fingerprint
        try:
            local_encoder_fingerprint(Path(cfg.search.model_dir))
            ready = True
        except (OSError, ValueError):
            ready = False
    else:
        ready = embed.is_present(cfg.models_dir / "embed")
    if ready:
        return _check(
            "search",
            "语义检索",
            "ok",
            "本地多语种语义检索模型已就绪",
            action="#/models/search",
            meta={"enabled": True, "ready": True},
        )
    return _check(
        "search",
        "语义检索",
        "warn",
        "语义检索模型尚未下载（降级为关键词检索）",
        detail="可在「模型与处理」页面手动触发下载",
        action="#/models/search",
        meta={"enabled": True, "ready": False},
    )


def _check_llm(cfg: Config, *, probe_llm: bool, llm_probe: LLMProbe | None) -> dict[str, Any]:
    if not cfg.llm.enabled:
        return _check(
            "llm",
            "大模型 (LLM)",
            "warn",
            "尚未配置记忆整理大模型（转写可正常检索，但不会自动生成摘要）",
            action="#/models/llm",
            meta={"enabled": False},
        )
    preset = LLM_PROVIDERS.get(cfg.llm.provider)
    needs_key = not cfg.llm.is_local and (preset is None and bool(cfg.llm.api_key_env) or (preset is not None and preset.auth == "api_key"))
    if needs_key and not cfg.llm.api_key():
        return _check(
            "llm",
            "大模型 (LLM)",
            "warn",
            f"LLM 已选择 {cfg.llm.model}，但缺少环境变量密钥 ({cfg.llm.api_key_env or '未配置'})",
            action="#/models/llm",
            meta={"enabled": True, "provider": cfg.llm.provider, "model": cfg.llm.model, "key_set": False},
        )
    if not cfg.llm.is_local and not cfg.llm.consent:
        return _check(
            "llm",
            "大模型 (LLM)",
            "warn",
            f"云端 LLM ({cfg.llm.host}) 尚未确认隐私风险 (consent = true)",
            action="#/models/llm",
            meta={"enabled": True, "provider": cfg.llm.provider, "model": cfg.llm.model, "consent": False},
        )
    if probe_llm:
        probe = llm_probe or _default_llm_probe
        try:
            models = probe(cfg)
        except (LLMError, Exception) as err:  # noqa: BLE001
            return _check(
                "llm",
                "大模型 (LLM)",
                "error",
                f"LLM 已配置但连通性检测失败: {err}",
                detail=f"地址: {cfg.llm.base_url}",
                action="#/models/llm",
                meta={"enabled": True, "provider": cfg.llm.provider, "model": cfg.llm.model, "reachable": False},
            )
        return _check(
            "llm",
            "大模型 (LLM)",
            "ok",
            f"LLM 已配置且连通 ({cfg.llm.host} / {cfg.llm.model})",
            action="#/models/llm",
            meta={
                "enabled": True,
                "provider": cfg.llm.provider,
                "model": cfg.llm.model,
                "reachable": True,
                "models_count": len(models),
            },
        )
    scope = "本地" if cfg.llm.is_local else "云端"
    return _check(
        "llm",
        "大模型 (LLM)",
        "ok",
        f"LLM 已配置（{scope} {cfg.llm.host} / {cfg.llm.model}）",
        action="#/models/llm",
        meta={"enabled": True, "provider": cfg.llm.provider, "model": cfg.llm.model},
    )


def _check_tailscale(
    cfg: Config,
    *,
    probe_tailscale: bool,
    tailscale_finder: TailscaleFinder | None,
) -> dict[str, Any]:
    if in_container():
        return _check(
            "tailscale",
            "Tailscale 远程访问",
            "info",
            "容器环境不直接管理 Tailscale（如需远程访问请在宿主机配置）",
            action="#/access",
            meta={"in_container": True},
        )
    finder = tailscale_finder or find_tailscale
    binary = finder()
    if not binary:
        return _check(
            "tailscale",
            "Tailscale 远程访问",
            "info",
            "未安装 Tailscale（本机与局域网访问不受影响）",
            action="#/access",
            meta={"installed": False},
        )
    if probe_tailscale:
        try:
            st = Tailscale(binary=binary).status(cfg.server.port)
        except Exception as err:  # noqa: BLE001
            return _check(
                "tailscale",
                "Tailscale 远程访问",
                "warn",
                f"已检测到 Tailscale，但状态查询失败: {err}",
                action="#/access",
                meta={"installed": True, "binary": binary},
            )
        if st.get("running"):
            mode = st.get("mode") or "off"
            return _check(
                "tailscale",
                "Tailscale 远程访问",
                "ok",
                f"Tailscale 运行中（模式: {mode}）",
                detail=str(st.get("url") or ""),
                action="#/access",
                meta={"installed": True, "running": True, "mode": mode, "url": st.get("url")},
            )
        return _check(
            "tailscale",
            "Tailscale 远程访问",
            "info",
            "已安装 Tailscale，但当前未运行或未登录",
            action="#/access",
            meta={"installed": True, "running": False},
        )
    return _check(
        "tailscale",
        "Tailscale 远程访问",
        "ok",
        f"已检测到 Tailscale ({binary})",
        action="#/access",
        meta={"installed": True, "binary": binary},
    )


def _check_backlog(status: dict[str, Any]) -> dict[str, Any]:
    pipeline = status.get("pipeline") or {}
    queued = int(pipeline.get("queued") or 0)
    retryable = int(pipeline.get("retryable") or 0)
    meta = {"queued": queued, "retryable": retryable}
    if not status["serve"]["running"]:
        if retryable:
            return _check(
                "backlog", "转写积压", "warn", f"有 {retryable} 段录音转写失败,等待重试",
                detail="启动服务后可在转写结果页重试", action="#/journal/timeline?section=transcript&failures=1", meta=meta,
            )
        return _check("backlog", "转写积压", "info", "服务未运行,无法查看转写积压", meta=meta)
    if queued >= BACKLOG_WARN or retryable:
        parts = []
        if queued >= BACKLOG_WARN:
            parts.append(f"待转写 {queued} 段")
        if retryable:
            parts.append(f"{retryable} 段失败待重试")
        return _check(
            "backlog", "转写积压", "warn", "转写积压:" + "、".join(parts),
            detail="积压通常会自行消化;失败片段可在转写结果页重试", action="#/journal/timeline?section=transcript&failures=1", meta=meta,
        )
    return _check("backlog", "转写积压", "ok", "转写无积压", meta=meta)


def _check_updates(status: dict[str, Any]) -> dict[str, Any]:
    update = status.get("update") or {}
    current = update.get("current_version")
    latest = update.get("latest_version")
    meta = {"available": bool(update.get("available")), "current_version": current, "latest_version": latest}
    if not status["serve"]["running"] or not current:
        return _check(
            "updates", "版本更新", "info", "服务未运行,无法查看更新状态",
            action="#/console/system", meta=meta,
        )
    if update.get("available") and latest:
        return _check(
            "updates", "版本更新", "info", f"发现新版本 v{latest}(当前 v{current})",
            action="#/console/system", meta=meta,
        )
    if not update.get("checked_at"):
        return _check(
            "updates", "版本更新", "info", "尚未检查过更新(服务运行后会自动检查)",
            action="#/console/system", meta=meta,
        )
    return _check("updates", "版本更新", "ok", f"已是最新版本 v{current}", action="#/console/system", meta=meta)


def _check_voice_pending(store: Store) -> dict[str, Any]:
    pending = len(store.list_pending_voiceprints())
    if pending:
        return _check(
            "voice_pending", "待确认声纹", "warn", f"有 {pending} 条声纹样本待确认归属",
            detail="设备录入的声纹要本人确认归属后才会生效", action="#/console/devices?tab=voice",
            meta={"pending": pending},
        )
    return _check("voice_pending", "待确认声纹", "ok", "没有待确认的声纹样本", meta={"pending": 0})


def _check_connections(store: Store) -> dict[str, Any]:
    tokens = [t for t in store.list_tokens() if not t.revoked_at]
    devices = [d for d in store.list_devices() if d.approved]
    if not tokens and not devices:
        return _check(
            "connections",
            "Agent 接入与设备",
            "info",
            "尚未配置 Agent 接入令牌或已配对硬件设备",
            detail="可在「Agent 接入」页面一键配置本地 AI 平台或在线客户端",
            action="#/agents",
            meta={"active_tokens": 0, "approved_devices": 0},
        )
    return _check(
        "connections",
        "Agent 接入与设备",
        "ok",
        f"有效访问令牌 {len(tokens)} 个，已配对 ESP32 设备 {len(devices)} 台",
        action="#/agents",
        meta={"active_tokens": len(tokens), "approved_devices": len(devices)},
    )


def _check_config(cfg: Config) -> dict[str, Any]:
    path = cfg.config_path or config_target(cfg)
    if not path.exists():
        return _check(
            "config",
            "配置文件健康度",
            "info",
            f"当前使用默认配置（尚未创建 {path}）",
            detail="可运行 locket init 或在管理后台修改设置后自动生成",
            action="locket init",
            meta={"exists": False, "path": str(path)},
        )
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
        merged = _merge(DEFAULTS, raw, prefix="")
        _apply_env(merged, path=[])
        _build(merged, path)
    except (OSError, tomllib.TOMLDecodeError, ValueError, TypeError, KeyError) as err:
        return _check(
            "config",
            "配置文件健康度",
            "error",
            f"配置文件存在异常: {err}",
            detail=f"路径: {path}",
            meta={"exists": True, "path": str(path), "valid": False},
        )

    env_path = env_target(path)
    if env_path.is_file() and sys.platform != "win32":
        try:
            mode = stat.S_IMODE(env_path.stat().st_mode)
            if mode & 0o077:
                return _check(
                    "config",
                    "配置文件健康度",
                    "warn",
                    f"密钥文件 {env_path} 权限过宽 ({oct(mode)})，建议收紧为 0600",
                    detail=f"配置文件 {path} 校验通过",
                    meta={"exists": True, "path": str(path), "valid": True, "env_mode": oct(mode)},
                )
        except OSError:
            pass

    return _check(
        "config",
        "配置文件健康度",
        "ok",
        f"配置文件校验通过 ({path})",
        meta={"exists": True, "path": str(path), "valid": True},
    )


def run_doctor(
    cfg: Config,
    store: Store,
    *,
    full: bool = False,
    probe_llm: bool = False,
    probe_tailscale: bool = False,
    port_probe: PortProbe | None = None,
    device_lister: DeviceLister | None = None,
    llm_probe: LLMProbe | None = None,
    tailscale_finder: TailscaleFinder | None = None,
) -> dict[str, Any]:
    """执行一次按需环境体检并返回结构化诊断结果（绝不在后台周期性执行）。"""
    status = build_status(store, cfg)
    active = status["selected"]
    full = full or probe_llm or cfg.features.scenes == ("auto",)
    mic = status["mic"]
    checks = [
        _check_server(status, port_probe or _default_port_in_use, cfg),
        _check_storage(cfg),
        *([_check_mic(cfg, device_lister, float(mic.get("dropped_seconds") or 0))] if full or "mic" in active else []),
        *([_check_asr(cfg)] if full or "transcription" in active else []),
        *([_check_search(cfg)] if full or cfg.search.semantic and cfg.search.model_dir else []),
        *([_check_llm(cfg, probe_llm=probe_llm, llm_probe=llm_probe)] if full or cfg.llm.enabled else []),
        _check_tailscale(cfg, probe_tailscale=probe_tailscale, tailscale_finder=tailscale_finder),
        _check_connections(store),
        _check_config(cfg),
        _check_backlog(status),
        _check_updates(status),
        *([_check_voice_pending(store)] if full or "voiceprint" in active else []),
    ]
    counts = {"ok": 0, "warn": 0, "error": 0, "info": 0}
    for item in checks:
        key = item["status"]
        counts[key] = counts.get(key, 0) + 1
    return {
        "ok": counts["error"] == 0,
        "summary": {**counts, "total": len(checks)},
        "checks": checks,
        "checked_at": to_iso(utcnow()),
    }
