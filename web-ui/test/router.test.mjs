import test from "node:test";
import assert from "node:assert/strict";
import {
  consoleFeatureModule,
  consoleNavRoot,
  parseHash,
  resolveLegacyHash,
} from "../src/router.ts";

test("Current canonical console hashes remain canonical and resolve roots/modules", () => {
  const canonicalCases = [
    ["#/console/overview", "overview", "overview", "models"],
    ["#/console/models", "models", "features", "models"],
    ["#/console/models?tab=scenes", "models", "features", "models"],
    ["#/console/models?tab=organize", "models", "features", "models"],
    ["#/console/models?tab=media", "models", "features", "models"],
    ["#/console/models?tab=asr", "models", "features", "models"],
    ["#/console/devices?tab=voice", "devices", "features", "devices"],
    ["#/console/devices?tab=playback", "devices", "features", "devices"],
    ["#/console/devices?tab=add", "devices", "features", "devices"],
    ["#/console/system?tab=maintenance", "system", "system", "models"],
    ["#/console/agents", "agents", "features", "agents"],
    ["#/console/sources", "sources", "features", "sources"],
    ["#/console/devices", "devices", "features", "devices"],
    ["#/console/devices?tab=capture", "devices", "features", "devices"],
    ["#/console/devices?tab=phone", "devices", "features", "devices"],
    ["#/console/devices?tab=desktop", "devices", "features", "devices"],
    ["#/console/devices?tab=xiaozhi", "devices", "features", "devices"],
    ["#/console/devices?tab=esp32", "devices", "features", "devices"],
    ["#/console/devices?tab=manage&device=desk", "devices", "features", "devices"],
    ["#/console/devices?tab=network", "devices", "features", "network"],
    ["#/console/devices?tab=public", "devices", "features", "network"],
    ["#/console/system", "system", "system", "models"],
    ["#/console/system?tab=general", "system", "system", "models"],
    ["#/console/system?tab=transfer", "system", "system", "models"],
    ["#/console/system?tab=recovery", "system", "system", "models"],
  ];

  for (const [hash, expectedView, expectedRoot, expectedModule] of canonicalCases) {
    assert.equal(resolveLegacyHash(hash), null, `expected canonical: ${hash}`);
    const parsed = parseHash(hash);
    assert.equal(parsed.mode, "console");
    assert.equal(parsed.view, expectedView);
    assert.equal(consoleNavRoot(parsed), expectedRoot);
    assert.equal(consoleFeatureModule(parsed), expectedModule);
  }
});

test("legacy hashes round-trip to current destinations without losing voice/asr/network tabs", () => {
  const redirects = [
    ["#/overview", "#/console/overview"],
    ["#/console/features", "#/console/models"],
    ["#/features", "#/console/models"],
    ["#/console/models?tab=llm", "#/console/models?tab=organize"],
    ["#/console/models/llm", "#/console/models?tab=organize"],
    ["#/models/asr", "#/console/models?tab=asr"],
    ["#/console/all", "#/console/models"],
    ["#/console/models?tab=voice", "#/console/devices?tab=voice"],
    ["#/models/voice", "#/console/devices?tab=voice"],
    ["#/models/media", "#/console/models?tab=media"],
    ["#/asr", "#/console/models?tab=asr"],
    ["#/voice", "#/console/devices?tab=voice"],
    ["#/console/capture?tab=asr", "#/console/models?tab=asr"],
    ["#/console/capture?tab=voice", "#/console/devices?tab=voice"],
    ["#/console/capture", "#/console/devices?tab=capture"],
    ["#/sources", "#/console/sources"],
    ["#/console/vision", "#/console/sources"],
    ["#/console/network", "#/console/devices?tab=network"],
    ["#/access", "#/console/devices?tab=network"],
    ["#/privacy", "#/console/system?tab=general"],
    ["#/transfer", "#/console/system?tab=transfer"],
    ["#/recovery", "#/console/system?tab=recovery"],
    ["#/llm", "#/journal/settings"],
    ["#/console/nonexistent", "#/console/overview"],
  ];

  for (const [from, to] of redirects) {
    const resolved = resolveLegacyHash(from);
    assert.equal(resolved, to, `${from} -> ${to}`);
    assert.equal(resolveLegacyHash(resolved), null, `redirect target must be canonical: ${resolved}`);
  }
});


test("pairing return context and existing voice links retain query parameters", () => {
  const route = parseHash("#/console/devices?tab=network&from=desktop&platform=windows");
  assert.equal(consoleFeatureModule(route), "network");
  assert.equal(route.params.get("from"), "desktop");
  assert.equal(route.params.get("platform"), "windows");
  const voice = parseHash("#/console/models/voice?device=desk");
  assert.equal(voice.view, "devices");
  assert.equal(voice.params.get("tab"), "voice");
  assert.equal(voice.params.get("device"), "desk");
});
