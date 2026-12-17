import test from "node:test";
import assert from "node:assert/strict";
import { duePatch, mergeDraft } from "../src/lib/editSafety.ts";
test("preserve offset and seconds unless explicitly edited", () => {
  assert.equal(duePatch("2026-12-18T12:00:38+08:00","2026-12-18T12:00:38+08:00"),undefined);
  assert.equal(duePatch("yesterday",""),"");
});
test("rebase untouched fields and flag concurrent edits", () => {
  assert.deepEqual(mergeDraft(5,5,8),{value:8, conflict:false});
  assert.deepEqual(mergeDraft(5,7,8),{value:7, conflict:true});
});
