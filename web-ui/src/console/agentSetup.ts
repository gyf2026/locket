import type { ConnectionResult } from "../lib/types";

type Lang = "zh" | "en";
export const tokenSlot = "<LOCKET_TOKEN>";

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

export function setupGuide(res: ConnectionResult, lang: Lang, clientName: string, includeToken = false) {
  const { client, setup, token, url } = res;
  const tr = (zh: string, en: string) => lang === "zh" ? zh : en;
  const fields = ["muse", "xiaodou", "doubao-work", "other", "cherry-studio"].includes(client);
  const desktop = client === "claude-desktop" && res.via !== "local";
  const config = setup.toml || setup.yaml || setup.json || setup.snippet || "";
  const format = setup.toml ? "TOML" : setup.yaml ? "YAML" : "JSON";
  // Never include serialized setup objects, deep links or generated legacy prompts.
  // The selected textual snippet contains literal credentials, sometimes more than once.
  const clean = (value: string) => includeToken || !token ? value : value.replaceAll(token, tokenSlot);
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
  return { fields, format, where: clean(where || ""), config: clean(config), prompt: clean(lines.join("\n\n")), sync,
    command: clean(setup.command || ""), posix: clean(setup.env_posix || ""), windows: clean(setup.env_windows || "") };
}

export function activationSteps(client: string | undefined, lang: Lang): string[] {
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
