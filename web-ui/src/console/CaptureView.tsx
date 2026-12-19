import { ConsoleLoadError } from "./ConsoleLoadError";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { UserCheck, ArrowRight, Download, ExternalLink, FileAudio, FileText, Laptop, Loader2, Mic, Play, Radio, Trash2 } from "lucide-react";
import { AudioLevelMeter } from "../components/AudioLevelMeter";
import { Skeleton, SkeletonCard } from "../components/Skeleton";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { EmptyState } from "../components/EmptyState";
import { useI18n } from "../i18n";
import { apiBinary, apiGet, apiPost, apiVoiceRecordingBlobUrl } from "../lib/api";
import { recordPcm } from "../lib/audioRecorder";
import { fmtTime, parseNumber } from "../lib/format";
import type {
  AsrDownloadStatus,
  PendingVoiceprint,
  SettingsResponse,
  SpeakerModelInfo,
  VoiceDeviceItem,
  VoiceSample,
  VoiceStatus,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo } from "../router";
import { useConsole } from "./ConsoleContext";
import { modeBadge, useConsoleAction } from "./consoleHelpers";

type CaptureTab = "asr" | "voice";
type VoiceSubTab = "enroll" | "samples" | "test";
type EnrollSource = "desktop" | "hardware" | "transcript" | "browser" | "history";

const ENROLL_SECONDS = 20;
const TEST_SECONDS = 6;

/** 后端语言目录里的已知代码(不含「其他」):不在其中的语言走自定义输入。 */
function chipCodesOf(catalog: Array<{ code: string }> | undefined): Set<string> {
  const codes = new Set((catalog ?? []).map((chip) => chip.code).filter((code) => code !== "other"));
  codes.add("auto");
  return codes;
}

interface AsrRecommendation {
  primary: string;
  secondary: string;
  unsupported: string[];
}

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
  section: CaptureTab;
  live: LiveStatusState;
  visible?: boolean;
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
  const { toast, showError } = useToast();
  const [recording, setRecording] = useState(false);
  const [processing, setProcessing] = useState(false);
  const [remaining, setRemaining] = useState(seconds);
  const peakRef = useRef(0);
  const lastRemRef = useRef(seconds);
  const [statusText, setStatusText] = useState("");
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      abortRef.current = null;
    };
  }, []);

  const handleStart = async () => {
    const controller = new AbortController();
    abortRef.current = controller;
    setRecording(true);
    setProcessing(false);
    setRemaining(seconds);
    lastRemRef.current = seconds;
    peakRef.current = 0;
    setStatusText(t("录音中… 还剩 {0} 秒", seconds));

    try {
      const buffer = await recordPcm(
        seconds,
        (elapsed, currentPeak) => {
          peakRef.current = currentPeak;
          const nextRemaining = Math.max(0, Math.ceil(seconds - elapsed));
          if (nextRemaining !== lastRemRef.current) {
            lastRemRef.current = nextRemaining;
            setRemaining(nextRemaining);
            setStatusText(t("录音中… 还剩 {0} 秒", nextRemaining));
          }
        },
        controller.signal,
        t("这个浏览器不能录音。请在电脑上用 http://localhost 打开管理后台,或通过 HTTPS 访问。"),
      );
      if (abortRef.current !== controller) return;
      setRecording(false);
      peakRef.current = 0;
      setProcessing(true);
      setStatusText(t("正在处理声纹…"));
      await onRecorded(buffer, setStatusText);
    } catch (err) {
      if (abortRef.current !== controller) return;
      setStatusText("");
      if (err instanceof Error && err.name === "NotAllowedError") {
        toast(t("没有麦克风权限,请在浏览器设置里允许。"), true);
      } else if (err instanceof Error && err.name === "AbortError") {
        // Unmounted or cancelled before recording started
      } else {
        showError(err);
      }
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        setRecording(false);
        setProcessing(false);
        peakRef.current = 0;
      }
    }
  };

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2.5">
        <Button
          variant="primary"
          data-listening={recording}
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
        <AudioLevelMeter levelRef={peakRef} active={recording} ariaLabel={t("音量")} className="w-40" />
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

export function CaptureView({ section: activeTab, live, visible = true }: CaptureViewProps) {
  const { t, tb, te, lang } = useI18n();
  const { isOwner } = useConsole();
  const confirm = useConfirm();
  const { toast } = useToast();
  const act = useConsoleAction(live);



  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [voice, setVoice] = useState<VoiceStatus | null>(null);
  const [voiceFailed, setVoiceFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  // ASR form state (preserved even while live.asrDownloads updates)
  const [asrModel, setAsrModel] = useState("");
  const [asrLang, setAsrLang] = useState("");
  const [otherLangMode, setOtherLangMode] = useState(false);
  const [asrMirror, setAsrMirror] = useState("auto");
  const langInputRef = useRef<HTMLInputElement | null>(null);  // 推荐模型以后端为准:语言变化后取一次,前端不再维护推荐规则(需求 28.7)。
  const [asrRecommendation, setAsrRecommendation] = useState<AsrRecommendation | null>(null);
  const [cloudProvider, setCloudProvider] = useState("openai");
  const [cloudUrl, setCloudUrl] = useState("");
  const [cloudModel, setCloudModel] = useState("whisper-1");
  const [cloudKey, setCloudKey] = useState("");
  const [cloudConsent, setCloudConsent] = useState(false);
  const asrInitializedRef = useRef(false);
  const thresholdInitRef = useRef(false);


  // 推荐模型:输入语言时防抖 250ms，并用序号丢弃过期响应，避免每敲一个字符发一次请求。
  const recommendSeqRef = useRef(0);
  useEffect(() => {
    if (activeTab !== "asr") return;
    const trimmed = asrLang.trim().toLowerCase();
    const language = otherLangMode && !trimmed ? "other" : trimmed;
    const seq = ++recommendSeqRef.current;
    const timer = window.setTimeout(() => {
      apiGet<{ primary: string; secondary: string; unsupported?: string[] }>(
        `/api/admin/asr/recommend?${new URLSearchParams({ language })}`,
      )
        .then((rec) => {
          if (recommendSeqRef.current !== seq) return;
          setAsrRecommendation({ primary: rec.primary, secondary: rec.secondary, unsupported: rec.unsupported ?? [] });
        })
        .catch(() => {
          /* 取不到时保留上一次的结果,模型列表仍可手动选择 */
        });
    }, 250);
    return () => window.clearTimeout(timer);
  }, [activeTab, asrLang, otherLangMode]);

  // Voice form state
  const [voiceTab, setVoiceTab] = useState<VoiceSubTab>("enroll");
  const [enrollSource, setEnrollSource] = useState<EnrollSource>("desktop");
  const [voicePerson, setVoicePerson] = useState("");
  const [voiceLabel, setVoiceLabel] = useState("");
  const [voiceDevice, setVoiceDevice] = useState("");
  const [selectedRecordingIds, setSelectedRecordingIds] = useState<number[]>([]);
  const [enrollingDeviceVoice, setEnrollingDeviceVoice] = useState(false);
  const [refreshingVoice, setRefreshingVoice] = useState(false);
  const [pendingForms, setPendingForms] = useState<
    Record<number, { ownerType: "me" | "other"; person: string; label: string }>
  >({});
  const [pendingBusyId, setPendingBusyId] = useState<number | null>(null);
  const [previewTarget, setPreviewTarget] = useState<{
    scope: "pending" | "history";
    id: number;
    audioId: number;
  } | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const previewUrlRef = useRef<string | null>(null);
  const previewAbortRef = useRef<AbortController | null>(null);
  const [thresholdInput, setThresholdInput] = useState("0.65");
  const [savedThreshold, setSavedThreshold] = useState(0.65);
  const [testVerdict, setTestVerdict] = useState<VoiceTestVerdict | null>(null);
  const [speakerModelBusy, setSpeakerModelBusy] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [s, v] = await Promise.all([
        apiGet<SettingsResponse>("/api/admin/settings"),
        activeTab === "voice" ? apiGet<VoiceStatus>("/api/admin/voice").catch(() => null) : Promise.resolve(null),
      ]);
      setSettings(s);

      if (!asrInitializedRef.current) {
        asrInitializedRef.current = true;
        setAsrModel(s.asr.model);
        const initialLang = s.asr.language || "";
        setAsrLang(initialLang);
        setOtherLangMode(
          Boolean(initialLang && !chipCodesOf(s.asr.language_catalog).has(initialLang.trim().toLowerCase())),
        );
        const initialRec = s.asr.recommended_for_language;
        setAsrRecommendation(
          initialRec
            ? { primary: initialRec.primary, secondary: initialRec.secondary, unsupported: initialRec.unsupported ?? [] }
            : null,
        );
        setAsrMirror(s.asr.mirror ?? (s.asr.mirrors.includes("auto") ? "auto" : ""));
        setCloudProvider(s.asr.cloud.provider || "openai");
        setCloudUrl(s.asr.cloud.base_url || "");
        setCloudModel(s.asr.cloud.model || "whisper-1");
        setCloudConsent(Boolean(s.asr.cloud.consent));
      }

      if (activeTab === "voice") {
        if (v) {
          setVoice(v);
          setVoiceFailed(false);
          // 阈值输入框同理：只在首次拿到声纹状态时回写，之后由保存操作自己维护。
          if (!thresholdInitRef.current) {
            thresholdInitRef.current = true;
            setThresholdInput(String(v.threshold));
            setSavedThreshold(v.threshold);
          }
        } else {
          setVoiceFailed(true);
        }
      }
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
  }, [activeTab]);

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

  const deviceItemsMap = useMemo(() => {
    const map: Record<string, VoiceDeviceItem> = {};
    for (const item of voice?.device_items ?? []) {
      map[item.name] = item;
    }
    return map;
  }, [voice?.device_items]);

  const voiceDevices = useMemo(
    () =>
      Array.from(
        new Set([
          ...(voice?.device_items?.map((d) => d.name) ?? []),
          ...(voice?.devices ?? []),
          ...(voice?.recordings.map((recording) => recording.source) ?? []),
        ]),
      ),
    [voice?.device_items, voice?.devices, voice?.recordings],
  );

  const clearAudioPreview = useCallback(() => {
    previewAbortRef.current?.abort();
    previewAbortRef.current = null;
    if (previewUrlRef.current) {
      URL.revokeObjectURL(previewUrlRef.current);
      previewUrlRef.current = null;
    }
    setPreviewTarget(null);
    setPreviewUrl(null);
    setPreviewLoading(false);
    setPreviewError(null);
  }, []);

  useEffect(() => {
    clearAudioPreview();
  }, [activeTab, visible, voiceTab, clearAudioPreview]);

  useEffect(() => {
    return () => {
      clearAudioPreview();
    };
  }, [clearAudioPreview]);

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

  const deviceRecordings = voice?.recordings.filter((recording) => recording.source === voiceDevice) ?? [];
  const selectedRecordings = deviceRecordings.filter((recording) => selectedRecordingIds.includes(recording.id));
  const selectedSeconds = selectedRecordings.reduce((total, recording) => total + recording.duration_s, 0);
  const pendingVoiceprints = voice?.pending_voiceprints ?? [];

  const deviceKindLabel = (kind: string): string => {
    if (kind === "macos") return "macOS";
    if (kind === "windows") return "Windows";
    if (kind === "xiaozhi") return "ESP32";
    return kind;
  };

  const sampleEnrollMethod = (sample: VoiceSample): string => {
    if (!sample.source) return t("浏览器麦克风");
    if (sample.label === "转写确认") return t("转写长句标记");
    const devKind = deviceItemsMap[sample.source]?.kind;
    if (devKind === "xiaozhi") return t("小智 / ESP32 录制");
    if (devKind === "macos" || devKind === "windows") return t("桌面客户端录制");
    return t("设备录音录入");
  };

  const formatDeviceOptionLabel = (name: string): string => {
    const item = deviceItemsMap[name];
    if (!item) return name;
    const statusLabel = item.online ? t("已连接") : t("未连接");
    return `${item.name} (${deviceKindLabel(item.kind)} · ${statusLabel})`;
  };

  const getPendingForm = (id: number) =>
    pendingForms[id] ?? { ownerType: "me" as const, person: "", label: "" };

  const updatePendingForm = (
    id: number,
    patch: Partial<{ ownerType: "me" | "other"; person: string; label: string }>,
  ) => {
    setPendingForms((prev) => ({
      ...prev,
      [id]: { ...(prev[id] ?? { ownerType: "me" as const, person: "", label: "" }), ...patch },
    }));
  };


  const currentAsrModelLabel = settings.asr.model
    ? settings.asr.models.find((m) => m.name === settings.asr.model)?.label || settings.asr.model
    : "";

  // Handlers: ASR
  const handleSelectLocalAsr = async (
    targetModel = asrModel,
    options?: { skipConfirm?: boolean },
  ) => {
    if (!targetModel) return;
    const modelMeta = settings?.asr.models.find((m) => m.name === targetModel);
    const primaryName =
      asrRecommendation?.primary || settings?.asr.recommended_for_language?.primary || "";
    const isSwitchingToExtra =
      !options?.skipConfirm &&
      targetModel !== primaryName &&
      targetModel !== settings?.asr.model;
    if (isSwitchingToExtra && modelMeta) {
      const lines = [
        t("模型：{0}（约 {1}）", modelMeta.label, sizeText(modelMeta.size_mb)),
        modelMeta.requirements ? `${t("使用条件")}：${tb(modelMeta.requirements)}` : "",
        modelMeta.fit_notice ? `${t("当前主机适配")}：${tb(modelMeta.fit_notice)}` : "",
        modelMeta.downloaded
          ? t("该模型已在本地就绪，确认后将立即切换。")
          : t("确认后将自动在后台下载并适配运行环境，下载完成后自动切换。"),
      ].filter(Boolean);
      const ok = await confirm({
        title: t("切换到其他语音识别模型"),
        message: lines.join("\n"),
        confirmLabel: modelMeta.downloaded ? t("确认切换") : t("下载并启用"),
      });
      if (!ok) return;
    }
    setAsrModel(targetModel);
    const res = await act(() =>
      apiPost<{ downloading?: boolean }>("/api/admin/asr/local", {
        model: targetModel,
        language: asrLang.trim(),
        mirror: asrMirror,
      }),
    );
    if (res) {
      toast(
        res.downloading
          ? t("开始下载 {0},完成后自动切换", targetModel)
          : t("已切换到本地识别"),
      );
      await loadData();
    }
  };

  const handleSwitchSpeakerModel = async (model: SpeakerModelInfo) => {
    if (!isOwner || speakerModelBusy || model.active) return;
    const hasSamples = (voice?.total_samples ?? voice?.samples.length ?? 0) > 0;
    const lines = [
      t("模型：{0}（约 {1}，{2} 维）", model.label, sizeText(model.size_mb), model.dim),
      tb(model.summary),
      model.downloaded
        ? t("模型已在本地就绪，确认后立即切换。")
        : t("确认后将自动在后台下载该声纹模型。"),
      hasSamples
        ? t("注意：旧模型录入的声纹样本不会被删除，但与新模型不兼容，切换后需重新录入以正常匹配。")
        : "",
    ].filter(Boolean);
    const ok = await confirm({
      title: t("切换声纹提取模型"),
      message: lines.join("\n"),
      confirmLabel: model.downloaded ? t("确认切换") : t("下载并切换"),
    });
    if (!ok) return;
    setSpeakerModelBusy(true);
    try {
      const res = await act(
        () => apiPost("/api/admin/speaker", { model: model.id }),
        model.downloaded ? t("已切换声纹模型") : t("已切换并开始后台下载声纹模型"),
      );
      if (res) await loadData();
    } finally {
      setSpeakerModelBusy(false);
    }
  };

  const handleDownloadSpeakerAssets = async () => {
    if (!isOwner || speakerModelBusy) return;
    setSpeakerModelBusy(true);
    try {
      const res = await act(
        () => apiPost("/api/admin/audio_model/download", { kind: "speaker", background: true }),
        t("已开始在后台准备声纹与神经切分模型"),
      );
      if (res) await loadData();
    } finally {
      setSpeakerModelBusy(false);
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
    const value = parseNumber(thresholdInput);
    if (value === null) {
      toast(t("请输入有效的数字"), true);
      return false;
    }
    if (value === savedThreshold) return true;
    const res = await act(() => apiPost("/api/admin/speaker", { threshold: value }), t("已保存"));
    if (!res) {
      setThresholdInput(String(savedThreshold));
      return false;
    }
    setSavedThreshold(value);
    return true;
  };

  const handleEnrollFromRecording = async () => {
    if (!voice || selectedSeconds < voice.min_seconds || enrollingDeviceVoice) return;
    setEnrollingDeviceVoice(true);
    try {
      const updated = await act(
        () => apiPost<VoiceStatus>("/api/admin/voice/enroll_recording", {
          person: voicePerson.trim(),
          label: voiceLabel.trim(),
          audio_ids: selectedRecordings.map((recording) => recording.id),
        }),
        t("已添加一份样本,只保存在本机。"),
      );
      if (updated) {
        setVoice(updated);
        setSelectedRecordingIds([]);
      }
    } finally {
      setEnrollingDeviceVoice(false);
    }
  };

  const handleRefreshVoice = async () => {
    setRefreshingVoice(true);
    try {
      const updated = await act(() => apiGet<VoiceStatus>("/api/admin/voice"));
      if (updated) setVoice(updated);
    } finally {
      setRefreshingVoice(false);
    }
  };

  const handleToggleAudioPreview = async (target: {
    scope: "pending" | "history";
    id: number;
    audioId: number;
  }) => {
    const isSame =
      previewTarget?.scope === target.scope &&
      previewTarget.id === target.id &&
      previewTarget.audioId === target.audioId;
    if (isSame && previewUrl) {
      clearAudioPreview();
      return;
    }
    clearAudioPreview();
    const ctrl = new AbortController();
    previewAbortRef.current = ctrl;
    setPreviewTarget(target);
    setPreviewLoading(true);
    try {
      const url = await apiVoiceRecordingBlobUrl(target.audioId, ctrl.signal);
      if (ctrl.signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      previewUrlRef.current = url;
      setPreviewUrl(url);
    } catch (err) {
      if (!ctrl.signal.aborted) {
        setPreviewError(err instanceof Error ? te(err) : t("音频加载失败"));
      }
    } finally {
      if (previewAbortRef.current === ctrl) {
        previewAbortRef.current = null;
        setPreviewLoading(false);
      }
    }
  };

  const handleConfirmPending = async (pv: PendingVoiceprint) => {
    const form = getPendingForm(pv.id);
    if (form.ownerType === "other" && !form.person.trim()) return;
    setPendingBusyId(pv.id);
    try {
      const updated = await act(
        () =>
          apiPost<VoiceStatus>("/api/admin/voice/pending/confirm", {
            id: pv.id,
            owner_type: form.ownerType,
            person: form.ownerType === "me" ? "" : form.person.trim(),
            label: form.label.trim(),
          }),
        t("声纹已确认并保存"),
      );
      if (updated) {
        setVoice(updated);
        setPendingForms((prev) => {
          const next = { ...prev };
          delete next[pv.id];
          return next;
        });
        if (previewTarget?.scope === "pending" && previewTarget.id === pv.id) {
          clearAudioPreview();
        }
      }
    } finally {
      setPendingBusyId(null);
    }
  };

  const handleDismissPending = async (pendingId: number) => {
    if (pendingBusyId !== null) return;
    const ok = await confirm({
      title: t("忽略待确认声纹"),
      message: t("忽略这段待确认声纹样本？忽略后将不再匹配该说话人。"),
      confirmLabel: t("忽略"),
      danger: true,
    });
    if (!ok) return;
    setPendingBusyId(pendingId);
    try {
      const updated = await act(
        () => apiPost<VoiceStatus>("/api/admin/voice/pending/dismiss", { id: pendingId }),
        t("已忽略"),
      );
      if (updated) {
        setVoice(updated);
        setPendingForms((prev) => {
          const next = { ...prev };
          delete next[pendingId];
          return next;
        });
        if (previewTarget?.scope === "pending" && previewTarget.id === pendingId) {
          clearAudioPreview();
        }
      }
    } finally {
      setPendingBusyId(null);
    }
  };

  const handleDeleteSample = async (id: number) => {
    const ok = await confirm({
      title: t("永久删除样本"),
      message: t("永久删除这份样本？此操作不可恢复。"),
      confirmLabel: t("永久删除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/voice/samples/delete", { id }), t("已永久删除"));
    await loadData();
  };

  const handleForgetAllVoice = async () => {
    const ok = await confirm({
      title: t("永久删除我的全部样本"),
      message: t("永久删除所有属于「我」的样本？此操作不可恢复。"),
      confirmLabel: t("永久删除"),
      danger: true,
    });
    if (!ok) return;
    await act(() => apiPost("/api/admin/voice/forget", {}), t("已永久删除声纹"));
    setTestVerdict(null);
    await loadData();
  };

  return (
    <div className="space-y-4">

      {/* TAB 2: ASR */}
      {activeTab === "asr" && (
        <div className="space-y-4">
          <Card title={t("当前")}>
            {settings.asr.provider === "local" && !settings.asr.model ? (
              <div className="space-y-1.5 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone="warn">{t("未启用")}</Badge>
                  <span className="text-[var(--text-muted)]">
                    {t("未选择本地语音识别模型（默认不自动下载，也不默认开启电脑录音）")}
                  </span>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                {modeBadge(settings.asr.provider === "local" ? "local" : "cloud", t)}
                <span className="min-w-0 break-all font-mono text-xs">
                  {settings.asr.provider === "local"
                    ? currentAsrModelLabel
                    : `${settings.asr.cloud.base_url} / ${settings.asr.cloud.model}`}
                </span>
                {settings.asr.provider === "local" && settings.asr.active_device && (
                  <Badge tone={settings.asr.active_device === "cuda" ? "ok" : "neutral"}>
                    {settings.asr.active_device === "cuda" ? "CUDA" : "CPU"}
                  </Badge>
                )}
              </div>
            )}
            {settings.asr.hardware && (
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                <span>
                  {t("本机算力")}：
                  {settings.asr.hardware.cpu_cores} {t("核 CPU")}
                  {settings.asr.hardware.ram_gb > 0
                    ? ` · ${settings.asr.hardware.ram_gb} GB ${t("内存")}`
                    : ""}
                  {settings.asr.hardware.gpu_name
                    ? ` · ${settings.asr.hardware.gpu_name}${
                        settings.asr.hardware.gpu_vram_gb > 0
                          ? ` (${settings.asr.hardware.gpu_vram_gb} GB)`
                          : ""
                      }`
                    : ` · ${t("未检测到 CUDA GPU")}`}
                </span>
              </div>
            )}
          </Card>

          <Card
            title={t("推荐本地语音识别模型（按需下载，录音不离开电脑）")}
            subtitle={t(
              "已按识别语言推荐模型。需要指定语言或更换下载源时，可展开高级设置。",
            )}
          >
            {(() => {
              const trimmedLang = asrLang.trim().toLowerCase();
              const languageChips = settings.asr.language_catalog ?? [];
              const chipCodes = chipCodesOf(languageChips);
              const isOtherSelected = otherLangMode || (trimmedLang !== "" && !chipCodes.has(trimmedLang));
              const recommendation = asrRecommendation ?? {
                primary: settings.asr.recommended_for_language?.primary ?? "",
                secondary: settings.asr.recommended_for_language?.secondary ?? "",
                unsupported: settings.asr.recommended_for_language?.unsupported ?? [],
              };
              const modelByName = new Map(settings.asr.models.map((m) => [m.name, m]));
              const recommendedModels = [recommendation.primary, recommendation.secondary]
                .map((id) => modelByName.get(id))
                .filter((m): m is NonNullable<typeof m> => Boolean(m));
              const primaryModel = recommendedModels[0];
              const otherModels = [...recommendedModels.slice(1), ...settings.asr.models.filter(m => !recommendedModels.includes(m))];
              const currentUnsupported = Boolean(
                settings.asr.model && recommendation.unsupported.includes(settings.asr.model),
              );

              const mirrorLabel = (u: string) => {
                if (u === "auto") return t("自动（仅下载时按需选择，无日常探针）");
                if (u === "") return t("Hugging Face 官方");
                if (u === "https://hf-mirror.com") return t("国内镜像 (hf-mirror.com)");
                return t("国内镜像 {0}", u.replace("https://", ""));
              };

              const renderModelCard = (
                m: SettingsResponse["asr"]["models"][number],
                recRole?: "primary" | "secondary",
              ) => {
                const isCurrent = settings.asr.provider === "local" && settings.asr.model === m.name;
                const isDownloading = downloadsMap[m.name]?.state === "downloading";
                const isUnsupported = recommendation.unsupported.includes(m.name);
                return (
                  <div
                    key={m.name}
                    className={`flex flex-col justify-between gap-2.5 rounded-xl border p-3.5 ${
                      isUnsupported
                        ? "border-[var(--border-hairline)] bg-[var(--bg-canvas)] opacity-65"
                        : isCurrent
                          ? "border-[var(--accent)] bg-[var(--accent-soft)]/35"
                          : "border-[var(--border-hairline)] bg-[var(--bg-canvas)]"
                    }`}
                  >
                    <div className="space-y-1.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-sm font-semibold text-[var(--text-primary)]">
                            {m.label}
                          </span>
                          {isUnsupported ? (
                            <Badge tone="warn">{t("不支持当前语言")}</Badge>
                          ) : recRole === "primary" ? (
                            <Badge tone="ok">{t("首选推荐")}</Badge>
                          ) : recRole === "secondary" ? (
                            <Badge tone="accent">{t("备选推荐")}</Badge>
                          ) : (
                            m.recommended && <Badge tone="ok">{t("推荐")}</Badge>
                          )}
                          {m.family && (
                            <Badge>
                              {m.family === "sensevoice"
                                ? "SenseVoice"
                                : m.family === "paraformer"
                                  ? "Paraformer"
                                  : m.family === "funasr-nano"
                                    ? "FunASR-Nano"
                                    : m.family === "firered"
                                      ? "FireRedASR"
                                      : "Whisper"}
                            </Badge>
                          )}
                          {m.gpu_recommended && <Badge tone="accent">{t("推荐 GPU")}</Badge>}
                          {m.slow_on_cpu && m.target_device !== "cuda" && (
                            <Badge tone="warn">{t("在 CPU 上较慢")}</Badge>
                          )}
                        </div>
                        <span className="text-xs tabular-nums text-[var(--text-muted)]">
                          {sizeText(m.size_mb)}
                        </span>
                      </div>

                      {m.summary && (
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {tb(m.summary)}
                        </p>
                      )}
                      {m.requirements && (
                        <div className="text-xs text-[var(--text-muted)]">
                          {t("使用条件")}: {tb(m.requirements)}
                        </div>
                      )}
                      {m.fit_notice && (
                        <div
                          className={`text-xs ${
                            m.fit === "heavy"
                              ? "text-[var(--bad-fg)]"
                              : m.fit === "slow"
                                ? "text-[var(--warn-fg)]"
                                : "text-[var(--ok-fg)]"
                          }`}
                        >
                          {tb(m.fit_notice)}
                        </div>
                      )}
                      {m.languages && (
                        <div className="text-xs text-[var(--text-muted)]">
                          {t("支持语言")}: {tb(m.languages)}
                        </div>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-hairline)]/70 pt-2">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        {m.official_url && (
                          <a
                            href={m.official_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-[var(--text-muted)] hover:text-[var(--accent-fg)]"
                          >
                            <span>{t("开源地址")}</span>
                            <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          </a>
                        )}
                        {m.mirror_url && (
                          <a
                            href={m.mirror_url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="inline-flex items-center gap-1 text-[var(--text-muted)] hover:text-[var(--accent-fg)]"
                          >
                            <span>{t("镜像地址")}</span>
                            <ExternalLink className="h-3 w-3" aria-hidden="true" />
                          </a>
                        )}
                      </div>

                      <div className="flex items-center gap-2">
                        {isCurrent ? (
                          <Badge tone="ok">{t("当前使用")}</Badge>
                        ) : isDownloading ? (
                          <Button size="sm" disabled>
                            {t("正在下载…")}
                          </Button>
                        ) : isUnsupported ? (
                          <Button size="sm" disabled title={t("该模型不支持所选语言")}>
                            {t("不适用当前语言")}
                          </Button>
                        ) : m.downloaded ? (
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={() => void handleSelectLocalAsr(m.name)}
                          >
                            {t("切换到此模型")}
                          </Button>
                        ) : (
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={() => void handleSelectLocalAsr(m.name)}
                          >
                            <Download className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>{t("下载并启用")}</span>
                          </Button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              };

              return (
                <div className="space-y-4">
                    {currentUnsupported && (
                      <p className="m-0 text-xs text-[var(--warn-fg)]">
                        {t("当前模型不支持所选语言，请直接点击下方推荐的 Whisper 模型切换。")}
                      </p>
                    )}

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
                              {settings.asr.mirror !== "https://hf-mirror.com" &&
                                t("国内网络可以把下载源换成国内镜像后再试。")}
                            </Banner>
                          );
                        }
                        return null;
                      })}
                    </div>
                  )}

                  <details className="lk-details">
                    <summary>{t("高级设置 · 识别语言与下载源")} · {trimmedLang || t("自动识别")}</summary>
                    <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-medium text-[var(--text-muted)]">
                          {t("识别语言设置")}
                        </span>
                        <span className="text-xs text-[var(--text-muted)]">
                          {t("切换语言将即时更新下方推荐模型")}
                        </span>
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {languageChips.map((chip) => {
                          const isOther = chip.code === "other";
                          const active = isOther
                            ? isOtherSelected
                            : !isOtherSelected &&
                              (chip.code === ""
                                ? trimmedLang === "" || trimmedLang === "auto"
                                : trimmedLang === chip.code);
                          return (
                            <Button
                              key={chip.code || "auto"}
                              size="sm"
                              variant={active ? "primary" : "default"}
                              onClick={() => {
                                if (isOther) {
                                  setOtherLangMode(true);
                                  if (chipCodes.has(trimmedLang)) {
                                    setAsrLang("");
                                  }
                                  window.setTimeout(() => langInputRef.current?.focus(), 0);
                                } else {
                                  setOtherLangMode(false);
                                  setAsrLang(chip.code);
                                }
                              }}
                            >
                              {lang === "en" ? chip.label_en || chip.label : chip.label}
                            </Button>
                          );
                        })}
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <input
                          ref={langInputRef}
                          type="text"
                          className="lk-input min-w-52 flex-1 text-sm"
                          placeholder={
                            isOtherSelected
                              ? t("输入 2~3 位 ISO 语言代码，如 ru、ar、pt、hi")
                              : t("留空自动识别,如 zh、en")
                          }
                          value={asrLang}
                          onChange={(e) => {
                            const nextVal = e.target.value;
                            setAsrLang(nextVal);
                            const norm = nextVal.trim().toLowerCase();
                            if (norm && !chipCodes.has(norm)) {
                              setOtherLangMode(true);
                            } else if (norm) {
                              setOtherLangMode(false);
                            }
                          }}
                        />
                        {settings.asr.model && !currentUnsupported && (
                          <Button onClick={() => void handleSelectLocalAsr(settings.asr.model, { skipConfirm: true })}>
                            {t("保存语言设置")}
                          </Button>
                        )}
                      </div>
                    </div>
                    <div className="flex flex-wrap items-end justify-between gap-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3">
                      <label className="block min-w-0 flex-1 space-y-1">
                        <span className="text-xs font-medium text-[var(--text-muted)]">
                          {t("模型下载源（按需选择，无日常探针）")}
                        </span>
                        <select
                          className="lk-input w-full text-sm"
                          value={asrMirror}
                          onChange={(e) => setAsrMirror(e.target.value)}
                        >
                          {settings.asr.mirrors.map((u) => (
                            <option key={u || "official"} value={u}>
                              {mirrorLabel(u)}
                            </option>
                          ))}
                        </select>
                      </label>
                      <Button size="sm" onClick={handleSaveMirror}>
                        {t("保存下载源")}
                      </Button>
                    </div>

                  </details>
                  {primaryModel && renderModelCard(primaryModel, "primary")}

                  {otherModels.length > 0 && (
                    <details className="lk-details">
                      <summary>
                        <span>{t("其他本地模型")} ({otherModels.length})</span>
                      </summary>
                      <div className="grid grid-cols-1 gap-2.5 border-t border-[var(--border-hairline)] lg:grid-cols-2">
                        {otherModels.map((m) => renderModelCard(m, m.name === recommendation.secondary ? "secondary" : undefined))}
                      </div>
                    </details>
                  )}
                </div>
              );
            })()}
          </Card>

          <details className="lk-details">
            <summary>
              <span>{t("云端识别(可选)")}</span>
            </summary>
            <div className="space-y-3 border-t border-[var(--border-hairline)]">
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

              <CheckboxRow
                checked={cloudConsent}
                onChange={setCloudConsent}
                label={t("我了解:启用后,录音会上传到这个服务商做识别。")}
              />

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
      {activeTab === "voice" && !voice && voiceFailed && (
        <Banner
          tone="bad"
          actions={
            <Button size="sm" disabled={loading} onClick={() => void loadData()}>
              {loading ? t("加载中…") : t("重新加载")}
            </Button>
          }
        >
          {t("声纹信息加载失败。请检查服务连接后重试。")}
        </Banner>
      )}
      {activeTab === "voice" && voice && (() => {
        const allDevices = voice.device_items ?? [];
        const desktopDevices = allDevices.filter(
          (d) => d.kind === "macos" || d.kind === "windows",
        );
        const hardwareDevices = allDevices.filter((d) => d.kind === "xiaozhi");
        const otherDevices = allDevices.filter(
          (d) => d.kind !== "macos" && d.kind !== "windows" && d.kind !== "xiaozhi",
        );
        const standardPassage =
          voice.sample_text ||
          t(
            "以下是录制声纹，不需要保存到记忆。清晨的风吹过街角，路边的小店刚刚开门。我沿着河边慢慢走，看见树影落在水面上。走过那座小桥之后，我停下来听了一会儿鸟叫。",
          );
        const renderDevicePills = (items: VoiceDeviceItem[]) => (
          <div className="flex flex-wrap gap-1.5">
            {items.map((d) => (
              <span
                key={d.name}
                className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/60 px-2.5 py-0.5 text-xs"
              >
                <span className="font-medium text-[var(--text-primary)]">{d.name}</span>
                <Badge>{deviceKindLabel(d.kind)}</Badge>
                <Badge tone={d.online ? "ok" : "neutral"}>
                  {d.online ? t("已连接") : t("未连接")}
                </Badge>
              </span>
            ))}
          </div>
        );
        const standardPassageBlock = (
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium text-[var(--text-muted)]">
                {t("标准朗读文字")}
              </span>
              <span className="text-xs text-[var(--text-muted)]">
                {t("适用于桌面客户端、小智 / ESP32 长按及浏览器麦克风录入；周围尽量安静，仅单人说话。")}
              </span>
            </div>
            <blockquote className="m-0 rounded-lg border-l-4 border-[var(--accent)] bg-[var(--bg-secondary)]/60 px-4 py-3 text-sm leading-relaxed text-[var(--text-primary)]">
              {standardPassage}
            </blockquote>
          </div>
        );
        const personLabelInputs = (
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
        );

        return (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <SegmentedControl<VoiceSubTab>
                ariaLabel={t("声纹管理")}
                className="max-w-full flex-wrap"
                value={voiceTab}
                onChange={setVoiceTab}
                options={[
                  {
                    value: "enroll",
                    label:
                      pendingVoiceprints.length > 0 ? (
                        <span className="inline-flex items-center gap-1.5">
                          <span>{t("录入与确认")}</span>
                          <Badge tone="accent">{pendingVoiceprints.length}</Badge>
                        </span>
                      ) : (
                        t("录入与确认")
                      ),
                  },
                  {
                    value: "samples",
                    label: (
                      <span className="inline-flex items-center gap-1.5">
                        <span>{t("已存样本")}</span>
                        <Badge>{voice.samples.length}</Badge>
                      </span>
                    ),
                  },
                  { value: "test", label: t("测试与阈值") },
                ]}
              />

              <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                <UserCheck className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                {voice.enrolled ? (
                  <Badge tone="ok">{t("已录入")}</Badge>
                ) : (
                  <Badge tone="warn">{t("未录入")}</Badge>
                )}
                {voice.created_at && (
                  <span className="tabular-nums">
                    {t("录入于")} {fmtTime(voice.created_at, lang)}
                  </span>
                )}
              </div>
            </div>

            {voiceTab === "enroll" && (
              <div className="space-y-4">
                <Card
                  title={t("录入声纹")}
                  subtitle={t("选择一种录入方式添加声纹，所有声纹仅保存在本机。")}
                >
                  <div className="space-y-4">
                    <SegmentedControl<EnrollSource>
                      size="sm"
                      className="max-w-full flex-wrap"
                      ariaLabel={t("声纹录入方式")}
                      value={enrollSource}
                      onChange={(next) => {
                        if (next !== "history" && previewTarget?.scope === "history") {
                          clearAudioPreview();
                        }
                        setEnrollSource(next);
                      }}
                      options={[
                        { value: "desktop", label: t("桌面客户端") },
                        { value: "hardware", label: t("小智 / ESP32") },
                        { value: "transcript", label: t("已有转写") },
                        { value: "browser", label: t("浏览器录音") },
                        { value: "history", label: t("历史录音") },
                      ]}
                    />

                    {enrollSource === "desktop" && (
                      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                            <Laptop className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                            <span>{t("Mac / Windows 客户端")}</span>
                          </span>
                          <Badge tone="accent">{t("设备端录制")}</Badge>
                        </div>
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t("在桌面客户端点击「录制声纹」，按提示朗读下方标准文字，结束后自动上传至「待确认声纹」试听并选择归属（本人或其他人）。")}
                        </p>
                        {desktopDevices.length > 0 ? (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            {renderDevicePills(desktopDevices)}
                            <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/devices")}>
                              <span>{t("管理设备")}</span>
                              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        ) : (
                          <div>
                            <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=add")}>
                              <span>{t("前往接入设备")}</span>
                              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        )}
                        {otherDevices.length > 0 && (
                          <div className="space-y-1.5 border-t border-[var(--border-hairline)] pt-2.5">
                            <div className="text-xs font-medium text-[var(--text-muted)]">
                              {t("其他已接入设备")}
                            </div>
                            {renderDevicePills(otherDevices)}
                          </div>
                        )}
                        {standardPassageBlock}
                      </div>
                    )}

                    {enrollSource === "hardware" && (
                      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                            <Radio className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                            <span>{t("小智 / ESP32 设备")}</span>
                          </span>
                          <Badge>{t("长按录制")}</Badge>
                        </div>
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t("长按设备按钮不松手并朗读下方标准文字，读完松手即自动上传至「待确认声纹」，再在本页选择归属。")}
                        </p>
                        {hardwareDevices.length > 0 ? (
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            {renderDevicePills(hardwareDevices)}
                            <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/devices")}>
                              <span>{t("管理设备")}</span>
                              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        ) : (
                          <div>
                            <Button size="sm" onClick={() => navigateTo("#/console/devices?tab=add")}>
                              <span>{t("前往接入设备")}</span>
                              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                            </Button>
                          </div>
                        )}
                        {standardPassageBlock}
                      </div>
                    )}

                    {enrollSource === "transcript" && (
                      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                            <FileText className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                            <span>{t("语音转文字界面")}</span>
                          </span>
                          <Badge>{t("已有对话补录")}</Badge>
                        </div>
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t("在「当天原始转写」中勾选单人清晰发言的长句（超过 15 字，或多句合计超过 15 字），点击「登记声纹」直接归属并录入对应设备声纹。")}
                        </p>
                        <div>
                          <Button
                            size="sm"
                            variant="primary"
                            onClick={() => navigateTo("#/journal/timeline?section=transcript&enroll=1")}
                          >
                            <span>{t("前往转写页标记声纹")}</span>
                            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                          </Button>
                        </div>
                      </div>
                    )}

                    {enrollSource === "browser" && (
                      <div className="space-y-4 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                            <Mic className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                            <span>{t("浏览器录音")}</span>
                          </span>
                          <Badge>{t("通用样本")}</Badge>
                        </div>
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t("用平常的语气连续说 {0} 秒左右（可朗读下方标准文字），生成通用声纹样本。", ENROLL_SECONDS)}
                        </p>
                        {personLabelInputs}
                        {visible && (
                          <PcmRecorderBox
                            seconds={ENROLL_SECONDS}
                            buttonLabel={t("用浏览器麦克风录入")}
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
                        )}
                        {standardPassageBlock}
                      </div>
                    )}

                    {enrollSource === "history" && (
                      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="inline-flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                            <FileAudio className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                            <span>{t("历史录音")}</span>
                          </span>
                          <Badge>{t("设备录音补录")}</Badge>
                        </div>
                        <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                          {t("从同一设备的历史录音中选择至少 {0} 秒有效人声进行补录。", voice.min_seconds)}
                        </p>
                        {personLabelInputs}
                        <div className="flex flex-wrap items-center gap-2">
                          <select
                            aria-label={t("选择录音设备")}
                            className="lk-input flex-1 text-sm"
                            disabled={enrollingDeviceVoice}
                            value={voiceDevice}
                            onChange={(e) => {
                              if (previewTarget?.scope === "history") clearAudioPreview();
                              setVoiceDevice(e.target.value);
                              setSelectedRecordingIds([]);
                            }}
                          >
                            <option value="">{t("选择录音设备")}</option>
                            {voiceDevices.map((name) => (
                              <option key={name} value={name}>
                                {formatDeviceOptionLabel(name)}
                              </option>
                            ))}
                          </select>
                          <Button
                            disabled={enrollingDeviceVoice || refreshingVoice}
                            onClick={() => void handleRefreshVoice()}
                          >
                            {t("刷新")}
                          </Button>
                        </div>

                        {!voiceDevices.length && (
                          <p className="m-0 text-sm text-[var(--text-muted)]">
                            {t("请先在「录音与设备」中接入 Mac、Windows 或 ESP32 录音设备，再点刷新。")}
                          </p>
                        )}

                        {voiceDevice &&
                          (deviceRecordings.length ? (
                            <fieldset className="space-y-2" disabled={enrollingDeviceVoice}>
                              <legend className="text-sm">{t("选择设备录音")}</legend>
                              <div className="max-h-48 space-y-1 overflow-y-auto">
                                {deviceRecordings.map((recording) => {
                                  const isPreviewActive =
                                    previewTarget?.scope === "history" &&
                                    previewTarget.id === recording.id;
                                  const isLoadingThis = isPreviewActive && previewLoading;
                                  const showHistoryPlayer = isPreviewActive && previewUrl;
                                  return (
                                    <div
                                      key={recording.id}
                                      className="flex items-center justify-between gap-2 py-0.5 text-sm"
                                    >
                                      <CheckboxRow
                                        className="flex-1"
                                        disabled={enrollingDeviceVoice}
                                        checked={selectedRecordingIds.includes(recording.id)}
                                        onChange={(checked) => {
                                          setSelectedRecordingIds((ids) =>
                                            checked
                                              ? [...ids, recording.id]
                                              : ids.filter((id) => id !== recording.id),
                                          );
                                        }}
                                        label={
                                          <span className="inline-flex flex-wrap items-center gap-2 font-normal">
                                            <span className="tabular-nums">
                                              {fmtTime(recording.started_at, lang)} ·{" "}
                                              {recording.duration_s.toFixed(1)} s
                                            </span>
                                            {Boolean(recording.voice_only) && (
                                              <Badge>{t("仅声纹")}</Badge>
                                            )}
                                          </span>
                                        }
                                      />
                                      <Button
                                        size="sm"
                                        disabled={isLoadingThis}
                                        onClick={() =>
                                          void handleToggleAudioPreview({
                                            scope: "history",
                                            id: recording.id,
                                            audioId: recording.id,
                                          })
                                        }
                                      >
                                        {isLoadingThis ? (
                                          <Loader2
                                            className="h-3 w-3 animate-spin"
                                            aria-hidden="true"
                                          />
                                        ) : (
                                          <Play className="h-3 w-3" aria-hidden="true" />
                                        )}
                                        <span>{showHistoryPlayer ? t("收起试听") : t("试听")}</span>
                                      </Button>
                                    </div>
                                  );
                                })}
                              </div>
                              {previewTarget?.scope === "history" && previewError && (
                                <p className="m-0 text-xs text-[var(--bad-fg)]">{previewError}</p>
                              )}
                              {previewTarget?.scope === "history" && previewUrl && (
                                <audio controls autoPlay src={previewUrl} className="h-9 w-full" />
                              )}
                              <div className="flex flex-wrap items-center gap-2">
                                <Button
                                  disabled={
                                    enrollingDeviceVoice || selectedSeconds < voice.min_seconds
                                  }
                                  onClick={handleEnrollFromRecording}
                                >
                                  {t("从设备录音添加声纹")}
                                </Button>
                                <span className="text-xs text-[var(--text-muted)]">
                                  {t(
                                    "已选 {0} 秒，至少需要 {1} 秒有效人声。",
                                    selectedSeconds.toFixed(1),
                                    voice.min_seconds,
                                  )}
                                </span>
                              </div>
                            </fieldset>
                          ) : (
                            <EmptyState
                              title={t("暂无已上传的片段")}
                              description={t("请对着设备独自说 20 秒左右，等录音上传后点刷新。")}
                              className="py-6"
                            />
                          ))}
                      </div>
                    )}
                  </div>
                </Card>

                <Card
                  title={
                    <span className="flex items-center gap-2">
                      <span>{t("待确认声纹")}</span>
                      {pendingVoiceprints.length > 0 && (
                        <Badge tone="accent">{pendingVoiceprints.length}</Badge>
                      )}
                    </span>
                  }
                  actions={
                    <Button
                      size="sm"
                      disabled={refreshingVoice}
                      onClick={() => void handleRefreshVoice()}
                    >
                      {t("刷新")}
                    </Button>
                  }
                >
                  {pendingVoiceprints.length === 0 ? (
                    <EmptyState
                      title={t("暂无待确认声纹")}
                      description={t(
                        "通过桌面客户端点击「录制声纹」或长按小智/ESP32 按钮录制上传后，将出现在这里。",
                      )}
                      className="py-6"
                    />
                  ) : (
                    <div className="space-y-3">
                      {pendingVoiceprints.map((pv) => {
                        const audioMissing = pv.audio_available === false;
                        const form = getPendingForm(pv.id);
                        const isBusy = pendingBusyId === pv.id;
                        const isPreviewActive =
                          previewTarget?.scope === "pending" && previewTarget.id === pv.id;
                        const isPreviewLoading = isPreviewActive && previewLoading;
                        const showPreviewPlayer = isPreviewActive && previewUrl;
                        return (
                          <div
                            key={pv.id}
                            className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-1.5 text-xs">
                                <span className="text-sm font-medium text-[var(--text-primary)]">
                                  {pv.source}
                                </span>
                                <Badge>{deviceKindLabel(pv.device_kind)}</Badge>
                                <span className="tabular-nums text-[var(--text-muted)]">
                                  {t("{0} 秒", pv.duration_s.toFixed(1))}
                                </span>
                                <span className="tabular-nums text-[var(--text-muted)]">
                                  {fmtTime(pv.created_at, lang)}
                                </span>
                                {audioMissing && <Badge tone="warn">{t("录音原件已缺失")}</Badge>}
                                {pv.has_vector && <Badge tone="ok">{t("声纹已提取")}</Badge>}
                              </div>
                              <Button
                                size="sm"
                                disabled={isPreviewLoading || audioMissing}
                                onClick={() =>
                                  void handleToggleAudioPreview({
                                    scope: "pending",
                                    id: pv.id,
                                    audioId: pv.audio_id,
                                  })
                                }
                              >
                                {isPreviewLoading ? (
                                  <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                                ) : (
                                  <Play className="h-3 w-3" aria-hidden="true" />
                                )}
                                <span>{showPreviewPlayer ? t("收起试听") : t("试听")}</span>
                              </Button>
                            </div>

                            {isPreviewLoading && (
                              <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                                <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                                <span>{t("正在加载试听音频…")}</span>
                              </div>
                            )}
                            {isPreviewActive && previewError && (
                              <p className="m-0 text-xs text-[var(--bad-fg)]">{previewError}</p>
                            )}
                            {showPreviewPlayer && (
                              <audio controls autoPlay src={previewUrl} className="h-9 w-full" />
                            )}

                            <div className="space-y-2.5">
                              <SegmentedControl
                                size="sm"
                                ariaLabel={t("声纹归属")}
                                value={form.ownerType}
                                onChange={(ownerType) => updatePendingForm(pv.id, { ownerType })}
                                options={[
                                  { value: "me", label: t("本人") },
                                  { value: "other", label: t("其他人") },
                                ]}
                              />

                              {form.ownerType === "other" ? (
                                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                                  <input
                                    type="text"
                                    maxLength={40}
                                    className="lk-input w-full text-sm"
                                    placeholder={t("填写说话人姓名或备注（如：老王、客户张总）")}
                                    value={form.person}
                                    onChange={(e) =>
                                      updatePendingForm(pv.id, { person: e.target.value })
                                    }
                                  />
                                  <input
                                    type="text"
                                    maxLength={40}
                                    className="lk-input w-full text-sm"
                                    placeholder={t("场景备注（可选，如：开会）")}
                                    value={form.label}
                                    onChange={(e) =>
                                      updatePendingForm(pv.id, { label: e.target.value })
                                    }
                                  />
                                </div>
                              ) : (
                                <input
                                  type="text"
                                  maxLength={40}
                                  className="lk-input w-full text-sm"
                                  placeholder={t("备注（可选，如：平时、开会）")}
                                  value={form.label}
                                  onChange={(e) =>
                                    updatePendingForm(pv.id, { label: e.target.value })
                                  }
                                />
                              )}
                            </div>

                            <div className="flex flex-wrap items-center gap-2">
                              <Button
                                size="sm"
                                variant="primary"
                                disabled={
                                  isBusy ||
                                  (audioMissing && !pv.has_vector) ||
                                  (form.ownerType === "other" && !form.person.trim())
                                }
                                onClick={() => void handleConfirmPending(pv)}
                              >
                                {t("确认保存声纹")}
                              </Button>
                              <Button
                                size="sm"
                                variant="danger"
                                disabled={isBusy}
                                onClick={() => void handleDismissPending(pv.id)}
                              >
                                {t("忽略")}
                              </Button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </Card>
              </div>
            )}

            {voiceTab === "samples" && (
              <Card
                title={
                  <span className="flex items-center gap-2">
                    <span>{t("声纹样本")}</span>
                    <Badge>{voice.samples.length}</Badge>
                  </span>
                }
                subtitle={t(
                  "同一后端内所有样本跨设备共享识别，匹配时优先参考同设备样本；每个人在每个来源可保存 {0} 份样本。",
                  voice.max_samples,
                )}
              >
                {voice.samples.length === 0 ? (
                  <EmptyState
                    title={t("暂无已存声纹样本")}
                    description={t(
                      "请前往「录入与确认」录制，或从已有转写、历史录音添加声纹样本。",
                    )}
                    action={
                      <Button
                        size="sm"
                        variant="primary"
                        onClick={() => setVoiceTab("enroll")}
                      >
                        {t("去录入声纹")}
                      </Button>
                    }
                    className="py-8"
                  />
                ) : (
                  <div className="table-wrap">
                    <table>
                      <thead>
                        <tr>
                          <th>{t("说话人")}</th>
                          <th>{t("录入方式")}</th>
                          <th>{t("录入来源")}</th>
                          <th>{t("备注")}</th>
                          <th>{t("录入于")}</th>
                          <th className="text-right">{t("操作")}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {voice.samples.map((sample) => {
                          const sourceDevice = sample.source
                            ? deviceItemsMap[sample.source]
                            : undefined;
                          return (
                            <tr key={sample.id}>
                              <td className="font-medium">
                                {sample.person === "me" ? t("我") : sample.person}
                              </td>
                              <td className="text-xs">
                                <Badge>{sampleEnrollMethod(sample)}</Badge>
                              </td>
                              <td className="text-xs text-[var(--text-muted)]">
                                {sample.source ? (
                                  <span className="inline-flex items-center gap-1.5">
                                    <span className="font-mono">{sample.source}</span>
                                    {sourceDevice && (
                                      <Badge>{deviceKindLabel(sourceDevice.kind)}</Badge>
                                    )}
                                  </span>
                                ) : (
                                  t("通用（浏览器录入）")
                                )}
                                {sample.compatible === false && (
                                  <Badge tone="warn" className="ml-1.5">
                                    {t("旧模型样本")}
                                  </Badge>
                                )}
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
                                  <span>{t("永久删除")}</span>
                                </Button>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </Card>
            )}

            {voiceTab === "test" && (
              <div className="space-y-4">
                <Card title={t("说话人识别与阈值")}>
                  <div className="space-y-4">
                    <div className="space-y-1.5">
                      <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                        {t("转写会自动区分说话人。未登记或未匹配时，同一段录音中按「说话人1」「说话人2」标注。录入声纹后可显示姓名，声纹仅保存在本机。")}
                      </p>
                      <div className="flex flex-wrap items-center gap-2 pt-1 text-xs">
                        <span className="text-[var(--text-muted)]">{t("多人神经切分 (pyannote 3.0)")}：</span>
                        {voice.segmentation_ready ? (
                          <Badge tone="ok">{t("已就绪")}</Badge>
                        ) : voice.model_state === "downloading" ? (
                          <Badge tone="accent">{t("准备中")}</Badge>
                        ) : (
                          <>
                            <Badge tone="warn">{t("待下载（暂用滑窗回退）")}</Badge>
                            {isOwner && voice.segmentation_enabled !== false && (
                              <Button
                                size="sm"
                                disabled={speakerModelBusy}
                                onClick={() => void handleDownloadSpeakerAssets()}
                              >
                                <Download className="h-3 w-3" aria-hidden="true" />
                                <span>{t("准备模型")}</span>
                              </Button>
                            )}
                          </>
                        )}
                      </div>
                    </div>

                    {voice.models && voice.models.length > 0 && (
                      <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-medium text-[var(--text-muted)]">
                            {t("声纹提取模型")}
                          </span>
                          {!isOwner && (
                            <span className="text-xs text-[var(--text-muted)]">
                              {t("切换声纹模型仅限本人操作")}
                            </span>
                          )}
                        </div>
                        {(voice.total_samples ?? 0) > 0 &&
                          (voice.compatible_samples ?? 0) < (voice.total_samples ?? 0) && (
                            <Banner tone="warn">
                              {t(
                                "当前有 {0} / {1} 份样本与当前声纹模型不兼容（不会被自动删除），建议用新模型重新录入。",
                                (voice.total_samples ?? 0) - (voice.compatible_samples ?? 0),
                                voice.total_samples ?? 0,
                              )}
                            </Banner>
                          )}
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                          {voice.models.map((m) => (
                            <div
                              key={m.id}
                              className={`flex flex-col justify-between gap-2 rounded-xl border p-3 ${
                                m.active
                                  ? "border-[var(--accent)] bg-[var(--accent-soft)]/35"
                                  : "border-[var(--border-hairline)] bg-[var(--bg-canvas)]"
                              }`}
                            >
                              <div className="space-y-1">
                                <div className="flex flex-wrap items-center justify-between gap-1.5">
                                  <span className="font-mono text-xs font-semibold text-[var(--text-primary)]">
                                    {m.label}
                                  </span>
                                  <span className="text-xs tabular-nums text-[var(--text-muted)]">
                                    {sizeText(m.size_mb)} · {m.dim}d
                                  </span>
                                </div>
                                <div className="flex flex-wrap items-center gap-1">
                                  {m.recommended && <Badge tone="ok">{t("默认推荐")}</Badge>}
                                  {m.downloaded && <Badge tone="neutral">{t("已下载")}</Badge>}
                                </div>
                                <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                                  {tb(m.summary)}
                                </p>
                              </div>
                              <div className="flex items-center justify-end pt-1">
                                {m.active ? (
                                  <Badge tone="ok">{t("当前使用")}</Badge>
                                ) : (
                                  <Button
                                    size="sm"
                                    disabled={!isOwner || speakerModelBusy}
                                    onClick={() => void handleSwitchSpeakerModel(m)}
                                  >
                                    {m.downloaded ? t("切换到此模型") : t("下载并切换")}
                                  </Button>
                                )}
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}

                    <div className="space-y-1.5 border-t border-[var(--border-hairline)] pt-3">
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
                      <p className="m-0 text-xs text-[var(--text-muted)]">
                        {t("范围 0.30 至 0.95，数值越高匹配越严格。测试按当前输入值计算。")}
                      </p>
                    </div>
                  </div>
                </Card>

                <Card title={t("6 秒录音测试")}>
                  {voice.enrolled ? (
                    <div className="space-y-3">
                      <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                        {t(
                          "录 {0} 秒,看看和声纹的相似度。自己说一次,再请别人说一次:自己的应高于阈值,别人的应低于阈值。",
                          TEST_SECONDS,
                        )}
                      </p>
                      {visible && (
                        <PcmRecorderBox
                          seconds={TEST_SECONDS}
                          buttonLabel={t("录音测试")}
                          onRecorded={async (buffer, setStatus) => {
                            const ok = await saveThreshold();
                            if (!ok) {
                              setStatus("");
                              return;
                            }
                            const res = await apiBinary<VoiceTestVerdict>(
                              "/api/admin/voice/test",
                              buffer,
                            );
                            setStatus("");
                            setTestVerdict(res);
                          }}
                        />
                      )}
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
                  ) : (
                    <EmptyState
                      title={t("尚未录入声纹")}
                      description={t(
                        "请先在「录入与确认」中录入至少一份声纹样本，再进行 6 秒录音测试。",
                      )}
                      action={
                        <Button
                          size="sm"
                          variant="primary"
                          onClick={() => setVoiceTab("enroll")}
                        >
                          {t("去录入声纹")}
                        </Button>
                      }
                      className="py-6"
                    />
                  )}
                </Card>

                {voice.enrolled && (
                  <Card
                    title={t("清空个人声纹")}
                    subtitle={t(
                      "此操作会永久删除所有归属「我」的声纹样本；如需删除单条样本，请前往「已存样本」逐条删除。",
                    )}
                  >
                    <div className="space-y-2">
                      <div>
                        <Button
                          variant="danger"
                          disabled={!isOwner}
                          onClick={handleForgetAllVoice}
                        >
                          <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("永久删除我的全部样本")}</span>
                        </Button>
                      </div>
                      {!isOwner && (
                        <p className="m-0 text-xs text-[var(--warn-fg)]">
                          {t(
                            "「永久删除我的全部样本」仅限本机 Owner 操作；受托管理员请在「已存样本」中逐条删除单个样本。",
                          )}
                        </p>
                      )}
                    </div>
                  </Card>
                )}
              </div>
            )}

            <p className="m-0 text-xs text-[var(--text-muted)]">
              {t("声纹仅保存在运行服务的电脑上。只有本人或获得同意后才可登记。")}
            </p>
          </div>
        );
      })()}
    </div>
  );
}
