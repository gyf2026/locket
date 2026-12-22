import { nameConflictMessage, nameTaken } from "./sourceNames";
import { PairingProgress } from "./PairingProgress";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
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
import { ChunkErrorBoundary } from "../components/ChunkErrorBoundary";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { useViewActive } from "../components/KeepAlive";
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
import { useConsole } from "./ConsoleContext";
import { deviceSourceTone } from "../lib/deviceBadge";
import { inputDisplayName, inputStatusBadge, isPhoneToken, micStateTone, useConsoleAction, viaLabel } from "./consoleHelpers";

const CaptureView = lazy(() => import("./CaptureView").then((m) => ({ default: m.CaptureView })));
const MediaPanel = lazy(() => import("./ModelsView").then((m) => ({ default: m.MediaPanel })));

type DevicesTab =
  | "devices"
  | "add"
  | "voice"
  | "playback"
  | "capture"
  | "desktop"
  | "phone"
  | "recorder"
  | "esp32"
  | "manage"
  | "network"
  | "public";


const CHILD_TABS = new Set<DevicesTab>(["voice", "desktop", "phone", "recorder", "esp32", "manage"]);
const PERSISTED_DIRTY_FIELDS = new Set([
  "cacheMinutes",
  "publicUrl",
  "dockerLan",
  "selectedDevice",
  "mergeThreshold",
]);
const FIRMWARE_URL = "https://github.com/gyf2026/locket-memory/tree/main/firmware/esp32s3-xingzhi-cube-1.54tft-wifi";

export interface DevicesViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  onRestart: () => Promise<void>;
}

function resolveTab(route: ParsedRoute): DevicesTab {
  const rawTab = route.params.get("tab");
  if (
    rawTab === "add" ||
    rawTab === "voice" ||
    rawTab === "playback" ||
    rawTab === "network" ||
    rawTab === "public" ||
    rawTab === "capture" ||
    rawTab === "desktop" ||
    rawTab === "phone" ||
    rawTab === "recorder" ||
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
  const { registerDirty, discardRevision } = useConsole();
  const act = useConsoleAction(live);
  // 视图被隐藏时不轮询；切回前台后 effect 会重新拉一次。
  const viewActive = useViewActive();

  const activeTab = resolveTab(route);
  const isNetworkModule = activeTab === "network" || activeTab === "public";
  const isChildPage = CHILD_TABS.has(activeTab);
  const managedName = route.params.get("device") || "";

  // 记住设备主页滚动位置，从子页面返回「终端接入管理」主页时通过 requestAnimationFrame 恢复。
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
  const [sourceNames, setSourceNames] = useState<Array<{ name: string; display_name?: string }>>([]);
  const [phones, setPhones] = useState<TokenInfo[]>([]);
  const [desktops, setDesktops] = useState<TokenInfo[]>([]);
  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [audioDevices, setAudioDevices] = useState<AudioDevice[]>([]);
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

  // ESP32 state
  const [setupBase, setSetupBase] = useState("");
  const [setup, setSetup] = useState<{ url: string; setup_id?: string }>();
  const [generatingSetup, setGeneratingSetup] = useState(false);
  const setupRequest = useRef(0);
  const publicSection = useRef<HTMLDivElement>(null);
  const accessReady = Boolean(access);
  useEffect(() => {
    if (viewActive && activeTab === "public" && accessReady) publicSection.current?.scrollIntoView();
  }, [viewActive, activeTab, accessReady]);
  const [cacheMinutes, setCacheMinutes] = useState("");
  const [savingCache, setSavingCache] = useState(false);

  // Network & Public tab state
  const [funnelConfirm, setFunnelConfirm] = useState(false);
  const [ownerToken, setOwnerToken] = useState("");
  const [generatedOwnerToken, setGeneratedOwnerToken] = useState("");
  const [protecting, setProtecting] = useState(false);
  const [publicUrlInput, setPublicUrlInput] = useState("");
  const [dockerLanInput, setDockerLanInput] = useState("");

  const [customBase, setCustomBase] = useState("");
  const [customName, setCustomName] = useState("");
  const [customUrl, setCustomUrl] = useState("");
  const [customBusy, setCustomBusy] = useState(false);

  // Phone tab state
  const [returnQr, setReturnQr] = useState<{base: string; qr: string}>();
  const [phoneName, setPhoneName] = useState("");
  const [phoneBase, setPhoneBase] = useState("");
  const [busyPhone, setBusyPhone] = useState(false);
  const phoneConflict = nameTaken(phoneName, sourceNames);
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
  const hasPersistedDirty = () =>
    Object.keys(dirtyRef.current).some((field) => PERSISTED_DIRTY_FIELDS.has(field));
  const markDirty = (field: string) => {
    dirtyRef.current[field] = true;
    registerDirty("devices-form", hasPersistedDirty());
  };
  const clearDirty = (field: string) => {
    delete dirtyRef.current[field];
    registerDirty("devices-form", hasPersistedDirty());
  };

  useEffect(() => () => registerDirty("devices-form", false), [registerDirty]);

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
      setSourceNames([...activeTokens, ...(devRes.items ?? [])]);
      const nextPhones = activeTokens.filter(token => isPhoneToken(token) || token.client === "recorder");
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
      setCustomBase(prev => accRes.desktop_bases.some(b => b.url === prev)
        ? prev : accRes.https_url || accRes.desktop_bases[0]?.url || "");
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
    if (viewActive) void loadData();
  }, [activeTab, loadData, viewActive]);

  const lastDiscardRef = useRef(discardRevision);
  useEffect(() => {
    if (discardRevision === lastDiscardRef.current) return;
    lastDiscardRef.current = discardRevision;
    dirtyRef.current = {};
    registerDirty("devices-form", false);
    void loadData();
  }, [discardRevision, loadData, registerDirty]);

  // 只在输入源连接状态变化时重拉；状态对象每 2 秒可能变一次（最近音频时间），不能整对象当依赖，
  // 否则隐藏的视图也会跟着反复发请求。
  const sourcesKey = useMemo(() => {
    const s = live.status;
    if (!s) return "init";
    return (s.sources ?? []).map((x) => [x.name, x.online, x.paused, x.muted, x.mode, !!x.last_audio_at].join(":")).join("|");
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
  }, [sourcesKey, loadData, viewActive, activeTab]);

  useEffect(() => {
    setupRequest.current += 1;
    setGeneratingSetup(false);
    setCustomUrl("");
    setFunnelConfirm(false);
    setSetup(undefined);
    // 「仅显示一次」的 owner 令牌和手机二维码离开页签即销毁。
    setGeneratedOwnerToken("");
    setPhoneResult(null);
  }, [activeTab, viewActive]);

  // Optimistic mic controls for capture & summary cards
  const [micState, setMicState] = useOptimistic(live.status?.mic?.state ?? settings?.sources.mic.status?.state);
  const [micEnabled, setMicEnabled] = useOptimistic(Boolean(settings?.sources.mic.enabled));
  const [micAutoStart, setMicAutoStart] = useOptimistic(Boolean(settings?.sources.mic.auto_start));

  // Handlers: Devices
  const handleGenerateSetup = async () => {
    if (!setupBase) return;
    const request = ++setupRequest.current;
    setGeneratingSetup(true);
    setSetup(undefined);
    try {
      const res = await act(() =>
        apiPost<{ url: string; setup_id?: string }>("/api/admin/devices/setup", { base: setupBase }),
      );
      if (res?.url && request === setupRequest.current) {
        setSetup(res);
      }
    } finally {
      if (request === setupRequest.current) setGeneratingSetup(false);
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
    const res = await act(() => apiPost("/api/admin/devices/remove", { name: deviceName }), t("已移除"));
    if (res) {
      await loadData();
      if (activeTab === "manage") goBackToDevices();
    }
  };

  const handleRemovePhone = async (name: string) => {
    if (
      !(await confirm({
        title: t("移除录音设备"),
        message: t("移除后，原上传令牌将失效。"),
        confirmLabel: t("移除"),
        danger: true,
      }))
    ) {
      return;
    }
    const res = await act(() => apiPost("/api/admin/tokens/revoke", { name }), t("已移除"));
    if (res) {
      await loadData();
      if (activeTab === "manage") goBackToDevices();
    }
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
    if (minutes < (access?.esp32_cache_minutes ?? 0) && !(await confirm({
      title: t("缩短所有 ESP32 的缓存上限？"),
      message: t("最早的待传录音可能被清除，无法确定受影响的文件数量。"),
      confirmLabel: t("缩短上限"), danger: true,
    }))) return;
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

  const handleSaveMerge = async (nextEnabled?: boolean) => {
    if (nextEnabled !== undefined) {
      await act(() => apiPost("/api/admin/merge", { enabled: nextEnabled }));
      await loadData();
      return;
    }
    const similarity = parseNumber(mergeThreshold);
    if (similarity === null) {
      toast(t("请输入有效的数字"), true);
      return;
    }
    const res = await act(
      () =>
        apiPost("/api/admin/merge", {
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
    if (access?.tailscale.mode && access.tailscale.mode !== "off" && !(await confirm({
      title: t("更改当前网络入口？"),
      message: t("当前连接和使用此地址的设备可能断开。请先确认能从服务端电脑打开控制台。"),
      confirmLabel: t("继续"), danger: true,
    }))) return;
    setFunnelConfirm(false);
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
    if (await act(() => apiPost("/api/admin/desktop/revoke", { name }), t("已移除设备"))) {
      await loadData();
      if (activeTab === "manage") goBackToDevices();
    }
  };

  // Handlers: Phone
  const handleGeneratePhoneQr = async () => {
    if (busyPhone || phoneConflict) return;
    setBusyPhone(true);
    try {
      const res = await act(() =>
        apiPost<PhoneAddResult>("/api/admin/phone", { name: phoneName.trim(), base: phoneBase }),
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

  // HTTP 录音设备没有持续 WebSocket 连接。ESP32 默认每 30 秒同步一次配置，
  // 因此最近通信仍在窗口内时应视为在线，即使这段时间没有新的音频。
  const deviceContactFresh = (value: string | null | undefined) => {
    if (!value) return false;
    const timestamp = Date.parse(value);
    return Number.isFinite(timestamp) && Date.now() - timestamp <= 90_000;
  };

  const connectionLabels = (input: InputSourceStatus | undefined, seen: string | null, recordingHttp = false) => {
    const http = recordingHttp || !!input?.last_contact_at;
    const method = http ? t("HTTP 分段上传") : input?.online ? t("WebSocket 实时连接") : "";
    const lastContact = input?.last_contact_at || seen;
    return (
      <>
        {method && <Badge tone={http ? "accent" : "local"}>{t("连接方式 · {0}", method)}</Badge>}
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
    if (!input) return <Badge>{lang === "en" ? "Status unknown" : "状态未知"}</Badge>;
    return (
      <>
        {opts.via && <Badge tone={opts.via === "local" ? "local" : "cloud"}>{viaLabel(opts.via, t)}</Badge>}
        {input?.paused ? (
          <Badge tone="warn">{t("已暂停")}</Badge>
        ) : input?.online || deviceContactFresh(input.last_contact_at || opts.seen) ? (
          <Badge tone="ok">{t("已连接")}</Badge>
        ) : (
          <Badge>{input.last_contact_at || opts.seen ? t("可能离线") : t("状态未知")}</Badge>
        )}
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
          {t("保存公网地址前，请在上方启用访问令牌鉴权。")}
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
  const ownerBackup = generatedOwnerToken && (
    <div className="mb-3 space-y-2">
      <Banner tone="ok">
        {t("已开启访问保护，当前浏览器已登录。离开前请备份管理员令牌，仅显示一次。请勿粘贴到录音客户端。")}
      </Banner>
      <details className="lk-details">
        <summary>{t("查看并备份管理员令牌（仅用于网页登录）")}</summary>
        <CopyBox text={generatedOwnerToken} />
        <Button size="sm" onClick={() => setGeneratedOwnerToken("")}>{t("我已保存")}</Button>
      </details>
    </div>
  );

  if (isNetworkModule) {
    const backTab = route.params.get("from");
    return (
      <div className="space-y-4">
        {backTab === "agents" && (
          <Button onClick={() => navigateTo("#/console/agents")}>← {t("Agent 接入管理")}</Button>
        )}
        {backTab && ["esp32", "phone", "recorder", "desktop", "capture"].includes(backTab) &&
          <Button onClick={() => navigateTo("#/console/devices?tab=" + backTab + (route.params.get("platform") === "windows" ? "&platform=windows" : ""))}>
            ← {backTab === "capture" ? t("收音设置") : t("返回添加设备")}
          </Button>}
        <Card title={t("本机访问")} subtitle={t("仅在服务端电脑上使用此地址")}>
          <CopyBox text={`http://127.0.0.1:${access.port}`} />
        </Card>
        {restartBanner}

          <div className="space-y-4">
            <p className="m-0 text-sm text-[var(--text-muted)]">
              {t("配置 Locket 的局域网和 HTTPS 访问。请在添加 ESP32 时生成设备配网地址。")}
            </p>

            <div className="space-y-4">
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
                        {t("Docker 部署请填写设备能访问的宿主机局域网 IP 或主机名，以及 Docker 映射到宿主机的端口。此地址将用于 ESP32 的局域网配网。")}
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
                        {t("容器部署请在宿主机配置 Tailscale Serve 或 Funnel，再在下方填写转发后的 HTTPS 地址。")}
                      </p>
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
                                ? t("Funnel 已开启")
                                : t("未开启")}
                          </Badge>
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
                          "Serve 仅供能访问你的 Tailnet 的网络使用。普通外部 Wi-Fi 上的 ESP32 可用 Funnel 或其他公网隧道。",
                        )}
                      </p>

                      {ts.mode !== "funnel" && <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2.5">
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
                              <Banner tone="warn">
                                {t("开放 Funnel 或其他公网转发前，请启用令牌鉴权。裸 TCP 转发连到本机控制端口时，无法分辨远端和本机请求。")}
                              </Banner>
                            )}
                            <div>
                              <Button
                                size="sm"
                                disabled={!funnelConfirm || !funnelFree || !access.require_access_token}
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
                      </div>}
                    </div>
                  )}
                </div>
              </Card>
            </div>
          </div>
          <details className="lk-card p-4 text-sm">
            <summary className="cursor-pointer font-medium">{t("如何验证公网访问？")}</summary>
            <p>{t("手机关闭 Wi-Fi 和私网连接，使用移动数据打开公网地址。能看到登录页说明该网络可达，设备上传仍需单独确认。")}</p>
          </details>
          <div ref={publicSection} id="public-access" className="space-y-4 scroll-mt-32">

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
              {ownerBackup}
              {access.require_access_token ? (
                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("本机访问也需要登录。请在终端接入管理中为桌面客户端生成一次性授权链接。")}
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

            <div>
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

            </div>

            <details className="lk-details">
              <summary>{t("高级 · 自定义音频接入")}</summary>
            <Card
              title={t("高级 · 自定义音频接入")}
              actions={
                <Badge tone={access.network_enabled ? "ok" : "warn"}>
                  {access.network_enabled ? t("已开启") : t("已暂停")}
                </Badge>
              }
            >
              <div className="space-y-3">
                <Button size="sm" onClick={openCaptureSettings}>{t("收音设置")}</Button>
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
                  {t("Agent 接入管理")}
                </Button>
              </div>
            </Card>
            </details>
          </div>
      </div>
    );
  }

  // ============================================================================
  // MODULE 2: 终端接入管理 (devices | capture | desktop | phone | recorder | esp32 | manage)
  // ============================================================================
  return (
    <div className="space-y-4">
      {!isChildPage && (
        <UnderlineTabs
          value={activeTab}
          ariaLabel={t("终端接入管理")}
          options={CONSOLE_TABS.devices.map(tab => ({ value: tab.tab as DevicesTab, label: t(tab.label) }))}
          onChange={setTab}
        />
      )}
      {isChildPage && (
        <Button variant="ghost" onClick={() => activeTab === "voice" ? openCaptureSettings()
          : activeTab === "manage" ? goBackToDevices() : setTab("add")}>
          <ArrowLeft className="h-4 w-4" aria-hidden="true" />
          {activeTab === "voice" ? t("收音设置") : activeTab === "manage" ? t("已接入设备") : t("添加设备")}
        </Button>
      )}
      {activeTab === "voice" && (
        <ChunkErrorBoundary resetKey={activeTab}>
          <Suspense fallback={<SkeletonCard lines={4} />}>
            <MediaPanel section="speaker" live={live} active={viewActive} />
            <CaptureView section="voice" live={live} visible={viewActive} />
          </Suspense>
        </ChunkErrorBoundary>
      )}
      {activeTab === "playback" && (
        <ChunkErrorBoundary resetKey={activeTab}>
          <Suspense fallback={<SkeletonCard lines={4} />}>
            <MediaPanel section="tts" live={live} active={viewActive} />
          </Suspense>
        </ChunkErrorBoundary>
      )}
      {activeTab === "desktop" && viewActive && (
        <DesktopSetup
          sourceNames={sourceNames}
          key={route.params.get("platform")}
          platform={route.params.get("platform") === "windows" ? "windows" : "macos"}
          access={access}
          onCreated={loadData}
          onOpenNetwork={() => navigateTo("#/console/devices?tab=network&from=desktop&platform=" + (route.params.get("platform") === "windows" ? "windows" : "macos"))}
          onRestart={onRestart}
        />
      )}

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
              <Button size="sm" variant="primary" onClick={() => setTab("add")}>
                {t("添加设备")}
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
                  kind: t("ESP32 设备"),
                  authLabel: device.approved ? t("已授权设备令牌") : t("待确认配对"),
                  via: null as string | null,
                  approved: device.approved,
                  seen: device.last_seen_at,
                  remove: () => void handleRemoveDevice(device.name),
                  recordingHttp: Boolean(device.recording_http),
                })),
                ...phones.map((phone) => ({
                  name: phone.name,
                  kindKey: phone.client === "recorder" ? "recorder" : "phone",
                  kind: phone.client === "recorder" ? t("通用录音") : t("浏览器录音"),
                  authLabel: t("录音上传令牌"),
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
                    className="-mx-2 flex flex-wrap items-center justify-between gap-3 px-2 py-3 transition-colors hover:rounded-xl hover:bg-[var(--bg-secondary)]/45 focus-within:rounded-xl first:pt-1.5 last:pb-1.5"
                  >
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        {row.remove ? (
                          <button
                            type="button"
                            className="cursor-pointer break-all text-left font-medium text-[var(--accent-fg)] hover:underline"
                            onClick={() => openDevice(row.name)}
                          >
                            {sourceNames.find(entry => entry.name === row.name)?.display_name || inputDisplayName(row.name, t)}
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
                          captureDeviceBadges(input, {
                            via: row.via,
                            seen: row.seen,
                            approved: row.approved,
                          })
                        )}
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-xs text-[var(--text-muted)]">
                        <span>
                          {row.name === "mic"
                            ? localMicClient
                              ? t("已交由本地客户端 {0} 录音", localMicClient)
                              : t("本机内置输入")
                            : row.kind}
                        </span>
                        {row.authLabel && <span>· {row.authLabel}</span>}
                        {input?.last_audio_at && (
                          <span>· {t("最近音频 {0}", fmtTime(input.last_audio_at, lang))}</span>
                        )}
                        {input && (input.stored_at || input.transcribed_at) && (
                          <span>
                            · {lang === "en" ? "Audio stored" : "音频入库"} {fmtTime(input.stored_at || input.transcribed_at, lang)}
                          </span>
                        )}
                        {input?.transcribed_at && (
                          <span>
                            · {lang === "en" ? "Transcribed" : "转写"} {fmtTime(input.transcribed_at, lang)}
                          </span>
                        )}
                        {row.name !== "mic" && (
                          <span className="inline-flex flex-wrap items-center gap-1.5">
                            {connectionLabels(input, row.seen, row.recordingHttp)}
                          </span>
                        )}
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
          {cacheSettings}
        </>
      )}
      {activeTab === "add" && (
          <Card title={t("你想接入哪种设备？")} subtitle={t("选择目标设备，按提示完成配对。录音由设备端启动。")}>
            <div className="grid gap-3 sm:grid-cols-3">
              {([
                { tab: "desktop", platform: "windows", title: "添加 Windows", note: "下载客户端并接入录音", icon: Monitor },
                { tab: "desktop", platform: "macos", title: "添加 Mac", note: "下载客户端并接入录音", icon: Laptop },
                { tab: "phone", title: "手机或电脑浏览器", note: "扫描二维码，在浏览器录音", icon: Smartphone },
                { tab: "esp32", title: "添加 ESP32", note: "刷入 Locket 固件，支持离线录音", icon: Cpu },
                { tab: "recorder", title: "通用录音", note: "生成链接，接入自定义客户端", icon: Radio },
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
      )}

      {/* Capture sub-page */}
      {activeTab === "capture" && (
        <div className="space-y-4">
          <Card title={t("声纹管理")} subtitle={t("让 Locket 认出说话人。可用已有录音，也可以现场录制。")}>
            <Button onClick={() => setTab("voice")}>{t("录入与确认")}</Button>
          </Card>
          <Card
            title={t("服务端麦克风")}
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
                label={t("启用服务端麦克风（重启后保留）")}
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
                label={t("允许接收网络录音")}
              />
              <div>
                <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/devices?tab=network&from=capture")}>
                  {t("网络管理")}
                </Button>
              </div>
            </div>
          </Card>

          {/* 3. Multi-device duplicate merge card */}
          <Card
            title={t("多个输入源同时收音")}
            subtitle={t(
              "几个输入源可以同时记录。如果同一段话被多个来源听到(时间重叠、文字高度相似),只保留较完整的一份,并在原始转写里标出还被谁听到;重复的那份转写和录音原件会被删除。",
            )}
          >
            <div className="space-y-3">
              <Switch
                checked={mergeEnabled}
                onChange={async (checked) => {
                  if (checked && !(await confirm({
                    title: t("开启重复录音合并？"),
                    message: t("多个来源的重复转写和录音原件会被删除。"),
                    confirmLabel: t("开启合并"), danger: true,
                  }))) return;
                  await handleSaveMerge(checked);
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
                <Button onClick={() => void handleSaveMerge()}>{t("保存")}</Button>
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
                    ? managedPhone.client === "recorder" ? t("通用录音") : t("浏览器录音")
                    : t("ESP32 设备")
              }
            >
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge
                    tone={
                      managedDevice?.approved === false
                        ? "warn"
                        : deviceSourceTone(
                            managedName,
                            managedDevice ? "device" : managedPhone?.client || managedDesktop?.client || "phone",
                          )
                    }
                  >
                    {managedDevice
                      ? managedDevice.approved
                        ? t("已授权设备令牌")
                        : t("待确认配对")
                      : managedPhone
                        ? t("录音上传令牌")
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
          </>
        ) : (
          <Card title={t("设备不存在或已移除")}>{null}</Card>
        )
      )}

      {/* ESP32 recorder */}
      {activeTab === "esp32" && (
        <>
          <ol className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4">
            {[t("选择网络"), t("生成配网地址"), t("等待设备上线"), t("接收音频")].map((label, i) =>
              <li key={label} className="rounded-lg bg-[var(--accent-soft)] p-2 text-[var(--accent-fg)]">{i + 1} · {label}</li>)}
          </ol>
          <details className="lk-card p-4">
              <summary className="cursor-pointer font-medium">{lang === "en" ? "Flash with an agent · instructions and prompt" : "建议由 Agent 协助刷入 · 查看说明和提示词"}</summary>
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

                <p className="m-0 text-sm text-[var(--text-muted)]">
                  {t("建议交给 Agent 协助刷机。复制下面的提示和仓库地址。")}
                </p>
                <CopyBox text={(lang === "en" ? "Identify my ESP32 board, find the matching official 78/xiaozhi-esp32 release, port the Locket recorder modules using this guide, then back up, flash and verify. " : "请识别 ESP32 开发板准确型号，查询匹配的小智官方固件及源码，按仓库说明移植 Locket 录音、缓存和上传模块，核对分区并备份后刷入，验证录音与断网补传。参考 ") + FIRMWARE_URL} />
              </div>
            </Card>
          </details>
          <Card
            title={t("刷机后配网")}
            subtitle={t("插入 FAT32 microSD 卡。连接设备热点，在高级选项中填入生成的自定义 OTA 地址。")}
          >
            {access.xiaozhi_enabled === false ? (
              <Banner tone="warn">{t("服务端已关闭 ESP32 接入，请先在服务端启用。")}</Banner>
            ) : bases.length ? (
              <div className="space-y-3">
                <label className="block space-y-1.5">
                  <span className="block text-sm font-medium">{t("设备将使用的网络")}</span>
                  <select
                    className="lk-select w-full"
                    value={setupBase}
                    disabled={generatingSetup}
                    onChange={(e) => {
                      setSetupBase(e.target.value);
                      setSetup(undefined);
                    }}
                  >
                    {bases.map((base) => (
                      <option key={base} value={base}>
                        {base.startsWith("https://") ? t("跨网络 · HTTPS") : t("同一局域网")} · {base}
                      </option>
                    ))}
                  </select>
                </label>
                {setupBase.startsWith("https://") && <span className="block text-xs text-[var(--text-muted)]">{t("外网可达性未验证")}</span>}
                {setup && viewActive
                  ? <PairingProgress setup={setup} onDevices={goBackToDevices} />
                  : <Button variant="primary" disabled={generatingSetup || !setupBase} onClick={handleGenerateSetup}>
                      {t("生成一次性配网地址")}
                    </Button>}
                {setup && <Button size="sm" variant="ghost" onClick={() => setSetup(undefined)}>{t("收起配网信息")}</Button>}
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
                      <Button size="sm" variant="primary" onClick={() => navigateTo("#/console/devices?tab=network&from=" + activeTab)}>
                        {t("前往网络管理")}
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
        </>
      )}

      {activeTab === "recorder" && (
        <Card title={t("通用录音")} subtitle={lang === "en" ? "For scripts, applications and custom hardware." : "适用于脚本、自建客户端和其他录音硬件。"}>
          <div className="space-y-3 text-sm">
            <label className="block">{t("设备名称")}
              <input className="lk-input w-full" value={customName} maxLength={24} placeholder="studio-01"
                disabled={customBusy} onChange={e => { setCustomName(e.target.value); setCustomUrl(""); }} />
            </label>
            <label className="block">{lang === "en" ? "Server address" : "接入地址"}
              <select className="lk-input w-full" value={customBase} disabled={customBusy}
                onChange={e => { setCustomBase(e.target.value); setCustomUrl(""); }}>
                {access.desktop_bases.map(b => <option key={b.url} value={b.url}>{b.url}</option>)}
              </select>
            </label>
            <p>{lang === "en" ? "127.0.0.1 works on this computer only. Use HTTPS outside trusted networks." : "127.0.0.1 仅供本机使用。局域网 HTTP 明文传输，请仅在可信网络使用，跨网请选择 HTTPS。"}</p>
            <Button onClick={() => navigateTo("#/console/devices?tab=network&from=recorder")}>{t("前往网络管理")}</Button>
            <Button variant="primary" disabled={!customBase || customBusy} onClick={async () => {
              const id = ++setupRequest.current;
              setCustomBusy(true);
              setCustomUrl("");
              try {
                const res = await act(() => apiPost<{url: string}>("/api/admin/recorders/pair", {base: customBase, name: customName.trim()}));
                if (id === setupRequest.current && res) setCustomUrl(res.url);
              } finally { setCustomBusy(false); }
            }}>{lang === "en" ? "Generate pairing link" : "生成录音接入链接"}</Button>
            {customUrl && <CopyBox text={customUrl} />}
            <ol className="list-decimal space-y-2 pl-5">
              <li>{lang === "en" ? "POST to the private link once within 10 minutes. Save server and recording_token securely on the client." : "10 分钟内向链接发送一次空 POST 请求。链接仅可兑换一次，请勿公开。客户端持久保存返回的 server 和 recording_token。"}</li>
              <li>{lang === "en" ? "POST mono 16 kHz signed 16-bit little-endian PCM to the endpoint below. Use a unique 24-character lowercase hex ID per clip and the start time in Unix milliseconds." : "向以下接口 POST 单声道 16 kHz、16 位小端有符号原始 PCM。每段使用 24 位小写十六进制唯一 ID 和录音开始时的 Unix 毫秒时间戳。"}</li>
            </ol>
            <pre className="overflow-auto rounded-lg bg-[var(--bg-canvas)] p-3 text-xs">{"POST " + customBase + "/api/recordings\nAuthorization: Bearer <recording_token>\nContent-Type: application/octet-stream\nRecording-Id: <24-hex-digits>\nRecorded-At-Ms: <unix-ms>"}</pre>
            <p>{lang === "en" ? "Up to 60 seconds per clip. HTTP 204 confirms receipt. Remove the device to revoke access." : "每段最长 60 秒。收到 204 表示已保存。可在已接入设备中移除并撤销上传权限。"}</p>
            <Button onClick={goBackToDevices}>{t("已接入设备")} →</Button>
          </div>
        </Card>
      )}

      {/* Phone sub-page */}
      {activeTab === "phone" && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Smartphone className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("手机或电脑浏览器")}</span>
              </span>
            }
            subtitle={t("手机扫码或电脑打开链接配对。下次用同一浏览器打开书签即可录音。")}
          >
            {httpsBases.length > 0 && access.https_url ? (
              <div className="space-y-4">
                <details className="lk-details">
                  <summary className="break-all">{lang === "en" ? "Browser name and address" : "浏览器名称与地址"} · {phoneName.trim() || "phone"} · {phoneBase}</summary>
                  {httpsBases.length > 1 && <label className="block space-y-1.5">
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
                  </label>}
                  <label className="block text-sm">{t("设备名称（选填）")}
                    <input
                      type="text"
                      maxLength={30}
                      className="lk-input block w-full text-sm"
                      placeholder={t("名称,如 iphone")}
                      value={phoneName}
                      onChange={(e) => { setPhoneName(e.target.value); setPhoneResult(null); }}
                    />
                  </label>
                </details>
                <div>
                  {phoneConflict && !phoneResult && <p role="alert" className="text-xs text-[var(--bad-fg)]">{nameConflictMessage(lang)}</p>}
                  <Button variant="primary" disabled={busyPhone || phoneConflict} onClick={handleGeneratePhoneQr}>
                    <QrCode className="h-4 w-4" aria-hidden="true" />
                    <span>{t("生成二维码")}</span>
                  </Button>
                </div>

                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("请在个人浏览器中配对，上传凭证将保存在该浏览器。录音需手动开始，断网缓存恢复联网后可补传。")}
                </p>

                <CopyBox text={phoneBase + "/record"} label={lang === "en" ? "Bookmark after pairing" : "配对后可收藏的固定地址"} />
                {returnQr?.base === phoneBase ? (
                  <img src={returnQr.qr} width={180} height={180} alt="/record" />
                ) : <Button size="sm" onClick={async () => {
                  const result = await act(() => apiPost<{qr: string}>("/api/admin/phone/return", {base: phoneBase}));
                  if (result) setReturnQr({base: phoneBase, qr: result.qr});
                }}>{lang === "en" ? "Return QR code for paired browsers" : "显示已配对浏览器的回访二维码"}</Button>}
                {phoneResult && (
                  <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4">
                    <img
                      src={phoneResult.qr}
                      alt={t("手机录音二维码")}
                      width={220}
                      height={220}
                      className="h-56 w-56 rounded-lg border border-[var(--border-hairline)] bg-white p-2"
                    />
                    <CopyBox text={phoneResult.url} label={lang === "en" ? "First pairing link" : "首次配对链接"} />
                    <Banner tone="info">
                      {lang === "en" ? "First scan only. Redeem within 10 minutes in your usual browser." : "首次配对请用常用浏览器在 10 分钟内扫码，仅可兑换一次。"}
                    </Banner>
                    <Button size="sm" onClick={async () => {
                      const secret = new URLSearchParams(new URL(phoneResult.url).hash.slice(1)).get("pair");
                      const result = await act(() => apiPost<{ok: boolean}>("/api/admin/phone/cancel", {secret}));
                      if (result) {
                        if (!result.ok) toast(lang === "en" ? "Expired or already paired. Remove paired devices below." : "已过期或已兑换，已配对的设备请在下方移除。");
                        setPhoneResult(null);
                        await loadData();
                      }
                    }}>
                      {lang === "en" ? "Cancel pairing" : "取消配对"}
                    </Button>
                  </div>
                )}
              </div>
            ) : (
              <div className="space-y-3">
                <Banner tone="warn" actions={
                  <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=network&from=phone")}>
                    {t("前往网络管理")}
                  </Button>
                }>
                  {t("未检测到可用 HTTPS 地址。请先在「网络管理」开启 Tailscale，或配置自定义 HTTPS 地址。")}
                </Banner>
              </div>
            )}
          </Card>

          {phones.some(isPhoneToken) && (
            <Card title={lang === "en" ? "Paired browsers" : "已配对浏览器"}>
              <div className="divide-y divide-[var(--border-hairline)]">
                {phones.filter(isPhoneToken).map((phone) => {
                  const input = inputs.find((entry) => entry.name === phone.name);
                  return (
                    <div
                      key={phone.name}
                      className="flex flex-wrap items-center justify-between gap-3 py-2.5 first:pt-0 last:pb-0"
                    >
                      <div className="min-w-0">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="break-all font-medium">{phone.name}</span>
                          <Badge>{t("录音上传令牌")}</Badge>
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
