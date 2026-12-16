import { ConsoleLoadError } from "./ConsoleLoadError";
import { copyText } from "../lib/copyText";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  Copy,
  Eye,
  ExternalLink,
  Globe,
  KeyRound,
  Laptop,
  Loader2,
  Plug,
  Plus,
  RefreshCw,
  RotateCcw,
  Pencil,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { EmptyState } from "../components/EmptyState";
import { AgentAccess } from "./AgentAccess";
import { useConsole } from "./ConsoleContext";
import { Modal } from "../components/Modal";
import { SkeletonRows } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiGetAdmin, apiPost, isPermissionDenied, isVersionConflict, makeRequestGuard } from "../lib/api";
import { fmtTime, type TranslateFn } from "../lib/format";
import type {
  AdminLogEntry,
  AgentGrantItem,
  AgentSyncConfig,
  ApplyLocalResponse,
  ConnectionDetailResponse,
  ConnectionOption,
  ConnectionOptionsResponse,
  ConnectionResult,
  ConnectionSetupBlock,
  DetectedLocalClient,
  DetectLocalResponse,
  RemoveLocalResponse,
  SyncPolicy,
  TokenInfo,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, resolveLegacyHash } from "../router";
import {
  categoryLabel,
  clientLabel,
  expandScopesForEditor,
  INFO_CATEGORIES,
  isDesktopToken,
  isPhoneToken,
  DELEGATED_SCOPES,
  MANAGER_SCOPES,
  PERMISSION_PRESETS,
  scopeLabel,
  useConsoleAction,
  viaLabel,
} from "./consoleHelpers";

const CLIENT_IDS = [
  "kiro",
  "claude-code",
  "claude-desktop",
  "cursor",
  "vscode",
  "codex",
  "antigravity",
  "workbuddy",
  "deepseek-harness",
  "hermes",
  "doubao-work",
  "xiaodou",
  "muse",
  "openclaw",
  "windsurf",
  "trae",
  "gemini-cli",
  "cherry-studio",
  "other",
] as const;
const DEFAULT_NAMES: Record<string, string> = {
  kiro: "kiro",
  "claude-code": "claude-code",
  "claude-desktop": "claude-desktop",
  cursor: "cursor",
  vscode: "vscode",
  codex: "codex",
  antigravity: "antigravity",
  workbuddy: "workbuddy",
  "deepseek-harness": "deepseek-harness",
  hermes: "hermes",
  "doubao-work": "doubao-work",
  xiaodou: "xiaodou",
  muse: "muse",
  openclaw: "openclaw",
  windsurf: "windsurf",
  trae: "trae",
  "gemini-cli": "gemini-cli",
  "cherry-studio": "cherry-studio",
  other: "agent",
};

const ONLINE_QUICK_CLIENTS: string[] = ["muse", "xiaodou", "doubao-work", "other"];

const REMOTE_QUICK_CLIENTS = [
  "workbuddy",
  "codex",
  "claude-code",
  "claude-desktop",
  "kiro",
  "antigravity",
  "gemini-cli",
  "deepseek-harness",
  "hermes",
  "openclaw",
  "cursor",
  "vscode",
  "windsurf",
  "trae",
  "cherry-studio",
] as const;

type ModalPresetMode = "local" | "remote" | "online" | "auto";

function firstMcpCallPrompt(name: string, lang: "zh" | "en"): string {
  const principal = JSON.stringify(name);
  return (lang === "zh" ? [
    `请调用 Locket MCP 的 get_my_permissions（lang="zh"），核对 principal 是否为 ${principal}。调用失败或身份不符时停止并告知我。`,
    "我授权你按 MCP 返回的 instructions、allowed_tools 和 sync_policy 执行 pending_actions，并启用当前策略授权的持续同步。实际完成后再调用 ack_sync_status。后续使用前刷新策略，有 _locket_update 时采用更新内容。",
  ] : [
    `Call get_my_permissions on Locket MCP (lang="en") and verify that principal is ${principal}. Stop and tell me if the call fails or the identity differs.`,
    "I authorize you to perform pending_actions and enable ongoing sync as permitted by the returned instructions, allowed_tools, and sync_policy. Call ack_sync_status after the action succeeds. Refresh the policy before future use and apply any _locket_update.",
  ]).join("\n\n");
}

function buildAgentBootstrapPrompt(res: ConnectionResult, lang: "zh" | "en", clientName: string): string {
  const setup = res.setup || {};
  const configBlock = setup.json || setup.toml || setup.yaml || setup.snippet || "";
  const lines: string[] = [];
  if (lang === "en") {
    lines.push(`Please help me connect Locket MCP to ${clientName} (${res.via} mode):`);
    lines.push(`- MCP Server URL (Streamable HTTP): ${res.url}`);
    lines.push(`- Authorization Header: ${setup.auth_header || `Bearer ${res.token}`}`);
    if (setup.path) {
      lines.push(`- Target config file path: ${setup.path} (merge the "locket" entry without overwriting existing servers)`);
    }
    if (setup.command) {
      lines.push(`- CLI command (if CLI is installed):\n${setup.command}`);
    }
    if (configBlock) {
      lines.push(`- Direct MCP config:\n\`\`\`\n${configBlock}\n\`\`\``);
    }
  } else {
    lines.push(`请帮我将 Locket MCP 接入到 ${clientName}（${res.via} 接入方式）：`);
    lines.push(`- MCP 服务地址（Streamable HTTP）：${res.url}`);
    lines.push(`- Authorization 请求头：${setup.auth_header || `Bearer ${res.token}`}`);
    if (setup.path) {
      lines.push(`- 配置文件路径：${setup.path}（若文件已存在，请仅合并加入 locket 这一项，不要覆盖其他配置）`);
    }
    if (setup.command) {
      lines.push(`- 或在终端执行命令行安装：\n${setup.command}`);
    }
    if (configBlock) {
      lines.push(`- 可直接写入的配置内容：\n\`\`\`\n${configBlock}\n\`\`\``);
    }
  }
  return [...lines, firstMcpCallPrompt(res.name, lang)].join("\n\n");
}

const DEFAULT_HISTORY_BACKFILL_DAYS = 30;
const MAX_HISTORY_BACKFILL_DAYS = 3650;
const DEFAULT_SYNC_POLICY: SyncPolicy = {
  history_backfill_days: DEFAULT_HISTORY_BACKFILL_DAYS,
  sync_on_turn: false,
  sync_scheduled: false,
  schedule_times: ["12:00", "18:00"],
  sync_profile_auto: false,
};

export interface AgentsViewProps {
  live: LiveStatusState;
}

function sameScopeSet(a: string[], b: string[]): boolean {
  const sa = new Set(a);
  const sb = new Set(b);
  if (sa.size !== sb.size) return false;
  for (const item of sa) {
    if (!sb.has(item)) return false;
  }
  return true;
}

function normalizeScopesAfterToggle(
  prev: string[],
  scope: string,
  managerScopes: string[] = MANAGER_SCOPES,
): string[] {
  const next = new Set(prev);
  if (next.has(scope)) {
    next.delete(scope);
    if (scope === "admin") {
      next.delete("delete:any");
    }
  } else {
    if (scope === "delete:any" && !next.has("admin")) {
      return prev;
    }
    if (scope === "admin") {
      return Array.from(new Set(managerScopes.filter((s) => s !== "owner")));
    }
    next.add(scope);
  }
  return Array.from(next);
}

function isHighRiskScope(scope: string): boolean {
  return (
    scope === "admin" ||
    scope === "delete:any" ||
    scope === "system:read" ||
    scope === "sync:initial" ||
    scope.startsWith("sensitive:") ||
    scope.endsWith(":manage")
  );
}

function clampSyncPolicyWithScopes(policy: SyncPolicy, scopes: string[]): SyncPolicy {
  const canWorkWrite = scopes.includes("work:write") || scopes.includes("write") || scopes.includes("owner");
  const canProfileWrite =
    scopes.includes("profile:write") || scopes.includes("write") || scopes.includes("owner");
  return {
    ...policy,
    sync_on_turn: canWorkWrite ? policy.sync_on_turn : false,
    sync_scheduled: canWorkWrite ? policy.sync_scheduled : false,
    sync_profile_auto: canProfileWrite ? policy.sync_profile_auto : false,
    schedule_times: policy.schedule_times.length > 0 ? policy.schedule_times : ["12:00", "18:00"],
  };
}

function PermissionPresetSelector({
  scopes,
  managerScopes,
  onSelectPreset,
}: {
  scopes: string[];
  managerScopes: string[];
  onSelectPreset: (presetId: string, nextScopes: string[]) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="space-y-1.5">
      <div className="text-xs font-medium text-[var(--text-muted)]">{t("快捷权限模板")}</div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {PERMISSION_PRESETS.map((preset) => {
          const presetScopes =
            preset.id === "admin" && managerScopes.length > 0
              ? managerScopes.filter((s) => s !== "owner")
              : preset.scopes;
          const active = sameScopeSet(scopes, presetScopes);
          return (
            <button
              key={preset.id}
              type="button"
              onClick={() => onSelectPreset(preset.id, [...presetScopes])}
              className={`rounded-lg border px-3 py-2 text-left transition-colors cursor-pointer ${
                active
                  ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                  : "border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:border-[var(--text-muted)]/40 hover:bg-[var(--bg-secondary)]"
              }`}
            >
              <div className="text-xs font-semibold text-[var(--text-primary)]">{t(preset.label)}</div>
              <div className="mt-0.5 text-xs leading-snug text-[var(--text-muted)]">
                {t(preset.description)}
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}

function PermissionGranularEditor({
  scopes,
  managerScopes,
  onChange,
}: {
  scopes: string[];
  managerScopes: string[];
  onChange: (nextScopes: string[]) => void;
}) {
  const { t } = useI18n();
  const hasAdmin = scopes.includes("admin");

  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <div className="text-xs font-medium text-[var(--text-muted)]">{t("分信息类读写矩阵")}</div>
        <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2">
          <div className="lk-scope-matrix-row border-b border-[var(--border-hairline)] text-xs font-medium text-[var(--text-muted)]">
            <span>{t("信息类别")}</span>
            <span>{t("读取")}</span>
            <span>{t("写入")}</span>
          </div>
          {INFO_CATEGORIES.map((cat) => {
            const { title, hint } = categoryLabel(cat, t);
            const readKey = `${cat}:read`;
            const writeKey = `${cat}:write`;
            return (
              <div key={cat} className="lk-scope-matrix-row">
                <div className="min-w-0 py-1 pr-2">
                  <div className="text-xs font-medium text-[var(--text-primary)]">{title}</div>
                  <div className="text-xs text-[var(--text-muted)]">{hint}</div>
                </div>
                <CheckboxRow
                  checked={scopes.includes(readKey)}
                  onChange={() => onChange(normalizeScopesAfterToggle(scopes, readKey, managerScopes))}
                  label={t("读")}
                />
                <CheckboxRow
                  checked={scopes.includes(writeKey)}
                  onChange={() => onChange(normalizeScopesAfterToggle(scopes, writeKey, managerScopes))}
                  label={t("写")}
                />
              </div>
            );
          })}
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="text-xs font-medium text-[var(--text-muted)]">{t("同步、审核与管理范围")}</div>
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          {DELEGATED_SCOPES.map((key) => (
            <CheckboxRow
              key={key}
              checked={scopes.includes(key)}
              onChange={() => onChange(normalizeScopesAfterToggle(scopes, key, managerScopes))}
              label={scopeLabel(key, t)}
              description={key}
            />
          ))}
        </div>

        <div className="pt-1 text-xs font-medium text-[var(--text-muted)]">{t("删除与管理权限")}</div>
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-3">
          <CheckboxRow
            checked={scopes.includes("delete:own")}
            onChange={() => onChange(normalizeScopesAfterToggle(scopes, "delete:own", managerScopes))}
            label={t("仅删自己创建的记录")}
            description="delete:own"
          />
          <CheckboxRow
            checked={hasAdmin}
            onChange={() => onChange(normalizeScopesAfterToggle(scopes, "admin", managerScopes))}
            label={t("管理 Locket")}
            description={t("默认授予全部可委派权限，含敏感数据和跨来源删除，可逐项取消")}
          />
          <CheckboxRow
            disabled={!hasAdmin}
            disabledReason={t("需先勾选「管理 Locket」")}
            checked={hasAdmin && scopes.includes("delete:any")}
            onChange={() => onChange(normalizeScopesAfterToggle(scopes, "delete:any", managerScopes))}
            label={
              <span className="inline-flex flex-wrap items-center gap-1.5">
                <span>{t("删任意来源记录")}</span>
                <Badge tone="bad">{t("高敏感")}</Badge>
              </span>
            }
            description={hasAdmin ? t("可删除其他 Agent 或录音记忆") : undefined}
          />
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="text-xs font-medium text-[var(--text-muted)]">
          {t("隐私与敏感数据权限（默认全关）")}
        </div>
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-3">
          {(
            [
              {
                key: "sensitive:write",
                title: t("敏感数据:上报"),
                hint: t("允许 Agent 按场景判断是否标记 sensitivity=sensitive 上报"),
              },
              {
                key: "sensitive:read",
                title: t("敏感数据:读取"),
                hint: t("允许读取敏感事实、实体与依据原文"),
              },
              {
                key: "sensitive:edit",
                title: t("敏感数据:修改"),
                hint: t("允许修改、改标或删除敏感事实"),
              },
            ] as const
          ).map((item) => (
            <CheckboxRow
              key={item.key}
              checked={scopes.includes(item.key)}
              onChange={() => onChange(normalizeScopesAfterToggle(scopes, item.key, managerScopes))}
              label={item.title}
              description={item.hint}
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function SyncPolicyEditor({
  scopes,
  policy,
  isCloudLlm,
  onChange,
}: {
  scopes: string[];
  policy: SyncPolicy;
  isCloudLlm: boolean;
  onChange: (next: SyncPolicy) => void;
}) {
  const { t } = useI18n();
  const [newTime, setNewTime] = useState("21:00");

  const hasWorkWrite =
    scopes.includes("work:write") || scopes.includes("write") || scopes.includes("owner");
  const hasProfileWrite =
    scopes.includes("profile:write") || scopes.includes("write") || scopes.includes("owner");
  const canBackfill = hasWorkWrite || hasProfileWrite ||
    scopes.includes("commitments:write") || scopes.includes("memory:write");
  const anySyncEnabled = policy.sync_on_turn || policy.sync_scheduled || policy.sync_profile_auto;

  const handleAddTime = () => {
    const trimmed = newTime.trim();
    if (!/^\d{2}:\d{2}$/.test(trimmed)) return;
    if (policy.schedule_times.includes(trimmed)) return;
    onChange({
      ...policy,
      schedule_times: [...policy.schedule_times, trimmed].sort(),
    });
  };

  const handleRemoveTime = (timeStr: string) => {
    const filtered = policy.schedule_times.filter((item) => item !== timeStr);
    onChange({
      ...policy,
      schedule_times: filtered.length > 0 ? filtered : ["12:00", "18:00"],
    });
  };

  return (
    <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-xs font-semibold text-[var(--text-primary)]">{t("记忆同步")}</div>
        <span className="text-xs text-[var(--text-muted)]">
          {t("Agent 可调用 MCP get_my_permissions 实时读取规则，无需轮换令牌")}
        </span>
      </div>

      <div className="space-y-2">
        {canBackfill && (
          <label className="flex items-center gap-2 text-xs">
            <span>{t("本地历史补报天数")}</span>
            <input
              type="number"
              className="lk-input w-20 px-2 py-0.5"
              min={1}
              max={MAX_HISTORY_BACKFILL_DAYS}
              placeholder={String(DEFAULT_HISTORY_BACKFILL_DAYS)}
              value={policy.history_backfill_days || ""}
              onChange={(e) => onChange({
                ...policy,
                history_backfill_days: Math.min(
                  MAX_HISTORY_BACKFILL_DAYS,
                  Math.max(0, Math.trunc(e.target.valueAsNumber || 0)),
                ),
              })}
              onBlur={() => {
                if (!policy.history_backfill_days) {
                  onChange({ ...policy, history_backfill_days: DEFAULT_HISTORY_BACKFILL_DAYS });
                }
              }}
            />
          </label>
        )}
        <CheckboxRow
          disabled={!hasWorkWrite}
          disabledReason={t("需先勾选 work:write")}
          checked={hasWorkWrite && policy.sync_on_turn}
          onChange={(checked) => onChange({ ...policy, sync_on_turn: checked })}
          label={t("每轮结束时分条记录新增的用户要求和实际进展（需 work:write）")}
        />

        <div className="space-y-1.5">
          <CheckboxRow
            disabled={!hasWorkWrite}
            disabledReason={t("需先勾选 work:write")}
            checked={hasWorkWrite && policy.sync_scheduled}
            onChange={(checked) => onChange({ ...policy, sync_scheduled: checked })}
            label={t("定时汇总补漏（默认 12:00, 18:00，可编辑时间列表，需 work:write）")}
          />

          {hasWorkWrite && policy.sync_scheduled && (
            <div className="ml-5 flex flex-wrap items-center gap-1.5">
              {policy.schedule_times.map((tm) => (
                <span
                  key={tm}
                  className="inline-flex items-center gap-1 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-2.5 py-0.5 font-mono text-xs"
                >
                  <span>{tm}</span>
                  {policy.schedule_times.length > 1 && (
                    <button
                      type="button"
                      aria-label={t("移除时间 {0}", tm)}
                      onClick={() => handleRemoveTime(tm)}
                      className="cursor-pointer border-0 bg-transparent p-0 text-[var(--text-muted)] hover:text-[var(--bad-fg)]"
                    >
                      <X className="h-3 w-3" aria-hidden="true" />
                    </button>
                  )}
                </span>
              ))}
              <div className="inline-flex items-center gap-1">
                <input
                  type="time"
                  value={newTime}
                  onChange={(e) => setNewTime(e.target.value)}
                  className="lk-input px-2 py-0.5 text-xs"
                />
                <Button size="sm" onClick={handleAddTime}>
                  {t("添加时间")}
                </Button>
              </div>
            </div>
          )}
        </div>

        <CheckboxRow
          disabled={!hasProfileWrite}
          disabledReason={t("需先勾选 profile:write")}
          checked={hasProfileWrite && policy.sync_profile_auto}
          onChange={(checked) => onChange({ ...policy, sync_profile_auto: checked })}
          label={t("自动上报观察到的用户偏好与画像（需 profile:write）")}
        />
      </div>

      {anySyncEnabled && (
        <Banner tone="info" className="text-xs">
          {t("生成和上传记忆可能增加客户端 Token 消耗，首次同步通常消耗更高。")}
        </Banner>
      )}

      {isCloudLlm && (
        <Banner tone="warn" className="text-xs">
          {t(
            "云端整理模型会收到待整理的用户要求、纠正和 Agent 进展。请勿上报敏感原文。",
          )}
        </Banner>
      )}
    </div>
  );
}

function CompactScopeBadges({ scopes, t }: { scopes: string[]; t: TranslateFn }) {
  if (scopes.includes("owner")) {
    return <Badge tone="accent">{t("所有者")}</Badge>;
  }
  const pills: Array<{ key: string; label: string; tone?: "neutral" | "bad" | "accent" | "warn" }> = [];
  const shortNames: Record<string, string> = {
    profile: t("画像"),
    work: t("项目"),
    commitments: t("待办"),
    memory: t("记忆"),
    transcript: t("原始转写"),
  };
  const hasLegacyRead = scopes.includes("read");
  const hasLegacyWrite = scopes.includes("write");

  for (const cat of INFO_CATEGORIES) {
    const r = hasLegacyRead || scopes.includes(`${cat}:read`);
    const w = hasLegacyWrite || scopes.includes(`${cat}:write`);
    if (r && w) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("读/写")}` });
    } else if (r) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("只读")}` });
    } else if (w) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("只写")}` });
    }
  }
  if (scopes.includes("delete:any")) {
    pills.push({ key: "delete:any", label: t("删任意"), tone: "bad" });
  } else if (scopes.includes("delete:own") || scopes.includes("delete")) {
    pills.push({ key: "delete:own", label: t("删自己") });
  }
  if (scopes.includes("admin")) {
    pills.push({ key: "admin", label: "admin", tone: "accent" });
  }
  for (const key of ["sync:initial", "review:manage", "project:manage", "device:manage", "system:read"]) {
    if (scopes.includes(key)) pills.push({ key, label: scopeLabel(key, t), tone: "warn" });
  }
  if (scopes.includes("sensitive:write")) {
    pills.push({ key: "sensitive:write", label: t("敏感:上报"), tone: "warn" });
  }
  if (scopes.includes("sensitive:read")) {
    pills.push({ key: "sensitive:read", label: t("敏感:读取"), tone: "warn" });
  }
  if (scopes.includes("sensitive:edit")) {
    pills.push({ key: "sensitive:edit", label: t("敏感:修改"), tone: "warn" });
  }

  return (
    <div className="flex flex-wrap gap-1">
      {pills.map((p) => (
        <Badge key={p.key} tone={p.tone ?? "neutral"}>
          {p.label}
        </Badge>
      ))}
    </div>
  );
}

function SyncStatusCell({
  syncConfig,
  lang,
  t,
}: {
  syncConfig?: AgentSyncConfig;
  lang: "zh" | "en";
  t: TranslateFn;
}) {
  if (!syncConfig) {
    return <Badge>{t("未配置")}</Badge>;
  }
  const anyEnabled =
    syncConfig.sync_on_turn || syncConfig.sync_scheduled || syncConfig.sync_profile_auto;
  const state = syncConfig.client_sync_state;

  const lastReport = syncConfig.last_report_at
    ? t("最近上报 {0}", fmtTime(syncConfig.last_report_at, lang))
    : null;

  return (
    <div className="flex w-24 flex-col items-start gap-1 text-xs">
      {state === "error" ? (
        <Badge tone="bad">{t("异常")}</Badge>
      ) : state === "active" ? (
        <Badge tone="ok">{t("已生效")}</Badge>
      ) : anyEnabled || state === "awaiting_client" ? (
        <Badge tone="warn">{t("待应用")}</Badge>
      ) : (
        <Badge>{t("未配置")}</Badge>
      )}

      {syncConfig.sync_scheduled && syncConfig.schedule_confirmed_at && (
        <Badge tone="local">{t("已定时")}</Badge>
      )}

      {syncConfig.initial_sync_required ? (
        <Badge tone="warn">{t("待全量")}</Badge>
      ) : syncConfig.initial_full_sync_enabled && syncConfig.initial_sync_completed_at ? (
        <span title={t("首次全量同步完成于 {0}", fmtTime(syncConfig.initial_sync_completed_at, lang))}>
          <Badge tone="local">{t("增量")}</Badge>
        </span>
      ) : (
        <Badge>{t("按需")}</Badge>
      )}

      {syncConfig.initial_history_backfill_required && <Badge tone="warn">{t("待补报")}</Badge>}
      {lastReport && <span className="text-[var(--text-muted)]">{lastReport}</span>}

      {syncConfig.last_sync_note && (
        <p className="m-0 max-w-full truncate text-[var(--text-muted)]" title={syncConfig.last_sync_note}>
          {syncConfig.last_sync_note}
        </p>
      )}
    </div>
  );
}

function SetupInstructions({
  clientId,
  setup,
  token,
  url,
}: {
  clientId: string;
  setup: ConnectionSetupBlock;
  token: string;
  url: string;
}) {
  const { t } = useI18n();
  const name = clientLabel(clientId, t);

  const authHeader = setup.auth_header || `Bearer ${token}`;

  const universalGuideBlock = (
    <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3.5">
      <div className="space-y-1">
        <div className="text-xs font-semibold text-[var(--text-primary)]">
          {t("通用 MCP 接入参数（支持 HTTP/HTTPS 或 stdio 的任意 Agent 通用）")}
        </div>
        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
          {t(
            "无论客户端在界面里手动填写、还是 Agent 通过安全输入框向你索取令牌，都可直接使用以下标准参数（令牌仅显示这一次）：",
          )}
        </p>
      </div>

      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs">
        <dt className="text-[var(--text-muted)]">{t("服务器名称")}</dt>
        <dd className="m-0 font-mono font-medium">locket</dd>
        <dt className="text-[var(--text-muted)]">{t("传输类型")}</dt>
        <dd className="m-0 font-mono">Streamable HTTP (HTTP/HTTPS)</dd>
        <dt className="text-[var(--text-muted)]">{t("请求头名称")}</dt>
        <dd className="m-0 font-mono">Authorization</dd>
      </dl>

      <CopyBox text={url} label={t("MCP 地址:")} />
      <CopyBox text={authHeader} label={t("Authorization 请求头值（已含 Bearer 前缀）:")} />
      <CopyBox text={token} label={t("纯令牌（用于客户端安全输入框或环境变量 {0}）:", setup.token_env || "LOCKET_TOKEN")} />

      {setup.stdio ? (
        <details className="lk-details" open={clientId === "other"}>
          <summary>
            {t("本机 stdio 方式（客户端直接拉起 Locket MCP 进程，无需 HTTP 地址）")}
          </summary>
          <div className="mt-2.5 space-y-2.5">
            {setup.stdio_command && (
              <CopyBox text={setup.stdio_command} label={t("启动命令:")} />
            )}
            {setup.stdio_env && (
              <CopyBox text={setup.stdio_env} label={t("环境变量:")} />
            )}
            <CopyBox text={setup.stdio} label={t("stdio JSON 配置:")} />
          </div>
        </details>
      ) : (
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {t("当前为远程或容器接入，请使用上方的 HTTP/HTTPS 方式（stdio 仅适用于与 Locket 同机的本机客户端）。")}
        </p>
      )}
    </div>
  );

  if (clientId === "kiro") {
    return (
      <div className="space-y-3">
        {setup.link && (
          <div>
            <a
              href={setup.link}
              target={setup.link.startsWith("https:") ? "_blank" : undefined}
              rel="noopener"
              className="lk-btn lk-btn-primary px-3.5 py-1.5 text-sm no-underline"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("添加到 Kiro")}</span>
            </a>
          </div>
        )}
        {setup.path && (
          <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
            {t(
              "链接经过 kiro.dev 网页打开 Kiro,令牌会出现在它的网址里。介意的话,把下面的配置粘贴到 {0}(已有内容时只加 locket 这一项),保存后 Kiro 自动连接。",
              setup.path,
            )}
          </p>
        )}
        {setup.json && <CopyBox text={setup.json} />}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "cursor" || clientId === "vscode") {
    return (
      <div className="space-y-3">
        {setup.link && (
          <div>
            <a
              href={setup.link}
              target={setup.link.startsWith("https:") ? "_blank" : undefined}
              rel="noopener"
              className="lk-btn lk-btn-primary px-3.5 py-1.5 text-sm no-underline"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("添加到 {0}", name)}</span>
            </a>
          </div>
        )}
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {t("点击后 {0} 会打开并请你确认添加。", name)}
        </p>
        {setup.link && (
          <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
            {t("深链会把令牌放在链接里（会出现在浏览器历史与剪贴板中）；介意的话请改用下方 JSON 配置手动粘贴。")}
          </p>
        )}
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={
              setup.path
                ? t("跨设备配置或一键链接未生效时，可直接粘贴到 {0} 并保存：", setup.path)
                : t("HTTP 方式(服务运行时可用,管理工具立即生效):")
            }
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "codex") {
    return (
      <div className="space-y-3">
        {setup.toml && (
          <CopyBox
            text={setup.toml}
            label={t(
              "推荐（最稳妥，无需安装 codex 命令或配置环境变量）：将以下内容追加到 {0}（如已有 [mcp_servers.locket] 请先替换），保存后重启 Codex：",
              setup.path || "~/.codex/config.toml",
            )}
          />
        )}

        {setup.command && (
          <details className="lk-details">
            <summary>
              {t("改用命令行方式（仅限已在当前电脑终端安装 codex CLI）")}
            </summary>
            <div className="mt-2.5 space-y-2.5">
              {setup.env_posix && (
                <CopyBox
                  text={setup.env_posix}
                  label={t("先把令牌设为环境变量（建议写入 ~/.zshrc 或 ~/.bashrc 以免重开失效）。macOS、Linux:")}
                />
              )}
              {setup.env_windows && (
                <CopyBox text={setup.env_windows} label={t("Windows(设置后重新打开终端):")} />
              )}
              <CopyBox text={setup.command} label={t("再运行这条命令,然后重新打开 Codex:")} />
            </div>
          </details>
        )}

        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "claude-code") {
    return (
      <div className="space-y-3">
        {setup.command && (
          <CopyBox text={setup.command} label={t("在终端运行这条命令,然后重新打开 {0}:", name)} />
        )}
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={
              setup.path
                ? t("若终端未安装 claude 命令或使用桌面/插件版，可直接将以下配置加入 {0}：", setup.path)
                : t("HTTP 方式(服务运行时可用,管理工具立即生效):")
            }
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "gemini-cli") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t(
              "推荐：将以下配置加入 {0}（Gemini CLI 的 Streamable HTTP 使用 httpUrl 字段），保存后生效：",
              setup.path || "~/.gemini/settings.json",
            )}
          />
        )}
        {setup.command && (
          <details className="lk-details">
            <summary>
              {t("或通过命令行添加（需已在终端安装 gemini CLI）")}
            </summary>
            <div className="mt-2.5">
              <CopyBox text={setup.command} label={t("在终端运行这条命令,然后重新打开 {0}:", name)} />
            </div>
          </details>
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "antigravity") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t(
              "将以下配置添加到 {0}（或工作区 .agents/mcp_config.json，注意远程地址字段为 serverUrl）：",
              setup.path || "~/.gemini/config/mcp_config.json",
            )}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "windsurf") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t(
              "在 Windsurf（Cascade → Manage MCPs → View raw config）或 {0} 中加入以下配置：",
              setup.path || "~/.codeium/windsurf/mcp_config.json",
            )}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "trae") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t(
              "在 Trae（设置 → MCP → 手动创建/粘贴 JSON）或 {0}（也可放在项目 .trae/mcp.json）中加入：",
              setup.path || "~/.trae/mcp.json",
            )}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "cherry-studio") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t("在 Cherry Studio（设置 → MCP 服务器 → 添加 → 从 JSON 导入）粘贴以下配置：")}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "openclaw") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t("在 OpenClaw 控制台（Settings → MCP → Add server）选择 Streamable HTTP，或导入以下 JSON：")}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (
    clientId === "workbuddy" ||
    clientId === "doubao-work" ||
    clientId === "xiaodou" ||
    clientId === "muse"
  ) {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t("在 {0} 的 MCP 设置中选择导入 JSON，或直接使用下方通用参数手填：", name)}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "claude-desktop") {
    return (
      <div className="space-y-3">
        {setup.json && (
          <CopyBox
            text={setup.json}
            label={t(
              "将以下配置添加到 {0}（已有 mcpServers 时只加入 locket 一项），保存后重启 Claude Desktop：",
              setup.path || "~/Library/Application Support/Claude/claude_desktop_config.json",
            )}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "deepseek-harness") {
    return (
      <div className="space-y-3">
        {(setup.yaml || setup.snippet || setup.json) && (
          <CopyBox
            text={setup.yaml || setup.snippet || setup.json || ""}
            label={t(
              "将以下 MCP 配置添加到 {0}：",
              setup.path || "~/.dsh/profiles/default/cordis.patch.yml",
            )}
          />
        )}
        {setup.command && (
          <CopyBox text={setup.command} label={t("或通过命令行添加：")} />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  if (clientId === "hermes") {
    return (
      <div className="space-y-3">
        {setup.command && (
          <CopyBox text={setup.command} label={t("在终端运行这条命令,然后重新打开 {0}:", name)} />
        )}
        {(setup.yaml || setup.snippet || setup.json) && (
          <CopyBox
            text={setup.yaml || setup.snippet || setup.json || ""}
            label={t(
              "或将以下配置加入到 {0}：",
              setup.path || "~/.hermes/config.yaml",
            )}
          />
        )}
        {universalGuideBlock}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {setup.yaml && (
        <CopyBox text={setup.yaml} label={t("YAML 配置（复制到客户端配置文件）:")} />
      )}
      {setup.json && (
        <CopyBox text={setup.json} label={t("HTTP/HTTPS JSON 配置（复制到客户端 MCP 配置文件）:")} />
      )}
      {universalGuideBlock}
    </div>
  );
}

interface EditAccessDraft {
  id: number;
  name: string;
  revision: number;
  projects: Record<string, "read" | "write"> | null;
  paused: boolean;
  paused_until: string | null;
  expires_at: string | null;
}

export function AgentsView({ live }: AgentsViewProps) {
  const { t, tb, lang } = useI18n();
  const { toast, showError } = useToast();
  const confirm = useConfirm();
  const act = useConsoleAction(live);
  const { isOwner, managerScopes, registerDirty } = useConsole();
  const effectiveManagerScopes = managerScopes.length > 0 ? managerScopes : MANAGER_SCOPES;

  const [agentLocation, setLocation] = useState<"local" | "remote" | "online">("local");
  const picker = useRef<HTMLDivElement>(null);
  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [grantsMap, setGrantsMap] = useState<Record<string, AgentGrantItem>>({});
  const [logItems, setLogItems] = useState<AdminLogEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  // Create modal & builder state
  const [createOpen, setCreateOpen] = useState(false);
  const [projectOptions, setProjectOptions] = useState<{ id: number; name: string }[]>();
  const [projectId, setProjectId] = useState("");
  const [newProject, setNewProject] = useState("");
  const [projectMode, setProjectMode] = useState("read");
  useEffect(() => {
    if (!createOpen) return;
    let active = true;
    apiGet<{ projects: { id: number; name: string }[] }>("/api/admin/agents/access")
      .then((data) => { if (active) setProjectOptions(data.projects); })
      .catch(() => { if (active) setProjectOptions(undefined); });
    return () => { active = false; };
  }, [createOpen]);
  const projectScope = projectId === "new"
    ? { projects: {}, new_project: newProject.trim() }
    : projectId ? { projects: { [projectId]: projectMode } } : {};
  const label = (zh: string, en: string) => lang === "en" ? en : zh;
  const [client, setClient] = useState<string>("kiro");
  const [name, setName] = useState<string>(DEFAULT_NAMES.kiro);
  const [scopes, setScopes] = useState<string[]>([...PERMISSION_PRESETS[0].scopes]);
  const [syncPolicy, setSyncPolicy] = useState<SyncPolicy>({ ...DEFAULT_SYNC_POLICY });
  const [installSkill, setInstallSkill] = useState(true);
  const [viaOptions, setViaOptions] = useState<ConnectionOption[]>([]);
  const [via, setVia] = useState<string>("local");
  const [riskConfirmed, setRiskConfirmed] = useState(false);
  const [creating, setCreating] = useState(false);
  const [cleaningOrphans, setCleaningOrphans] = useState(false);

  // Token verify widget state
  const [verifyTokenInput, setVerifyTokenInput] = useState("");
  const [verifying, setVerifying] = useState(false);
  const [verifyResult, setVerifyResult] = useState<Record<string, unknown> | null>(null);
  const [verifyError, setVerifyError] = useState("");

  // WP6：令牌小眼睛(仅回环 owner 可查)显示状态与缓存
  const [tokenSecrets, setTokenSecrets] = useState<Record<string, string>>({});
  const [visibleTokens, setVisibleTokens] = useState<Record<string, boolean>>({});
  const [loadingTokenName, setLoadingTokenName] = useState<string | null>(null);
  // 令牌轮换/删除后，名字相同的缓存就是已作废的旧密钥；epoch 用来丢弃轮换前发出的慢请求。
  const tokenEpochRef = useRef<Record<string, number>>({});

  const forgetTokenSecret = useCallback((name: string) => {
    tokenEpochRef.current[name] = (tokenEpochRef.current[name] ?? 0) + 1;
    const drop = <T,>(prev: Record<string, T>): Record<string, T> => {
      if (!(name in prev)) return prev;
      const next = { ...prev };
      delete next[name];
      return next;
    };
    setTokenSecrets(drop);
    setVisibleTokens(drop);
  }, []);

  // Live preview in Create builder
  const [showCreatePreview, setShowCreatePreview] = useState(false);
  const [createPreviewPrompt, setCreatePreviewPrompt] = useState<{ zh: string; en: string } | null>(null);
  const [loadingCreatePreview, setLoadingCreatePreview] = useState(false);

  // Result card & in-modal setup guide
  const [createdResult, setCreatedResult] = useState<ConnectionResult | null>(null);
  const [modalResult, setModalResult] = useState<ConnectionResult | null>(null);
  const [preferredViaMode, setPreferredViaMode] = useState<ModalPresetMode>("local");
  const [promptLang, setPromptLang] = useState<"zh" | "en">(lang);
  const resultRef = useRef<HTMLDivElement | null>(null);
  const [viaGuard] = useState(() => makeRequestGuard());
  const detailRequestRef = useRef(0);

  // Edit modal (two-step split save: connections/update + agents/access)
  const [editingToken, setEditingToken] = useState<TokenInfo | null>(null);
  const [editingName, setEditingName] = useState("");
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [editingDetail, setEditingDetail] = useState<ConnectionDetailResponse | null>(null);
  const [editingGrant, setEditingGrant] = useState<AgentGrantItem | null>(null);
  const [editingScopes, setEditingScopes] = useState<string[]>([]);
  const [editingSyncPolicy, setEditingSyncPolicy] = useState<SyncPolicy>({ ...DEFAULT_SYNC_POLICY });
  const [editingGeneratedPrompt, setEditingGeneratedPrompt] = useState<{ zh: string; en: string }>({
    zh: "",
    en: "",
  });
  const [editingCustomPrompt, setEditingCustomPrompt] = useState<{ zh: string | null; en: string | null }>({
    zh: null,
    en: null,
  });
  const [editPromptLang, setEditPromptLang] = useState<"zh" | "en">(lang);
  const [savingEdit, setSavingEdit] = useState(false);
  const [grantsDirty, setGrantsDirty] = useState(false);
  const [accessDirty, setAccessDirty] = useState(false);
  const [editAccess, setEditAccess] = useState<EditAccessDraft | null>(null);
  const [editProjectsCatalog, setEditProjectsCatalog] = useState<Array<{ id: number; name: string }>>([]);
  const [editPause, setEditPause] = useState("");
  const [editExpiry, setEditExpiry] = useState("");
  const [editStep1Notice, setEditStep1Notice] = useState("");
  const [editRiskConfirmed, setEditRiskConfirmed] = useState(false);
  const [copiedEditPrompt, setCopiedEditPrompt] = useState(false);

  // Global instructions state
  const [globalInst, setGlobalInst] = useState<{ zh: string; en: string; updated_at?: string | null }>({
    zh: "",
    en: "",
    updated_at: null,
  });
  const [globalLang, setGlobalLang] = useState<"zh" | "en">(lang);
  const [savingGlobal, setSavingGlobal] = useState(false);

  // Local agent auto-detect & one-click apply state
  const [detectLocal, setDetectLocal] = useState<DetectLocalResponse | null>(null);
  const [detectingLocal, setDetectingLocal] = useState(true);
  const [applyingClient, setApplyingClient] = useState<string | null>(null);
  const [removingClient, setRemovingClient] = useState<string | null>(null);
  const [appliedResult, setAppliedResult] = useState<ApplyLocalResponse | null>(null);
  const [firstCallName, setFirstCallName] = useState<string | null>(null);
  const [appliedPromptLang, setAppliedPromptLang] = useState<"zh" | "en">(lang);

  const isCloudLlm = live.status?.privacy.llm.mode === "cloud";

  useEffect(() => {
    setPromptLang(lang);
    setEditPromptLang(lang);
    setGlobalLang(lang);
    setAppliedPromptLang(lang);
  }, [lang]);

  const loadLocalDetect = useCallback(async () => {
    setDetectingLocal(true);
    try {
      const res = await apiGet<DetectLocalResponse>("/api/admin/connections/detect_local").catch(() => null);
      setDetectLocal(res);
    } finally {
      setDetectingLocal(false);
    }
  }, []);

  const loadTokensAndLog = useCallback(async () => {
    setLoading(true);
    try {
      const [tokRes, grantsRes, logRes, globalRes] = await Promise.all([
        apiGet<{ items: TokenInfo[] }>("/api/admin/tokens"),
        apiGet<{ items: AgentGrantItem[] }>("/api/admin/connections/grants").catch(() => ({ items: [] })),
        apiGet<{ items: AdminLogEntry[] }>("/api/admin/log").catch(() => ({ items: [] })),
        apiGet<{ zh: string; en: string; updated_at?: string | null }>("/api/admin/agents/global_instructions").catch(() => ({
          zh: "",
          en: "",
          updated_at: null,
        })),
      ]);
      const items = (tokRes.items ?? []).filter(token => !["macos", "windows", "desktop-console"].includes(token.client));
      setTokens(items);
      const nextGrants: Record<string, AgentGrantItem> = {};
      for (const g of grantsRes.items ?? []) {
        nextGrants[g.name] = g;
      }
      setGrantsMap(nextGrants);
      // 列表里已经没有的名字(已删除/已清理)，顺手丢掉缓存的密钥。
      const alive = new Set(items.filter((token) => !token.revoked).map((token) => token.name));
      const keep = <T,>(prev: Record<string, T>): Record<string, T> => {
        const stale = Object.keys(prev).filter((name) => !alive.has(name));
        if (stale.length === 0) return prev;
        const next = { ...prev };
        for (const name of stale) delete next[name];
        return next;
      };
      setTokenSecrets(keep);
      setVisibleTokens(keep);
      setLogItems(logRes.items ?? []);
      setGlobalInst({
        zh: globalRes.zh ?? "",
        en: globalRes.en ?? "",
        updated_at: globalRes.updated_at ?? null,
      });
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadViaOptions = useCallback(async (selectedClient: string) => {
    const { signal, isCurrent } = viaGuard.next();
    try {
      const res = await apiGet<ConnectionOptionsResponse>(
        `/api/admin/connections/options?${new URLSearchParams({ client: selectedClient })}`,
        signal,
      );
      if (!isCurrent()) return;
      const opts = res.options ?? [];
      setViaOptions(opts);
      setVia((prev) => {
        if (preferredViaMode === "remote") {
          const remoteOrder = ["lan", "tailscale", "public", "custom", "local"];
          for (const candidate of remoteOrder) {
            if (opts.some((o) => o.via === candidate && o.available)) return candidate;
          }
        } else if (preferredViaMode === "online") {
          const onlineOrder = ["public", "custom", "tailscale", "lan", "local"];
          for (const candidate of onlineOrder) {
            if (opts.some((o) => o.via === candidate && o.available)) return candidate;
          }
        }
        if (opts.some((o) => o.via === prev && o.available)) return prev;
        if (res.default && opts.some((o) => o.via === res.default && o.available)) return res.default;
        return opts.find((o) => o.available)?.via ?? "local";
      });
    } catch {
      if (isCurrent()) setViaOptions([]);
    }
  }, [preferredViaMode, viaGuard]);

  useEffect(() => {
    void loadTokensAndLog();
    void loadLocalDetect();
    return () => viaGuard.abort();
  }, [loadTokensAndLog, loadLocalDetect, viaGuard]);

  useEffect(() => {
    registerDirty("agents-edit", Boolean(editingToken && (grantsDirty || accessDirty)));
    return () => registerDirty("agents-edit", false);
  }, [editingToken, grantsDirty, accessDirty, registerDirty]);

  useEffect(() => {
    void loadViaOptions(client);
  }, [client, loadViaOptions]);

  // Live preview prompt for Create form（WP9：带超时并丢弃过期响应）
  useEffect(() => {
    if (!createOpen || preferredViaMode === "auto" || !showCreatePreview) return;
    let cancelled = false;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoadingCreatePreview(true);
      try {
        const res = await apiPost<{ zh: string; en: string }>(
          "/api/admin/connections/preview_prompt",
          { scopes, sync_policy: syncPolicy, client, via, name: name.trim() },
          undefined,
          controller.signal,
        );
        if (!cancelled) setCreatePreviewPrompt(res);
      } catch {
        // ignore transient preview error / abort
      } finally {
        if (!cancelled) setLoadingCreatePreview(false);
      }
    }, 180);
    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [createOpen, preferredViaMode, showCreatePreview, scopes, syncPolicy, client, via, name]);

  // Live preview prompt for Edit Modal
  useEffect(() => {
    if (!editingToken || loadingDetail) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiPost<{ zh: string; en: string }>("/api/admin/connections/preview_prompt", {
          scopes: editingScopes,
          sync_policy: editingSyncPolicy,
          client: editingDetail?.client ?? editingToken.client,
          via: editingDetail?.via ?? editingToken.via,
          name: editingName.trim() || editingToken.name,
        });
        if (current) {
          setEditingGeneratedPrompt(res);
        }
      } catch {
        // ignore transient preview error
      }
    }, 180);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [
    editingToken,
    editingName,
    loadingDetail,
    editingScopes,
    editingSyncPolicy,
    editingDetail?.client,
    editingDetail?.via,
  ]);

  const handleClientChange = (nextClient: string) => {
    setClient(nextClient);
    const trimmed = name.trim();
    if (!trimmed || Object.values(DEFAULT_NAMES).includes(trimmed)) {
      setName(DEFAULT_NAMES[nextClient] || "agent");
    }
  };

  // Unchecking a newly selected manager preset must also undo its extra grants.
  const beforeManager = useRef<string[] | null>(null);
  const toggleManager = (current: string[], next: string[]) => {
    if (!current.includes("admin") && next.includes("admin")) beforeManager.current = current;
    if (current.includes("admin") && !next.includes("admin") && beforeManager.current) {
      const restored = beforeManager.current.filter(key => next.includes(key));
      beforeManager.current = null;
      return restored;
    }
    return next;
  };

  const handleCreateScopesChange = (nextScopes: string[]) => {
    nextScopes = toggleManager(scopes, nextScopes);
    setScopes(nextScopes);
    setRiskConfirmed(false);
    setSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleCreatePresetSelect = (_presetId: string, nextScopes: string[]) => {
    if (nextScopes.includes("admin")) toggleManager(scopes, nextScopes);
    else beforeManager.current = null;
    // 选择预设只调整权限；同步策略保持默认关闭，由用户显式开启(WP5)。
    setScopes(nextScopes);
    setRiskConfirmed(false);
    setSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleEditScopesChange = (nextScopes: string[], preset = false) => {
    if (preset && !nextScopes.includes("admin")) beforeManager.current = null;
    else nextScopes = toggleManager(editingScopes, nextScopes);
    setGrantsDirty(true);
    setEditRiskConfirmed(false);
    setEditingScopes(nextScopes);
    setEditingSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleEditPresetSelect = (_presetId: string, nextScopes: string[]) => {
    handleEditScopesChange(nextScopes, true);
  };

  const hasCreateHighRisk = scopes.some(isHighRiskScope) || via === "public" || via === "custom";
  const needsRiskConfirm = hasCreateHighRisk;

  // WP9：接入方式自带的警告(如局域网 http 明文传输令牌)。
  const selectedViaWarning = viaOptions.find((opt) => opt.via === via)?.warning;

  const projectSelector = projectOptions === undefined ? (
    <p className="text-xs text-[var(--text-muted)]">
      {label("当前未选择项目范围，新接入按分类授权。", "New connections will use category grants without project limits.")}
    </p>
  ) : (
    <div className="space-y-2 text-sm">
      <label className="block">{label("项目范围", "Project access")}
        <select className="lk-select block w-full" value={projectId}
          onChange={(e) => setProjectId(e.target.value)}>
          <option value="">{label("按分类授权，不限定项目", "Category grants without project limits")}</option>
          {projectOptions.map((p) => <option key={p.id} value={p.id}>{p.name} (#{p.id})</option>)}
          <option value="new">{label("新建项目并仅授权此项目", "Create and restrict to a new project")}</option>
        </select>
      </label>
      {projectId === "new" ? (
        <input className="lk-input w-full" maxLength={120} value={newProject}
          placeholder={label("项目名称，读写沿用工作权限", "Project name, follows work permissions")}
          onChange={(e) => setNewProject(e.target.value)} />
      ) : projectId && (
        <select className="lk-select" aria-label={label("项目权限", "Project permission")}
          value={projectMode} onChange={(e) => setProjectMode(e.target.value)}>
          <option value="read">{label("只读", "Read only")}</option>
          <option value="write">{label("读写，仍受分类权限限制", "Read and write within category grants")}</option>
        </select>
      )}
      {projectId && scopes.includes("admin") && <p>{label("限制项目请先移除管理权限", "Remove admin to restrict projects")}</p>}
    </div>
  );

  const openCreateModal = (initialClient = "kiro", presetMode: ModalPresetMode = "local") => {
    setProjectId("");
    setNewProject("");
    setProjectMode("read");
    setProjectOptions(undefined);
    setPreferredViaMode(presetMode);
    setModalResult(null);
    setClient(initialClient);
    setName(DEFAULT_NAMES[initialClient] || initialClient || "agent");
    beforeManager.current = null;
    setScopes([...PERMISSION_PRESETS[0].scopes]);
    setSyncPolicy({ ...DEFAULT_SYNC_POLICY });
    setInstallSkill(true);
    setRiskConfirmed(false);
    setShowCreatePreview(false);
    setCreatePreviewPrompt(null);
    setLoadingCreatePreview(false);
    if (presetMode === "local" || presetMode === "auto") {
      setVia("local");
    } else if (presetMode === "remote") {
      setVia("lan");
    } else if (presetMode === "online") {
      setVia("public");
    }
    setCreateOpen(true);
  };

  const openReconfigureModal = (clientId: string) => {
    openCreateModal(clientId, "auto");
    const local = tokens.filter((token) => token.client === clientId && token.via === "local" && !token.revoked);
    const existing = local.length === 1 ? local[0] : undefined;
    setName(existing?.name ?? "");
    if (existing) {
      const nextScopes = expandScopesForEditor(existing.scopes);
      setScopes(nextScopes);
      const config = existing.sync_config;
      const policy: SyncPolicy = config ? {
        sync_on_turn: config.sync_on_turn,
        sync_scheduled: config.sync_scheduled,
        schedule_times: config.schedule_times ?? DEFAULT_SYNC_POLICY.schedule_times,
        sync_profile_auto: config.sync_profile_auto,
        history_backfill_days: config.history_backfill_days ?? DEFAULT_HISTORY_BACKFILL_DAYS,
      } : DEFAULT_SYNC_POLICY;
      setSyncPolicy(clampSyncPolicyWithScopes(policy, nextScopes));
    }
  };

  // WP5：高风险权限(admin / delete:any / sensitive:*)写入前二次确认。
  const confirmHighRiskScopes = async (grants = scopes): Promise<boolean> => {
    const risky = grants.filter(s => s.endsWith(":manage") || s === "system:read" || s === "sync:initial").map(s => scopeLabel(s, t));
    if (grants.includes("admin")) risky.push(t("管理 Locket"));
    if (grants.includes("delete:any")) risky.push(t("删除任意来源记录"));
    if (grants.some((s) => s.startsWith("sensitive:"))) risky.push(t("敏感数据权限"));
    if (risky.length === 0) return true;
    return confirm({
      title: t("确认高风险权限"),
      message: t(
        "你即将授予 {0} 级权限。任何持有该令牌的 Agent 都能执行对应操作，请确认你信任它。",
        risky.join(t("、")),
      ),
      confirmLabel: t("确认权限并写入"),
      danger: true,
    });
  };

  const handleApplyLocal = async () => {
    if (applyingClient || removingClient || !scopes.length) return;
    if (needsRiskConfirm && !riskConfirmed) {
      toast(t("请先勾选核对高风险权限与接入风险"), true);
      return;
    }
    if (!(await confirmHighRiskScopes())) return;
    setApplyingClient(client);
    try {
      const res = await act(
        () =>
          apiPost<ApplyLocalResponse>(
            "/api/admin/connections/apply_local",
            {
              client,
              name: name.trim(),
              scopes,
              sync_policy: syncPolicy,
              ...projectScope,
              install_skill: installSkill,
              via: "local",
              confirm: riskConfirmed,
            },
            undefined,
            AbortSignal.timeout(30000),
          ),
        t("已写入 {0} 的 MCP 配置", clientLabel(client, t)),
      );
      if (res) {
        forgetTokenSecret(res.connection.name);
        setCreateOpen(false);
        setAppliedResult(res);
        setFirstCallName(res.connection.name);
        await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
      }
    } finally {
      setApplyingClient(null);
    }
  };

  const handleRemoveLocal = async (item: DetectedLocalClient, revokeTokens: boolean) => {
    if (applyingClient || removingClient) return;
    const lbl = clientLabel(item.client, t);
    const ok = await confirm({
      title: revokeTokens ? t("删除 {0} 接入并撤销令牌", lbl) : t("仅移除 {0} 本机配置", lbl),
      message: revokeTokens
        ? t(
            item.config_path
              ? "将从 {0} 安全移除 Locket MCP 配置（保留其他服务并备份原文件），同时撤销对应令牌并清理 Skill。其他使用该令牌的终端也将失效。"
              : "将移除 {0} 本机配置并撤销对应令牌。其他使用该令牌的终端也将失效。",
            item.config_path || lbl,
          )
        : t(
            item.config_path
              ? "仅从 {0} 移除 Locket MCP 配置条目（保留其他服务并备份原文件），不撤销服务端令牌（revoke_tokens=false），已上报记录保留。"
              : "仅移除 {0} 本机配置，保留服务端令牌与已上报记录。",
            item.config_path || lbl,
          ),
      confirmLabel: revokeTokens ? t("移除并撤销令牌") : t("仅移除本机配置"),
      danger: revokeTokens,
    });
    if (!ok) return;

    setRemovingClient(item.client);
    try {
      const res = await act(
        () =>
          apiPost<RemoveLocalResponse>(
            "/api/admin/connections/remove_local",
            {
              client: item.client,
              revoke_tokens: revokeTokens,
              remove_skill: revokeTokens,
            },
            undefined,
            AbortSignal.timeout(30000),
          ),
        revokeTokens
          ? t("已删除 {0} 接入并撤销令牌", lbl)
          : t("已移除 {0} 本机配置（保留服务端令牌）", lbl),
      );
      if (res) {
        for (const revokedName of res.removed.revoked_tokens ?? []) forgetTokenSecret(revokedName);
        if (appliedResult?.connection.client === item.client) {
          setAppliedResult(null);
        }
        await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
      }
    } finally {
      setRemovingClient(null);
    }
  };

  const handleCreate = async () => {
    if (needsRiskConfirm && !riskConfirmed) {
      toast(t("请先勾选核对高风险权限与连接地址风险"), true);
      return;
    }
    if (!(await confirmHighRiskScopes())) return;
    setCreating(true);
    try {
      const res = await act(() =>
        apiPost<ConnectionResult>(
          "/api/admin/connections",
          {
            client,
            name: name.trim(),
            via,
            scopes,
            ...projectScope,
            confirm: riskConfirmed,
            sync_policy: syncPolicy,
          },
          undefined,
          AbortSignal.timeout(30000),
        ),
      );
      if (res) {
        forgetTokenSecret(res.name);
        setCreatedResult(res);
        setModalResult(res);
        setRiskConfirmed(false);
        await loadTokensAndLog();
      }
    } finally {
      setCreating(false);
    }
  };

  const openEditModal = async (tok: TokenInfo) => {
    const requestId = ++detailRequestRef.current;
    beforeManager.current = null;
    setEditingToken(tok);
    setEditingName(tok.name);
    setGrantsDirty(false);
    setAccessDirty(false);
    setEditStep1Notice("");
    setEditRiskConfirmed(false);
    setEditPause("");
    setEditExpiry("");
    setEditAccess(null);
    setEditProjectsCatalog([]);
    setLoadingDetail(true);
    setEditingDetail(null);
    setEditingGrant(grantsMap[tok.name] ?? null);
    const fallbackScopes = expandScopesForEditor(tok.scopes);
    setEditingScopes(fallbackScopes);
    setEditingSyncPolicy(
      tok.sync_config
        ? clampSyncPolicyWithScopes(
            {
              sync_on_turn: tok.sync_config.sync_on_turn,
              sync_scheduled: tok.sync_config.sync_scheduled,
              schedule_times: tok.sync_config.schedule_times?.length
                ? tok.sync_config.schedule_times
                : ["12:00", "18:00"],
              sync_profile_auto: tok.sync_config.sync_profile_auto,
              history_backfill_days: tok.sync_config.history_backfill_days ?? DEFAULT_HISTORY_BACKFILL_DAYS,
            },
            fallbackScopes,
          )
        : { ...DEFAULT_SYNC_POLICY },
    );
    setEditingCustomPrompt({
      zh: tok.sync_config?.custom_prompt_zh ?? null,
      en: tok.sync_config?.custom_prompt_en ?? null,
    });
    try {
      const [detailRes, grantsRes, accessRes] = await Promise.allSettled([
        apiGet<ConnectionDetailResponse>(
          `/api/admin/connections/detail?${new URLSearchParams({ name: tok.name })}`,
          AbortSignal.timeout(15000),
        ),
        apiGet<{ items: AgentGrantItem[] }>("/api/admin/connections/grants", AbortSignal.timeout(15000)),
        isOwner
          ? apiGet<{ items: EditAccessDraft[]; projects: Array<{ id: number; name: string }> }>(
              `/api/admin/agents/access?${new URLSearchParams({ name: tok.name })}`,
              AbortSignal.timeout(15000),
            )
          : Promise.reject(new Error("owner_only")),
      ]);
      if (requestId !== detailRequestRef.current) return;

      if (grantsRes.status === "fulfilled") {
        const nextMap: Record<string, AgentGrantItem> = {};
        for (const item of grantsRes.value.items ?? []) nextMap[item.name] = item;
        setGrantsMap(nextMap);
        setEditingGrant(nextMap[tok.name] ?? null);
      }

      if (detailRes.status === "fulfilled") {
        const detail = detailRes.value;
        setEditingDetail(detail);
        const nextScopes = expandScopesForEditor(detail.scopes ?? tok.scopes);
        setEditingScopes(nextScopes);
        const sc = detail.sync_config;
        if (sc) {
          setEditingSyncPolicy(
            clampSyncPolicyWithScopes(
              {
                sync_on_turn: sc.sync_on_turn,
                sync_scheduled: sc.sync_scheduled,
                schedule_times: sc.schedule_times?.length ? sc.schedule_times : ["12:00", "18:00"],
                sync_profile_auto: sc.sync_profile_auto,
                history_backfill_days: sc.history_backfill_days ?? DEFAULT_HISTORY_BACKFILL_DAYS,
              },
              nextScopes,
            ),
          );
          setEditingCustomPrompt({
            zh: sc.custom_prompt_zh ?? null,
            en: sc.custom_prompt_en ?? null,
          });
        }
        setEditingGeneratedPrompt(detail.generated_prompt ?? detail.prompt ?? { zh: "", en: "" });
      }

      if (accessRes.status === "fulfilled") {
        const matched = accessRes.value.items.find((a) => a.name === tok.name) ?? null;
        setEditAccess(matched);
        setEditProjectsCatalog(accessRes.value.projects ?? []);
      }
    } finally {
      if (requestId === detailRequestRef.current) setLoadingDetail(false);
    }
  };

  const closeEdit = async () => {
    if (grantsDirty || accessDirty) {
      const ok = await confirm({
        title: t("放弃未保存的修改？"),
        message: t("关闭后这些修改不会保存。"),
        confirmLabel: t("放弃修改"),
        danger: true,
      });
      if (!ok) return;
    }
    setEditingToken(null);
  };

  const addedHighRiskScopes = editingToken
    ? editingScopes.filter(
        (key) => isHighRiskScope(key) && !expandScopesForEditor(editingToken.scopes).includes(key),
      )
    : [];

  const handleSaveEdit = async () => {
    if (!editingToken || !editingName.trim()) return;
    if (addedHighRiskScopes.length > 0 && !editRiskConfirmed) {
      toast(t("新增了高风险权限，请先勾选下方确认框"), true);
      return;
    }
    if (!(await confirmHighRiskScopes(addedHighRiskScopes))) return;

    const oldName = editingToken.name;
    const trimmedName = editingName.trim();
    const renamed = trimmedName !== oldName;
    const useGrantVersion = Boolean(editingGrant && (!isOwner || !renamed));

    setSavingEdit(true);
    let activeName = oldName;
    try {
      // 第一步：分类权限与同步策略（支持版本化校验）
      if (grantsDirty || !accessDirty) {
        const body: Record<string, unknown> = {
          name: oldName,
          scopes: editingScopes,
          sync_policy: editingSyncPolicy,
        };
        if (useGrantVersion && editingGrant) {
          body.grant_version = editingGrant.version;
          if (editingGrant.created_by_me) {
            body.custom_prompt = {
              zh: editingCustomPrompt.zh ?? "",
              en: editingCustomPrompt.en ?? "",
            };
          }
        } else {
          if (renamed) body.new_name = trimmedName;
          body.custom_prompt = {
            zh: editingCustomPrompt.zh ?? "",
            en: editingCustomPrompt.en ?? "",
          };
        }

        try {
          const res = await apiPost<{ name: string }>(
            "/api/admin/connections/update",
            body,
            undefined,
            AbortSignal.timeout(20000),
          );
          activeName = res.name || oldName;
          if (activeName !== oldName) {
            forgetTokenSecret(oldName);
            setCreatedResult((prev) => (prev?.name === oldName ? null : prev));
            setModalResult((prev) => (prev?.name === oldName ? null : prev));
            setAppliedResult((prev) =>
              prev?.connection.name === oldName
                ? { ...prev, connection: { ...prev.connection, name: activeName } }
                : prev,
            );
            if (editingToken.via === "local") setFirstCallName(activeName);
          }
          setGrantsDirty(false);
          // 版本化接口不返回完整提示词，立即按需重读一次 detail 和 grants
          const [refreshedDetail, refreshedGrants] = await Promise.all([
            apiGet<ConnectionDetailResponse>(
              `/api/admin/connections/detail?${new URLSearchParams({ name: activeName })}`,
            ).catch(() => null),
            apiGet<{ items: AgentGrantItem[] }>("/api/admin/connections/grants").catch(() => null),
          ]);
          if (refreshedDetail) {
            setEditingDetail(refreshedDetail);
            setEditingGeneratedPrompt(
              refreshedDetail.generated_prompt ?? refreshedDetail.prompt ?? { zh: "", en: "" },
            );
          }
          if (refreshedGrants) {
            const nextMap: Record<string, AgentGrantItem> = {};
            for (const item of refreshedGrants.items ?? []) nextMap[item.name] = item;
            setGrantsMap(nextMap);
            setEditingGrant(nextMap[activeName] ?? null);
          }
        } catch (err) {
          if (useGrantVersion && (isVersionConflict(err) || isPermissionDenied(err))) {
            const latestGrants = await apiGet<{ items: AgentGrantItem[] }>(
              "/api/admin/connections/grants",
            ).catch(() => null);
            if (latestGrants) {
              const nextMap: Record<string, AgentGrantItem> = {};
              for (const item of latestGrants.items ?? []) nextMap[item.name] = item;
              setGrantsMap(nextMap);
              setEditingGrant(nextMap[oldName] ?? null);
            }
          }
          showError(err);
          return;
        }
      }

      // 第二步：项目范围、暂停与到期时间（/agents/access 带 revision）
      if (accessDirty && isOwner && editAccess) {
        try {
          await apiPost("/api/admin/agents/access", {
            name: activeName,
            token_id: editAccess.id,
            revision: editAccess.revision,
            ...(editPause ? { pause: editPause } : {}),
            ...(editExpiry
              ? {
                  expires_at:
                    editExpiry === "never"
                      ? null
                      : new Date(Date.now() + Number(editExpiry) * 86400000).toISOString(),
                }
              : {}),
            projects: editAccess.projects,
          });
          setAccessDirty(false);
          setEditStep1Notice("");
        } catch (err) {
          setEditStep1Notice(
            t("分类权限与同步策略已保存并生效，但项目范围或暂停状态保存失败；下方草稿已保留，可修正后重试。"),
          );
          const refreshedAccess = await apiGet<{ items: EditAccessDraft[]; projects: Array<{ id: number; name: string }> }>(
            `/api/admin/agents/access?${new URLSearchParams({ name: activeName })}`,
          ).catch(() => null);
          if (refreshedAccess) {
            const latest = refreshedAccess.items.find((a) => a.name === activeName);
            if (latest) {
              setEditAccess((prev) => (prev ? { ...prev, revision: latest.revision } : latest));
            }
          }
          showError(err);
          await loadTokensAndLog();
          return;
        }
      }

      toast(t("接入已更新，立即生效"));
      setEditingToken(null);
      await loadTokensAndLog();
    } finally {
      setSavingEdit(false);
    }
  };

  const handleVerifyConnection = async (targetToken?: string) => {
    setVerifying(true);
    setVerifyError("");
    try {
      const res = targetToken?.trim()
        ? await apiPost<Record<string, unknown>>("/api/admin/connections/verify", {
            token: targetToken.trim(),
          })
        : await apiGet<Record<string, unknown>>("/api/admin/connections/verify");
      setVerifyResult(res);
    } catch (err) {
      setVerifyResult(null);
      setVerifyError(err instanceof Error ? err.message : t("验证失败"));
    } finally {
      setVerifying(false);
    }
  };

  const handleRotate = async (tok: TokenInfo) => {
    const ok = await confirm({
      title: t("重新获取"),
      message: t(
        "重新获取 {0} 的接入信息?会生成新令牌,旧令牌立即失效,要在客户端里换成新的。",
        tok.name,
      ),
      confirmLabel: t("重新获取"),
      danger: true,
    });
    if (!ok) return;
    // 确认后立刻作废缓存：旧令牌从这一刻起就不可用。
    forgetTokenSecret(tok.name);
    const res = await act(() =>
      apiPost<ConnectionResult>(
        "/api/admin/connections/rotate",
        { name: tok.name },
        undefined,
        AbortSignal.timeout(30000),
      ),
    );
    if (res) {
      forgetTokenSecret(tok.name);
      setCreatedResult(res);
      await loadTokensAndLog();
      window.setTimeout(() => {
        resultRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 50);
    }
  };

  const handleRevoke = async (tok: TokenInfo) => {
    const ok = await confirm({
      title: t("删除接入"),
      message: t(
        "删除 {0}？删除后该设备无法再连接，已上报的记录会保留；如需恢复使用，请重新生成令牌。",
        tok.name,
      ),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    const res = await act(
      () =>
        apiPost(
          "/api/admin/connections/revoke",
          { name: tok.name },
          undefined,
          AbortSignal.timeout(15000),
        ),
      t("已删除"),
    );
    if (res) {
      forgetTokenSecret(tok.name);
      setCreatedResult((prev) => prev?.name === tok.name ? null : prev);
      setModalResult((prev) => prev?.name === tok.name ? null : prev);
      setAppliedResult((prev) => prev?.connection.name === tok.name ? null : prev);
      await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
    }
  };

  // WP6：小眼睛显示/隐藏令牌(仅本机 owner)；旧版无 secret 时提示重新生成。
  const toggleTokenVisibility = async (name: string) => {
    if (visibleTokens[name]) {
      setVisibleTokens((prev) => ({ ...prev, [name]: false }));
      return;
    }
    if (!tokenSecrets[name]) {
      const epoch = tokenEpochRef.current[name] ?? 0;
      setLoadingTokenName(name);
      try {
        const res = await apiGetAdmin<{ token: string }>(
          `/api/admin/connections/${encodeURIComponent(name)}/token`,
          AbortSignal.timeout(15000),
        );
        // 请求期间令牌被轮换/删除：这份密钥已经作废，直接丢弃。
        if ((tokenEpochRef.current[name] ?? 0) !== epoch) return;
        setTokenSecrets((prev) => ({ ...prev, [name]: res.token }));
      } catch (err) {
        const code = err && typeof err === "object" && "code" in err ? (err as { code?: string }).code : "";
        if (code === "local_only" || code === "session_required" || code === "csrf_header_missing") {
          showError(err);
        } else {
          toast(t("该令牌是旧版仅保存哈希，无法查看，请重新生成后再试。"), true);
        }
        return;
      } finally {
        setLoadingTokenName(null);
      }
    }
    setVisibleTokens((prev) => ({ ...prev, [name]: true }));
  };

  const handleCopyToken = async (name: string) => {
    let secret = tokenSecrets[name];
    if (!secret) {
      const epoch = tokenEpochRef.current[name] ?? 0;
      setLoadingTokenName(name);
      try {
        const res = await apiGetAdmin<{ token: string }>(
          `/api/admin/connections/${encodeURIComponent(name)}/token`,
          AbortSignal.timeout(15000),
        );
        // 请求期间令牌被轮换/删除：这份密钥已经作废，不缓存也不复制。
        if ((tokenEpochRef.current[name] ?? 0) !== epoch) return;
        secret = res.token;
        setTokenSecrets((prev) => ({ ...prev, [name]: res.token }));
      } catch (err) {
        const code = err && typeof err === "object" && "code" in err ? (err as { code?: string }).code : "";
        if (code === "local_only" || code === "session_required" || code === "csrf_header_missing") {
          showError(err);
        } else {
          toast(t("该令牌是旧版仅保存哈希，无法查看，请重新生成后再试。"), true);
        }
        return;
      } finally {
        setLoadingTokenName(null);
      }
    }
    try {
      await copyText(secret);
      toast(t("已复制令牌"));
    } catch {
      toast(t("复制失败,请手动选中复制"), true);
    }
  };

  // WP6：清理重复的本机接入令牌(孤儿)。
  const handleCleanupOrphans = async () => {
    if (cleaningOrphans) return;
    const ok = await confirm({
      title: t("清理孤儿令牌"),
      message: t(
        "将删除同一本机客户端上重复或残留的接入令牌，只保留最新一份。删除后旧配置里的令牌会失效，确认继续？",
      ),
      confirmLabel: t("清理"),
      danger: true,
    });
    if (!ok) return;
    setCleaningOrphans(true);
    try {
      const res = await act(() =>
        apiPost<{ ok: boolean; revoked: string[] }>(
          "/api/admin/connections/cleanup_orphans",
          {},
          undefined,
          AbortSignal.timeout(20000),
        ),
      );
      if (res) {
        for (const name of res.revoked ?? []) forgetTokenSecret(name);
        const n = res.revoked?.length ?? 0;
        toast(
          n > 0
            ? t("已清理 {0} 个孤儿令牌", n)
            : t("没有发现需要清理的孤儿令牌"),
        );
        await loadTokensAndLog();
      }
    } finally {
      setCleaningOrphans(false);
    }
  };

  const handleCopyEditPrompt = async () => {
    const text = editingCustomPrompt[editPromptLang] ?? editingGeneratedPrompt[editPromptLang] ?? "";
    try {
      await copyText(text);
      setCopiedEditPrompt(true);
      toast(t("已复制"));
      window.setTimeout(() => setCopiedEditPrompt(false), 1800);
    } catch {
      toast(t("复制失败,请手动选中复制"), true);
    }
  };

  const handleSaveGlobalInstructions = async () => {
    setSavingGlobal(true);
    try {
      const res = await act(
        () =>
          apiPost<{ zh: string; en: string; updated_at?: string | null }>(
            "/api/admin/agents/global_instructions",
            { zh: globalInst.zh, en: globalInst.en },
          ),
        t("已保存全局指令，接入的 Agent 将在下次交互时自动感知并同步"),
      );
      if (res) {
        setGlobalInst({
          zh: res.zh ?? "",
          en: res.en ?? "",
          updated_at: res.updated_at ?? null,
        });
      }
    } finally {
      setSavingGlobal(false);
    }
  };

  const agentTokens = tokens.filter((tok) => !tok.device && !isPhoneToken(tok) && !isDesktopToken(tok));
  const liveTokens = agentTokens.filter((tok) => !tok.revoked);

  const activeEditPromptText =
    editingCustomPrompt[editPromptLang] ?? editingGeneratedPrompt[editPromptLang] ?? "";
  const isCustomEditPrompt = editingCustomPrompt[editPromptLang] !== null;

  const resultPromptMap = useMemo(() => {
    if (!createdResult) return { zh: "", en: "" };
    return createdResult.prompt;
  }, [createdResult]);

  if (loadFailed) return <ConsoleLoadError retry={loadTokensAndLog} loading={loading} />;

  return (
    <div className="space-y-4">
      {/* Card 1: Active Connections */}
      <Card
        title={t("已有接入")}
        actions={
          <Button size="sm" variant="ghost" disabled={cleaningOrphans} onClick={() => void handleCleanupOrphans()}>
            {cleaningOrphans ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{t("清理孤儿令牌")}</span>
          </Button>
        }
      >
        {loading ? (
          <SkeletonRows rows={3} cols={8} />
        ) : liveTokens.length > 0 ? (
          <div className="space-y-3">
            <AgentAccess tokens={liveTokens} />
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("标志")}</th>
                    <th>{t("客户端")}</th>
                    <th>{t("接入方式")}</th>
                    <th>{t("权限")}</th>
                    <th className="w-28">{t("同步状态")}</th>
                    <th>{t("创建")}</th>
                    <th>{t("令牌")}</th>
                    <th className="w-44 min-w-40 text-right">{t("操作")}</th>
                  </tr>
                </thead>
                <tbody>
                  {liveTokens.map((tok) => {
                    const isOwnerTok = tok.scopes.includes("owner");
                    const grant = grantsMap[tok.name];
                    const canManage = isOwner || Boolean(grant);
                    return (
                      <tr key={tok.name}>
                        <td className="font-mono text-sm font-medium">
                          <div>{tok.name}</div>
                          {grant && (
                            <div className="mt-0.5 flex flex-wrap gap-1">
                              <Badge tone="neutral">v{grant.version}</Badge>
                              {grant.created_by_me && <Badge tone="accent">{t("由我创建")}</Badge>}
                            </div>
                          )}
                        </td>
                        <td className="text-sm">{clientLabel(tok.client, t)}</td>
                        <td className="text-sm">{viaLabel(tok.via, t)}</td>
                        <td className="text-xs text-[var(--text-muted)]">
                          <CompactScopeBadges scopes={tok.scopes} t={t} />
                        </td>
                        <td>
                          <SyncStatusCell syncConfig={tok.sync_config} lang={lang} t={t} />
                        </td>
                        <td className="text-xs tabular-nums text-[var(--text-muted)]">
                          <div>{fmtTime(tok.created_at, lang)}</div>
                          {tok.created_by && tok.created_by !== "owner" && (
                            <div className="mt-0.5">{t("由 {0} 创建", tok.created_by)}</div>
                          )}
                        </td>
                        <td>
                          {isOwnerTok ? (
                            <span className="text-xs text-[var(--text-muted)]">—</span>
                          ) : (
                            <div className="flex min-w-24 max-w-48 items-center gap-1">
                              <span className="min-w-0 break-all font-mono text-xs text-[var(--text-muted)]">
                                {visibleTokens[tok.name]
                                  ? tokenSecrets[tok.name] || ""
                                  : "••••••••"}
                              </span>
                              <button
                                type="button"
                                className="lk-btn lk-btn-ghost rounded p-1"
                                disabled={loadingTokenName === tok.name}
                                aria-label={
                                  visibleTokens[tok.name]
                                    ? t("隐藏令牌")
                                    : t("显示令牌")
                                }
                                onClick={() => void toggleTokenVisibility(tok.name)}
                              >
                                {loadingTokenName === tok.name ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                                ) : (
                                  <Eye className="h-3.5 w-3.5" aria-hidden="true" />
                                )}
                              </button>
                              <button
                                type="button"
                                className="lk-btn lk-btn-ghost rounded p-1"
                                aria-label={t("复制令牌")}
                                onClick={() => void handleCopyToken(tok.name)}
                              >
                                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                              </button>
                            </div>
                          )}
                        </td>
                        <td className="whitespace-nowrap text-right">
                          {isOwnerTok ? (
                            <span className="text-xs text-[var(--text-muted)]">
                              {t("本人令牌,用命令行管理")}
                            </span>
                          ) : (
                            <div className="flex flex-col items-end gap-1.5">
                              {canManage && (
                                <Button size="sm" onClick={() => openEditModal(tok)}>
                                  <Pencil className="h-3 w-3" aria-hidden="true" />
                                  <span>{t("修改")}</span>
                                </Button>
                              )}
                              <Button size="sm" onClick={() => handleRotate(tok)}>
                                <RefreshCw className="h-3 w-3" aria-hidden="true" />
                                <span>{t("重新获取")}</span>
                              </Button>
                              <Button
                                size="sm"
                                variant="danger"
                                onClick={() => handleRevoke(tok)}
                              >
                                <Trash2 className="h-3 w-3" aria-hidden="true" />
                                <span>{t("删除")}</span>
                              </Button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="flex justify-end pt-1">
              <Button variant="primary" onClick={() => { picker.current?.scrollIntoView({ block: "start" }); picker.current?.focus(); }}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>{t("添加接入")}</span>
              </Button>
            </div>
          </div>
        ) : (
          <EmptyState
            icon={<Plug className="h-5 w-5" aria-hidden="true" />}
            title={t("还没有接入。")}
            description={t("选择 Agent 所在位置，再按提示完成接入。")}
            action={
              <Button variant="primary" onClick={() => { picker.current?.scrollIntoView({ block: "start" }); picker.current?.focus(); }}>
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>{t("添加接入")}</span>
              </Button>
            }
          />
        )}
      </Card>

      <div ref={picker} tabIndex={-1} className="scroll-mt-32 space-y-3">
        <h2 className="font-semibold">{t("你的 Agent 在哪里运行？")}</h2>
        <div className="flex flex-wrap gap-2">
          {(["local", "remote", "online"] as const).map(key =>
            <Button key={key} aria-pressed={agentLocation === key} variant={agentLocation === key ? "primary" : "default"} onClick={() => setLocation(key)}>
              {key === "local" ? t("服务端电脑") : key === "remote" ? t("其他电脑或容器") : t("云端个人 Agent")}
            </Button>)}
        </div>
      </div>
      {agentLocation === "local" && (
      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <Laptop className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
            <span>{t("服务端 AI 平台接入")}</span>
          </span>
        }
        subtitle={t("选择客户端后将写入服务端电脑的配置。移除配置与撤销令牌分别操作。")}
        actions={
          <Button
            size="sm"
            variant="ghost"
            disabled={detectingLocal}
            onClick={() => void loadLocalDetect()}
          >
            <RefreshCw className={`h-3.5 w-3.5 ${detectingLocal ? "animate-spin" : ""}`} aria-hidden="true" />
            <span>{t("重新探测")}</span>
          </Button>
        }
      >
        <div className="space-y-3">
          {detectingLocal && !detectLocal ? (
            <p className="m-0 text-xs text-[var(--text-muted)]">{t("正在探测本机客户端…")}</p>
          ) : !detectLocal || !detectLocal.supported ? (
            <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
              {t("当前运行环境（如容器或远程服务）不支持自动修改本机配置文件，请使用下方「其他终端 AI 接入」生成配置。")}
            </p>
          ) : (() => {
            const allLocal = detectLocal.local_clients ?? [];
            const detected = allLocal.filter((c) => c.detected !== false);
            if (detected.length === 0) {
              return (
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {t("暂未检测到已安装的本机 AI 平台，可在下方选择平台手动生成配置。")}
                </p>
              );
            }
            return (
              <div className="space-y-2">
                {detected.map((item) => {
                  const isApplying = applyingClient === item.client;
                  const isRemoving = removingClient === item.client;
                  const busyAny = applyingClient !== null || removingClient !== null;
                  const canWrite = item.can_auto_write !== false;
                  return (
                    <div
                      key={item.client}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2.5"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="text-sm font-medium text-[var(--text-primary)]">
                            {clientLabel(item.client, t)}
                          </span>
                          {item.already_configured ? (
                            <Badge tone="ok">{t("已写入配置")}</Badge>
                          ) : (
                            <Badge tone="accent">{t("已检测到")}</Badge>
                          )}
                        </div>
                        {item.config_path && (
                          <div className="truncate font-mono text-xs text-[var(--text-muted)]">
                            {item.config_path}
                          </div>
                        )}
                        {item.reason && (
                          <div className="text-xs text-[var(--text-muted)]">
                            {tb(item.reason)}
                          </div>
                        )}
                      </div>
                      {canWrite ? (
                        item.already_configured ? (
                          <div className="flex flex-wrap gap-2">
                            <Button size="sm" disabled={busyAny} onClick={() => openReconfigureModal(item.client)}>
                              {t("重新配置")}
                            </Button>
                            <Button
                              size="sm"
                              disabled={busyAny}
                              onClick={() => void handleRemoveLocal(item, false)}
                            >
                              {isRemoving && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                              <span>{t("仅移除本机配置")}</span>
                            </Button>
                            <Button
                              size="sm"
                              variant="danger"
                              disabled={busyAny}
                              onClick={() => void handleRemoveLocal(item, true)}
                            >
                              {isRemoving ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                              ) : (
                                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                              )}
                              <span>{t("移除并撤销令牌")}</span>
                            </Button>
                          </div>
                        ) : (
                          <Button
                            size="sm"
                            variant="primary"
                            disabled={busyAny}
                            onClick={() => openCreateModal(item.client, "auto")}
                          >
                            {isApplying && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                            <span>{t("一键接入")}</span>
                          </Button>
                        )
                      ) : (
                        <Button
                          size="sm"
                          onClick={() => openCreateModal(item.client, "local")}
                        >
                          {t("接入指引")}
                        </Button>
                      )}
                    </div>
                  );
                })}
              </div>
            );
          })()}

          {appliedResult && (
            <div className="space-y-3 rounded-lg border border-[var(--ok-border,var(--border-hairline))] bg-[var(--bg-canvas)] p-3.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text-primary)]">
                  <Check className="h-4 w-4 text-[var(--ok-fg)]" aria-hidden="true" />
                  <span>
                    {t("{0} 一键接入结果", clientLabel(appliedResult.connection.client, t))}
                  </span>
                </div>
                <Button size="sm" variant="ghost" onClick={() => setAppliedResult(null)}>
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("收起")}</span>
                </Button>
              </div>

              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                {appliedResult.applied.config_path && (
                  <>
                    <dt className="text-[var(--text-muted)]">{t("已写入配置")}</dt>
                    <dd className="m-0 font-mono break-all">{appliedResult.applied.config_path}</dd>
                  </>
                )}
                {appliedResult.applied.backup_path && (
                  <>
                    <dt className="text-[var(--text-muted)]">{t("原配置备份")}</dt>
                    <dd className="m-0 font-mono break-all">{appliedResult.applied.backup_path}</dd>
                  </>
                )}
                <dt className="text-[var(--text-muted)]">{t("Skill 状态")}</dt>
                <dd className="m-0">
                  {appliedResult.applied.skill_installed ? (
                    <span className="inline-flex flex-wrap items-center gap-1.5">
                      <Badge tone="ok">{t("已安装 Skill")}</Badge>
                      {appliedResult.applied.skill_path && (
                        <span className="font-mono text-[var(--text-muted)]">
                          {appliedResult.applied.skill_path}
                        </span>
                      )}
                    </span>
                  ) : (
                    <Badge>{t("跳过或无需安装")}</Badge>
                  )}
                </dd>
              </dl>

              {appliedResult.applied.warning && (
                <Banner tone="warn">{tb(appliedResult.applied.warning)}</Banner>
              )}

              {appliedResult.applied.note && (
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {tb(appliedResult.applied.note)}
                </p>
              )}

              <div className="space-y-1.5 border-t border-[var(--border-hairline)] pt-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-medium text-[var(--text-muted)]">
                    {t("推荐提示词（可粘贴到客户端规则或系统指令）")}
                  </span>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={appliedPromptLang === "zh" ? "primary" : "default"}
                      onClick={() => setAppliedPromptLang("zh")}
                    >
                      ZH
                    </Button>
                    <Button
                      size="sm"
                      variant={appliedPromptLang === "en" ? "primary" : "default"}
                      onClick={() => setAppliedPromptLang("en")}
                    >
                      EN
                    </Button>
                  </div>
                </div>
                <CopyBox text={firstMcpCallPrompt(appliedResult.connection.name, appliedPromptLang)} />
              </div>
            </div>
          )}
        </div>
      </Card>

      )}
      {agentLocation !== "local" && (
      <Card
        title={t("其他接入方式")}
        subtitle={t("为其他设备上的终端 AI 或云端个人 Agent 生成配置文件、连接命令与自配引导提示词。")}
      >
        {agentLocation === "remote" ? (
          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
              <ExternalLink className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
              <span>{t("其他终端 AI 接入")}</span>
            </div>
            <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
              {t("在其他电脑或容器运行以下主流 AI 平台：点击生成配置文件、命令与可发给 Agent 自配的引导提示词。")}
            </p>
            <div className="grid grid-cols-2 gap-1.5">
              {REMOTE_QUICK_CLIENTS.map((cid) => (
                <Button
                  key={cid}
                  size="sm"
                  className="justify-start"
                  onClick={() => openCreateModal(cid, "remote")}
                >
                  <Plus className="h-3.5 w-3.5 shrink-0 text-[var(--accent-fg)]" aria-hidden="true" />
                  <span className="truncate">{clientLabel(cid, t)}</span>
                </Button>
              ))}
            </div>
          </div>
        ) : (
          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
              <Globe className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
              <span>{t("个人 Agent 接入")}</span>
            </div>
            <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
              {t("适用于云端或桌面网页版个人 Agent：弹窗提供 Streamable HTTP 参数、配置文件与引导提示词。")}
            </p>
            <div className="grid grid-cols-2 gap-1.5">
              {(detectLocal?.online_clients?.length
                ? detectLocal.online_clients.map((item) => item.client)
                : ONLINE_QUICK_CLIENTS
              ).map((cid) => (
                <Button
                  key={cid}
                  size="sm"
                  className="justify-start"
                  onClick={() => openCreateModal(cid, "online")}
                >
                  <Plus className="h-3.5 w-3.5 shrink-0 text-[var(--accent-fg)]" aria-hidden="true" />
                  <span className="truncate">{clientLabel(cid, t)}</span>
                </Button>
              ))}
            </div>
          </div>
        )}
      </Card>

      )}
      {/* Card 4: Connection Verification */}
      <Card
        title={t("验证接入与令牌")}
        subtitle={t("测试指定接入令牌或当前控制台会话的权限、有效状态与可调用工具列表。")}
      >
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="password"
              className="lk-input min-w-60 flex-1 font-mono text-xs"
              placeholder={t("粘贴接入令牌（留空则验证当前会话）")}
              value={verifyTokenInput}
              onChange={(e) => setVerifyTokenInput(e.target.value)}
            />
            <Button
              size="sm"
              variant="primary"
              disabled={verifying}
              onClick={() => void handleVerifyConnection(verifyTokenInput)}
            >
              {verifying && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
              <span>{verifyTokenInput.trim() ? t("验证令牌") : t("检查当前会话")}</span>
            </Button>
          </div>
          {verifyError && <Banner tone="bad">{verifyError}</Banner>}
          {verifyResult && (
            <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 text-xs space-y-1.5">
              <div className="flex flex-wrap items-center gap-2">
                <Badge tone={verifyResult.ok === false || verifyResult.active === false ? "bad" : "ok"}>
                  {verifyResult.ok === false || verifyResult.active === false ? t("未通过") : t("验证通过")}
                </Badge>
                {typeof verifyResult.name === "string" && (
                  <span className="font-mono font-medium">{verifyResult.name}</span>
                )}
                {typeof verifyResult.client === "string" && (
                  <span className="text-[var(--text-muted)]">{clientLabel(verifyResult.client, t)}</span>
                )}
              </div>
              {Array.isArray(verifyResult.scopes) && verifyResult.scopes.length > 0 && (
                <div className="text-[var(--text-muted)]">
                  {t("权限")}：{(verifyResult.scopes as string[]).map((sc) => scopeLabel(sc, t)).join(t("、"))}
                </div>
              )}
              {typeof verifyResult.error === "string" && verifyResult.error && (
                <div className="text-[var(--bad-fg)]">{tb(verifyResult.error)}</div>
              )}
            </div>
          )}
        </div>
      </Card>

      <Modal
        open={firstCallName !== null}
        onClose={() => setFirstCallName(null)}
        title={t("在 Agent 中开始同步")}
        footer={<Button onClick={() => setFirstCallName(null)}>{t("完成")}</Button>}
      >
        {firstCallName !== null && (
          <div className="space-y-3">
            <p className="m-0 text-sm text-[var(--text-muted)]">
              {t("客户端加载 MCP 配置后，复制并发送这条消息，让 Agent 执行当前权限和设置对应的同步任务。")}
            </p>
            <CopyBox text={firstMcpCallPrompt(firstCallName, lang)} />
          </div>
        )}
      </Modal>

      {/* Global Agent Instructions Card */}
      <Card
        title={t("全局 Agent 指令")}
        subtitle={t(
          "在这里填写对所有已接入 Agent 生效的统一规范。保存后各客户端会在新会话或下次调用 MCP 工具时自动发现并同步最新指令，无需逐个重新复制提示词（仅本人可修改）。",
        )}
      >
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="text-xs text-[var(--text-muted)]">
              {globalInst.updated_at
                ? t("最近更新：{0}", fmtTime(globalInst.updated_at, lang))
                : t("当前尚未设置全局指令")}
            </div>
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                variant={globalLang === "zh" ? "primary" : "default"}
                onClick={() => setGlobalLang("zh")}
              >
                ZH
              </Button>
              <Button
                size="sm"
                variant={globalLang === "en" ? "primary" : "default"}
                onClick={() => setGlobalLang("en")}
              >
                EN
              </Button>
            </div>
          </div>

          <textarea
            rows={4}
            className="lk-input w-full text-xs leading-relaxed"
            placeholder={t(
              "例如：所有涉及前端 UI 的修改必须同时核对中英双语词典；每日 18:00 前主动汇总工作进展。",
            )}
            value={globalInst[globalLang]}
            disabled={!isOwner || savingGlobal}
            onChange={(e) =>
              setGlobalInst((prev) => ({
                ...prev,
                [globalLang]: e.target.value,
              }))
            }
          />

          <div className="flex items-center justify-between gap-2">
            {!isOwner ? (
              <span className="text-xs text-[var(--text-muted)]">{t("仅本人可修改全局指令")}</span>
            ) : <span />}
            <Button variant="primary" disabled={!isOwner || savingGlobal} onClick={handleSaveGlobalInstructions}>
              {savingGlobal && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
              <span>{t("保存并下发")}</span>
            </Button>
          </div>
        </div>
      </Card>

      {/* Connection Setup Result */}
      {createdResult && (
        <div ref={resultRef}>
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <KeyRound className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                <span>{createdResult.name}</span>
              </span>
            }
            actions={
              <Button size="sm" onClick={() => setCreatedResult(null)}>
                {t("我已保存")}
              </Button>
            }
          >
            <div className="space-y-4">
              <Banner tone="info">
                {t(
                  "接入 {0} 已创建，令牌只显示这一次。保存后点右上角「我已保存」收起；不用时在上面的列表里删除。",
                  createdResult.name,
                )}
              </Banner>

              <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-1.5 text-sm">
                <dt className="text-[var(--text-muted)]">{t("客户端")}</dt>
                <dd className="m-0 font-medium">{clientLabel(createdResult.client, t)}</dd>
                <dt className="text-[var(--text-muted)]">{t("接入方式")}</dt>
                <dd className="m-0">{viaLabel(createdResult.via, t)}</dd>
                <dt className="text-[var(--text-muted)]">{t("地址")}</dt>
                <dd className="m-0 font-mono text-xs self-center break-all">
                  {createdResult.url}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("权限")}</dt>
                <dd className="m-0 text-xs self-center">
                  {createdResult.scopes.map((sc) => scopeLabel(sc, t)).join(t("、"))}
                </dd>
                {createdResult.sync_config && (
                  <>
                    <dt className="text-[var(--text-muted)]">{t("记忆同步")}</dt>
                    <dd className="m-0 text-xs self-center">
                      <SyncStatusCell syncConfig={createdResult.sync_config} lang={lang} t={t} />
                    </dd>
                  </>
                )}
              </dl>

              {createdResult.notes?.map((note, idx) => (
                <Banner key={idx} tone="warn">
                  {tb(note)}
                </Banner>
              ))}

              <SetupInstructions
                clientId={createdResult.client}
                setup={createdResult.setup}
                token={createdResult.token}
                url={createdResult.url}
              />

              <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="m-0 text-sm font-semibold">{t("推荐提示词")}</h3>
                    <p className="mt-0.5 mb-0 text-xs text-[var(--text-muted)]">
                      {t(
                        "粘贴到这个 Agent 的规则、指令或系统提示词里,它就知道什么时候读、写记忆。",
                      )}
                    </p>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={promptLang === "zh" ? "primary" : "default"}
                      onClick={() => setPromptLang("zh")}
                    >
                      ZH
                    </Button>
                    <Button
                      size="sm"
                      variant={promptLang === "en" ? "primary" : "default"}
                      onClick={() => setPromptLang("en")}
                    >
                      EN
                    </Button>
                  </div>
                </div>
                <CopyBox text={resultPromptMap[promptLang]} />
              </div>
            </div>
          </Card>
        </div>
      )}

      {/* Create Connection & Guided Setup Modal */}
      <Modal
        open={createOpen}
        onClose={() => {
          if (creating || applyingClient) return;
          setCreateOpen(false);
          setModalResult(null);
        }}
        title={
          modalResult
            ? t("{0} 接入指引与配置", clientLabel(modalResult.client, t))
            : preferredViaMode === "auto"
              ? t("{0} 接入权限", clientLabel(client, t))
              : t("新增接入")
        }
        maxWidthClass="max-w-3xl"
        footer={
          modalResult ? (
            <>
              <Button
                onClick={() => {
                  setCreateOpen(false);
                  setModalResult(null);
                  setCreatedResult(null);
                }}
              >
                {t("我已保存")}
              </Button>
              <Button
                variant="primary"
                onClick={() => {
                  setCreateOpen(false);
                  setModalResult(null);
                }}
              >
                <Check className="h-4 w-4" aria-hidden="true" />
                <span>{t("完成")}</span>
              </Button>
            </>
          ) : (
            <>
              <Button onClick={() => setCreateOpen(false)} disabled={creating || applyingClient !== null}>
                {t("取消")}
              </Button>
              <Button
                variant="primary"
                disabled={
                  creating ||
                  applyingClient !== null ||
                  scopes.length === 0 ||
                  (projectId === "new" && !newProject.trim()) ||
                  (!!projectId && scopes.includes("admin")) ||
                  (needsRiskConfirm && !riskConfirmed)
                }
                onClick={preferredViaMode === "auto" ? handleApplyLocal : handleCreate}
              >
                {creating || applyingClient ? (
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                ) : (
                  <Plus className="h-4 w-4" aria-hidden="true" />
                )}
                <span>{t(preferredViaMode === "auto" ? "确认权限并写入" : "创建并生成配置")}</span>
              </Button>
            </>
          )
        }
      >
        {modalResult ? (
          <div className="space-y-4">
            <Banner tone="info">
              {t(
                "接入 {0} 已创建。先在客户端完成 MCP 配置，再发送同步消息。令牌仅显示这一次。",
                modalResult.name,
              )}
            </Banner>

            <div className="space-y-2 rounded-lg border border-[var(--accent)]/40 bg-[var(--bg-secondary)]/35 p-3.5">
              <h3 className="m-0 text-sm font-semibold">{t("在 Agent 中开始同步")}</h3>
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("客户端加载 MCP 配置后，复制并发送这条消息，让 Agent 执行当前权限和设置对应的同步任务。")}
              </p>
              <CopyBox text={firstMcpCallPrompt(modalResult.name, lang)} />
            </div>

            <SetupInstructions
              clientId={modalResult.client}
              setup={modalResult.setup}
              token={modalResult.token}
              url={modalResult.url}
            />

            <details className="lk-details">
              <summary>{t("发给 Agent 自动配置（包含访问令牌）")}</summary>
              <div className="mt-2.5 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("仅在你信任且允许该 Agent 处理访问令牌时使用。")}
                  </p>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={promptLang === "zh" ? "primary" : "default"}
                      onClick={() => setPromptLang("zh")}
                    >
                      ZH
                    </Button>
                    <Button
                      size="sm"
                      variant={promptLang === "en" ? "primary" : "default"}
                      onClick={() => setPromptLang("en")}
                    >
                      EN
                    </Button>
                  </div>
                </div>
                <CopyBox text={buildAgentBootstrapPrompt(modalResult, promptLang, clientLabel(modalResult.client, t))} />
              </div>
            </details>

            <details className="lk-details">
              <summary>
                {t("单独复制系统规则提示词（ZH / EN）")}
              </summary>
              <div className="mt-2.5">
                <CopyBox text={modalResult.prompt?.[promptLang] || ""} />
              </div>
            </details>
          </div>
        ) : preferredViaMode === "auto" ? (
          <div className="space-y-4">
            <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
              {t("确认后会修改本机客户端 MCP 配置并生成新令牌。")}
            </p>
            {(() => {
              const matchedLocal = (detectLocal?.local_clients ?? []).find((c) => c.client === client);
              return matchedLocal?.config_path ? (
                <Banner tone="info" className="text-xs">
                  {t("将写入本机配置文件：{0}（写入前会自动备份原文件，仅添加 locket 条目）", matchedLocal.config_path)}
                </Banner>
              ) : null;
            })()}
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("标志")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                maxLength={40}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
            <CheckboxRow
              checked={installSkill}
              onChange={setInstallSkill}
              label={t("同时安装配套 Skill")}
              description={t("向本机客户端目录写入 Locket Skill 使用指引，可随时取消勾选跳过。")}
            />
            <PermissionPresetSelector
              scopes={scopes}
              managerScopes={effectiveManagerScopes}
              onSelectPreset={handleCreatePresetSelect}
            />
            {projectSelector}
            <PermissionGranularEditor
              scopes={scopes}
              managerScopes={effectiveManagerScopes}
              onChange={handleCreateScopesChange}
            />
            <SyncPolicyEditor
              scopes={scopes}
              policy={syncPolicy}
              isCloudLlm={isCloudLlm}
              onChange={(next) => setSyncPolicy(clampSyncPolicyWithScopes(next, scopes))}
            />
            {needsRiskConfirm && (
              <Banner tone="warn">
                <CheckboxRow
                  checked={riskConfirmed}
                  onChange={setRiskConfirmed}
                  label={t("我已知晓以上高风险权限影响，并确认由该客户端持有访问令牌。")}
                />
              </Banner>
            )}
          </div>
        ) : (
        <div className="space-y-4">
          <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
            {t(
              "选客户端、权限和接入方式,创建后点一下或复制一条命令就能接入,并附推荐提示词。每个 Agent 用一份接入,可以建多份。填写密钥始终只能在这里由你完成。",
            )}
          </p>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("客户端")}</span>
              <select
                className="lk-input w-full text-sm"
                value={client}
                onChange={(e) => handleClientChange(e.target.value)}
              >
                {CLIENT_IDS.map((id) => (
                  <option key={id} value={id}>
                    {clientLabel(id, t)}
                  </option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("标志")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                placeholder={t("标志,如 antigravity、claude-code、muse")}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
          </div>

          <PermissionPresetSelector
            scopes={scopes}
            managerScopes={effectiveManagerScopes}
            onSelectPreset={handleCreatePresetSelect}
          />
          {projectSelector}

          <details className="lk-details">
            <summary>
              <span>{t("自定义细粒度权限与同步策略（高级）")}</span>
            </summary>
            <div className="mt-3 space-y-4 border-t border-[var(--border-hairline)] pt-3">
              <PermissionGranularEditor
                scopes={scopes}
                managerScopes={effectiveManagerScopes}
                onChange={handleCreateScopesChange}
              />

              <SyncPolicyEditor
                scopes={scopes}
                policy={syncPolicy}
                isCloudLlm={isCloudLlm}
                onChange={(next) => setSyncPolicy(clampSyncPolicyWithScopes(next, scopes))}
              />
            </div>
          </details>

          <div className="space-y-1.5">
            <div className="text-xs font-medium text-[var(--text-muted)]">{t("接入方式")}</div>
            <div className="space-y-2">
              {viaOptions.map((opt) => {
                const targetHash = opt.page
                  ? resolveLegacyHash(`#/${opt.page}`) ?? `#/${opt.page}`
                  : "#/console/devices?tab=network";
                return (
                  <label
                    key={opt.via}
                    className={`flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm ${
                      opt.available ? "cursor-pointer" : "opacity-65"
                    }`}
                  >
                    <input
                      type="radio"
                      name="agent-via"
                      value={opt.via}
                      checked={via === opt.via}
                      disabled={!opt.available}
                      onChange={() => setVia(opt.via)}
                    />
                    <span className="font-medium">{viaLabel(opt.via, t)}</span>
                    {opt.available ? (
                      opt.url && (
                        <span className="font-mono text-xs text-[var(--text-muted)]">
                          {opt.url}
                        </span>
                      )
                    ) : (
                      <span className="text-xs text-[var(--text-muted)]">
                        {opt.reason ? tb(opt.reason) : ""}{" "}
                        {opt.page && (
                          <button
                            type="button"
                            className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent-fg)] hover:underline"
                            onClick={() => {
                              setCreateOpen(false);
                              navigateTo(targetHash);
                            }}
                          >
                            {t("去设置")}
                          </button>
                        )}
                      </span>
                    )}
                  </label>
                );
              })}
            </div>
          </div>

          {selectedViaWarning && (
            <Banner tone="warn">{tb(selectedViaWarning)}</Banner>
          )}

          {needsRiskConfirm && (
            <Banner tone="warn">
              <CheckboxRow
                checked={riskConfirmed}
                onChange={setRiskConfirmed}
                label={t("我已知晓以上高风险权限或公网/自定义地址接入风险，确认继续创建。")}
              />
            </Banner>
          )}

          <div className="space-y-2">
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setShowCreatePreview((prev) => !prev)}
            >
              <Eye className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{showCreatePreview ? t("收起提示词预览") : t("实时预览提示词")}</span>
            </Button>

            {showCreatePreview && (
              <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/30 p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 text-xs font-medium text-[var(--text-muted)]">
                    <Sparkles className="h-3.5 w-3.5 text-[var(--accent-fg)]" aria-hidden="true" />
                    <span>{t("根据当前权限与同步规则实时生成")}</span>
                    {loadingCreatePreview && (
                      <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                    )}
                  </span>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={promptLang === "zh" ? "primary" : "default"}
                      onClick={() => setPromptLang("zh")}
                    >
                      ZH
                    </Button>
                    <Button
                      size="sm"
                      variant={promptLang === "en" ? "primary" : "default"}
                      onClick={() => setPromptLang("en")}
                    >
                      EN
                    </Button>
                  </div>
                </div>
                {createPreviewPrompt && <CopyBox text={createPreviewPrompt[promptLang] || ""} />}
              </div>
            )}
          </div>
        </div>
        )}
      </Modal>

      {/* Collapsible Admin Audit Log */}
      <details className="lk-details">
        <summary>
          <span>{t("最近的管理操作")}</span>
        </summary>
        <div className="border-t border-[var(--border-hairline)]">
          {logItems.length > 0 ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("时间")}</th>
                    <th>{t("操作者")}</th>
                    <th>{t("操作")}</th>
                    <th>{t("内容")}</th>
                  </tr>
                </thead>
                <tbody>
                  {logItems.map((entry, idx) => (
                    <tr key={`${entry.at}-${idx}`}>
                      <td className="text-xs tabular-nums whitespace-nowrap text-[var(--text-muted)]">
                        {fmtTime(entry.at, lang)}
                      </td>
                      <td className="font-mono text-xs">{entry.actor}</td>
                      <td className="font-mono text-xs">{entry.action}</td>
                      <td className="max-w-md truncate text-xs text-[var(--text-muted)]" title={entry.detail}>
                        {entry.detail}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title={t("还没有记录。")} className="py-6" />
          )}
        </div>
      </details>

      {/* Edit Permissions, Sync Policy & Prompt Modal */}
      <Modal
        open={editingToken !== null}
        onClose={closeEdit}
        title={
          editingToken ? `${t("修改接入")} · ${editingToken.name}` : t("修改接入")
        }
        maxWidthClass="max-w-3xl"
        footer={
          <>
            <Button onClick={closeEdit}>{t("取消")}</Button>
            <Button
              variant="primary"
              disabled={
                savingEdit ||
                loadingDetail ||
                !editingName.trim() ||
                (addedHighRiskScopes.length > 0 && !editRiskConfirmed)
              }
              onClick={handleSaveEdit}
            >
              {savingEdit && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
              <span>{t("保存")}</span>
            </Button>
          </>
        }
      >
        {loadingDetail ? (
          <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            <span>{t("加载中…")}</span>
          </div>
        ) : (
          <div className="space-y-4">
            {editStep1Notice && (
              <Banner tone="warn">{editStep1Notice}</Banner>
            )}
            <Banner tone="info" className="text-xs">
              {t("保存后客户端可以继续使用现有令牌。")}
              {editingDetail?.verification && (() => {
                const v = editingDetail.verification;
                return <div className="mt-2 space-y-1">
                  <p>{v.local_config_written ? label("已写入本机配置", "Local config written") : label("未记录本机配置", "No recorded local config")}</p>
                  <p>{!v.active ? label("请检查授权", "Check access") : v.first_success
                    ? label("本次授权首次成功调用 ", "First successful call for current access ") + new Date(v.first_success).toLocaleString()
                    : label("待首次调用，请重连并调用 get_my_permissions", "Reconnect and call get_my_permissions")}</p>
                  <p>{label("已调用成功的工具", "Successful tool calls")} · {v.capabilities.join(", ") || "—"}</p>
                </div>;
              })()}
            </Banner>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("标志")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                maxLength={40}
                disabled={Boolean(editingGrant) || !isOwner}
                value={editingName}
                onChange={(e) => {
                  setEditingName(e.target.value);
                  setGrantsDirty(true);
                }}
              />
              {(Boolean(editingGrant) || !isOwner) && (
                <span className="text-xs text-[var(--text-muted)]">
                  {t("版本化委派授权不允许重命名")}
                </span>
              )}
            </label>

            <PermissionPresetSelector
              scopes={editingScopes}
              managerScopes={effectiveManagerScopes}
              onSelectPreset={handleEditPresetSelect}
            />
            <PermissionGranularEditor
              scopes={editingScopes}
              managerScopes={effectiveManagerScopes}
              onChange={handleEditScopesChange}
            />

            <SyncPolicyEditor
              scopes={editingScopes}
              policy={editingSyncPolicy}
              isCloudLlm={Boolean(editingDetail?.llm_is_cloud ?? isCloudLlm)}
              onChange={(next) => {
                setGrantsDirty(true);
                setEditingSyncPolicy(clampSyncPolicyWithScopes(next, editingScopes));
              }}
            />

            {isOwner && editAccess && (
              <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3.5">
                <div className="text-xs font-semibold text-[var(--text-primary)]">
                  {t("项目范围、暂停与到期时间")}
                </div>
                {editingScopes.includes("admin") && (
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("包含 admin 管理权限时不可限制特定项目范围")}
                  </p>
                )}
                {editProjectsCatalog.length > 0 && (
                  <div className="space-y-1.5">
                    <div className="text-xs text-[var(--text-muted)]">{t("项目权限覆盖")}</div>
                    <div className="space-y-1.5">
                      {editProjectsCatalog.map((proj) => {
                        const mode = editAccess.projects?.[String(proj.id)] ?? "";
                        return (
                          <div key={proj.id} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                            <span>{proj.name} (#{proj.id})</span>
                            <select
                              className="lk-select text-xs"
                              disabled={!isOwner || editingScopes.includes("admin")}
                              value={mode}
                              onChange={(e) => {
                                const val = e.target.value;
                                setAccessDirty(true);
                                setEditAccess((prev) => {
                                  if (!prev) return prev;
                                  const nextProjects = { ...(prev.projects ?? {}) };
                                  if (val === "read" || val === "write") {
                                    nextProjects[String(proj.id)] = val;
                                  } else {
                                    delete nextProjects[String(proj.id)];
                                  }
                                  return {
                                    ...prev,
                                    projects: Object.keys(nextProjects).length > 0 ? nextProjects : null,
                                  };
                                });
                              }}
                            >
                              <option value="">{t("继承默认")}</option>
                              <option value="read">{t("只读")}</option>
                              <option value="write">{t("读写")}</option>
                            </select>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block space-y-1 text-xs">
                    <span className="text-[var(--text-muted)]">{t("暂停状态")}</span>
                    <select
                      className="lk-select w-full text-xs"
                      value={editPause}
                      onChange={(e) => {
                        setAccessDirty(true);
                        setEditPause(e.target.value);
                      }}
                    >
                      <option value="">
                        {editAccess.paused ? t("保持当前（已暂停）") : t("保持当前（正常）")}
                      </option>
                      <option value="1h">{t("暂停 1 小时")}</option>
                      <option value="24h">{t("暂停 24 小时")}</option>
                      <option value="indefinite">{t("无限期暂停")}</option>
                      <option value="resume">{t("立即恢复")}</option>
                    </select>
                  </label>
                  <label className="block space-y-1 text-xs">
                    <span className="text-[var(--text-muted)]">{t("令牌有效期")}</span>
                    <select
                      className="lk-select w-full text-xs"
                      value={editExpiry}
                      onChange={(e) => {
                        setAccessDirty(true);
                        setEditExpiry(e.target.value);
                      }}
                    >
                      <option value="">
                        {editAccess.expires_at ? t("保持当前（{0}）", fmtTime(editAccess.expires_at, lang)) : t("保持当前（永不过期）")}
                      </option>
                      <option value="7">{t("设为 7 天后过期")}</option>
                      <option value="30">{t("设为 30 天后过期")}</option>
                      <option value="never">{t("设为永不过期")}</option>
                    </select>
                  </label>
                </div>
              </div>
            )}

            {addedHighRiskScopes.length > 0 && (
              <Banner tone="warn">
                <CheckboxRow
                  checked={editRiskConfirmed}
                  onChange={setEditRiskConfirmed}
                  label={t(
                    "已新增高风险权限（{0}），我确认信任该接入并保存生效。",
                    addedHighRiskScopes.map((sc) => scopeLabel(sc, t)).join(t("、")),
                  )}
                />
              </Banner>
            )}

            <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="m-0 text-sm font-semibold">{t("Agent 提示词")}</h3>
                  <Badge tone={isCustomEditPrompt ? "accent" : "neutral"}>
                    {isCustomEditPrompt ? t("已自定义") : t("默认模板")}
                  </Badge>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <Button
                    size="sm"
                    variant={editPromptLang === "zh" ? "primary" : "default"}
                    onClick={() => setEditPromptLang("zh")}
                  >
                    ZH
                  </Button>
                  <Button
                    size="sm"
                    variant={editPromptLang === "en" ? "primary" : "default"}
                    onClick={() => setEditPromptLang("en")}
                  >
                    EN
                  </Button>
                  <Button
                    size="sm"
                    disabled={!isCustomEditPrompt || (!isOwner && !editingGrant?.created_by_me)}
                    onClick={() => {
                      setGrantsDirty(true);
                      setEditingCustomPrompt((prev) => ({ ...prev, [editPromptLang]: null }));
                    }}
                  >
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("恢复默认模板")}</span>
                  </Button>
                  <Button size="sm" onClick={handleCopyEditPrompt}>
                    {copiedEditPrompt ? (
                      <Check className="h-3.5 w-3.5 text-[var(--ok-fg)]" aria-hidden="true" />
                    ) : (
                      <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                    )}
                    <span>{copiedEditPrompt ? t("已复制") : t("复制")}</span>
                  </Button>
                </div>
              </div>

              <textarea
                rows={10}
                className="lk-input w-full font-mono text-xs leading-relaxed"
                disabled={!isOwner && !editingGrant?.created_by_me}
                value={activeEditPromptText}
                onChange={(e) => {
                  setGrantsDirty(true);
                  setEditingCustomPrompt((prev) => ({
                    ...prev,
                    [editPromptLang]: e.target.value,
                  }));
                }}
              />
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("可直接编辑当前语言提示词；点击「恢复默认模板」将随上方权限与同步设置自动生成。")}
              </p>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
