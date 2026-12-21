import assert from "node:assert/strict";
import test from "node:test";
import { activationSteps, firstSkillCallPrompt, setupGuide, tokenSlot } from "../src/console/agentSetup.ts";

const token = "lk_test_private_345abc";
const url = "https://example.invalid/mcp";
const encoded = Buffer.from(token).toString("base64");
for (const [client, kind] of [["codex","toml"], ["gemini-cli","json"], ["deepseek-harness","yaml"], ["hermes","yaml"], ["claude-desktop","json"], ["muse","json"], ["today","json"], ["other","json"]]) {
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

for (const client of ["skill-agent", "xiaodou"]) {
  test(client + " produces distinct Skill-only prompts with and without token", () => {
    const apiBase = "https://example.invalid/api/skill";
    const skillUrl = "https://example.invalid/skills/locket-http/SKILL.md";
    const skillRepoUrl = "https://github.com/gyf2026/locket-memory/blob/main/skills/locket-http/SKILL.md";
    const res = {
      name: "demo-skill",
      token,
      url: apiBase,
      via: "public",
      client,
      setup: { transport: "skill", api_base: apiBase, skill_url: skillUrl, skill_repo_url: skillRepoUrl, auth_header: "Bearer " + token },
      prompt: { zh: token, en: token },
    };
    for (const lang of ["zh", "en"]) {
      const safe = setupGuide(res, lang, client, false);
      const full = setupGuide(res, lang, client, true);
      assert.equal(safe.isSkill, true);
      assert.equal(full.isSkill, true);
      assert(!JSON.stringify(safe).includes(token));
      assert(!JSON.stringify(safe).includes(encoded));
      assert.notEqual(safe.prompt, full.prompt);
      assert(safe.prompt.includes(skillUrl) && safe.prompt.includes(skillRepoUrl) && safe.prompt.includes(apiBase));
      assert(full.prompt.includes(skillUrl) && full.prompt.includes(skillRepoUrl) && full.prompt.includes(apiBase));
      assert(safe.prompt.includes(tokenSlot) && !full.prompt.includes(tokenSlot));
      assert(full.prompt.includes("Bearer " + token) && !full.sync.includes(token));
      for (const field of ["get_my_permissions", "known_policy_version", "ack_sync_status", "_locket_update"]) {
        assert(safe.prompt.includes(field));
        assert(full.prompt.includes(field));
      }
      assert.match(safe.prompt, lang === "zh" ? /不包含访问令牌|安全输入/ : /omits the access token|secure input/);
      assert.match(full.prompt, lang === "zh" ? /无需再向我索要令牌/ : /do NOT ask me for the token/);
    }
    assert.match(activationSteps(client, "zh").join(" "), /Skill/);
    assert.match(activationSteps(client, "en").join(" "), /Skill/);
    assert.match(firstSkillCallPrompt("demo-skill", "zh", apiBase), /POST https:\/\/example\.invalid\/api\/skill\/tools\/get_my_permissions/);
    assert.match(firstSkillCallPrompt("demo-skill", "en", apiBase), /known_policy_version/);
  });
}
