import { nameConflictMessage, nameTaken } from "./sourceNames";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { copyText } from "../lib/copyText";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Check,
  Copy,
  Eye,
  Laptop,
  Loader2,
  Plus,
  RefreshCw,
  RotateCcw,
  Pencil,
  Sparkles,
  Trash2,
  X,
} from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { EmptyState } from "../components/EmptyState";
import { AgentSetupGuide, LocalManualSetup } from "./AgentSetupGuide";
import { isSkillOnlyClient } from "./agentSetup";
import { McpGuidance } from "./McpGuidance";
import { OAuthClientsManager, OAuthClientsPanel } from "./OAuthClientsPanel";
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
  DetectedLocalClient,
  DetectLocalResponse,
  RemoveLocalResponse,
  SyncPolicy,
  TokenInfo,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { agentPresets, agentManagerScopes, toggleAgentScope, connectionChoices, isAgentCredential } from "./agentDefaults";
import { useViewActive } from "../components/KeepAlive";
import { navigateTo } from "../router";
import {
  categoryLabel,
  clientLabel,
  expandScopesForEditor,
  INFO_CATEGORIES,
  isDesktopToken,
  isPhoneToken,
  DELEGATED_SCOPES,
  MANAGER_SCOPES,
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
  "muse",
  "today",
  "skill-agent",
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
  today: "today",
  "skill-agent": "skill-agent",
  openclaw: "openclaw",
  windsurf: "windsurf",
  trae: "trae",
  "gemini-cli": "gemini-cli",
  "cherry-studio": "cherry-studio",
  other: "agent",
};

const ONLINE_QUICK_CLIENTS: string[] = ["muse", "today", "other", "skill-agent"];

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
  "other",
] as const;

type ModalPresetMode = "local" | "remote" | "online" | "auto";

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
  const canSync = scopes.includes("memory:write") || scopes.includes("work:write") || scopes.includes("write") || scopes.includes("owner");
  const canProfileWrite =
    scopes.includes("profile:write") || scopes.includes("write") || scopes.includes("owner");
  return {
    ...policy,
    sync_on_turn: canSync ? policy.sync_on_turn : false,
    sync_scheduled: canSync ? policy.sync_scheduled : false,
    sync_profile_auto: canProfileWrite ? policy.sync_profile_auto : false,
    schedule_times: policy.schedule_times.length > 0 ? policy.schedule_times : ["12:00", "18:00"],
  };
}

function AgentPermissions({ scopes, managerScopes, onChange }: {
  scopes: string[];
  managerScopes: string[];
  onChange: (next: string[]) => void;
}) {
  const { t } = useI18n();
  const { isOwner } = useConsole();
  const admin = scopes.includes("admin");
  const presets = [...agentPresets, { label: "管理", scopes: agentManagerScopes(managerScopes) }];
  const toggle = (key: string) => onChange(toggleAgentScope(scopes, key));
  const extras = admin ? ["sensitive:edit", "delete:own", "delete:any"] :
    [...DELEGATED_SCOPES, "delete:own", "sensitive:edit"].filter(k => k !== "sync:initial" && scopes.includes(k));
  // Preserve existing non-MCP upload grants until explicitly removed.
  if (scopes.includes("transcript:write")) extras.push("transcript:write");

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" role="group" aria-label={t("快捷权限")}>
        {presets.map((preset, i) => {
          const manager = preset.scopes.includes("admin");
          const active = manager ? admin : sameScopeSet(scopes, preset.scopes);
          return (
            <button key={preset.label} type="button" aria-pressed={active}
              disabled={manager && !isOwner}
              onClick={() => onChange([...preset.scopes])}
              className={`rounded-lg border px-2 py-2 text-sm font-medium disabled:opacity-50 ${
                active ? "border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-fg)]"
                  : "border-[var(--border-hairline)] hover:bg-[var(--bg-secondary)]"
              }`}>
              {t(preset.label)}{i === 0 && <span className="ml-1 text-xs">{t("推荐")}</span>}
            </button>
          );
        })}
      </div>
      <div className="rounded-lg border border-[var(--border-hairline)] px-3 text-sm">
        <div className="lk-scope-matrix-row text-xs font-medium text-[var(--text-muted)]">
          <span>{t("信息类别")}</span>
          <span className="text-center">{t("上报")}</span>
          <span className="text-center">{t("查询")}</span>
        </div>
        {(["work", "memory", "commitments", "profile", "transcript", "sensitive"] as const).map(cat => {
          const title = cat === "sensitive" ? t("敏感数据") : categoryLabel(cat, t).title;
          return (
            <div key={cat} className="lk-scope-matrix-row">
              <div>{title}
                {cat === "sensitive" && <span className="group relative ml-1 inline-block">
                  <button type="button" onClick={event => event.currentTarget.focus()} aria-label={t("敏感数据说明")} aria-describedby="agent-sensitive-tip"
                    className="ml-0.5 inline-flex min-h-6 min-w-6 items-center justify-center rounded-full border text-xs cursor-help">?</button>
                  <span role="tooltip" id="agent-sensitive-tip"
                    className="absolute -left-14 bottom-full z-[var(--lk-z-popover)] hidden w-60 max-w-[65vw] rounded-lg border border-[var(--border-strong)] bg-[var(--bg-elevated)] p-3 text-xs leading-relaxed text-[var(--text-primary)] shadow-lg group-hover:block group-focus-within:block">
                    {t("包括标记为敏感的健康、财务、私人关系等信息。仍需对应类别权限，查询可能包含依据原文。")}
                  </span>
                </span>}
              </div>
              {(["write", "read"] as const).map(action => {
                const key = cat + ":" + action;
                return key === "transcript:write" ? <span key={key} className="text-center text-[var(--text-muted)]">—</span> :
                  <label key={key} className="flex min-h-7 cursor-pointer items-center justify-center">
                    <input type="checkbox" aria-label={title + " · " + t(action === "write" ? "上报" : "查询")}
                      checked={scopes.includes(key)} onChange={() => toggle(key)}
                      className="h-4 w-4 accent-[var(--accent)]" />
                  </label>;
              })}
            </div>
          );
        })}
      </div>
      {admin && <Banner tone="warn">{t("管理包含审核与整理记忆、项目管理、设备管理、系统设置和接入管理。请仅授予可信 Agent。")}</Banner>}
      {extras.length > 0 && <div className="grid gap-x-3 sm:grid-cols-2">
        {extras.map(key => {
          const implied = key === "delete:own" && scopes.includes("delete:any");
          return <CheckboxRow key={key} checked={implied || scopes.includes(key)} disabled={implied}
            label={key === "delete:own" ? t("删除自己创建的记录") :
              key === "transcript:write" ? t("已有录音上传权限（非 MCP）") : scopeLabel(key, t)}
            onChange={() => toggle(key)} />;
        })}
      </div>}
    </div>
  );
}

function SyncPolicyEditor({
  scopes,
  projectLimited,
  policy,
  isCloudLlm,
  onChange,
}: {
  scopes: string[];
  policy: SyncPolicy;
  projectLimited: boolean;
  isCloudLlm: boolean;
  onChange: (next: SyncPolicy) => void;
}) {
  const { t } = useI18n();
  const [newTime, setNewTime] = useState("21:00");

  const hasWorkWrite =
    scopes.includes("work:write") || scopes.includes("write") || scopes.includes("owner");
  const canSync = hasWorkWrite || (!projectLimited && scopes.includes("memory:write"));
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
        {!projectLimited && (scopes.includes("memory:write") || scopes.includes("write")) && (
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {t("每轮用户输入不超过 500 字时上报原文，超过时分项整理。Agent 回复不超过 500 字无需压缩，超过时适度摘要到 500 字以内。历史原文不可用时只报可追溯的摘要。")}
          </p>
        )}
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
          disabled={!canSync}
          disabledReason={t("需开启项目上报或不限项目的会话上报")}
          checked={canSync && policy.sync_on_turn}
          onChange={(checked) => onChange({ ...policy, sync_on_turn: checked })}
          label={t("每轮结束时按授权上报本轮对话或新增项目进展")}
        />

        <div className="space-y-1.5">
          <CheckboxRow
            disabled={!canSync}
            disabledReason={t("需开启项目上报或不限项目的会话上报")}
            checked={canSync && policy.sync_scheduled}
            onChange={(checked) => onChange({ ...policy, sync_scheduled: checked })}
            label={t("定时补报遗漏的对话或进展（默认 12:00、18:00，可编辑）")}
          />

          {canSync && policy.sync_scheduled && (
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
                      className="inline-flex min-h-6 min-w-6 items-center justify-center cursor-pointer border-0 bg-transparent p-0.5 text-[var(--text-muted)] hover:text-[var(--bad-fg)]"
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
            "云端整理模型会收到待整理的材料，可能包含用户输入原文。请勿上报敏感原文。",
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
  const pills: Array<{ key: string; label: string; tone?: BadgeTone }> = [];
  const shortNames: Record<string, string> = {
    profile: t("画像"),
    work: t("项目"),
    commitments: t("待办"),
    memory: t("会话与日常记忆"),
    transcript: t("原始转写"),
  };
  const hasLegacyRead = scopes.includes("read");
  const hasLegacyWrite = scopes.includes("write");

  for (const cat of INFO_CATEGORIES) {
    const r = hasLegacyRead || scopes.includes(`${cat}:read`);
    const w = hasLegacyWrite || scopes.includes(`${cat}:write`);
    if (r && w) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("读/写")}`, tone: "ok" });
    } else if (r) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("只读")}`, tone: "dialogue" });
    } else if (w) {
      pills.push({ key: cat, label: `${shortNames[cat]}:${t("只写")}`, tone: "cloud" });
    }
  }
  if (scopes.includes("delete:any")) {
    pills.push({ key: "delete:any", label: t("删任意"), tone: "bad" });
  } else if (scopes.includes("delete:own") || scopes.includes("delete")) {
    pills.push({ key: "delete:own", label: t("删自己"), tone: "warn" });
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
    <div className="flex flex-wrap items-center gap-1 text-xs">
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
  const active = useViewActive();
  const resumeCreate = useRef(false);
  const [adding, setAdding] = useState(false);
  const [loadingRoutes, setLoadingRoutes] = useState(false);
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
  const [scopes, setScopes] = useState<string[]>([...agentPresets[0].scopes]);
  const [syncPolicy, setSyncPolicy] = useState<SyncPolicy>({ ...DEFAULT_SYNC_POLICY });
  const [installSkill, setInstallSkill] = useState(true);
  const [viaOptions, setViaOptions] = useState<ConnectionOption[]>([]);
  const [reconfigureId, setReconfigureId] = useState<string>();
  const connectionId = reconfigureId || (/^[a-zA-Z0-9_.-]{1,40}$/.test(name.trim()) ? name.trim() : "");
  const createConflict = nameTaken(name, tokens, reconfigureId);
  const [via, setVia] = useState("");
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
  const [busyTokenAction, setBusyTokenAction] = useState<{ name: string; kind: "rotate" | "revoke" } | null>(null);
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

  // Keep credentials only while the setup dialog is in use.
  const [modalResult, setModalResult] = useState<ConnectionResult | null>(null);
  const [preferredViaMode, setPreferredViaMode] = useState<ModalPresetMode>("local");
  const [promptLang, setPromptLang] = useState<"zh" | "en">(lang);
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
  const displayDirty = isOwner && !!editingToken && editingName.trim() !== (editingToken.display_name || editingToken.name);
  const editConflict = displayDirty && nameTaken(editingName, tokens, editingToken?.name);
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
  const [appliedResult, setAppliedResult] = useState<{ applied: ApplyLocalResponse["applied"]; name: string; client: string } | null>(null);
  const [firstCall, setFirstCall] = useState<{ name: string; connection?: ConnectionResult } | null>(null);
  const [oauthOpen, setOauthOpen] = useState(false);
  const [inlineOauthOpen, setInlineOauthOpen] = useState(false);
  const [oauthRefreshKey, setOauthRefreshKey] = useState(0);
  const [publicMcpUrl, setPublicMcpUrl] = useState("");
  const firstCallName = firstCall?.name ?? null;

  const isCloudLlm = live.status?.privacy.llm.mode === "cloud";

  useEffect(() => {
    setPromptLang(lang);
    setEditPromptLang(lang);
    setGlobalLang(lang);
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
      const choices = connectionChoices(preferredViaMode, opts);
      setViaOptions(choices);
      setVia(choices[0]?.via ?? "");
    } catch {
      if (isCurrent()) setViaOptions([]);
    } finally {
      if (isCurrent()) setLoadingRoutes(false);
    }
  }, [preferredViaMode, viaGuard]);

  useEffect(() => {
    void loadTokensAndLog();
  }, [loadTokensAndLog]);

  useEffect(() => {
    registerDirty("agents-edit", Boolean(editingToken && (displayDirty || grantsDirty || accessDirty)));
    return () => registerDirty("agents-edit", false);
  }, [editingToken, displayDirty, grantsDirty, accessDirty, registerDirty]);

  useEffect(() => {
    if (active && resumeCreate.current) {
      resumeCreate.current = false;
      setCreateOpen(true);
    }
  }, [active]);

  useEffect(() => {
    if (!createOpen || modalResult || preferredViaMode === "auto") return;
    setLoadingRoutes(true);
    setRiskConfirmed(false);
    void loadViaOptions(client);
    return () => viaGuard.abort();
  }, [createOpen, modalResult, preferredViaMode, client, loadViaOptions, viaGuard]);

  // Live preview prompt for Create form（WP9：带超时并丢弃过期响应）
  useEffect(() => {
    if (!createOpen || modalResult || !via || preferredViaMode === "auto" || !showCreatePreview) return;
    let cancelled = false;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoadingCreatePreview(true);
      try {
        const res = await apiPost<{ zh: string; en: string }>(
          "/api/admin/connections/preview_prompt",
          { client, via, name: connectionId },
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
  }, [createOpen, modalResult, preferredViaMode, showCreatePreview, client, via, connectionId]);

  // Live preview prompt for Edit Modal
  useEffect(() => {
    if (!editingToken || loadingDetail) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiPost<{ zh: string; en: string }>("/api/admin/connections/preview_prompt", {
          client: editingDetail?.client ?? editingToken.client,
          via: editingDetail?.via ?? editingToken.via,
          name: editingToken.name,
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
    loadingDetail,
    editingDetail?.client,
    editingDetail?.via,
  ]);

  const handleClientChange = (nextClient: string) => {
    setViaOptions([]);
    setVia("");
    setRiskConfirmed(false);
    setClient(nextClient);
    const trimmed = name.trim();
    if (!trimmed || Object.values(DEFAULT_NAMES).includes(trimmed)) {
      setName(DEFAULT_NAMES[nextClient] || "agent");
    }
  };

  const handleCreateScopesChange = (nextScopes: string[]) => {
    setScopes(nextScopes);
    setRiskConfirmed(false);
    setSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const handleEditScopesChange = (nextScopes: string[]) => {
    setGrantsDirty(true);
    setEditRiskConfirmed(false);
    setEditingScopes(nextScopes);
    setEditingSyncPolicy((prev) => clampSyncPolicyWithScopes(prev, nextScopes));
  };

  const needsRiskConfirm = scopes.some(isHighRiskScope) || via === "public" || via === "custom";

  // WP9：接入方式自带的警告(如局域网 http 明文传输令牌)。
  const selectedRoute = viaOptions.find((opt) => opt.via === via);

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

  const historyDays = syncPolicy.history_backfill_days || DEFAULT_HISTORY_BACKFILL_DAYS;
  const canReportWork = scopes.includes("work:write") || scopes.includes("write");
  const readOnlyProject = projectId && (projectId === "new" ? !canReportWork : projectMode === "read");
  const reportNotice = scopes.some(scope => ["work:write", "memory:write", "commitments:write", "profile:write", "write"].includes(scope)) && (
    <Banner tone="info">
      {readOnlyProject
        ? label("所选项目为只读，不补报项目进展或会话。", "This project is read-only. No project or conversation backfill.")
        : projectId
        ? label(`首次同步仅补报最近 ${historyDays} 天的授权项目事项，不传会话摘要或标题。`, `Initial sync covers authorized project facts from the last ${historyDays} days without chat summaries or titles.`)
        : canReportWork && scopes.includes("memory:write")
        ? label(`首次同步将按授权补报最近 ${historyDays} 天的对话轮次和有实际进展的项目，包括进行中的项目。后续只补报缺失内容。`,
          `Initial sync covers authorized chat turns and project progress from the last ${historyDays} days, including ongoing work. Skip duplicates.`)
        : canReportWork
        ? label(`首次同步补报最近 ${historyDays} 天的项目进展和授权事项，可带会话标题，不传自由文本摘要。`, `Initial sync covers project progress and authorized facts from the last ${historyDays} days. Chat titles may be included, but no free-text summaries.`)
        : scopes.includes("memory:write")
        ? label(`首次同步补报最近 ${historyDays} 天的对话轮次和授权事项，不含项目进展。`, `Initial sync covers chat turns and authorized facts from the last ${historyDays} days without project progress.`)
        : label(`首次同步只补报最近 ${historyDays} 天对话中的授权事项。项目进展需要项目写入权限。`,
          `Only authorized facts from the last ${historyDays} days of chats are backfilled. Project progress requires work write access.`)}
      {projectId && (scopes.includes("profile:write") || scopes.includes("write")) &&
        label(` 已授权的个人画像仍会按最近 ${historyDays} 天补报。`, ` Authorized profile facts are still backfilled for the last ${historyDays} days.`)}
    </Banner>
  );

  const matchedLocal = detectLocal?.local_clients?.find(c => c.client === client);
  const connectionFields = (
    <div className="grid gap-3 sm:grid-cols-[repeat(auto-fit,minmax(10rem,1fr))]">
      {preferredViaMode !== "auto" && (
        <label className="block text-sm">{t("客户端")}
          <select className="lk-input w-full" value={client} onChange={e => handleClientChange(e.target.value)}>
            {!(CLIENT_IDS as readonly string[]).includes(client) && (
              <option value={client}>{clientLabel(client, t)}</option>
            )}
            {CLIENT_IDS.map(id => <option key={id} value={id}>{clientLabel(id, t)}</option>)}
          </select>
        </label>
      )}
      {viaOptions.length > 1 && (
        <label className="block text-sm">{t("接入方式")}
          <select className="lk-input w-full" value={via} onChange={e => {
            setVia(e.target.value);
            setRiskConfirmed(false);
          }}>
            {viaOptions.map(opt => <option key={opt.via} value={opt.via}>{viaLabel(opt.via, t)}</option>)}
          </select>
        </label>
      )}
      <label className="block text-sm">
        {t("接入名称")}
        <input
          type="text"
          className="lk-input w-full text-sm"
          maxLength={40}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        {createConflict && <span role="alert" className="text-xs text-[var(--bad-fg)]">{nameConflictMessage(lang)}</span>}
      </label>
    </div>
  );

  const syncFields = (
    <>
      {scopes.some(key => INFO_CATEGORIES.some(cat => key === cat + ":read")) && (
        <CheckboxRow disabled={scopes.includes("admin")} checked={scopes.includes("admin") || scopes.includes("sync:initial")} label={scopeLabel("sync:initial", t)}
          onChange={() => handleCreateScopesChange(toggleAgentScope(scopes, "sync:initial"))} />
      )}
      <SyncPolicyEditor
        scopes={scopes}
        projectLimited={!!projectId}
        policy={syncPolicy}
        isCloudLlm={isCloudLlm}
        onChange={(next) => setSyncPolicy(clampSyncPolicyWithScopes(next, scopes))}
      />
      {reportNotice}
    </>
  );

  const openCreateModal = (initialClient = "kiro", presetMode: ModalPresetMode = "local") => {
    setProjectId("");
    setNewProject("");
    setProjectMode("read");
    setProjectOptions(undefined);
    setViaOptions([]);
    setPreferredViaMode(presetMode);
    setModalResult(null);
    setClient(initialClient);
    setReconfigureId(undefined);
    setName(DEFAULT_NAMES[initialClient] || initialClient || "agent");
    setScopes([...agentPresets[0].scopes]);
    setSyncPolicy({ ...DEFAULT_SYNC_POLICY });
    setInstallSkill(presetMode === "auto" && !!detectLocal?.local_clients.find(c => c.client === initialClient)?.supports_skill);
    setRiskConfirmed(false);
    setShowCreatePreview(false);
    setCreatePreviewPrompt(null);
    setLoadingCreatePreview(false);
    setVia(presetMode === "auto" ? "local" : "");
    setCreateOpen(true);
  };

  const openReconfigureModal = (clientId: string) => {
    openCreateModal(clientId, "auto");
    const local = tokens.filter((token) => token.client === clientId && token.via === "local" && !token.revoked);
    const existing = local.length === 1 ? local[0] : undefined;
    setReconfigureId(existing?.name);
    setName(existing?.display_name || existing?.name || "");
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
    if (createConflict || applyingClient || removingClient || !scopes.length) return;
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
              name: connectionId,
              display_name: name.trim() || undefined,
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
        setAdding(false);
        setInlineOauthOpen(false);
        setAppliedResult({ applied: res.applied, name: res.connection.name, client: res.connection.client });
        setFirstCall({ name: res.connection.name, connection: res.connection });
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
        if (appliedResult?.client === item.client) {
          setAppliedResult(null);
        }
        await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
      }
    } finally {
      setRemovingClient(null);
    }
  };

  const handleCreate = async () => {
    if (createConflict) return;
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
            name: connectionId,
            display_name: name.trim() || undefined,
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
        setAdding(false);
        setInlineOauthOpen(false);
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
    setEditingToken(tok);
    setEditingName(tok.display_name || tok.name);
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
    if (displayDirty || grantsDirty || accessDirty) {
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
    if (!editingToken || editConflict || !editingName.trim()) return;
    if (addedHighRiskScopes.length > 0 && !editRiskConfirmed) {
      toast(t("新增了高风险权限，请先勾选下方确认框"), true);
      return;
    }
    if (!(await confirmHighRiskScopes(addedHighRiskScopes))) return;

    const oldName = editingToken.name;
    setSavingEdit(true);
    try {
      if (grantsDirty || displayDirty) {
        const body: Record<string, unknown> = { name: oldName };
        if (displayDirty) body.display_name = editingName.trim();
        if (editingGrant) body.grant_version = editingGrant.version;
        if (grantsDirty) {
          body.scopes = editingScopes;
          body.sync_policy = editingSyncPolicy;
          if (!editingGrant || editingGrant.created_by_me) {
            body.custom_prompt = {
              zh: editingCustomPrompt.zh ?? "",
              en: editingCustomPrompt.en ?? "",
            };
          }
        }
        try {
          await apiPost("/api/admin/connections/update", body, undefined, AbortSignal.timeout(20000));
          if (displayDirty) setEditingToken({ ...editingToken, display_name: editingName.trim() });
          setGrantsDirty(false);
          // 版本化接口不返回完整提示词，立即按需重读一次 detail 和 grants
          const [refreshedDetail, refreshedGrants] = await Promise.all([
            apiGet<ConnectionDetailResponse>(
              `/api/admin/connections/detail?${new URLSearchParams({ name: oldName })}`,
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
            setEditingGrant(nextMap[oldName] ?? null);
          }
        } catch (err) {
          if (editingGrant && (isVersionConflict(err) || isPermissionDenied(err))) {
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
            name: oldName,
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
            `/api/admin/agents/access?${new URLSearchParams({ name: oldName })}`,
          ).catch(() => null);
          if (refreshedAccess) {
            const latest = refreshedAccess.items.find((a) => a.name === oldName);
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
    if (busyTokenAction) return;
    const ok = await confirm({
      title: t("重新生成令牌"),
      message: t(
        "重新获取 {0} 的接入信息?会生成新令牌,旧令牌立即失效,要在客户端里换成新的。",
        tok.name,
      ),
      confirmLabel: t("重新生成令牌"),
      danger: true,
    });
    if (!ok) return;
    setBusyTokenAction({ name: tok.name, kind: "rotate" });
    try {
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
        setModalResult(res);
        setCreateOpen(true);
        await loadTokensAndLog();
      }
    } finally {
      setBusyTokenAction(null);
    }
  };

  const handleRevoke = async (tok: TokenInfo) => {
    if (busyTokenAction) return;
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
    setBusyTokenAction({ name: tok.name, kind: "revoke" });
    try {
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
        setModalResult((prev) => prev?.name === tok.name ? null : prev);
        setAppliedResult((prev) => prev?.name === tok.name ? null : prev);
        await Promise.all([loadTokensAndLog(), loadLocalDetect()]);
      }
    } finally {
      setBusyTokenAction(null);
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

  const handleCopyToken = async (name: string, cache = true) => {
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
        if (cache) setTokenSecrets((prev) => ({ ...prev, [name]: res.token }));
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

  const liveTokens = tokens.filter(tok => isAgentCredential(tok) && !isPhoneToken(tok) && !isDesktopToken(tok));
  const firstCallToken = liveTokens.find(tok => tok.name === firstCallName);
  const existingLocal = liveTokens.find(tok => tok.client === client && tok.via === "local" && tok.name === reconfigureId);
  const showPicker = !loading && (adding || liveTokens.length === 0);
  useEffect(() => {
    if (active && showPicker && agentLocation === "local") void loadLocalDetect();
  }, [active, showPicker, agentLocation, loadLocalDetect]);

  useEffect(() => {
    if (!active || (!oauthOpen && !(showPicker && agentLocation === "online"))) return;
    const controller = new AbortController();
    apiGet<ConnectionOptionsResponse>("/api/admin/connections/options?client=other", controller.signal)
      .then(res => {
        if (controller.signal.aborted) return;
        const found = (res.options ?? []).find(o => (o.via === "public" || o.via === "custom") && o.available && o.url);
        setPublicMcpUrl(found?.url ?? "");
      })
      .catch(() => {
        if (!controller.signal.aborted) setPublicMcpUrl("");
      });
    return () => controller.abort();
  }, [active, oauthOpen, showPicker, agentLocation]);

  const activeEditPromptText =
    editingCustomPrompt[editPromptLang] ?? editingGeneratedPrompt[editPromptLang] ?? "";
  const isCustomEditPrompt = editingCustomPrompt[editPromptLang] !== null;

  if (loadFailed) return <ConsoleLoadError retry={loadTokensAndLog} loading={loading} />;

  const normalizeIdentity = (value: string) => value.toLowerCase().replace(/[\s_-]+/g, "");

  const pickerContent = (
    <div className="space-y-4">
      <div className="space-y-3">
        <h2 className="font-semibold">{t("你的 Agent 在哪里运行？")}</h2>
        <p className="text-sm text-[var(--text-muted)]">{t("普通助手按需授权。要委托管理，选好客户端后选择「管理」并核对权限。首次安装和云端授权仍需本人操作。")}</p>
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
          subtitle={label("一键接入会在服务端电脑写入配置。部分客户端还需手动信任并启用 locket。移除配置与撤销令牌分别操作。", "One-click setup writes settings on the server computer. Some clients also require you to trust and enable locket. Removing settings and revoking access are separate actions.")}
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
                {label("无法直接写入客户端配置。客户端在其他电脑上时，请选择「其他电脑或容器」。", "Cannot write configuration here. For a client on another computer, select Other computer or container.")}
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
                    const canWrite = isOwner && item.can_auto_write === true;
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

            <Button size="sm" variant="ghost" onClick={() => openCreateModal("other", "local")}>
              {t("手动配置其他客户端")}
            </Button>
          </div>
        </Card>
      )}
      {agentLocation !== "local" && (
        <Card title={label("选择要接入的客户端", "Choose a client")}
          subtitle={agentLocation === "remote"
            ? label("按客户端生成配置提示词。手动安装时可展开配置文件或命令。", "Get a client-specific prompt, with files and commands for manual setup.")
            : label("云端 Agent 需要可从公网访问的 HTTPS 地址。小豆等不支持 MCP 的客户端请选择「其他仅支持 Skill 的 Agent」。", "Cloud agents require a publicly reachable HTTPS URL. For Skill-only clients such as Xiaodou, choose “Other Skill-only agent”.")}>
          <div className={agentLocation === "online" ? "grid grid-cols-1 gap-2 sm:grid-cols-2" : "grid grid-cols-2 gap-2 lg:grid-cols-3"}>
            {(agentLocation === "remote" ? REMOTE_QUICK_CLIENTS
              : detectLocal?.online_clients?.length ? detectLocal.online_clients.map(item => item.client)
              : ONLINE_QUICK_CLIENTS).map(cid => {
              const meta = agentLocation === "online"
                ? detectLocal?.online_clients?.find(item => item.client === cid)
                : undefined;
              const isSkill = agentLocation === "online" && (meta?.transport === "skill" || isSkillOnlyClient(cid));
              return (
                <Button key={cid} className="justify-between gap-2" onClick={() => openCreateModal(cid, agentLocation)}>
                  <span className="min-w-0 break-words whitespace-normal text-left">{clientLabel(cid, t)}</span>
                  {agentLocation === "online" && (
                    <Badge tone={isSkill ? "accent" : "cloud"}>{isSkill ? "Skill" : "MCP"}</Badge>
                  )}
                </Button>
              );
            })}
          </div>
          {agentLocation === "online" && (
            <div className="mt-4 space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)]/60 p-3 text-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h4 className="m-0 text-sm font-medium">
                  {label(
                    "OAuth MCP（Gemini / Claude 等）",
                    "OAuth MCP (Gemini / Claude, etc.)",
                  )}
                </h4>
                <Badge tone="cloud">OAuth 2.1</Badge>
              </div>
              <p className="m-0 text-xs text-[var(--text-muted)] leading-relaxed">
                {label(
                  "填入下方 /mcp 地址即可自动完成 OAuth 授权；若客户端需要手动填写 Client ID / Secret，点击下方配置凭据。",
                  "Enter the /mcp URL below for automatic OAuth setup. If your client requires a manual Client ID / Secret, configure credentials below.",
                )}
              </p>
              {publicMcpUrl ? (
                <CopyBox label="Streamable HTTP · OAuth MCP" text={publicMcpUrl} />
              ) : (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--border-hairline)] p-2.5 text-xs text-[var(--text-muted)]">
                  <span>{label("尚未启用可从公网访问的 HTTPS 地址", "Public HTTPS URL is not enabled yet")}</span>
                  <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/devices?tab=network")}>
                    {label("前往网络接入", "Open network settings")}
                  </Button>
                </div>
              )}
              <div>
                <Button
                  size="sm"
                  aria-expanded={inlineOauthOpen}
                  onClick={() => setInlineOauthOpen((prev) => !prev)}
                >
                  {inlineOauthOpen
                    ? label("收起凭据配置", "Hide credentials")
                    : label("配置 OAuth 客户端凭据", "Configure OAuth client credentials")}
                </Button>
              </div>
              {inlineOauthOpen && (
                <div className="border-t border-[var(--border-hairline)] pt-3">
                  <OAuthClientsManager
                    active={inlineOauthOpen}
                    showIntro={false}
                    refreshVersion={oauthRefreshKey}
                    onChanged={() => setOauthRefreshKey((v) => v + 1)}
                  />
                </div>
              )}
            </div>
          )}
        </Card>
      )}
    </div>
  );

  return (
    <div className="space-y-4">
      {isOwner && <McpGuidance />}
      {(loading || liveTokens.length > 0) && (
        <Card
          title={t("已有接入")}
          actions={
            !loading && liveTokens.length > 0 ? (
              <Button
                size="sm"
                variant={adding ? "ghost" : "primary"}
                aria-expanded={adding}
                onClick={() => {
                  const next = !adding;
                  setAdding(next);
                  if (!next) setInlineOauthOpen(false);
                }}
              >
                {!adding && <Plus className="h-4 w-4" aria-hidden="true" />}
                <span>{adding ? t("取消") : t("添加接入")}</span>
              </Button>
            ) : undefined
          }
        >
          {loading ? (
            <SkeletonRows rows={3} cols={8} />
          ) : (
            <div className="space-y-3">
              {adding && (
                <div className="space-y-3 rounded-xl border border-[var(--accent)]/35 bg-[var(--bg-canvas)]/75 p-4">
                  {pickerContent}
                </div>
              )}
              <AgentAccess tokens={liveTokens} />
              {liveTokens.map(tok => {
                const grant = grantsMap[tok.name];
                const displayTitle = tok.display_name || tok.name;
                const clientText = tok.client ? clientLabel(tok.client, t) : "";
                const showClientLabel = Boolean(
                  clientText && normalizeIdentity(clientText) !== normalizeIdentity(displayTitle)
                );
                return (
                  <section key={tok.name} className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] p-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="min-w-0 break-all text-sm font-semibold">{displayTitle}</h3>
                      {showClientLabel && (
                        <span className="text-xs font-medium text-[var(--text-muted)]">{clientText}</span>
                      )}
                      {tok.via && <Badge tone={tok.via === "local" ? "local" : "cloud"}>{viaLabel(tok.via, t)}</Badge>}
                      {tok.sync_config?.client_sync_state === "error" && <Badge tone="bad">{t("同步异常")}</Badge>}
                      {tok.sync_config && (
                        <Badge tone={
                          tok.sync_config.initial_sync_required || tok.sync_config.initial_history_backfill_required
                            ? "warn"
                            : tok.sync_config.initial_sync_completed_at || tok.sync_config.initial_history_backfill_completed_at
                            ? "ok"
                            : "accent"
                        }>
                          {tok.sync_config.initial_sync_required
                            ? label("等待首次读取回执", "Initial read pending")
                            : tok.sync_config.initial_history_backfill_required
                            ? label("等待历史补报回执", "History receipt pending")
                            : tok.sync_config.initial_sync_completed_at || tok.sync_config.initial_history_backfill_completed_at
                            ? label("已收到首次同步回执", "Initial sync acknowledged")
                            : label("无待办同步任务", "No pending sync tasks")}
                        </Badge>
                      )}
                      <div className="ml-auto flex flex-wrap items-center gap-1.5">
                        <Button
                          size="sm"
                          variant="accent"
                          onClick={() => setFirstCall({ name: tok.name })}
                        >
                          {label("检查连接与首次同步", "Check connection and initial sync")}
                        </Button>
                        {(isOwner || grant) && (
                          <Button size="sm" onClick={() => openEditModal(tok)}>
                            <Pencil className="h-3 w-3" aria-hidden="true" />
                            <span>{t("修改")}</span>
                          </Button>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <CompactScopeBadges scopes={tok.scopes} t={t} />
                    </div>
                    <details className="lk-details" onToggle={event => {
                      if (!event.currentTarget.open) forgetTokenSecret(tok.name);
                    }}>
                      <summary>{t("同步详情与令牌管理")}</summary>
                      <div className="space-y-3 text-xs">
                        <div className="flex flex-wrap items-center gap-2 text-[var(--text-muted)]">
                          {tok.display_name && tok.display_name !== tok.name && (
                            <span>{t("接入标识")} · <code className="break-all text-[var(--text-primary)]">{tok.name}</code></span>
                          )}
                          <span>{t("创建")} · {fmtTime(tok.created_at, lang)}</span>
                          {grant && <Badge>v{grant.version}</Badge>}
                          {grant?.created_by_me ? <Badge tone="accent">{t("由我创建")}</Badge>
                            : tok.created_by && tok.created_by !== "owner" && <span>{t("由 {0} 创建", tok.created_by)}</span>}
                        </div>
                        <SyncStatusCell syncConfig={tok.sync_config} lang={lang} t={t} />
                        <div className="flex flex-wrap items-center gap-2">
                          <div className="flex min-w-24 max-w-48 items-center gap-1">
                            <span className="min-w-0 break-all font-mono text-xs text-[var(--text-muted)]">
                              {visibleTokens[tok.name]
                                ? tokenSecrets[tok.name] || ""
                                : "••••••••"}
                            </span>
                            <button
                              type="button"
                              className="lk-btn lk-btn-ghost min-h-8 min-w-8 rounded p-1.5"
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
                              className="lk-btn lk-btn-ghost min-h-8 min-w-8 rounded p-1.5"
                              disabled={loadingTokenName === tok.name}
                              aria-label={t("复制令牌")}
                              onClick={() => void handleCopyToken(tok.name)}
                            >
                              <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                            </button>
                          </div>
                          <Button size="sm" disabled={busyTokenAction !== null} onClick={() => void handleRotate(tok)}>
                            <RefreshCw
                              className={`h-3 w-3 ${busyTokenAction?.name === tok.name && busyTokenAction.kind === "rotate" ? "motion-safe:animate-spin" : ""}`}
                              aria-hidden="true"
                            />
                            <span>{t("重新生成令牌")}</span>
                          </Button>
                          <Button
                            size="sm"
                            variant="danger"
                            disabled={busyTokenAction !== null}
                            onClick={() => void handleRevoke(tok)}
                          >
                            {busyTokenAction?.name === tok.name && busyTokenAction.kind === "revoke" ? (
                              <Loader2 className="h-3 w-3 motion-safe:animate-spin" aria-hidden="true" />
                            ) : (
                              <Trash2 className="h-3 w-3" aria-hidden="true" />
                            )}
                            <span>{t("撤销接入")}</span>
                          </Button>
                        </div>
                      </div>
                    </details>
                  </section>
                );
              })}
            </div>
          )}
        </Card>
      )}

      {!loading && liveTokens.length === 0 && pickerContent}
      <details className="lk-details">
        <summary>{t("高级设置 · 令牌与全局指令")}</summary>
        <div className="space-y-4">
          <Card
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
        </div>
      </details>

      <OAuthClientsPanel
        open={oauthOpen}
        onOpenChange={setOauthOpen}
        mcpUrl={publicMcpUrl}
        refreshVersion={oauthRefreshKey}
        onChanged={() => setOauthRefreshKey((v) => v + 1)}
      />

      <Modal
        open={firstCallName !== null}
        onClose={() => setFirstCall(null)}
        title={t("在 Agent 中开始同步")}
        footer={<Button onClick={() => setFirstCall(null)}>{t("完成")}</Button>}
      >
        {firstCallName !== null && <div className="space-y-3">
          <AgentSetupGuide
            key={firstCallName}
            name={firstCallName}
            clientId={appliedResult?.name === firstCallName
              ? appliedResult.client
              : firstCallToken?.client}
          />
          {appliedResult?.name === firstCallName && <>
            {appliedResult.applied.warning && <Banner tone="warn">{tb(appliedResult.applied.warning)}</Banner>}
            {appliedResult.applied.note && <p>{tb(appliedResult.applied.note)}</p>}
            <details className="lk-details">
              <summary>{t("{0} 一键接入结果", clientLabel(appliedResult.client, t))}</summary>
              <div className="space-y-2 break-all text-xs">
                <p>{label("配置文件", "Configuration")} · {appliedResult.applied.config_path}</p>
                {appliedResult.applied.backup_path && <p>{label("备份", "Backup")} · {appliedResult.applied.backup_path}</p>}
                {appliedResult.applied.skill_installed && <p>Skill · {appliedResult.applied.skill_path}</p>}
              </div>
            </details>
          </>}
          {(firstCall?.connection || firstCallToken?.via === "local") && !isSkillOnlyClient(firstCallToken?.client) && <LocalManualSetup
            key={firstCallName}
            connection={firstCall?.connection}
            copyToken={() => void handleCopyToken(firstCallName, false)}
          />}
        </div>}
      </Modal>

      {/* Create Connection & Guided Setup Modal */}
      <Modal
        key={modalResult ? "setup" : "permissions"}
        open={createOpen}
        hideCloseButton={creating || applyingClient !== null}
        onClose={() => {
          if (creating || applyingClient) return;
          setCreateOpen(false);
          setModalResult(null);
        }}
        title={
          modalResult
            ? t("{0} 接入指引与配置", clientLabel(modalResult.client, t))
            : t("{0} 接入权限", clientLabel(client, t))
        }
        maxWidthClass="max-w-3xl"
        footer={
          modalResult ? (
            <Button variant="primary" onClick={() => { setCreateOpen(false); setModalResult(null); }}>
              {t("完成")}
            </Button>
          ) : (
            <>
              <Button onClick={() => setCreateOpen(false)} disabled={creating || applyingClient !== null}>
                {t("取消")}
              </Button>
              <Button
                variant="primary"
                disabled={
                  createConflict || creating ||
                  applyingClient !== null ||
                  (preferredViaMode !== "auto" && (!selectedRoute || loadingRoutes)) ||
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
          <AgentSetupGuide key={modalResult.name} name={modalResult.name} result={modalResult} />
        ) : preferredViaMode === "auto" ? (
          <div className="space-y-4">
            {connectionFields}
            <AgentPermissions
              scopes={scopes}
              managerScopes={effectiveManagerScopes}
              onChange={handleCreateScopesChange}
            />
            {projectSelector}
            {syncFields}
            <div className="space-y-1 text-xs leading-relaxed text-[var(--text-muted)] [overflow-wrap:anywhere]">
              <p>{t("确认后会修改本机客户端 MCP 配置并生成新令牌。")}</p>
              {matchedLocal?.config_path && (
                <p>{t("配置文件：{0}（写入前自动备份原文件，仅添加 locket 条目）", matchedLocal.config_path)}</p>
              )}
            </div>
            <Button size="sm" disabled={applyingClient !== null} onClick={() => {
              if (existingLocal) {
                setCreateOpen(false);
                setFirstCall({ name: existingLocal.name });
                return;
              }
              setVia("");
              setPreferredViaMode("local");
              setInstallSkill(false);
              setRiskConfirmed(false);
            }}>
              {existingLocal
                ? label("查看已有接入的手动 MCP 配置", "View manual MCP setup for this connection")
                : label("改为手动配置 MCP，不写入客户端", "Set up MCP manually without writing to the client")}
            </Button>
            {matchedLocal?.supports_skill && <CheckboxRow
              checked={installSkill}
              onChange={setInstallSkill}
              label={t("同时安装配套 Skill")}
              description={t("向本机客户端目录写入 Locket Skill 使用指引，可随时取消勾选跳过。")}
            />}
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
          {connectionFields}
          <AgentPermissions
            scopes={scopes}
            managerScopes={effectiveManagerScopes}
            onChange={handleCreateScopesChange}
          />
          {projectSelector}
          {syncFields}

          {loadingRoutes ? <SkeletonRows rows={1} cols={1} /> : selectedRoute ? (
            <p className="break-all text-sm">{viaLabel(via, t)} · {selectedRoute.url}</p>
          ) : (
            <Banner tone="warn" actions={<>
              <Button size="sm" onClick={() => { setLoadingRoutes(true); void loadViaOptions(client); }}>{t("重试")}</Button>
              <Button size="sm" onClick={() => {
                resumeCreate.current = true;
                setCreateOpen(false);
                navigateTo("#/console/devices?tab=network&from=agents");
              }}>{t("前往网络管理")}</Button>
            </>}>{t("没有可用的接入地址，请检查网络设置或更换客户端。")}</Banner>
          )}
          {selectedRoute?.warning && <Banner tone="warn">{tb(selectedRoute.warning)}</Banner>}

          {needsRiskConfirm && (
            <Banner tone="warn">
              <CheckboxRow
                checked={riskConfirmed}
                onChange={setRiskConfirmed}
                label={t("我已知晓以上高风险权限或公网/自定义地址接入风险，确认继续创建。")}
              />
            </Banner>
          )}

          {selectedRoute && <div className="space-y-2">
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
                    <span>{t("Agent 接入后通过 get_my_permissions 获取最新权限和同步规则")}</span>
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
          </div>}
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
        hideCloseButton={savingEdit}
        onClose={() => {
          if (!savingEdit) void closeEdit();
        }}
        title={
          editingToken ? `${t("修改接入")} · ${editingToken.display_name || editingToken.name}` : t("修改接入")
        }
        maxWidthClass="max-w-3xl"
        footer={
          <>
            <Button disabled={savingEdit} onClick={() => void closeEdit()}>{t("取消")}</Button>
            <Button
              variant="primary"
              disabled={
                savingEdit ||
                loadingDetail ||
                !(displayDirty || grantsDirty || accessDirty) ||
                editConflict || !editingName.trim() ||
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
              <span className="text-xs font-medium text-[var(--text-muted)]">{label("显示名称", "Display name")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                maxLength={40}
                disabled={!isOwner}
                value={editingName}
                onChange={(e) => setEditingName(e.target.value)}
              />
              {editConflict && <span role="alert" className="block text-xs text-[var(--bad-fg)]">{nameConflictMessage(lang)}</span>}
              <span className="text-xs text-[var(--text-muted)]">
                {label("接入标识", "Connection ID")} · <code>{editingToken?.name}</code>
                {" · "}{isOwner
                  ? label("仅修改显示名称，无需更新 MCP 配置或通知 Agent。", "Changing the display name alone requires no MCP or agent updates.")
                  : label("仅本人可修改显示名称。", "Only the owner can change the display name.")}
              </span>
            </label>

            <AgentPermissions
              scopes={editingScopes}
              managerScopes={effectiveManagerScopes}
              onChange={handleEditScopesChange}
            />

            {editingScopes.some(key => INFO_CATEGORIES.some(cat => key === cat + ":read")) && (
              <CheckboxRow disabled={editingScopes.includes("admin")} checked={editingScopes.includes("admin") || editingScopes.includes("sync:initial")} label={scopeLabel("sync:initial", t)}
                onChange={() => handleEditScopesChange(toggleAgentScope(editingScopes, "sync:initial"))} />
            )}
            <SyncPolicyEditor
              scopes={editingScopes}
              projectLimited={editAccess?.projects != null}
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
                      <option value="hour">{t("暂停 1 小时")}</option>
                      <option value="day">{t("暂停 24 小时")}</option>
                      <option value="manual">{t("无限期暂停")}</option>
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
                {t("可编辑当前语言的提示词。恢复默认模板后，Agent 将通过 get_my_permissions 获取最新策略。")}
              </p>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
