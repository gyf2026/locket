import { SaveRulesButton } from "../console/SaveRulesButton";
import { useCallback, useEffect, useMemo, useState } from "react";
import { MaterialFailures } from "./MaterialFailures";
import { ArrowRight, PowerOff, Sparkles } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { KeepAlive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonCard } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { AdminSessionGate } from "../console/AdminSessionGate";
import { ConsoleLoadError } from "../console/ConsoleLoadError";
import { ContextRulesEditor } from "../console/ContextRulesEditor";
import { LlmConfigForm } from "../console/LlmConfigForm";
import { MemoryRulesEditor } from "../console/MemoryRulesEditor";
import { modeBadge, useConsoleAction } from "../console/consoleHelpers";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { parseNumber, splitTags } from "../lib/format";
import type { SettingsResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";

interface OrganizeSettingsViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  onAuthenticated?: () => void;
}

export function OrganizeSettingsView({ route, live, onAuthenticated }: OrganizeSettingsViewProps) {
  const { t } = useI18n();

  return (
    <div className="space-y-4">
      <header className="border-b border-[var(--border-hairline)] pb-3">
        <h1 className="font-editorial m-0 text-2xl font-semibold tracking-tight">{t("录音整理设置")}</h1>
      </header>
      <AdminSessionGate onAuthenticated={onAuthenticated}>
        <MaterialFailures ignored />
        <OrganizeSettings route={route} live={live} />
      </AdminSessionGate>
    </div>
  );
}

function OrganizeSettings({ route, live }: Omit<OrganizeSettingsViewProps, "onAuthenticated">) {
  const { t, tb } = useI18n();
  const { toast } = useToast();
  const confirm = useConfirm();
  const act = useConsoleAction(live);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busySwitch, setBusySwitch] = useState<string | null>(null);
  const [providerOverride, setProviderOverride] = useState<string | null>(null);
  const [vocabText, setVocabText] = useState("");
  const [focusText, setFocusText] = useState("");
  const [ignoreText, setIgnoreText] = useState("");
  const [gapMinutes, setGapMinutes] = useState("15");
  const [settleMinutes, setSettleMinutes] = useState("3");
  const [intervalMinutes, setIntervalMinutes] = useState("10");
  const [savingRules, setSavingRules] = useState(false);
  const [disablingLlm, setDisablingLlm] = useState(false);
  const [rulesTab, setRulesTab] = useState<"llm" | "materials" | "vocab">("vocab");

  const callbackSucceeded = route.params.get("openrouter") === "ok";
  useEffect(() => {
    if (!callbackSucceeded) return;
    const [path, rawParams] = window.location.hash.split("?", 2);
    if (path !== "#/journal/settings") return;
    const params = new URLSearchParams(rawParams);
    if (!params.has("openrouter")) return;
    params.delete("openrouter");
    const query = params.toString();
    window.history.replaceState(null, "", query ? `${path}?${query}` : path);
  }, [callbackSucceeded]);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const next = await apiGet<SettingsResponse>("/api/admin/settings");
      setSettings(next);
      if (next.summarize) {
        setVocabText((next.summarize.vocabulary || []).join("、"));
        setFocusText(next.summarize.focus || "");
        setIgnoreText(next.summarize.ignore || "");
        setGapMinutes(String(next.summarize.window_gap_minutes ?? 15));
        setSettleMinutes(String(next.summarize.settle_minutes ?? 3));
        setIntervalMinutes(String(next.summarize.interval_minutes ?? next.general.summarize_interval_minutes ?? 10));
      }
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const handleDisableLlm = async () => {
    if (disablingLlm) return;
    const ok = await confirm({
      title: t("停用大模型"),
      message: t("这也会停用网页与小智的记忆问答。录音和转写仍会继续保存。"),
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

  const handleQuickSwitch = async (providerId: string) => {
    setProviderOverride(providerId);
    setBusySwitch(providerId);
    try {
      // 高亮位置本身就是反馈，不再弹提示。
      const res = await act(() => apiPost("/api/admin/llm/use", { provider: providerId }));
      if (res === null) {
        setProviderOverride(null);
        return;
      }
      await loadData();
      setProviderOverride(null);
    } finally {
      setBusySwitch(null);
    }
  };

  // 整理规则表单：有改动才亮保存按钮，并在旁边提示。
  const rulesDirty = useMemo(() => {
    const saved = settings?.summarize;
    if (!saved) return false;
    const vocab = splitTags(vocabText.replace(/\r?\n/g, ","));
    const savedVocab = saved.vocabulary || [];
    return (
      vocab.length !== savedVocab.length ||
      vocab.some((word, i) => word !== savedVocab[i]) ||
      focusText.trim() !== (saved.focus || "") ||
      ignoreText.trim() !== (saved.ignore || "") ||
      gapMinutes !== String(saved.window_gap_minutes ?? 15) ||
      settleMinutes !== String(saved.settle_minutes ?? 3) ||
      intervalMinutes !== String(saved.interval_minutes ?? 10)
    );
  }, [settings, vocabText, focusText, ignoreText, gapMinutes, settleMinutes, intervalMinutes]);

  const handleSaveRules = async (history: boolean) => {
    const gap = parseNumber(gapMinutes);
    const settle = parseNumber(settleMinutes);
    const interval = parseNumber(intervalMinutes);
    if (gap === null || settle === null || interval === null) {
      toast(t("请输入有效的数字"), true);
      return;
    }
    if (gap < 5 || gap > 120) {
      toast(t("整理间隔需在 5 到 120 分钟之间"), true);
      return;
    }
    if (settle < 1 || settle > 30) {
      toast(t("静默收束时间需在 1 到 30 分钟之间"), true);
      return;
    }
    if (interval < 1 || interval > 1440) {
      toast(t("后台整理检查周期需在 1 到 1440 分钟之间"), true);
      return;
    }
    setSavingRules(true);
    try {
      const vocab = splitTags(vocabText.replace(/\r?\n/g, ","));
      await act(
        () =>
          apiPost("/api/admin/summarize_rules", {
            vocabulary: vocab,
            reorganize_history: history,
            focus: focusText.trim(),
            ignore: ignoreText.trim(),
            window_gap_minutes: gap,
            settle_minutes: settle,
            interval_minutes: interval,
          }),
        t(history ? "规则已保存，已安排分批整理历史材料" : "整理规则已保存并立即生效"),
      );
      await loadData();
    } finally {
      setSavingRules(false);
    }
  };

  if (loadFailed && !settings) return <ConsoleLoadError retry={loadData} loading={loading} />;

  if (!settings) {
    return (
      <div className="space-y-4">
      <SkeletonCard lines={3} />
      <SkeletonCard lines={4} />
      </div>
    );
  }

  const llm = settings.llm;
  const currentProvider = providerOverride ?? llm.provider;
  const currentPresetName =
    llm.presets.find((p) => p.id === currentProvider)?.name || currentProvider || t("自定义");
  const consented = llm.presets.filter((p) => (p.consented && p.key.set) || p.local);
  const quickSwitchTargets = consented.filter((p) => !p.local);

  return (
    <div className="space-y-4">
      {callbackSucceeded && (
        <Banner tone="info">
          {t("OpenRouter 登录成功,密钥已保存。请选择模型、测试并保存。")}
        </Banner>
      )}

      {/* Current LLM */}
      <Card
        title={t("记忆整理与问答模型")}
        subtitle={t("备用模型、任务路由与主动洞察请前往控制台配置")}
        actions={
          <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/models?tab=organize")}>
            <span>{t("前往控制台配置模型")}</span>
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Button>
        }
      >
        {llm.enabled ? (
          <div className="space-y-3">
            <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
              <dt className="text-[var(--text-muted)]">{t("服务商")}</dt>
              <dd className="m-0 font-medium">{tb(currentPresetName)}</dd>
              <dt className="text-[var(--text-muted)]">{t("模型")}</dt>
              <dd className="m-0 min-w-0 break-all font-mono text-xs self-center">{llm.model}</dd>
              <dt className="text-[var(--text-muted)]">{t("位置")}</dt>
              <dd className="m-0">{modeBadge(llm.is_local ? "local" : "cloud", t)}</dd>
              <dt className="text-[var(--text-muted)]">{t("密钥")}</dt>
              <dd className="m-0 min-w-0 break-all font-mono text-xs self-center text-[var(--text-muted)]">
                {llm.key.set ? llm.key.hint : t("无")}
              </dd>
              {llm.fallback?.enabled && (
                <>
                  <dt className="text-[var(--text-muted)]">{t("备用模型")}</dt>
                  <dd className="m-0 min-w-0 break-all font-mono text-xs self-center">
                    {llm.fallback.model}
                    <span className="ml-1.5 font-sans text-[var(--text-muted)]">
                      {llm.fallback.same_endpoint
                        ? t("（复用主接入点）")
                        : `· ${llm.fallback.host || llm.fallback.base_url}`}
                    </span>
                  </dd>
                </>
              )}
            </dl>
            <div className="flex justify-end border-t border-[var(--border-hairline)] pt-2.5">
              <Button variant="danger-ghost" size="sm" disabled={disablingLlm || busySwitch !== null} onClick={handleDisableLlm}>
                <PowerOff className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("停用大模型")}</span>
              </Button>
            </div>
          </div>
        ) : (
          <EmptyState
            title={t("还没有配置")}
            description={t("没有模型时转写照常保存,但不会整理成摘要和交谈记忆。")}
            className="py-6"
          />
        )}
      </Card>

      {/* Quick switch */}
      {consented.length > 1 && quickSwitchTargets.length > 0 && (
        <Card
          title={t("快速切换")}
          subtitle={t(
            "这些服务商已经确认过隐私并保存了密钥,Agent 也可以通过 MCP 的 use_llm 在它们之间切换。",
          )}
        >
          <div className="flex flex-wrap gap-2">
            {quickSwitchTargets.map((preset) => (
              <Button
                key={preset.id}
                disabled={preset.id === currentProvider || busySwitch !== null}
                variant={preset.id === currentProvider ? "primary" : "default"}
                onClick={() => handleQuickSwitch(preset.id)}
              >
                {tb(preset.name)}
              </Button>
            ))}
          </div>
        </Card>
      )}

      {/* Provider configuration */}
      {llm.enabled ? (
        <details className="lk-details" open={callbackSucceeded}>
          <summary>
            <span>{t("配置服务商")}</span>
          </summary>
          <div className="border-t border-[var(--border-hairline)]">
            <LlmConfigForm
              settings={settings}
              live={live}
              initialProviderId={callbackSucceeded ? "openrouter" : llm.provider || llm.default}
              onSaved={() => void loadData()}
            />
          </div>
        </details>
      ) : (
        <Card title={t("配置服务商")}>
          <LlmConfigForm
            settings={settings}
            live={live}
            initialProviderId={callbackSucceeded ? "openrouter" : llm.provider || llm.default}
            onSaved={() => void loadData()}
          />
        </Card>
      )}

      {/* Unified rules section with tabs */}
      <section className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="m-0 flex items-center gap-1.5 text-base font-semibold">
            <Sparkles className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            <span>{t("整理规则")}</span>
          </h2>
          <SegmentedControl<"llm" | "materials" | "vocab">
            value={rulesTab}
            onChange={setRulesTab}
            ariaLabel={t("整理规则")}
            options={[
              { value: "llm", label: t("大模型整理规则") },
              { value: "materials", label: t("材料整理规则") },
              { value: "vocab", label: t("词表与分段间隔") },
            ]}
          />
        </div>

        <KeepAlive active={rulesTab === "llm"}>
          <MemoryRulesEditor />
        </KeepAlive>

        <KeepAlive active={rulesTab === "materials"}>
          <ContextRulesEditor />
        </KeepAlive>

        <KeepAlive active={rulesTab === "vocab"}>
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Sparkles className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("整理规则与专有名词词表")}</span>
              </span>
            }
            subtitle={t("模型负责按内容判断主题和章节，时间参数只用于等待录音收束与触发整理；保存后立即热生效，无需重启。")}
          >
            <div className="space-y-3">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("专有名词词表（逗号或换行分隔，帮助纠偏人名/项目名发音）")}
                </span>
                <textarea
                  rows={2}
                  value={vocabText}
                  onChange={(e) => setVocabText(e.target.value)}
                  placeholder={t("例如：Locket, SenseVoice, 老张")}
                  className="lk-input w-full resize-y text-sm"
                />
              </label>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">
                    {t("重点关注（可选）")}
                  </span>
                  <input
                    type="text"
                    maxLength={500}
                    value={focusText}
                    onChange={(e) => setFocusText(e.target.value)}
                    placeholder={t("例如：多保留行动项、时间节点与设计决策")}
                    className="lk-input w-full text-sm"
                  />
                </label>
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">
                    {t("忽略不整理（可选）")}
                  </span>
                  <input
                    type="text"
                    maxLength={500}
                    value={ignoreText}
                    onChange={(e) => setIgnoreText(e.target.value)}
                    placeholder={t("例如：日常寒暄、外卖取餐电话")}
                    className="lk-input w-full text-sm"
                  />
                </label>
              </div>

              <label className="block max-w-xs space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("分段静默间隔（分钟，5–120，默认 15）")}
                </span>
                <input
                  type="number"
                  min={5}
                  max={120}
                  value={gapMinutes}
                  onChange={(e) => setGapMinutes(e.target.value)}
                  className="lk-input w-full text-sm tabular-nums"
                />
              </label>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">{t("后台整理检查周期（分钟，1–1440，默认 10）")}</span>
                  <input type="number" min={1} max={1440} value={intervalMinutes} onChange={(e) => setIntervalMinutes(e.target.value)} className="lk-input w-full text-sm tabular-nums" />
                  <span className="block text-xs text-[var(--text-muted)]">{t("同时影响录音、上下文和工作记录整理任务的检查频率")}</span>
                </label>
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">{t("静默收束时间（分钟，1–30，默认 3）")}</span>
                  <input type="number" min={1} max={30} value={settleMinutes} onChange={(e) => setSettleMinutes(e.target.value)} className="lk-input w-full text-sm tabular-nums" />
                  <span className="block text-xs text-[var(--text-muted)]">{t("最后一段语音静默多久后才提交给模型整理")}</span>
                </label>
                <div className="space-y-1 text-xs text-[var(--text-muted)]">
                  <span className="font-medium text-[var(--text-primary)]">{t("语义分片")}</span>
                  <p className="m-0">{t("模型会根据内容、场景和说话人判断是否拆分章节。时间间隔用于控制整理批次，批次内部由模型决定主题边界。")}</p>
                </div>
              </div>

              <div className="flex flex-wrap items-center gap-3">
                <SaveRulesButton disabled={savingRules || !rulesDirty} onSave={handleSaveRules} />
                {rulesDirty && (
                  <span className="text-xs text-[var(--text-muted)]">{t("有未保存的修改")}</span>
                )}
              </div>
            </div>
          </Card>
        </KeepAlive>
      </section>
    </div>
  );
}
