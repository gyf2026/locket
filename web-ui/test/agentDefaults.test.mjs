import test from "node:test";
import assert from "node:assert/strict";
import { agentPresets, agentManagerScopes, toggleAgentScope, connectionChoices, isAgentCredential } from "../src/console/agentDefaults.ts";

test("owner credentials, devices and revoked tokens are not active Agent connections", () => {
  for (const token of [
    { scopes: ["owner"], name: "console-owner-2" },
    { scopes: ["admin", "owner"], name: "personal" },
    { scopes: ["write"], device: true },
    { scopes: ["transcript:write"], client: "recorder" },
    { scopes: ["admin"], revoked: true },
  ]) assert.equal(isAgentCredential(token), false);
  assert.equal(isAgentCredential({ scopes: ["admin"], name: "console-owner" }), true);
});

test("location determines the available addresses in recommendation order", () => {
  const opts = ["custom", "public", "local", "tailscale", "lan"].map(via => ({ via, available: true }));
  const choices = location => connectionChoices(location, opts).map(o => o.via);
  assert.deepEqual(choices("local"), ["local"]);
  assert.deepEqual(choices("remote"), ["lan", "tailscale", "public", "custom"]);
  assert.deepEqual(choices("online"), ["public", "custom"]);
  opts[0].available = opts[1].available = false;
  assert.deepEqual(choices("online"), []);
  opts[3].available = opts[4].available = false;
  assert.deepEqual(choices("remote"), []);
});

test("new Agent presets separate reports and queries without audio upload or deletion", () => {
  const [report, query, both] = agentPresets.map(p => p.scopes);
  assert.deepEqual(report, ["work:write", "memory:write", "commitments:write", "profile:write"]);
  assert.deepEqual(query, report.map(k => k.replace(":write", ":read")));
  assert.deepEqual(both, [...report, ...query]);
  assert.deepEqual(toggleAgentScope(report, "work:write"), ["memory:write", "commitments:write", "profile:write"]);
  assert.deepEqual(toggleAgentScope(report, "memory:write"), ["work:write", "commitments:write", "profile:write"]);
  assert.deepEqual(agentManagerScopes(["admin", "owner", "transcript:write", "transcript:read", "delete:any"]),
    ["admin", "transcript:read", "delete:any"]);
});

test("editing preserves legacy grants and removes baseline sync with the last read category", () => {
  const scopes = ["memory:read", "sensitive:read", "transcript:write", "review:manage", "sync:initial"];
  assert.deepEqual(toggleAgentScope(scopes, "memory:read"), ["sensitive:read", "transcript:write", "review:manage"]);
  assert.deepEqual(toggleAgentScope(["admin", "delete:any", "delete:own"], "delete:any"), ["admin", "delete:own"]);
});

import { nameTaken } from "../src/console/sourceNames.ts";

test("active labels, IDs and built-in names are reserved, deleted labels can be reused", () => {
  const rows = [{ name: "desk", display_name: "电脑 A" }, { name: "phone-old", display_name: "旧手机", revoked: true }];
  assert(nameTaken(" 电脑 Ａ ", rows));
  assert(nameTaken("DESK", rows));
  assert(nameTaken("Ｗｅｂ", rows));
  assert(!nameTaken("电脑 A", rows, "desk"));
  assert(!nameTaken("旧手机", rows));
});

test("shared tasks are opt-in and confined to commitments", () => {
  assert.equal(agentPresets[0].label, "仅上报");
  assert.deepEqual(agentPresets.find(p => p.label === "共享待办").scopes, ["commitments:read", "commitments:write"]);
});
