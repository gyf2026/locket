"""Operational state shared by serve, CLI and stdio. Never persist exception messages."""
from __future__ import annotations

import time
from .permissions import has_scope

SCHEMA = """
CREATE TABLE IF NOT EXISTS health_alert(
 id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT NOT NULL, level INTEGER NOT NULL,
 first_at REAL NOT NULL, last_at REAL NOT NULL, recovered_at REAL, version INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS health_active ON health_alert(code) WHERE recovered_at IS NULL;
CREATE TABLE IF NOT EXISTS health_receipt(
 token INTEGER REFERENCES tokens(id) ON DELETE CASCADE, alert INTEGER REFERENCES health_alert(id) ON DELETE CASCADE,
 version INTEGER, action TEXT, until_at REAL, PRIMARY KEY(token,alert));
CREATE TABLE IF NOT EXISTS health_delivery(
 token INTEGER REFERENCES tokens(id) ON DELETE CASCADE, alert INTEGER REFERENCES health_alert(id) ON DELETE CASCADE,
 version INTEGER, channel TEXT, attempted_at REAL, received_at REAL, PRIMARY KEY(token,alert,version,channel));
CREATE INDEX IF NOT EXISTS health_changes ON health_alert(version);
CREATE TABLE IF NOT EXISTS health_task(
 name TEXT PRIMARY KEY, success_at REAL, failures INTEGER DEFAULT 0, next_at REAL);
CREATE TABLE IF NOT EXISTS health_generation(
 material INTEGER PRIMARY KEY REFERENCES ctx_materials(id) ON DELETE CASCADE, generation INTEGER NOT NULL);
CREATE TRIGGER IF NOT EXISTS health_failure AFTER UPDATE OF organize_state ON ctx_materials
 WHEN NEW.organize_state='failed' BEGIN
 INSERT INTO health_generation VALUES(NEW.id,1) ON CONFLICT(material) DO UPDATE SET generation=generation+1;
END;
CREATE TABLE IF NOT EXISTS health_operation(
 token INTEGER REFERENCES tokens(id) ON DELETE CASCADE, request TEXT, material INTEGER, revision INTEGER,
 generation INTEGER, state TEXT, created REAL, PRIMARY KEY(token,request));
CREATE INDEX IF NOT EXISTS health_operation_material ON health_operation(material,state);
CREATE TRIGGER IF NOT EXISTS health_retry_result AFTER UPDATE OF organize_state ON ctx_materials
 WHEN OLD.organize_state='pending' AND NEW.organize_state IN ('done','failed') BEGIN
 UPDATE health_operation SET state=CASE WHEN NEW.organize_state='done' THEN 'completed' ELSE 'failed' END
 WHERE material=NEW.id AND state IN ('queued','running');
END;
"""

IMPACT = {
    "recording_storage": "录音存储空间不足，上传端应保留待补传的录音",
    "storage": "本地写入失败，请检查空间及目录权限",
    "mic": "麦克风采集中断，请核对原设备连接与授权",
    "backlog": "转写积压或失败，请检查录音队列",
    "audio_loss": "检测到丢音，请检查采集负载",
    "preparation": "组件准备未完成，请核对可用空间和依赖后再续办",
    "update": "更新失败，请检查恢复点及依赖",
    "backup": "备份任务失败，请检查可用空间",
    "summary_model": "摘要生成失败，请检查模型及待整理内容",
    "materials": "材料整理重试耗尽，请查看 list_failed_materials",
    "ocr": "受管图片已保存，文字识别失败",
}


def allowed(p):
    return not p.bounded and (has_scope(p, "admin") or has_scope(p, "system:read"))


def _can_act_owner(p):
    return p.token_id is None and "owner" in p.scopes and not p.bounded


def observe(c, code, level, now):
    row = c.execute("SELECT * FROM health_alert WHERE code=? AND recovered_at IS NULL", (code,)).fetchone()
    if not level and not row:
        return
    if row and level and level <= row["level"]:
        c.execute("UPDATE health_alert SET last_at=? WHERE id=?", (now, row["id"]))
        return
    version = c.execute("SELECT coalesce(max(version),0)+1 FROM health_alert").fetchone()[0]
    if not row:
        c.execute("INSERT INTO health_alert(code,level,first_at,last_at,version) VALUES(?,?,?,?,?)",
                  (code, level, now, now, version))
    elif not level:
        c.execute("UPDATE health_alert SET recovered_at=?,version=? WHERE id=?", (now, version, row["id"]))
    else:
        c.execute("UPDATE health_alert SET level=?,last_at=?,version=? WHERE id=?", (level, now, version, row["id"]))


def task(store, name, ok, interval):
    now = time.time()
    with store._tx() as c:
        c.execute("INSERT OR IGNORE INTO health_task(name) VALUES(?)", (name,))
        c.execute("UPDATE health_task SET success_at=coalesce(?,success_at), failures=CASE WHEN ? THEN 0"
                  " ELSE failures+1 END,next_at=? WHERE name=?", (now if ok else None, ok, now+interval, name))
        failures = c.execute("SELECT failures FROM health_task WHERE name=?", (name,)).fetchone()[0]
        observe(c, name, 0 if ok else (2 if name == "backup" or failures >= 3 else 1), now)


def sample(store, runtime):
    now = time.time()
    mic, pipe = runtime.get("mic") or {}, runtime.get("pipeline") or {}
    lost = mic.get("dropped_seconds") or 0
    from .ingest import recording_storage_full
    full = recording_storage_full(store) if runtime.get("audio_enabled", True) else False
    failure = store.write_failure
    with store._tx() as c:
        if failure is not None:
            observe(c, "storage", 2, failure)
        observe(c, "storage", 0, now)
        observe(c, "recording_storage", 2 if full else 0, now)
        observe(c, "mic", int(mic.get("state") == "error"), now)
        observe(c, "backlog", int(bool(pipe.get("retryable")) or pipe.get("queued", 0) >= 20), now)
        observe(c, "audio_loss", 2 if lost > store.last_dropped else 0, now)
        update = runtime.get("update") or {}
        failed = update.get("state") in ("failed", "error") or update.get("operation", {}).get("state") in ("interrupted", "error")
        observe(c, "update", int(failed), now)
        observe(c, "preparation", int(runtime.get("preparation") in ("failed", "interrupted")), now)
        failed_ocr = c.execute("SELECT 1 FROM managed_ocr j JOIN input_events e ON e.id=j.event"
                               " JOIN input_versions v ON e.version=v.id JOIN input_assets a ON a.current_version=v.id"
                               " JOIN input_roots r ON r.id=a.root WHERE r.enabled AND a.present AND j.state='failed'"
                               " AND NOT EXISTS(SELECT 1 FROM input_events n WHERE n.replaces=e.id) LIMIT 1").fetchone()
        observe(c, "ocr", int(bool(failed_ocr)), now)
        exhausted = c.execute("SELECT 1 FROM ctx_materials m LEFT JOIN ctx_material_retries r ON r.material_id=m.id"
                              " WHERE organize_state='failed' AND retry_at IS NULL AND m.id NOT IN"
                              " (SELECT material_id FROM ctx_material_ignores) LIMIT 1").fetchone()
        observe(c, "materials", int(bool(exhausted)), now)
        observe(c, "summary_model", int(bool(runtime.get("summary_error"))), now)
    store.last_dropped = lost
    if store.write_failure == failure:
        store.write_failure = None


def snapshot(store, *, token=None, after=None, limit=50, pending=False):
    now = time.time()
    condition = "a.recovered_at IS NULL" if after is None else "a.version>?"
    params = [token] if after is None else [token, after]
    if pending:
        condition += " AND (r.action IS NULL OR r.until_at<=?)"
        params.append(now)
    rows = store._query("SELECT a.*,r.action,r.until_at FROM health_alert a LEFT JOIN health_receipt r"
                        " ON r.alert=a.id AND r.version=a.version AND r.token IS ? WHERE " + condition +
                        " ORDER BY a.version LIMIT ?", (*params, limit+1))
    items = [{**dict(r), "impact": IMPACT.get(r["code"], "后台任务失败，系统将自动复查")} for r in rows[:limit]]
    result = {"alerts": items, "more": len(rows)>limit, "cursor": items[-1]["version"] if items else after}
    if store.write_failure is not None:
        result["storage"] = IMPACT["storage"]
    if not pending:
        saved = store.get_status()
        prep = saved.get("preparation", {}).get("value", {})
        result["preparation"] = {k:prep[k] for k in ("operation_id","state","reason","restart") if k in prep}
        result["update_operation"] = saved.get("update_operation", {}).get("value")
        result["backup_at"] = saved.get("last_backup", {}).get("value")
        result["tasks"] = [dict(r) for r in store._query("SELECT * FROM health_task ORDER BY name")]
        result["summary"] = {key:value for key,value in saved.get("organize_health", {}).get("value", {}).items()
                             if key in ("last_attempt_at", "last_success_at", "pending")}
        result["materials"] = dict(store._query(
            "SELECT count(*) AS waiting,min(received_at) AS oldest,min(retry_at) AS retry_at FROM ctx_materials m"
            " LEFT JOIN ctx_material_retries r ON r.material_id=m.id WHERE organize_state='pending' OR"
            " (organize_state='failed' AND retry_at IS NOT NULL AND m.id NOT IN (SELECT material_id FROM ctx_material_ignores))")[0])
        if result["materials"]["waiting"] and saved.get("serve", {}).get("value", {}).get("organizer_ready") is False:
            result["materials"]["blocked_by"] = "organizer_model"
    return result


def respond(store, p, alert, version, action, seconds):
    from .service import InvalidInput, PermissionDenied
    from .input_access import verify_active_principal
    with store._tx() as c:
        current = verify_active_principal(store, c, p)
        if not current or not (current.token_id or _can_act_owner(current)) or not allowed(current):
            raise PermissionDenied("需要有效的系统读取授权")
        if not (0 < alert < 2**63 and 0 < version < 2**63) or action not in ("ack", "snooze") or not 1 <= seconds <= 604800 or not c.execute(
                "SELECT 1 FROM health_alert WHERE id=? AND version=? AND recovered_at IS NULL",
                (alert, version)).fetchone():
            raise InvalidInput("提醒已变化或参数无效，请重新读取")
        until = time.time()+seconds if action == "snooze" else None
        if p.token_id is not None:
            c.execute("UPDATE health_delivery SET received_at=? WHERE token=? AND alert=? AND version=?",
                      (time.time(), p.token_id, alert, version))
        c.execute("DELETE FROM health_receipt WHERE token IS ? AND alert=?", (p.token_id, alert))
        c.execute("INSERT INTO health_receipt VALUES(?,?,?,?,?)", (p.token_id, alert, version, action, until))
    return {"action": action, "until_at": until}


def read(store, p, after=None, limit=30, *, pending=False):
    from .input_access import verify_active_principal
    from .service import PermissionDenied, InvalidInput
    if not 1 <= limit <= 100 or (after is not None and not 0 <= after < 2**63):
        raise InvalidInput("无效的游标或页大小")
    with store._lock:
        current = verify_active_principal(store, store._conn, p)
        if not current or not allowed(current) or not allowed(p):
            raise PermissionDenied("需要未限定项目的 system:read 或 admin")
        result = snapshot(store, token=p.token_id, after=after, limit=limit, pending=pending)
        if not pending and p.token_id:
            for item in result["alerts"]:
                item["delivery"] = [dict(row) for row in store._query(
                    "SELECT channel,attempted_at,received_at,NULL AS visible_at FROM health_delivery"
                    " WHERE token=? AND alert=? AND version<=? ORDER BY attempted_at DESC LIMIT 2",
                    (p.token_id, item["id"], item["version"]))]
        return result


def delivery(store, p, channel):
    """Reserve a delivery once across processes. An attempt is not proof the user saw it."""
    result = read(store, p, pending=True, limit=100)
    if not result["alerts"] or not p.token_id or store.write_failure:
        return result
    from .input_access import verify_active_principal
    from .service import PermissionDenied
    with store._tx() as c:
        current = verify_active_principal(store, c, p)
        if not current or not allowed(current):
            raise PermissionDenied("系统读取授权已变化")
        now = time.time()
        items = []
        for item in snapshot(store, token=p.token_id, pending=True, limit=100)["alerts"]:
            changed = c.execute(
                "INSERT INTO health_delivery VALUES(?,?,?,?,?,NULL)"
                " ON CONFLICT(token,alert,version,channel) DO UPDATE SET attempted_at=excluded.attempted_at,"
                " received_at=NULL WHERE attempted_at < ?",
                (p.token_id, item["id"], item["version"], channel, now, item["until_at"] or 0)).rowcount
            if changed:
                items.append(item)
                if channel == "tool" and len(items) == 3:
                    break
        return {"alerts": items, "more": len(items) == 3, "action": "get_health"}


def retry(store, p, key, material=None, version=None):
    """Compare and enqueue one failure atomically. Polling a key never requeues."""
    from .input_access import verify_active_principal
    from .service import PermissionDenied, InvalidInput
    if not key.strip() or len(key) > 100:
        raise InvalidInput("需要有效的操作编号")
    with store._tx() as c:
        current = verify_active_principal(store, c, p)
        if not current or not (current.token_id or _can_act_owner(current)) or current.bounded or not has_scope(current, "admin"):
            raise PermissionDenied("需要未限定项目的管理员授权")
        args = (p.token_id, key)
        old = c.execute("SELECT * FROM health_operation WHERE token IS ? AND request=?", args).fetchone()
        if old:
            if (old["revision"] != current.revision or (material is not None and material != old["material"])
                    or (version is not None and version != old["generation"])):
                raise InvalidInput("授权已变化或操作编号冲突")
            material = old["material"]
        elif material is None or version is None or not 0 <= version < 2**63 or not 0 < material < 2**63:
            raise InvalidInput("没有该操作，请先查询失败材料和版本")
        else:
            changed = c.execute("UPDATE ctx_materials SET organize_state='pending',organize_error=NULL"
                                " WHERE id=? AND organize_state='failed' AND id NOT IN"
                                " (SELECT material_id FROM ctx_material_ignores) AND ?=coalesce("
                                "(SELECT generation FROM health_generation WHERE material=?),0)",
                                (material, version, material)).rowcount
            if not changed:
                raise InvalidInput("材料已变化，请重新诊断")
            c.execute("INSERT INTO health_operation VALUES(?,?,?,?,?,?,?)",
                      (*args, material, current.revision, version, "queued", time.time()))
        row = c.execute("SELECT organize_state FROM ctx_materials WHERE id=?", (material,)).fetchone()
        state = (old["state"] if old else "queued") if row else "unavailable"
        return {"operation_id": key, "material_id": material, "state": state, "replayed": bool(old)}
