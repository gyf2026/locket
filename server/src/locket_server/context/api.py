"""管理后台(网页)用的上下文接口。调用方是控制台令牌,等同用户本人。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..service import InvalidInput, MemoryService
from ..store import Principal
from .propagation import apply_term_propagation, preview_term_propagation, undo_propagation_batch
from .review import decide_project, decide_transcript, delete_person, people_directory, reject_selected, review_queue

Handler = Callable[[Principal, dict[str, Any]], Any]


def _i(body: dict[str, Any], key: str, default: int | None = None) -> int | None:
    v = body.get(key, default)
    if v in (None, ""):
        return default
    if isinstance(v, bool):
        raise InvalidInput(f"{key} 应为整数")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise InvalidInput(f"{key} 应为整数") from None


def _need(body: dict[str, Any], key: str) -> int:
    v = _i(body, key)
    if v is None:
        raise InvalidInput(f"缺少 {key}")
    return v


def _csv(body: dict[str, Any], key: str) -> list[str] | None:
    v = body.get(key)
    if isinstance(v, list):
        return [str(x) for x in v] or None
    if isinstance(v, str) and v.strip():
        return [x.strip() for x in v.split(",") if x.strip()]
    return None


def _flag(body: dict[str, Any], key: str) -> bool:
    v = body.get(key)
    return v is True or str(v).lower() in {"1", "true", "yes"}


def _int_ids(body: dict[str, Any], key: str) -> list[int]:
    raw = body.get(key)
    if not isinstance(raw, list) or not raw:
        raise InvalidInput(f"{key} 应为非空整数列表")
    out: list[int] = []
    for item in raw:
        if type(item) is not int or item <= 0:
            raise InvalidInput(f"{key} 只能包含正整数")
        out.append(item)
    return out


def context_routes(service: MemoryService) -> list[tuple[str, str, Handler]]:
    c = service.context

    def facts(p: Principal, b: dict[str, Any]) -> dict[str, Any]:
        from ..input_dimensions import parse_filters
        return c.query_facts(
            p, entity=str(b.get("entity") or ""), entity_id=_i(b, "entity_id"), kind=str(b.get("kind") or ""),
            with_entities=_csv(b, "with"), types=_csv(b, "types"), states=_csv(b, "states"),
            since=b.get("since") or None, until=b.get("until") or None, text=str(b.get("q") or ""),
            include_closed=_flag(b, "include_closed"), limit=_i(b, "limit", 30) or 30, cursor=str(b.get("cursor") or ""),
            intent=str(b.get("intent") or ""), filters=parse_filters(b.get("filters")), journal_projects=b.get("view") == "projects",
        )

    return [
        ("GET", "/context/people", lambda p, b: people_directory(c, p, _i(b, "offset", 0) or 0)),
        ("POST", "/context/person/delete", lambda p, b: delete_person(c, p, _need(b, "entity_id"))),
        ("GET", "/context/review", lambda p, b: review_queue(
            c, p, history=_flag(b, "history"), offset=_i(b, "offset", 0) or 0)),
        ("POST", "/context/review/transcript", lambda p, b: decide_transcript(
            c, p, review_id=_i(b, "id"), segment_id=_i(b, "segment_id"),
            action=str(b.get("action") or ""), reading=b.get("reading"), expected=b.get("expected"))),
        ("POST", "/context/review/project", lambda p, b: decide_project(
            c, p, _need(b, "id"), str(b.get("action") or ""))),
        ("POST", "/context/review/reject_selected", lambda p, b: reject_selected(c, p, b.get("items"))),
        ("GET", "/context/facts", facts),
        ("GET", "/context/fact", lambda p, b: c.get_fact(p, _need(b, "fact_id"))),
        ("POST", "/context/fact", lambda p, b: c.create_manual_fact(p, b)),
        ("GET", "/context/entities", lambda p, b: c.list_entities(
            p, kind=str(b.get("kind") or ""), text=str(b.get("q") or ""), formal=_flag(b, "formal"))),
        ("GET", "/context/evidence", lambda p, b: c.get_evidence(p, _need(b, "id"))),
        ("GET", "/context/changes", lambda p, b: c.list_changes(p, since_seq=_i(b, "since_seq", 0) or 0,
                                                                  limit=_i(b, "limit", 50) or 50)),
        ("GET", "/context/handoff", lambda p, b: c.get_handoff(
            p, project=str(b.get("project") or ""), entity_id=_i(b, "entity_id"),
            requirement_offset=_i(b, "requirement_offset", 0) or 0)),
        ("GET", "/context/duplicates", lambda p, b: c.duplicate_suspects(p)),
        ("GET", "/context/metrics", lambda p, b: c.metrics_summary(p, _i(b, "days", 7) or 7)),
        ("GET", "/context/materials/status", lambda p, b: c.material_stats(
            p, counts_only=_flag(b, "counts"), ignored=_flag(b, "ignored"), offset=_i(b, "offset", 0) or 0)),
        ("POST", "/context/materials/ignore", lambda p, b: c.set_material_ignored(p, b.get("id"), ignored=True)),
        ("POST", "/context/materials/restore", lambda p, b: c.set_material_ignored(p, b.get("id"), ignored=False)),
        ("GET", "/context/merge_candidates", lambda p, b: c.list_merge_candidates(p, _i(b, "limit", 50) or 50)),
        ("GET", "/context/fact/edits", lambda p, b: c.get_fact_edits(p, _need(b, "fact_id"))),
        ("POST", "/context/confirm", lambda p, b: c.confirm_fact(
            p, _need(b, "fact_id"), action=str(b.get("action") or "confirm"), note=str(b.get("note") or ""),
            statement=b.get("statement"), person_name=b.get("person_name"))),
        ("POST", "/context/fact/update", lambda p, b: c.update_fact(
            p, _need(b, "fact_id"), statement=b.get("statement"), state=b.get("state"), due_at=b.get("due_at"),
            sensitivity=b.get("sensitivity"), reason=str(b.get("reason") or ""), person_name=b.get("person_name"))),
        ("POST", "/context/fact/delete", lambda p, b: c.delete_fact(p, _need(b, "fact_id"))),
        ("POST", "/context/retry_failed", lambda p, b: (
            c.retry_failed_materials(p, _need(b, "id"), ids=_int_ids(b, "ids"))
            if (b.get("id") is not None and b.get("ids") is not None)
            else c.retry_failed_materials(p, ids=_int_ids(b, "ids"))
            if b.get("ids") is not None
            else c.retry_failed_materials(p, _need(b, "id") if b.get("id") is not None else None)
        )),
        ("POST", "/context/entity/alias", lambda p, b: c.confirm_alias(p, _need(b, "entity_id"), str(b.get("alias") or ""))),
        ("POST", "/context/entity/update", lambda p, b: c.update_entity(
            p, _need(b, "entity_id"), name=b.get("name"), attrs=b.get("attrs"))),
        ("POST", "/context/entity/merge", lambda p, b: c.merge_entities(p, _need(b, "keep"), _need(b, "drop"))),
        ("POST", "/context/propagation/preview", lambda p, b: preview_term_propagation(
            c.store, c, p,
            old_term=str(b.get("old_term") or ""),
            new_term=str(b.get("new_term") or ""),
            exclude_memory_id=str(b.get("exclude_memory_id") or "") or None,
            exclude_fact_id=_i(b, "exclude_fact_id"),
            exclude_segment_id=_i(b, "exclude_segment_id"),
        )),
        ("POST", "/context/propagation/apply", lambda p, b: apply_term_propagation(
            c.store, c, p,
            old_term=str(b.get("old_term") or ""),
            new_term=str(b.get("new_term") or ""),
            include_human_edited=_flag(b, "include_human_edited"),
            scopes=_csv(b, "scopes"),
            exclude_memory_id=str(b.get("exclude_memory_id") or "") or None,
            exclude_fact_id=_i(b, "exclude_fact_id"),
            exclude_segment_id=_i(b, "exclude_segment_id"),
            reason=str(b.get("reason") or ""),
        )),
        ("POST", "/context/propagation/undo", lambda p, b: undo_propagation_batch(
            c.store, c, p, batch_id=str(b.get("batch_id") or ""),
        )),
        ("POST", "/context/feedback", lambda p, b: c.mark_feedback(p, _need(b, "query_id"), str(b.get("verdict") or ""))),
        ("POST", "/context/report", lambda p, b: c.report(
            p, items=b.get("items"), text=str(b.get("text") or ""), occurred_at=b.get("occurred_at") or None,
            sensitivity=str(b.get("sensitivity") or "normal"), client="web", source_type="web")),
    ]
