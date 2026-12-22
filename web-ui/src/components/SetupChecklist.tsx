import { useEffect, useState } from "react";
import { AlertCircle, ArrowRight, CheckCircle2, ChevronDown, ChevronUp, Circle } from "lucide-react";
import { useI18n } from "../i18n";
import { apiGetSilent } from "../lib/api";
import { goals, type SetupGoal, type TaskCheck, taskEvidence, buildSetupSteps, summarizeSetup, type OverviewMetrics } from "../lib/setupModel";
import { isAgentCredential } from "../console/agentDefaults";
import type { TokenInfo, FeatureState } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { Badge } from "./Badge";
import { Button } from "./Button";
import { Card } from "./Card";
import { useViewActive } from "./KeepAlive";

const HIDDEN_KEY = "locket-setup-checklist-hidden";

function readHidden(): boolean {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "1";
  } catch {
    return false;
  }
}

export function SetupChecklist({
  live,
  overview: overviewProp,
  onOpenQuickNote,
}: {
  live: LiveStatusState;
  overview?: OverviewMetrics | null;
  onOpenQuickNote?: () => void;
}) {
  const { t } = useI18n();
  const active = useViewActive();
  const [goal, setGoal] = useState<SetupGoal>(() => {
    try {
      const saved = localStorage.getItem("locket-setup-goal");
      if (saved && Object.hasOwn(goals, saved)) return saved as SetupGoal;
    } catch { /* Storage is optional. */ }
    return "auto";
  });
  const [check, setCheck] = useState<TaskCheck>("idle");
  async function verifyTasks() {
    setCheck("checking");
    try {
      const { items } = await apiGetSilent<{ items: TokenInfo[] }>("/api/admin/tokens");
      let found = false;
      for (const token of items.filter(isAgentCredential)) {
        if (!["read", "write"].every(key => token.scopes.includes(key) || token.scopes.includes("commitments:" + key))) continue;
        const detail = await apiGetSilent<{ verification: { active: boolean; capabilities: string[] } }>(
          "/api/admin/connections/detail?" + new URLSearchParams({ name: token.name }), AbortSignal.timeout(10000));
        const v = detail.verification;
        if (taskEvidence(v.active, v.capabilities)) {
          setCheck("verified");
          return;
        }
        found ||= v.active;
      }
      setCheck(found ? "pending" : "missing");
    } catch { setCheck("error"); }
  }
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [overviewState, setOverviewState] = useState<OverviewMetrics | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [expanded, setExpanded] = useState<boolean | null>(null);
  const [hiddenWhenReady, setHiddenWhenReady] = useState<boolean>(readHidden);

  const hasOverviewProp = overviewProp !== undefined;

  useEffect(() => {
    if (!active) return;
    setCheck("idle");
    try {
      const saved = localStorage.getItem("locket-setup-goal");
      if (saved && Object.hasOwn(goals, saved)) setGoal(saved as SetupGoal);
    } catch { /* Keep the in-memory choice. */ }
    const controller = new AbortController();
    void (async () => {
      const [featRes, ovRes] = await Promise.allSettled([
        apiGetSilent<FeatureState>("/api/admin/features", controller.signal),
        hasOverviewProp ? Promise.resolve(null) : apiGetSilent<OverviewMetrics>("/api/admin/overview", controller.signal),
      ]);
      if (controller.signal.aborted) return;
      if (featRes.status === "fulfilled") setFeatures(featRes.value);
      if (!hasOverviewProp && ovRes.status === "fulfilled" && ovRes.value) {
        setOverviewState(ovRes.value);
      }
      setLoaded(true);
    })();
    return () => controller.abort();
  }, [active, hasOverviewProp]);

  const overview = hasOverviewProp ? overviewProp : overviewState;
  if (!loaded || !live.status) return null;

  const steps = buildSetupSteps({ goal, check, status: live.status, features, overview: overview ?? null });
  const summary = summarizeSetup(steps);

  if (summary.ready && hiddenWhenReady) return null;

  const isExpanded = expanded ?? !summary.ready;

  const hideWhenReady = () => {
    setHiddenWhenReady(true);
    try {
      localStorage.setItem(HIDDEN_KEY, "1");
    } catch {
      // Ignore storage errors.
    }
  };

  if (summary.ready && !isExpanded) {
    return (
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/55 px-3.5 py-2 text-sm">
        <span className="inline-flex min-w-0 items-center gap-2 font-medium text-[var(--text-primary)]">
          <CheckCircle2 className="h-4 w-4 shrink-0 text-[var(--ok-fg)]" aria-hidden="true" />
          <span className="truncate">{t("配置已就绪 · 已完成 {0}/{1}", summary.completed, summary.total)}</span>
        </span>
        <div className="flex shrink-0 items-center gap-1">
          <Button size="sm" variant="ghost" onClick={() => setExpanded(true)}>
            <span>{t("展开")}</span>
            <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
          <Button size="sm" variant="ghost" onClick={hideWhenReady}>
            {t("隐藏")}
          </Button>
        </div>
      </div>
    );
  }

  return (
    <Card
      title={
        <span className="flex flex-wrap items-center gap-2">
          <span>{t("开始使用")}</span>
          <Badge tone={summary.ready ? "ok" : "accent"}>
            {t("已完成 {0}/{1}", summary.completed, summary.total)}
          </Badge>
        </span>
      }
      subtitle={summary.ready ? t("基础配置已完成，可以随时回顾或调整。") : t("按你的使用场景完成以下步骤，即可顺畅运行 Locket。")}
      actions={
        <div className="flex items-center gap-1">
          <Button
            size="sm"
            variant="ghost"
            onClick={() => setExpanded(!isExpanded)}
            aria-expanded={isExpanded}
          >
            <span>{t(isExpanded ? "收起" : "展开")}</span>
            {isExpanded ? (
              <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
            )}
          </Button>
          {summary.ready && (
            <Button size="sm" variant="ghost" onClick={hideWhenReady}>
              {t("隐藏")}
            </Button>
          )}
        </div>
      }
    >
      {isExpanded && (
        <div>
          <label className="flex flex-wrap items-center gap-2 text-sm">
            {t("我想先体验")}
            <select className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-2 py-1.5"
              value={goal} onChange={event => {
                const next = event.target.value as SetupGoal;
                setGoal(next);
                setCheck("idle");
                setExpanded(true);
                try { localStorage.setItem("locket-setup-goal", next); } catch { /* Optional. */ }
              }}>
              {Object.entries(goals).map(([key, title]) => <option key={key} value={key}>{t(title)}</option>)}
            </select>
          </label>
          {goal === "tasks" && check !== "idle" && <p role="status" className="mt-2 text-sm">
            {t(({ checking: "正在检查…", pending: "尚未查到同一接入的两项成功调用，请重连助手并重试。",
              missing: "未找到可读写待办的有效接入，请检查授权。", error: "检查失败，请确认服务和管理权限后重试。",
              verified: "已验证待办创建和查询调用" })[check])}
          </p>}
        <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
          {steps.map((step) => {
            const Icon = step.done ? CheckCircle2 : step.attention ? AlertCircle : Circle;
            const iconClass = step.done
              ? "text-[var(--ok-fg)]"
              : step.attention
                ? "text-[var(--warn-fg)]"
                : "text-[var(--text-muted)]";
            return (
              <li key={step.id} className="flex flex-wrap items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0">
                <div className="flex min-w-0 flex-1 items-start gap-2.5">
                  <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${iconClass}`} aria-hidden="true" />
                  <div className="min-w-0 flex-1">
                    <div
                      className={`text-sm font-medium ${
                        step.done ? "text-[var(--text-muted)] line-through decoration-[var(--border-strong)]" : "text-[var(--text-primary)]"
                      }`}
                    >
                      {t(step.title)}
                    </div>
                    <p className="m-0 mt-0.5 text-xs text-[var(--text-muted)]">{t(step.why)}</p>
                  </div>
                </div>
                {(!step.done || goal !== "auto" || ["scenes", "asr", "llm"].includes(step.id)) && (
                  <Button
                    size="sm"
                    variant={step.done ? "ghost" : step.attention ? "primary" : "default"}
                    disabled={step.action === "verify" && check === "checking"}
                    onClick={() => {
                      if (step.action === "verify") {
                        if (step.done) navigateTo("#/journal/todos");
                        else void verifyTasks();
                      } else if (step.action === "quick-note" && onOpenQuickNote) {
                        onOpenQuickNote();
                      } else if (step.hash) {
                        navigateTo(step.hash);
                      }
                    }}
                  >
                    <span>{t(step.done && step.action === "verify" ? "查看待办" : step.done && goal === "auto" ? "查看设置" : step.actionLabel)}</span>
                    <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
        </div>
      )}
    </Card>
  );
}
