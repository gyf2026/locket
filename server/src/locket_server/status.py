"""服务状态。serve 进程定时写心跳到数据库,看板、MCP 和 CLI 从数据库读取,所以跨进程也能看到。"""

from __future__ import annotations

import functools
import os
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any

from . import __version__
from .asr_models import model_label
from .config import Config, in_container
from .model_routes import configured_tasks
from .store import Store
from .timeutil import from_iso, utcnow

HEARTBEAT_S = 5
STALE_S = 30
SERVE_KEY = "serve"


def storage_check(data_dir: Path) -> tuple[bool, str | None]:
    """容器里数据目录必须是挂载的卷,否则删除容器就会丢数据。"""
    if not in_container():
        return True, None
    if os.path.ismount(data_dir):
        return True, None
    return False, (
        f"数据目录 {data_dir} 不是挂载的卷,删除容器后记忆会全部丢失。"
        "请用 docker compose 启动,或加上 -v locket-data:/data。"
    )


def speaker_mode(cfg: Config, store: Store) -> dict[str, str]:
    if not cfg.speaker.enabled:
        return {"mode": "off", "detail": "已关闭"}
    count = len(store.voice_samples())
    if not count:
        return {"mode": "local", "detail": "匿名说话人编号(在「声纹」页可录入已知说话人)"}
    return {"mode": "local", "detail": f"已录入声纹({count} 份样本),阈值 {cfg.speaker.threshold}"}


def privacy_modes(cfg: Config) -> dict[str, dict[str, str]]:
    if cfg.asr.provider == "local":
        if not cfg.asr.model:
            asr = {"mode": "off", "detail": "未选择模型（请在「语音转写」页按需下载）"}
        else:
            asr = {"mode": "local", "detail": model_label(cfg.asr.model)}
    else:
        ep = cfg.asr.cloud
        asr = {"mode": "local" if ep.is_local else "cloud", "detail": f"{ep.host} / {ep.model}"}
    if not cfg.llm.enabled:
        llm = {"mode": "off", "detail": "未配置,不做总结"}
    else:
        llm = {"mode": "local" if cfg.llm.is_local else "cloud", "detail": f"{cfg.llm.host} / {cfg.llm.model}"}
    if cfg.routes:
        endpoints = [*cfg.routes.values(), *([cfg.llm] if cfg.llm.enabled else [])]
        llm = {"mode": "local" if all(ep.is_local for ep in endpoints) else "cloud",
               "detail": " / ".join(dict.fromkeys(ep.host for ep in endpoints))}
    return {"asr": asr, "llm": llm}


def heartbeat(store: Store, runtime: dict[str, Any]) -> None:
    store.set_status(SERVE_KEY, {"version": __version__, "pid": os.getpid(), **runtime})


def mark_stopped(store: Store) -> None:
    current = store.get_status().get(SERVE_KEY)
    value = dict(current["value"]) if current else {}
    value["stopped"] = True
    value["sources"] = [{**s, "online": False} for s in value.get("sources", [])]
    store.set_status(SERVE_KEY, value)


def build_status(store: Store, cfg: Config, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    tz = cfg.tzinfo()
    from . import health, features
    selected = features.resolve(cfg, store)
    saved_status = store.get_status()
    runtime = saved_status.get(SERVE_KEY)
    rt: dict[str, Any] = runtime["value"] if runtime else {}
    beat = from_iso(runtime["updated_at"]) if runtime else None
    running = bool(beat and not rt.get("stopped") and (now - beat).total_seconds() < STALE_S)
    persistent, warning = storage_check(cfg.data_dir)
    stats = store.stats()
    started = rt.get("started_at")
    return {
        "health": health.snapshot(store),
        "selected": sorted(selected),
        "serve": {
            "running": running,
            "version": rt.get("version", __version__),
            "git_commit": _git_commit(),
            "pid": rt.get("pid") if running else os.getpid(),
            "restart_mode": "process" if running else "reload",
            "started": _local(started, tz),
            "uptime_s": int((now - from_iso(started)).total_seconds()) if running and started else None,
            "last_heartbeat": _local(runtime["updated_at"], tz) if runtime else None,
            "listen": rt.get("listen"),
        },
        "model_configured": configured_tasks(cfg),
        "privacy": {**privacy_modes(cfg), "speaker": speaker_mode(cfg, store)},
        "storage": {
            "persistent": persistent,
            "warning": warning,
            "data_dir": str(cfg.data_dir),
            "in_container": in_container(),
        },
        "sources": [
            {**s, "online": bool(s.get("online") and running), "last_audio": _local(s.get("last_audio_at"), tz)}
            for s in rt.get("sources", [])
        ],
        "pipeline": {**rt.get("pipeline", {}), "retryable": store.transcription_failure_count()},
        "organize_health": saved_status.get("organize_health", {}).get("value", {}),
        "mic": (_mic_status(rt.get("mic"), running, cfg) if "mic" in selected or cfg.features.scenes == ("auto",)
                else {"state":"disabled","enabled":False,"paused":False,"device":"","running":False,"error":None}),
        "update": rt.get("update"),
        "update_operation": saved_status.get("update_operation", {}).get("value"),
        "network_enabled": rt.get("network_enabled", cfg.network_enabled),
        "restart_needed": rt.get("restart_needed", []) if running else [],
        "counts": {
            "segments": stats["segments"],
            "summaries": stats["memories"]["summary"],
            "conversations": stats["memories"]["conversation"],
            "observations": stats["memories"]["observation"],
            "profiles": stats["memories"]["profile"],
        },
        "audio": {
            "files": stats["audio_files"],
            "bytes": stats["audio_bytes"],
            "kept": stats["audio_kept"],
            "retention_hours": cfg.audio_hours,
        },
        "last": {
            "segment": _local(stats["last_segment_at"], tz),
            "summary": _local(stats["last_summary_at"], tz),
            "conversation": _local(stats["last_conversation_at"], tz),
            "profile": _local(stats["last_profile_at"], tz),
        },
        "timezone": getattr(tz, "key", None) or str(tz),
    }


def _mic_status(mic: dict[str, Any] | None, running: bool, cfg: Config) -> dict[str, Any]:
    if running and mic:
        return mic
    return {"state": "stopped", "enabled": cfg.mic.enabled, "paused": False, "device": cfg.mic.device,
            "running": False, "error": None}  # fmt: skip


@functools.lru_cache(maxsize=1)
def _git_commit() -> str | None:
    """只读 .git 文件获取短 commit hash，不启动子进程。"""
    for parent in Path(__file__).resolve().parents:
        git_dir = parent / ".git"
        if not git_dir.is_dir():
            continue
        head_file = git_dir / "HEAD"
        if not head_file.is_file():
            return None
        try:
            head = head_file.read_text(encoding="utf-8").strip()
            if head.startswith("ref: "):
                ref = head[5:].strip()
                ref_file = git_dir / ref
                if ref_file.is_file():
                    return ref_file.read_text(encoding="utf-8").strip()[:7] or None
                packed = git_dir / "packed-refs"
                if packed.is_file():
                    for line in packed.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if not line.startswith("#") and line.endswith(f" {ref}"):
                            return line.split(" ", 1)[0][:7] or None
                return None
            return head[:7] if len(head) >= 7 else None
        except OSError:
            return None
    return None


def _local(iso: str | None, tz: tzinfo) -> str | None:
    return from_iso(iso).astimezone(tz).isoformat(timespec="seconds") if iso else None
