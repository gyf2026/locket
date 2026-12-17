"""Versioned scene setup with owner-authorized installation and local model preparation."""
from __future__ import annotations

import hashlib
import json
import shutil
import threading
import uuid

from . import features
from .config import in_container
from .service import InvalidInput
from .settings import SettingsError, config_target, prepare_config


def preview(admin, scenes=None, enabled=None, semantic=False, recommended=False, disabled=None):
    cfg = admin.rt.cfg
    changes = {"features."+key: value for key, value in (("scenes", scenes), ("enabled", enabled), ("disabled", disabled)) if value is not None}
    if changes:
        try:
            _, cfg = prepare_config(config_target(cfg), changes)
        except SettingsError as exc:
            raise InvalidInput(str(exc)) from None
    active = features.resolve(cfg, admin.store)
    previous = features.resolve(admin.rt.cfg, admin.store)
    from .asr_models import catalog_names, recommend_models
    semantic = (semantic or (recommended and bool(cfg.features.scenes))) and cfg.search.semantic
    missing = sorted(name for name in active if not features.installed(cfg, name))
    extras = features.runtime_extras(cfg, missing, semantic=semantic and not features.installed(cfg, "semantic"))
    container = in_container()
    models = []
    # Only fill an empty ASR setting. Keep configured local paths, cloud providers and language.
    if (recommended and "transcription" in active and cfg.asr.provider == "local"
            and not admin._pending_asr):
        model = cfg.asr.model or recommend_models(cfg.asr.language)["primary"]
        if not cfg.asr.model:
            changes["asr.model"] = model
        if model in catalog_names() and not admin.downloads.is_downloaded(model):
            models.append(model)
    if "transcription" in active and not admin.rt.cfg.speaker.enabled:
        changes["speaker.enabled"] = True
    added_voice = "voiceprint" in active - previous
    if ("voiceprint" in active and (recommended or added_voice)
            and admin._speaker_state() in ("missing", "failed")):
        models.append("speaker")
    if recommended and semantic and not cfg.search.model_dir and admin.rt.semantic and not admin.rt.semantic.ready():
        models.append("semantic")
    plan = {"recommended": recommended, "selected": sorted(active), "removed": sorted(previous - active),
            "changes": changes, "semantic": semantic, "missing": missing, "extras": list(extras),
            "download_bytes": None if extras or models else 0, "free_bytes": shutil.disk_usage(admin.store.db_path.parent).free,
            "outbound": (["uv configured package indexes"] if extras else []) + models,
            "restart": ["server"] if extras else [], "models": models, "docker": container,
            "settings_version": admin.settings_version()}
    if container:
        plan["instructions"] = "请在宿主机按所需 extras 重建镜像，再运行 docker compose up -d"
    key = {k:v for k,v in plan.items() if k != "free_bytes"}
    plan["version"] = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    return plan


class Preparation:
    def __init__(self, admin):
        self.admin = admin
        self.lock = threading.RLock()
        self.thread = None
        self.cancel = threading.Event()
        self.job = admin.store.get_status().get("preparation", {}).get("value", {})

    def recover_startup(self):
        # Config-only stdio clients share this database with the running service.
        if self.job.get("state") in {"queued", "preparing", "applying"}:
            self._save("interrupted")

    def _save(self, state):
        self.job["state"] = state
        self.admin.store.set_status("preparation", self.job)

    def request(self, p, action, version="", operation_id="", **args):
        if action == "preview":
            self.admin._admin(p)
        else:
            self.admin._owner(p, "准备组件")
        with self.lock:
            if action == "preview":
                return preview(self.admin, **args)
            busy = self.thread and self.thread.is_alive()
            if action in ("status", "cancel", "resume"):
                if not operation_id or operation_id != self.job.get("operation_id"):
                    raise InvalidInput("操作编号无效")
                if action == "status":
                    return dict(self.job)
                if action == "cancel":
                    if busy and self.job["state"] in ("queued", "preparing"):
                        self.cancel.set()
                        return {**self.job, "cancel_requested": True}
                    raise InvalidInput("当前阶段不能取消")
                if busy or self.job["state"] not in ("interrupted", "cancelled", "failed"):
                    raise InvalidInput("当前阶段不能续办")
                args = self.job["args"]
            elif action != "start":
                raise InvalidInput("未知的组件操作")
            if (action == "start" and self.job.get("state") == "completed"
                    and version == self.job.get("version") and args == self.job.get("args")
                    and self.admin.settings_version() == self.job.get("applied_version")):
                return dict(self.job)
            if busy:
                if version == self.job["version"] and args == self.job["args"]:
                    return dict(self.job)
                raise InvalidInput("已有组件准备任务")
            plan = preview(self.admin, **args)
            if action == "resume" and version == self.job["version"] and (
                    plan["settings_version"] == self.job.get("settings_version")):
                version = plan["version"]
            if not version or plan["version"] != version:
                raise InvalidInput("计划已变化，请重新预览")
            if plan["docker"] and plan["extras"]:
                raise InvalidInput(plan["instructions"])
            if getattr(self.admin.rt, "updater", None) and self.admin.rt.updater.summary()["state"] in ("running","restarting"):
                raise InvalidInput("程序更新中，请稍后再试")
            self.job = {"operation_id": operation_id if action == "resume" else uuid.uuid4().hex,
                        "version": version, "settings_version": plan["settings_version"], "args": args, "extras": plan["extras"],
                        "removed": plan["removed"], "models": plan["models"], "restart": plan["restart"]}
            self.cancel.clear()
            self._save("queued")
            self.thread = threading.Thread(target=self._run, args=(p, plan), daemon=True, name="component-preparation")
            self.thread.start()
            return dict(self.job)

    def _check_owner(self, p, plan):
        from .input_access import verify_active_principal
        admin = self.admin
        with admin.store._lock:
            current = verify_active_principal(admin.store, admin.store._conn, p)
            if current is None:
                raise InvalidInput("本人授权已失效")
            admin._owner(current)
        if admin.settings_version() != plan["settings_version"]:
            raise InvalidInput("配置已变化")

    def _prepare_model(self, p, model):
        admin = self.admin
        if model == "speaker":
            admin.audio_model_download(p, "speaker")
            if admin._speaker_state() != "ready":
                raise InvalidInput("声纹模型未就绪")
        elif model == "semantic":
            search = admin.rt.semantic
            admin.download_search_model(p)
            while search.downloading():
                search.wait_download(1)
            if not search.ready():
                raise InvalidInput("语义检索模型未就绪")
        else:
            downloads = admin.downloads
            if not downloads.is_downloaded(model):
                downloads.start(model, admin.rt.cfg.asr.mirror)
                downloads.wait(model)
            if not downloads.is_downloaded(model):
                raise InvalidInput("转写模型未就绪")

    def _run(self, p, plan):
        admin = self.admin
        try:
            with self.lock:
                self._save("preparing")
            self._check_owner(p, plan)
            if plan["extras"]:
                features.install(admin.rt.cfg, extras=plan["extras"], cancel=self.cancel)
            failed = []
            for model in plan["models"]:
                if self.cancel.is_set():
                    break
                self._check_owner(p, plan)
                with self.lock:
                    self.job["current_model"] = model
                    self._save("preparing")
                try:
                    self._prepare_model(p, model)
                except (InvalidInput, OSError, RuntimeError):
                    failed.append(model)
            with self.lock:
                self.job.pop("current_model", None)
                self.job["failed_models"] = failed
                if self.cancel.is_set():
                    self._save("cancelled")
                    return
                if ("speaker" in failed and "transcription" in plan["selected"]
                        and not admin.rt.enabled("transcription")):
                    # Do not start a new ASR pipeline without its speaker model.
                    # Keep downloaded files available for a retry.
                    self.job["reason"] = "model_download"
                    self._save("failed")
                    return
                self._save("applying")
            with admin._feature_lock, admin._model_lock:
                self._check_owner(p, plan)
                if plan["changes"].get("asr.model") in failed or admin._pending_asr:
                    plan["changes"].pop("asr.model", None)
                if plan["changes"]:
                    result = admin._patch(p, "prepare_features", plan["changes"])
                    self.job["restart_needed"] = result["restart_needed"]
                self.job["applied_version"] = admin.settings_version()
            with self.lock:
                if failed:
                    self.job["reason"] = "model_download"
                    self._save("failed")
                else:
                    self._save("completed")
        except Exception as exc:
            with self.lock:
                self.job["reason"] = type(exc).__name__
                self._save("cancelled" if self.cancel.is_set() else "failed")
