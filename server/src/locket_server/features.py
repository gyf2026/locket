"""First-party feature graph. A selection never grants capture, sharing or cloud consent."""
from dataclasses import dataclass
from importlib.util import find_spec
import re

SCENES = {
    "agent": (), "meetings": ("transcription",), "library": ("images",),
    "conversation": ("transcription", "devices"), "companion": (),
}
REQUIRES = {"transcription": (), "mic": ("transcription",), "devices": ("transcription",),
            "voiceprint": (), "images": ()}
PACKAGES = {"mic": ("sounddevice",), "asr": ("faster_whisper",), "voice": ("sherpa_onnx",),
            "sensevoice": ("faster_whisper", "sherpa_onnx"), "semantic": ("fastembed",), "images": ("PIL",)}


@dataclass(frozen=True)
class Selection:
    scenes: tuple[str, ...] = ("auto",)
    enabled: tuple[str, ...] = ()
    narrators: tuple[str, ...] = ()

    @classmethod
    def parse(cls, raw):
        def names(field):
            values = raw[field]
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError(f"features.{field} 需要字符串列表")
            return tuple(dict.fromkeys(values))
        chosen = cls(names("scenes"), names("enabled"), names("narrators"))
        if chosen.scenes != ("auto",) and set(chosen.scenes) - SCENES.keys():
            raise ValueError("未知场景")
        if set(chosen.enabled) - REQUIRES.keys():
            raise ValueError("未知功能，播报请为指定终端开启")
        if any(not re.fullmatch(r"desktop|esp32:[a-z0-9_.:-]{1,100}", v) for v in chosen.narrators):
            raise ValueError("播报终端应为 desktop 或 esp32:设备ID")
        return chosen

    def resolve(self, cfg, *, injected=False, existing_images=False):
        active = set(self.enabled)
        if self.scenes == ("auto",):
            # Legacy installations keep configured inputs. TTS is never inferred.
            if injected or cfg.asr.model or cfg.asr.provider == "cloud" or cfg.mic.enabled:
                active.update(("transcription", "mic", "devices"))
                if cfg.speaker.enabled or injected:
                    active.add("voiceprint")
            if existing_images:
                active.add("images")
        for scene in self.scenes:
            active.update(SCENES.get(scene, ()))
        for feature in list(active):
            active.update(REQUIRES[feature])
        if self.narrators:
            active.add("tts")
        return frozenset(active)


def resolve(cfg, store, injected=None):
    existing = cfg.features.scenes == ("auto",) and bool(store._query("SELECT 1 FROM input_roots LIMIT 1"))
    return cfg.features.resolve(cfg, injected=injected is not None, existing_images=existing)


def configured(cfg):
    from contextlib import closing
    from . import db_crypto
    if cfg.features.scenes != ("auto",) or not cfg.db_path.is_file():
        return cfg.features.resolve(cfg)
    path = cfg.db_path.resolve()
    key = None if db_crypto.is_plaintext_db(path) else db_crypto.read_key(path.parent)
    with closing(db_crypto.open_snapshot(path, key, readonly=True)) as db:
        table = db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='input_roots'").fetchone()
        existing = bool(table and db.execute("SELECT 1 FROM input_roots LIMIT 1").fetchone())
        return cfg.features.resolve(cfg, existing_images=existing)


class ImageSelection:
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

    def __call__(self):
        cfg = self.current()
        return cfg is not None and "images" in resolve(cfg, self.store)


def runtime_report(rt, fallback):
    from . import model_routes
    cfg = rt.cfg
    active = {key for key in (*REQUIRES, "tts") if rt.enabled(key)}
    desired = rt.images_enabled.current()
    report = describe(desired or cfg, resolve(desired or cfg, rt.store, rt.injected_asr))
    report["restart_required"] = desired is None or desired.features != cfg.features
    report["devices"] = [{"id": "esp32:" + d.device_id, "name": d.name}
                         for d in rt.store.list_devices(approved_only=True)]
    report["routes"] = model_routes.describe(cfg)
    from .tts import local_directory
    directory = local_directory(cfg.models_dir, cfg.tts.model_url)
    report["components"]["tts"]["configured"] = (cfg.tts.cloud.configured if cfg.tts.provider == "cloud"
        else all((directory / file).is_file() for file in ("tokens.txt", "model.onnx", "lexicon.txt")))
    report["components"]["semantic"]["configured"] = bool(rt.semantic and rt.semantic.ready())
    labeler = rt.ingest.pipeline.labeler
    extractor = getattr(labeler, "embedder", None) or fallback
    report["components"]["voiceprint"].update(
        loaded=getattr(extractor, "_extractor", None) is not None,
        configured=bool(extractor and getattr(extractor, "path", None) and extractor.path.is_file()))
    report["components"]["semantic"]["loaded"] = bool(rt.semantic and (
        getattr(rt.semantic.embedder, "_model", None) is not None or
        (cfg.search.model_dir and rt.semantic.ready())))
    report["components"]["tts"].update(loaded=rt.narration.loaded, provider=cfg.tts.provider,
                                        host=cfg.tts.cloud.host if cfg.tts.provider == "cloud" else "")
    pipeline = rt.ingest.pipeline
    report["components"]["transcription"].update(loaded=getattr(pipeline.asr, "_model", None) is not None,
        configured=bool(cfg.asr.model or cfg.asr.provider == "cloud"), worker=pipeline.stats()["alive"])
    images = report["components"]["images"]
    images.update(worker=getattr(rt, "input_worker", False),
                  configured=bool(rt.store._query("SELECT 1 FROM input_roots WHERE enabled LIMIT 1")))
    from .input_access import ACTIVE
    failed = rt.store._query("SELECT t.error" + ACTIVE + " JOIN input_tasks t ON t.version=v.id"
                             " WHERE t.state='failed' ORDER BY t.deadline DESC LIMIT 1")
    if failed:
        images.update(last_error="processing_failed", recovery="locket inputs tasks")
    for name, item in report["components"].items():
        item["enabled"] = name in active or name == "semantic" and cfg.search.semantic
        if not item["enabled"]:
            item["state"] = "off"
        elif not item["installed"]:
            item.update(state="missing_runtime", recovery="locket features --semantic-runtime" if name == "semantic"
                        else "locket features --install")
        elif item.get("configured") is False:
            item["state"] = "unconfigured"
        else:
            item["state"] = "running" if item.get("worker") or item.get("loaded") else "standby"
    return report


def file_config(cfg):
    from dataclasses import replace
    if cfg.features.scenes == ("auto",):
        return replace(cfg, features=replace(cfg.features, enabled=(*cfg.features.enabled, "transcription")))
    return cfg


def extra(cfg, feature):
    from .asr_models import SENSEVOICE
    if feature == "transcription":
        if cfg.asr.provider == "cloud":
            return ""
        return "sensevoice" if cfg.asr.model in ("", SENSEVOICE) else "asr"
    if feature in ("voiceprint", "tts"):
        return "" if feature == "tts" and cfg.tts.provider == "cloud" else "voice"
    return feature if feature in PACKAGES else ""


def installed(cfg, feature):
    return all(find_spec(module) is not None for module in PACKAGES.get(extra(cfg, feature), ()))


def describe(cfg, active):
    selection = cfg.features
    components = {}
    for name in (*REQUIRES, "tts", "semantic"):
        selected = name in active or name == "semantic" and cfg.search.semantic
        if not selected:
            reason = "off"
        elif name in selection.enabled:
            reason = "explicit"
        elif name in ("tts", "semantic"):
            reason = "channel" if name == "tts" else "search"
        elif selection.scenes == ("auto",):
            reason = "auto"
        else:
            reason = "scene" if any(name in SCENES[s] for s in selection.scenes) else "dependency"
        components[name] = {"selected": selected, "reason": reason, "installed": installed(cfg, name),
                            "extra": extra(cfg, name)}
    return {"scenes": selection.scenes, "enabled": selection.enabled, "narrators": selection.narrators,
            "recommended": SCENES, "requires": REQUIRES, "components": components}


def configure(sub):
    parser = sub.add_parser("features", help="查看或替换场景、附加功能和播报终端")
    parser.add_argument("--scenes", nargs="*", choices=list(SCENES))
    parser.add_argument("--enable", nargs="*", choices=list(REQUIRES))
    parser.add_argument("--narrators", nargs="*", help="desktop 或 esp32:设备ID，留空关闭所有播报")
    parser.add_argument("--semantic-runtime", action="store_true", help="同时安装内置语义检索的可选运行库")
    parser.add_argument("--install", action="store_true", help="安装所选组件的运行库，不下载模型")
    parser.set_defaults(func=run)


def run(args, cfg):
    import json
    from .settings import config_target, patch_config
    changes = {"features." + key: value for key, value in (
        ("scenes", args.scenes), ("enabled", args.enable), ("narrators", args.narrators)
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
    report["restart_required"] = bool(changes or args.install or args.semantic_runtime)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


def install(cfg, *, semantic=False):
    """Called only from explicit local CLI. Preserve unrelated packages and shared runtimes."""
    import shutil
    import subprocess
    import sys
    from pathlib import Path

    active = configured(cfg)
    extras = {extra(cfg, name) for name in active} - {""}

    if semantic:
        extras.add("semantic")
    if "sensevoice" in extras:
        extras.discard("voice")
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
        if subprocess.run([*command, *flags], check=False).returncode:
            raise ValueError("依赖安装失败，未写入新配置")
