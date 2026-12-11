import { useCallback, useEffect, useState } from "react";
import { Download, Search } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { KeepAlive, useViewActive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonCard } from "../components/Skeleton";
import { Switch } from "../components/Switch";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { CONSOLE_TABS } from "../lib/nav";
import type { SearchSettings, SettingsResponse } from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { CaptureView } from "./CaptureView";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { useConsoleAction } from "./consoleHelpers";

export interface ModelsViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  active: boolean;
}

export function ModelsView({ route, live, active }: ModelsViewProps) {
  const { t } = useI18n();
  const queryTab = route.params.get("tab");
  const activeTab = queryTab === "voice" || queryTab === "media" ? queryTab : "asr";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-3">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("模型与处理")}</h1>
        <SegmentedControl
          value={activeTab}
          ariaLabel={t("模型与处理")}
          className="max-w-full flex-wrap"
          onChange={(tab) => navigateTo(`#/console/models?tab=${tab}`)}
          options={(CONSOLE_TABS.models ?? []).map((tab) => ({ value: tab.tab, label: t(tab.label) }))}
        />
      </div>

      <KeepAlive active={active && activeTab !== "media"}>
        <CaptureView section={activeTab === "voice" ? "voice" : "asr"} live={live} visible={active && activeTab === "voice"} />
      </KeepAlive>
      <KeepAlive active={active && activeTab === "media"}>
        <MediaSettings live={live} />
      </KeepAlive>
    </div>
  );
}

function MediaSettings({ live }: { live: LiveStatusState }) {
  const { t } = useI18n();
  const act = useConsoleAction(live);
  const viewActive = useViewActive();
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [fetchedSearch, setFetchedSearch] = useState<SearchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [busySearch, setBusySearch] = useState(false);
  const [searchEnabledOverride, setSearchEnabledOverride] = useState<boolean | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [next, search] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null),
      ]);
      setSettings(next);
      if (search) setFetchedSearch(search);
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
    if (!viewActive) return;
    if (!search || search.state !== "downloading" || live.connected) return;
    const timer = window.setInterval(() => {
      apiGet<SearchSettings>("/api/admin/search_settings")
        .then((next) => setFetchedSearch(next))
        .catch(() => {});
    }, 1500);
    return () => window.clearInterval(timer);
  }, [search, live.connected, viewActive]);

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

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;
  if (!settings) return <SkeletonCard lines={3} />;

  const mb = (bytes?: number) => `${Math.round((bytes ?? 0) / 1048576)} MB`;
  const searchPct =
    search?.total_bytes && search.total_bytes > 0
      ? Math.min(99, Math.floor((100 * (search.done_bytes ?? 0)) / search.total_bytes))
      : 0;

  return (
    <div className="space-y-4">
      <Card title={t("小智语音播报")}>
        <span className="text-sm">{settings.tts.provider === "local"
          ? t("本地 MeloTTS。首次使用时按需下载模型。")
          : t("云端语音合成 {0}", settings.tts.cloud_host || "")}</span>
        <p className="mb-0 mt-2 text-xs text-[var(--text-muted)]">
          {t("小智的问答复用记忆仓库中的大模型设置。")}
        </p>
        <Button size="sm" variant="ghost" className="mt-2" onClick={() => navigateTo("#/journal/settings")}>
          {t("查看整理设置")}
        </Button>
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
            <Switch
              checked={searchEnabledOverride ?? search.enabled}
              disabled={busySearch}
              onChange={handleSearchToggle}
              label={t("开启语义检索")}
            />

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
    </div>
  );
}
