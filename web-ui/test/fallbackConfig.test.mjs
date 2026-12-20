import test from "node:test";
import assert from "node:assert/strict";
import {
  buildFallbackPayload,
  buildReuseOptions,
  CURRENT_ENDPOINT_ID,
  initFallbackDraft,
  resolveFallbackDraft,
} from "../src/console/fallbackConfig.ts";

test("buildReuseOptions deduplicates current and existing endpoints", () => {
  const current = {
    provider: "custom",
    providerLabel: "Custom",
    baseUrl: "http://127.0.0.1:11434/v1/",
    isLocal: true,
    consent: true,
    hasKey: true,
    keyHint: "••••1234",
    label: "Current",
  };
  const existing = [
    {
      id: "llm",
      label: "Default LLM",
      provider: "custom",
      base_url: "http://127.0.0.1:11434/v1",
      host: "127.0.0.1",
      is_local: true,
      consent: true,
      has_key: true,
      key_hint: "••••1234",
    },
    {
      id: "preset:deepseek",
      label: "DeepSeek",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      host: "api.deepseek.com",
      is_local: false,
      consent: true,
      has_key: true,
      key_hint: "••••9999",
    },
  ];
  const opts = buildReuseOptions(current, existing);
  assert.equal(opts.length, 2);
  assert.equal(opts[0].id, CURRENT_ENDPOINT_ID);
  assert.equal(opts[1].id, "preset:deepseek");
});

test("initFallbackDraft detects same_endpoint, matching existing, and custom endpoint", () => {
  const existing = [
    {
      id: "preset:deepseek",
      label: "DeepSeek",
      provider: "deepseek",
      base_url: "https://api.deepseek.com/v1",
      host: "api.deepseek.com",
      is_local: false,
      consent: true,
      has_key: true,
      key_hint: "••••9999",
    },
  ];
  const same = initFallbackDraft(
    { enabled: true, same_endpoint: true, provider: "custom", base_url: "http://127.0.0.1:11434/v1", model: "fb-1" },
    existing,
  );
  assert.equal(same.enabled, true);
  assert.equal(same.reuseExisting, true);
  assert.equal(same.reuseTarget, CURRENT_ENDPOINT_ID);
  assert.deepEqual(buildFallbackPayload(same), {
    enabled: true,
    reuse_endpoint: "primary",
    model: "fb-1",
    consent: false,
  });

  const matched = initFallbackDraft(
    { enabled: true, same_endpoint: false, provider: "deepseek", base_url: "https://api.deepseek.com/v1/", model: "deepseek-chat" },
    existing,
  );
  assert.equal(matched.reuseExisting, true);
  assert.equal(matched.reuseTarget, "preset:deepseek");
  assert.equal(buildFallbackPayload(matched).reuse_endpoint, "preset:deepseek");

  const custom = initFallbackDraft(
    { enabled: true, same_endpoint: false, provider: "custom", base_url: "https://other.example.com/v1", model: "m2", consent: true },
    existing,
  );
  assert.equal(custom.reuseExisting, false);
  assert.deepEqual(buildFallbackPayload(custom), {
    enabled: true,
    provider: "custom",
    base_url: "https://other.example.com/v1",
    api_key: null,
    model: "m2",
    consent: true,
  });
});

test("buildFallbackPayload disables cleanly when unchecked", () => {
  assert.deepEqual(
    buildFallbackPayload({
      enabled: false,
      reuseExisting: true,
      reuseTarget: CURRENT_ENDPOINT_ID,
      provider: "custom",
      baseUrl: "",
      apiKey: "",
      model: "ignored",
      consent: false,
    }),
    { enabled: false },
  );
});

test("buildReuseOptions keeps distinct keys on same URL and preserves fallback limits", () => {
  const existing = [
    {
      id: "llm",
      label: "Key A",
      provider: "custom",
      base_url: "https://gw.example.com/v1",
      host: "gw.example.com",
      is_local: false,
      consent: true,
      has_key: true,
      key_hint: "••••1111",
    },
    {
      id: "route:organize",
      label: "Key B",
      provider: "custom",
      base_url: "https://gw.example.com/v1/",
      host: "gw.example.com",
      is_local: false,
      consent: true,
      has_key: true,
      key_hint: "••••2222",
    },
  ];
  assert.equal(buildReuseOptions(null, existing).length, 2);

  const resolved = resolveFallbackDraft(
    {
      enabled: true,
      reuseExisting: true,
      reuseTarget: CURRENT_ENDPOINT_ID,
      provider: "custom",
      baseUrl: "",
      apiKey: "",
      model: "fb-m",
      consent: false,
    },
    null,
    existing,
  );
  assert.equal(resolved.reuseTarget, "llm");

  const emptyResolved = resolveFallbackDraft(
    {
      enabled: true,
      reuseExisting: true,
      reuseTarget: CURRENT_ENDPOINT_ID,
      provider: "custom",
      baseUrl: "https://new.example.com/v1",
      apiKey: "",
      model: "fb-m",
      consent: true,
    },
    null,
    [],
  );
  assert.equal(emptyResolved.reuseExisting, false);

  const withLimits = initFallbackDraft(
    {
      enabled: true,
      same_endpoint: true,
      provider: "custom",
      base_url: "https://gw.example.com/v1",
      model: "fb-m",
      context_window: 65536,
      output_tokens: 4096,
    },
    existing,
  );
  assert.equal(buildFallbackPayload(withLimits).context_window, 65536);
  assert.equal(buildFallbackPayload(withLimits).output_tokens, 4096);
});
