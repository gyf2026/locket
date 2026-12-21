import type { ConnectionResult } from "../lib/types";

type Lang = "zh" | "en";
export const tokenSlot = "<LOCKET_TOKEN>";
export const DEFAULT_SKILL_REPO_URL = "https://github.com/gyf2026/locket-memory/blob/main/skills/locket-http/SKILL.md";

export function isSkillOnlyClient(client: string | undefined): boolean {
  const key = (client || "").trim().toLowerCase();
  return key === "skill-agent" || key === "xiaodou";
}

function baseUrlFrom(url: string): string {
  let cleaned = (url || "").trim().replace(/\/+$/, "");
  for (const suffix of ["/api/skill", "/mcp"]) {
    if (cleaned.endsWith(suffix)) {
      cleaned = cleaned.slice(0, -suffix.length).replace(/\/+$/, "");
      break;
    }
  }
  return cleaned;
}

export function deriveSkillUrls(res: ConnectionResult): {
  apiBase: string;
  skillUrl: string;
  skillRepoUrl: string;
} {
  const base = baseUrlFrom(res.url || res.setup.api_base || "");
  const apiBase = res.setup.api_base || (base ? `${base}/api/skill` : "");
  const skillUrl = res.setup.skill_url || (base ? `${base}/skills/locket-http/SKILL.md` : "");
  const skillRepoUrl = res.setup.skill_repo_url || DEFAULT_SKILL_REPO_URL;
  return { apiBase, skillUrl, skillRepoUrl };
}

export function firstMcpCallPrompt(name: string, lang: Lang): string {
  const id = JSON.stringify(name);
  return (lang === "zh" ? [
    `请实际调用 locket 的 MCP 工具 get_my_permissions(lang="zh")，确认 principal 为 ${id}。工具不可用、身份不符或调用失败就停止，说明需要我做什么。`,
    "用返回的 policy_version 作为 known_policy_version 再调用一次确认策略。按最新的 instructions、allowed_tools、sync_policy 和 pending_actions 完成首次同步及后续任务。收到 _locket_update 时重新核对，未完成的任务请如实说明。",
  ] : [
    `Call the locket MCP tool get_my_permissions(lang="en") now. Verify principal is ${id}. If unavailable, failed or mismatched, stop and tell me what to do.`,
    "Confirm the policy by calling again with the returned policy_version as known_policy_version. Follow the latest instructions, allowed_tools, sync_policy and pending_actions for initial sync and subsequent tasks. Recheck on _locket_update and report unfinished work.",
  ]).join("\n");
}

export function firstSkillCallPrompt(name: string, lang: Lang, apiBase?: string): string {
  const id = JSON.stringify(name);
  const permEndpoint = apiBase ? `POST ${apiBase}/tools/get_my_permissions` : "POST {LOCKET_API_BASE}/tools/get_my_permissions";
  const toolsEndpoint = apiBase ? `GET ${apiBase}/tools` : "GET {LOCKET_API_BASE}/tools";
  const callEndpoint = apiBase ? `POST ${apiBase}/tools/<工具名>` : "POST {LOCKET_API_BASE}/tools/<tool_name>";
  const callEndpointEn = apiBase ? `POST ${apiBase}/tools/<tool_name>` : "POST {LOCKET_API_BASE}/tools/<tool_name>";
  return (lang === "zh" ? [
    `请使用 Locket HTTP Skill（携带已保存的 Authorization: Bearer <LOCKET_TOKEN> 请求头）立即调用 ${permEndpoint}（请求体 {"lang":"zh"}），确认 principal 为 ${id}。若 401/403、身份不符或调用失败就停止，说明需要我做什么。`,
    `用返回的 policy_version 作为 known_policy_version 再调用一次确认策略。按需调用 ${toolsEndpoint} 获取可用工具与参数，按最新的 instructions、allowed_tools、sync_policy 和 pending_actions 通过 ${callEndpoint} 完成首次同步及后续任务，并用 ack_sync_status 回传结果。收到 _locket_update 时重新核对，未完成的任务请如实说明。`,
  ] : [
    `Using the Locket HTTP Skill (with your saved Authorization: Bearer <LOCKET_TOKEN> header), call ${permEndpoint} with {"lang":"en"} now. Verify principal is ${id}. If 401/403, failed or mismatched, stop and tell me what to do.`,
    `Confirm the policy by calling again with the returned policy_version as known_policy_version. Optionally call ${toolsEndpoint} for tool schemas, then follow the latest instructions, allowed_tools, sync_policy and pending_actions via ${callEndpointEn}, acknowledging completion with ack_sync_status. Recheck on _locket_update and report unfinished work.`,
  ]).join("\n");
}

export function setupGuide(res: ConnectionResult, lang: Lang, clientName: string, includeToken = false) {
  const { client, setup, token, url } = res;
  const tr = (zh: string, en: string) => lang === "zh" ? zh : en;
  const isSkill = isSkillOnlyClient(client) || setup.transport === "skill";
  // Never include serialized setup objects, deep links or generated legacy prompts.
  // The selected textual snippet contains literal credentials, sometimes more than once.
  const clean = (value: string) => includeToken || !token ? value : value.replaceAll(token, tokenSlot);

  if (isSkill) {
    const { apiBase, skillUrl, skillRepoUrl } = deriveSkillUrls(res);
    const id = JSON.stringify(res.name);
    const sync = firstSkillCallPrompt(res.name, lang, apiBase);
    const lines = lang === "zh"
      ? includeToken
        ? [
            `请为 ${clientName} 接入 Locket 记忆中心。当前客户端不支持 MCP，请改用 Locket HTTP Skill（无状态 HTTPS+JSON）。`,
            `Skill 文档地址（任选其一读取或导入）：\n- 实例直链：${skillUrl}\n- 仓库地址：${skillRepoUrl}\nSkill HTTP API：${apiBase}`,
            `【安全提示】以下包含本接入的完整访问令牌，持有者拥有该接入的全部权限。仅用于配置和调用本次 Locket 接入，切勿回显、写入日志、提交到仓库或写入记忆上报：\nAuthorization: Bearer ${token}`,
            `阅读 Skill 文档后，无需再向我索要令牌，立即按以下步骤操作：\n` +
              `1. 携带上述 Authorization 请求头调用 POST ${apiBase}/tools/get_my_permissions（请求体 {"lang":"zh"}），确认 principal 为 ${id}；若 401/403、身份不符或失败请立即停止并说明原因。\n` +
              `2. 用返回的 policy_version 作为 known_policy_version 再调用一次 get_my_permissions 确认策略。\n` +
              `3. 按需调用 GET ${apiBase}/tools 获取可用工具和参数定义，按最新的 instructions、allowed_tools、sync_policy 和 pending_actions 通过 POST ${apiBase}/tools/<工具名> 完成首次同步及后续任务，并用 ack_sync_status 回传结果。\n` +
              `4. 后续每次调用如返回 _locket_update 请立即采用最新规则；如返回 _locket_health 请简述影响；未完成的任务请如实说明。`,
          ]
        : [
            `请为 ${clientName} 接入 Locket 记忆中心。当前客户端不支持 MCP，请改用 Locket HTTP Skill（无状态 HTTPS+JSON）。`,
            `Skill 文档地址（任选其一读取或导入）：\n- 实例直链：${skillUrl}\n- 仓库地址：${skillRepoUrl}\nSkill HTTP API：${apiBase}`,
            `本提示词不包含访问令牌（${tokenSlot} 是占位符）。请先阅读 Skill 文档，然后引导我在客户端密钥存储/环境变量或安全输入方式中填入该令牌（不要要求我在公开聊天里明文复述，也不要回显或记录令牌）。`,
            `拿到令牌后，按以下步骤操作：\n` +
              `1. 将 ${tokenSlot} 替换为真实令牌，携带请求头 Authorization: Bearer ${tokenSlot}（不要重复添加 Bearer）和 Content-Type: application/json，调用 POST ${apiBase}/tools/get_my_permissions（请求体 {"lang":"zh"}），确认 principal 为 ${id}；若 401/403、身份不符或失败请立即停止并说明原因。\n` +
              `2. 用返回的 policy_version 作为 known_policy_version 再调用一次 get_my_permissions 确认策略。\n` +
              `3. 按需调用 GET ${apiBase}/tools 获取可用工具和参数定义，按最新的 instructions、allowed_tools、sync_policy 和 pending_actions 通过 POST ${apiBase}/tools/<工具名> 完成首次同步及后续任务，并用 ack_sync_status 回传结果。\n` +
              `4. 后续每次调用如返回 _locket_update 请立即采用最新规则；如返回 _locket_health 请简述影响；未完成的任务请如实说明。`,
          ]
      : includeToken
        ? [
            `Connect ${clientName} to Locket. This client does not support MCP, so use the Locket HTTP Skill (stateless HTTPS+JSON).`,
            `Skill document (read or import either URL):\n- Instance URL: ${skillUrl}\n- Repository URL: ${skillRepoUrl}\nSkill HTTP API: ${apiBase}`,
            `[Security notice] The full access token below grants all permissions of this connection. Use it only for this Locket connection; never echo it, log it, commit it, or include it in memory reports:\nAuthorization: Bearer ${token}`,
            `After reading the Skill document, do NOT ask me for the token—execute these steps immediately:\n` +
              `1. Call POST ${apiBase}/tools/get_my_permissions with {"lang":"en"} and the Authorization header above. Verify principal is ${id}; stop immediately and explain if 401/403, mismatched, or failed.\n` +
              `2. Call get_my_permissions again with the returned policy_version as known_policy_version to confirm the policy.\n` +
              `3. Optionally call GET ${apiBase}/tools for tool schemas, then follow the latest instructions, allowed_tools, sync_policy and pending_actions via POST ${apiBase}/tools/<tool_name>, acknowledging completion with ack_sync_status.\n` +
              `4. Whenever a response includes _locket_update, adopt the latest rules immediately; summarize any _locket_health impact and report unfinished work honestly.`,
          ]
        : [
            `Connect ${clientName} to Locket. This client does not support MCP, so use the Locket HTTP Skill (stateless HTTPS+JSON).`,
            `Skill document (read or import either URL):\n- Instance URL: ${skillUrl}\n- Repository URL: ${skillRepoUrl}\nSkill HTTP API: ${apiBase}`,
            `This prompt intentionally omits the access token (${tokenSlot} is a placeholder). Read the Skill document first, then ask me to provide the token via your client's secret store, environment variable, or secure input (never echo or log it).`,
            `Once you have the token, follow these steps:\n` +
              `1. Substitute ${tokenSlot} into Authorization: Bearer ${tokenSlot} (do not duplicate Bearer) with Content-Type: application/json and call POST ${apiBase}/tools/get_my_permissions with {"lang":"en"}. Verify principal is ${id}; stop immediately and explain if 401/403, mismatched, or failed.\n` +
              `2. Call get_my_permissions again with the returned policy_version as known_policy_version to confirm the policy.\n` +
              `3. Optionally call GET ${apiBase}/tools for tool schemas, then follow the latest instructions, allowed_tools, sync_policy and pending_actions via POST ${apiBase}/tools/<tool_name>, acknowledging completion with ack_sync_status.\n` +
              `4. Whenever a response includes _locket_update, adopt the latest rules immediately; summarize any _locket_health impact and report unfinished work honestly.`,
          ];

    return {
      isSkill: true,
      fields: true,
      apiBase,
      skillUrl,
      skillRepoUrl,
      format: "HTTP",
      where: "",
      config: "",
      prompt: clean(lines.join("\n\n")),
      sync: clean(sync),
      command: "",
      posix: "",
      windows: "",
    };
  }

  const fields = ["muse", "today", "doubao-work", "other", "cherry-studio"].includes(client);
  const desktop = client === "claude-desktop" && res.via !== "local";
  const config = setup.toml || setup.yaml || setup.json || setup.snippet || "";
  const format = setup.toml ? "TOML" : setup.yaml ? "YAML" : "JSON";
  const where = client === "vscode"
    ? "VS Code → MCP: Open User Configuration (mcp.json)"
    : client === "openclaw" ? "OPENCLAW_CONFIG_PATH / ~/.openclaw/openclaw.json" : setup.path;
  const target = fields
    ? tr("在客户端的 MCP / 自定义工具设置中新增 Streamable HTTP 服务。", "Add a Streamable HTTP server in MCP or custom tool settings.")
    : tr("识别目标电脑的系统和当前用户配置，备份后仅合并 locket 项，保留其他服务。", "Detect the target OS and active user profile. Back up first and merge only locket, preserving other servers.");
  const lines = [
    tr(`请为 ${clientName} 配置名为 locket 的 MCP 服务并完成首次同步。`, `Set up the locket MCP server for ${clientName} and run initial sync.`),
    target + (where ? " " + where : ""),
    `Streamable HTTP · ${url}`,
    includeToken
      ? tr("令牌仅用于本次接入，不要回显、写入日志或提交到仓库。", "Use the credential only for this connection. Never echo it, log it or commit it.")
      : tr(`${tokenSlot} 是占位符。请提示我在客户端密钥框或本机安全输入令牌，不要要求我发到聊天中。取得令牌后再替换占位符，不要重复添加 Bearer。`,
           `${tokenSlot} is a placeholder. Ask me to enter the token privately on the device or in the client secret field, never in chat. Substitute it before use. Do not duplicate Bearer.`),
  ];
  if (desktop) lines.push(tr("Claude Desktop 通过本地 stdio 桥接远程 HTTP。先检查 Node.js 和 npx，安装 mcp-remote 前征得同意。Windows 若不能直接运行 npx，请用 cmd.exe /c npx。", "Bridge remote HTTP via local stdio in Claude Desktop. Check Node.js and npx and ask before installing mcp-remote. On Windows use cmd.exe /c npx if needed."));
  if (client === "deepseek-harness") lines.push(tr("使用目标机器的活动 profile，合并 cordis.patch.yml 的 insert 项。", "Merge the insert entry in the active target profile's cordis.patch.yml."));
  if (fields || !config) lines.push("Authorization: Bearer " + (includeToken ? token : tokenSlot));
  else lines.push(format + "\n" + config);
  lines.push(tr("无法修改配置时，给我这个客户端的具体操作步骤并等待。保存后重载 MCP，若必须重启或新开会话，请提示我重启后继续下面的步骤。", "If you cannot edit settings, guide me through this client's setup and wait. Reload MCP after saving. If restart or a new session is required, ask me to resume with the steps below."));
  const sync = firstMcpCallPrompt(res.name, lang);
  lines.push(sync);
  return {
    isSkill: false,
    fields,
    apiBase: "",
    skillUrl: "",
    skillRepoUrl: "",
    format,
    where: clean(where || ""),
    config: clean(config),
    prompt: clean(lines.join("\n\n")),
    sync,
    command: clean(setup.command || ""),
    posix: clean(setup.env_posix || ""),
    windows: clean(setup.env_windows || ""),
  };
}

export function activationSteps(client: string | undefined, lang: Lang): string[] {
  if (isSkillOnlyClient(client)) {
    return lang === "zh" ? [
      "复制上方配置提示词发给 Agent，或在客户端的 Skill 设置中导入下方 Skill 地址（实例直链或仓库地址）。",
      "按提示在客户端密钥存储或安全输入框中填入令牌（若已勾选「包含令牌」，Agent 会直接使用）。",
      "Agent 调用 get_my_permissions 校验身份并完成首次同步后，可在上方状态栏看到回执。",
    ] : [
      "Send the setup prompt above to the agent, or import the Skill URL below (instance or repository) into the client’s Skill settings.",
      "Provide the token in the client’s secret store or secure input (if “Include token” is checked, the agent uses it directly).",
      "Once the agent calls get_my_permissions and finishes initial sync, the status bar above updates automatically.",
    ];
  }
  if (client === "workbuddy") {
    return lang === "zh" ? [
      "在 WorkBuddy 打开「自定义连接器」→「MCP 服务管理」，在「我的 MCP」中找到 locket。找不到时，重载 MCP 或重启 WorkBuddy。",
      "核对服务地址后，按提示选择「信任」，打开 locket 右侧开关。确认出现绿点，且下方显示工具已启用。",
    ] : [
      "In WorkBuddy, open Custom Connectors → MCP Service Management and find locket under My MCP. If missing, reload MCP or restart WorkBuddy.",
      "Verify the server address, select Trust if prompted, and turn on locket. Check for a green dot and enabled tools.",
    ];
  }
  return lang === "zh" ? [
    "在客户端的 MCP 设置中找到 locket。找不到时，重载 MCP 或重启客户端。",
    "核对服务地址后，按提示确认信任或授权，确保 locket 和所需工具已启用。",
  ] : [
    "Find locket in the client’s MCP settings. If missing, reload MCP or restart the client.",
    "Verify the server address, approve any trust or access prompt, and check that locket and the required tools are enabled.",
  ];
}
