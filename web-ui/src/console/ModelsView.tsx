import { useCallback, useEffect, useRef, useState } from "react";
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

type FeatureState = {
  scenes: string[];
  enabled: string[];
  narrators: string[];
  devices: { id: string; name: string }[];
  components: Record<string, { selected: boolean; installed: boolean; extra: string; state?: string; last_error?: string; recovery?: string; configured?: boolean; loaded?: boolean }>;
  routes: Record<string, { configured: boolean; local: boolean; host: string; model: string }>;
};

function toggle(items: string[], key: string) {
  return items.includes(key) ? items.filter((item) => item !== key) : [...items, key];
}

function MediaSettings({ live }: { live: LiveStatusState }) {
  const { t } = useI18n();
  const act = useConsoleAction(live);
  const viewActive = useViewActive();
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const [saving, setSaving] = useState(false);
  const [sample, setSample] = useState("");
  const audio = useRef<HTMLAudioElement | null>(null);
  const [fetchedSearch, setFetchedSearch] = useState<SearchSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [audioDownload, setAudioDownload] = useState<string | null>(null);
  const [busySearch, setBusySearch] = useState(false);
  const [searchEnabledOverride, setSearchEnabledOverride] = useState<boolean | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [next, search, state] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<SearchSettings>("/api/admin/search_settings").catch(() => null),
        apiGet<FeatureState>("/api/admin/features").catch(() => null),
      ]);
      setSettings(next);
      setFeatures(state);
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

  const downloadAudio = async (kind: "speaker" | "tts") => {
    if (audioDownload) return;
    setAudioDownload(kind);
    try {
      await act(() => apiPost("/api/admin/audio_model/download", { kind }), t("模型已就绪"));
    } finally {
      setAudioDownload(null);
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

  useEffect(() => {
    if (!viewActive) audio.current?.pause();
    return () => audio.current?.pause();
  }, [viewActive]);

  const save = async (update: Partial<FeatureState>) => {
    setSaving(true);
    audio.current?.pause();
    try {
      const next = await act(() => apiPost<FeatureState>("/api/admin/features", update));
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
  const scenes: Record<string, string> = {
    agent: t("跨 Agent 协作"), meetings: t("会议转写"), library: t("图片目录索引"),
    conversation: t("设备语音接入"), companion: t("日常跟进"),
  };
  const names: Record<string, string> = {
    transcription: t("语音转写"), mic: t("电脑麦克风"), devices: t("设备语音接入"),
    voiceprint: t("声纹识别"), images: t("图片目录索引"), semantic: t("语义检索"), tts: t("语音讲述"),
  };
  const tasks: Record<string, string> = {
    ask: t("问答"), summary: t("记忆摘要"), organize: t("事实整理"), dimensions: t("单条线索提取"),
  };
  const terminals = [{ id: "desktop", name: t("控制台朗读") }, ...(features?.devices ?? [])];
  const states: Record<string, string> = {
    off: t("已停用"), unconfigured: t("未配置"), running: t("运行中"),
    standby: t("待命"), missing_runtime: t("缺少运行库"),
  };
  const missing = Object.entries(features?.components ?? {}).filter(([, c]) => c.selected && !c.installed);
  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;
  if (!settings) return <SkeletonCard lines={3} />;

  const mb = (bytes?: number) => `${Math.round((bytes ?? 0) / 1048576)} MB`;
  const searchPct =
    search?.total_bytes && search.total_bytes > 0
      ? Math.min(99, Math.floor((100 * (search.done_bytes ?? 0)) / search.total_bytes))
      : 0;

  return (
    <div className="space-y-4">
      {features && <>
        <Card title={t("场景与组件")}>
          <p className="mb-3 text-sm text-[var(--text-muted)]">{t("场景可多选。关闭场景后，其他场景依赖或手动保留的组件仍然可用。")}</p>
          {features.scenes.includes("auto") && <p className="mb-3 text-sm">{t("当前沿用已有配置。选择场景后改为手动管理。")}</p>}
          <div className="flex flex-wrap gap-2">
            {Object.entries(scenes).map(([id, label]) =>
              <Button key={id} size="sm" disabled={saving} variant={features.scenes.includes(id) ? "primary" : "ghost"}
                onClick={() => save({ scenes: toggle(features.scenes.filter(s => s !== "auto"), id) })}>{label}</Button>)}
            <Button size="sm" variant="ghost" disabled={saving}
              onClick={() => save({ scenes: ["agent"], enabled: [], narrators: [] })}>{t("仅保留核心")}</Button>
          </div>
          <h3 className="mb-3 mt-5 text-sm">{t("额外保留的组件")}</h3>
          <div className="grid gap-3 sm:grid-cols-2">
            {["transcription", "mic", "devices", "voiceprint", "images"].map(id =>
              <Switch key={id} checked={features.enabled.includes(id)} disabled={saving}
                label={names[id]} onChange={() => save({ enabled: toggle(features.enabled, id) })} />)}
          </div>
          <h3 className="mb-2 mt-5 text-sm">{t("已选功能")}</h3>
          <dl className="space-y-2 text-sm">
            {Object.entries(features.components).filter(([, c]) => c.selected).map(([key, c]) =>
              <div key={key} className="flex flex-wrap justify-between gap-2">
                <dt>{names[key]}</dt>
                <dd className="text-[var(--text-muted)]">{states[c.state ?? ""] ?? "—"}</dd>
                {c.last_error && <dd className="w-full">{t("部分任务失败，请检查任务列表")} <code>{c.recovery}</code></dd>}
              </div>)}
          </dl>
          {missing.length > 0 && <div className="mt-3 text-sm text-[var(--text-muted)]">
            {t("缺少运行库。在服务端目录安装后重启，不会自动下载模型。")}
            <code className="mt-2 block break-all">uv sync --locked --no-dev --inexact {Array.from(new Set(missing.map(([, c]) => c.extra))).map(x => "--extra " + x).join(" ")}</code>
          </div>}
        </Card>
        <Card title={t("终端语音讲述")}>
          <p className="mb-3 text-sm">{settings.tts.provider === "local" ? t("使用本地语音合成模型。") :
            t("启用后，讲述文字将发送至 {0}", settings.tts.cloud_host)}</p>
          <div className="grid gap-3 sm:grid-cols-2">
            {terminals.map(({ id, name }) => <Switch key={id} label={name} disabled={saving}
              checked={features.narrators.includes(id)} onChange={() => save({ narrators: toggle(features.narrators, id) })} />)}
          </div>
          {features.narrators.includes("desktop") && <div className="mt-4 flex flex-wrap gap-2">
            <input className="min-w-0 flex-1 rounded border bg-transparent px-3 text-sm" maxLength={500}
              placeholder={t("输入要朗读的文字")} aria-label={t("输入要朗读的文字")} value={sample} onChange={e => setSample(e.target.value)} />
            <Button disabled={saving || !sample.trim()} onClick={readSample}>{t("朗读")}</Button>
            <Button disabled={saving} variant="ghost" onClick={() => audio.current?.pause()}>{t("停止")}</Button>
            <audio ref={audio} />
          </div>}
        </Card>
        <Card title={t("模型任务分配")}>
          {Object.entries(features.routes).map(([name, route]) => <div key={name} className="flex flex-wrap justify-between gap-2 py-1 text-sm">
            <span>{tasks[name]}</span><span className="break-all">{route.configured ?
              [route.local ? t("本地") : t("云端"), route.host, route.model].join(" · ") : t("未配置")}</span>
          </div>)}
        </Card>
      </>}
      <Card title={t("可选语音模型")}>
        <p className="mb-3 text-sm text-[var(--text-muted)]">
          {t("仅在需要时下载。已有兼容模型可在服务端配置本地路径。")}
        </p>
        <div className="flex flex-wrap gap-2">
          {(["speaker", "tts"] as const).map((kind) => (
            <Button key={kind} disabled={audioDownload !== null || (kind === "tts" && (!features?.narrators.length || settings.tts.provider !== "local"))} onClick={() => downloadAudio(kind)}>
              <Download className="h-4 w-4" aria-hidden="true" />
              {audioDownload === kind ? t("正在下载模型") :
                kind === "speaker" ? t("下载声纹模型（约 28 MB）") : t("下载语音合成模型（约 170 MB）")}
            </Button>
          ))}
        </div>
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

            {search.state === "error" && search.custom && <Banner tone="bad">{search.error}</Banner>}
            {search.state === "error" && !search.custom && (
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

            {!search.custom && (search.state === "missing" || search.state === "error") && (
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
