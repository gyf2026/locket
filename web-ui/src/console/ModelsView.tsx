import { ConsoleLoadError } from "./ConsoleLoadError";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, Download, PowerOff, Search, Sparkles } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { KeepAlive } from "../components/KeepAlive";
import { useConfirm } from "../components/ConfirmDialog";
import { SegmentedControl } from "../components/SegmentedControl";
import { Skeleton, SkeletonCard } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { CaptureView } from "./CaptureView";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { parseNumber, splitTags } from "../lib/format";
import type { SearchSettings, SettingsResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { CONSOLE_TABS } from "../lib/nav";
import { navigateTo, type ParsedRoute } from "../router";
import { LlmConfigForm } from "./LlmConfigForm";
import { OrganizeControl } from "./OrganizeControl";
import { modeBadge, useConsoleAction } from "./consoleHelpers";

export interface ModelsViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
}

export function ModelsView({ route, live }: ModelsViewProps) {
  const { t, tb } = useI18n();
  const confirm = useConfirm();
  const { toast } = useToast();
  const act = useConsoleAction(live);
  const queryTab = route.params.get("tab");
  const activeTab = queryTab === "asr" || queryTab === "voice" || queryTab === "media" ? queryTab : "llm";

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [fetchedSearch, setFetchedSearch] = useState<SearchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busySwitch, setBusySwitch] = useState<string | null>(null);
  const [busySearch, setBusySearch] = useState(false);
  const [vocabText, setVocabText] = useState("");
  const [focusText, setFocusText] = useState("");
  const [ignoreText, setIgnoreText] = useState("");
  const [gapMinutes, setGapMinutes] = useState("15");
  const [savingRules, setSavingRules] = useState(false);
  // 乐观更新：切换服务商和语义检索开关先改界面，请求失败再回滚。
  const [providerOverride, setProviderOverride] = useState<string | null>(null);
  const [searchEnabledOverride, setSearchEnabledOverride] = useState<boolean | null>(null);

  const openrouterOk = route.params.get("openrouter") === "ok";

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [s, searchRes] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null),
      ]);
      setSettings(s);
      if (s.summarize) {
        setVocabText((s.summarize.vocabulary || []).join("、"));
        setFocusText(s.summarize.focus || "");
        setIgnoreText(s.summarize.ignore || "");
        setGapMinutes(String(s.summarize.window_gap_minutes ?? 15));
      }
      if (searchRes) setFetchedSearch(searchRes);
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

  const search = live.searchSettings ?? fetchedSearch;

  // Fallback polling when search model is downloading and SSE isn't active
  useEffect(() => {
    if (!search || search.state !== "downloading" || live.connected) return;
    const timer = window.setInterval(() => {
      apiGet<SearchSettings>("/api/admin/search_settings")
        .then((next) => setFetchedSearch(next))
        .catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
  }, [search, live.connected]);

  const handleDisableLlm = async () => {
    const ok = await confirm({
      title: t("停用大模型"),
      message: t("这也会停用网页与小智的记忆问答。录音和转写仍会继续保存。"),
      confirmLabel: t("停用大模型"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/llm/disable", {}), t("已关闭"));
    await loadData();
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

  const handleSearchToggle = async (enabled: boolean) => {
    if (busySearch) return;
    setSearchEnabledOverride(enabled);
    setBusySearch(true);
    try {
      // 开关本身就是反馈，不再弹提示。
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

  // 服务端推来的状态追上乐观值后清掉覆盖，避免两套状态并存。
  useEffect(() => {
    setSearchEnabledOverride((prev) => (prev !== null && search?.enabled === prev ? null : prev));
  }, [search?.enabled]);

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
      gapMinutes !== String(saved.window_gap_minutes ?? 15)
    );
  }, [settings, vocabText, focusText, ignoreText, gapMinutes]);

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

  const handleSaveRules = async () => {
    const gap = parseNumber(gapMinutes);
    if (gap === null) {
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

  if (loading && !settings) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-6 w-40" />
        <SkeletonCard lines={3} />
        <SkeletonCard lines={4} />
      </div>
    );
  }

  if (!settings) return null;

  const llm = settings.llm;
  const currentProvider = providerOverride ?? llm.provider;
  const currentPresetName =
    llm.presets.find((p) => p.id === currentProvider)?.name || currentProvider || t("自定义");
  const consented = llm.presets.filter((p) => (p.consented && p.key.set) || p.local);
  const quickSwitchTargets = consented.filter((p) => !p.local);

  const mb = (bytes?: number) => `${Math.round((bytes ?? 0) / 1048576)} MB`;
  const searchPct =
    search?.total_bytes && search.total_bytes > 0
      ? Math.min(99, Math.floor((100 * (search.done_bytes ?? 0)) / search.total_bytes))
      : 0;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("模型与处理")}</h1>
        <SegmentedControl
          value={activeTab}
          ariaLabel={t("模型与处理")}
          className="max-w-full flex-wrap"
          onChange={(tab) => navigateTo(`#/console/models?tab=${tab}`)}
          options={(CONSOLE_TABS.models ?? []).map((tab) => ({ value: tab.tab, label: t(tab.label) }))}
        />
      </div>

      <KeepAlive active={activeTab === "asr" || activeTab === "voice"}>
        <CaptureView section={activeTab === "voice" ? "voice" : "asr"} live={live} />
      </KeepAlive>

      {activeTab === "llm" && <>
      {openrouterOk && (
        <Banner tone="info">
          {t("OpenRouter 登录成功,密钥已保存。请选择模型、测试并保存。")}
        </Banner>
      )}

      {/* Current LLM */}
      <Card
        title={t("当前")}
        actions={
          llm.enabled ? (
            <Button variant="danger" size="sm" onClick={handleDisableLlm}>
              <PowerOff className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("停用大模型")}</span>
            </Button>
          ) : undefined
        }
      >
        {llm.enabled ? (
          <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-2 text-sm">
            <dt className="text-[var(--text-muted)]">{t("服务商")}</dt>
            <dd className="m-0 font-medium">{tb(currentPresetName)}</dd>
            <dt className="text-[var(--text-muted)]">{t("模型")}</dt>
            <dd className="m-0 font-mono text-xs self-center">{llm.model}</dd>
            <dt className="text-[var(--text-muted)]">{t("位置")}</dt>
            <dd className="m-0">{modeBadge(llm.is_local ? "local" : "cloud", t)}</dd>
            <dt className="text-[var(--text-muted)]">{t("密钥")}</dt>
            <dd className="m-0 font-mono text-xs self-center text-[var(--text-muted)]">
              {llm.key.set ? llm.key.hint : t("无")}
            </dd>
          </dl>
        ) : (
          <p className="m-0 text-sm text-[var(--text-muted)]">
            {t("还没有配置。没有模型时转写照常保存,但不会整理成摘要和交谈记忆。")}
          </p>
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

      {llm.enabled && (
        <Card title={t("记忆整理")}>
          <OrganizeControl enabled={llm.enabled} live={live} onOrganized={() => void loadData()} />
        </Card>
      )}

      {/* Summarize rules & vocabulary */}
      <Card
        title={
          <span className="flex items-center gap-1.5">
            <Sparkles className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            <span>{t("整理规则与专有名词词表")}</span>
          </span>
        }
        subtitle={t("调整整理时的关注重点、忽略内容与分段间隔；保存后立即热生效，无需重启。")}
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

          <div className="flex flex-wrap items-center gap-3">
            <Button
              variant="primary"
              disabled={savingRules || !rulesDirty}
              onClick={() => void handleSaveRules()}
            >
              {t("保存整理规则")}
            </Button>
            {rulesDirty && (
              <span className="text-xs text-[var(--text-muted)]">{t("有未保存的修改")}</span>
            )}
          </div>
        </div>
      </Card>

      {/* Provider configuration */}
      {llm.enabled ? (
        <details open={openrouterOk} className="lk-card overflow-hidden">
          <summary className="flex cursor-pointer items-center justify-between px-4 py-3.5 text-base font-semibold select-none sm:px-5">
            <span>{t("配置服务商")}</span>
            <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
          </summary>
          <div className="border-t border-[var(--border-hairline)] p-4 sm:p-5">
            <LlmConfigForm
              settings={settings}
              live={live}
              initialProviderId={openrouterOk ? "openrouter" : llm.provider || llm.default}
              onSaved={() => void loadData()}
            />
          </div>
        </details>
      ) : (
        <Card title={t("配置服务商")}>
          <LlmConfigForm
            settings={settings}
            live={live}
            initialProviderId={openrouterOk ? "openrouter" : llm.provider || llm.default}
            onSaved={() => void loadData()}
          />
        </Card>
      )}

      </>}

      {activeTab === "media" && <>
        <Card title={t("小智语音播报")}>
          <span className="text-sm">{settings.tts.provider === "local"
            ? t("本地 MeloTTS。首次使用时按需下载模型。")
            : t("云端语音合成 {0}", settings.tts.cloud_host || "")}</span>
          <p className="mb-0 mt-2 text-xs text-[var(--text-muted)]">
            {t("小智的问答复用本页的大模型设置。录音和转写无需语音合成。")}
          </p>
        </Card>
      {/* Semantic search */}
      {search && (
        <Card
          title={
            <span className="flex items-center gap-1.5">
              <Search className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
              <span>{t("语义检索")}</span>
            </span>
          }
          subtitle={t(
            "按意思查找记忆:换一种说法、换一种语言也能找到。向量模型在本机运行,记忆不会发送出去。",
          )}
        >
          <div className="space-y-3">
            <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
              <input
                type="checkbox"
                checked={searchEnabledOverride ?? search.enabled}
                disabled={busySearch}
                onChange={(e) => handleSearchToggle(e.target.checked)}
              />
              <span>{t("开启语义检索")}</span>
            </label>

            {search.state === "off" && (
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {t("已关闭,只用关键词检索。")}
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

            {search.state === "error" && (
              <Banner tone="bad">
                {t("下载模型失败:{0}", search.error || "")}{" "}
                {t("国内网络可以在「语音识别」页把下载源换成国内镜像后再试。")}
              </Banner>
            )}

            {search.state === "missing" && (
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {t("模型还没有下载(约 {0}),下载前只用关键词检索。", mb(search.total_bytes))}
              </p>
            )}

            {search.state !== "off" &&
              search.state !== "ready" &&
              search.state !== "downloading" &&
              search.state !== "error" &&
              search.state !== "missing" && (
                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("当前进程不提供语义检索。")}
                </p>
              )}

            {(search.state === "missing" || search.state === "error") && (
              <div>
                <Button disabled={busySearch} onClick={handleSearchDownload}>
                  <Download className="h-4 w-4" aria-hidden="true" />
                  <span>{search.state === "error" ? t("重试下载") : t("下载模型")}</span>
                </Button>
              </div>
            )}
          </div>
        </Card>
      )}
      </>}
    </div>
  );
}
