import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Check,
  ChevronDown,
  Copy,
  Eye,
  ExternalLink,
  Globe,
  KeyRound,
  Laptop,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Shield,
  Sparkles,
  Trash2,
  Wand2,
  X,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime, type TranslateFn } from "../lib/format";
import type {
  AdminLogEntry,
  AgentSyncConfig,
  ApplyLocalResponse,
  ConnectionDetailResponse,
  ConnectionOption,
  ConnectionOptionsResponse,
  ConnectionResult,
  ConnectionSetupBlock,
  DetectedLocalClient,
  DetectLocalResponse,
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

const ONLINE_QUICK_CLIENTS: Array<{ client: string; labelKey: string }> = [
  { client: "muse", labelKey: "Muse" },
  { client: "xiaodou", labelKey: "小豆（Xiaodou）" },
  { client: "doubao-work", labelKey: "豆包工作台" },
  { client: "other", labelKey: "通用 HTTP/stdio" },
];

const DEFAULT_SYNC_POLICY: SyncPolicy = {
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

function normalizeScopesAfterToggle(prev: string[], scope: string): string[] {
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
    next.add(scope);
  }
  return Array.from(next);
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
  onSelectPreset,
}: {
  scopes: string[];
  onSelectPreset: (presetId: string, nextScopes: string[]) => void;
}) {
  const { t } = useI18n();
  return (
    <div className="space-y-1.5">
      <div className="text-xs font-medium text-[var(--text-muted)]">{t("快捷权限模板")}</div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        {PERMISSION_PRESETS.map((preset) => {
          const active = sameScopeSet(scopes, preset.scopes);
          return (
            <button
              key={preset.id}
              type="button"
              onClick={() => onSelectPreset(preset.id, [...preset.scopes])}
              className={`rounded-lg border px-3 py-2 text-left transition-colors cursor-pointer ${
                active
                  ? "border-[var(--accent)] bg-[var(--accent-soft)]"
                  : "border-[var(--border-hairline)] bg-[var(--bg-canvas)] hover:bg-[var(--bg-secondary)]"
              }`}
            >
              <div className="text-xs font-semibold text-[var(--text-primary)]">{t(preset.label)}</div>
              <div className="mt-0.5 text-[11px] leading-snug text-[var(--text-muted)]">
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
  onChange,
}: {
  scopes: string[];
  onChange: (nextScopes: string[]) => void;
}) {
  const { t } = useI18n();
  const hasAdmin = scopes.includes("admin");

  return (
    <div className="space-y-3">
      <div className="space-y-1.5">
        <div className="text-xs font-medium text-[var(--text-muted)]">{t("分信息类读写矩阵")}</div>
        <div className="overflow-hidden rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)]">
          <table className="w-full border-collapse text-sm">
            <thead>
              <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 text-xs text-[var(--text-muted)]">
                <th className="px-3 py-2 text-left font-medium">{t("信息类别")}</th>
                <th className="w-20 px-3 py-2 text-center font-medium">{t("读取")}</th>
                <th className="w-20 px-3 py-2 text-center font-medium">{t("写入")}</th>
              </tr>
            </thead>
            <tbody>
              {INFO_CATEGORIES.map((cat) => {
                const { title, hint } = categoryLabel(cat, t);
                const readKey = `${cat}:read`;
                const writeKey = `${cat}:write`;
                return (
                  <tr
                    key={cat}
                    className="border-b border-[var(--border-hairline)]/70 last:border-b-0"
                  >
                    <td className="px-3 py-2">
                      <div className="text-xs font-medium text-[var(--text-primary)]">{title}</div>
                      <div className="text-[11px] text-[var(--text-muted)]">{hint}</div>
                    </td>
                    <td className="px-3 py-2 text-center">
                      <input
                        type="checkbox"
                        aria-label={`${title} ${t("读取")}`}
                        checked={scopes.includes(readKey)}
                        onChange={() => onChange(normalizeScopesAfterToggle(scopes, readKey))}
                      />
                    </td>
                    <td className="px-3 py-2 text-center">
                      <input
                        type="checkbox"
                        aria-label={`${title} ${t("写入")}`}
                        checked={scopes.includes(writeKey)}
                        onChange={() => onChange(normalizeScopesAfterToggle(scopes, writeKey))}
                      />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>

      <div className="space-y-1.5">
        <div className="text-xs font-medium text-[var(--text-muted)]">{t("删除与管理权限")}</div>
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
          <label className="flex items-start gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              checked={scopes.includes("delete:own")}
              onChange={() => onChange(normalizeScopesAfterToggle(scopes, "delete:own"))}
            />
            <div>
              <div className="font-medium text-[var(--text-primary)]">{t("仅删自己创建的记录")}</div>
              <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">delete:own</div>
            </div>
          </label>

          <label className="flex items-start gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              checked={hasAdmin}
              onChange={() => onChange(normalizeScopesAfterToggle(scopes, "admin"))}
            />
            <div>
              <div className="font-medium text-[var(--text-primary)]">{t("管理 Locket")}</div>
              <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                {t("允许修改设置与接入")}
              </div>
            </div>
          </label>

          <label
            className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
              hasAdmin
                ? "border-[var(--bad-border)] bg-[var(--bad-bg)]/35 cursor-pointer"
                : "border-[var(--border-hairline)] bg-[var(--bg-canvas)] opacity-60 cursor-not-allowed"
            }`}
          >
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              disabled={!hasAdmin}
              checked={hasAdmin && scopes.includes("delete:any")}
              onChange={() => onChange(normalizeScopesAfterToggle(scopes, "delete:any"))}
            />
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="font-medium text-[var(--text-primary)]">
                  {t("删任意来源记录")}
                </span>
                <Badge tone="bad">{t("高敏感")}</Badge>
              </div>
              <div className="mt-0.5 text-[11px] text-[var(--text-muted)]">
                {hasAdmin ? t("可删除其他 Agent 或录音记忆") : t("需先勾选「管理 Locket」")}
              </div>
            </div>
          </label>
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
        <span className="text-[11px] text-[var(--text-muted)]">
          {t("Agent 可调用 MCP get_my_permissions 实时读取规则，无需轮换令牌")}
        </span>
      </div>

      <div className="space-y-2">
        <label
          className={`flex items-start gap-2 text-xs ${
            hasWorkWrite ? "cursor-pointer" : "opacity-60 cursor-not-allowed"
          }`}
        >
          <input
            type="checkbox"
            className="mt-0.5 shrink-0"
            disabled={!hasWorkWrite}
            checked={hasWorkWrite && policy.sync_on_turn}
            onChange={(e) => onChange({ ...policy, sync_on_turn: e.target.checked })}
          />
          <span>{t("每次完成任务/每轮结束上报核心进展（≤100 字，需 work:write）")}</span>
        </label>

        <div className="space-y-1.5">
          <label
            className={`flex items-start gap-2 text-xs ${
              hasWorkWrite ? "cursor-pointer" : "opacity-60 cursor-not-allowed"
            }`}
          >
            <input
              type="checkbox"
              className="mt-0.5 shrink-0"
              disabled={!hasWorkWrite}
              checked={hasWorkWrite && policy.sync_scheduled}
              onChange={(e) => onChange({ ...policy, sync_scheduled: e.target.checked })}
            />
            <span>{t("定时汇总补漏（默认 12:00, 18:00，可编辑时间列表，需 work:write）")}</span>
          </label>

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

        <label
          className={`flex items-start gap-2 text-xs ${
            hasProfileWrite ? "cursor-pointer" : "opacity-60 cursor-not-allowed"
          }`}
        >
          <input
            type="checkbox"
            className="mt-0.5 shrink-0"
            disabled={!hasProfileWrite}
            checked={hasProfileWrite && policy.sync_profile_auto}
            onChange={(e) => onChange({ ...policy, sync_profile_auto: e.target.checked })}
          />
          <span>{t("自动上报观察到的用户偏好与画像（需 profile:write）")}</span>
        </label>
      </div>

      {anySyncEnabled && (
        <Banner tone="info" className="text-xs">
          {t("生成和上传记忆可能增加客户端 Token 消耗，首次同步通常消耗更高。")}
        </Banner>
      )}

      {isCloudLlm && (
        <Banner tone="warn" className="text-xs">
          {t(
            "当前使用云端整理模型，Agent 上报的项目进展摘要也会发送给该模型提供商用于整理与合并建议。",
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
  const pills: Array<{ key: string; label: string; tone?: "neutral" | "bad" | "accent" }> = [];
  const shortNames: Record<string, string> = {
    profile: t("画像"),
    work: t("项目"),
    commitments: t("待办"),
    memory: t("记忆"),
  };
  const hasLegacyRead = scopes.includes("read");
  const hasLegacyWrite = scopes.includes("write");

  for (const cat of INFO_CATEGORIES) {
    const r =
      hasLegacyRead ||
      scopes.includes(`${cat}:read`) ||
      (cat === "memory" && scopes.includes("transcript:read"));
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

  return (
    <div className="space-y-1 text-xs">
      <div className="flex flex-wrap items-center gap-1">
        {state === "error" ? (
          <Badge tone="bad">{t("异常")}</Badge>
        ) : state === "active" ? (
          <Badge tone="ok">
            {syncConfig.last_report_at
              ? t("已生效 · 最近上报 {0}", fmtTime(syncConfig.last_report_at, lang))
              : t("已生效")}
          </Badge>
        ) : anyEnabled || state === "awaiting_client" ? (
          <Badge tone="warn">{t("等待客户端应用")}</Badge>
        ) : (
          <Badge>{t("未配置")}</Badge>
        )}

        {syncConfig.sync_scheduled && syncConfig.schedule_confirmed_at && (
          <Badge tone="local">{t("定时已确认")}</Badge>
        )}

        {syncConfig.initial_sync_completed_at ? (
          <span title={t("首次全量同步完成于 {0}", fmtTime(syncConfig.initial_sync_completed_at, lang))}>
            <Badge tone="local">{t("增量同步中")}</Badge>
          </span>
        ) : (
          <Badge tone="warn">{t("待首次全量同步")}</Badge>
        )}
      </div>

      {syncConfig.last_sync_note && (
        <div className="max-w-xs truncate text-[11px] text-[var(--text-muted)]" title={syncConfig.last_sync_note}>
          {syncConfig.last_sync_note}
        </div>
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
        <details
          open={clientId === "other"}
          className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2"
        >
          <summary className="cursor-pointer text-xs font-medium text-[var(--text-primary)]">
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
        <p className="m-0 text-[11px] text-[var(--text-muted)]">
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
          <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2">
            <summary className="cursor-pointer text-xs font-medium text-[var(--text-muted)]">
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
          <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2">
            <summary className="cursor-pointer text-xs font-medium text-[var(--text-muted)]">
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

export function AgentsView({ live }: AgentsViewProps) {
  const { t, tb, lang } = useI18n();
  const { toast } = useToast();
  const confirm = useConfirm();
  const act = useConsoleAction(live);

  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [logItems, setLogItems] = useState<AdminLogEntry[]>([]);
  const [loading, setLoading] = useState(true);

  // Create modal & builder state
  const [createOpen, setCreateOpen] = useState(false);
  const [client, setClient] = useState<string>("kiro");
  const [name, setName] = useState<string>(DEFAULT_NAMES.kiro);
  const [scopes, setScopes] = useState<string[]>([...PERMISSION_PRESETS[1].scopes]);
  const [syncPolicy, setSyncPolicy] = useState<SyncPolicy>({ ...DEFAULT_SYNC_POLICY });
  const [viaOptions, setViaOptions] = useState<ConnectionOption[]>([]);
  const [via, setVia] = useState<string>("local");
  const [publicAdminConfirmed, setPublicAdminConfirmed] = useState(false);
  const [creating, setCreating] = useState(false);

  // Live preview in Create builder
  const [showCreatePreview, setShowCreatePreview] = useState(false);
  const [createPreviewPrompt, setCreatePreviewPrompt] = useState<{ zh: string; en: string } | null>(null);
  const [loadingCreatePreview, setLoadingCreatePreview] = useState(false);

  // Result card
  const [createdResult, setCreatedResult] = useState<ConnectionResult | null>(null);
  const [promptLang, setPromptLang] = useState<"zh" | "en">(lang);
  const resultRef = useRef<HTMLDivElement | null>(null);

  // Edit modal (permissions + sync + prompt without rotation)
  const [editingToken, setEditingToken] = useState<TokenInfo | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [editingDetail, setEditingDetail] = useState<ConnectionDetailResponse | null>(null);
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
  const [appliedResult, setAppliedResult] = useState<ApplyLocalResponse | null>(null);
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
    try {
      const [tokRes, logRes, globalRes] = await Promise.all([
        apiGet<{ items: TokenInfo[] }>("/api/admin/tokens"),
        apiGet<{ items: AdminLogEntry[] }>("/api/admin/log").catch(() => ({ items: [] })),
        apiGet<{ zh: string; en: string; updated_at?: string | null }>("/api/admin/agents/global_instructions").catch(() => ({
          zh: "",
          en: "",
          updated_at: null,
        })),
      ]);
      setTokens((tokRes.items ?? []).filter(token => !["macos", "windows", "desktop-console"].includes(token.client)));
      setLogItems(logRes.items ?? []);
      setGlobalInst({
        zh: globalRes.zh ?? "",
        en: globalRes.en ?? "",
        updated_at: globalRes.updated_at ?? null,
      });
    } finally {
      setLoading(false);
    }
  }, []);

  const loadViaOptions = useCallback(async (selectedClient: string) => {
    try {
      const res = await apiGet<ConnectionOptionsResponse>(
        `/api/admin/connections/options?${new URLSearchParams({ client: selectedClient })}`,
      );
      const opts = res.options ?? [];
      setViaOptions(opts);
      setVia((prev) => {
        if (opts.some((o) => o.via === prev && o.available)) return prev;
        if (res.default && opts.some((o) => o.via === res.default && o.available)) return res.default;
        return opts.find((o) => o.available)?.via ?? "local";
      });
    } catch {
      setViaOptions([]);
    }
  }, []);

  useEffect(() => {
    void loadTokensAndLog();
    void loadLocalDetect();
  }, [loadTokensAndLog, loadLocalDetect]);

  useEffect(() => {
    void loadViaOptions(client);
  }, [client, loadViaOptions]);

  // Live preview prompt for Create form
  useEffect(() => {
    if (!showCreatePreview) return;
    const timer = window.setTimeout(async () => {
      setLoadingCreatePreview(true);
      try {
        const res = await apiPost<{ zh: string; en: string }>("/api/admin/connections/preview_prompt", {
          scopes,
          sync_policy: syncPolicy,
          client,
          via,
        });
        setCreatePreviewPrompt(res);
      } catch {
        // ignore transient preview error
      } finally {
        setLoadingCreatePreview(false);
      }
    }, 180);
    return () => window.clearTimeout(timer);
  }, [showCreatePreview, scopes, syncPolicy, client, via]);

  // Live preview prompt for Edit Modal
  useEffect(() => {
    if (!editingToken || loadingDetail) return;
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiPost<{ zh: string; en: string }>("/api/admin/connections/preview_prompt", {
          scopes: editingScopes,
          sync_policy: editingSyncPolicy,
          client: editingDetail?.client ?? editingToken.client,
          via: editingDetail?.via ?? editingToken.via,
        });
        if (res.zh || res.en) {
          setEditingGeneratedPrompt(res);
        }
      } catch {
        // ignore transient preview error
      }
    }, 180);
    return () => window.clearTimeout(timer);
  }, [
    editingToken,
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

  const handleCreateScopesChange = (nextScopes: string[]) => {
    setScopes(nextScopes);
    setSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleCreatePresetSelect = (presetId: string, nextScopes: string[]) => {
    setScopes(nextScopes);
    setSyncPolicy((prev) =>
      clampSyncPolicyWithScopes(
        {
          ...prev,
          sync_on_turn: presetId === "collab" || presetId === "admin" ? true : prev.sync_on_turn,
        },
        nextScopes,
      ),
    );
  };

  const handleEditScopesChange = (nextScopes: string[]) => {
    setEditingScopes(nextScopes);
    setEditingSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleEditPresetSelect = (_presetId: string, nextScopes: string[]) => {
    handleEditScopesChange(nextScopes);
  };

  const needsPublicAdminConfirm =
    (via === "public" || via === "custom") && (scopes.includes("admin") || scopes.includes("delete:any"));

  const openCreateModal = (initialClient = "kiro") => {
    setClient(initialClient);
    setName(DEFAULT_NAMES[initialClient] || initialClient || "agent");
    setScopes([...PERMISSION_PRESETS[1].scopes]);
    setSyncPolicy({ ...DEFAULT_SYNC_POLICY, sync_on_turn: true });
    setPublicAdminConfirmed(false);
    setShowCreatePreview(false);
    setCreateOpen(true);
  };

  const handleApplyLocal = async (item: DetectedLocalClient) => {
    if (applyingClient) return;
    setApplyingClient(item.client);
    try {
      const res = await act(
        () =>
          apiPost<ApplyLocalResponse>("/api/admin/connections/apply_local", {
            client: item.client,
            name: DEFAULT_NAMES[item.client] || item.client,
            scopes: [...PERMISSION_PRESETS[1].scopes],
            sync_policy: { ...DEFAULT_SYNC_POLICY, sync_on_turn: true },
            install_skill: true,
            via: "local",
          }),
        t("已自动写入 {0} 配置并完成接入", clientLabel(item.client, t)),
      );
      if (res) {
        setAppliedResult(res);
        await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
      }
    } finally {
      setApplyingClient(null);
    }
  };

  const handleCreate = async () => {
    setCreating(true);
    try {
      const res = await act(() =>
        apiPost<ConnectionResult>("/api/admin/connections", {
          client,
          name: name.trim(),
          via,
          scopes,
          confirm: publicAdminConfirmed,
          sync_policy: syncPolicy,
        }),
      );
      if (res) {
        setCreatedResult(res);
        setCreateOpen(false);
        setPublicAdminConfirmed(false);
        await loadTokensAndLog();
        window.setTimeout(() => {
          resultRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }, 50);
      }
    } finally {
      setCreating(false);
    }
  };

  const openEditModal = async (tok: TokenInfo) => {
    setEditingToken(tok);
    setLoadingDetail(true);
    setEditingDetail(null);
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
      const detail = await apiGet<ConnectionDetailResponse>(
        `/api/admin/connections/detail?${new URLSearchParams({ name: tok.name })}`,
      );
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
    } catch {
      // Fall back to token info already populated
    } finally {
      setLoadingDetail(false);
    }
  };

  const handleSaveEdit = async () => {
    if (!editingToken) return;
    setSavingEdit(true);
    try {
      const res = await act(
        () =>
          apiPost("/api/admin/connections/update", {
            name: editingToken.name,
            scopes: editingScopes,
            sync_policy: editingSyncPolicy,
            custom_prompt: {
              zh: editingCustomPrompt.zh ?? "",
              en: editingCustomPrompt.en ?? "",
            },
          }),
        t("权限与提示词已更新，立即生效（令牌不变）"),
      );
      if (res) {
        setEditingToken(null);
        await loadTokensAndLog();
      }
    } finally {
      setSavingEdit(false);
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
    });
    if (!ok) return;
    const res = await act(() =>
      apiPost<ConnectionResult>("/api/admin/connections/rotate", { name: tok.name }),
    );
    if (res) {
      setCreatedResult(res);
      await loadTokensAndLog();
      window.setTimeout(() => {
        resultRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 50);
    }
  };

  const handleRevoke = async (tok: TokenInfo) => {
    const ok = await confirm({
      title: t("吊销"),
      message: t("吊销 {0}?使用它的 Agent 或设备会立刻失去访问权限。", tok.name),
      confirmLabel: t("吊销"),
      danger: true,
    });
    if (!ok) return;
    await act(
      () => apiPost("/api/admin/connections/revoke", { name: tok.name }),
      t("已吊销"),
    );
    await loadTokensAndLog();
  };

  const handleCopyEditPrompt = async () => {
    const text = editingCustomPrompt[editPromptLang] ?? editingGeneratedPrompt[editPromptLang] ?? "";
    try {
      await navigator.clipboard.writeText(text);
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
  const revokedCount = agentTokens.length - liveTokens.length;

  const activeEditPromptText =
    editingCustomPrompt[editPromptLang] ?? editingGeneratedPrompt[editPromptLang] ?? "";
  const isCustomEditPrompt = editingCustomPrompt[editPromptLang] !== null;

  const resultPromptMap = useMemo(() => {
    if (!createdResult) return { zh: "", en: "" };
    return createdResult.prompt;
  }, [createdResult]);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("外部Agent集成")}</h1>
      </div>

      {/* Quick Connect Card: Local Auto-Detect + Online Universal MCP */}
      <Card
        title={
          <span className="inline-flex items-center gap-2">
            <Wand2 className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
            <span>{t("快速接入")}</span>
          </span>
        }
        subtitle={t("自动探测本机已安装的 AI 客户端并一键写入配置与 Skill，或快速配置线上个人 Agent。")}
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
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
          {/* Left: Local AI Platforms */}
          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
              <Laptop className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
              <span>{t("本机 AI 平台（自动探测 · 一键配置）")}</span>
            </div>

            {detectingLocal && !detectLocal ? (
              <p className="m-0 text-xs text-[var(--text-muted)]">{t("正在探测本机客户端…")}</p>
            ) : !detectLocal || !detectLocal.supported ? (
              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {t("当前运行环境（如容器或远程服务）不支持自动修改本机配置文件，请点击下方「新增接入」生成配置或命令。")}
              </p>
            ) : (() => {
              const allLocal = detectLocal.local_clients ?? [];
              const detected = allLocal.filter((c) => c.detected !== false);
              if (detected.length === 0) {
                return (
                  <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                    {t("暂未检测到已安装的本机 AI 平台，可点击下方「新增接入」手动创建配置。")}
                  </p>
                );
              }
              return (
                <div className="space-y-2">
                  {detected.map((item) => {
                    const isBusy = applyingClient === item.client;
                    const canWrite = item.can_auto_write !== false;
                    return (
                      <div
                        key={item.client}
                        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3 py-2"
                      >
                        <div className="min-w-0 flex-1 space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="text-sm font-medium text-[var(--text-primary)]">
                              {clientLabel(item.client, t)}
                            </span>
                            {item.already_configured ? (
                              <Badge tone="ok">{t("已配置")}</Badge>
                            ) : (
                              <Badge tone="accent">{t("已检测到")}</Badge>
                            )}
                          </div>
                          {item.config_path && (
                            <div className="truncate font-mono text-[11px] text-[var(--text-muted)]">
                              {item.config_path}
                            </div>
                          )}
                          {item.reason && (
                            <div className="text-[11px] text-[var(--text-muted)]">
                              {tb(item.reason)}
                            </div>
                          )}
                        </div>
                        {canWrite ? (
                          <Button
                            size="sm"
                            variant={item.already_configured ? "default" : "primary"}
                            disabled={applyingClient !== null}
                            onClick={() => void handleApplyLocal(item)}
                          >
                            {isBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                            <span>{t("一键接入并安装 Skill")}</span>
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            onClick={() => openCreateModal(item.client)}
                          >
                            {t("查看配置步骤")}
                          </Button>
                        )}
                      </div>
                    );
                  })}
                </div>
              );
            })()}
          </div>

          {/* Right: Online Personal Agents */}
          <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
            <div className="flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
              <Globe className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
              <span>{t("线上个人 Agent（通用 MCP 一键配置）")}</span>
            </div>
            <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
              {t("适用于云端或桌面网页版个人 Agent：一键生成 Streamable HTTP 参数、Bearer 令牌与提示词。")}
            </p>
            <div className="grid grid-cols-2 gap-2">
              {ONLINE_QUICK_CLIENTS.map((item) => (
                <Button
                  key={item.client}
                  size="sm"
                  className="justify-start"
                  onClick={() => openCreateModal(item.client)}
                >
                  <Plus className="h-3.5 w-3.5 shrink-0 text-[var(--accent)]" aria-hidden="true" />
                  <span className="truncate">{t(item.labelKey)}</span>
                </Button>
              ))}
            </div>
          </div>
        </div>

        {appliedResult && (
          <div className="mt-4 space-y-3 rounded-lg border border-[var(--ok-border,var(--border-hairline))] bg-[var(--bg-canvas)] p-3.5">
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
              <CopyBox text={appliedResult.connection.prompt[appliedPromptLang] || ""} />
            </div>
          </div>
        )}
      </Card>

      {/* Active Connections Table (First!) */}
      <Card title={t("已有接入")}>
        {loading ? (
          <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
        ) : liveTokens.length > 0 ? (
          <div className="space-y-3">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("标志")}</th>
                    <th>{t("客户端")}</th>
                    <th>{t("接入方式")}</th>
                    <th>{t("权限")}</th>
                    <th>{t("同步状态")}</th>
                    <th>{t("创建")}</th>
                    <th className="text-right">{t("操作")}</th>
                  </tr>
                </thead>
                <tbody>
                  {liveTokens.map((tok) => {
                    const isOwner = tok.scopes.includes("owner");
                    return (
                      <tr key={tok.name}>
                        <td className="font-mono text-sm font-medium">{tok.name}</td>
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
                        <td className="text-right">
                          {isOwner ? (
                            <span className="text-xs text-[var(--text-muted)]">
                              {t("本人令牌,用命令行管理")}
                            </span>
                          ) : (
                            <div className="inline-flex flex-wrap justify-end gap-1.5">
                              <Button size="sm" onClick={() => openEditModal(tok)}>
                                <Shield className="h-3 w-3" aria-hidden="true" />
                                <span>{t("权限与提示词")}</span>
                              </Button>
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
                                <span>{t("吊销")}</span>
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
            {revokedCount > 0 && (
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("另有 {0} 份已吊销的接入。", revokedCount)}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <p className="m-0 text-sm text-[var(--text-muted)]">{t("还没有接入。")}</p>
            {revokedCount > 0 && (
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("另有 {0} 份已吊销的接入。", revokedCount)}
              </p>
            )}
          </div>
        )}

        <div className="mt-4 border-t border-[var(--border-hairline)] pt-3">
          <Button variant="primary" onClick={() => openCreateModal()}>
            <Plus className="h-4 w-4" aria-hidden="true" />
            <span>{t("新增接入")}</span>
          </Button>
        </div>
      </Card>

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
            onChange={(e) =>
              setGlobalInst((prev) => ({
                ...prev,
                [globalLang]: e.target.value,
              }))
            }
          />

          <div className="flex items-center justify-end gap-2">
            <Button variant="primary" disabled={savingGlobal} onClick={handleSaveGlobalInstructions}>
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
                <KeyRound className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                <span>{createdResult.name}</span>
              </span>
            }
          >
            <div className="space-y-4">
              <Banner tone="info">
                {t(
                  "接入 {0} 已创建,令牌只显示这一次。不用时在上面的列表里吊销。",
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

      {/* Create Connection Modal */}
      <Modal
        open={createOpen}
        onClose={() => !creating && setCreateOpen(false)}
        title={t("新增接入")}
        maxWidthClass="max-w-3xl"
        footer={
          <>
            <Button onClick={() => setCreateOpen(false)} disabled={creating}>
              {t("取消")}
            </Button>
            <Button variant="primary" disabled={creating} onClick={handleCreate}>
              {creating ? (
                <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
              ) : (
                <Plus className="h-4 w-4" aria-hidden="true" />
              )}
              <span>{t("创建并接入")}</span>
            </Button>
          </>
        }
      >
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

          <PermissionPresetSelector scopes={scopes} onSelectPreset={handleCreatePresetSelect} />

          <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3.5 py-2.5">
            <summary className="flex cursor-pointer items-center justify-between text-xs font-medium text-[var(--text-muted)] select-none">
              <span>{t("自定义细粒度权限与同步策略（高级）")}</span>
              <ChevronDown className="h-4 w-4" aria-hidden="true" />
            </summary>
            <div className="mt-3 space-y-4 border-t border-[var(--border-hairline)] pt-3">
              <PermissionGranularEditor scopes={scopes} onChange={handleCreateScopesChange} />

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
                            className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent)] hover:underline"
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

          {needsPublicAdminConfirm && (
            <Banner tone="warn">
              <label className="inline-flex items-start gap-2 text-xs leading-relaxed cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5 shrink-0"
                  checked={publicAdminConfirmed}
                  onChange={(e) => setPublicAdminConfirmed(e.target.checked)}
                />
                <span>
                  {t(
                    "我了解:公网接入带管理权限,任何拿到令牌的人都能改我的 Locket 设置。",
                  )}
                </span>
              </label>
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
                    <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" aria-hidden="true" />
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
      </Modal>

      {/* Collapsible Admin Audit Log */}
      <details className="lk-card overflow-hidden">
        <summary className="flex cursor-pointer items-center justify-between px-4 py-3.5 text-base font-semibold select-none sm:px-5">
          <span>{t("最近的管理操作")}</span>
          <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
        </summary>
        <div className="border-t border-[var(--border-hairline)] p-4 sm:p-5">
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
                      <td className="text-xs text-[var(--text-muted)] break-all">{entry.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="m-0 text-sm text-[var(--text-muted)]">{t("还没有记录。")}</p>
          )}
        </div>
      </details>

      {/* Edit Permissions, Sync Policy & Prompt Modal */}
      <Modal
        open={editingToken !== null}
        onClose={() => setEditingToken(null)}
        title={
          editingToken ? `${t("权限与提示词")} · ${editingToken.name}` : t("权限与提示词")
        }
        maxWidthClass="max-w-3xl"
        footer={
          <>
            <Button onClick={() => setEditingToken(null)}>{t("取消")}</Button>
            <Button
              variant="primary"
              disabled={savingEdit || loadingDetail}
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
            <Banner tone="info" className="text-xs">
              {t("修改权限、同步规则或提示词均不会轮换令牌，客户端无需重新配置密钥。")}
            </Banner>

            <PermissionPresetSelector scopes={editingScopes} onSelectPreset={handleEditPresetSelect} />
            <PermissionGranularEditor scopes={editingScopes} onChange={handleEditScopesChange} />

            <SyncPolicyEditor
              scopes={editingScopes}
              policy={editingSyncPolicy}
              isCloudLlm={Boolean(editingDetail?.llm_is_cloud ?? isCloudLlm)}
              onChange={(next) =>
                setEditingSyncPolicy(clampSyncPolicyWithScopes(next, editingScopes))
              }
            />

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
                    disabled={!isCustomEditPrompt}
                    onClick={() =>
                      setEditingCustomPrompt((prev) => ({ ...prev, [editPromptLang]: null }))
                    }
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
                value={activeEditPromptText}
                onChange={(e) =>
                  setEditingCustomPrompt((prev) => ({
                    ...prev,
                    [editPromptLang]: e.target.value,
                  }))
                }
              />
              <p className="m-0 text-[11px] text-[var(--text-muted)]">
                {t("可直接编辑当前语言提示词；点击「恢复默认模板」将随上方权限与同步设置自动生成。")}
              </p>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
