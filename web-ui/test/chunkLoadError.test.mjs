import test from "node:test";
import assert from "node:assert/strict";
import { isChunkLoadError } from "../src/lib/chunkLoadError.ts";

test("Vite CSS preload failures require a page refresh", () => {
  assert.equal(isChunkLoadError(new Error("Unable to preload CSS for /web/assets/JournalApp-abc.css")), true);
});

test("dynamic import failures still require a refresh, render errors allow a local retry", () => {
  assert.equal(isChunkLoadError(new TypeError("Failed to fetch dynamically imported module: /web/assets/view.js")), true);
  assert.equal(isChunkLoadError(new Error("Failed to render card")), false);
});
