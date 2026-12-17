import type { ConnectionResult } from "../lib/types";

type Lang = "zh" | "en";
export const tokenSlot = "<LOCKET_TOKEN>";

export function firstMcpCallPrompt(name: string, lang: Lang): string {
  const id = JSON.stringify(name);
  return (lang === "zh" ? [
    `请实际调用 locket 的 MCP 工具 get_my_permissions(lang="zh")，确认 principal 为 ${id}。工具不可用、身份不符或调用失败就停止，说明需要我做什么。`,
    "读取 instructions、access、allowed_tools、sync_policy 和 pending_actions。用返回的 policy_version 作为 known_policy_version 再调用 get_my_permissions，若策略变化先按新规则重新核对。",
    "我授权你仅在这些权限和项目范围内完成首次同步。只执行服务端下发的待办。initial_full_sync 按 read_tools 分页读完后调用 ack_sync_status(mode=\"initial_full\", initial_sync_completed=true)。收到 initial_history_backfill 且允许 report 时，按 since / until（默认最近 30 天）逐个检查获授权的对话摘要和有进展的项目，包括进行中的项目。按 reporting_guidance 与 write_scopes 去重补报。按会话用 report_kind=conversation，带 session_title 和可用的 session_id。项目受限时只用 general 和授权项目 ID，不传会话字段。有 work:write 权限时用 type=progress 关联项目，独立项目记录用 report_kind=general。逐条核对结果，不上传原文或密钥。完整检查并成功提交后单独调用 ack_sync_status(mode=\"initial_history_backfill\")。",
    "没有首次任务就按需使用，不额外导出或上传历史。历史不可访问、执行失败或缺少定时能力时说明限制，不得虚报完成。持续同步只按已启用的策略执行，收到 _locket_update 时刷新规则。最后复查 pending_actions，告诉我已完成和仍待处理的事项。",
  ] : [
    `Call the locket MCP tool get_my_permissions(lang="en") now. Verify principal is ${id}. If unavailable, failed or mismatched, stop and tell me what to do.`,
    "Read instructions, access, allowed_tools, sync_policy and pending_actions. Call get_my_permissions again with known_policy_version set to the returned policy_version. Recheck any changes before proceeding.",
    'I authorize initial sync only within these permissions and project limits. Follow only the returned actions. For initial_full_sync, page through read_tools before calling ack_sync_status(mode="initial_full", initial_sync_completed=true). For initial_history_backfill with report access, review authorized chat summaries and projects with progress, including ongoing projects, within since/until (default 30 days). Follow reporting_guidance and write_scopes. Deduplicate, omit raw messages and secrets. Use report_kind=conversation per chat with session_title and available session_id. For project restrictions use general and writable project IDs without chat fields. With work:write, link type=progress to the project. Use report_kind=general for standalone project updates. Verify each report result. After complete coverage and successful submissions, separately call ack_sync_status(mode="initial_history_backfill").',
    "With no initial tasks, use on demand without bulk transfers. Report incomplete history, failures or unsupported scheduling without acknowledging unfinished work. Apply only enabled ongoing policies and refresh on _locket_update. Recheck pending_actions and summarize completed and outstanding work.",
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
