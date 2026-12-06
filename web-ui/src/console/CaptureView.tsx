import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronDown,
  FileAudio,
  Mic,
  Pause,
  Play,
  Trash2,
  Upload,
  UserCheck,
} from "lucide-react";
import { UploadResult } from "../components/UploadResult";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiBinary, apiGet, apiIngestFile, apiPost } from "../lib/api";
import { recordPcm } from "../lib/audioRecorder";
import { fmtTime, micStateLabel } from "../lib/format";
import type {
  AsrDownloadStatus,
  AudioDevice,
  IngestResult,
  SettingsResponse,
  VoiceStatus,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, type ParsedRoute } from "../router";
import { micStateTone, modeBadge, useConsoleAction } from "./consoleHelpers";

type CaptureTab = "sources" | "asr" | "voice";

const ENROLL_SECONDS = 20;
const TEST_SECONDS = 6;

const ASR_LANGUAGE_CHIPS: Array<{ code: string; labelKey: string }> = [
  { code: "", labelKey: "自动识别" },
  { code: "zh", labelKey: "普通话 (zh)" },
  { code: "yue", labelKey: "粤语 (yue)" },
  { code: "en", labelKey: "英语 (en)" },
  { code: "ja", labelKey: "日语 (ja)" },
  { code: "ko", labelKey: "韩语 (ko)" },
];

interface VoiceTestVerdict {
  mean: number;
  min: number;
  max: number;
  threshold: number;
  verdict: "me" | "other" | string;
  best_label?: string;
  best_id?: number;
}

export interface CaptureViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
}

function sizeText(mb: number): string {
  return mb >= 1000 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`;
}

interface PcmRecorderBoxProps {
  seconds: number;
  buttonLabel: string;
  onRecorded: (buffer: ArrayBuffer, setStatus: (msg: string) => void) => Promise<void>;
}

function PcmRecorderBox({ seconds, buttonLabel, onRecorded }: PcmRecorderBoxProps) {
  const { t } = useI18n();
  const { toast } = useToast();
  const [recording, setRecording] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [remaining, setRemaining] = useState(seconds);
  const [peak, setPeak] = useState(0);
  const [statusText, setStatusText] = useState("");
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const handleStart = async () => {
    const controller = new AbortController();
    abortRef.current = controller;
    setRecording(true);
    setProcessing(false);
    setRemaining(seconds);
    setPeak(0);
    setStatusText(t("录音中… 还剩 {0} 秒", seconds));

    try {
      const buffer = await recordPcm(
        seconds,
        (elapsed, currentPeak) => {
          setPeak(currentPeak);
          setRemaining(Math.max(0, Math.ceil(seconds - elapsed)));
          setStatusText(t("录音中… 还剩 {0} 秒", Math.max(0, Math.ceil(seconds - elapsed))));
        },
        controller.signal,
        t("这个浏览器不能录音。请在电脑上用 http://localhost 打开管理后台,或通过 HTTPS 访问。"),
      );
      setRecording(false);
      setPeak(0);
      setProcessing(true);
      setStatusText(t("正在处理…(第一次会下载约 28MB 的声纹模型)"));
      await onRecorded(buffer, setStatusText);
    } catch (err) {
      setStatusText("");
      if (err instanceof Error && err.name === "NotAllowedError") {
        toast(t("没有麦克风权限,请在浏览器设置里允许。"), true);
      } else if (err instanceof Error && err.name === "AbortError") {
        // Unmounted or cancelled before recording started
      } else {
        toast(err instanceof Error ? err.message : String(err), true);
      }
    } finally {
      abortRef.current = null;
      setRecording(false);
      setProcessing(false);
      setPeak(0);
    }
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2.5">
        <Button
          variant="primary"
          disabled={recording || processing}
          onClick={handleStart}
        >
          <Mic className="h-3.5 w-3.5" aria-hidden="true" />
          <span>{buttonLabel}</span>
        </Button>
        <Button
          disabled={!recording}
          onClick={() => abortRef.current?.abort()}
        >
          {t("提前结束")}
        </Button>
        <progress className="lk-progress w-40" max={1} value={peak} aria-label={t("音量")} />
        {recording && (
          <span className="text-xs tabular-nums text-[var(--text-muted)]">
            {remaining}s
          </span>
        )}
      </div>
      {statusText && (
        <p className="m-0 text-xs text-[var(--text-muted)]">{statusText}</p>
      )}
    </div>
  );
}

export function CaptureView({ route, live }: CaptureViewProps) {
  const { t, tb, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const act = useConsoleAction(live);

  const rawTab = route.params.get("tab");
  const activeTab: CaptureTab =
    rawTab === "asr" || rawTab === "voice" ? rawTab : "sources";

  const setTab = (next: CaptureTab) => {
    navigateTo(`#/console/capture?tab=${next}`);
  };

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [devices, setDevices] = useState<AudioDevice[]>([]);
  const [voice, setVoice] = useState<VoiceStatus | null>(null);
  const [loading, setLoading] = useState(true);

  // Sources form state
  const [selectedDevice, setSelectedDevice] = useState("");
  const [mergeEnabled, setMergeEnabled] = useState(false);
  const [mergeThreshold, setMergeThreshold] = useState("0.6");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploading, setUploading] = useState(false);
  const [uploadResult, setUploadResult] = useState<IngestResult | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // ASR form state (preserved even while live.asrDownloads updates)
  const [asrModel, setAsrModel] = useState("");
  const [asrLang, setAsrLang] = useState("");
  const [asrMirror, setAsrMirror] = useState("");
  const [cloudProvider, setCloudProvider] = useState("openai");
  const [cloudUrl, setCloudUrl] = useState("");
  const [cloudModel, setCloudModel] = useState("whisper-1");
  const [cloudKey, setCloudKey] = useState("");
  const [cloudConsent, setCloudConsent] = useState(false);
  const asrInitializedRef = useRef(false);

  // Voice form state
  const [voicePerson, setVoicePerson] = useState("");
  const [voiceLabel, setVoiceLabel] = useState("");
  const [selectedRecordingId, setSelectedRecordingId] = useState("");
  const [thresholdInput, setThresholdInput] = useState("0.65");
  const [savedThreshold, setSavedThreshold] = useState(0.65);
  const [testVerdict, setTestVerdict] = useState<VoiceTestVerdict | null>(null);

  const loadData = useCallback(async () => {
    try {
      const [s, devRes, v] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        apiGet<{ items: AudioDevice[] }>("/api/admin/audio/devices").catch(() => ({ items: [] })),
        apiGet<VoiceStatus>("/api/admin/voice").catch(() => null),
      ]);
      setSettings(s);
      setDevices(devRes.items ?? []);
      setSelectedDevice(s.sources.mic.device || "");
      setMergeEnabled(s.sources.merge.enabled);
      setMergeThreshold(String(s.sources.merge.min_similarity));

      if (!asrInitializedRef.current) {
        asrInitializedRef.current = true;
        setAsrModel(s.asr.model);
        setAsrLang(s.asr.language || "");
        setAsrMirror(s.asr.mirror || "");
        setCloudProvider(s.asr.cloud.provider || "openai");
        setCloudUrl(s.asr.cloud.base_url || "");
        setCloudModel(s.asr.cloud.model || "whisper-1");
        setCloudConsent(Boolean(s.asr.cloud.consent));
      }

      if (v) {
        setVoice(v);
        setThresholdInput(String(v.threshold));
        setSavedThreshold(v.threshold);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  // Live ASR downloads merged with initial settings downloads without touching form state
  const downloadsMap: Record<string, AsrDownloadStatus> = useMemo(() => {
    if (Object.keys(live.asrDownloads).length > 0) {
      return live.asrDownloads;
    }
    return settings?.asr.downloads ?? {};
  }, [live.asrDownloads, settings?.asr.downloads]);

  const activeDownloads = useMemo(
    () =>
      Object.entries(downloadsMap).filter(
        ([, d]) => d.state !== "done" || Boolean(settings?.asr.pending),
      ),
    [downloadsMap, settings?.asr.pending],
  );

  // Refresh settings once when a download finishes so model.downloaded flag updates
  const prevDownloadingCountRef = useRef(0);
  useEffect(() => {
    const downloadingCount = Object.values(downloadsMap).filter(
      (d) => d.state === "downloading",
    ).length;
    if (prevDownloadingCountRef.current > 0 && downloadingCount === 0) {
      void loadData();
    }
    prevDownloadingCountRef.current = downloadingCount;
  }, [downloadsMap, loadData]);

  if (loading && !settings) {
    return (
      <Card title={t("采集与声纹")}>
        <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
      </Card>
    );
  }

  if (!settings) return null;

  const mic = settings.sources.mic;
  const micStatus = live.status?.mic ?? mic.status;
  const wsOrigin =
    typeof window !== "undefined" ? window.location.origin.replace(/^http/, "ws") : "ws://localhost";
  const wsUrl = `${wsOrigin}/ws/audio`.replace("localhost", t("<电脑的局域网 IP>"));

  const selectedAsrModelInfo = settings.asr.models.find((m) => m.name === asrModel);
  const currentAsrModelLabel =
    settings.asr.models.find((m) => m.name === settings.asr.model)?.label || settings.asr.model;

  // Handlers: Sources
  const handleToggleMic = async (enabled: boolean) => {
    await act(
      () => apiPost("/api/admin/mic", { enabled }),
      enabled ? t("已打开麦克风") : t("已关闭麦克风"),
    );
    await loadData();
  };

  const handleApplyDevice = async () => {
    await act(() => apiPost("/api/admin/mic", { device: selectedDevice }), t("已切换输入设备"));
    await loadData();
  };

  const handleToggleMicPause = async (paused: boolean) => {
    await act(
      () => apiPost("/api/admin/listening", { paused, source: "mic" }),
      paused ? t("已暂停") : t("已恢复"),
    );
    await loadData();
  };

  const handleSaveMerge = async (nextEnabled = mergeEnabled) => {
    await act(
      () =>
        apiPost("/api/admin/merge", {
          enabled: nextEnabled,
          min_similarity: Number(mergeThreshold),
        }),
      t("已保存"),
    );
    await loadData();
  };

  const handleToggleNetwork = async (enabled: boolean) => {
    await act(() => apiPost("/api/admin/network", { enabled }), t("已保存"));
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

  // Handlers: ASR
  const handleSaveLocalAsr = async () => {
    const res = await act(() =>
      apiPost<{ downloading?: boolean }>("/api/admin/asr/local", {
        model: asrModel,
        language: asrLang.trim(),
      }),
    );
    if (res) {
      toast(
        res.downloading
          ? t("开始下载 {0},完成后自动切换", asrModel)
          : t("已切换到本地识别"),
      );
      await loadData();
    }
  };

  const handleSaveMirror = async () => {
    await act(() => apiPost("/api/admin/asr/mirror", { mirror: asrMirror }), t("已保存"));
    await loadData();
  };

  const handleSaveCloudAsr = async () => {
    const res = await act(
      () =>
        apiPost("/api/admin/asr/cloud", {
          provider: cloudProvider,
          base_url: cloudUrl.trim() || null,
          model: cloudModel.trim(),
          api_key: cloudKey.trim() || null,
          consent: cloudConsent,
        }),
      t("已启用云端识别"),
    );
    if (res) {
      setCloudKey("");
      await loadData();
    }
  };

  const handleUseCloudAsr = async () => {
    await act(() => apiPost("/api/admin/asr/use", { provider: "cloud" }), t("已切换到云端识别"));
    await loadData();
  };

  // Handlers: Voice
  const saveThreshold = async (): Promise<boolean> => {
    const value = Number(thresholdInput);
    if (value === savedThreshold) return true;
    const res = await act(() => apiPost("/api/admin/speaker", { threshold: value }), t("已保存"));
    if (!res) {
      setThresholdInput(String(savedThreshold));
      return false;
    }
    setSavedThreshold(value);
    return true;
  };

  const handleToggleSpeakerLabeling = async (enabled: boolean) => {
    await act(() => apiPost("/api/admin/speaker", { enabled }), t("已保存"));
    await loadData();
  };

  const handleEnrollFromRecording = async () => {
    if (!selectedRecordingId) return;
    await act(
      () =>
        apiPost("/api/admin/voice/enroll_recording", {
          person: voicePerson.trim(),
          label: voiceLabel.trim(),
          audio_id: Number(selectedRecordingId),
        }),
      t("已添加一份样本,只保存在本机。"),
    );
    setSelectedRecordingId("");
    await loadData();
  };

  const handleDeleteSample = async (id: number) => {
    const ok = await confirm({
      title: t("删除"),
      message: t("删除这份样本?"),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/voice/samples/delete", { id }), t("已删除"));
    await loadData();
  };

  const handleForgetAllVoice = async () => {
    const ok = await confirm({
      title: t("删除我的全部样本"),
      message: t("删除所有属于「我」的样本？"),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/voice/forget", {}), t("已删除声纹"));
    setTestVerdict(null);
    await loadData();
  };

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("采集与声纹")}</h1>
        <SegmentedControl<CaptureTab>
          value={activeTab}
          onChange={setTab}
          ariaLabel={t("采集与声纹")}
          options={[
            { value: "sources", label: t("输入源") },
            { value: "asr", label: t("语音识别") },
            { value: "voice", label: t("声纹") },
          ]}
        />
      </div>

      {/* TAB 1: SOURCES */}
      {activeTab === "sources" && (
        <div className="space-y-4">
          <Card
            title={t("电脑麦克风(主要输入)")}
            actions={
              micStatus?.state === "listening" ? (
                <Button size="sm" onClick={() => handleToggleMicPause(true)}>
                  <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("暂停麦克风")}</span>
                </Button>
              ) : micStatus?.state === "paused" ? (
                <Button size="sm" variant="primary" onClick={() => handleToggleMicPause(false)}>
                  <Play className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("恢复麦克风")}</span>
                </Button>
              ) : undefined
            }
          >
            <div className="space-y-3">
              {settings.in_container && (
                <Banner tone="warn">
                  {t("在容器里运行时无法使用电脑麦克风,请用流式接入或音频文件。")}
                </Banner>
              )}

              <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 text-sm">
                <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
                <dd className="m-0">
                  {micStatus?.state ? (
                    <Badge tone={micStateTone(micStatus.state)}>
                      {micStateLabel(micStatus.state, t)}
                    </Badge>
                  ) : (
                    "—"
                  )}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("说明")}</dt>
                <dd className="m-0 text-xs self-center text-[var(--text-muted)]">
                  {micStatus?.error ? tb(micStatus.error) : t("无")}
                </dd>
              </dl>

              <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={mic.enabled}
                  onChange={(e) => handleToggleMic(e.target.checked)}
                />
                <span>{t("启用电脑麦克风(写入配置,下次启动仍然有效)")}</span>
              </label>

              <div className="flex flex-wrap items-center gap-2">
                <select
                  aria-label={t("音频输入设备")}
                  className="lk-input min-w-60 text-sm"
                  value={selectedDevice}
                  onChange={(e) => setSelectedDevice(e.target.value)}
                >
                  <option value="">{t("系统默认输入设备")}</option>
                  {devices.map((d) => {
                    const val = d.value || d.name;
                    return (
                      <option key={val} value={val}>
                        {d.name}
                        {d.default ? t("(默认)") : ""}
                      </option>
                    );
                  })}
                </select>
                <Button onClick={handleApplyDevice}>{t("使用这个设备")}</Button>
              </div>

              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {t(
                  "暂停会关闭音频流,系统的麦克风指示灯随之熄灭;服务重启后按配置恢复。macOS 第一次使用时会请求麦克风权限。",
                )}
              </p>
            </div>
          </Card>

          <Card
            title={t("多个输入源同时收音")}
            subtitle={t(
              "几个输入源可以同时记录。如果同一段话被多个来源听到(时间重叠、文字高度相似),只保留较完整的一份,并在原始转写里标出还被谁听到;重复的那份转写和录音原件会被删除。",
            )}
          >
            <div className="space-y-3">
              <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={mergeEnabled}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setMergeEnabled(checked);
                    void handleSaveMerge(checked);
                  }}
                />
                <span>{t("合并重复的转写")}</span>
              </label>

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
                    onChange={(e) => setMergeThreshold(e.target.value)}
                  />
                </label>
                <Button onClick={() => handleSaveMerge(mergeEnabled)}>{t("保存")}</Button>
                <span className="text-xs text-[var(--text-muted)]">
                  {t("越高越严格(0.3 到 0.95),默认 0.6。")}
                </span>
              </div>
            </div>
          </Card>

          <Card title={t("流式接入(ESP32、手机)")}>
            <div className="space-y-4">
              <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={settings.sources.network.enabled}
                  onChange={(e) => handleToggleNetwork(e.target.checked)}
                />
                <span>{t("接受流式音频连接")}</span>
              </label>

              <div className="space-y-1.5">
                <h3 className="m-0 text-sm font-semibold">{t("ESP32 或其他设备")}</h3>
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {t(
                    'WebSocket 发送 16kHz、16bit、单声道 PCM。首条消息 {"type":"hello","token":"…"},或用 Authorization: Bearer 请求头。令牌需要 write 范围,在「Agent 与令牌」页创建。',
                  )}
                </p>
                <CopyBox text={wsUrl} />
                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("在")}
                  <button
                    type="button"
                    className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent)] hover:underline"
                    onClick={() => navigateTo("#/console/devices?tab=network")}
                  >
                    {t("网络接入")}
                  </button>
                  {t("查看同网的 WS 地址或远程的 WSS 地址。")}
                </p>
              </div>

              <div className="space-y-1">
                <h3 className="m-0 text-sm font-semibold">{t("手机")}</h3>
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {t("手机浏览器只在 HTTPS 下允许录音。在 ")}
                  <button
                    type="button"
                    className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent)] hover:underline"
                    onClick={() => navigateTo("#/console/devices?tab=network")}
                  >
                    {t("网络接入")}
                  </button>
                  {t(" 页开启 HTTPS 访问,再点「添加手机」,用手机扫二维码即可。")}
                </p>
              </div>

              <div className="space-y-1">
                <h3 className="m-0 text-sm font-semibold">{t("小智设备")}</h3>
                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                  {settings.sources.xiaozhi.enabled ? (
                    <>
                      {t("小智支持局域网 OTA 和远程 HTTPS OTA。")}{" "}
                      <button
                        type="button"
                        className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent)] hover:underline"
                        onClick={() => navigateTo("#/console/devices?tab=devices")}
                      >
                        {t("生成配网地址")}
                      </button>{" "}
                      {t("唤起词：{0}", settings.sources.xiaozhi.wake_words.join(t("、")))}
                    </>
                  ) : (
                    t("小智设备接入已关闭。")
                  )}
                </p>
              </div>
            </div>
          </Card>

          <Card
            title={
              <span className="flex items-center gap-1.5">
                <FileAudio className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("上传音频文件")}</span>
              </span>
            }
            subtitle={t("支持 .wav、.mp3、.m4a、.ogg、.flac、.webm、.mp4、.aac，最大 50 MB。")}
          >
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
              <Button
                variant="primary"
                disabled={!uploadFile || uploading}
                onClick={handleUploadAudio}
              >
                <Upload className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{uploading ? t("上传中…") : t("上传并转写")}</span>
              </Button>
            </div>
            {uploadResult && <div className="mt-3"><UploadResult result={uploadResult} /></div>}
          </Card>
        </div>
      )}

      {/* TAB 2: ASR */}
      {activeTab === "asr" && (
        <div className="space-y-4">
          <Card title={t("当前")}>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              {modeBadge(settings.asr.provider === "local" ? "local" : "cloud", t)}
              <span className="font-mono text-xs">
                {settings.asr.provider === "local"
                  ? currentAsrModelLabel
                  : `${settings.asr.cloud.base_url} / ${settings.asr.cloud.model}`}
              </span>
            </div>
          </Card>

          <Card
            title={t("本地模型(默认,录音不离开电脑)")}
            subtitle={t(
              "SenseVoiceSmall-int8 是默认模型，支持普通话、粤语、英语、日语和韩语。其他语言可选 Whisper。未下载的模型会在后台下载，完成后切换。",
            )}
          >
            <div className="space-y-4">
              {activeDownloads.length > 0 && (
                <div className="space-y-2">
                  {activeDownloads.map(([name, dl]) => {
                    if (dl.state === "downloading") {
                      const pct =
                        dl.total_bytes > 0
                          ? Math.min(99, Math.floor((100 * dl.done_bytes) / dl.total_bytes))
                          : 0;
                      return (
                        <div
                          key={name}
                          className="flex flex-wrap items-center gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm"
                        >
                          <span className="font-medium">{t("正在下载 {0}", name)}</span>
                          <progress className="lk-progress w-48" max={100} value={pct} />
                          <span className="text-xs tabular-nums text-[var(--text-muted)]">
                            {pct}% · {sizeText(Math.round(dl.done_bytes / 1048576))} /{" "}
                            {sizeText(Math.round(dl.total_bytes / 1048576))}
                          </span>
                          {settings.asr.pending === name && (
                            <span className="text-xs text-[var(--text-muted)]">
                              {t("下载完成后自动切换")}
                            </span>
                          )}
                        </div>
                      );
                    }
                    if (dl.state === "error") {
                      return (
                        <Banner key={name} tone="bad">
                          {t("下载 {0} 失败:{1}", name, dl.error || "")}{" "}
                          {!settings.asr.mirror &&
                            t("国内网络可以把下载源换成国内镜像后再试。")}
                        </Banner>
                      );
                    }
                    return null;
                  })}
                </div>
              )}

              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("模型")}</span>
                <select
                  className="lk-input w-full text-sm"
                  value={asrModel}
                  onChange={(e) => setAsrModel(e.target.value)}
                >
                  {settings.asr.models.map((m) => (
                    <option key={m.name} value={m.name}>
                      {m.label} · {sizeText(m.size_mb)} ·{" "}
                      {m.downloaded ? t("已下载") : t("未下载")}
                      {m.slow_on_cpu ? ` · ${t("在 CPU 上较慢")}` : ""}
                    </option>
                  ))}
                </select>
              </label>

              {selectedAsrModelInfo &&
                (!selectedAsrModelInfo.downloaded || selectedAsrModelInfo.slow_on_cpu) && (
                  <p className="m-0 text-xs leading-relaxed text-[var(--warn-fg)]">
                    {!selectedAsrModelInfo.downloaded
                      ? t(
                          "这个模型还没下载,保存后会先在后台下载 {0},下载完成后才切换,期间继续用现在的模型。",
                          sizeText(selectedAsrModelInfo.size_mb),
                        ) + " "
                      : ""}
                    {selectedAsrModelInfo.slow_on_cpu
                      ? t("它在 CPU 上明显慢于 small,连续说话时转写可能跟不上录音。")
                      : ""}
                  </p>
                )}

              <div className="space-y-2">
                <span className="block text-xs font-medium text-[var(--text-muted)]">
                  {t("语言")}
                </span>
                <div className="flex flex-wrap gap-1.5">
                  {ASR_LANGUAGE_CHIPS.map((chip) => {
                    const active = asrLang.trim() === chip.code;
                    return (
                      <Button
                        key={chip.code || "auto"}
                        size="sm"
                        variant={active ? "primary" : "default"}
                        onClick={() => setAsrLang(chip.code)}
                      >
                        {t(chip.labelKey)}
                      </Button>
                    );
                  })}
                </div>
                <input
                  type="text"
                  className="lk-input w-full text-sm"
                  placeholder={t("留空自动识别,如 zh、en")}
                  value={asrLang}
                  onChange={(e) => setAsrLang(e.target.value)}
                />
              </div>

              <div>
                <Button variant="primary" onClick={handleSaveLocalAsr}>
                  {settings.asr.provider === "local" ? t("保存") : t("切换到本地识别")}
                </Button>
              </div>

              <details className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)]">
                <summary className="flex cursor-pointer items-center justify-between px-3.5 py-2.5 text-sm font-medium select-none">
                  <span>{t("模型下载源")}</span>
                  <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                </summary>
                <div className="space-y-3 border-t border-[var(--border-hairline)] p-3.5">
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-[var(--text-muted)]">
                      {t("模型下载源")}
                    </span>
                    <select
                      className="lk-input w-full text-sm"
                      value={asrMirror}
                      onChange={(e) => setAsrMirror(e.target.value)}
                    >
                      {settings.asr.mirrors.map((u) => (
                        <option key={u || "official"} value={u}>
                          {u
                            ? t("国内镜像 {0}", u.replace("https://", ""))
                            : t("Hugging Face 官方")}
                        </option>
                      ))}
                    </select>
                  </label>
                  <Button onClick={handleSaveMirror}>{t("保存下载源")}</Button>
                </div>
              </details>
            </div>
          </Card>

          <details className="lk-card overflow-hidden">
            <summary className="flex cursor-pointer items-center justify-between px-4 py-3.5 text-base font-semibold select-none sm:px-5">
              <span>{t("云端识别(可选)")}</span>
              <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            </summary>
            <div className="space-y-3 border-t border-[var(--border-hairline)] p-4 sm:p-5">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("服务商")}</span>
                <select
                  className="lk-input w-full text-sm"
                  value={cloudProvider}
                  onChange={(e) => setCloudProvider(e.target.value)}
                >
                  {settings.asr.cloud_presets.map((p) => (
                    <option key={p.id} value={p.id}>
                      {tb(p.name)}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("Base URL(自定义时)")}
                </span>
                <input
                  type="text"
                  className="lk-input w-full text-sm"
                  placeholder={t("自定义时填写 https://…/v1")}
                  value={cloudUrl}
                  onChange={(e) => setCloudUrl(e.target.value)}
                />
              </label>

              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("模型")}</span>
                <input
                  type="text"
                  className="lk-input w-full font-mono text-sm"
                  value={cloudModel}
                  onChange={(e) => setCloudModel(e.target.value)}
                />
              </label>

              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">API Key</span>
                <input
                  type="password"
                  autoComplete="off"
                  className="lk-input w-full text-sm"
                  placeholder={
                    settings.asr.cloud.key.set
                      ? t("已保存 {0}", settings.asr.cloud.key.hint)
                      : "API Key"
                  }
                  value={cloudKey}
                  onChange={(e) => setCloudKey(e.target.value)}
                />
              </label>

              <label className="inline-flex items-start gap-2 text-xs leading-relaxed cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5 shrink-0"
                  checked={cloudConsent}
                  onChange={(e) => setCloudConsent(e.target.checked)}
                />
                <span>{t("我了解:启用后,录音会上传到这个服务商做识别。")}</span>
              </label>

              <div className="flex flex-wrap items-center gap-2">
                <Button variant="primary" onClick={handleSaveCloudAsr}>
                  {t("保存并启用云端识别")}
                </Button>
                {settings.asr.cloud.configured && settings.asr.provider === "local" && (
                  <Button onClick={handleUseCloudAsr}>{t("切回已配置的云端识别")}</Button>
                )}
              </div>
            </div>
          </details>
        </div>
      )}

      {/* TAB 3: VOICE */}
      {activeTab === "voice" && voice && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <UserCheck className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("声纹")}</span>
              </span>
            }
          >
            <div className="space-y-3">
              <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-2 text-sm">
                <dt className="text-[var(--text-muted)]">{t("状态")}</dt>
                <dd className="m-0">
                  {voice.enrolled ? (
                    <Badge tone="ok">{t("已录入")}</Badge>
                  ) : (
                    <Badge tone="warn">{t("未录入")}</Badge>
                  )}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("录入于")}</dt>
                <dd className="m-0 tabular-nums">{fmtTime(voice.created_at, lang)}</dd>
              </dl>

              <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                {t("已录入的人按姓名标注，其他人按录音内的说话人编号标注。声纹只保存在本机。")}
              </p>

              <label className="inline-flex items-center gap-2 text-sm cursor-pointer">
                <input
                  type="checkbox"
                  checked={voice.enabled}
                  onChange={(e) => handleToggleSpeakerLabeling(e.target.checked)}
                />
                <span>{t("标注说话人")}</span>
              </label>
            </div>
          </Card>

          <Card
            title={voice.enrolled ? t("添加一份样本") : t("录入声纹")}
            subtitle={t(
              "用平常的语气连续说 {0} 秒左右,可以读下面这段话。周围尽量安静,只有你一个人说话。",
              ENROLL_SECONDS,
            )}
          >
            <div className="space-y-4">
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">{t("姓名")}</span>
                  <input
                    type="text"
                    maxLength={40}
                    className="lk-input w-full text-sm"
                    placeholder={t("留空录入「我」")}
                    value={voicePerson}
                    onChange={(e) => setVoicePerson(e.target.value)}
                  />
                </label>

                <label className="block space-y-1">
                  <span className="text-xs font-medium text-[var(--text-muted)]">
                    {t("备注(可选)")}
                  </span>
                  <input
                    type="text"
                    maxLength={40}
                    className="lk-input w-full text-sm"
                    placeholder={t("备注,如 平时、开会、嗓子哑、嘈杂环境")}
                    value={voiceLabel}
                    onChange={(e) => setVoiceLabel(e.target.value)}
                  />
                </label>
              </div>

              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("麦克风录入会保存通用样本。设备样本请选择该说话人独自发言的设备录音。")}
              </p>

              {voice.recordings.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3">
                  <select
                    aria-label={t("选择设备录音")}
                    className="lk-input min-w-56 flex-1 text-sm"
                    value={selectedRecordingId}
                    onChange={(e) => setSelectedRecordingId(e.target.value)}
                  >
                    <option value="">{t("选择设备录音")}</option>
                    {voice.recordings.map((rec) => (
                      <option key={rec.id} value={String(rec.id)}>
                        {rec.source} · {fmtTime(rec.started_at, lang)}
                      </option>
                    ))}
                  </select>
                  <Button disabled={!selectedRecordingId} onClick={handleEnrollFromRecording}>
                    {t("从设备录音添加声纹")}
                  </Button>
                </div>
              )}

              <blockquote className="m-0 rounded-lg border-l-4 border-[var(--accent)] bg-[var(--bg-secondary)]/60 px-4 py-3 text-sm leading-relaxed text-[var(--text-primary)]">
                {t(
                  "今天我想先把手头的工作整理一下,然后和团队开个短会,讨论项目进度、预算和下周的安排。会后我要回几封邮件,下午去看看原型的外壳做得怎么样。晚上回家的路上,顺便买点水果和明天的早饭。",
                )}
              </blockquote>

              <PcmRecorderBox
                seconds={ENROLL_SECONDS}
                buttonLabel={t("开始录音")}
                onRecorded={async (buffer, setStatus) => {
                  try {
                    const qs = new URLSearchParams({
                      person: voicePerson.trim(),
                      label: voiceLabel.trim(),
                    }).toString();
                    await apiBinary(`/api/admin/voice/enroll?${qs}`, buffer);
                    setStatus("");
                    toast(
                      voice.enrolled
                        ? t("已添加一份样本,只保存在本机。")
                        : t("声纹已录入,只保存在本机。"),
                    );
                    await loadData();
                  } catch (err) {
                    setStatus("");
                    throw err;
                  }
                }}
              />
            </div>
          </Card>

          {voice.samples.length > 0 && (
            <Card
              title={t("声纹样本")}
              subtitle={t(
                "每个人在每个来源可保存 {0} 份样本。有同设备的样本时优先使用，否则使用通用样本。",
                voice.max_samples,
              )}
            >
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>{t("说话人")}</th>
                      <th>{t("来源")}</th>
                      <th>{t("备注")}</th>
                      <th>{t("录入于")}</th>
                      <th className="text-right">{t("操作")}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {voice.samples.map((sample) => (
                      <tr key={sample.id}>
                        <td className="font-medium">
                          {sample.person === "me" ? t("我") : sample.person}
                        </td>
                        <td className="text-xs font-mono text-[var(--text-muted)]">
                          {sample.source || t("通用")}
                        </td>
                        <td className="text-sm">{sample.label || "—"}</td>
                        <td className="text-xs tabular-nums text-[var(--text-muted)]">
                          {fmtTime(sample.created_at, lang)}
                        </td>
                        <td className="text-right">
                          <Button
                            size="sm"
                            variant="danger"
                            onClick={() => handleDeleteSample(sample.id)}
                          >
                            <Trash2 className="h-3 w-3" aria-hidden="true" />
                            <span>{t("删除")}</span>
                          </Button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          )}

          <details className="lk-card overflow-hidden">
            <summary className="flex cursor-pointer items-center justify-between px-4 py-3.5 text-base font-semibold select-none sm:px-5">
              <span>{t("测试与阈值")}</span>
              <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            </summary>
            <div className="space-y-4 border-t border-[var(--border-hairline)] p-4 sm:p-5">
              <div className="flex flex-wrap items-center gap-2.5 text-sm">
                <label className="inline-flex items-center gap-2">
                  <span className="text-[var(--text-muted)]">{t("判断阈值")}</span>
                  <input
                    type="number"
                    min={0.3}
                    max={0.95}
                    step={0.01}
                    className="lk-input w-24 text-sm tabular-nums"
                    value={thresholdInput}
                    onChange={(e) => setThresholdInput(e.target.value)}
                    onBlur={() => void saveThreshold()}
                  />
                </label>
                <Button onClick={() => void saveThreshold()}>{t("保存")}</Button>
                <span className="text-xs tabular-nums text-[var(--text-muted)]">
                  {t("当前生效:{0}", savedThreshold)}
                </span>
              </div>

              {voice.enrolled && (
                <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                  <h3 className="m-0 text-sm font-semibold">{t("测试")}</h3>
                  <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                    {t(
                      "录 {0} 秒,看看和声纹的相似度。自己说一次,再请别人说一次:自己的应高于阈值,别人的应低于阈值。",
                      TEST_SECONDS,
                    )}
                  </p>
                  <PcmRecorderBox
                    seconds={TEST_SECONDS}
                    buttonLabel={t("录音测试")}
                    onRecorded={async (buffer, setStatus) => {
                      const ok = await saveThreshold();
                      if (!ok) {
                        setStatus("");
                        return;
                      }
                      const res = await apiBinary<VoiceTestVerdict>("/api/admin/voice/test", buffer);
                      setStatus("");
                      setTestVerdict(res);
                    }}
                  />
                  {testVerdict && (
                    <Banner tone={testVerdict.verdict === "me" ? "info" : "warn"}>
                      {t(
                        "判断为:{0}。相似度平均 {1},最低 {2},最高 {3}(阈值 {4})。",
                        testVerdict.verdict === "me" ? t("我") : t("他人"),
                        testVerdict.mean,
                        testVerdict.min,
                        testVerdict.max,
                        testVerdict.threshold,
                      )}
                      {voice.samples.length > 1 &&
                        ` ${t(
                          "最接近的样本:{0}",
                          (testVerdict.best_label && tb(testVerdict.best_label)) ||
                            `#${testVerdict.best_id ?? ""}`,
                        )}`}
                    </Banner>
                  )}
                </div>
              )}

              {voice.enrolled && (
                <div>
                  <Button variant="danger" onClick={handleForgetAllVoice}>
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("删除我的全部样本")}</span>
                  </Button>
                </div>
              )}
            </div>
          </details>
        </div>
      )}
    </div>
  );
}
