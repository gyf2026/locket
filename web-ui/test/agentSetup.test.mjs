import assert from "node:assert/strict";
import test from "node:test";
import { activationSteps, setupGuide, tokenSlot } from "../src/console/agentSetup.ts";

const token = "lk_test_private_345abc";
const url = "https://example.invalid/mcp";
const encoded = Buffer.from(token).toString("base64");
for (const [client, kind] of [["codex","toml"], ["gemini-cli","json"], ["deepseek-harness","yaml"], ["hermes","yaml"], ["claude-desktop","json"], ["muse","json"], ["other","json"]]) {
  test(client + " defaults to separate credentials for both languages", () => {
    const res = { name:"demo", token, url, via:"public", client, setup:{
      [kind]: "client_" + kind + " Bearer " + token + " " + token,
      auth_header: "Bearer " + token, link: "cursor://test/" + encoded,
      command: "install " + token, env_windows: "setx KEY " + token, env_posix: "export KEY=" + token,
    }, prompt: { zh: token, en: token } };
    for (const lang of ["zh", "en"]) {
      const safe = setupGuide(res, lang, client);
      const full = setupGuide(res, lang, client, true);
      assert(!JSON.stringify(safe).includes(token));
      assert(!JSON.stringify(safe).includes(encoded));
      assert(safe.prompt.includes(tokenSlot) && !full.prompt.includes(tokenSlot));
      assert(full.prompt.includes("Bearer " + token) && !full.sync.includes(token));
      assert(safe.fields || safe.prompt.includes("client_" + kind));
      assert.doesNotMatch(safe.sync, /initial_full_sync|initial_history_backfill|30|session_title|type=progress|report_kind|ack_sync_status|:(read|write)/);
      for (const field of [url, "get_my_permissions", "known_policy_version", "principal", "pending_actions", "instructions", "allowed_tools", "sync_policy", "_locket_update"]) {
        assert(safe.prompt.includes(field));
      }
    }
  });
}

test("activation steps distinguish WorkBuddy trust and tool status from generic MCP setup", () => {
  assert.match(activationSteps("workbuddy", "zh").join(" "), /自定义连接器.*MCP 服务管理.*信任.*开关.*绿点.*工具已启用/);
  assert.match(activationSteps("workbuddy", "en").join(" "), /Custom Connectors.*Trust.*green dot/);
  for (const client of ["cursor", undefined]) {
    assert.doesNotMatch(activationSteps(client, "zh").join(" "), /WorkBuddy|绿点/);
    assert.match(activationSteps(client, "en").join(" "), /reload MCP.*enabled/);
  }
});

test("local WorkBuddy manual JSON keeps the assigned endpoint and masks the credential", () => {
  const endpoint = "http://127.0.0.1:19001/mcp";
  const entry = { type: "streamableHttp", url: endpoint, headers: { Authorization: "Bearer " + token } };
  const res = { client: "workbuddy", name: "custom-name", via: "local", token, url: endpoint,
    setup: { json: JSON.stringify({ mcpServers: { locket: entry } }) } };
  for (const lang of ["zh", "en"]) {
    const guide = setupGuide(res, lang, "WorkBuddy");
    assert.deepEqual(JSON.parse(guide.config).mcpServers.locket,
      { ...entry, headers: { Authorization: "Bearer " + tokenSlot } });
    assert(!JSON.stringify(guide).includes(token));
  }
});
