"""后台整理:把待整理的材料(自由文本、结构化上报提示、语音转写整理出的记忆)交给 LLM 提议事实,再由程序校验发布。

原则:模型只提议。发布时由程序校验类型、时间、权限与对象,结果一律是 proposed + organizer_inferred,
永远不会自动变成 confirmed。写上限来自「材料上报时的权限快照(granted_scopes)」,而不是整理器自身的
owner 身份,从而消除权限洗白。整理失败的材料标记 failed,可重试;读取仍返回已有结果。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any

from ..context_rules import BASE_RULE_KEY, DEFAULT_CONTEXT_RULES
from ..llm import ChatClient, LLMError
from ..sanitize import sanitize_text
from ..store import Principal
from ..summarize import parse_json_object
from ..timeutil import from_iso, to_iso
from .schema import ENTITY_KINDS, FACT_TYPE_CATEGORY, FACT_TYPES, SENSITIVITIES
from .service import FUTURE_SLACK, MAX_ITEMS, MAX_NAME, MAX_STATEMENT, ContextService

log = logging.getLogger(__name__)

ORGANIZER_NAME = "locket-organizer"
BATCH = 5
STRUCTURED_BATCH = 12

PROMPT = DEFAULT_CONTEXT_RULES.get(BASE_RULE_KEY, "")


class ContextOrganizer:
    def __init__(
        self, ctx: ContextService, chat: ChatClient | None, rules: dict[str, str] | None = None,
    ) -> None:
        self.ctx = ctx
        self._chat = chat
        self.rules = dict(rules or {})
        self.lock = threading.Lock()
        self.principal = Principal(ORGANIZER_NAME, frozenset({"owner"}))
        self.ctx.organizer_ready = chat is not None

    @property
    def chat(self) -> ChatClient | None:
        return self._chat

    @chat.setter
    def chat(self, value: ChatClient | None) -> None:
        self._chat = value
        # 让材料状态接口能反映整理模型是否已配置。
        self.ctx.organizer_ready = value is not None

    def tick(self, now: datetime | None = None) -> dict[str, int | None | bool]:
        if not self.lock.acquire(blocking=False):
            return {"organized": None, "failed": None, "busy": True}
        try:
            return self.run_once()
        finally:
            self.lock.release()

    def retry_failed(self) -> int:
        with self.ctx.store._tx() as c:
            return c.execute(
                "UPDATE ctx_materials SET organize_state = 'pending', organize_error = NULL"
                " WHERE organize_state = 'failed'").rowcount

    def run_once(self, limit: int = BATCH) -> dict[str, int | None | bool]:
        if self._chat is None:
            return {"organized": None, "failed": None, "busy": False}
        rows = self.ctx.repo.q(
            "SELECT * FROM ctx_materials WHERE organize_state = 'pending' ORDER BY id LIMIT ?", (limit,))
        done = failed = 0
        for m in rows:
            try:
                self._organize(m)
                done += 1
            except Exception as err:  # noqa: BLE001 - 任何失败都只标记材料,不影响其他材料与读取
                failed += 1
                log.warning("整理材料 %s 失败: %s", m["id"], type(err).__name__)
                with self.ctx.store._tx() as c:
                    c.execute("UPDATE ctx_materials SET organize_state = 'failed', organize_error = ?"
                              " WHERE id = ? AND organize_state = 'pending'",
                              (type(err).__name__ + (": " + str(err)[:120] if isinstance(err, LLMError) else ""),
                               m["id"]))
        return {"organized": done, "failed": failed, "busy": False}

    def _known_entities_block(self) -> str:
        ents = self.ctx.repo.q(
            "SELECT id, kind, canonical_name FROM ctx_entities WHERE status = 'active' ORDER BY updated_at DESC LIMIT 60",
        )
        if not ents:
            return ""
        alias_map: dict[int, list[str]] = {}
        for r in self.ctx.repo.q("SELECT entity_id, alias FROM ctx_aliases WHERE confirmed = 1 ORDER BY id"):
            alias_map.setdefault(int(r["entity_id"]), []).append(str(r["alias"]))
        lines = []
        for e in ents:
            als = alias_map.get(int(e["id"]), [])
            al_txt = f" [别名: {', '.join(als[:5])}]" if als else ""
            lines.append(f"- {e['canonical_name']} ({e['kind']}){al_txt}")
        return "已有活跃对象:\n" + "\n".join(lines) + "\n\n"

    def _system_prompt(self) -> str:
        """以 context_rules 的 fact_extraction 为基座,叠加其余规则与用户覆盖。"""
        rules = dict(DEFAULT_CONTEXT_RULES)
        rules.update({k: v for k, v in self.rules.items() if isinstance(v, str) and v.strip()})
        base = rules.get(BASE_RULE_KEY) or PROMPT
        extras = [f"[{k}]\n{v.strip()}" for k, v in rules.items()
                  if k != BASE_RULE_KEY and isinstance(v, str) and v.strip()]
        if extras:
            base = base + "\n\n整理补充规则:\n" + "\n\n".join(extras)
        return base

    @staticmethod
    def _granted_scopes(m: Any) -> frozenset[str] | None:
        """读取材料上报时的权限快照。旧材料(无快照)返回 None,沿用整理器 owner 视角。"""
        try:
            raw = m["granted_scopes"]
        except (KeyError, IndexError):
            raw = ""
        if not raw:
            return None
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return None
        return frozenset(str(x) for x in data) if isinstance(data, list) else None

    def _extract(self, m: Any, body: str, system_prompt: str, known_block: str, reported: list[dict]) -> dict:
        if reported:
            system_prompt += (
                "\n以下是本批结构化上报。提议事实来自其中一条时，返回该条的 report_index"
                "（从 0 开始）；来自自由文本时省略该字段。逐条检查，保留各条独立事实。"
            )
            body += "\n\n结构化上报字段（按上面的顺序）:\n" + json.dumps(reported, ensure_ascii=False)
        reply = self._chat.chat([  # type: ignore[union-attr]
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"{known_block}材料发生时间: {m['occurred_at']}\n"
                    f"来源: {m['source_type']}/{m['source_client']}\n\n{body}"
                ),
            },
        ])
        data = parse_json_object(reply.content or "")
        if data is None or not isinstance(data.get("items"), list):
            raise ValueError("模型没有返回合法的 JSON")
        if len(data["items"]) > MAX_ITEMS + STRUCTURED_BATCH:
            raise ValueError("模型返回的事实数量超限")
        return data

    def _organize(self, m: Any) -> None:
        system_prompt = self._system_prompt()
        known_block = self._known_entities_block()
        reported = json.loads(m["reported_items"])
        body = m["body"]
        structured_body = "\n".join(item["hint"] for item in reported)
        batches = [(body, reported)]
        if len(reported) > STRUCTURED_BATCH:
            chunks = [reported[i:i + STRUCTURED_BATCH] for i in range(0, len(reported), STRUCTURED_BATCH)]
            batches = [("\n".join(item["hint"] for item in chunk), chunk) for chunk in chunks]
            free_text = body[len(structured_body):].strip()
            if free_text:
                batches.append((free_text, []))
        now = self.ctx._now()
        occurred = from_iso(m["occurred_at"])
        items, alias_proposals = [], []
        for batch_body, sources in batches:
            data = self._extract(m, batch_body, system_prompt, known_block, sources)
            for raw in data["items"]:
                if not isinstance(raw, dict):
                    continue
                source = self._reported_source(raw, sources)
                if (source is None and len(data["items"]) == len(sources) == 1
                        and batch_body == sources[0]["hint"] and raw.get("type") == sources[0]["type"]):
                    source = sources[0]
                if source is not None:
                    raw = {**raw, **{key: source[key] for key in ("event_at", "due_at", "topic_key") if source[key]}}
                item = self._validate(raw, len(items), occurred, now, m["sensitivity"])
                if item is not None:
                    item["reported_topic"] = bool(source and source["topic_key"])
                    items.append(item)
            if isinstance(data.get("alias_proposals"), list):
                alias_proposals.extend(data["alias_proposals"][:10])
        granted = self._granted_scopes(m)
        vis = self.ctx.visibility(self.principal)
        dropped = 0
        with self.ctx.store._tx() as c:
            if not c.execute("SELECT 1 FROM ctx_materials WHERE id = ? AND organize_state = 'pending'",
                             (m["id"],)).fetchone():
                return
            for it in items:
                if granted is not None:
                    cat = FACT_TYPE_CATEGORY[it["type"]]
                    if f"{cat}:write" not in granted or (
                            it["sensitivity"] == "sensitive" and "sensitive:write" not in granted):
                        dropped += 1
                        continue  # 权限洗白拦截:越权类别/敏感事实丢弃,不计入本批失败
                res = self.ctx._store_item(
                    c, self.principal, it, int(m["id"]), now, m["source_client"], vis,
                    origin="organizer_inferred", lenient=True, granted_scopes=granted, snippet=it.get("snippet", ""),
                    owner_token=m["token_name"] or "",
                )
                for ref, info in zip(it["entities"], res.get("entities") or []):
                    if not info.get("linked", True) or not info.get("id"):
                        continue
                    eid = int(info["id"])
                    if ref.get("attrs"):
                        cur = self.ctx.repo.entity(eid)
                        if cur is not None:
                            existing = json.loads(cur["attrs"] or "{}")
                            merged = {**{k: v for k, v in ref["attrs"].items() if k not in existing}, **existing}
                            if merged != existing:
                                c.execute(
                                    "UPDATE ctx_entities SET attrs = ?, updated_at = ? WHERE id = ?",
                                    (json.dumps(merged, ensure_ascii=False), to_iso(now), eid),
                                )
                    for al in ref.get("aliases") or []:
                        self.ctx.repo.add_alias(c, eid, al, origin="organizer", confirmed=False)
            for prop in alias_proposals:
                if not isinstance(prop, dict):
                    continue
                ent_name, _ = sanitize_text(str(prop.get("entity") or "").strip())
                al_name, _ = sanitize_text(str(prop.get("alias") or "").strip())
                if not ent_name or not al_name:
                    continue
                r = self.ctx.resolver.resolve(ent_name[:MAX_NAME], vis)
                if r.status == "resolved" and r.entity is not None:
                    self.ctx.repo.add_alias(
                        c, int(r.entity["id"]), al_name[:MAX_NAME], origin="organizer", confirmed=False,
                    )
            c.execute("UPDATE ctx_materials SET organize_state = 'done', organized_at = ?, organize_error = NULL"
                      " WHERE id = ?", (to_iso(now), m["id"]))
        if dropped:
            log.info("材料 %s 有 %s 条提议因超出上报权限快照被丢弃", m["id"], dropped)
        self.ctx._index_pending()

    @staticmethod
    def _reported_source(raw: dict, sources: list[dict]) -> dict | None:
        index = raw.get("report_index")
        if type(index) is int and 0 <= index < len(sources) and sources[index]["type"] == raw.get("type"):
            return sources[index]
        exact = [source for source in sources if source["type"] == raw.get("type")
                 and source["statement"] == raw.get("statement")]
        return exact[0] if len(exact) == 1 else None

    @staticmethod
    def _clean_attrs(raw: Any) -> dict[str, str]:
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in raw.items():
            if len(out) >= 8:
                break
            if not isinstance(v, (str, int, float, bool)):
                continue
            ks, _ = sanitize_text(str(k).strip())
            vs, _ = sanitize_text(str(v).strip())
            if ks and vs:
                out[ks[:32]] = vs[:120]
        return out

    @staticmethod
    def _clean_aliases(raw: Any, canonical: str, norm_fn: Any) -> list[str]:
        if not isinstance(raw, list):
            return []
        cn = norm_fn(canonical)
        seen: set[str] = {cn} if cn else set()
        out: list[str] = []
        for item in raw:
            if len(out) >= 5 or not isinstance(item, str):
                break
            al, _ = sanitize_text(item.strip())
            al = al[:MAX_NAME]
            na = norm_fn(al)
            if al and na and na not in seen:
                seen.add(na)
                out.append(al)
        return out

    def _validate(self, raw: Any, idx: int, occurred: datetime, now: datetime, mat_sens: str) -> dict[str, Any] | None:
        """程序校验:丢弃不合规的提议,而不是修补它。"""
        if not isinstance(raw, dict):
            return None
        ftype = str(raw.get("type", "")).strip()
        if ftype not in FACT_TYPE_CATEGORY:
            return None
        statement, _ = sanitize_text(str(raw.get("statement", "")).strip())
        if not statement:
            return None
        snippet, _ = sanitize_text(str(raw.get("snippet") or "").strip())
        snippet = (snippet or statement)[:MAX_STATEMENT]
        try:
            event_at = self.ctx._time(raw.get("event_at") or None, "event_at") or occurred
            due_at = self.ctx._time(raw.get("due_at") or None, "due_at")
        except Exception:  # noqa: BLE001
            return None
        if event_at > now + FUTURE_SLACK:
            event_at = occurred  # 模型把未来时间当作事件时间:退回材料的发生时间
        from .repo import norm

        ents = []
        for e in raw.get("entities") or []:
            if isinstance(e, str):
                e = {"name": e}
            if not isinstance(e, dict):
                continue
            eid = e.get("id")
            name_raw = str(e.get("name") or "").strip()
            if not name_raw and not eid:
                continue
            name = ""
            if name_raw:
                name, _ = sanitize_text(name_raw)
                name = name[:MAX_NAME]
            kind = str(e.get("kind") or "other")
            ents.append({
                "name": name,
                "id": int(eid) if eid else None,
                "kind": kind if kind in ENTITY_KINDS else "other",
                "attrs": self._clean_attrs(e.get("attrs")),
                "aliases": self._clean_aliases(e.get("aliases"), name, norm),
            })

        # 敏感由模型判定;缺省回退材料敏感度;材料本身敏感时不可降级为 normal。
        sens = str(raw.get("sensitivity") or "").strip()
        if sens not in SENSITIVITIES:
            sens = mat_sens
        if mat_sens == "sensitive":
            sens = "sensitive"
        return {
            "idx": idx, "type": ftype, "statement": statement[:MAX_STATEMENT], "snippet": snippet,
            "topic_key": norm(str(raw.get("topic_key") or ""))[:80], "event_at": event_at, "due_at": due_at,
            "sensitivity": sens, "entities": ents, "supersedes": None, "confirmed": False,
        }


def sync_voice_memories(ctx: ContextService, limit: int = 50) -> int:
    """把语音转写整理出的记忆(摘要、交谈)作为材料入库,等待上下文整理。用游标保证只入一次。"""
    store = ctx.store
    row = ctx.repo.one("SELECT value FROM ctx_state WHERE key = 'voice_cursor'")
    cursor = int(row[0]) if row else 0
    rows = ctx.repo.q(
        "SELECT m.id, m.created_at, m.covers_from, m.text, s.name AS source_name FROM memories m"
        " JOIN sources s ON s.id = m.source_id WHERE m.id > ? AND m.kind IN ('summary','conversation')"
        " AND s.kind IN ('device','mic','file') ORDER BY m.id LIMIT ?", (cursor, limit))
    if not rows:
        return 0
    added = 0
    with store._tx() as c:
        for r in rows:
            body, _ = sanitize_text((r["text"] or "").strip())
            if body:
                occurred = from_iso(r["covers_from"] or r["created_at"])
                _, created = ctx.repo.insert_material(
                    c, source_type="voice", source_client=r["source_name"] or "", token_name="voice",
                    occurred_at=occurred, received_at=from_iso(r["created_at"]), sensitivity="normal", body=body,
                    organize_pending=True)
                added += int(created)
        c.execute("INSERT OR REPLACE INTO ctx_state(key, value) VALUES ('voice_cursor', ?)", (str(rows[-1]["id"]),))
    return added
