"""Rank scoped IDs only. Fetch content for the requested page after fusion."""
import logging

from .store import MEMORY_AT

log = logging.getLogger(__name__)


def hybrid_page(store, semantic, query, since, until, limit, offset, kinds, mem_kinds,
                topic, person, source, filters, k):
    def memories(terms):
        clauses, params = store.memory_conditions(terms, since, until, mem_kinds, topic, person, source, filters)
        return " AND ".join(clauses) or "1", params

    def matches(terms):
        where, params = memories(terms)
        return store._query(f"SELECT m.id,{MEMORY_AT} FROM memories m JOIN sources src ON src.id=m.source_id"
                            f" WHERE {where} ORDER BY 2 DESC,1 DESC", params)

    times = {f"m:{mid}": stamp for mid, stamp in matches([])}
    try:
        hits = semantic.query(query, limit=None, allowed={int(key[2:]) for key in times})
    except Exception as exc:
        # A broken local model must leave keyword search available.
        log.warning("语义检索失败，使用关键词 (%s)", type(exc).__name__)
        hits = []
    if not hits:
        return store.search_page(query, since, until, limit, kinds, topic, person, source,
                                 offset=offset, filters=filters)

    terms = query.split()
    keywords = {}
    segment_where, segment_params = "0", []
    if (not kinds or "segment" in kinds) and not topic and not person and (not source or not kinds):
        clauses, segment_params = store.segment_conditions(terms, since, until, person, source, filters)
        segment_where = " AND ".join(clauses)
        for sid, stamp in store._query("SELECT s.id,s.started_at FROM segments s JOIN sources src ON src.id=s.source_id"
                                       f" WHERE {segment_where} ORDER BY 2 DESC,1 DESC", segment_params):
            keywords[f"s:{sid}"] = stamp
    keywords.update({f"m:{mid}": stamp for mid, stamp in matches(terms)})
    times.update(keywords)
    # Truncating either list before fusion can change earlier pages when offset grows.
    scores = {}
    for ranking in (sorted(keywords, key=keywords.get, reverse=True), [f"m:{mid}" for mid, _ in hits]):
        for i, key in enumerate(ranking):
            if key in times:
                scores[key] = scores.get(key, 0.0) + 1 / (k + i)
    ordered = sorted(scores, key=lambda key: (scores[key], times[key]), reverse=True)
    page = ordered[offset:offset + limit]
    ids = [int(key[2:]) for key in page if key.startswith("m:")]
    items = store.search("", since, until, limit, mem_kinds, topic, person, source, ids=ids, filters=filters)
    segments = [int(key[2:]) for key in page if key.startswith("s:")]
    if segments:
        items.extend(store._segments_where(f"({segment_where}) AND s.id IN ({','.join('?' * len(segments))})",
                                           [*segment_params, *segments], limit, with_dimensions=True))
    by_id = {item.id: item for item in items}
    return [by_id[key] for key in page if key in by_id], len(ordered) > offset + limit
