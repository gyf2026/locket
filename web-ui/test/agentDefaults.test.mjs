import test from "node:test";
import assert from "node:assert/strict";
import { connectionChoices, isAgentCredential } from "../src/console/agentDefaults.ts";

test("owner credentials, devices and revoked tokens are not active Agent connections", () => {
  for (const token of [
    { scopes: ["owner"], name: "console-owner-2" },
    { scopes: ["admin", "owner"], name: "personal" },
    { scopes: ["write"], device: true },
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
