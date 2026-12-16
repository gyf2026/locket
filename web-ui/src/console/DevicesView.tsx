import { ConsoleLoadError } from "./ConsoleLoadError";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Cpu,
  ExternalLink,
  FileAudio,
  Globe,
  Laptop,
  Monitor,
  Pause,
  Play,
  QrCode,
  Radio,
  Settings2,
  Smartphone,
  Trash2,
  Upload,
  Wifi,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { KeepAlive, useViewActive } from "../components/KeepAlive";
import { Skeleton, SkeletonCard } from "../components/Skeleton";
import { Switch } from "../components/Switch";
import { useToast } from "../components/Toast";
import { UnderlineTabs } from "../components/UnderlineTabs";
import { UploadResult } from "../components/UploadResult";
import { useI18n } from "../i18n";
import { apiGet, apiIngestFile, apiPost, setAdminToken } from "../lib/api";
import { fmtTime, micStateLabel, parseNumber } from "../lib/format";
import { CONSOLE_TABS } from "../lib/nav";
import type {
  AccessStatus,
  AudioDevice,
  DeviceInfo,
  IngestResult,
  InputSourceStatus,
  PhoneAddResult,
  SettingsResponse,
  TokenInfo,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { useOptimistic } from "../lib/useOptimistic";
import { navigateTo, type ParsedRoute } from "../router";
import { DesktopSetup } from "./DesktopSetup";
import { inputDisplayName, inputStatusBadge, isPhoneToken, micStateTone, useConsoleAction, viaLabel } from "./consoleHelpers";

type DevicesTab =
  | "devices"
  | "capture"
  | "desktop"
  | "phone"
  | "xiaozhi"
  | "esp32"
  | "manage"
  | "network"
  | "public";

type NetworkSubTab = "network" | "public";

const CHILD_TABS = new Set<DevicesTab>(["capture", "desktop", "phone", "xiaozhi", "esp32", "manage"]);
const FIRMWARE_URL = "https://github.com/gyf2026/locket/tree/main/firmware/esp32s3-xingzhi-cube-1.54tft-wifi";

export interface DevicesViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  onRestart: () => Promise<void>;
}

function resolveTab(route: ParsedRoute): DevicesTab {
  const rawTab = route.params.get("tab");
  if (
    rawTab === "network" ||
    rawTab === "public" ||
    rawTab === "capture" ||
    rawTab === "desktop" ||
    rawTab === "phone" ||
    rawTab === "xiaozhi" ||
    rawTab === "esp32" ||
    rawTab === "manage"
  ) {
    return rawTab;
  }
  if (route.params.get("section") === "capture") {
    return "capture";
  }
  return "devices";
}

export function DevicesView({ route, live, onRestart }: DevicesViewProps) {
  const { t, tb, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);
  // 视图被隐藏时不轮询；切回前台后 effect 会重新拉一次。
  const viewActive = useViewActive();

  const activeTab = resolveTab(route);
  const isNetworkModule = activeTab === "network" || activeTab === "public";
  const isChildPage = CHILD_TABS.has(activeTab);
  const managedName = route.params.get("device") || "";

  // 记住设备主页滚动位置，从子页面返回「设备与采集」主页时通过 requestAnimationFrame 恢复。
  const savedScrollYRef = useRef(0);
  const shouldRestoreScrollRef = useRef(false);
  const prevTabRef = useRef<DevicesTab>(activeTab);

  useEffect(() => {
    const prevTab = prevTabRef.current;
    prevTabRef.current = activeTab;
    if (viewActive && activeTab === "devices" && (shouldRestoreScrollRef.current || CHILD_TABS.has(prevTab))) {
      shouldRestoreScrollRef.current = false;
      const targetY = savedScrollYRef.current;
      const rafId = window.requestAnimationFrame(() => {
        window.scrollTo(0, targetY);
      });
      return () => window.cancelAnimationFrame(rafId);
    }
  }, [activeTab, viewActive]);

  const navigateToChild = (hash: string) => {
    if (activeTab === "devices") {
      savedScrollYRef.current = window.scrollY;
    }
    navigateTo(hash);
  };

  const goBackToDevices = () => {
    shouldRestoreScrollRef.current = true;
    navigateTo("#/console/devices");
  };

  const openDevice = (name: string) =>
    navigateToChild(`#/console/devices?${new URLSearchParams({ tab: "manage", device: name })}`);

  const openCaptureSettings = () => navigateToChild("#/console/devices?tab=capture");

  const setTab = (next: DevicesTab) => {
    if (CHILD_TABS.has(next)) {
      navigateToChild(`#/console/devices?tab=${next}`);
    } else {
      navigateTo(`#/console/devices?tab=${next}`);
    }
  };

  const [devices, setDevices] = useState<DeviceInfo[]>([]);
  const [inputs, setInputs] = useState<InputSourceStatus[]>([]);
  const [phones, setPhones] = useState<TokenInfo[]>([]);
  const [desktops, setDesktops] = useState<TokenInfo[]>([]);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [audioDevices, setAudioDevices] = useState<AudioDevice[]>([]);
  const [voice, setVoice] = useState(false);
  const [busyInput, setBusyInput] = useState<string | null>(null);

  // 乐观值：点下去立刻换按钮文案，真实状态追上后自动清掉；请求失败时回滚。
  const [pausedOverride, setPausedOverride] = useState<Record<string, boolean>>({});
  useEffect(() => {
    setPausedOverride((prev) => {
      const names = Object.keys(prev);
      if (names.length === 0) return prev;
      const next = { ...prev };
      let changed = false;
      for (const name of names) {
        if (inputs.find((item) => item.name === name)?.paused === prev[name]) {
          delete next[name];
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [inputs]);

  const [access, setAccess] = useState<AccessStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const knownTokenNamesRef = useRef<Set<string>>(new Set());

  // Xiaozhi / ESP32 state
  const [setupBase, setSetupBase] = useState("");
  const [setupUrl, setSetupUrl] = useState("");
  const [generatingSetup, setGeneratingSetup] = useState(false);
  const setupRequest = useRef(0);
  const [approveVoice, setApproveVoice] = useState(false);
  const [approvalCode, setApprovalCode] = useState("");
  const [cacheMinutes, setCacheMinutes] = useState("");
  const [savingCache, setSavingCache] = useState(false);

  // Network & Public tab state
  const [funnelConfirm, setFunnelConfirm] = useState(false);
  const [ownerToken, setOwnerToken] = useState("");
  const [generatedOwnerToken, setGeneratedOwnerToken] = useState("");
  const [protecting, setProtecting] = useState(false);
  const [publicUrlInput, setPublicUrlInput] = useState("");
  const [dockerLanInput, setDockerLanInput] = useState("");

  // Phone tab state
  const [phoneName, setPhoneName] = useState("");
  const [phoneBase, setPhoneBase] = useState("");
  const [busyPhone, setBusyPhone] = useState(false);
  const [phoneResult, setPhoneResult] = useState<PhoneAddResult | null>(null);

  // Capture settings & upload state
  const [selectedDevice, setSelectedDevice] = useState("");
  const [mergeEnabled, setMergeEnabled] = useState(false);
  const [mergeThreshold, setMergeThreshold] = useState("0.6");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<IngestResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 表单脏标记：用户改过、还没保存的输入，重拉数据时不能被服务端值覆盖。
  const dirtyRef = useRef<Record<string, boolean>>({});
  const markDirty = (field: string) => {
    dirtyRef.current[field] = true;
  };
  const clearDirty = (field: string) => {
    delete dirtyRef.current[field];
  };

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [devRes, accRes, tokenRes, settingsRes, audioDevRes] = await Promise.all([
        apiGet<{ items: DeviceInfo[] }>("/api/admin/devices"),
        apiGet<AccessStatus>("/api/admin/access"),
        apiGet<{ items: TokenInfo[] }>("/api/admin/tokens"),
        apiGet<SettingsResponse>("/api/admin/settings").catch(() => null),
        apiGet<{ items: AudioDevice[] }>("/api/admin/audio/devices").catch(() => ({ items: [] })),
      ]);
      setDevices(devRes.items ?? []);
      const activeTokens = (tokenRes.items ?? []).filter((token) => !token.revoked);
      const nextPhones = activeTokens.filter(isPhoneToken);
      const nextDesktops = activeTokens.filter((token) => token.client === "macos" || token.client === "windows");
      setPhones(nextPhones);
      setDesktops(nextDesktops);
      knownTokenNamesRef.current = new Set([
        ...(devRes.items ?? []).map((d) => d.name),
        ...nextPhones.map((tok) => tok.name),
        ...nextDesktops.map((tok) => tok.name),
      ]);
      setAccess(accRes);
      setAudioDevices(audioDevRes.items ?? []);
      const dirty = dirtyRef.current;
      if (settingsRes) {
        setSettings(settingsRes);
        if (!dirty.selectedDevice) setSelectedDevice(settingsRes.sources.mic.device || "");
        setMergeEnabled(settingsRes.sources.merge.enabled);
        if (!dirty.mergeThreshold) setMergeThreshold(String(settingsRes.sources.merge.min_similarity));
      }
      setPhoneBase((prev) => {
        const known = accRes.desktop_bases.some((item) => item.url === prev && item.url.startsWith("https://"));
        // 用户选过就保留；只有选项已经不存在时才回落到服务端值。
        if (dirty.phoneBase && known) return prev;
        if (dirty.phoneBase) delete dirty.phoneBase;
        return known ? prev : accRes.https_url || "";
      });
      if (!dirty.publicUrl) setPublicUrlInput(accRes.public_url || "");
      if (!dirty.dockerLan) setDockerLanInput(accRes.docker_lan_url || "");
      if (!dirty.cacheMinutes) setCacheMinutes(accRes.esp32_cache_minutes?.toString() ?? "");
      const bases = accRes.xiaozhi_setup_bases ?? [];
      setSetupBase((prev) => (prev && bases.includes(prev) ? prev : bases[0] || ""));
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [activeTab, loadData]);

  // 只在输入源连接状态变化时重拉；状态对象每 2 秒可能变一次（最近音频时间），不能整对象当依赖，
  // 否则隐藏的视图也会跟着反复发请求。
  const sourcesKey = useMemo(() => {
    const s = live.status;
    if (!s) return "init";
    return (s.sources ?? []).map((x) => [x.name, x.online, x.paused, x.muted, x.mode].join(":")).join("|");
  }, [live.status]);

  useEffect(() => {
    if (!viewActive) return;
    let current = true;
    apiGet<{ items?: InputSourceStatus[] }>("/api/admin/inputs")
      .then((result) => {
        if (!current) return;
        const list = result.items ?? [];
        setInputs(list);
        if (list.some((item) => item.name !== "mic" && !knownTokenNamesRef.current.has(item.name))) {
          void loadData();
        }
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, [sourcesKey, loadData, viewActive]);

  useEffect(() => {
    setupRequest.current += 1;
    setGeneratingSetup(false);
    setSetupUrl("");
    setVoice(false);
    setApproveVoice(false);
    setApprovalCode("");
    // 「仅显示一次」的 owner 令牌和手机二维码离开页签即销毁。
    setGeneratedOwnerToken("");
    setPhoneResult(null);
  }, [activeTab]);

  // Optimistic mic controls for capture & summary cards
  const [micState, setMicState] = useOptimistic(live.status?.mic?.state ?? settings?.sources.mic.status?.state);
  const [micEnabled, setMicEnabled] = useOptimistic(Boolean(settings?.sources.mic.enabled));
  const [micAutoStart, setMicAutoStart] = useOptimistic(Boolean(settings?.sources.mic.auto_start));

  // Handlers: Devices
  const handleGenerateSetup = async () => {
    if (!setupBase) return;
    const request = ++setupRequest.current;
    setGeneratingSetup(true);
    setSetupUrl("");
    try {
      const res = await act(() =>
        apiPost<{ url: string }>("/api/admin/devices/setup", { base: setupBase, voice: activeTab === "xiaozhi" && voice }),
      );
      if (res?.url && request === setupRequest.current) {
        setSetupUrl(res.url);
      }
    } finally {
      if (request === setupRequest.current) setGeneratingSetup(false);
    }
  };

  const handleApproveDevice = async () => {
    const res = await act(
      () => apiPost("/api/admin/devices/approve", { code: approvalCode.trim(), voice: approveVoice }),
      t("设备已确认"),
    );
    if (res) {
      setApprovalCode("");
      await loadData();
      goBackToDevices();
    }
  };

  const handleRemoveDevice = async (deviceName: string) => {
    const ok = await confirm({
      title: t("移除"),
      message: t("移除 {0}？这会吊销设备令牌。要再次使用该设备，需要重新配对。", deviceName),
      confirmLabel: t("移除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/devices/remove", { name: deviceName }), t("已移除"));
    await loadData();
  };

  const handleRemovePhone = async (name: string) => {
    if (
      !(await confirm({
        title: t("移除手机"),
        message: t("移除后，原录音二维码将失效。"),
        confirmLabel: t("移除"),
        danger: true,
      }))
    ) {
      return;
    }
    await act(() => apiPost("/api/admin/tokens/revoke", { name }), t("已移除"));
    await loadData();
  };

  const handleToggleInput = async (input: InputSourceStatus) => {
    const next = !input.paused;
    setBusyInput(input.name);
    setPausedOverride((prev) => ({ ...prev, [input.name]: next }));
    try {
      const res = await act(() => apiPost("/api/admin/listening", { source: input.name, paused: next }));
      if (res === null) {
        setPausedOverride((prev) => {
          const rest = { ...prev };
          delete rest[input.name];
          return rest;
        });
      }
    } finally {
      setBusyInput(null);
    }
  };

  const openRecordings = (name: string) =>
    navigateTo(`#/journal/timeline?${new URLSearchParams({ section: "transcript", source: name })}`);

  const handleSaveCacheMinutes = async (minutes: number) => {
    setSavingCache(true);
    try {
      if (await act(() => apiPost("/api/admin/devices/esp32_cache", { minutes }), t("已保存"))) {
        clearDirty("cacheMinutes");
        await loadData();
      }
    } finally {
      setSavingCache(false);
    }
  };

  // Handlers: Capture & Mic
  const handleToggleMic = async (enabled: boolean) => {
    setMicEnabled(enabled);
    const res = await act(() => apiPost("/api/admin/mic", { enabled }));
    if (res === null) setMicEnabled(null);
    else await loadData();
  };

  const handleToggleMicAutoStart = async (autoStart: boolean) => {
    setMicAutoStart(autoStart);
    const res = await act(() => apiPost("/api/admin/mic", { auto_start: autoStart }));
    if (res === null) setMicAutoStart(null);
    else await loadData();
  };

  const handleApplyDevice = async () => {
    const res = await act(() => apiPost("/api/admin/mic", { device: selectedDevice }), t("已切换输入设备"));
    if (res === null) return;
    clearDirty("selectedDevice");
    await loadData();
  };

  const handleToggleMicPause = async (paused: boolean) => {
    setMicState(paused ? "paused" : "listening");
    const res = await act(() => apiPost("/api/admin/listening", { paused, source: "mic" }));
    if (res === null) setMicState(null);
    else await loadData();
  };

  const handleToggleNetworkEnabled = async (enabled: boolean) => {
    await act(() => apiPost("/api/admin/network", { enabled }));
    await loadData();
  };

  const handleSaveMerge = async (nextEnabled = mergeEnabled) => {
    const similarity = parseNumber(mergeThreshold);
    if (similarity === null) {
      toast(t("请输入有效的数字"), true);
      return;
    }
    const res = await act(
      () =>
        apiPost("/api/admin/merge", {
          enabled: nextEnabled,
          min_similarity: similarity,
        }),
      t("已保存"),
    );
    if (res === null) return;
    clearDirty("mergeThreshold");
    await loadData();
  };

  const handleUploadAudio = async () => {
    if (!uploadFile) return;
    setUploading(true);
    setUploadResult(null);
    try {
      const res = await apiIngestFile(uploadFile);
      setUploadResult(res);
      setUploadFile(null);
      if (fileInputRef.current) fileInputRef.current.value = "";
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setUploading(false);
    }
  };

  // Handlers: Network & Public
  const handleToggleLan = async (enabled: boolean) => {
    await act(() => apiPost("/api/admin/access/lan", { enabled }));
    await loadData();
  };

  const handleSetTailscale = async (mode: "off" | "serve" | "funnel", confirmFlag = false) => {
    await act(
      () => apiPost("/api/admin/access/tailscale", { mode, confirm: confirmFlag }),
      mode === "off" ? t("已关闭") : t("已开启"),
    );
    await loadData();
  };

  const handleSaveDockerLan = async () => {
    const result = await act(
      () => apiPost("/api/admin/access/docker_lan_url", { url: dockerLanInput.trim() }),
      t("已保存"),
    );
    if (result) {
      clearDirty("dockerLan");
      await loadData();
    }
  };

  const handleSavePublicUrl = async () => {
    const result = await act(
      () => apiPost("/api/admin/access/public_url", { url: publicUrlInput.trim() }),
      t("已保存"),
    );
    if (result) clearDirty("publicUrl");
    await loadData();
  };

  const handleProtect = async () => {
    const token = ownerToken.trim();
    if (!token) return;
    setProtecting(true);
    try {
      await apiPost("/api/admin/access/require_token", {}, token);
      setAdminToken(token);
      setOwnerToken("");
      await loadData();
      await live.refreshNow();
      toast(t("控制台已要求令牌"));
    } catch (error) {
      showError(error);
    } finally {
      setProtecting(false);
    }
  };

  const handleEnableProtection = async () => {
    if (protecting) return;
    setProtecting(true);
    try {
      const res = await apiPost<{ ok: boolean; name: string; token: string }>("/api/admin/access/enable_protection", {});
      setAdminToken(res.token);
      setGeneratedOwnerToken(res.token);
      await loadData();
      await live.refreshNow();
      toast(t("已自动生成管理员令牌并开启鉴权"));
    } catch (error) {
      showError(error);
    } finally {
      setProtecting(false);
    }
  };

  const handleRemoveDesktop = async (name: string) => {
    if (
      !(await confirm({
        title: t("移除录音客户端"),
        message: t("将同时吊销此客户端的录音和控制台令牌。"),
        danger: true,
      }))
    ) {
      return;
    }
    if (await act(() => apiPost("/api/admin/desktop/revoke", { name }), t("已移除设备"))) await loadData();
  };

  // Handlers: Phone
  const handleGeneratePhoneQr = async () => {
    if (busyPhone) return;
    setBusyPhone(true);
    try {
      const res = await act(() =>
        apiPost<PhoneAddResult>("/api/admin/phone", { name: phoneName.trim() || "phone", base: phoneBase }),
      );
      if (res) {
        setPhoneResult(res);
        await loadData();
      }
    } finally {
      setBusyPhone(false);
    }
  };

  if (loadFailed) return <ConsoleLoadError retry={loadData} loading={loading} />;

  if (loading && !access) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-6 w-40" />
        <SkeletonCard lines={3} />
        <SkeletonCard lines={4} />
      </div>
    );
  }

  if (!access) return null;

  const bases = access.xiaozhi_setup_bases ?? [];
  const ts = access.tailscale;
  const httpsBases = access.desktop_bases.filter((item) => item.url.startsWith("https://"));
  const remoteBases = Array.from(
    new Set([ts?.url, access.public_url].filter((u): u is string => Boolean(u && u.startsWith("https://")))),
  );
  const publicConfiguredBases = Array.from(
    new Set(
      [ts?.mode === "funnel" ? ts.url : null, access.public_url].filter(
        (u): u is string => Boolean(u && u.startsWith("https://")),
      ),
    ),
  );
  const lanUrls = access.lan_enabled ? access.lan_urls : [];
  const micStatus = live.status?.mic ?? settings?.sources.mic.status ?? null;
  const micInput = inputs.find((entry) => entry.name === "mic");
  const localClientName =
    micInput?.local_client || (micStatus?.state === "local_client" ? micStatus.local_client : null) || null;
  const localClientManageable = Boolean(localClientName && desktops.some((d) => d.name === localClientName));

  const funnelPorts = [8443, 10000, 443];
  const funnelFree = Boolean(
    ts && funnelPorts.some((p) => (ts.free_ports ?? []).includes(p) || p === ts.port),
  );

  const managedDevice = devices.find((device) => device.name === managedName);
  const managedPhone = phones.find((phone) => phone.name === managedName);
  const managedDesktop = desktops.find((token) => token.name === managedName);
  const managedInput = inputs.find((input) => input.name === managedName);

  const connectionLabels = (input: InputSourceStatus | undefined, seen: string | null, recordingHttp = false) => {
    const http = recordingHttp || !!input?.last_contact_at;
    const method = http ? t("HTTP 分段上传") : input?.online ? t("WebSocket 实时连接") : "";
    const lastContact = input?.last_contact_at || seen;
    return (
      <>
        {method && <Badge>{t("连接方式 · {0}", method)}</Badge>}
        {lastContact && <Badge>{t("上次通信 · {0}", fmtTime(lastContact, lang))}</Badge>}
      </>
    );
  };

  const captureDeviceBadges = (
    input: InputSourceStatus | undefined,
    opts: { via?: string | null; seen?: string | null; approved?: boolean | null },
  ) => {
    if (opts.approved === false) {
      return <Badge tone="warn">{t("待确认")}</Badge>;
    }
    const passed = Boolean(
      input?.verified || input?.verified_at || input?.last_contact_at || input?.last_audio_at || opts.seen,
    );
    return (
      <>
        {opts.via && <Badge tone={opts.via === "local" ? "local" : "neutral"}>{viaLabel(opts.via, t)}</Badge>}
        {input?.paused ? (
          <Badge tone="warn">{t("已暂停")}</Badge>
        ) : input?.online ? (
          <Badge tone="ok">{t("已连接")}</Badge>
        ) : (
          <Badge>{t("未连接")}</Badge>
        )}
        {passed ? <Badge tone="ok">{t("测试通过")}</Badge> : <Badge tone="warn">{t("待连接测试")}</Badge>}
      </>
    );
  };

  const cacheSettings = access.esp32_cache_max_minutes ? (
    <Card
      title={t("离线录音缓存")}
      subtitle={t("此设置对接入本机的所有兼容 ESP32 生效。设备联网后自动读取，离线时沿用上次收到的值。")}
    >
      <form
        className="space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          void handleSaveCacheMinutes(Number(cacheMinutes));
        }}
      >
        <div className="flex flex-wrap items-end gap-2">
          <label className="block space-y-1.5">
            <span className="block text-sm font-medium">{t("缓存上限（分钟）")}</span>
            <input
              className="lk-input w-32"
              type="number"
              min={1}
              max={access.esp32_cache_max_minutes}
              step={1}
              required
              value={cacheMinutes}
              disabled={access.esp32_cache_locked || savingCache}
              onChange={(e) => {
                markDirty("cacheMinutes");
                setCacheMinutes(e.target.value);
              }}
            />
          </label>
          <Button
            type="submit"
            disabled={
              access.esp32_cache_locked || savingCache || Number(cacheMinutes) === access.esp32_cache_minutes
            }
          >
            {t("保存")}
          </Button>
        </div>
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {access.esp32_cache_locked
            ? tb("ESP32 离线缓存由 LOCKET_XIAOZHI_CACHE_MINUTES 固定")
            : t("缩短上限可能会清除超出新上限的最早待传录音。")}
        </p>
      </form>
    </Card>
  ) : null;

  const publicUrlForm = (
    <form
      className="flex flex-wrap items-center gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        void handleSavePublicUrl();
      }}
    >
      <input
        className="lk-input min-w-0 flex-1 text-sm"
        aria-label={t("公网 HTTPS 地址")}
        placeholder="https://locket.example.com"
        value={publicUrlInput}
        onChange={(e) => {
          markDirty("publicUrl");
          setPublicUrlInput(e.target.value);
        }}
      />
      <Button type="submit" disabled={Boolean(publicUrlInput.trim()) && !access.require_access_token}>
        {t("保存")}
      </Button>
      {!access.require_access_token && (
        <p className="m-0 w-full text-xs text-[var(--text-muted)]">
          {t("保存公网地址前，请在下方启用访问令牌鉴权。")}
        </p>
      )}
    </form>
  );

  const audioUploadControls = (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <input
          disabled={uploading}
          ref={fileInputRef}
          type="file"
          accept=".wav,.mp3,.m4a,.ogg,.flac,.webm,.mp4,.aac,audio/*"
          className="text-sm"
          onChange={(e) => {
            setUploadFile(e.target.files?.[0] ?? null);
            setUploadResult(null);
          }}
        />
        <Button variant="primary" disabled={!uploadFile || uploading} onClick={handleUploadAudio}>
          <Upload className="h-3.5 w-3.5" aria-hidden="true" />
          <span>{uploading ? t("上传中…") : t("上传并转写")}</span>
        </Button>
      </div>
      {uploadResult && (
        <div className="mt-3">
          <UploadResult result={uploadResult} />
        </div>
      )}
    </>
  );

  const restartBanner = access.restart_needed.length > 0 && (
    <Banner
      tone="warn"
      actions={
        <Button size="sm" variant="primary" onClick={onRestart}>
          {t("重启服务")}
        </Button>
      }
    >
      {t("以下修改需要重启服务才会生效:")}
      {access.restart_needed.map((item) => tb(item)).join(t("、"))}
    </Banner>
  );

  // ============================================================================
  // MODULE 1: 网络接入 (tab=network | tab=public)
  // ============================================================================
  if (isNetworkModule) {
    const netTab: NetworkSubTab = activeTab === "public" ? "public" : "network";
    return (
      <div className="space-y-4">
        <UnderlineTabs<NetworkSubTab>
          value={netTab}
          ariaLabel={t("网络接入")}
          onChange={(tab) => navigateTo(`#/console/devices?tab=${tab}`)}
          options={CONSOLE_TABS.network.map((tab) => ({
            value: tab.tab as NetworkSubTab,
            label: t(tab.label),
          }))}
        />

        {restartBanner}

        {netTab === "network" && (
          <div className="space-y-4">
            <p className="m-0 text-sm text-[var(--text-muted)]">
              {t("配置 Locket 的局域网和 HTTPS 访问。请在添加小智或 ESP32 时生成设备配网地址。")}
            </p>

            <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
              {/* LAN Access */}
              <Card
                title={
                  <span className="flex items-center gap-1.5">
                    <Wifi className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                    <span>{t("局域网接入")}</span>
                  </span>
                }
                actions={
                  access.in_container ? (
                    <Badge tone={lanUrls.length ? "ok" : "neutral"}>
                      {lanUrls.length ? t("已配置") : t("未配置")}
                    </Badge>
                  ) : (
                    <Badge tone={access.lan_enabled ? "ok" : "neutral"}>
                      {access.lan_enabled ? t("已开启") : t("未开启")}
                    </Badge>
                  )
                }
              >
                <div className="space-y-3">
                  {access.in_container ? (
                    <>
                      <p className="m-0 text-sm text-[var(--text-muted)]">
                        {t("Docker 部署请填写设备能访问的宿主机局域网 IP 或主机名，以及 Docker 映射到宿主机的端口。此地址将用于小智和 ESP32 的局域网配网。")}
                      </p>
                      <form
                        className="space-y-1.5"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void handleSaveDockerLan();
                        }}
                      >
                        <label htmlFor="docker-lan-url" className="block text-sm font-medium">
                          {t("Docker 宿主机局域网地址")}
                        </label>
                        <div className="flex flex-wrap items-center gap-2">
                          <input
                            id="docker-lan-url"
                            className="lk-input min-w-0 flex-1 text-sm"
                            placeholder="http://192.168.1.20:8765"
                            value={dockerLanInput}
                            disabled={access.docker_lan_locked}
                            onChange={(e) => {
                              markDirty("dockerLan");
                              setDockerLanInput(e.target.value);
                            }}
                          />
                          <Button
                            type="submit"
                            disabled={access.docker_lan_locked || dockerLanInput.trim() === access.docker_lan_url}
                          >
                            {t("保存")}
                          </Button>
                        </div>
                      </form>
                      {access.docker_lan_locked && (
                        <p className="m-0 text-xs text-[var(--text-muted)]">
                          {tb("宿主机地址由 LOCKET_ACCESS_DOCKER_LAN_URL 固定")}
                        </p>
                      )}
                    </>
                  ) : (
                    <>
                      {access.host_locked && (
                        <Banner tone="info">
                          {t("监听地址被环境变量 LOCKET_SERVER_HOST 固定,这里不能修改。")}
                        </Banner>
                      )}
                      <Switch
                        checked={access.lan_enabled}
                        disabled={access.host_locked}
                        onChange={handleToggleLan}
                        label={t("允许局域网设备接入。更改后需重启 Locket。")}
                      />
                      {remoteBases.length > 0 && (
                        <p className="m-0 text-sm text-[var(--text-muted)]">
                          {t("设备连的是这台电脑开的热点时，可以用宿主机的局域网地址配网。测试公网 Funnel 时，请让设备连接另一条可上网的 Wi-Fi。")}
                        </p>
                      )}
                      {access.lan_enabled && lanUrls.length === 0 && (
                        <p className="m-0 text-xs text-[var(--text-muted)]">
                          {t("没有检测到局域网地址。")}
                        </p>
                      )}
                    </>
                  )}

                  <Banner tone="info">{t("局域网 HTTP 会明文传输令牌，请仅在可信网络使用。")}</Banner>

                  {lanUrls.map(({ ota }) => (
                    <CopyBox key={ota} label={t("局域网服务地址")} text={ota.replace(/\/xiaozhi\/ota\/$/, "")} />
                  ))}
                </div>
              </Card>

              {/* Tailscale Serve / Funnel */}
              <Card
                title={
                  <span className="flex items-center gap-1.5">
                    <Globe className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                    <span>{t("配置 Tailscale Serve / Funnel")}</span>
                  </span>
                }
                actions={
                  access.in_container ? (
                    <Badge tone="neutral">{t("容器部署")}</Badge>
                  ) : !ts?.installed ? (
                    <Badge tone="neutral">{t("未安装")}</Badge>
                  ) : !ts.running ? (
                    <Badge tone="warn">{t("未运行")}</Badge>
                  ) : ts.mode === "serve" ? (
                    <Badge tone="local">{t("仅 Tailnet")}</Badge>
                  ) : ts.mode === "funnel" ? (
                    <Badge tone="warn">{t("外网可达性未验证")}</Badge>
                  ) : (
                    <Badge tone="neutral">{t("未开启")}</Badge>
                  )
                }
              >
                <div className="space-y-3 text-sm">
                  {access.in_container ? (
                    <div className="space-y-2.5">
                      <p className="m-0 text-sm text-[var(--text-muted)]">
                        {t("容器部署请在宿主机配置 Tailscale Serve 或 Funnel，再在「公网访问」页签填写转发后的 HTTPS 地址。")}
                      </p>
                      <Button size="sm" onClick={() => setTab("public")}>
                        {t("公网访问")}
                      </Button>
                    </div>
                  ) : !ts?.installed ? (
                    <p className="m-0 text-xs text-[var(--text-muted)]">
                      {t("没有检测到 Tailscale。")}{" "}
                      <a
                        href="https://tailscale.com/download"
                        target="_blank"
                        rel="noopener"
                        className="inline-flex items-center gap-1 text-[var(--accent-fg)] hover:underline"
                      >
                        <span>{t("下载 Tailscale")}</span>
                        <ExternalLink className="h-3 w-3" aria-hidden="true" />
                      </a>
                      {t(",登录后刷新这个页面。")}
                    </p>
                  ) : !ts.running ? (
                    <p className="m-0 text-xs text-[var(--text-muted)]">
                      {(ts.error && tb(ts.error)) || t("Tailscale 没有运行或没有登录。请先打开 Tailscale。")}
                    </p>
                  ) : (
                    <div className="space-y-3">
                      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
                        <dt className="text-[var(--text-muted)]">{t("设备")}</dt>
                        <dd className="m-0 min-w-0 break-all font-mono">{ts.dns_name || "—"}</dd>
                        <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
                        <dd className="m-0 flex flex-wrap items-center gap-1.5">
                          <Badge
                            tone={
                              ts.mode === "off"
                                ? "neutral"
                                : ts.mode === "funnel"
                                  ? "warn"
                                  : "local"
                            }
                          >
                            {ts.mode === "serve"
                              ? t("已开启(只有你的 tailnet 设备能访问)")
                              : ts.mode === "funnel"
                                ? t("已开启 Funnel(公网可以访问)")
                                : t("未开启")}
                          </Badge>
                          {ts.mode === "funnel" && <Badge tone="warn">{t("外网可达性未验证")}</Badge>}
                        </dd>
                        <dt className="text-[var(--text-muted)]">{t("地址")}</dt>
                        <dd className="m-0 font-mono break-all">
                          {ts.url ? (
                            <a
                              href={ts.url}
                              target="_blank"
                              rel="noopener"
                              className="text-[var(--accent-fg)] hover:underline"
                            >
                              {ts.url}
                            </a>
                          ) : (
                            "—"
                          )}
                        </dd>
                      </dl>

                      {ts.url && (
                        <CopyBox
                          label={ts.mode === "serve" ? t("仅 Tailnet") : t("公网")}
                          text={ts.url}
                        />
                      )}

                      <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                        {t("Serve 与 Funnel 互斥：同一时间只能开启其中一种模式，切换会自动替换当前模式。")}
                      </p>

                      <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                        {ts.port
                          ? t("Locket 使用 Tailscale 的 HTTPS 端口 {0}。", ts.port)
                          : t(
                              "Locket 会选一个没有被占用的 HTTPS 端口(优先 8443),不会改动你已有的 Tailscale Serve 和 Funnel 配置。",
                            )}
                      </p>

                      <div className="flex flex-wrap gap-2">
                        <Button
                          size="sm"
                          disabled={ts.mode === "serve"}
                          onClick={() => void handleSetTailscale("serve", false)}
                        >
                          {t("开启 Serve（仅 Tailnet）")}
                        </Button>
                        {ts.mode !== "off" && (
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => void handleSetTailscale("off", false)}
                          >
                            {t("关闭")}
                          </Button>
                        )}
                      </div>

                      <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                        {t(
                          "Serve 仅供能访问你的 Tailnet 的网络使用。普通外部 Wi-Fi 上的小智可用 Funnel 或其他公网隧道。",
                        )}
                      </p>

                      <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2.5">
                        <h4 className="m-0 text-xs font-semibold">{t("公网访问(Funnel)")}</h4>
                        {ts.funnel_allowed ? (
                          <div className="space-y-2">
                            <CheckboxRow
                              checked={funnelConfirm}
                              onChange={setFunnelConfirm}
                              label={t("我了解，Funnel 会公开此地址。设备上传音频仍需有效令牌。")}
                            />
                            {!funnelFree && (
                              <p className="m-0 text-xs text-[var(--warn-fg)]">
                                {t("Funnel 只能用 8443、10000、443 端口,它们都已经被别的服务使用。")}
                              </p>
                            )}
                            {!access.require_access_token && (
                              <Banner
                                tone="warn"
                                actions={
                                  <Button size="sm" onClick={() => setTab("public")}>
                                    {t("公网访问")}
                                  </Button>
                                }
                              >
                                {t("开放 Funnel 或其他公网转发前，请启用令牌鉴权。裸 TCP 转发连到本机控制端口时，无法分辨远端和本机请求。")}
                              </Banner>
                            )}
                            <div>
                              <Button
                                size="sm"
                                disabled={ts.mode === "funnel" || !funnelFree || !access.require_access_token}
                                onClick={() => {
                                  if (!funnelConfirm) {
                                    toast(t("请先勾选确认"), true);
                                    return;
                                  }
                                  void handleSetTailscale("funnel", true);
                                }}
                              >
                                {t("开启 Funnel")}
                              </Button>
                            </div>
                          </div>
                        ) : (
                          <p className="m-0 text-xs text-[var(--text-muted)]">
                            {t("这台设备没有 Funnel 权限。需要时在 Tailscale 管理后台的访问策略里允许 funnel。")}
                          </p>
                        )}
                      </div>
                    </div>
                  )}
                </div>
              </Card>
            </div>
          </div>
        )}

        {netTab === "public" && (
          <div className="space-y-4">
            {/* Reachability distinction summary */}
            <Card
              title={t("配置与可达性说明")}
              actions={
                <Badge tone={publicConfiguredBases.length > 0 ? "warn" : "neutral"}>
                  {publicConfiguredBases.length > 0
                    ? t("已配置 · 外网可达性未验证")
                    : t("未配置")}
                </Badge>
              }
            >
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-xs">
                <dt className="text-[var(--text-muted)]">{t("已配置公网地址")}</dt>
                <dd className="m-0 min-w-0 break-all font-mono">
                  {publicConfiguredBases.length > 0 ? publicConfiguredBases.join(" · ") : t("未配置")}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("本机可访问性")}</dt>
                <dd className="m-0">{t("本机服务监听于 {0}。", `http://127.0.0.1:${access.port}`)}</dd>
                <dt className="text-[var(--text-muted)]">{t("外网可达性")}</dt>
                <dd className="m-0 flex flex-wrap items-center gap-2">
                  <Badge tone="warn">{t("外网可达性未验证")}</Badge>
                  <span className="text-[var(--text-muted)]">
                    {t("页面不会自动从外部网络探测公网地址，请在外部设备实际访问确认。")}
                  </span>
                </dd>
              </dl>
            </Card>

            {/* Token protection */}
            <Card
              title={t("公网访问保护")}
              actions={
                access.require_access_token ? (
                  <Badge tone="ok">{t("要求令牌")}</Badge>
                ) : (
                  <Badge tone="warn">{t("本机免密")}</Badge>
                )
              }
            >
              {generatedOwnerToken && (
                <div className="mb-3 space-y-2">
                  <Banner tone="ok">
                    {t(
                      "已自动生成管理员令牌并开启公网访问保护（当前浏览器已自动登录），请妥善保存此令牌（仅显示一次）：",
                    )}
                  </Banner>
                  <CopyBox text={generatedOwnerToken} />
                  <Button size="sm" onClick={() => setGeneratedOwnerToken("")}>
                    {t("我已保存")}
                  </Button>
                </div>
              )}
              {access.require_access_token ? (
                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("看板和控制台在本机也要求令牌。公网设备使用一次性地址配对。")}
                </p>
              ) : (
                <div className="space-y-3">
                  <Banner tone="warn">
                    {t(
                      "开放 Funnel 或其他公网转发前，请启用令牌鉴权。裸 TCP 转发连到本机控制端口时，无法分辨远端和本机请求。",
                    )}
                  </Banner>
                  <div>
                    <Button
                      type="button"
                      variant="primary"
                      disabled={protecting}
                      onClick={() => void handleEnableProtection()}
                    >
                      {protecting ? t("正在开启…") : t("一键生成管理员令牌并开启鉴权")}
                    </Button>
                  </div>
                  <details className="lk-details">
                    <summary>{t("已有管理员令牌？手动输入")}</summary>
                    <div className="mt-2.5 space-y-2.5">
                      <p className="m-0 text-sm text-[var(--text-muted)]">
                        {t("在运行 Locket 的电脑终端创建 owner 令牌，再在这里输入。此令牌只用于管理控制台。")}
                      </p>
                      <CopyBox text="locket token add console-owner --scope owner" />
                      <form
                        className="flex flex-wrap gap-2"
                        onSubmit={(e) => {
                          e.preventDefault();
                          void handleProtect();
                        }}
                      >
                        <input
                          className="lk-input min-w-48 flex-1"
                          type="password"
                          autoComplete="off"
                          aria-label={t("owner 令牌")}
                          placeholder={t("owner 令牌")}
                          value={ownerToken}
                          onChange={(e) => setOwnerToken(e.target.value)}
                        />
                        <Button type="submit" disabled={protecting || !ownerToken.trim()}>
                          {t("启用令牌鉴权并登录")}
                        </Button>
                      </form>
                    </div>
                  </details>
                </div>
              )}
            </Card>

            <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-2">
              {/* Custom HTTPS URL */}
              <Card
                title={t("配置自定义公网 HTTPS 地址")}
                actions={
                  access.public_url ? (
                    <Badge tone="warn">{t("已配置 · 外网可达性未验证")}</Badge>
                  ) : (
                    <Badge tone="neutral">{t("未配置")}</Badge>
                  )
                }
              >
                <div className="space-y-3">
                  <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                    {access.in_container
                      ? t(
                          "在宿主机上配置 Tailscale Funnel 或其他 HTTPS 隧道，转发到 Docker 发布的宿主机端口，再把公网 HTTPS 地址填到这里。开启 Funnel 前请先启用令牌鉴权。",
                        )
                      : t("将隧道转发到 {0}，然后填写它的公网地址。", `http://127.0.0.1:${access.port}`)}
                  </p>
                  {publicUrlForm}
                  {access.public_url && (
                    <CopyBox label={t("自定义公网 HTTPS")} text={access.public_url} />
                  )}
                </div>
              </Card>

              {/* Tailscale Funnel quick status/link */}
              <Card
                title={t("Tailscale Funnel 快捷状态")}
                actions={
                  access.in_container ? (
                    <Badge tone="neutral">{t("容器部署")}</Badge>
                  ) : ts?.mode === "funnel" ? (
                    <Badge tone="warn">{t("外网可达性未验证")}</Badge>
                  ) : ts?.mode === "serve" ? (
                    <Badge tone="local">{t("仅 Tailnet")}</Badge>
                  ) : (
                    <Badge tone="neutral">{t("未开启")}</Badge>
                  )
                }
              >
                <div className="space-y-3 text-sm">
                  <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                    {access.in_container
                      ? t("容器部署请在宿主机配置 Tailscale Serve 或 Funnel，再在「公网访问」页签填写转发后的 HTTPS 地址。")
                      : ts?.mode === "funnel"
                        ? t("当前已配置 Tailscale Funnel；Serve 与 Funnel 互斥，外网实际连通性需在外部网络确认。")
                        : ts?.mode === "serve"
                          ? t("当前为 Tailscale Serve（仅 Tailnet 设备可访问），未暴露到公网。")
                          : t("尚未开启 Tailscale Funnel。可在「局域网与 Tailscale」页签配置。")}
                  </p>
                  {ts?.mode === "funnel" && ts.url && (
                    <CopyBox label={t("Tailscale Funnel（公网）")} text={ts.url} />
                  )}
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" onClick={() => setTab("network")}>
                      {t("局域网与 Tailscale")}
                    </Button>
                    {!access.in_container && ts?.mode === "funnel" && (
                      <Button size="sm" variant="danger" onClick={() => void handleSetTailscale("off", false)}>
                        {t("关闭 Funnel")}
                      </Button>
                    )}
                  </div>
                </div>
              </Card>
            </div>

            {/* Global network recording & custom audio */}
            <Card
              title={t("高级 · 自定义音频接入")}
              actions={
                <Badge tone={access.network_enabled ? "ok" : "warn"}>
                  {access.network_enabled ? t("已开启") : t("已暂停")}
                </Badge>
              }
            >
              <div className="space-y-3">
                <Switch
                  checked={access.network_enabled}
                  onChange={handleToggleNetworkEnabled}
                  label={t("接受手机和自定义音频连接")}
                />
                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("自定义客户端向 /ws/audio 发送 16 kHz、16 位单声道 PCM，并使用仅写入令牌。")}
                </p>
                {lanUrls.map(({ ws }) => (
                  <CopyBox key={ws} label={t("局域网 PCM 音频地址")} text={ws} />
                ))}
                {remoteBases.map((url) => (
                  <CopyBox
                    key={url}
                    label={url === ts?.url && ts.mode === "serve" ? t("Tailnet PCM 音频地址") : t("公网 PCM 音频地址")}
                    text={url.replace(/^https:/, "wss:").replace(/\/$/, "") + "/ws/audio"}
                  />
                ))}
                <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/agents")}>
                  {t("在外部Agent集成中创建仅写入令牌")}
                </Button>
              </div>
            </Card>
          </div>
        )}
      </div>
    );
  }

  // ============================================================================
  // MODULE 2: 设备与采集 (devices | capture | desktop | phone | xiaozhi | esp32 | manage)
  // ============================================================================
  return (
    <div className="space-y-4">
      {isChildPage && (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="ghost" onClick={goBackToDevices}>
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            <span>{t("设备与采集")}</span>
          </Button>
        </div>
      )}

      <KeepAlive active={activeTab === "desktop"}>
        <DesktopSetup
          key={route.params.get("platform")}
          platform={route.params.get("platform") === "windows" ? "windows" : "macos"}
          access={access}
          onCreated={loadData}
          onOpenNetwork={() => navigateTo("#/console/devices?tab=network")}
          onRestart={onRestart}
        />
      </KeepAlive>

      {/* Main devices overview */}
      {activeTab === "devices" && (
        <>
          {!access.network_enabled && (
            <Banner
              tone="warn"
              actions={
                <Button size="sm" variant="primary" onClick={openCaptureSettings}>
                  {t("收音设置")}
                </Button>
              }
            >
              {t("当前已暂停网络录音，请在收音设置中恢复。")}
            </Banner>
          )}

          <Card
            title={t("录音设备")}
            actions={
              <Button size="sm" variant="ghost" onClick={openCaptureSettings}>
                <Settings2 className="h-4 w-4" aria-hidden="true" />
                {t("收音设置")}
              </Button>
            }
          >
            {devices.length > 0 && (
              <p className="mb-3 mt-0 text-sm text-[var(--text-muted)]">
                {t("设备会保存配对令牌。设备丢失或怀疑令牌泄露时，请及时移除该设备，吊销旧令牌。")}
              </p>
            )}
            {!devices.length &&
              !phones.length &&
              !desktops.length &&
              !inputs.some((item) => item.name !== "mic" && (item.online || item.last_contact_at)) && (
                <p className="mb-3 mt-0 text-sm text-[var(--text-muted)]">{t("尚未接入外部录音设备。")}</p>
              )}
            <div className="divide-y divide-[var(--border-hairline)]">
              {[
                {
                  name: "mic",
                  kindKey: "mic",
                  kind: null as string | null,
                  authLabel: null as string | null,
                  via: null as string | null,
                  approved: null as boolean | null,
                  seen: null as string | null,
                  remove: null as (() => void) | null,
                  recordingHttp: false,
                },
                ...devices.map((device) => ({
                  name: device.name,
                  kindKey: "device",
                  kind: t("智能设备"),
                  authLabel: device.approved ? t("已授权设备令牌") : t("待确认配对"),
                  via: null as string | null,
                  approved: device.approved,
                  seen: device.last_seen_at,
                  remove: () => void handleRemoveDevice(device.name),
                  recordingHttp: Boolean(device.recording_http),
                })),
                ...phones.map((phone) => ({
                  name: phone.name,
                  kindKey: "phone",
                  kind: t("手机"),
                  authLabel: t("手机上传令牌"),
                  via: phone.via || null,
                  approved: null,
                  seen: null,
                  remove: () => void handleRemovePhone(phone.name),
                  recordingHttp: false,
                })),
                ...desktops.map((token) => ({
                  name: token.name,
                  kindKey: "desktop",
                  kind: token.client === "macos" ? "macOS" : "Windows",
                  authLabel: t("桌面客户端令牌"),
                  via: token.via || null,
                  approved: null,
                  seen: null,
                  remove: () => void handleRemoveDesktop(token.name),
                  recordingHttp: true,
                })),
                ...inputs
                  .filter(
                    (item) =>
                      item.name !== "mic" &&
                      (item.online || item.last_contact_at) &&
                      !devices.some((device) => device.name === item.name) &&
                      !phones.some((phone) => phone.name === item.name) &&
                      !desktops.some((token) => token.name === item.name),
                  )
                  .map((item) => ({
                    name: item.name,
                    kindKey: "custom",
                    kind: t("自定义音频"),
                    authLabel: t("自定义流式令牌"),
                    via: null as string | null,
                    approved: null,
                    seen: null,
                    remove: null,
                    recordingHttp: false,
                  })),
              ].map((row) => {
                const input = inputs.find((entry) => entry.name === row.name);
                const localMicClient = row.name === "mic" ? localClientName : null;
                return (
                  <div
                    key={`${row.kindKey}:${row.name}`}
                    className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-0 last:pb-0"
                  >
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        {row.remove ? (
                          <button
                            type="button"
                            className="cursor-pointer break-all text-left font-medium text-[var(--accent-fg)] hover:underline"
                            onClick={() => openDevice(row.name)}
                          >
                            {inputDisplayName(row.name, t)}
                          </button>
                        ) : (
                          <span className="break-all font-medium">{inputDisplayName(row.name, t)}</span>
                        )}
                        {row.name === "mic" ? (
                          localMicClient ? (
                            <Badge tone="local">{t("已启用本地客户端")}</Badge>
                          ) : input ? (
                            inputStatusBadge(input, t)
                          ) : (
                            <Badge>{t("暂无实时状态")}</Badge>
                          )
                        ) : (
                          <>
                            {row.authLabel && (
                              <Badge tone={row.approved === false ? "warn" : "neutral"}>{row.authLabel}</Badge>
                            )}
                            {captureDeviceBadges(input, {
                              via: row.via,
                              seen: row.seen,
                              approved: row.approved,
                            })}
                            {connectionLabels(input, row.seen, row.recordingHttp)}
                          </>
                        )}
                      </div>
                      <div className="mt-1 text-xs text-[var(--text-muted)]">
                        {row.name === "mic"
                          ? localMicClient
                            ? t("已交由本地客户端 {0} 录音", localMicClient)
                            : t("本机内置输入")
                          : row.kind}
                        {input?.last_audio_at && " · " + t("最近音频 {0}", fmtTime(input.last_audio_at, lang))}
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {input && input.enabled && !localMicClient && (
                        <Button
                          size="sm"
                          disabled={busyInput === input.name}
                          onClick={() => void handleToggleInput(input)}
                        >
                          {(pausedOverride[input.name] ?? input.paused) ? t("恢复接收") : t("暂停接收")}
                        </Button>
                      )}
                      {row.name === "mic" && localMicClient && localClientManageable && (
                        <Button size="sm" onClick={() => openDevice(localMicClient)}>
                          {t("管理设备")}
                          <ArrowRight className="h-4 w-4" aria-hidden="true" />
                        </Button>
                      )}
                      {input?.last_audio_at && (
                        <Button size="sm" variant="ghost" onClick={() => openRecordings(row.name)}>
                          {t("查看记录")}
                        </Button>
                      )}
                      {row.remove && (
                        <Button size="sm" onClick={() => openDevice(row.name)}>
                          {t("管理设备")}
                          <ArrowRight className="h-4 w-4" aria-hidden="true" />
                        </Button>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </Card>

          <Card title={t("添加设备")}>
            <div className="grid gap-3 sm:grid-cols-3">
              {([
                { tab: "desktop", platform: "windows", title: "添加 Windows", note: "下载客户端并接入录音", icon: Monitor },
                { tab: "desktop", platform: "macos", title: "添加 Mac", note: "下载客户端并接入录音", icon: Laptop },
                { tab: "phone", title: "添加手机", note: "扫描二维码，在浏览器录音", icon: Smartphone },
                { tab: "esp32", title: "添加 ESP32", note: "刷入 Locket 固件，支持离线录音", icon: Cpu },
                { tab: "xiaozhi", title: "添加其他小智机器人", note: "使用支持自定义 OTA 的小智固件", icon: Radio },
              ] as const).map((entry) => {
                const { tab, title, note, icon: Icon } = entry;
                const platform = "platform" in entry ? entry.platform : null;
                return (
                  <button
                    key={platform ?? tab}
                    type="button"
                    onClick={() =>
                      platform
                        ? navigateToChild("#/console/devices?tab=desktop&platform=" + platform)
                        : setTab(tab)
                    }
                    className="flex min-w-0 items-start gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5 text-left transition-colors hover:border-[var(--accent)]"
                  >
                    <Icon className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent-fg)]" aria-hidden="true" />
                    <span className="min-w-0 flex-1">
                      <span className="block text-sm font-semibold">{t(title)}</span>
                      <span className="mt-1 block text-xs leading-relaxed text-[var(--text-muted)]">{t(note)}</span>
                    </span>
                    <ArrowRight className="mt-0.5 h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
                  </button>
                );
              })}
            </div>
          </Card>

          {/* Summary Card: 收音设置 & 音频文件上传 */}
          <Card
            title={t("收音设置")}
            subtitle={t("管理电脑内置麦克风、全局网络录音、ESP32 离线缓存与重复合并。")}
            actions={
              <Button size="sm" onClick={openCaptureSettings}>
                <span>{t("收音设置")}</span>
                <ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Button>
            }
          >
            <div className="space-y-4">
              {micStatus?.state === "local_client" ? (
                <Banner
                  tone="info"
                  actions={
                    localClientManageable && localClientName ? (
                      <Button size="sm" onClick={() => openDevice(localClientName)}>
                        {t("管理设备")}
                      </Button>
                    ) : undefined
                  }
                >
                  {t(
                    "已启用本地客户端（{0}），后台内置麦克风已自动关闭，默认使用桌面客户端录音。如需恢复后台内置麦克风，请在「设备列表」移除本地客户端。",
                    micStatus.local_client || "",
                  )}
                </Banner>
              ) : (
                <div className="flex flex-wrap items-center gap-3 text-sm">
                  <span className="text-[var(--text-muted)]">{t("电脑麦克风")}</span>
                  {micStatus?.state ? (
                    <Badge tone={micStateTone(micState ?? micStatus.state)}>
                      {micStateLabel(micState ?? micStatus.state, t)}
                    </Badge>
                  ) : (
                    <Badge>{t("暂无实时状态")}</Badge>
                  )}
                  <Badge tone={access.network_enabled ? "ok" : "warn"}>
                    {access.network_enabled ? t("正常接收网络录音") : t("已暂停接收网络录音")}
                  </Badge>
                </div>
              )}

              <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                <div className="flex items-center gap-1.5 text-sm font-medium">
                  <FileAudio className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  <span>{t("上传音频文件")}</span>
                </div>
                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("支持 .wav、.mp3、.m4a、.ogg、.flac、.webm、.mp4、.aac，最大 50 MB。")}
                </p>
                {audioUploadControls}
              </div>
            </div>
          </Card>
        </>
      )}

      {/* Capture sub-page */}
      {activeTab === "capture" && (
        <div className="space-y-4">
          {/* 1. Built-in server mic card */}
          <Card
            title={t("电脑麦克风(主要输入)")}
            actions={
              micState === "listening" ? (
                <Button size="sm" onClick={() => void handleToggleMicPause(true)}>
                  <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("暂停麦克风")}</span>
                </Button>
              ) : micState === "paused" ? (
                <Button size="sm" variant="primary" onClick={() => void handleToggleMicPause(false)}>
                  <Play className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("恢复麦克风")}</span>
                </Button>
              ) : undefined
            }
          >
            <div className="space-y-3">
              {(settings?.in_container ?? access.in_container) && (
                <Banner tone="warn">
                  {t("在容器里运行时无法使用电脑麦克风,请用流式接入或音频文件。")}
                </Banner>
              )}

              {micStatus?.state === "local_client" && (
                <Banner
                  tone="info"
                  actions={
                    localClientManageable && localClientName ? (
                      <Button size="sm" onClick={() => openDevice(localClientName)}>
                        {t("管理设备")}
                      </Button>
                    ) : undefined
                  }
                >
                  {t(
                    "已启用本地客户端（{0}），后台内置麦克风已自动关闭，默认使用桌面客户端录音。如需恢复后台内置麦克风，请在「设备列表」移除本地客户端。",
                    micStatus.local_client || "",
                  )}
                </Banner>
              )}

              <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 text-sm">
                <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
                <dd className="m-0">
                  {micStatus?.state ? (
                    <Badge tone={micStateTone(micState ?? micStatus.state)}>
                      {micStateLabel(micState ?? micStatus.state, t)}
                    </Badge>
                  ) : (
                    "—"
                  )}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("说明")}</dt>
                <dd className="m-0 self-center text-xs text-[var(--text-muted)]">
                  {micStatus?.error ? tb(micStatus.error) : t("无")}
                </dd>
              </dl>

              {Number(micStatus?.dropped_seconds ?? 0) > 0 && (
                <Banner tone="warn" className="text-xs">
                  {t(
                    "本次运行已丢弃约 {0} 秒音频（转写跟不上采集），期间的记忆可能不完整。",
                    String(micStatus?.dropped_seconds),
                  )}
                </Banner>
              )}

              <Switch
                disabled={micState === "local_client"}
                checked={micState === "local_client" ? false : micEnabled}
                onChange={handleToggleMic}
                label={t("启用电脑麦克风(写入配置,下次启动仍然有效)")}
              />

              <Switch
                disabled={!micEnabled || micState === "local_client"}
                checked={micAutoStart}
                onChange={handleToggleMicAutoStart}
                label={t("启动服务时自动开始监听（默认关闭，避免启动即占用麦克风或蓝牙听筒）")}
              />

              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label={t("音频输入设备")}
                  className="lk-input min-w-60 text-sm"
                  disabled={micStatus?.state === "local_client"}
                  value={selectedDevice}
                  onChange={(e) => {
                    markDirty("selectedDevice");
                    setSelectedDevice(e.target.value);
                  }}
                >
                  <option value="">{t("系统默认输入设备")}</option>
                  {audioDevices.map((d) => {
                    const val = d.value || d.name;
                    return (
                      <option key={val} value={val}>
                        {d.name}
                        {d.default ? t("(默认)") : ""}
                      </option>
                    );
                  })}
                </select>
                <Button disabled={micStatus?.state === "local_client"} onClick={() => void handleApplyDevice()}>
                  {t("使用这个设备")}
                </Button>
              </div>

              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {t(
                  "暂停会关闭音频流,系统的麦克风指示灯和蓝牙听筒占用随之解除;默认启动服务时保持待命不自动监听,需要时点右上角「恢复麦克风」或勾选上方自动监听。macOS 第一次使用时会请求麦克风权限。",
                )}
              </p>
            </div>
          </Card>

          {/* 2. Global network recording card */}
          <Card
            title={t("全局网络录音")}
            subtitle={t("暂停后将拒收所有来自手机、桌面端及 /ws/audio 的网络录音；本机服务器内置麦克风由上方单独控制。")}
            actions={
              <Badge tone={access.network_enabled ? "ok" : "warn"}>
                {access.network_enabled ? t("已开启") : t("已暂停")}
              </Badge>
            }
          >
            <div className="space-y-3">
              <Switch
                checked={access.network_enabled}
                onChange={handleToggleNetworkEnabled}
                label={t("接受手机和自定义音频连接")}
              />
              <div>
                <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/devices?tab=network")}>
                  {t("网络接入")}
                </Button>
              </div>
            </div>
          </Card>

          {/* 3. ESP32 offline recording cache card */}
          {cacheSettings}

          {/* 4. Multi-device duplicate merge card */}
          <Card
            title={t("多个输入源同时收音")}
            subtitle={t(
              "几个输入源可以同时记录。如果同一段话被多个来源听到(时间重叠、文字高度相似),只保留较完整的一份,并在原始转写里标出还被谁听到;重复的那份转写和录音原件会被删除。",
            )}
          >
            <div className="space-y-3">
              <Switch
                checked={mergeEnabled}
                onChange={(checked) => {
                  setMergeEnabled(checked);
                  void handleSaveMerge(checked);
                }}
                label={t("合并重复的转写")}
              />

              <div className="flex flex-wrap items-center gap-2.5 text-sm">
                <label className="inline-flex items-center gap-2">
                  <span>{t("相似度阈值")}</span>
                  <input
                    type="number"
                    min={0.3}
                    max={0.95}
                    step={0.05}
                    className="lk-input w-24 text-sm tabular-nums"
                    value={mergeThreshold}
                    onChange={(e) => {
                      markDirty("mergeThreshold");
                      setMergeThreshold(e.target.value);
                    }}
                  />
                </label>
                <Button onClick={() => void handleSaveMerge(mergeEnabled)}>{t("保存")}</Button>
                <span className="text-xs text-[var(--text-muted)]">
                  {t("越高越严格(0.3 到 0.95),默认 0.6。")}
                </span>
              </div>
            </div>
          </Card>

          {/* 5. Audio file upload card */}
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <FileAudio className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("上传音频文件")}</span>
              </span>
            }
            subtitle={t("支持 .wav、.mp3、.m4a、.ogg、.flac、.webm、.mp4、.aac，最大 50 MB。")}
          >
            {audioUploadControls}
          </Card>
        </div>
      )}

      {/* Manage device sub-page */}
      {activeTab === "manage" && (
        managedDevice || managedPhone || managedDesktop ? (
          <>
            <Card
              title={managedName}
              subtitle={
                managedDesktop
                  ? managedDesktop.client === "macos"
                    ? "macOS"
                    : "Windows"
                  : managedPhone
                    ? t("手机")
                    : t("智能设备")
              }
            >
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={managedDevice?.approved === false ? "warn" : "neutral"}>
                    {managedDevice
                      ? managedDevice.approved
                        ? t("已授权设备令牌")
                        : t("待确认配对")
                      : managedPhone
                        ? t("手机上传令牌")
                        : t("桌面客户端令牌")}
                  </Badge>
                  {captureDeviceBadges(managedInput, {
                    via: managedDesktop?.via || managedPhone?.via || null,
                    seen: managedDevice?.last_seen_at ?? null,
                    approved: managedDevice?.approved ?? null,
                  })}
                  {connectionLabels(
                    managedInput,
                    managedDevice?.last_seen_at ?? null,
                    Boolean(managedDesktop || managedDevice?.recording_http),
                  )}
                </div>
                {(managedInput?.last_contact_at || managedDevice?.recording_http) && (
                  <p className="m-0 text-sm text-[var(--text-muted)]">
                    {t("这台设备定期同步配置，并在有录音时分段上传。")}
                  </p>
                )}
                {managedInput?.last_audio_at && (
                  <p className="m-0 text-sm">{t("最近音频 {0}", fmtTime(managedInput.last_audio_at, lang))}</p>
                )}
                <div className="flex flex-wrap gap-2">
                  {managedInput?.enabled && (
                    <Button
                      disabled={busyInput === managedInput.name}
                      onClick={() => void handleToggleInput(managedInput)}
                    >
                      {(pausedOverride[managedInput.name] ?? managedInput.paused) ? t("恢复接收") : t("暂停接收")}
                    </Button>
                  )}
                  <Button onClick={() => openRecordings(managedName)}>{t("查看记录")}</Button>
                  <Button
                    variant="danger"
                    onClick={() =>
                      void (managedDevice
                        ? handleRemoveDevice(managedName)
                        : managedDesktop
                          ? handleRemoveDesktop(managedName)
                          : handleRemovePhone(managedName))
                    }
                  >
                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                    {t("移除")}
                  </Button>
                </div>
              </div>
            </Card>
            {managedDevice && (managedInput?.last_contact_at || managedDevice.recording_http) && cacheSettings}
          </>
        ) : (
          <Card title={t("设备不存在或已移除")}>{null}</Card>
        )
      )}

      {/* Xiaozhi & ESP32 sub-pages */}
      {(activeTab === "xiaozhi" || activeTab === "esp32") && (
        <>
          {activeTab === "esp32" && (
            <Card
              title={t("Locket 录音固件")}
              subtitle={t("适用于 16 MB Flash 的小智方盒 1.54 英寸 Wi-Fi ESP32-S3。支持自动人声录音、microSD 离线缓存和补传。")}
            >
              <div className="space-y-3">
                <a
                  href={FIRMWARE_URL}
                  target="_blank"
                  rel="noreferrer"
                  className="lk-btn lk-btn-primary inline-flex items-center gap-1.5 px-3 py-2 text-sm no-underline"
                >
                  <ExternalLink className="h-4 w-4" aria-hidden="true" />
                  {t("固件与刷机说明")}
                </a>
                <CopyBox text={FIRMWARE_URL} />
                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("可以把上面的 GitHub 地址交给 Codex、Claude Code、DeepSeek Harness 或 WorkBuddy。让它先识别板型和分区，再按仓库说明刷机。")}
                </p>
              </div>
            </Card>
          )}
          <Card
            title={activeTab === "xiaozhi" ? t("小智热点配网") : t("刷机后配网")}
            subtitle={
              activeTab === "xiaozhi"
                ? t("适用于支持自定义 OTA 地址的小智固件。先生成一次性地址，再填到设备的热点配网页。")
                : t("插入 FAT32 microSD 卡。连接设备热点，在高级选项中填入生成的自定义 OTA 地址。")
            }
          >
            {bases.length ? (
              <div className="space-y-3">
                <label className="block space-y-1.5">
                  <span className="block text-sm font-medium">{t("设备将使用的网络")}</span>
                  <select
                    className="lk-select w-full"
                    value={setupBase}
                    disabled={generatingSetup}
                    onChange={(e) => {
                      setSetupBase(e.target.value);
                      setSetupUrl("");
                    }}
                  >
                    {bases.map((base) => (
                      <option key={base} value={base}>
                        {base.startsWith("https://") ? t("跨网络 · HTTPS") : t("同一局域网")} · {base}
                      </option>
                    ))}
                  </select>
                </label>
                {activeTab === "xiaozhi" && (
                  <CheckboxRow
                    checked={voice}
                    disabled={generatingSetup}
                    onChange={(checked) => {
                      setVoice(checked);
                      setSetupUrl("");
                    }}
                    label={t("允许语音查询记忆（额外授予读取权限）")}
                  />
                )}
                <Button variant="primary" disabled={generatingSetup || !setupBase} onClick={handleGenerateSetup}>
                  {t("生成一次性配网地址")}
                </Button>
                {setupUrl && (
                  <div aria-live="polite" className="space-y-2">
                    <CopyBox text={setupUrl} />
                    <p className="m-0 text-sm text-[var(--text-muted)]">
                      {t("连接设备热点，打开「高级选项」，粘贴到「自定义 OTA 地址」并保存 Wi-Fi。10 分钟内由第一台设备使用后自动配对。")}
                    </p>
                  </div>
                )}
                <Banner tone="warn">
                  {t("一次性配网地址含配对凭证，请勿转发或公开截图。设备丢失或怀疑令牌泄露时，请在「设备列表」及时移除该设备，吊销旧令牌。")}
                </Banner>
              </div>
            ) : (
              <div className="space-y-3">
                <Banner
                  tone="warn"
                  actions={
                    <div className="flex flex-wrap items-center gap-2">
                      {!access.in_container && !access.host_locked && !access.lan_enabled && (
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={async () => {
                            await handleToggleLan(true);
                            await onRestart();
                          }}
                        >
                          {t("一键开启局域网接入")}
                        </Button>
                      )}
                      {access.lan_enabled && access.restart_needed.length > 0 && (
                        <Button size="sm" variant="primary" onClick={() => void onRestart()}>
                          {t("重启服务")}
                        </Button>
                      )}
                      <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=network")}>
                        {t("网络接入")}
                      </Button>
                    </div>
                  }
                >
                  {access.in_container
                    ? t("填写 Docker 宿主机局域网地址或公网 HTTPS 地址后，即可生成配网地址。")
                    : access.lan_enabled && access.restart_needed.length > 0
                      ? t("已开启局域网接入，请重启 Locket 服务使其生效。")
                      : t("启用局域网或配置公网 HTTPS 后，即可生成配网地址。")}
                </Banner>
              </div>
            )}
          </Card>
          {activeTab === "esp32" && cacheSettings}
          {activeTab === "xiaozhi" && (
            <details className="lk-details">
              <summary>{t("设备已显示六位激活码")}</summary>
              <p className="text-sm text-[var(--text-muted)]">
                {t("适用于直连局域网的手动配对。只确认你手中设备当前显示的验证码。公网请使用一次性地址。")}
              </p>
              <div className="mb-3">
                <CheckboxRow
                  checked={approveVoice}
                  onChange={setApproveVoice}
                  label={t("允许语音查询记忆（额外授予读取权限）")}
                />
              </div>
              <form
                className="flex flex-wrap items-center gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  void handleApproveDevice();
                }}
              >
                <input
                  className="lk-input w-44"
                  inputMode="numeric"
                  maxLength={6}
                  value={approvalCode}
                  aria-label={t("6 位激活码")}
                  placeholder={t("6 位激活码")}
                  onChange={(e) => setApprovalCode(e.target.value.replace(/[^0-9]/g, ""))}
                />
                <Button type="submit" disabled={approvalCode.length !== 6}>
                  {t("确认配对")}
                </Button>
              </form>
            </details>
          )}
        </>
      )}

      {/* Phone sub-page */}
      {activeTab === "phone" && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Smartphone className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("添加手机")}</span>
              </span>
            }
            subtitle={t("生成一个只能上传音频的令牌和录音链接。用手机扫描二维码,在浏览器里打开即可录音。")}
          >
            {httpsBases.length > 0 && access.https_url ? (
              <div className="space-y-4">
                <label className="block space-y-1.5">
                  <span className="text-sm font-medium">{t("录音接入 HTTPS 地址")}</span>
                  <select
                    className="lk-input block w-full text-sm"
                    value={phoneBase}
                    onChange={(event) => {
                      markDirty("phoneBase");
                      setPhoneBase(event.target.value);
                      setPhoneResult(null);
                    }}
                  >
                    {httpsBases.map((item) => (
                      <option key={item.url} value={item.url}>
                        {item.url}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    maxLength={30}
                    className="lk-input w-56 text-sm"
                    placeholder={t("名称,如 iphone")}
                    value={phoneName}
                    onChange={(e) => setPhoneName(e.target.value)}
                  />
                  <Button variant="primary" disabled={busyPhone} onClick={handleGeneratePhoneQr}>
                    <QrCode className="h-4 w-4" aria-hidden="true" />
                    <span>{t("生成二维码")}</span>
                  </Button>
                </div>

                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("录音在手机端（/record）手动开始和停止，断网缓存仅保存在手机本地，恢复连接后自动补传（服务端不统计手机待传数量）。")}
                </p>

                {phoneResult && (
                  <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4">
                    <img
                      src={phoneResult.qr}
                      alt={t("手机录音二维码")}
                      width={220}
                      height={220}
                      className="h-56 w-56 rounded-lg border border-[var(--border-hairline)] bg-white p-2"
                    />
                    <CopyBox text={phoneResult.url} label={t("或在手机上打开:")} />
                    <Banner tone="info">
                      {t(
                        "链接里含有令牌 {0},只显示这一次,不要发给别人。不用时可在设备列表中移除手机。",
                        phoneResult.name,
                      )}
                    </Banner>
                    <Button size="sm" onClick={() => setPhoneResult(null)}>
                      {t("我已保存")}
                    </Button>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                {generatedOwnerToken && (
                  <div className="space-y-2">
                    <Banner tone="ok">
                      {t(
                        "已自动生成管理员令牌并开启公网访问保护（当前浏览器已自动登录），请妥善保存此令牌（仅显示一次）：",
                      )}
                    </Banner>
                    <CopyBox text={generatedOwnerToken} />
                    <Button size="sm" onClick={() => setGeneratedOwnerToken("")}>
                      {t("我已保存")}
                    </Button>
                  </div>
                )}
                <Banner
                  tone="warn"
                  actions={
                    <div className="flex flex-wrap items-center gap-2">
                      {!access.require_access_token && (
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={protecting}
                          onClick={() => void handleEnableProtection()}
                        >
                          {protecting ? t("正在开启…") : t("一键生成管理员令牌并开启鉴权")}
                        </Button>
                      )}
                      {!access.in_container && ts?.installed && ts?.running && ts?.mode === "off" && (
                        <Button
                          size="sm"
                          variant={access.require_access_token ? "primary" : "default"}
                          onClick={() => void handleSetTailscale("serve", false)}
                        >
                          {t("一键开启 Tailscale Serve")}
                        </Button>
                      )}
                      <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=network")}>
                        {t("局域网与 Tailscale")}
                      </Button>
                      <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=public")}>
                        {t("公网访问")}
                      </Button>
                    </div>
                  }
                >
                  {t("未检测到可用 HTTPS 地址。请先在「网络接入」开启 Tailscale，或在「公网访问」配置自定义 HTTPS 地址。")}
                </Banner>
              </div>
            )}
          </Card>

          {phones.length > 0 && (
            <Card title={t("已配对手机")}>
              <div className="divide-y divide-[var(--border-hairline)]">
                {phones.map((phone) => {
                  const input = inputs.find((entry) => entry.name === phone.name);
                  return (
                    <div
                      key={phone.name}
                      className="flex flex-wrap items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="break-all font-medium">{phone.name}</span>
                          <Badge>{t("手机上传令牌")}</Badge>
                          {captureDeviceBadges(input, { via: phone.via || null, seen: null, approved: null })}
                        </div>
                        {input?.last_audio_at && (
                          <div className="mt-1 text-xs text-[var(--text-muted)]">
                            {t("最近音频 {0}", fmtTime(input.last_audio_at, lang))}
                          </div>
                        )}
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <Button size="sm" onClick={() => openDevice(phone.name)}>
                          {t("管理设备")}
                        </Button>
                        <Button size="sm" variant="danger" onClick={() => void handleRemovePhone(phone.name)}>
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("移除")}</span>
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
