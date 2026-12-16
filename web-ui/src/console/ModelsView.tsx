import { useCallback, useEffect, useRef, useState } from "react";
import { Download, Loader2, Play, RefreshCw, Search, Square } from "lucide-react";
import { LocketLogo } from "../components/LocketLogo";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { KeepAlive, useViewActive } from "../components/KeepAlive";
import { SkeletonCard } from "../components/Skeleton";
import { Switch } from "../components/Switch";
import { useToast } from "../components/Toast";
import { UnderlineTabs } from "../components/UnderlineTabs";
import { useI18n } from "../i18n";
import { apiGet, apiPost, isVersionConflict } from "../lib/api";
import { fmtBytes, parseNumber, splitTags } from "../lib/format";
import { CONSOLE_TABS } from "../lib/nav";
import type {
  FeaturePrepareJob,
  FeaturePreparePlan,
  FeatureState,
  SearchSettings,
  SettingsResponse,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { CaptureView } from "./CaptureView";
import { useConsole } from "./ConsoleContext";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { ContextRulesEditor } from "./ContextRulesEditor";
import { LlmConfigForm } from "./LlmConfigForm";
import { MemoryRulesEditor } from "./MemoryRulesEditor";
import { modeBadge, useConsoleAction } from "./consoleHelpers";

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
        <CaptureView section="asr" live={live} visible={active && activeTab === "asr"} />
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
  const { isOwner, announce } = useConsole();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);

  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const [filter, setFilter] = useState<ComponentFilter>("all");

  const [draft, setDraft] = useState<string[] | null>(null);
  const [prepSemantic, setPrepSemantic] = useState(false);
  const [prepPlan, setPrepPlan] = useState<FeaturePreparePlan | null>(null);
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
      const next = await apiGet<FeatureState>("/api/admin/features");
      setFeatures(next);
      setPrepPlan(null);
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
          void live.refreshNow();
        }
      } catch {
        setProgressError(true);
      }
    }, 1500);
    return () => window.clearInterval(timer);
  }, [active, isOwner, jobActive, prepJob?.operation_id, loadFeatures, live]);

  const saveFeatures = async (update: Partial<FeatureState>, msg?: string) => {
    setSaving(true);
    try {
      const next = await act(() => apiPost<FeatureState>("/api/admin/features", update), msg);
      if (next) {
        setFeatures(next);
        if (update.scenes) setDraft(null);
        setPrepPlan(null);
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
    await saveFeatures({ scenes: ["agent"], enabled: [], narrators: [] }, t("已切换为仅保留核心"));
  };

  const handlePreviewPrep = async () => {
    if (!features) return;
    setPrepBusy(true);
    try {
      const plan = await apiPost<FeaturePreparePlan>("/api/admin/features/prepare", {
        action: "preview",
        scenes: draft ?? features.scenes,
        enabled: features.enabled,
        semantic: prepSemantic,
      });
      setPrepPlan(plan);
    } catch (err) {
      showError(err);
    } finally {
      setPrepBusy(false);
    }
  };

  const handleStartPrep = async () => {
    if (!prepPlan || !features) return;
    const ok = await confirm({
      title: t("开始准备组件"),
      message: t("已选择的场景") + " · " + ((draft ?? features.scenes).map(key => scenes[key] ?? t("沿用已有配置")).join("、") || t("无")) +
        (prepPlan.removed?.length ? "\n" + t("将停用") + " · " + prepPlan.removed.map(k => names[k] ?? k).join("、") : "") +
        "\n" + t(
        "按当前预览计划安装运行依赖（{0}）？不会自动下载模型、开启录音或授权共享。",
        prepPlan.extras.length > 0 ? prepPlan.extras.join(", ") : t("无需下载新依赖"),
      ),
      confirmLabel: t("开始准备"),
    });
    if (!ok) return;
    setPrepBusy(true);
    try {
      const job = await apiPost<FeaturePrepareJob>("/api/admin/features/prepare", {
        action: "start",
        version: prepPlan.version,
        scenes: draft ?? features.scenes,
        enabled: features.enabled,
        semantic: prepPlan.semantic,
      });
      setPrepJob(job);
      if (job.state === "completed") void loadFeatures();
      setPrepPlan(null);
      setDraft(null);
      toast(t("已提交组件准备任务"));
      announce(t("已提交组件准备任务"));
    } catch (err) {
      if (isVersionConflict(err)) {
        setPrepPlan(null);
      }
      showError(err);
    } finally {
      setPrepBusy(false);
    }
  };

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

  const handleResumePrep = async () => {
    if (!prepJob?.operation_id || !prepJob.version) return;
    setPrepBusy(true);
    try {
      const job = await apiPost<FeaturePrepareJob>("/api/admin/features/prepare", {
        action: "resume",
        operation_id: prepJob.operation_id,
        version: prepJob.version,
      });
      setPrepJob(job);
      toast(t("已续办组件准备任务"));
    } catch (err) {
      if (isVersionConflict(err)) {
        setPrepPlan(null);
      }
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
  const choices = draft ?? features.scenes;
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
    off: { label: t("未选"), tone: "neutral" },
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
    off: t("当前场景不需要"),
    explicit: t("手动保留"),
    auto: t("沿用已有配置"),
    scene: t("所选场景需要"),
    dependency: t("其他组件依赖"),
  };

  const updateBusy =
    live.status?.update?.state === "running" || live.status?.update?.state === "restarting";
  const allComponents = Object.entries(features.components);
  const remaining = allComponents.filter(([, c]) => c.selected && !["running", "standby"].includes(c.state ?? ""));
  const visibleComponents = allComponents.filter(([, comp]) => {
    if (filter === "selected") return comp.selected;
    if (filter === "unselected") return !comp.selected;
    return true;
  });

  const canCancel = prepJob?.state === "queued" || prepJob?.state === "preparing";
  const canResume =
    prepJob?.state === "interrupted" || prepJob?.state === "cancelled" || prepJob?.state === "failed";

  return (
    <div className="space-y-4">
      <Card
        title={<span className="flex items-center gap-2"><LocketLogo className="h-10 w-10" />{t("想让小松鼠帮你做什么？")}</span>}
        subtitle={t("可多选。先预览，再应用。录音、共享、云端服务仍需单独授权。")}
        actions={<Button size="sm" variant="ghost" disabled={saving || prepBusy || jobActive} onClick={() => void handleCoreOnly()}>{t("仅保留核心")}</Button>}
      >
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {Object.entries(scenes).map(([id, label]) => {
            const selected = choices.includes(id);
            const [icon, hint] = sceneHints[id];
            return (
              <button key={id} type="button" disabled={saving || prepBusy || jobActive}
                aria-pressed={selected}
                className={`cursor-pointer rounded-xl border p-3 text-left transition-colors hover:border-[var(--accent)] disabled:opacity-60 ${selected ? "border-[var(--accent)] bg-[var(--accent-soft)]" : "border-[var(--border-hairline)]"}`}
                onClick={() => {
                  setDraft(toggleItem(choices.filter(key => key !== "auto"), id));
                  setPrepPlan(null);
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
          {jobActive ? t("当前设置尚未生效，完成后会自动刷新。") : draft ? t("已选 {0} 个场景，尚未应用", draft.length) : choices.includes("auto") ? t("沿用已有配置") : t("已应用 {0} 个场景", choices.length)}
          {draft && <Button size="sm" variant="ghost" disabled={prepBusy} onClick={() => { setDraft(null); setPrepPlan(null); }}>{t("撤销选择")}</Button>}
        </p>
        {!draft && !jobActive && <div className="flex flex-wrap items-center gap-2">
          {choices.some(key => sceneHints[key]) && <span className="text-xs text-[var(--text-muted)]">{t("接下来可以")}</span>}
          {choices.filter(key => sceneHints[key]).map(key => (
            <Button key={key} size="sm" onClick={() => navigateTo(sceneHints[key][2])}>{scenes[key]} →</Button>
          ))}
        </div>}
      </Card>

      <Card
        title={t("准备所需组件")}
        subtitle={t("查看新增和停用的组件。模型文件可稍后在对应设置中下载。")}
      >
        <div className="space-y-3">
          <CheckboxRow
            checked={prepSemantic}
            disabled={prepBusy || jobActive}
            onChange={v => { setPrepSemantic(v); setPrepPlan(null); }}
            label={t("同时准备内置语义检索运行库")}
          />

          <div className="flex flex-wrap items-center gap-2">
            <Button variant={prepPlan ? "default" : "primary"} disabled={prepBusy || saving || jobActive} onClick={() => void handlePreviewPrep()}>
              {prepBusy && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
              <span>{t("预览准备计划")}</span>
            </Button>
            {updateBusy && (
              <span className="text-xs text-[var(--warn-fg)]">
                {t("程序更新进行中，暂不可启动组件准备。")}
              </span>
            )}
          </div>

          {prepPlan && (
            <div role="status" className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 text-xs space-y-1.5">
              {prepPlan.selected && <p className="text-sm">{t("将使用")} · {prepPlan.selected.map(k => names[k] ?? k).join("、") || t("仅保留核心")}</p>}
              {!!prepPlan.removed?.length && <Banner tone="warn">{t("将停用")} · {prepPlan.removed.map(k => names[k] ?? k).join("、")}</Banner>}
              <div className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--text-muted)]">{t("待安装运行库")}</span>
                <span className="font-mono">{prepPlan.extras.length ? prepPlan.extras.join(", ") : t("无")}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--text-muted)]">{t("预计下载量")}</span>
                <span>{prepPlan.download_bytes === null ? t("未知") : fmtBytes(prepPlan.download_bytes)}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--text-muted)]">{t("可用磁盘空间")}</span>
                <span>{fmtBytes(prepPlan.free_bytes)}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--text-muted)]">{t("外部来源")}</span>
                <span>{prepPlan.outbound.length ? prepPlan.outbound.join(", ") : t("无")}</span>
              </div>
              <div className="flex flex-wrap justify-between gap-2">
                <span className="text-[var(--text-muted)]">{t("重启影响")}</span>
                <span>{prepPlan.restart.length ? prepPlan.restart.join(", ") : t("无需重启")}</span>
              </div>
              {prepPlan.docker && prepPlan.instructions && (
                <Banner tone="info">{prepPlan.instructions}</Banner>
              )}
            </div>
          )}

          <div className="flex flex-wrap gap-2">
            {prepPlan && (!prepPlan.docker || !prepPlan.extras.length) && (
              <Button
                variant="primary"
                disabled={prepBusy || jobActive || updateBusy || saving}
                onClick={() => void handleStartPrep()}
              >
                <span>{t("保存场景并准备组件")}</span>
              </Button>
            )}
            {draft && prepPlan && prepPlan.extras.length > 0 && (
              <Button disabled={prepBusy || saving || jobActive || updateBusy}
                onClick={() => void saveFeatures({ scenes: draft }, t("已保存场景"))}>
                {t("只保存场景，稍后安装")}
              </Button>
            )}
          </div>
          {jobActive && progressError && <Banner tone="warn">{t("暂时无法刷新进度，正在重试。")}</Banner>}
          {prepJob?.operation_id && (
            <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 p-3 text-xs space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-mono">
                  {t("准备任务")} #{prepJob.operation_id.slice(0, 8)}
                </span>
                <Badge
                  tone={
                    prepJob.state === "completed"
                      ? "ok"
                      : prepJob.state === "failed" || prepJob.state === "interrupted"
                        ? "bad"
                        : prepJob.state === "cancelled"
                          ? "warn"
                          : "accent"
                  }
                >
                  {prepJob.cancel_requested && jobActive
                    ? t("正在取消…")
                    : prepJob.state === "queued"
                      ? t("排队中")
                      : prepJob.state === "preparing"
                        ? t("准备依赖中")
                        : prepJob.state === "applying"
                          ? t("应用中")
                          : prepJob.state === "completed"
                            ? t("已完成")
                            : prepJob.state === "cancelled"
                              ? t("已取消")
                              : prepJob.state === "interrupted"
                                ? t("已中断")
                                : prepJob.state === "failed"
                                  ? t("失败")
                                  : prepJob.state}
                </Badge>
              </div>
              {prepJob.reason && (
                <p className="m-0 text-[var(--bad-fg)]">
                  {t("原因")}：{prepJob.reason}
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                {canCancel && (
                  <Button size="sm" disabled={prepBusy || prepJob.cancel_requested} onClick={() => void handleCancelPrep()}>
                    <Square className="h-3 w-3" aria-hidden="true" />
                    <span>{prepJob.cancel_requested ? t("取消已请求") : t("取消任务")}</span>
                  </Button>
                )}
                {canResume && !draft && (
                  <Button size="sm" variant="primary" disabled={prepBusy || updateBusy} onClick={() => void handleResumePrep()}>
                    <Play className="h-3 w-3" aria-hidden="true" />
                    <span>{t("续办准备")}</span>
                  </Button>
                )}
              </div>
            </div>
          )}
        </div>
      </Card>
      {!draft && !jobActive && remaining.length > 0 && (
        <Card title={t("还差这几步")}>
          {remaining.map(([key, c]) => (
            <div key={key} className="flex flex-wrap items-center gap-2 py-1 text-sm">
              {names[key] ?? key}<Badge tone="warn">{stateLabels[c.state ?? ""]?.label ?? t("未知")}</Badge>
              {COMPONENT_LINKS[key] && <Button className="ml-auto" size="sm" onClick={() => navigateTo(COMPONENT_LINKS[key])}>{t("查看设置")} →</Button>}
            </div>
          ))}
        </Card>
      )}
      <details className="lk-details">
        <summary className="cursor-pointer">{t("高级设置 · 当前组件与手动选择")}</summary>
        <Card
        title={t("组件与运行状态")}
        actions={
          <div className="flex flex-wrap gap-1">
            {(
              [
                ["all", t("全部")],
                ["selected", t("已选择")],
                ["unselected", t("未选择")],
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
            const st = stateLabels[comp.state ?? ""] ?? { label: comp.state || t("未知"), tone: "neutral" as BadgeTone };
            const manual = features.enabled.includes(key);
            const canToggleManual = ["transcription", "mic", "devices", "voiceprint", "images"].includes(key);
            const settingsHref = COMPONENT_LINKS[key];
            return (
              <div key={key} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-[var(--text-primary)]">
                      {names[key] ?? key}
                    </span>
                    <Badge tone={st.tone}>{st.label}</Badge>
                    {!comp.installed && comp.extra && (
                      <span className="font-mono text-xs text-[var(--warn-fg)]">
                        extra: {comp.extra}
                      </span>
                    )}
                  </div>
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {reasonLabels[comp.reason ?? ""] ?? comp.reason ?? ""}
                    {comp.last_error ? ` · ${comp.last_error}` : ""}
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {canToggleManual && (
                    <Button
                      size="sm"
                      disabled={saving || prepBusy || jobActive || !!draft}
                      variant={manual ? "primary" : "default"}
                      onClick={() => void saveFeatures({ enabled: toggleItem(features.enabled, key) })}
                    >
                      {manual ? t("取消手动保留") : t("手动保留")}
                    </Button>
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

function OrganizePanel({ live, active }: { live: LiveStatusState; active: boolean }) {
  const { t, tb } = useI18n();
  const { isOwner } = useConsole();
  const confirm = useConfirm();
  const { toast } = useToast();
  const act = useConsoleAction(live);

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  const [vocabText, setVocabText] = useState("");
  const [focusText, setFocusText] = useState("");
  const [ignoreText, setIgnoreText] = useState("");
  const [gapMinutes, setGapMinutes] = useState("15");
  const [savingInsights, setSavingInsights] = useState(false);
  const [savingRules, setSavingRules] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [next, feat] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        isOwner ? apiGet<FeatureState>("/api/admin/features").catch(() => null) : Promise.resolve(null),
      ]);
      setSettings(next);
      setFeatures(feat);
      if (next.summarize) {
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
    const ok = await confirm({
      title: t("停用大模型"),
      message: t("停用后记忆整理、摘要与问答将暂停，已有记录和录音转写仍保留。"),
      confirmLabel: t("停用大模型"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/llm/disable", {}), t("已关闭"));
    await loadData();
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
      await loadData();
    } finally {
      setSavingRules(false);
    }
  };

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;
  if (!settings) return <SkeletonCard lines={4} />;

  const tasks: Record<string, string> = {
    ask: t("问答"),
    summary: t("记忆摘要"),
    organize: t("事实整理"),
    dimensions: t("单条线索提取"),
  };

  return (
    <div className="space-y-4">
      <Card
        title={t("记忆整理模型")}
        actions={
          <div className="flex items-center gap-2">
            {modeBadge(settings.llm.enabled ? (settings.llm.is_local ? "local" : "cloud") : "off", t)}
            {settings.llm.enabled && (
              <Button size="sm" variant="danger-ghost" onClick={() => void handleDisableLlm()}>
                <span>{t("停用")}</span>
              </Button>
            )}
          </div>
        }
        subtitle={
          settings.llm.enabled
            ? `${tb(settings.llm.provider)} · ${settings.llm.model} · ${settings.llm.base_url || t("默认地址")}`
            : t("尚未启用推理模型。选择本机或兼容服务端点后测试并启用。")
        }
      >
        <LlmConfigForm settings={settings} live={live} onSaved={() => void loadData()} />
      </Card>

      {features?.routes && (
        <Card title={t("任务路由（只读）")} subtitle={t("各任务当前生效的推理模型与主机分配。")}>
          <div className="divide-y divide-[var(--border-hairline)] text-sm">
            {Object.entries(features.routes).map(([name, routeInfo]) => (
              <div key={name} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span className="font-medium text-[var(--text-primary)]">{tasks[name] ?? name}</span>
                <span className="font-mono text-xs text-[var(--text-muted)] break-all">
                  {routeInfo.configured
                    ? [routeInfo.local ? t("本地") : t("云端"), routeInfo.host, routeInfo.model]
                        .filter(Boolean)
                        .join(" · ")
                    : t("未配置")}
                </span>
              </div>
            ))}
          </div>
        </Card>
      )}

      {features && isOwner && <Card title={t("主动洞察")}>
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
      </Card>}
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
              onChange={(e) => setVocabText(e.target.value)}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("重点关注")}</span>
            <textarea
              rows={2}
              className="lk-input w-full text-sm"
              value={focusText}
              onChange={(e) => setFocusText(e.target.value)}
            />
          </label>
          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("忽略内容")}</span>
            <textarea
              rows={2}
              className="lk-input w-full text-sm"
              value={ignoreText}
              onChange={(e) => setIgnoreText(e.target.value)}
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
              onChange={(e) => setGapMinutes(e.target.value)}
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
  );
}

export function MediaPanel({ live, active, section = "search" }: { live: LiveStatusState; active: boolean; section?: "search" | "speaker" | "tts" }) {
  const { t } = useI18n();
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

  const search = live.searchSettings ?? fetchedSearch;

  useEffect(() => {
    if (!viewActive || !active) return;
    if (!search || search.state !== "downloading" || live.connected) return;
    const timer = window.setInterval(() => {
      apiGet<SearchSettings>("/api/admin/search_settings")
        .then((next) => setFetchedSearch(next))
        .catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
  }, [search, live.connected, viewActive, active]);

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
      await act(
        () => apiPost("/api/admin/features/search-model", { directory: dir, version }),
        t("已启动候选向量索引切换，完成前保留旧索引"),
      );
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
            {features.narrators.includes("desktop") && (
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <input
                  className="lk-input min-w-0 flex-1 text-sm"
                  maxLength={500}
                  placeholder={t("输入要朗读的文字")}
                  aria-label={t("输入要朗读的文字")}
                  value={sample}
                  onChange={(e) => setSample(e.target.value)}
                />
                <Button disabled={saving || !sample.trim()} onClick={() => void readSample()}>
                  {t("朗读")}
                </Button>
                <Button disabled={saving} variant="ghost" onClick={() => audio.current?.pause()}>
                  {t("停止")}
                </Button>
                <audio ref={audio} />
              </div>
            )}
          </div>
        )}
      </Card>}

      {section !== "search" && <Card
        title={t("可选语音模型")}
        subtitle={t("仅在需要时下载。已有兼容模型可在服务端配置本地路径。")}
      >
        <div className="flex flex-wrap gap-2">
          {[section].map((kind) => (
            <Button
              key={kind}
              disabled={
                !isOwner ||
                audioDownload !== null ||
                (kind === "tts" && (!features?.narrators.length || settings.tts.provider !== "local"))
              }
              onClick={() => void downloadAudio(kind)}
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              {audioDownload === kind
                ? t("正在下载模型")
                : kind === "speaker"
                  ? t("下载声纹模型（约 28 MB）")
                  : t("下载语音合成模型（约 170 MB）")}
            </Button>
          ))}
        </div>
      </Card>}
    </div>
  );
}
