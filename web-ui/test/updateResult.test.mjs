import test from "node:test";
import assert from "node:assert/strict";
import { updateResult } from "../src/lib/updateResult.ts";

const attempt = { operationId: "new", targetVersion: "1.7.0", kind: "all" };
const operation = { operation_id: "new", target: "1.7.0", state: "verified", kind: "all" };
const status = { operation, current_version: "1.7.0" };

test("restart requires the exact verified operation and running target", () => {
  assert.equal(updateResult(attempt, status, "1.7.0"), "restarted");
  assert.equal(updateResult(attempt, status, "1.6.5"), "unverified");
  for (const patch of [{ operation_id: "other" }, { state: "interrupted" }, { target: "1.8.0" }, { kind: "rollback" }]) {
    assert.equal(updateResult(attempt, { ...status, operation: { ...operation, ...patch } }, "1.7.0"), "unverified");
  }
});

test("hot update needs a completed operation, never the previous result after a dropped response", () => {
  const hot = { ...status, operation: { ...operation, state: "completed" }, last_diff: { restart_required: false } };
  assert.equal(updateResult(attempt, hot, "1.6.4"), "hot");
  assert.equal(updateResult({ ...attempt, operationId: undefined, previousId: "new" }, hot, "1.6.4"), "unverified");
  assert.equal(updateResult(attempt, { ...hot, operation }, "1.6.4"), "unverified");
});
