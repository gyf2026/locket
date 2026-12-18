import test from "node:test";
import assert from "node:assert/strict";
import {
  CURRENT_MONTH_TTL_MS,
  HISTORY_MONTH_TTL_MS,
  isCalendarCacheFresh,
} from "../src/lib/calendarCache.ts";

test("missing entry is not fresh", () => {
  assert.equal(isCalendarCacheFresh(undefined, "2026-12", "2026-12", 1000), false);
});

test("current month expires after short TTL", () => {
  const entry = { data: {}, fetchedAt: 1000 };
  assert.equal(isCalendarCacheFresh(entry, "2026-12", "2026-12", 1000 + CURRENT_MONTH_TTL_MS - 1), true);
  assert.equal(isCalendarCacheFresh(entry, "2026-12", "2026-12", 1000 + CURRENT_MONTH_TTL_MS), false);
});

test("historical month stays fresh longer and expires after history TTL", () => {
  const entry = { data: {}, fetchedAt: 1000 };
  assert.equal(isCalendarCacheFresh(entry, "2026-11", "2026-12", 1000 + CURRENT_MONTH_TTL_MS + 1000), true);
  assert.equal(isCalendarCacheFresh(entry, "2026-11", "2026-12", 1000 + HISTORY_MONTH_TTL_MS - 1), true);
  assert.equal(isCalendarCacheFresh(entry, "2026-11", "2026-12", 1000 + HISTORY_MONTH_TTL_MS), false);
});
