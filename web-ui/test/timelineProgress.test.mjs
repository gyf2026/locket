import test from "node:test";
import assert from "node:assert/strict";
import { groupTimelineProgress } from "../src/journal/timelineProgress.ts";

const base = { occurred_at: "2026-12-17T23:48:10+08:00", agent: { id: "one" } };
const fact = { ...base, id: "f:1", kind: "project" };
const conversation = { ...base, id: "a:1", kind: "dialogue", body: "已完成", dialogue: { state: "done", progress_ids: [fact.id] } };

test("group supported progress after both pages load, regardless of row order", () => {
  for (const rows of [[fact, conversation], [conversation, fact]]) {
    const result = groupTimelineProgress(rows);
    assert.deepEqual(result.items, [conversation]);
    assert.deepEqual(result.groups.get(conversation.id), [fact]);
  }
  assert.deepEqual(groupTimelineProgress([fact]).items, [fact]);
  assert.equal(groupTimelineProgress([conversation]).groups.size, 0);
});

test("keep independent, differently timed, hidden-source or unresolved progress separate", () => {
  for (const rows of [
    [conversation, { ...fact, id: "f:2" }],
    [conversation, { ...fact, agent: { id: "two" } }],
    [conversation, { ...fact, occurred_at: "2026-12-16T23:48:10+08:00" }],
    [conversation, { ...fact, kind: "todo" }],
    [{ ...conversation, body: "" }, fact],
    [{ ...conversation, dialogue: { ...conversation.dialogue, state: "failed" } }, fact],
  ]) assert.deepEqual(groupTimelineProgress(rows).items, rows);
});
