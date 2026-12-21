import { Squirrel } from "../components/Squirrel";
import { disabledAfterSceneChange, recommendations, switchChanges } from "./componentSwitches";
import { lazy, Suspense, useCallback, useEffect, useRef, useState } from "react";
import { Download, Loader2, Play, RefreshCw, Search, Square } from "lucide-react";
import { LocketLogo } from "../components/LocketLogo";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { ChunkErrorBoundary } from "../components/ChunkErrorBoundary";
import { useConfirm } from "../components/ConfirmDialog";
import { KeepAlive, useViewActive } from "../components/KeepAlive";
import { SkeletonCard } from "../components/Skeleton";
import { Switch } from "../components/Switch";
import { useToast } from "../components/Toast";
import { UnderlineTabs } from "../components/UnderlineTabs";
import { useI18n } from "../i18n";
import { apiGet, apiPost, isVersionConflict } from "../lib/api";
import { parseNumber, splitTags } from "../lib/format";
import { CONSOLE_TABS } from "../lib/nav";
import type {
  FeaturePrepareJob,
  FeaturePreparePlan,
  FeatureState,
  InsightsResponse,
  RouteInfo,
  SearchSettings,
  SettingsResponse,
} from "../lib/types";
import { fmtTime } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { useConsole } from "./ConsoleContext";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { ContextRulesEditor } from "./ContextRulesEditor";
import {
  buildFallbackPayload,
  CURRENT_ENDPOINT_ID,
  FallbackConfigSection,
  initFallbackDraft,
  isLikelyLocalUrl,
  resolveFallbackDraft,
  type CurrentEndpointOption,
  type FallbackDraft,
} from "./FallbackConfigSection";
import { LlmConfigForm } from "./LlmConfigForm";
import { MemoryRulesEditor } from "./MemoryRulesEditor";
import { modeBadge, useConsoleAction } from "./consoleHelpers";

const CaptureView = lazy(() => import("./CaptureView").then((m) => ({ default: m.CaptureView })));

type ModelsTab = "scenes" | "organize" | "media" | "asr";
type ComponentFilter = "all" | "selected" | "unselected";

export interface ModelsViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  active: boolean;
}

const VALID_TABS = new Set<string>(["scenes", "organize", "media", "asr"]);

function toggleItem(items: string[], key: string): string[] {
  return items.includes(key) ? items.filter((item) => item !== key) : [...items, key];
}

export function ModelsView({ route, live, active }: ModelsViewProps) {
  const { t } = useI18n();
  const rawTab = route.params.get("tab") ?? "scenes";
  const activeTab: ModelsTab = VALID_TABS.has(rawTab) ? (rawTab as ModelsTab) : "scenes";

  return (
    <div className="space-y-4">
      <UnderlineTabs<ModelsTab>
        value={activeTab}
        ariaLabel={t("模型设置")}
        onChange={(tab) => navigateTo(`#/console/models?tab=${tab}`)}
        options={CONSOLE_TABS.models.map((tab) => ({ value: tab.tab as ModelsTab, label: t(tab.label) }))}
      />

      <KeepAlive active={active && activeTab === "scenes"}>
        <ScenesPanel live={live} active={active && activeTab === "scenes"} />
      </KeepAlive>
      <KeepAlive active={active && activeTab === "organize"}>
        <OrganizePanel live={live} active={active && activeTab === "organize"} />
      </KeepAlive>
      <KeepAlive active={active && activeTab === "media"}>
        <MediaPanel live={live} active={active && activeTab === "media"} />
      </KeepAlive>
      <KeepAlive active={active && activeTab === "asr"}>
        <ChunkErrorBoundary resetKey={activeTab}>
          <Suspense fallback={<SkeletonCard lines={4} />}>
            <CaptureView section="asr" live={live} visible={active && activeTab === "asr"} />
          </Suspense>
        </ChunkErrorBoundary>
      </KeepAlive>
    </div>
  );
}

const COMPONENT_LINKS: Record<string, string> = {
  transcription: "#/console/models?tab=asr",
  mic: "#/console/devices?tab=capture",
  devices: "#/console/devices",
  voiceprint: "#/console/devices?tab=voice",
  images: "#/console/sources",
  semantic: "#/console/models?tab=media",
  tts: "#/console/devices?tab=playback",
  insights: "#/console/models?tab=organize",
};

function ScenesPanel({ live, active }: { live: LiveStatusState; active: boolean }) {
  const { t } = useI18n();
  const { isOwner } = useConsole();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);

  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState<ComponentFilter>("all");

  const [draft, setDraft] = useState<string[] | null>(null);
  const [autoApply, setAutoApply] = useState(false);
  const [manualSteps, setManualSteps] = useState<{ agents: { configured: number }; sources: { configured: number }; voiceprints: { people: number } } | null>(null);
  const [containerHelp, setContainerHelp] = useState("");
  const [prepJob, setPrepJob] = useState<FeaturePrepareJob | null>(null);
  const [progressError, setProgressError] = useState(false);
  const [prepBusy, setPrepBusy] = useState(false);

  const loadFeatures = useCallback(async () => {
    if (!isOwner) {
      setLoading(false);
      setLoadFailed(false);
      return;
    }
    setLoading(true);
    try {
      const [next, overview] = await Promise.all([
        apiGet<FeatureState>("/api/admin/features"),
        apiGet<NonNullable<typeof manualSteps>>("/api/admin/overview").catch(() => null),
      ]);
      setManualSteps(overview);
      setFeatures(next);
      if (next.preparation?.operation_id) {
        setPrepJob(next.preparation);
      }
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, [isOwner]);

  useEffect(() => {
    if (!active) return;
    void loadFeatures();
  }, [active, loadFeatures]);

  const jobActive =
    prepJob?.state === "queued" || prepJob?.state === "preparing" || prepJob?.state === "applying";

  const refreshLiveNow = live.refreshNow;

  useEffect(() => {
    if (!active || !isOwner || !jobActive || !prepJob?.operation_id) return;
    const opId = prepJob.operation_id;
    const timer = window.setInterval(async () => {
      try {
        const res = await apiPost<FeaturePrepareJob>("/api/admin/features/prepare", {
          action: "status",
          operation_id: opId,
        });
        setProgressError(false);
        setPrepJob(res);
        if (res.state !== "queued" && res.state !== "preparing" && res.state !== "applying") {
          void loadFeatures();
          void refreshLiveNow();
        }
      } catch {
        setProgressError(true);
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [active, isOwner, jobActive, prepJob?.operation_id, loadFeatures, refreshLiveNow]);

  useEffect(() => {
    if (!active || features?.components.voiceprint?.model_state !== "downloading") return;
    const timer = window.setInterval(() => {
      void apiGet<FeatureState>("/api/admin/features").then(setFeatures).catch(() => {});
    }, 2000);
    return () => window.clearInterval(timer);
  }, [active, features?.components.voiceprint?.model_state]);

  const saveFeatures = async (update: Partial<FeatureState>, msg?: string) => {
    setSaving(true);
    try {
      const next = await act(() => apiPost<FeatureState>("/api/admin/features", update), msg);
      if (next) {
        setFeatures(next);
        if (update.scenes) setDraft(null);
      }
    } finally {
      setSaving(false);
    }
  };

  const handleCoreOnly = async () => {
    if (!features) return;
    const currentlySelected = Object.entries(features.components)
      .filter(([, c]) => c.selected)
      .map(([k]) => names[k] ?? k);
    const ok = await confirm({
      title: t("仅保留核心"),
      message:
        currentlySelected.length > 0
          ? t("将停用以下已选组件并关闭终端播报：{0}。已有记忆和授权不受影响。", currentlySelected.join(t("、")))
          : t("仅保留跨 Agent 协作核心能力，关闭附加组件与播报终端？"),
      confirmLabel: t("确认仅保留核心"),
      danger: true,
    });
    if (!ok) return;
    await saveFeatures({ scenes: ["agent"], enabled: [], disabled: [], narrators: [] }, t("已切换为仅保留核心"));
  };

  const updateBusy = live.status?.update?.state === "running" || live.status?.update?.state === "restarting";
  const prepareScenes = useCallback(async (scenes: string[], enabled?: string[], disabled?: string[]) => {
    if (!features) return;
    setAutoApply(false);
    setPrepBusy(true);
    setContainerHelp("");
    const args = {
      scenes, enabled, recommended: true,
      disabled: disabled ?? disabledAfterSceneChange(features, scenes),
    };
    try {
      const plan = await apiPost<FeaturePreparePlan>("/api/admin/features/prepare", { ...args, action: "preview" });
      if (features.settings_version && plan.settings_version !== features.settings_version) {
        await loadFeatures();
        toast(t("配置已变化，请核对场景后重试。"));
        return;
      }
      if (plan.docker && plan.extras.length) {
        setContainerHelp(plan.instructions || t("缺少运行库"));
        return;
      }
      const job = await apiPost<FeaturePrepareJob>("/api/admin/features/prepare", {
        ...args, action: "start", version: plan.version,
      });
      setPrepJob(job);
      setDraft(null);
      if (job.state === "completed") await loadFeatures();
    } catch (err) {
      showError(err);
      if (isVersionConflict(err)) await loadFeatures();
    } finally {
      setPrepBusy(false);
    }
  }, [features, loadFeatures, showError, toast, t]);

  // Coalesce adjacent clicks. Only user changes arm the timer, never loading or polling.
  useEffect(() => {
    if (!autoApply || !draft || prepBusy || jobActive || updateBusy || loading || saving) return;
    const timer = window.setTimeout(() => void prepareScenes(draft), 1100);
    return () => window.clearTimeout(timer);
  }, [autoApply, draft, prepBusy, jobActive, updateBusy, loading, saving, prepareScenes]);

  const handleCancelPrep = async () => {
    if (!prepJob?.operation_id) return;
    setPrepBusy(true);
    try {
      const job = await apiPost<FeaturePrepareJob>("/api/admin/features/prepare", {
        action: "cancel",
        operation_id: prepJob.operation_id,
      });
      setPrepJob(job);
      toast(t("已发送取消请求，等待当前步骤结束"));
    } catch (err) {
      showError(err);
    } finally {
      setPrepBusy(false);
    }
  };

  if (!isOwner) {
    return (
      <Banner tone="info">
        {t("场景选择与运行依赖准备仅限本人查看和修改。模型配置与任务状态可在其他页签查看。")}
      </Banner>
    );
  }
  if (loadFailed) return <ConsoleLoadError retry={loadFeatures} loading={loading} />;
  if (!features) return <SkeletonCard lines={4} />;

  const scenes: Record<string, string> = {
    agent: t("跨 Agent 协作"),
    meetings: t("会议转写"),
    library: t("图片目录索引"),
    conversation: t("设备语音接入"),
    companion: t("日常跟进"),
  };
  const applied = (jobActive && prepJob?.args?.scenes) || features.scenes;
  const choices = draft ?? applied;
  const sceneHints: Record<string, [string, string, string]> = {
    agent: ["🤝", t("让不同助手接着聊"), "#/console/agents"],
    meetings: ["🎙️", t("把会议录音变成文字"), "#/console/models?tab=asr"],
    library: ["🖼️", t("从相册里找回线索"), "#/console/sources"],
    conversation: ["🎧", t("接入手机或随身录音设备"), "#/console/devices?tab=add"],
    companion: ["🌱", t("整理记忆，跟进待办"), "#/console/models?tab=organize"],
  };
  const names: Record<string, string> = {
    transcription: t("语音转写"),
    mic: t("服务端麦克风"),
    devices: t("设备语音接入"),
    voiceprint: t("声纹识别"),
    images: t("图片目录索引"),
    semantic: t("语义检索"),
    insights: t("主动洞察"),
    tts: t("语音讲述"),
  };
  const stateLabels: Record<string, { label: string; tone: BadgeTone }> = {
    off: { label: t("未启用"), tone: "neutral" },
    missing_runtime: { label: t("缺少运行库"), tone: "warn" },
    unconfigured: { label: t("缺配置"), tone: "warn" },
    standby: { label: t("待命"), tone: "neutral" },
    running: { label: t("运行中"), tone: "ok" },
    degraded: { label: t("降级"), tone: "warn" },
    error: { label: t("故障"), tone: "bad" },
  };
  const reasonLabels: Record<string, string> = {
    core: t("核心功能"),
    channel: t("由播报终端决定"),
    search: t("由检索设置决定"),
  };
  const suggested = recommendations(features, features.scenes);
  const changeComponent = async (key: string, on: boolean) => {
    const { enabled, disabled, dependents } = switchChanges(features, key, on);
    if (dependents.length && !await confirm({
      title: t("关闭{0}", names[key]),
      message: t("以下功能也会一起关闭：{0}。", dependents.map(id => names[id] ?? id).join(t("、"))),
      confirmLabel: t("一起关闭"),
      danger: true,
    })) return;
    if (on) await prepareScenes(features.scenes, enabled, disabled);
    else await saveFeatures({ enabled, disabled });
  };

  const allComponents = Object.entries(features.components);
  const steps: Array<[string, string]> = [];
  if (choices.includes("agent") && manualSteps && !manualSteps.agents.configured) steps.push([t("接入 Agent"), sceneHints.agent[2]]);
  if (features.components.devices?.selected && manualSteps && !manualSteps.sources.configured) steps.push([t("添加设备"), sceneHints.conversation[2]]);
  if (choices.some(id => id === "companion" || id === "agent") && !features.routes.organize?.configured) steps.push([t("配置整理模型"), sceneHints.companion[2]]);
  if (features.components.images?.selected && !features.components.images.configured) steps.push([t("添加资料目录"), COMPONENT_LINKS.images]);
  const problems = allComponents.filter(([key, c]) => c.selected && c.model_state !== "downloading" &&
    !["running", "standby"].includes(c.state ?? "") && !(key === "images" && c.state === "unconfigured"));
  const automatic = new Set(problems.filter(([key, c]) =>
    c.state === "missing_runtime" || (c.state === "unconfigured" &&
      ["semantic", "transcription", "voiceprint"].includes(key) && c.model_state !== "local_missing")
  ).map(([key]) => key));
  const modelLabel = (id: string) => {
    if (id === "speaker") return t("声纹识别");
    if (id === "semantic") return t("语义检索");
    const labels: Record<string, string> = {
      "sensevoice-small-int8": "SenseVoice Small",
      "paraformer-zh-int8": "Paraformer-zh-int8",
      "funasr-nano-int8": "FunASR-Nano-int8",
      "fire-red-asr-large-zh-en-int8": "FireRedASR-Large-int8",
    };
    return labels[id] ?? ("Whisper " + id);
  };
  const visibleComponents = allComponents.filter(([, comp]) => {
    if (filter === "selected") return comp.selected;
    if (filter === "unselected") return !comp.selected;
    return true;
  });

  const canCancel = prepJob?.state === "queued" || prepJob?.state === "preparing";
  const canResume = prepJob && ["interrupted", "cancelled", "failed"].includes(prepJob.state ?? "")
    && (prepJob.applied_version ?? prepJob.settings_version) === features.settings_version;

  return (
    <div className="space-y-4">
      <Card
        title={<span className="flex items-center gap-2"><span className="lk-brand"><LocketLogo className="h-10 w-10" /><Squirrel pose="work" /></span>{t("想让小松鼠帮你做什么？")}</span>}
        subtitle={t("可多选，选好后自动保存并安装缺少的运行库和推荐模型。首次准备可能下载数百 MB。不会自动录音、共享资料或开通云服务。")}
        actions={<Button size="sm" variant="ghost" disabled={saving || prepBusy || jobActive || updateBusy || !!draft} onClick={() => void handleCoreOnly()}>{t("仅保留核心")}</Button>}
      >
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {Object.entries(scenes).map(([id, label]) => {
            const selected = choices.includes(id);
            const [icon, hint] = sceneHints[id];
            return (
              <button key={id} type="button" disabled={saving || prepBusy || jobActive || updateBusy}
                aria-pressed={selected}
                className={`cursor-pointer rounded-xl border p-3 text-left transition-colors hover:border-[var(--accent)] disabled:opacity-60 ${selected ? "border-[var(--accent)] bg-[var(--accent-soft)]" : "border-[var(--border-hairline)]"}`}
                onClick={() => {
                  const next = toggleItem(choices.filter(key => key !== "auto"), id);
                  const changed = next.length !== applied.length || next.some(k => !applied.includes(k));
                  setDraft(changed ? next : null);
                  setAutoApply(changed);
                  setContainerHelp("");
                }}>
                <span className="flex items-center gap-2 text-sm font-semibold">
                  <span aria-hidden>{icon}</span>{label}
                  {selected && <span className="ml-auto text-[var(--accent-fg)]">✓</span>}
                </span>
                <span className="mt-1 block text-xs text-[var(--text-muted)]">{hint}</span>
              </button>
            );
          })}
        </div>
        <p className="mt-3 flex flex-wrap items-center gap-2 text-sm" aria-live="polite">
          {draft && autoApply ? (
            <span className="inline-flex items-center gap-1.5 text-[var(--accent-fg)]">
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
              <span>{t("即将自动应用 {0} 个已选场景…", draft.length)}</span>
            </span>
          ) : draft ? t("已选 {0} 个场景，尚未应用", draft.length) : jobActive ? t("正在应用推荐配置") :
            choices.includes("auto") ? t("沿用已有配置") : t("已应用 {0} 个场景", choices.length)}
          {draft && autoApply && !prepBusy && !jobActive && (
            <Button size="sm" variant="primary" disabled={updateBusy} onClick={() => void prepareScenes(draft)}>
              {t("立即应用")}
            </Button>
          )}
          {draft && <Button size="sm" variant="ghost" disabled={prepBusy} onClick={() => {
            setDraft(null); setAutoApply(false); setContainerHelp("");
          }}>{t("撤销")}</Button>}
          {draft && !autoApply && !prepBusy && !jobActive &&
            <Button size="sm" disabled={updateBusy} onClick={() => void prepareScenes(draft)}>{t("重试")}</Button>}
        </p>
        {(!draft && features.components.transcription?.selected) && (
          <p className="mt-2 text-xs leading-relaxed text-[var(--text-muted)]">
            {t("转写会自动区分说话人。未登记或未匹配时，同一段录音中按「说话人1」「说话人2」标注。录入声纹后可显示姓名，声纹仅保存在本机。")}
            {!draft && !jobActive && features.components.voiceprint?.configured && !manualSteps?.voiceprints.people &&
              <Button variant="ghost" size="sm" onClick={() => navigateTo(COMPONENT_LINKS.voiceprint)}>{t("录入声纹（可选）")} →</Button>}
          </p>
        )}
        {containerHelp && <Banner tone="warn">{containerHelp}</Banner>}
        {updateBusy && <Banner tone="info">{t("程序更新进行中，暂不可启动组件准备。")}</Banner>}
        {jobActive && progressError && <Banner tone="warn">{t("暂时无法刷新进度，正在重试。")}</Banner>}
        {jobActive && prepJob && (
          <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            {prepJob.cancel_requested ? t("正在取消…") : prepJob.state === "applying" ? t("应用中") :
              prepJob.current_model ? t("正在下载模型") + " · " + modelLabel(prepJob.current_model) : t("准备依赖中")}
            {canCancel && <Button size="sm" disabled={prepBusy || prepJob.cancel_requested} onClick={() => void handleCancelPrep()}>
              <Square className="h-3 w-3" aria-hidden="true" />{t("取消任务")}
            </Button>}
          </div>
        )}
        {canResume && !draft && prepJob && <Banner tone="warn" actions={
          <Button size="sm" disabled={prepBusy || updateBusy} onClick={() => void prepareScenes(prepJob.args?.scenes ?? features.scenes, prepJob.args?.enabled, prepJob.args?.disabled)}>
            <Play className="h-3 w-3" aria-hidden="true" />{t("重试")}
          </Button>
        }>{prepJob.failed_models?.length ? t("模型下载失败") + " · " + prepJob.failed_models.map(modelLabel).join("、")
          : prepJob.state === "cancelled" ? t("已取消") : t("自动配置未完成，请检查网络及运行环境。")}</Banner>}
        {prepJob?.state === "completed" && !draft && prepJob.applied_version === features.settings_version && (
          <details className="mt-2 text-xs text-[var(--text-muted)]">
            <summary className="cursor-pointer">{t("查看上次自动配置结果")}</summary>
            <p>{t("已安装运行库")} · {prepJob.extras?.join(", ") || t("无")}</p>
            <p>{t("已准备模型")} · {prepJob.models?.map(modelLabel).join("、") || t("无")}</p>
            {!!prepJob.removed?.length && <p>{t("已停用")} · {prepJob.removed.map(k => names[k] ?? k).join("、")}</p>}
          </details>
        )}
      </Card>
      {!draft && !jobActive && steps.length > 0 && <Card title={t("需要你完成")}>
        <div className="flex flex-wrap gap-2">
          {steps.map(([label, href]) => <Button key={href} onClick={() => navigateTo(href)}>{label} →</Button>)}
        </div>
      </Card>}
      {!draft && !jobActive && !canResume && problems.length > 0 && (
        <Card title={t("需要处理")}>
          {problems.map(([key, c]) => (
            <div key={key} className="flex flex-wrap items-center gap-2 py-1 text-sm">
              {names[key] ?? key}<Badge tone="warn">{stateLabels[c.state ?? ""]?.label ?? t("未知")}</Badge>
              {!automatic.has(key) && COMPONENT_LINKS[key] &&
                <Button className="ml-auto" size="sm" onClick={() => navigateTo(COMPONENT_LINKS[key])}>{t("查看设置")} →</Button>}
            </div>
          ))}
          {automatic.size > 0 && <Button size="sm" disabled={prepBusy || updateBusy}
            onClick={() => void prepareScenes(features.scenes)}>{t("应用推荐配置")}</Button>}
        </Card>
      )}
      <details className="lk-details">
        <summary className="cursor-pointer">{t("高级设置 · 组件开关")}</summary>
        <Card
        title={t("组件与运行状态")}
        actions={
          <div className="flex flex-wrap gap-1">
            {(
              [
                ["all", t("全部")],
                ["selected", t("已启用")],
                ["unselected", t("未启用")],
              ] as Array<[ComponentFilter, string]>
            ).map(([k, lbl]) => (
              <Button
                key={k}
                size="sm"
                variant={filter === k ? "primary" : "ghost"}
                onClick={() => setFilter(k)}
              >
                {lbl}
              </Button>
            ))}
          </div>
        }
      >
        <div className="divide-y divide-[var(--border-hairline)]">
          {visibleComponents.map(([key, comp]) => {
            const st = comp.model_state === "downloading" ? { label: t("正在下载模型"), tone: "neutral" as BadgeTone } : stateLabels[comp.state ?? ""] ?? { label: comp.state || t("未知"), tone: "neutral" as BadgeTone };
            const canToggle = ["transcription", "mic", "devices", "voiceprint", "images"].includes(key);
            const locked = key === "voiceprint" && features.components.transcription?.selected;
            const hint = locked ? t("语音转写需要声纹处理，请先关闭语音转写。")
              : canToggle ? "" : reasonLabels[comp.reason ?? ""];
            const settingsHref = COMPONENT_LINKS[key];
            return (
              <div key={key} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-[var(--text-primary)]">
                      {names[key] ?? key}
                    </span>
                    {(comp.state !== "off" || !canToggle) && <Badge tone={st.tone}>{st.label}</Badge>}
                    {!comp.installed && comp.extra && (
                      <span className="font-mono text-xs text-[var(--warn-fg)]">
                        extra: {comp.extra}
                      </span>
                    )}
                  </div>
                  {(hint || comp.last_error) && (
                    <p className="m-0 text-xs text-[var(--text-muted)]">
                      {[hint, comp.last_error].filter(Boolean).join(" · ")}
                    </p>
                  )}
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {canToggle && (
                    <Switch
                      checked={comp.selected}
                      disabled={locked || saving || prepBusy || jobActive || updateBusy || !!draft}
                      onChange={on => void changeComponent(key, on)}
                      label={<span className="inline-block sm:min-w-36">
                        <span className="sr-only">{names[key]} </span>
                        {comp.selected ? t("启用") : t("未启用")}
                        {suggested.has(key) && <span className="text-xs text-[var(--text-muted)]">{t("（建议启用）")}</span>}
                      </span>}
                    />
                  )}
                  {settingsHref && (
                    <Button size="sm" variant="ghost" onClick={() => navigateTo(settingsHref)}>
                      <span>{t("查看设置")}</span>
                    </Button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </Card>

      </details>
    </div>
  );
}

const ROUTE_ORDER = ["insights", "organize", "summary", "ask", "dimensions"] as const;

function RouteRowEditor({
  task,
  label,
  routeInfo,
  settings,
  live,
  onSaved,
  onClose,
}: {
  task: string;
  label: string;
  routeInfo: RouteInfo;
  settings: SettingsResponse;
  live: LiveStatusState;
  onSaved: (next: FeatureState) => void;
  onClose: () => void;
}) {
  const { t, tb } = useI18n();
  const { showError } = useToast();
  const act = useConsoleAction(live);

  const initialMode: "default" | "same_endpoint" | "custom" =
    routeInfo.shared !== false
      ? "default"
      : routeInfo.same_endpoint
        ? "same_endpoint"
        : "custom";
  const [mode, setMode] = useState<"default" | "same_endpoint" | "custom">(initialMode);
  const [provider, setProvider] = useState(() =>
    initialMode === "custom" ? (routeInfo.provider || "custom") : (settings.llm.provider || "custom"),
  );
  const [baseUrl, setBaseUrl] = useState(() =>
    initialMode === "custom" ? (routeInfo.base_url || "") : "",
  );
  const [apiKey, setApiKey] = useState("");
  const [model, setModel] = useState(() => routeInfo.model || "");
  const [consent, setConsent] = useState(() => Boolean(routeInfo.consent));
  const [ctxWindow, setCtxWindow] = useState(() => String(routeInfo.context_window ?? 0));
  const [outTokens, setOutTokens] = useState(() => String(routeInfo.output_tokens ?? 0));
  const [models, setModels] = useState<string[]>([]);
  const [filter, setFilter] = useState("");
  const [loadingModels, setLoadingModels] = useState(false);
  const [testing, setTesting] = useState(false);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState("");
  const [fallbackDraft, setFallbackDraft] = useState<FallbackDraft>(() =>
    initFallbackDraft(
      initialMode === "default" ? null : routeInfo.fallback,
      settings.llm.existing_endpoints ?? [],
      settings.llm.provider || "custom",
    ),
  );

  const presets = settings.llm.presets ?? [];
  const currentPreset = presets.find((p) => p.id === provider);
  const isLocalCustom =
    mode === "custom" &&
    (provider === "custom"
      ? /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(baseUrl.trim())
      : Boolean(currentPreset?.local));
  const needsConsent = mode === "custom" && !isLocalCustom;

  const routeCurrentEndpoint: CurrentEndpointOption | null = (() => {
    if (mode === "same_endpoint") {
      if (!settings.llm.enabled) return null;
      const preset = presets.find((p) => p.id === settings.llm.provider);
      return {
        provider: settings.llm.provider,
        providerLabel: preset?.name || settings.llm.provider || t("自定义"),
        baseUrl: settings.llm.base_url,
        isLocal: Boolean(settings.llm.is_local),
        consent: Boolean(settings.llm.is_local || settings.llm.consent),
        hasKey: Boolean(settings.llm.key.set),
        keyHint: settings.llm.key.hint,
        label: t("当前路由接入点（同默认端点）"),
      };
    }
    if (mode === "custom") {
      const url = provider === "custom" ? baseUrl.trim() : (currentPreset?.base_url || "");
      if (!url && provider === "custom") return null;
      return {
        provider,
        providerLabel: currentPreset?.name || provider || t("自定义"),
        baseUrl: url,
        isLocal: isLocalCustom,
        consent: Boolean(isLocalCustom || consent),
        hasKey: Boolean(apiKey.trim() || currentPreset?.key?.set || (routeInfo.has_key && routeInfo.provider === provider)),
        keyHint: apiKey.trim() ? "" : (currentPreset?.key?.hint || ""),
        label: t("当前路由接入点（{0}）", tb(currentPreset?.name || provider)),
      };
    }
    return null;
  })();

  const buildFallbackRouteProbePayload = (draft: FallbackDraft) => {
    if (draft.reuseExisting) {
      if (draft.reuseTarget === CURRENT_ENDPOINT_ID) {
        return {
          task,
          mode,
          provider: mode === "custom" ? provider : "",
          base_url: mode === "custom" && provider === "custom" ? (baseUrl.trim() || null) : null,
          api_key: mode === "custom" && apiKey.trim() ? apiKey.trim() : null,
          fallback: false,
        };
      }
      return {
        task,
        mode: "custom",
        provider: "",
        base_url: null,
        api_key: null,
        reuse_endpoint: draft.reuseTarget,
        fallback: true,
      };
    }
    return {
      task,
      mode: "custom",
      provider: draft.provider || "custom",
      base_url: draft.provider === "custom" ? (draft.baseUrl.trim() || null) : null,
      api_key: draft.apiKey.trim() ? draft.apiKey.trim() : null,
      fallback: true,
    };
  };

  const handleLoadFallbackModels = async (draft: FallbackDraft) => {
    return apiPost<{ models: string[]; suggested?: string }>(
      "/api/admin/routes/models",
      buildFallbackRouteProbePayload(draft),
    );
  };

  const handleTestFallbackModel = async (draft: FallbackDraft) => {
    return apiPost<{ reply?: string }>("/api/admin/routes/test", {
      ...buildFallbackRouteProbePayload(draft),
      model: draft.model.trim(),
    });
  };

  const filteredModels = filter.trim()
    ? models.filter((m) => m.toLowerCase().includes(filter.trim().toLowerCase()))
    : models;

  const handleLoadModels = async () => {
    setLoadingModels(true);
    setMsg(t("读取中…"));
    try {
      const res = await apiPost<{ models: string[]; suggested?: string }>("/api/admin/routes/models", {
        task,
        mode,
        provider: mode === "custom" ? provider : "",
        base_url: mode === "custom" && provider === "custom" ? (baseUrl.trim() || null) : null,
        api_key: mode === "custom" && apiKey.trim() ? apiKey.trim() : null,
      });
      const list = res.models ?? [];
      setModels(list);
      if (!model.trim() && (res.suggested || list.length > 0)) {
        setModel(res.suggested || list[0]);
      }
      setMsg(t("找到 {0} 个模型", list.length));
    } catch (err) {
      setMsg("");
      showError(err);
    } finally {
      setLoadingModels(false);
    }
  };

  const handleTest = async () => {
    if (!model.trim()) {
      setMsg(t("请输入模型名称"));
      return;
    }
    if (needsConsent && !consent) {
      setMsg(t("请先勾选允许向该云端端点发送本模块数据"));
      return;
    }
    setTesting(true);
    setMsg(t("测试中…"));
    try {
      const res = await apiPost<{ reply?: string }>("/api/admin/routes/test", {
        task,
        mode,
        provider: mode === "custom" ? provider : "",
        base_url: mode === "custom" && provider === "custom" ? (baseUrl.trim() || null) : null,
        api_key: mode === "custom" && apiKey.trim() ? apiKey.trim() : null,
        model: model.trim(),
      });
      setMsg(res.reply ? `${t("已测试成功")} · ${res.reply}` : t("已测试成功"));
    } catch (err) {
      setMsg("");
      showError(err);
    } finally {
      setTesting(false);
    }
  };

  const handleSave = async () => {
    if (mode !== "default" && !model.trim()) {
      setMsg(t("请输入模型名称"));
      return;
    }
    if (needsConsent && !consent) {
      setMsg(t("请先勾选允许向该云端端点发送本模块数据"));
      return;
    }
    const existingList = settings.llm.existing_endpoints ?? [];
    const effectiveFallback = resolveFallbackDraft(fallbackDraft, routeCurrentEndpoint, existingList);
    if (mode !== "default" && effectiveFallback.enabled) {
      if (!effectiveFallback.model.trim()) {
        setMsg(t("请输入备用模型名称"));
        return;
      }
      const reusingCurrent =
        effectiveFallback.reuseExisting && effectiveFallback.reuseTarget === CURRENT_ENDPOINT_ID;
      const reusingOther = effectiveFallback.reuseExisting && !reusingCurrent
        ? existingList.find((e) => e.id === effectiveFallback.reuseTarget)
        : undefined;
      const fbPreset = presets.find((p) => p.id === effectiveFallback.provider);
      const fbLocal = reusingCurrent
        ? Boolean(routeCurrentEndpoint?.isLocal)
        : reusingOther
          ? reusingOther.is_local
          : effectiveFallback.provider === "custom"
            ? isLikelyLocalUrl(effectiveFallback.baseUrl)
            : Boolean(fbPreset?.local);
      const fbNeedsConsent =
        !fbLocal && !reusingCurrent && !(reusingOther && reusingOther.consent);
      if (fbNeedsConsent && !effectiveFallback.consent) {
        setMsg(t("请先勾选允许向该云端备用端点发送数据"));
        return;
      }
    }
    setSaving(true);
    setMsg("");
    try {
      const cw = Math.max(0, Number.parseInt(ctxWindow, 10) || 0);
      const ot = Math.max(0, Number.parseInt(outTokens, 10) || 0);
      const res = await act(
        () =>
          apiPost<{ ok: boolean; features: FeatureState }>("/api/admin/routes", {
            task,
            mode,
            provider: mode === "custom" ? provider : "",
            base_url: mode === "custom" && provider === "custom" ? (baseUrl.trim() || null) : null,
            api_key: mode === "custom" && apiKey.trim() ? apiKey.trim() : null,
            model: mode === "default" ? "" : model.trim(),
            consent: mode === "custom" ? consent : false,
            context_window: cw,
            output_tokens: ot,
            fallback: mode === "default" ? null : buildFallbackPayload(effectiveFallback),
          }),
        t("路由配置已保存并立即生效"),
      );
      if (res?.features) {
        onSaved(res.features);
        onClose();
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="mt-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 p-3 space-y-3 text-xs">
      <div className="flex flex-wrap gap-2">
        {(
          [
            ["default", t("跟随默认模型")],
            ["same_endpoint", t("同默认端点换模型")],
            ["custom", t("独立端点与模型")],
          ] as const
        ).map(([val, lbl]) => (
          <Button
            key={val}
            size="sm"
            variant={mode === val ? "primary" : "ghost"}
            disabled={val === "same_endpoint" && !settings.llm.enabled}
            onClick={() => {
              setMode(val);
              setMsg("");
              setModels([]);
              if (val === "default") setModel(settings.llm.model || "");
            }}
          >
            {lbl}
          </Button>
        ))}
      </div>

      {mode === "default" && settings.llm.fallback?.enabled && (
        <p className="m-0 text-[var(--text-muted)]">
          {t("当前同时继承默认备用模型：{0}。切换到「同默认端点换模型」或「独立端点与模型」可单独配置。", settings.llm.fallback.model)}
        </p>
      )}

      {mode === "same_endpoint" && !settings.llm.enabled && (
        <p className="m-0 text-[var(--warn-fg)]">{t("请先配置默认记忆整理模型")}</p>
      )}

      {mode === "custom" && (
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-[var(--text-muted)]">{t("服务商")}</span>
            <select
              className="lk-input w-full text-xs"
              value={provider}
              onChange={(e) => {
                setProvider(e.target.value);
                setModels([]);
                setConsent(false);
              }}
            >
              {presets.map((p) => (
                <option key={p.id} value={p.id}>
                  {tb(p.name)}
                </option>
              ))}
              {!presets.some((p) => p.id === "custom") && <option value="custom">Custom</option>}
            </select>
          </label>
          {provider === "custom" && (
            <label className="block space-y-1">
              <span className="text-[var(--text-muted)]">Base URL</span>
              <input
                type="text"
                className="lk-input w-full font-mono text-xs"
                placeholder="http://127.0.0.1:11434/v1"
                value={baseUrl}
                onChange={(e) => setBaseUrl(e.target.value)}
              />
            </label>
          )}
          <label className="block space-y-1 sm:col-span-2">
            <span className="text-[var(--text-muted)]">{t("API Key（留空保留已有密钥）")}</span>
            <input
              type="password"
              className="lk-input w-full font-mono text-xs"
              autoComplete="off"
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
            />
          </label>
        </div>
      )}

      {mode !== "default" && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-48 flex-1 space-y-1">
              <span className="block text-[var(--text-muted)]">{`${label} · ${t("模型")}`}</span>
              <input
                type="text"
                className="lk-input w-full font-mono text-xs"
                value={model}
                onChange={(e) => setModel(e.target.value)}
              />
            </label>
            <Button size="sm" disabled={loadingModels} onClick={() => void handleLoadModels()}>
              <RefreshCw className={`h-3.5 w-3.5 ${loadingModels ? "animate-spin" : ""}`} aria-hidden="true" />
              <span>{t("读取模型列表")}</span>
            </Button>
          </div>
          {models.length > 0 && (
            <div className="space-y-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] p-2">
              {models.length > 6 && (
                <input
                  type="text"
                  className="lk-input w-full text-xs"
                  placeholder={t("筛选模型…")}
                  value={filter}
                  onChange={(e) => setFilter(e.target.value)}
                />
              )}
              <div className="max-h-40 overflow-y-auto space-y-0.5">
                {filteredModels.map((m) => (
                  <button
                    key={m}
                    type="button"
                    className={`block w-full cursor-pointer rounded px-2 py-1 text-left font-mono text-xs hover:bg-[var(--accent-soft)] ${
                      m === model ? "bg-[var(--accent-soft)] font-semibold text-[var(--accent-fg)]" : ""
                    }`}
                    onClick={() => setModel(m)}
                  >
                    {m}
                  </button>
                ))}
                {filteredModels.length === 0 && (
                  <p className="m-0 px-2 py-1 text-[var(--text-muted)]">{t("没有匹配的模型")}</p>
                )}
              </div>
            </div>
          )}
          <div className="grid gap-2 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-[var(--text-muted)]">{t("上下文窗口（令牌，0 为默认）")}</span>
              <input
                type="number"
                min={0}
                className="lk-input w-full text-xs"
                value={ctxWindow}
                onChange={(e) => setCtxWindow(e.target.value)}
              />
            </label>
            <label className="block space-y-1">
              <span className="text-[var(--text-muted)]">{t("最大输出（令牌，0 为默认）")}</span>
              <input
                type="number"
                min={0}
                className="lk-input w-full text-xs"
                value={outTokens}
                onChange={(e) => setOutTokens(e.target.value)}
              />
            </label>
          </div>
        </div>
      )}

      {needsConsent && (
        <label className="flex items-start gap-2 text-xs text-[var(--text-primary)]">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={consent}
            onChange={(e) => setConsent(e.target.checked)}
          />
          <span>{t("允许向该云端端点发送本模块数据")}</span>
        </label>
      )}

      {mode !== "default" && (
        <FallbackConfigSection
          compact
          presets={presets}
          existingEndpoints={settings.llm.existing_endpoints ?? []}
          currentEndpoint={routeCurrentEndpoint}
          savedFallback={routeInfo.shared === false ? routeInfo.fallback : null}
          primaryModels={models}
          value={fallbackDraft}
          onChange={setFallbackDraft}
          onLoadModels={handleLoadFallbackModels}
          onTestModel={handleTestFallbackModel}
          disabled={saving || testing}
        />
      )}

      {msg && <p className="m-0 text-xs text-[var(--text-muted)]">{msg}</p>}

      <div className="flex flex-wrap justify-end gap-2">
        <Button size="sm" variant="ghost" disabled={saving} onClick={onClose}>
          {t("收起")}
        </Button>
        {mode !== "default" && (
          <Button size="sm" disabled={testing || saving} onClick={() => void handleTest()}>
            {testing && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
            <span>{t("测试连接")}</span>
          </Button>
        )}
        <Button size="sm" variant="primary" disabled={saving} onClick={() => void handleSave()}>
          {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
          <span>{t("保存路由")}</span>
        </Button>
      </div>
    </div>
  );
}

function OrganizePanel({ live, active }: { live: LiveStatusState; active: boolean }) {
  const { t, tb, lang } = useI18n();
  const { isOwner } = useConsole();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  const [vocabText, setVocabText] = useState("");
  const [focusText, setFocusText] = useState("");
  const [ignoreText, setIgnoreText] = useState("");
  const [gapMinutes, setGapMinutes] = useState("15");
  const rulesDirtyRef = useRef(false);
  const [savingInsights, setSavingInsights] = useState(false);
  const [savingRules, setSavingRules] = useState(false);
  const [disablingLlm, setDisablingLlm] = useState(false);
  const [lastAnalyzedAt, setLastAnalyzedAt] = useState<string | null>(null);
  const [refreshingInsights, setRefreshingInsights] = useState(false);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [editingTask, setEditingTask] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [next, feat, ins] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        isOwner ? apiGet<FeatureState>("/api/admin/features").catch(() => null) : Promise.resolve(null),
        apiGet<InsightsResponse>("/api/admin/insights?view=overview&limit=1").catch(() => null),
      ]);
      setSettings(next);
      setFeatures(feat);
      setLastAnalyzedAt(ins?.last_analyzed_at ?? null);
      if (next.summarize && !rulesDirtyRef.current) {
        setVocabText((next.summarize.vocabulary || []).join("、"));
        setFocusText(next.summarize.focus || "");
        setIgnoreText(next.summarize.ignore || "");
        setGapMinutes(String(next.summarize.window_gap_minutes ?? 15));
      }
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, [isOwner]);

  useEffect(() => {
    if (!active) return;
    void loadData();
  }, [active, loadData]);

  const handleDisableLlm = async () => {
    if (disablingLlm) return;
    const ok = await confirm({
      title: t("停用大模型"),
      message: t("停用后记忆整理、摘要与问答将暂停，已有记录和录音转写仍保留。"),
      confirmLabel: t("停用大模型"),
      danger: true,
    });
    if (!ok) return;
    setDisablingLlm(true);
    try {
      await act(() => apiPost("/api/admin/llm/disable", {}), t("已关闭"));
      await loadData();
    } finally {
      setDisablingLlm(false);
    }
  };

  const handleSaveSummarizeRules = async () => {
    const gap = parseNumber(gapMinutes);
    if (gap === null || gap < 1) {
      toast(t("请输入有效的数字"), true);
      return;
    }
    setSavingRules(true);
    try {
      const vocab = splitTags(vocabText.replace(/\r?\n/g, ","));
      await act(
        () =>
          apiPost("/api/admin/summarize_rules", {
            vocabulary: vocab,
            focus: focusText.trim(),
            ignore: ignoreText.trim(),
            window_gap_minutes: gap,
          }),
        t("整理规则已保存并立即生效"),
      );
      rulesDirtyRef.current = false;
      await loadData();
    } finally {
      setSavingRules(false);
    }
  };

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;
  if (!settings) return <SkeletonCard lines={4} />;

  const tasks: Record<string, string> = {
    insights: t("值得留意（主动洞察）"),
    organize: t("事实整理"),
    summary: t("记忆摘要"),
    ask: t("记忆问答"),
    dimensions: t("单条线索提取"),
  };

  const handleRefreshInsights = async () => {
    if (refreshingInsights) return;
    setRefreshingInsights(true);
    try {
      const res = await apiPost<InsightsResponse & { ran?: boolean; generated?: number; skipped?: string }>(
        "/api/admin/insights/refresh", {},
      );
      setLastAnalyzedAt(res.last_analyzed_at ?? null);
      if (res.ran) {
        toast(t("已完成全局分析，生成 {0} 条建议", res.generated ?? 0));
      } else if (res.skipped === "no_data") {
        toast(t("暂无足够材料生成建议"));
      }
    } catch (err) {
      showError(err);
    } finally {
      setRefreshingInsights(false);
    }
  };

  const insightsRoute = features?.routes?.insights;
  const routeEntries = features?.routes
    ? [
        ...ROUTE_ORDER.filter((k) => k in features.routes).map((k) => [k, features.routes[k]] as const),
        ...Object.entries(features.routes).filter(([k]) => !ROUTE_ORDER.includes(k as (typeof ROUTE_ORDER)[number])),
      ]
    : [];

  return (
    <div className="space-y-4">
      <Card
        title={t("记忆整理模型")}
        actions={
          <div className="flex items-center gap-2">
            {modeBadge(settings.llm.enabled ? (settings.llm.is_local ? "local" : "cloud") : "off", t)}
            {settings.llm.enabled && (
              <Button size="sm" variant="danger-ghost" disabled={disablingLlm} onClick={() => void handleDisableLlm()}>
                <span>{t("停用")}</span>
              </Button>
            )}
          </div>
        }
        subtitle={
          settings.llm.enabled
            ? `${tb(settings.llm.provider)} · ${settings.llm.model} · ${settings.llm.base_url || t("默认地址")}${
                settings.llm.fallback?.enabled ? ` · ${t("备用")}: ${settings.llm.fallback.model}` : ""
              }`
            : t("尚未启用推理模型。选择本机或兼容服务端点后测试并启用。")
        }
      >
        <LlmConfigForm settings={settings} live={live} onSaved={() => void loadData()} />
        <div className="mt-3 flex justify-end border-t border-[var(--border-hairline)] pt-2.5">
          <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/settings")}>
            {t("调整整理规则与词表")} →
          </Button>
        </div>
      </Card>

      {features && isOwner && (
        <Card
          title={t("主动洞察")}
          subtitle={t("每 2 小时自动结合用户画像、待办、项目进展与录音转写生成整体建议（无新内容时跳过），不随材料整理触发。")}
        >
          <div className="space-y-3">
            <Switch checked={features.insights} disabled={savingInsights}
              label={t("开启主动洞察（仅在已授权范围内分析跨来源关联）")}
              onChange={async insights => {
                setSavingInsights(true);
                try {
                  const next = await act(() => apiPost<FeatureState>("/api/admin/features", { insights }), t("已保存"));
                  if (next) setFeatures(next);
                } finally {
                  setSavingInsights(false);
                }
              }} />
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
              <div className="flex flex-wrap items-center gap-3">
                {insightsRoute?.configured && (
                  <span className="font-mono">
                    {t("当前模型：{0}", insightsRoute.model)}
                    {insightsRoute.fallback?.configured
                      ? ` · ${t("备用")}: ${insightsRoute.fallback.model}`
                      : ""}
                  </span>
                )}
                <span>
                  {lastAnalyzedAt
                    ? t("上次分析：{0}", fmtTime(lastAnalyzedAt, lang))
                    : t("尚未运行过全局分析")}
                </span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  size="sm"
                  disabled={refreshingInsights || !features.insights}
                  onClick={() => void handleRefreshInsights()}
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${refreshingInsights ? "animate-spin" : ""}`} aria-hidden="true" />
                  <span>{refreshingInsights ? t("分析中…") : t("立即分析一次")}</span>
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setAdvancedOpen(true);
                    setEditingTask("insights");
                  }}
                >
                  <span>{t("配置专用模型")}</span>
                </Button>
              </div>
            </div>
          </div>
        </Card>
      )}
      <details
        className="lk-details"
        open={advancedOpen}
        onToggle={(e) => setAdvancedOpen((e.currentTarget as HTMLDetailsElement).open)}
      >
        <summary>{t("高级设置 · 整理规则与任务路由")}</summary>
        <div className="space-y-4">
          {features?.routes && (
            <Card
              title={t("任务路由（分模块模型）")}
              subtitle={t("为不同模块单独指定推理模型，尤其是「值得留意」可使用更强的分析模型。")}
            >
              <div className="divide-y divide-[var(--border-hairline)] text-sm">
                {routeEntries.map(([name, routeInfo]) => {
                  const isEditing = editingTask === name;
                  const isShared = routeInfo.shared !== false;
                  return (
                    <div key={name} className="py-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-medium text-[var(--text-primary)]">{tasks[name] ?? name}</span>
                          <Badge tone={isShared ? "neutral" : "accent"}>
                            {isShared ? t("跟随默认") : t("独立模型")}
                          </Badge>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-xs text-[var(--text-muted)] break-all">
                            {routeInfo.configured
                              ? [routeInfo.local ? t("本地") : t("云端"), routeInfo.host, routeInfo.model]
                                  .filter(Boolean)
                                  .join(" · ")
                              : t("未配置")}
                            {routeInfo.fallback?.configured
                              ? ` · ${t("备用")}: ${routeInfo.fallback.model}`
                              : ""}
                          </span>
                          {isOwner && (
                            <Button
                              size="sm"
                              variant="ghost"
                              onClick={() => setEditingTask(isEditing ? null : name)}
                            >
                              {isEditing ? t("收起") : t("编辑")}
                            </Button>
                          )}
                        </div>
                      </div>
                      {isEditing && isOwner && (
                        <RouteRowEditor
                          task={name}
                          label={tasks[name] ?? name}
                          routeInfo={routeInfo}
                          settings={settings}
                          live={live}
                          onSaved={(next) => {
                            setFeatures(next);
                            void loadData();
                          }}
                          onClose={() => setEditingTask(null)}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            </Card>
          )}

          <Card title={t("摘要词表与窗口规则")}>
            <div className="lk-form-narrow space-y-3 text-sm">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("专有词与人名（顿号或逗号分隔）")}
                </span>
                <input
                  type="text"
                  className="lk-input w-full text-sm"
                  value={vocabText}
                  onChange={(e) => {
                    rulesDirtyRef.current = true;
                    setVocabText(e.target.value);
                  }}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("重点关注")}</span>
                <textarea
                  rows={2}
                  className="lk-input w-full text-sm"
                  value={focusText}
                  onChange={(e) => {
                    rulesDirtyRef.current = true;
                    setFocusText(e.target.value);
                  }}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("忽略内容")}</span>
                <textarea
                  rows={2}
                  className="lk-input w-full text-sm"
                  value={ignoreText}
                  onChange={(e) => {
                    rulesDirtyRef.current = true;
                    setIgnoreText(e.target.value);
                  }}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("会话分段间隔（分钟）")}</span>
                <input
                  type="number"
                  min={1}
                  max={240}
                  className="lk-input w-36 text-sm"
                  value={gapMinutes}
                  onChange={(e) => {
                    rulesDirtyRef.current = true;
                    setGapMinutes(e.target.value);
                  }}
                />
              </label>
              <div>
                <Button variant="primary" disabled={savingRules} onClick={() => void handleSaveSummarizeRules()}>
                  {savingRules && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                  <span>{t("保存摘要规则")}</span>
                </Button>
              </div>
            </div>
          </Card>

          <MemoryRulesEditor />
          <ContextRulesEditor />
        </div>
      </details>
    </div>
  );
}

export function MediaPanel({ live, active, section = "search" }: { live: LiveStatusState; active: boolean; section?: "search" | "speaker" | "tts" }) {
  const { t, lang } = useI18n();
  const { isOwner } = useConsole();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);
  const viewActive = useViewActive();

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [fetchedSearch, setFetchedSearch] = useState<SearchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  const [saving, setSaving] = useState(false);
  const [busySearch, setBusySearch] = useState(false);
  const [searchEnabledOverride, setSearchEnabledOverride] = useState<boolean | null>(null);
  const [searchModelDir, setSearchModelDir] = useState("");
  const [switchingSearchModel, setSwitchingSearchModel] = useState(false);
  const [audioDownload, setAudioDownload] = useState<string | null>(null);

  const [target, setTarget] = useState("");
  const [sample, setSample] = useState("");
  const audio = useRef<HTMLAudioElement | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [next, searchRes, state] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null),
        isOwner ? apiGet<FeatureState>("/api/admin/features").catch(() => null) : Promise.resolve(null),
      ]);
      setSettings(next);
      setFeatures(state);
      if (searchRes) setFetchedSearch(searchRes);
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, [isOwner]);

  useEffect(() => {
    if (!active) return;
    void loadData();
  }, [active, loadData]);

  const voice = features?.components.voiceprint;
  const voiceState = voice?.model_state;
  useEffect(() => {
    if (!active || !isOwner || section !== "speaker" || !voice?.selected ||
        (voiceState !== "missing" && voiceState !== "downloading")) return;
    let cancelled = false;
    // Previously enabled installations can lack the model. The server deduplicates requests.
    const refresh = async () => {
      const next = await apiGet<FeatureState>("/api/admin/features");
      if (!cancelled) setFeatures(next);
    };
    if (voiceState === "missing") {
      void apiPost("/api/admin/audio_model/download", { kind: "speaker", background: true })
        .then(refresh).catch(() => { if (!cancelled) setLoadFailed(true); });
    }
    const timer = window.setInterval(() => void refresh().catch(() => {}), 2000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [active, isOwner, section, voice?.selected, voiceState]);

  const search = live.searchSettings ?? fetchedSearch;
  const searchState = search?.state;

  useEffect(() => {
    if (!viewActive || !active) return;
    if (searchState !== "downloading" || live.connected) return;
    const timer = window.setInterval(() => {
      apiGet<SearchSettings>("/api/admin/search_settings")
        .then((next) => setFetchedSearch(next))
        .catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
  }, [searchState, live.connected, viewActive, active]);

  useEffect(() => {
    setSearchEnabledOverride((prev) => (prev !== null && search?.enabled === prev ? null : prev));
  }, [search?.enabled]);

  useEffect(() => {
    if (!viewActive || !active) {
      audio.current?.pause();
    }
    return () => {
      audio.current?.pause();
    };
  }, [viewActive, active]);

  const handleSearchToggle = async (enabled: boolean) => {
    if (busySearch) return;
    setSearchEnabledOverride(enabled);
    setBusySearch(true);
    try {
      const res = await act(() => apiPost("/api/admin/search_settings", { enabled }));
      if (res === null) {
        setSearchEnabledOverride(null);
        return;
      }
      const next = await apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null);
      if (next) setFetchedSearch(next);
    } finally {
      setBusySearch(false);
    }
  };

  const handleSearchDownload = async () => {
    if (busySearch) return;
    setBusySearch(true);
    try {
      await act(() => apiPost("/api/admin/search_settings/download", {}), t("开始下载"));
      const next = await apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null);
      if (next) setFetchedSearch(next);
    } finally {
      setBusySearch(false);
    }
  };

  const handleSwitchSearchModel = async () => {
    const dir = searchModelDir.trim();
    if (!dir) return;
    if (!/^(\/|[A-Za-z]:[\\/])/.test(dir)) {
      toast(t("请输入本地向量模型目录的绝对路径"), true);
      return;
    }
    const version = features?.settings_version ?? settings?.settings_version;
    if (!version) {
      toast(t("请先刷新配置版本后再试"), true);
      return;
    }
    setSwitchingSearchModel(true);
    try {
      await apiPost("/api/admin/features/search-model", { directory: dir, version });
      toast(t("已启动候选向量索引切换，完成前保留旧索引"));
      setSearchModelDir("");
      await loadData();
    } catch (err) {
      if (isVersionConflict(err)) {
        await loadData();
      }
      showError(err);
    } finally {
      setSwitchingSearchModel(false);
    }
  };

  const saveNarrators = async (narrators: string[]) => {
    setSaving(true);
    audio.current?.pause();
    try {
      const next = await act(() => apiPost<FeatureState>("/api/admin/features", { narrators }));
      if (next) setFeatures(next);
    } finally {
      setSaving(false);
    }
  };

  const readSample = async () => {
    setSaving(true);
    audio.current?.pause();
    try {
      await act(async () => {
        if (target !== "desktop") {
          await apiPost("/api/admin/narrate/device", {terminal: target, text: sample});
          toast(lang === "en" ? "Audio sent. Check playback on the selected device." : "音频已发送，请在所选终端核对是否听到。");
          return;
        }
        const { wav } = await apiPost<{ wav: string }>("/api/admin/narrate", { text: sample });
        if (audio.current) {
          audio.current.src = "data:audio/wav;base64," + wav;
          await audio.current.play();
        }
      });
    } finally {
      setSaving(false);
    }
  };

  const downloadAudio = async (kind: "speaker" | "tts") => {
    if (audioDownload) return;
    setAudioDownload(kind);
    try {
      await act(() => apiPost("/api/admin/audio_model/download", { kind }), t("模型已就绪"));
      await loadData();
    } finally {
      setAudioDownload(null);
    }
  };

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;
  if (!settings) return <SkeletonCard lines={3} />;

  const mb = (bytes?: number) => `${Math.round((bytes ?? 0) / 1048576)} MB`;
  const searchPct =
    search?.total_bytes && search.total_bytes > 0
      ? Math.min(99, Math.floor((100 * (search.done_bytes ?? 0)) / search.total_bytes))
      : 0;
  const terminals = [{ id: "desktop", name: t("控制台朗读") }, ...(features?.devices ?? [])];

  return (
    <div className="space-y-4">
      {section === "search" && !search && (
        <Banner
          tone="warn"
          actions={
            <Button size="sm" disabled={loading} onClick={() => void loadData()}>
              {t("重试")}
            </Button>
          }
        >
          {t("暂时无法读取语义检索设置。")}
        </Banner>
      )}
      {section === "search" && search && (
        <Card
          title={
            <span className="flex items-center gap-1.5">
              <Search className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("语义检索")}</span>
            </span>
          }
          subtitle={t("按意思查找记忆：换一种说法、换一种语言也能找到。向量模型在本机运行，记忆不会发送出去。")}
        >
          <div className="space-y-3">
            <Switch
              checked={searchEnabledOverride ?? search.enabled}
              disabled={busySearch}
              onChange={handleSearchToggle}
              label={t("开启语义检索")}
            />

            {search.state === "off" && (
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {t("已关闭，只用关键词检索。")}
              </p>
            )}

            {search.state === "ready" && (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <Badge tone="ok">{t("就绪")}</Badge>
                <span className="tabular-nums text-[var(--text-muted)]">
                  {t("已建立索引 {0} / {1} 条记忆", search.indexed ?? 0, search.total ?? 0)}
                </span>
              </div>
            )}

            {search.state === "downloading" && (
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span>{t("正在下载模型")}</span>
                <progress className="lk-progress w-48" max={100} value={searchPct} />
                <span className="text-xs tabular-nums text-[var(--text-muted)]">
                  {searchPct}% · {mb(search.done_bytes)} / {mb(search.total_bytes)}
                </span>
              </div>
            )}

            {search.state === "error" && search.custom && <Banner tone="bad">{search.error}</Banner>}
            {search.state === "error" && !search.custom && (
              <Banner tone="bad">
                {t("下载模型失败:{0}", search.error || "")}{" "}
                {t("国内网络可以在「语音转写」页把下载源换成国内镜像后再试。")}
              </Banner>
            )}

            {search.state === "missing" && (
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {t("模型还没有下载(约 {0}),下载前只用关键词检索。", mb(search.total_bytes))}
              </p>
            )}

            {!search.custom && (search.state === "missing" || search.state === "error") && (
              <div>
                <Button disabled={busySearch} onClick={() => void handleSearchDownload()}>
                  <Download className="h-4 w-4" aria-hidden="true" />
                  <span>{search.state === "error" ? t("重试下载") : t("下载模型")}</span>
                </Button>
              </div>
            )}

            {isOwner && (
              <details className="lk-details">
                <summary>{t("高级设置 · 本地向量模型目录")}</summary>
                <div className="border-t border-[var(--border-hairline)] pt-3 space-y-2">
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("切换已有本地向量模型目录时先建候选索引再切换，失败保留旧索引可用。")}
                  </p>
                  <div className="lk-form-narrow flex flex-wrap items-center gap-2">
                    <input
                      type="text"
                      className="lk-input min-w-56 flex-1 font-mono text-xs"
                      value={searchModelDir}
                      placeholder={t("输入本地向量模型目录绝对路径")}
                      aria-label={t("本地向量模型目录")}
                      disabled={switchingSearchModel}
                      onChange={(e) => setSearchModelDir(e.target.value)}
                    />
                    <Button
                      size="sm"
                      disabled={switchingSearchModel || !searchModelDir.trim() || !search.enabled}
                      onClick={() => void handleSwitchSearchModel()}
                    >
                      <RefreshCw
                        className={`h-3.5 w-3.5 ${switchingSearchModel ? "animate-spin" : ""}`}
                        aria-hidden="true"
                      />
                      <span>{t("切换模型目录")}</span>
                    </Button>
                  </div>
                </div>
              </details>
            )}
          </div>
        </Card>
      )}

      {section === "tts" && <Card
        title={t("终端语音讲述")}
        subtitle={
          settings.tts.provider === "local"
            ? t("使用本地语音合成模型，默认关闭；仅按实际启用的终端输出。")
            : t("启用后，讲述文字将发送至 {0}", settings.tts.cloud_host)
        }
      >
        {!isOwner || !features ? (
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {t("播报终端开关与试听仅限本人管理。")}
          </p>
        ) : (
          <div className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2">
              {terminals.map(({ id, name }) => (
                <Switch
                  key={id}
                  label={name}
                  disabled={saving}
                  checked={features.narrators.includes(id)}
                  onChange={() => void saveNarrators(toggleItem(features.narrators, id))}
                />
              ))}
            </div>
            {features.devices.length === 0 && (
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("当前没有已批准的硬件播报设备。")}
              </p>
            )}
            {features.narrators.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <select className="lk-input max-w-full" aria-label={t("播报终端")} value={target} onChange={e => setTarget(e.target.value)}>
                  <option value="">{lang === "en" ? "Choose playback device" : "选择试听终端"}</option>
                  {terminals.filter(item => features.narrators.includes(item.id)).map(item =>
                    <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
                <input
                  className="lk-input min-w-0 flex-1 text-sm"
                  maxLength={500}
                  placeholder={t("输入要朗读的文字")}
                  aria-label={t("输入要朗读的文字")}
                  value={sample}
                  onChange={(e) => setSample(e.target.value)}
                />
                <Button disabled={saving || !sample.trim() || !features.narrators.includes(target)} onClick={() => void readSample()}>
                  {t("朗读")}
                </Button>
                <Button disabled={target !== "desktop"} variant="ghost" onClick={() => audio.current?.pause()}>
                  {t("停止")}
                </Button>
                <audio ref={audio} />
              </div>
            )}
          </div>
        )}
      </Card>}

      {isOwner && section === "speaker" && features && (
        !voice?.selected ? <Card title={t("声纹识别")} subtitle={t("语音转写会自动启用声纹处理并准备模型（约 28 MB）。登记姓名可选。")}>
          <Button disabled={saving} onClick={async () => {
            setSaving(true);
            try {
              const result = await act(() => apiPost("/api/admin/speaker", { enabled: true }));
              if (result) await loadData();
            } finally {
              setSaving(false);
            }
          }}>{t("启用声纹识别")}</Button>
        </Card> : <>
          {voiceState === "local_missing" && <Banner tone="warn">{t("找不到指定的声纹模型，请检查服务端配置的文件路径。")}</Banner>}
          {(voiceState === "missing" || voiceState === "downloading") && <Banner tone="info">{t("正在自动准备声纹模型，完成后即可确认声纹。")}</Banner>}
          {voiceState === "failed" && <Banner tone="warn" actions={
            <Button disabled={!!audioDownload} onClick={() => void downloadAudio("speaker")}>
              {audioDownload ? t("正在下载模型") : t("重试下载")}
            </Button>
          }>{t("声纹模型下载失败，请检查服务端网络。")}</Banner>}
          {!voice.installed && <Banner tone="warn" actions={
            <Button onClick={() => navigateTo("#/console/models")}>{t("准备所需组件")}</Button>
          }>{t("缺少运行库")}</Banner>}
        </>
      )}
      {isOwner && section === "tts" && !!features?.narrators.length && settings.tts.provider === "local" && !features.components.tts?.configured && (
        <Card title={t("语音讲述")} subtitle={t("仅在使用本地语音合成朗读文字时需要。")}>
          <Button disabled={!!audioDownload} onClick={() => void downloadAudio("tts")}>
            <Download className="h-4 w-4" aria-hidden="true" />
            {audioDownload ? t("正在下载模型") : t("下载语音合成模型（约 170 MB）")}
          </Button>
        </Card>
      )}
    </div>
  );
}
