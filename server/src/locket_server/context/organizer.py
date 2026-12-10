"""后台整理:把待整理的材料(自由文本、语音转写整理出的记忆)交给 LLM 提议事实,再由程序校验发布。

原则:模型只提议。发布时由程序校验类型、时间、权限与对象,结果一律是 proposed + organizer_inferred,
永远不会自动变成 confirmed。整理失败的材料标记 failed,可重试;读取仍返回已有结果。
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any

from ..llm import ChatClient, LLMError
from ..sanitize import sanitize_text
from ..store import Principal
from ..summarize import parse_json_object
from ..timeutil import from_iso, to_iso
from .schema import ENTITY_KINDS, FACT_TYPE_CATEGORY, FACT_TYPES
from .service import FUTURE_SLACK, MAX_NAME, MAX_STATEMENT, ContextService

log = logging.getLogger(__name__)

ORGANIZER_NAME = "locket-organizer"
BATCH = 5
MAX_ITEMS_PER_MATERIAL = 12

PROMPT = f"""你是 Locket 的上下文整理助手。下面是一段材料(用户说过的话、某个 Agent 的上报或备注)及其发生时间,以及系统里已有的活跃对象列表(如有)。
请抽取其中值得长期记住、以后可能被查询的事实,只输出一个 JSON 对象,不要输出其他文字:
{{"items": [{{"type": "...", "statement": "一句话", "entities": [{{"name": "...", "kind": "person|project|place|event|topic|other", "attrs": {{"可选短属性名": "值"}}, "aliases": ["同一对象的其他称呼"]}}],
"event_at": "ISO 8601 或空", "due_at": "ISO 8601 或空", "topic_key": "同一件事的稳定短标识或空"}}],
"alias_proposals": [{{"entity": "已有对象规范名", "alias": "材料中的新别名"}}]}}

type 只能是: {", ".join(FACT_TYPES)}。
要求:
1. 只写材料里有依据的内容;不要推断、不要补全没说过的细节。没有值得记的内容就输出 {{"items": []}}。
2. statement 用材料的主要语言,一句话,包含谁、做什么、结果;不写密钥、口令、代码或大段原文。
3. entities 只列材料里明确出现的人、项目、地点;若明显指向「已有对象」里的某一个,优先使用该已有规范名,并在 aliases / alias_proposals 里列出新称呼(不要强行合并同名但可能不同的人);attrs 只填材料明确给出的客观属性(如关系、职位、仓库地址),没有就留空。
4. event_at 是这件事发生(或被说出)的时间;材料没说就留空,由系统取材料的发生时间。未来的约定、截止时间写 due_at。
5. 同一件事后续改期或更新时保持 topic_key 一致(如 dinner-wang-2026-12)。
6. 最多 {MAX_ITEMS_PER_MATERIAL} 条。"""


class ContextOrganizer:
    def __init__(
        self, ctx: ContextService, chat: ChatClient | None, rules: dict[str, str] | None = None,
    ) -> None:
        self.ctx = ctx
        self.chat = chat
        self.rules = dict(rules or {})
        self.lock = threading.Lock()
        self.principal = Principal(ORGANIZER_NAME, frozenset({"owner"}))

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
        if self.chat is None:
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
                    c.execute("UPDATE ctx_materials SET organize_state = 'failed', organize_error = ? WHERE id = ?",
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

    def _organize(self, m: Any) -> None:
        system_prompt = PROMPT
        extra = [f"[{k}]\n{v.strip()}" for k, v in self.rules.items() if isinstance(v, str) and v.strip()]
        if extra:
            system_prompt = system_prompt + "\n\n整理补充规则:\n" + "\n\n".join(extra)
        known_block = self._known_entities_block()
        reply = self.chat.chat([  # type: ignore[union-attr]
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"{known_block}材料发生时间: {m['occurred_at']}\n"
                    f"来源: {m['source_type']}/{m['source_client']}\n\n{m['body']}"
                ),
            },
        ])
        data = parse_json_object(reply.content or "")
        if data is None or not isinstance(data.get("items"), list):
            raise ValueError("模型没有返回合法的 JSON")
        now = self.ctx._now()
        occurred = from_iso(m["occurred_at"])
        items = [self._validate(raw, i, occurred, now, m["sensitivity"]) for i, raw in
                 enumerate(data["items"][:MAX_ITEMS_PER_MATERIAL])]
        items = [it for it in items if it is not None]
        vis = self.ctx.visibility(self.principal)
        with self.ctx.store._tx() as c:
            for it in items:
                res = self.ctx._store_item(
                    c, self.principal, it, int(m["id"]), now, m["source_client"], vis,
                    origin="organizer_inferred", lenient=True,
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
            for prop in (data.get("alias_proposals") or [])[:10]:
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
        self.ctx._index_pending()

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
            if not isinstance(e, dict) or not str(e.get("name", "")).strip():
                continue
            name, _ = sanitize_text(str(e["name"]).strip())
            if not name:
                continue
            name = name[:MAX_NAME]
            kind = str(e.get("kind") or "other")
            ents.append({
                "name": name,
                "id": None,
                "kind": kind if kind in ENTITY_KINDS else "other",
                "attrs": self._clean_attrs(e.get("attrs")),
                "aliases": self._clean_aliases(e.get("aliases"), name, norm),
            })

        return {
            "idx": idx, "type": ftype, "statement": statement[:MAX_STATEMENT],
            "topic_key": norm(str(raw.get("topic_key") or ""))[:80], "event_at": event_at, "due_at": due_at,
            "sensitivity": mat_sens, "entities": ents, "supersedes": None, "confirmed": False,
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

