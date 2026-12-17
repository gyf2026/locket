"""First-party feature graph. A selection never grants capture, sharing or cloud consent."""
from dataclasses import dataclass, replace
from importlib.util import find_spec
import re

from .plugins import PACKAGES, PluginRegistry, default_registry

SCENES = {
    "agent": (), "meetings": ("transcription",), "library": ("images",),
    "conversation": ("transcription", "devices"), "companion": (),
}
REQUIRES = default_registry().requires_map()


@dataclass(frozen=True)
class Selection:
    scenes: tuple[str, ...] = ("auto",)
    enabled: tuple[str, ...] = ()
    narrators: tuple[str, ...] = ()
    insights: bool = True
    disabled: tuple[str, ...] = ()

    @classmethod
    def parse(cls, raw, registry: PluginRegistry | None = None):
        def names(field):
            values = raw[field]
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError(f"features.{field} 需要字符串列表")
            return tuple(dict.fromkeys(values))
        insights = raw.get("insights", True)
        if not isinstance(insights, bool):
            raise ValueError("features.insights 需要布尔值")
        chosen = cls(names("scenes"), names("enabled"), names("narrators"), insights,
                     names("disabled") if "disabled" in raw else ())
        if chosen.scenes != ("auto",) and set(chosen.scenes) - SCENES.keys():
            raise ValueError("未知场景")
        known = (registry or default_registry()).requires_map()
        if (set(chosen.enabled) | set(chosen.disabled)) - known.keys():
            raise ValueError("未知功能，播报请为指定终端开启")
        if any(not re.fullmatch(r"desktop|esp32:[a-z0-9_.:-]{1,100}", v) for v in chosen.narrators):
            raise ValueError("播报终端应为 desktop 或 esp32:设备ID")
        return chosen

    def resolve(self, cfg, *, injected=False, existing_images=False, registry: PluginRegistry | None = None):
        known = (registry or default_registry()).requires_map()
        active = set()
        if self.scenes == ("auto",):
            # Legacy installations keep configured inputs. TTS is never inferred.
            if injected or cfg.asr.model or cfg.asr.provider == "cloud" or cfg.mic.enabled:
                active.update(("transcription", "mic", "devices"))
            if existing_images:
                active.add("images")
        for scene in self.scenes:
            active.update(SCENES.get(scene, ()))
        # Explicit switches override scene defaults. Required dependencies still apply.
        active.difference_update(self.disabled)
        active.update(self.enabled)
        if self.narrators:
            active.add("tts")
        pending = list(active)
        while pending:
            for dependency in known.get(pending.pop(), ()):
                if dependency not in active:
                    active.add(dependency)
                    pending.append(dependency)
        return frozenset(active)


def resolve(cfg, store, injected=None, registry: PluginRegistry | None = None):
    existing = cfg.features.scenes == ("auto",) and bool(store._query("SELECT 1 FROM input_roots LIMIT 1"))
    return cfg.features.resolve(cfg, injected=injected is not None, existing_images=existing, registry=registry)


def configured(cfg, registry: PluginRegistry | None = None):
    from contextlib import closing
    from . import db_crypto
    if cfg.features.scenes != ("auto",) or not cfg.db_path.is_file():
        return cfg.features.resolve(cfg, registry=registry)
    path = cfg.db_path.resolve()
    key = None if db_crypto.is_plaintext_db(path) else db_crypto.read_key(path.parent)
    with closing(db_crypto.open_snapshot(path, key, readonly=True)) as db:
        table = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='input_roots'").fetchone()
        existing = bool(table and db.execute("SELECT 1 FROM input_roots LIMIT 1").fetchone())
        return cfg.features.resolve(cfg, existing_images=existing, registry=registry)


class LiveSelection:
    """Refresh disk changes without reloading unrelated running components."""
    def __init__(self, cfg, store):
        from .settings import config_target
        self.store = store
        self.path = config_target(cfg)
        self.initial = self.signature()
        self.cfg = cfg

    def signature(self):
        try:
            st = self.path.stat()
            return st.st_ino, st.st_mtime_ns, st.st_size
        except FileNotFoundError:
            return None

    def current(self):
        from .config import load_config
        try:
            if self.signature() == self.initial:
                cfg = self.cfg
            else:
                if not self.path.is_file():
                    return None
                cfg = load_config(self.path)
            return cfg if cfg.db_path == self.cfg.db_path else None
        except (OSError, ValueError, TypeError):
            return None

    def enabled(self, name):
        cfg = self.current()
        if cfg is None:
            return False
        if name == "insights":
            return cfg.features.insights
        return name in resolve(cfg, self.store)

    def __call__(self):
        return self.enabled("images")


ImageSelection = LiveSelection


class _FallbackAdmin:
    def __init__(self, embedder):
        self._embedder = embedder


class _RuntimeView:
    def __init__(self, base, fallback):
        self._base = base
        self.admin = _FallbackAdmin(fallback)

    def __getattr__(self, name):
        return getattr(self._base, name)


def runtime_report(rt, fallback=None):
    from . import model_routes
    reg = getattr(rt, "registry", None) or default_registry()
    cfg = rt.cfg
    desired = rt.live_features.current()
    report = describe(desired or cfg, resolve(desired or cfg, rt.store, rt.injected_asr, registry=reg), registry=reg)
    report["restart_required"] = desired is None or replace(
        desired.features, insights=cfg.features.insights
    ) != cfg.features
    report["devices"] = [{"id": "esp32:" + d.device_id, "name": d.name}
                         for d in rt.store.list_devices(approved_only=True)]
    report["routes"] = model_routes.describe(cfg)
    if getattr(rt, "admin", None) and hasattr(rt.admin, "settings_version"):
        report["settings_version"] = rt.admin.settings_version()
    report["effective_scenes"] = list(cfg.features.scenes)
    report["desired_routes"] = model_routes.describe(desired or cfg)
    view = _RuntimeView(rt, fallback) if (
        fallback is not None and getattr(getattr(rt, "admin", None), "_embedder", None) is None
    ) else rt
    for plugin in reg.all():
        item = report["components"][plugin.id]
        if (configured_val := plugin.configured_fn(view)) is not None:
            item["configured"] = bool(configured_val)
        if (loaded_val := plugin.loaded_fn(view)) is not None:
            item["loaded"] = bool(loaded_val)
        if (worker_val := plugin.worker_fn(view)) is not None:
            item["worker"] = bool(worker_val)
        if plugin.report_fn is not None:
            plugin.report_fn(view, item)
        item["enabled"] = rt.enabled(plugin.id)
        if not item["enabled"]:
            item["state"] = "off"
        elif not item["installed"]:
            item.update(state="missing_runtime", recovery=plugin.recovery or "locket features --install")
        elif item.get("last_error"):
            item["state"] = "degraded" if item.get("worker") or item.get("loaded") else "error"
        elif item.get("configured") is False:
            item["state"] = "unconfigured"
        else:
            item["state"] = "running" if item.get("worker") or item.get("loaded") else "standby"
    return report


def file_config(cfg):
    if cfg.features.scenes == ("auto",):
        return replace(cfg, features=replace(cfg.features, enabled=(*cfg.features.enabled, "transcription")))
    return cfg


def extra(cfg, feature, registry: PluginRegistry | None = None):
    plugin = (registry or default_registry()).get(feature)
    return plugin.extra_fn(cfg) if plugin is not None else ""


def installed(cfg, feature, registry: PluginRegistry | None = None):
    reg = registry or default_registry()
    plugin = reg.get(feature)
    if plugin is None:
        return False
    modules = plugin.packages or PACKAGES.get(extra(cfg, feature, registry=reg), ())
    return all(find_spec(module) is not None for module in modules)


def describe(cfg, active, registry: PluginRegistry | None = None):
    reg = registry or default_registry()
    selection = cfg.features
    requires_map = reg.requires_map()
    components = {}
    for plugin in reg.all():
        name = plugin.id
        selected = plugin.is_selected(cfg, active)
        if not selected:
            reason = "off"
        elif name in selection.enabled:
            reason = "explicit"
        elif plugin.reason_kind:
            reason = plugin.reason_kind
        elif selection.scenes == ("auto",):
            reason = "auto"
        else:
            reason = "scene" if any(name in SCENES[s] for s in selection.scenes) else "dependency"
        components[name] = {
            "selected": selected,
            "reason": reason,
            "installed": installed(cfg, name, registry=reg),
            "extra": extra(cfg, name, registry=reg),
        }
    return {"scenes": selection.scenes, "enabled": selection.enabled, "disabled": selection.disabled, "narrators": selection.narrators,
            "insights": selection.insights, "recommended": SCENES, "requires": requires_map, "components": components}


def configure(sub):
    from argparse import BooleanOptionalAction
    parser = sub.add_parser("features", help="查看或替换场景、附加功能和播报终端")
    parser.add_argument("--insights", action=BooleanOptionalAction, help="启停主动洞察")
    parser.add_argument("--scenes", nargs="*", choices=list(SCENES))
    parser.add_argument("--enable", nargs="*", choices=list(default_registry().requires_map()))
    parser.add_argument("--narrators", nargs="*", help="desktop 或 esp32:设备ID，留空关闭所有播报")
    parser.add_argument("--semantic-runtime", action="store_true", help="同时安装内置语义检索的可选运行库")
    parser.add_argument("--install", action="store_true", help="安装所选组件的运行库，不下载模型")
    parser.set_defaults(func=run)


def run(args, cfg):
    import json
    from .settings import config_target, patch_config
    changes = {"features." + key: value for key, value in (
        ("scenes", args.scenes), ("enabled", args.enable), ("narrators", args.narrators),
        ("insights", args.insights),
    ) if value is not None}
    path = config_target(cfg)
    if args.install or args.semantic_runtime:
        from .settings import prepare_config
        install(prepare_config(path, changes)[1] if changes else cfg, semantic=args.semantic_runtime)
    if changes:
        cfg = patch_config(path, changes)
    from .model_routes import describe as routes
    report = describe(cfg, configured(cfg))
    report["routes"] = routes(cfg)
    report["restart_required"] = bool(changes.keys() - {"features.insights"} or args.install or args.semantic_runtime)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def runtime_extras(cfg, active, *, semantic=False):
    extras = {extra(cfg, name) for name in active} - {""}
    if semantic:
        extras.add("semantic")
    if "sensevoice" in extras:
        extras.difference_update({"voice", "asr"})
    return tuple(sorted(extras))


def install(cfg, *, semantic=False, extras=None, cancel=None):
    """Install only after local CLI selection or owner approval, preserving unrelated runtimes."""
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    if extras is None:
        extras = runtime_extras(cfg, configured(cfg), semantic=semantic)
    if not extras:
        return
    uv = shutil.which("uv")
    root = Path(__file__).resolve().parents[2]
    if not uv or not (root / "uv.lock").exists() or Path(sys.prefix).resolve() != (root / ".venv").resolve():
        raise ValueError("请在原生服务目录使用项目 .venv 和 uv，容器请通过构建参数选择组件")
    command = [uv, "sync", "--locked", "--no-dev", "--inexact", "--directory", str(root)]
    for item in sorted(extras):
        command.extend(["--extra", item])
    # Verify resolution before touching the environment.
    for flags in (["--dry-run"], []):
        if cancel is not None and cancel.is_set():
            return
        try:
            import os
            env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(root / ".venv")}
            subprocess.run([*command, *flags], env=env, check=True, timeout=900,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("依赖安装失败，未写入新配置") from exc
    from importlib import invalidate_caches
    invalidate_caches()
    if any(find_spec(module) is None for item in extras for module in PACKAGES[item]):
        raise ValueError("组件依赖仍不可用，未写入新配置")
