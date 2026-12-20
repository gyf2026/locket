"""Regression tests for review fixes (JSON parsing, privacy filtering, nested tx, health alerts, probe key isolation)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from locket_server.context.organizer import ContextOrganizer, _TRANSIENT_RETRY_RE, _format_llm_error, _matches_llm_error
from locket_server.context.review import fact_feedback
from locket_server.context.service import ContextService
from locket_server.llm import ChatReply, FakeChatClient, FallbackChatClient, LLMError
from locket_server.service import InvalidInput, MemoryService
from locket_server.store import Principal, Store
from locket_server.summarize import parse_json_object


def test_parse_json_object_handles_think_tags_and_fences() -> None:
    text = (
        '<think>Let me output {"bad": 1} first</think>\n'
        "Here is an explanation:\n```text\nnot json\n```\n"
        '```json\n{"items": [{"code": "```py\\nprint(1)\\n```"}]}\n```'
    )
    assert parse_json_object(text) == {"items": [{"code": "```py\nprint(1)\n```"}]}

    raw = '<think>{wrong}</think> Result: {"ok": true} trailing {note}'
    assert parse_json_object(raw) == {"ok": True}


def test_nested_store_tx_savepoint(tmp_path: Path) -> None:
    store = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    try:
        now_iso = datetime(2026, 12, 20, 10, 0, tzinfo=UTC).isoformat()
        with store._tx() as c:
            c.execute("INSERT OR REPLACE INTO app_kv(key, value, updated_at) VALUES ('outer', '1', ?)", (now_iso,))
            with pytest.raises(RuntimeError):
                with store._tx() as inner:
                    inner.execute("INSERT OR REPLACE INTO app_kv(key, value, updated_at) VALUES ('inner', '2', ?)", (now_iso,))
                    raise RuntimeError("boom")
        assert store._query("SELECT value FROM app_kv WHERE key='outer'")[0][0] == "1"
        assert store._query("SELECT value FROM app_kv WHERE key='inner'") == []
    finally:
        store.close()


def test_search_memory_rejects_nul_byte(tmp_path: Path) -> None:
    store = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    try:
        svc = MemoryService(store, UTC)
        with pytest.raises(InvalidInput):
            svc.search_memory_page(Principal("owner", frozenset({"owner"})), "abc\x00def")
    finally:
        store.close()


def test_combined_llm_error_matches_retry_and_no_double_fallback(tmp_path: Path) -> None:
    err = LLMError(
        "POST /chat/completions 返回 HTTP 400: bad；备用模型失败: 无法连接 fb: ConnectError",
        primary_error="POST /chat/completions 返回 HTTP 400: bad",
        fallback_error="无法连接 fb: ConnectError",
    )
    assert _matches_llm_error(_TRANSIENT_RETRY_RE, err)
    formatted = _format_llm_error(err)
    assert "400" in formatted and "备用" in formatted and len(formatted) <= 120

    # Fallback returning non-JSON should NOT trigger a second call to fallback
    class FailPrimary:
        model = "p"

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            raise LLMError("POST /chat/completions 返回 HTTP 503: down")

        def describe(self) -> str:
            return "p"

    class CountingFb:
        model = "fb"
        calls = 0

        def chat(self, messages, tools=None):  # noqa: ANN001, ANN201
            self.calls += 1
            return ChatReply("not json at all")

        def describe(self) -> str:
            return "fb"

    store = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    try:
        ctx = ContextService(store, UTC)
        fb = CountingFb()
        org = ContextOrganizer(ctx, FallbackChatClient(FailPrimary(), fb))
        now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
        with store._tx() as c:
            mid, _ = ctx.repo.insert_material(
                c, source_type="agent", source_client="codex", token_name="codex",
                occurred_at=now, received_at=now, sensitivity="normal",
                body="hello world", organize_pending=True,
                granted_scopes='["work:write"]',
            )
        m = ctx.repo.one("SELECT * FROM ctx_materials WHERE id = ?", (mid,))
        assert m is not None
        with pytest.raises(LLMError, match="合法的 JSON"):
            org._extract(m, "hello world", "", "", None)
        assert fb.calls == 1
    finally:
        store.close()


def test_private_facts_excluded_from_organizer_and_feedback(tmp_path: Path) -> None:
    store = Store(tmp_path / "locket.sqlite3", tmp_path / "audio")
    try:
        ctx = ContextService(store, UTC)
        now = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
        with store._tx() as c:
            fid = int(c.execute(
                "INSERT INTO ctx_facts(type, category, statement, topic_key, event_at, received_at,"
                " state, origin, sensitivity, owner_token, source_client, updated_at)"
                " VALUES ('todo', 'personal', 'secret private task', '', ?, ?, 'confirmed',"
                " 'user_stated', 'normal', 'owner', 'web', ?)",
                (now.isoformat(), now.isoformat(), now.isoformat()),
            ).lastrowid)
            c.execute("INSERT INTO ctx_fact_privacy(fact_id) VALUES (?)", (fid,))
            c.execute(
                "INSERT INTO ctx_fact_edits(fact_id, field, before, after, at, actor, reason) VALUES (?,?,?,?,?,?,?)",
                (fid, "statement", "old", "secret private task", now.isoformat(), "owner", ""),
            )
        assert "secret private task" not in fact_feedback(store)
        org = ContextOrganizer(ctx, FakeChatClient([]))
        assert fid not in org._open_todos_for_scope(set(), "", "normal")
    finally:
        store.close()
