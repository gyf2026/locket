import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowUpRight,
  AudioLines,
  Bot,
  CheckCircle2,
  Clock,
  Fingerprint,
  Mic,
  RefreshCw,
  RotateCw,
  Server,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useViewActive } from "../components/KeepAlive";
import { SetupChecklist } from "../components/SetupChecklist";
import { SkeletonCard } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost, isPermissionDenied } from "../lib/api";
import { fmtTime } from "../lib/format";
import type {
  AccessStatus,
  BackupItem,
  FailedMaterialsResponse,
  HealthAlert,
  HealthResponse,
  OrganizeRetryResponse,
  SettingsResponse,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { useConsole } from "./ConsoleContext";

interface OverviewStats {
  agents: { configured: number; syncs_24h: number };
  transcripts: { segments_24h: number; queued: number; failed: number };
  sources: { configured: number; recording: number };
  voiceprints: { people: number };
}

interface RetryOpState {
  operationId: string;
  state: string;
  replayed?: boolean;
}

export function OverviewView({ live }: { live: LiveStatusState }) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const { announce, isOwner } = useConsole();
  const [retryingAll, setRetryingAll] = useState(false);
  const [latest, setLatest] = useState<BackupItem>();
  const active = useViewActive();

  const [stats, setStats] = useState<OverviewStats | null>(null);
  const [statsFailed, setStatsFailed] = useState(false);

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [healthAlerts, setHealthAlerts] = useState<HealthAlert[]>([]);
  const [healthForbidden, setHealthForbidden] = useState(false);
  const [healthFailed, setHealthFailed] = useState(false);
  const [loadingMoreHealth, setLoadingMoreHealth] = useState(false);
  const [respondingAlertId, setRespondingAlertId] = useState<number | null>(null);

  const [failures, setFailures] = useState<FailedMaterialsResponse | null>(null);
  const [retryOps, setRetryOps] = useState<Record<number, RetryOpState>>({});
  const retryPollRef = useRef<Record<number, number>>({});

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [access, setAccess] = useState<AccessStatus | null>(null);
  const [attempt, setAttempt] = useState(0);

  const loadHealth = useCallback(async (afterCursor?: number, signal?: AbortSignal) => {
    const qs = new URLSearchParams({ limit: "30" });
    if (afterCursor !== undefined) qs.set("after", String(afterCursor));
    const res = await apiGet<HealthResponse>(`/api/admin/health?${qs}`, signal);
    return res;
  }, []);

  const refreshAll = useCallback(async (signal?: AbortSignal) => {
    const [ovRes, hlRes, failRes, setRes, accRes, backups] = await Promise.allSettled([
      apiGet<OverviewStats>("/api/admin/overview", signal),
      loadHealth(undefined, signal),
      apiGet<FailedMaterialsResponse>("/api/admin/organize/failures", signal),
      apiGet<SettingsResponse>("/api/admin/settings", signal),
      apiGet<AccessStatus>("/api/admin/access", signal),
      isOwner ? apiGet<{ items: BackupItem[] }>("/api/admin/backups", signal) : null,
    ]);
    if (signal?.aborted) return;

    setLatest(backups.status === "fulfilled" ? backups.value?.items[0] : undefined);
    if (ovRes.status === "fulfilled") {
      setStats(ovRes.value);
      setStatsFailed(false);
    } else {
      setStatsFailed(true);
    }

    if (hlRes.status === "fulfilled") {
      setHealth(hlRes.value);
      setHealthAlerts(hlRes.value.alerts ?? []);
      setHealthForbidden(false);
      setHealthFailed(false);
    } else if (isPermissionDenied(hlRes.reason)) {
      setHealthForbidden(true);
      setHealthFailed(false);
    } else {
      setHealthFailed(true);
    }

    if (failRes.status === "fulfilled") {
      setFailures(failRes.value);
    }
    if (setRes.status === "fulfilled") {
      setSettings(setRes.value);
    }
    if (accRes.status === "fulfilled") {
      setAccess(accRes.value);
    }
  }, [loadHealth, isOwner]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void refreshAll(controller.signal);
    const interval = window.setInterval(() => {
      void refreshAll(controller.signal);
    }, 15000);
    return () => {
      controller.abort();
      window.clearInterval(interval);
    };
  }, [active, attempt, refreshAll]);

  useEffect(() => {
    const timers = retryPollRef.current;
    return () => {
      for (const timer of Object.values(timers)) {
        window.clearTimeout(timer);
      }
    };
  }, []);

  const handleLoadMoreHealth = async () => {
    if (!health?.more || health.cursor === null || loadingMoreHealth) return;
    setLoadingMoreHealth(true);
    try {
      const next = await loadHealth(health.cursor);
      setHealth(next);
      setHealthAlerts((prev) => {
        const seen = new Set(prev.map((item) => `${item.id}:${item.version}`));
        const appended = (next.alerts ?? []).filter((item) => !seen.has(`${item.id}:${item.version}`));
        return [...prev, ...appended];
      });
    } catch (err) {
      showError(err);
    } finally {
      setLoadingMoreHealth(false);
    }
  };

  const handleRespondAlert = async (alert: HealthAlert, action: "ack" | "snooze") => {
    setRespondingAlertId(alert.id);
    try {
      await apiPost("/api/admin/health/respond", {
        id: alert.id,
        version: alert.version,
        action,
        ...(action === "snooze" ? { seconds: 3600 } : {}),
      });
      const msg = action === "ack" ? t("已标记为已知") : t("已暂缓提醒 1 小时");
      toast(msg);
      announce(msg);
      const next = await loadHealth();
      setHealth(next);
      setHealthAlerts(next.alerts ?? []);
    } catch (err) {
      showError(err);
    } finally {
      setRespondingAlertId(null);
    }
  };

  const pollRetryOperation = useCallback(
    (materialId: number, operationId: string, tries = 0) => {
      if (tries >= 12) return;
      const timer = window.setTimeout(async () => {
        try {
          const res = await apiPost<OrganizeRetryResponse>("/api/admin/organize/retry", {
            operation_id: operationId,
          });
          setRetryOps((prev) => ({
            ...prev,
            [materialId]: { operationId, state: res.state, replayed: res.replayed },
          }));
          if (res.state === "queued" || res.state === "running") {
            pollRetryOperation(materialId, operationId, tries + 1);
          } else {
            void refreshAll();
          }
        } catch {
          // Stop polling on error; user can manually check again
        }
      }, 2000);
      retryPollRef.current[materialId] = timer;
    },
    [refreshAll],
  );

  const handleRetryMaterial = async (materialId: number, version: number) => {
    const existing = retryOps[materialId];
    const operationId =
      existing && (existing.state === "queued" || existing.state === "running")
        ? existing.operationId
        : `web-retry-${materialId}-${version}-${Date.now()}`;
    try {
      const res = await apiPost<OrganizeRetryResponse>(
        "/api/admin/organize/retry",
        existing && (existing.state === "queued" || existing.state === "running")
          ? { operation_id: operationId }
          : { material_id: materialId, version, operation_id: operationId },
      );
      setRetryOps((prev) => ({
        ...prev,
        [materialId]: { operationId: res.operation_id, state: res.state, replayed: res.replayed },
      }));
      toast(
        res.state === "completed"
          ? t("材料重试已完成")
          : res.state === "failed"
            ? t("材料重试失败")
            : t("已加入重试队列"),
      );
      if (res.state === "queued" || res.state === "running") {
        pollRetryOperation(materialId, res.operation_id);
      } else {
        void refreshAll();
      }
    } catch (err) {
      showError(err);
    }
  };

  const handleRetryAllFailures = async () => {
    if (retryingAll) return;
    if (
      !(await confirm({
        title: t("重试全部未忽略的失败材料？"),
        message: t("包含其他页面的失败材料，已忽略的记录不会重试。"),
        confirmLabel: t("重试失败材料"),
      }))
    ) {
      return;
    }
    setRetryingAll(true);
    try {
      const result = await apiPost<{ retried: number }>("/api/admin/context/retry_failed", {});
      toast(t("已重置 {0} 条失败材料为待整理", result.retried));
      await refreshAll();
    } catch (err) {
      showError(err);
    } finally {
      setRetryingAll(false);
    }
  };

  const formatCount = new Intl.NumberFormat(lang === "en" ? "en-US" : "zh-CN");
  const count = (value: number | undefined) => (value === undefined ? "—" : formatCount.format(value));

  const cards = [
    {
      title: "Agent 接入",
      href: "#/console/agents",
      icon: Bot,
      metrics: [
        { label: "外部 Agent", value: stats?.agents.configured },
        { label: "近 24 小时同步次数", value: stats?.agents.syncs_24h, detail: "按已保存的 Agent 同步批次统计" },
      ],
    },
    {
      title: "声音转写",
      href: "#/console/models?tab=asr",
      icon: AudioLines,
      metrics: [
        { label: "近 24 小时转写分段", value: stats?.transcripts.segments_24h, detail: "按录音时间统计已保存的转写" },
        { label: "待转写", value: stats?.transcripts.queued },
        { label: "转写失败", value: stats?.transcripts.failed, alert: Boolean(stats?.transcripts.failed), detail: "尚未重新转写成功的记录" },
      ],
    },
    {
      title: "声音来源",
      href: "#/console/devices",
      icon: Mic,
      metrics: [
        { label: "已配置声音来源", value: stats?.sources.configured },
        { label: "录音中", value: stats?.sources.recording },
      ],
    },
    {
      title: "声纹数量",
      href: "#/console/devices?tab=voice",
      icon: Fingerprint,
      metrics: [{ label: "已录入人数", value: stats?.voiceprints.people }],
    },
  ];

  const activeAlerts = healthAlerts.filter((item) => !item.recovered_at);
  const llmSummary = settings
    ? settings.llm.enabled
      ? `${settings.llm.provider} · ${settings.llm.model || t("未指定模型")}`
      : t("记忆整理已关闭")
    : live.status?.privacy.llm.detail || t("状态未知");
  const asrSummary = settings
    ? settings.asr.provider === "cloud"
      ? `${t("云端转写")} · ${settings.asr.cloud.configured ? settings.asr.cloud.model : t("未配置")}`
      : settings.asr.model
        ? `${t("本地转写")} · ${settings.asr.model}`
        : t("转写模型未配置")
    : live.status?.privacy.asr.detail || t("状态未知");
  const remoteSummary = access
    ? `${access.lan_enabled ? t("局域网已开启") : t("局域网已关闭")} · Tailscale ${access.tailscale.mode === "off" ? t("未开启") : access.tailscale.mode === "serve" ? "Serve" : access.tailscale.mode === "funnel" ? "Funnel" : t("未知")}`
    : t("远程连接状态未知");
  const publicConfigured = Boolean(access && (access.tailscale.mode === "funnel" || access.public_url));
  const pendingSectionHealthy = Boolean(
    health &&
      !healthFailed &&
      !healthForbidden &&
      !activeAlerts.length &&
      !health.storage &&
      !health.materials?.blocked_by &&
      !failures?.failed &&
      !stats?.transcripts.failed &&
      !statsFailed &&
      live.status?.serve.running &&
      stats &&
      settings &&
      (!stats.sources.configured ||
        (settings.asr.provider === "cloud" ? settings.asr.cloud.configured : settings.asr.model)),
  );

  return (
    <div className="space-y-4">
      <SetupChecklist live={live} overview={stats} />
      <Card
        title={
          <span className="flex items-center gap-2">
            <Server className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
            <span>{t("服务运行状态")}</span>
          </span>
        }
      >
        <div className="divide-y divide-[var(--border-hairline)] text-sm">
          <button
            type="button"
            onClick={() => navigateTo("#/console/models")}
            className="flex w-full cursor-pointer items-center justify-between gap-3 py-2.5 text-left hover:text-[var(--accent-fg)]"
          >
            <div>
              <div className="font-medium text-[var(--text-primary)]">{t("模型运行")}</div>
              <div className="text-xs text-[var(--text-muted)]">
                {llmSummary} · {asrSummary}
              </div>
            </div>
            <span className="shrink-0 text-xs font-medium text-[var(--accent-fg)]">{t("查看模型")} →</span>
          </button>

          <button
            type="button"
            onClick={() => navigateTo("#/console/devices?tab=network")}
            className="flex w-full cursor-pointer items-center justify-between gap-3 py-2.5 text-left hover:text-[var(--accent-fg)]"
          >
            <div>
              <div className="flex flex-wrap items-center gap-2 font-medium text-[var(--text-primary)]">
                <span>{t("远程连接")}</span>
                {publicConfigured && <Badge tone="warn">{t("外网可达性未验证")}</Badge>}
              </div>
              <div className="text-xs text-[var(--text-muted)]">{remoteSummary}</div>
            </div>
            <span className="shrink-0 text-xs font-medium text-[var(--accent-fg)]">
              {publicConfigured ? t("立即验证") : t("管理网络")} →
            </span>
          </button>

          <button
            type="button"
            onClick={() => navigateTo("#/console/system?tab=recovery")}
            className="flex w-full cursor-pointer items-center justify-between gap-3 py-2.5 text-left hover:text-[var(--accent-fg)]"
          >
            <div>
              <div className="font-medium text-[var(--text-primary)]">
                {live.status?.serve.running
                  ? t("服务运行中 · v{0}", live.status.serve.version)
                  : live.status ? t("服务未运行") : t("服务状态未知")}
              </div>
              <div className="text-xs text-[var(--text-muted)]">
                {health?.backup_at
                  ? `${t("最近自动快照")} ${fmtTime(health.backup_at, lang)}`
                  : t("暂无自动快照时间")}
                {latest && <div>{t("最新备份")} · {latest.kind === "migration" ? t("升级前备份") : latest.kind === "auto" ? t("自动快照") : t("手动备份")} · {fmtTime(latest.modified_at, lang)}</div>}
              </div>
            </div>
            <span className="shrink-0 text-xs font-medium text-[var(--accent-fg)]">{t("备份与回收站")} →</span>
          </button>
        </div>
      </Card>
      {pendingSectionHealthy ? (
        <div className="flex items-center gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/55 px-3.5 py-2.5 text-sm">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-[var(--ok-fg)]" aria-hidden="true" />
          <span className="font-medium text-[var(--text-primary)]">{t("待处理事项")}</span>
          <span className="text-[var(--text-muted)]">· {t("暂无待处理提醒")}</span>
        </div>
      ) : (
        <h2 className="text-base font-semibold">{t("待处理事项")}</h2>
      )}
      {(live.status && !live.status.serve.running || Boolean(stats?.transcripts.failed)) && (
        <div className="flex flex-wrap items-center gap-2">
          {live.status && !live.status.serve.running && <Button onClick={() => navigateTo("#/console/system?tab=maintenance")}>{t("系统维护")} →</Button>}
          {!!stats?.transcripts.failed && <Button onClick={() => navigateTo("#/journal/timeline?section=transcript&failures=1")}>{t("转写失败")} · {stats.transcripts.failed} →</Button>}
        </div>
      )}
      {stats && stats.sources.configured > 0 && settings && (settings.asr.provider === "cloud" ? !settings.asr.cloud.configured : !settings.asr.model) && (
        <Banner tone="warn" actions={<Button onClick={() => navigateTo("#/console/models?tab=asr")}>{t("语音转写设置")} →</Button>}>
          {t("已接入声音来源，尚未配置转写模型。")}
        </Banner>
      )}
      {statsFailed && (
        <Banner
          tone={stats ? "warn" : "bad"}
          actions={
            <Button
              size="sm"
              onClick={() => {
                setStatsFailed(false);
                setAttempt((current) => current + 1);
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("重试")}</span>
            </Button>
          }
        >
          {t(stats ? "概览暂时无法刷新，显示上次获取的数据。" : "暂时无法读取概览统计。")}
        </Banner>
      )}

      {health?.storage && <Banner tone="bad">{health.storage}</Banner>}

      {health?.materials?.blocked_by === "organizer_model" && (
        <Banner
          tone="warn"
          actions={
            <Button size="sm" onClick={() => navigateTo("#/console/models?tab=organize")}>
              <span>{t("检查整理模型")}</span>
            </Button>
          }
        >
          {t("有 {0} 条待整理材料等待推理模型就绪。", health.materials.waiting)}
        </Banner>
      )}

      {healthFailed && (
        <Banner
          tone="warn"
          actions={
            <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("重试")}</span>
            </Button>
          }
        >
          {t("暂时无法读取系统健康告警。")}
        </Banner>
      )}

      {!healthForbidden && activeAlerts.length > 0 && (
        <Card
          title={
            <span className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 text-[var(--warn-fg)]" aria-hidden="true" />
              <span>{t("活动系统告警")}</span>
              <Badge tone="warn">{activeAlerts.length}</Badge>
            </span>
          }
          subtitle={t("标记已知或暂缓提醒只控制通知节奏，不代表故障已经恢复。")}
        >
          <div className="space-y-2.5">
            {activeAlerts.map((alert) => {
              const busy = respondingAlertId === alert.id;
              return (
                <div
                  key={`${alert.id}:${alert.version}`}
                  className="flex flex-wrap items-start justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3"
                >
                  <div className="min-w-0 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Badge tone={alert.level >= 2 ? "bad" : "warn"}>
                        {alert.level >= 2 ? t("严重") : t("注意")}
                      </Badge>
                      <span className="font-mono text-xs font-semibold text-[var(--text-primary)]">
                        {alert.code}
                      </span>
                      {alert.action && (
                        <Badge tone="neutral">
                          {alert.action === "ack" ? t("已知（未恢复）") : t("已暂缓提醒")}
                        </Badge>
                      )}
                      <span className="text-xs text-[var(--text-muted)]">
                        · {t("最近更新")} {fmtTime(new Date(alert.last_at * 1000).toISOString(), lang)}
                      </span>
                    </div>
                    <p className="m-0 text-sm text-[var(--text-primary)]">{alert.impact}</p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button
                      size="sm"
                      disabled={busy}
                      onClick={() => void handleRespondAlert(alert, "ack")}
                    >
                      <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("已知")}</span>
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => void handleRespondAlert(alert, "snooze")}
                    >
                      <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("暂缓 1 小时")}</span>
                    </Button>
                  </div>
                </div>
              );
            })}
            {health?.more && (
              <div>
                <Button size="sm" disabled={loadingMoreHealth} onClick={() => void handleLoadMoreHealth()}>
                  <span>{loadingMoreHealth ? t("加载中…") : t("加载更多告警")}</span>
                </Button>
              </div>
            )}
          </div>
        </Card>
      )}

      {healthForbidden && (
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {t("当前接入无权查看完整系统健康详情，仅展示有权读取的指标。")}
        </p>
      )}

      <Card title={t("接入设备状态")} actions={<Button size="sm" onClick={() => navigateTo("#/console/devices?tab=add")}>{t("添加设备")}</Button>}>
        {live.status?.sources?.length ? (
          <div className="divide-y divide-[var(--border-hairline)]">
            {live.status.sources.map((source) => {
              const badgeTone = source.paused
                ? "warn"
                : !source.online || source.muted || source.mode === "mic_off"
                  ? "neutral"
                  : "ok";
              const badgeText = source.paused
                ? t("服务端已暂停接收")
                : !source.online
                  ? t("无实时连接")
                  : source.muted || source.mode === "mic_off"
                    ? t("麦克风已关闭")
                    : source.mode === "listening"
                      ? t("正在收音")
                      : t("已连接");
              return (
                <button
                  key={source.name}
                  type="button"
                  onClick={() => navigateTo(source.kind === "mic" ? "#/console/devices?tab=capture" : "#/console/devices")}
                  className="flex w-full cursor-pointer flex-wrap items-center justify-between gap-2 py-2.5 text-sm transition-colors hover:text-[var(--accent-fg)] first:pt-0 last:pb-0"
                >
                  <span className="break-all font-medium">{source.kind === "mic" ? t("服务端麦克风") : source.name}</span>
                  <Badge tone={badgeTone}>{badgeText}</Badge>
                </button>
              );
            })}
          </div>
        ) : (
          <span className="text-sm text-[var(--text-muted)]">{t("当前没有活跃输入源")}</span>
        )}
      </Card>
      <h2 className="text-base font-semibold">{t("最近运行情况")}</h2>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {!stats && !statsFailed
          ? Array.from({ length: 4 }, (_, index) => <SkeletonCard key={index} lines={2} />)
          : cards.map(({ title, href, icon: Icon, metrics }) => (
              <a
                key={title}
                href={href}
                className="lk-card group flex flex-col gap-4 p-4 text-[var(--text-primary)] no-underline transition-colors hover:border-[var(--accent)] focus-visible:outline-2 focus-visible:outline-[var(--accent)] sm:p-5"
              >
                <div className="flex items-center justify-between gap-3">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-[var(--accent-soft)] text-[var(--accent-fg)]">
                      <Icon className="h-4 w-4" aria-hidden="true" />
                    </span>
                    <h3 className="m-0 text-base font-semibold">{t(title)}</h3>
                  </div>
                  <ArrowUpRight
                    className="h-4 w-4 shrink-0 text-[var(--text-muted)] group-hover:text-[var(--accent-fg)]"
                    aria-hidden="true"
                  />
                </div>
                <dl className="m-0 grid grid-cols-1 gap-2 sm:min-h-24">
                  {metrics.map(({ label, value, alert, detail }) => (
                    <div
                      key={label}
                      title={detail ? t(detail) : undefined}
                      className="flex items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-2"
                    >
                      <dt className="text-sm text-[var(--text-muted)]">{t(label)}</dt>
                      <dd className={`m-0 shrink-0 font-semibold tabular-nums ${alert ? "text-[var(--bad-fg)]" : ""}`}>
                        {count(value)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </a>
            ))}
      </div>

      {failures && (failures.failed > 0 || failures.failed_samples.length > 0) && (
        <Card
          title={t("待重试材料")}
          subtitle={t("失败材料保留原始内容，按版本与操作编号幂等重试。")}
          actions={
            failures.failed > 0 ? (
              <Button
                size="sm"
                variant="primary"
                disabled={retryingAll}
                onClick={() => void handleRetryAllFailures()}
              >
                <RotateCw className={`h-3.5 w-3.5 ${retryingAll ? "animate-spin" : ""}`} aria-hidden="true" />
                <span>{t("批量重试全部（{0}）", failures.failed)}</span>
              </Button>
            ) : undefined
          }
        >
          <div className="space-y-2">
            {failures.failed_samples.map((sample) => {
              const op = retryOps[sample.id];
              const busy = op?.state === "queued" || op?.state === "running";
              return (
                <div
                  key={sample.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm"
                >
                  <div className="min-w-0 flex-1">
                    <span className="font-mono text-xs font-medium">#{sample.id}</span>{" "}
                    <span className="text-xs text-[var(--text-muted)]">
                      · {sample.source_type} · {sample.occurred_at ? fmtTime(sample.occurred_at, lang) : t("时间未知")}
                    </span>
                    {op && (
                      <span className="ml-2 text-xs text-[var(--accent-fg)]">
                        {op.state === "queued"
                          ? t("已排队")
                          : op.state === "running"
                            ? t("处理中")
                            : op.state === "completed"
                              ? t("已完成")
                              : op.state === "failed"
                                ? t("重试失败")
                                : op.state}
                      </span>
                    )}
                  </div>
                  <Button
                    size="sm"
                    disabled={op?.state === "completed"}
                    onClick={() => void handleRetryMaterial(sample.id, sample.version)}
                  >
                    <RotateCw className={`h-3.5 w-3.5 ${busy ? "animate-spin" : ""}`} aria-hidden="true" />
                    <span>{busy ? t("查询进度") : t("重试整理")}</span>
                  </Button>
                </div>
              );
            })}
          </div>
        </Card>
      )}


    </div>
  );
}
