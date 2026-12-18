import test from "node:test";
import assert from "node:assert/strict";
import {
  buildPaletteEntries,
  defaultActiveIndex,
  resolveActiveIndex,
  stepActiveIndex,
} from "../src/lib/commandPaletteModel.ts";

test("journal mode defaults to new-note when query is empty", () => {
  const entries = buildPaletteEntries({
    consoleMode: false,
    hasNewNote: true,
    query: "",
    factIds: [],
    commandIds: ["c1", "c2"],
  });
  assert.equal(entries[0]?.kind, "new-note");
  assert.equal(defaultActiveIndex(entries, "", false), 0);
});

test("journal mode places global-search first and selects it when query is non-empty", () => {
  const entries = buildPaletteEntries({
    consoleMode: false,
    hasNewNote: true,
    query: "Locket",
    factIds: [101],
    commandIds: ["c1"],
  });
  assert.deepEqual(
    entries.map((e) => e.kind),
    ["global-search", "new-note", "fact", "command"],
  );
  assert.equal(defaultActiveIndex(entries, "Locket", false), 0);
});

test("console mode omits global-search and new-note and selects first matching page", () => {
  const entries = buildPaletteEntries({
    consoleMode: true,
    hasNewNote: true,
    query: "asr",
    factIds: [],
    commandIds: ["console-models-asr"],
  });
  assert.deepEqual(
    entries.map((e) => e.kind),
    ["command"],
  );
  assert.equal(defaultActiveIndex(entries, "asr", true), 0);
});

test("stepActiveIndex handles ArrowDown, ArrowUp, Home, and End with wrap-around", () => {
  assert.equal(stepActiveIndex(0, 4, "ArrowDown"), 1);
  assert.equal(stepActiveIndex(3, 4, "ArrowDown"), 0);
  assert.equal(stepActiveIndex(0, 4, "ArrowUp"), 3);
  assert.equal(stepActiveIndex(2, 4, "Home"), 0);
  assert.equal(stepActiveIndex(1, 4, "End"), 3);
  assert.equal(stepActiveIndex(0, 0, "ArrowDown"), -1);
});

test("resolveActiveIndex keeps user selection across async fact preview insertion", () => {
  const beforeHits = buildPaletteEntries({
    consoleMode: false,
    hasNewNote: true,
    query: "Locket",
    factIds: [],
    commandIds: ["c1", "c2"],
  });
  assert.equal(resolveActiveIndex(beforeHits, "c2", "Locket", false), 3);

  const afterHits = buildPaletteEntries({
    consoleMode: false,
    hasNewNote: true,
    query: "Locket",
    factIds: [11, 12],
    commandIds: ["c1", "c2"],
  });
  assert.equal(resolveActiveIndex(afterHits, "c2", "Locket", false), 5);
});

test("resolveActiveIndex falls back to default when selected key disappears", () => {
  const entries = buildPaletteEntries({
    consoleMode: false,
    hasNewNote: true,
    query: "Locket",
    factIds: [11],
    commandIds: ["c1"],
  });
  assert.equal(resolveActiveIndex(entries, "missing-key", "Locket", false), 0);
  assert.equal(resolveActiveIndex(entries, null, "Locket", false), 0);
});
