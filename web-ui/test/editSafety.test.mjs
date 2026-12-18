import test from "node:test";
import assert from "node:assert/strict";
import { duePatch, mergeDraft, rebaseGeneralDraft } from "../src/lib/editSafety.ts";
test("preserve offset and seconds unless explicitly edited", () => {
  assert.equal(duePatch("2026-12-18T12:00:38+08:00","2026-12-18T12:00:38+08:00"),undefined);
  assert.equal(duePatch("yesterday",""),"");
});
test("rebase untouched fields and flag concurrent edits", () => {
  assert.deepEqual(mergeDraft(5,5,8),{value:8, conflict:false});
  assert.deepEqual(mergeDraft(5,7,8),{value:7, conflict:true});
});
test("rebaseGeneralDraft adopts untouched server changes while keeping edited draft", () => {
  const res = rebaseGeneralDraft(
    { summarize_interval_minutes: 10, audio_hours: 24, timezone: "" },
    { intervalMin: "15", audioHours: "24", timezone: "" },
    { summarize_interval_minutes: 10, audio_hours: 48, timezone: "Asia/Tokyo" },
  );
  assert.deepEqual(res, {
    draft: { intervalMin: "15", audioHours: "48", timezone: "Asia/Tokyo" },
    conflicts: [],
    hasChanges: true,
  });
});
test("rebaseGeneralDraft flags conflict when same field was changed concurrently", () => {
  const res = rebaseGeneralDraft(
    { summarize_interval_minutes: 10, audio_hours: 24, timezone: "" },
    { intervalMin: "15", audioHours: "24", timezone: "" },
    { summarize_interval_minutes: 20, audio_hours: 24, timezone: "" },
  );
  assert.deepEqual(res, {
    draft: { intervalMin: "15", audioHours: "24", timezone: "" },
    conflicts: ["interval"],
    hasChanges: true,
  });
});
test("rebaseGeneralDraft preserves incomplete empty numeric draft while user is typing", () => {
  const res = rebaseGeneralDraft(
    { summarize_interval_minutes: 10, audio_hours: 24, timezone: "" },
    { intervalMin: "", audioHours: "24", timezone: "" },
    { summarize_interval_minutes: 10, audio_hours: 72, timezone: "" },
  );
  assert.deepEqual(res, {
    draft: { intervalMin: "", audioHours: "72", timezone: "" },
    conflicts: [],
    hasChanges: true,
  });
});
