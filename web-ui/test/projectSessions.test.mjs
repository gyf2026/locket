import test from "node:test";
import assert from "node:assert/strict";
import {
  buildSessionCards,
  cleanSessionTitle,
  matchesSessionFilter,
  parseSessionFilterKey,
  sessionFilterKey,
  STANDALONE_SESSION,
} from "../src/journal/projectSessions.ts";

test("sessionFilterKey and parseSessionFilterKey handle named and standalone sessions", () => {
  assert.equal(sessionFilterKey("claude-code", ""), STANDALONE_SESSION);
  assert.equal(sessionFilterKey("claude-code", "sess-1"), "claude-code::sess-1");
  assert.deepEqual(parseSessionFilterKey(STANDALONE_SESSION), { agent: "", sessionId: STANDALONE_SESSION });
  assert.deepEqual(parseSessionFilterKey("codex::abc"), { agent: "codex", sessionId: "abc" });
  assert.equal(parseSessionFilterKey(""), null);
});

test("cleanSessionTitle hides synthetic title hash identifiers", () => {
  const hash = "title:" + "a".repeat(64);
  assert.equal(cleanSessionTitle(hash, hash), "");
  assert.equal(cleanSessionTitle("  声纹模型升级  ", "sess-1"), "声纹模型升级");
  assert.equal(cleanSessionTitle("", "sess-1"), "");
});

test("matchesSessionFilter distinguishes same session id across agents", () => {
  assert.equal(matchesSessionFilter({ agent: "a1", session_id: "s1" }, "a1::s1"), true);
  assert.equal(matchesSessionFilter({ agent: "a2", session_id: "s1" }, "a1::s1"), false);
  assert.equal(matchesSessionFilter({ agent: "a1", session_id: "" }, STANDALONE_SESSION), true);
  assert.equal(matchesSessionFilter({ agent: "a1", session_id: "s1" }, ""), true);
});

test("buildSessionCards groups, filters, tracks needsFetch, and drops fully hidden sessions", () => {
  const sessions = [
    {
      session_id: "s1",
      title: "多会话展示优化",
      agent: "claude-code",
      source: "Claude Code",
      client: "claude-code",
      count: 2,
      first_occurred_at: "2026-12-19T10:00:00+08:00",
      last_occurred_at: "2026-12-19T11:00:00+08:00",
      latest_summary: "完成双视图切换设计",
    },
    {
      session_id: "s2",
      title: "Windows 黑框排查",
      agent: "codex",
      source: "Codex",
      client: "codex",
      count: 3,
      first_occurred_at: "2026-12-19T09:00:00+08:00",
      last_occurred_at: "2026-12-19T10:30:00+08:00",
      latest_summary: "改为 pythonw 无窗口启动",
    },
    {
      session_id: "",
      title: "",
      agent: "",
      source: "",
      client: "",
      count: 1,
      first_occurred_at: "2026-12-18T12:00:00+08:00",
      last_occurred_at: "2026-12-18T12:00:00+08:00",
      latest_summary: "独立项目决定",
    },
  ];
  const items = [
    { id: "fact:1", memory_id: null, agent: "claude-code", source: "Claude Code", summary: "轮次1", occurred_at: "2026-12-19T10:00:00+08:00", session_id: "s1" },
    { id: "fact:2", memory_id: null, agent: "claude-code", source: "Claude Code", summary: "轮次2", occurred_at: "2026-12-19T11:00:00+08:00", session_id: "s1" },
    { id: "fact:3", memory_id: null, agent: "codex", source: "Codex", summary: "检查启动器", occurred_at: "2026-12-19T10:30:00+08:00", session_id: "s2" },
    { id: "fact:4", memory_id: null, agent: "owner", source: "owner", summary: "独立项目决定", occurred_at: "2026-12-18T12:00:00+08:00", session_id: "" },
  ];

  const all = buildSessionCards(sessions, items, {}, {
    isHidden: () => false,
    filterText: "",
    filterSource: "",
  });
  assert.equal(all.length, 3);
  assert.equal(all[0].needsFetch, false);
  assert.equal(all[1].needsFetch, true);
  assert.equal(all[2].items.length, 1);

  const afterHidden = buildSessionCards(sessions, items, {}, {
    isHidden: (item) => item.id === "fact:4",
    filterText: "",
    filterSource: "",
  });
  assert.equal(afterHidden.length, 2);

  const byText = buildSessionCards(sessions, items, {}, {
    isHidden: () => false,
    filterText: "黑框",
    filterSource: "",
  });
  assert.deepEqual(byText.map((c) => c.session.session_id), ["s2"]);

  const bySource = buildSessionCards(sessions, items, {}, {
    isHidden: () => false,
    filterText: "",
    filterSource: "Claude Code",
  });
  assert.deepEqual(bySource.map((c) => c.session.session_id), ["s1"]);
});
