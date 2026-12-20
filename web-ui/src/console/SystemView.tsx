import { mergeDraft, rebaseGeneralDraft } from "../lib/editSafety";
import { updateResult, type UpdateAttempt } from "../lib/updateResult";
import { ConsoleLoadError } from "./ConsoleLoadError";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  Archive,
  ArrowRight,
  ArrowUpCircle,
  Download,
  ExternalLink,
  HardDrive,
  Loader2,
  RefreshCw,
  RotateCcw,
  Shield,
  Stethoscope,
  Trash2,
  Upload,
} from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { usePasswordPrompt } from "../components/PasswordPrompt";
import { useViewActive } from "../components/KeepAlive";
import { Skeleton, SkeletonCard } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { Switch } from "../components/Switch";
import { EmptyState } from "../components/EmptyState";
import { UnderlineTabs } from "../components/UnderlineTabs";
import { useI18n } from "../i18n";
import { apiDownloadBlob, apiGet, apiPost, archiveRequest, isLoopbackOrigin, isVersionConflict } from "../lib/api";
import { fmtBytes, fmtTime, kindLabel, parseNumber, todayStr } from "../lib/format";
import type {
  ArchiveImportResult,
  ArchivePreview,
  AutostartStatus,
  BackupItem,
  DoctorCheckItem,
  DoctorReport,
  GeneralUpdateResponse,
  HealthResponse,
  SettingsResponse,
  StatusResponse,
  TrashItem,
  TrashResponse,
  UpdateStatusResponse,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { CONSOLE_TABS } from "../lib/nav";
import { navigateTo, resolveLegacyHash, type ParsedRoute } from "../router";
import { useConsole } from "./ConsoleContext";
import { useConsoleAction } from "./consoleHelpers";

type SystemTab = "maintenance" | "general" | "transfer" | "recovery";
type ArchiveScope = "memories" | "voiceprints" | "settings";

const ALL_ARCHIVE_SCOPES: ArchiveScope[] = ["memories", "voiceprints", "settings"];

const UPDATE_PROGRESS_POLL_MS = 1_200;
const UPDATE_RESTART_POLL_MS = 5_000;
const UPDATE_LONG_WAIT_MS = 60_000;
const PREP_ACTIVE_STATES = new Set(["queued", "preparing", "applying"]);

interface UpdateWait {
  startedAt: number;
  nextCheckAt: number;
}

function UpdateWaitBanner({ updateWait }: { updateWait: UpdateWait | null }) {
  const { t } = useI18n();
  const [clock, setClock] = useState(() => Date.now());

  useEffect(() => {
    if (updateWait === null) return;
    setClock(Date.now());
    const timer = window.setInterval(() => setClock(Date.now()), 1_000);
    return () => window.clearInterval(timer);
  }, [updateWait]);

  return (
    <Banner tone="warn">
      <div className="space-y-1">
        <div className="font-medium">
          {updateWait ? t("正在等待 Locket 服务恢复") : t("Locket 即将更新并重启")}
        </div>
        <div>{t("请保留此页面，确认新版本可访问后会自动刷新。")}</div>
        {updateWait && (
          <div>
            {t("{0} 秒后再次检查服务是否恢复。", Math.max(0, Math.ceil((updateWait.nextCheckAt - clock) / 1_000)))}
            {clock - updateWait.startedAt >= UPDATE_LONG_WAIT_MS && (
              <div>{t("已等待超过 60 秒，服务可能还在同步依赖或启动。页面会继续检查。")}</div>
            )}
          </div>
        )}
      </div>
    </Banner>
  );
}

export interface SystemViewProps {
  route: ParsedRoute;
  live: LiveStatusState;
  onRestart: (mode?: "reload" | "process") => Promise<void>;
}

export function SystemView({ route, live, onRestart }: SystemViewProps) {
  const { t, tb, te, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const pwd = usePasswordPrompt();
  const act = useConsoleAction(live);
  const { isOwner, session: consoleSession, registerDirty, discardRevision } = useConsole();
  // 保活视图隐藏时不轮询，也不会替用户刷新整页；切回前台后立即补查一次。
  const viewActive = useViewActive();

  const rawTab = route.params.get("tab");
  const activeTab: SystemTab =
    rawTab === "maintenance" ? "maintenance" : rawTab === "transfer" ? "transfer" : rawTab === "recovery" ? "recovery" : "general";
  const setTab = (next: SystemTab) => {
    navigateTo(`#/console/system?tab=${next}`);
  };

  const [settings, setSettings] = useState<SettingsResponse | null>(null);
  const [autostart, setAutostart] = useState<AutostartStatus | null>(null);
  const [healthInfo, setHealthInfo] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);

  // General form
  const [intervalMin, setIntervalMin] = useState("10");
  const [audioHours, setAudioHours] = useState("24");
  const [busyGeneral, setBusyGeneral] = useState(false);
  const [timezone, setTimezone] = useState("");
  const generalDirtyRef = useRef(false);
  const settingsRef = useRef<SettingsResponse | null>(null);
  settingsRef.current = settings;
  const generalDraftRef = useRef({ intervalMin, audioHours, timezone });
  generalDraftRef.current = { intervalMin, audioHours, timezone };
  const [generalResult, setGeneralResult] = useState<GeneralUpdateResponse | null>(null);
  const [overlap, setOverlap] = useState("");
  const [generalConflict, setGeneralConflict] = useState(false);
  const [accessSession, setAccessSession] = useState<{ password_set: boolean; can_set_password: boolean }>();
  const [newPassword, setNewPassword] = useState("");
  const [passwordConfirmation, setPasswordConfirmation] = useState("");
  const [savingPassword, setSavingPassword] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    apiGet<{ password_set: boolean; can_set_password: boolean }>("/api/admin/session", controller.signal)
      .then(setAccessSession)
      .catch(() => {});
    return () => controller.abort();
  }, []);

  const effectiveSession = accessSession ?? consoleSession;
  const canSetPassword = Boolean(effectiveSession?.can_set_password);

  const enablePassword = async () => {
    if (!isOwner || !canSetPassword) return;
    if (newPassword !== passwordConfirmation) {
      toast(t("两次输入的密码不一致"), true);
      return;
    }
    setSavingPassword(true);
    try {
      await apiPost("/api/admin/session/set-password", { password: newPassword });
      setAccessSession({ password_set: true, can_set_password: true });
      setNewPassword("");
      setPasswordConfirmation("");
      toast(t("已设置控制台访问密码"));
    } catch (err) {
      showError(err);
    } finally {
      setSavingPassword(false);
    }
  };

  // Online update state
  const [updateInfo, setUpdateInfo] = useState<UpdateStatusResponse | null>(null);
  const [loadingUpdateInfo, setLoadingUpdateInfo] = useState(true);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [syncingRules, setSyncingRules] = useState(false);
  const [applyingUpdate, setApplyingUpdate] = useState(false);
  const [updateAttempt, setUpdateAttempt] = useState<UpdateAttempt | null>(null);
  const [updateWait, setUpdateWait] = useState<UpdateWait | null>(null);
  const [updateCheckEnabled, setUpdateCheckEnabled] = useState(true);
  const [updateMirror, setUpdateMirror] = useState("");
  const [savingUpdateSettings, setSavingUpdateSettings] = useState(false);
  const [cancelRequested, setCancelRequested] = useState(false);
  const cancelRequestedRef = useRef(false);
  const [updateOutcomeError, setUpdateOutcomeError] = useState("");

  // Export state
  const [exportScopes, setExportScopes] = useState<ArchiveScope[]>(["memories"]);
  const [exportStart, setExportStart] = useState("");
  const [exportEnd, setExportEnd] = useState("");
  const [exporting, setExporting] = useState(false);

  // Import state
  const [importFile, setImportFile] = useState<File | null>(null);
  const [importPreview, setImportPreview] = useState<ArchivePreview | null>(null);
  const [previewError, setPreviewError] = useState("");
  const [importScopes, setImportScopes] = useState<ArchiveScope[]>([]);
  const [consentVoice, setConsentVoice] = useState(false);
  const [confirmCloud, setConfirmCloud] = useState(false);
  const [importing, setImporting] = useState(false);
  const [importResult, setImportResult] = useState<ArchiveImportResult | null>(null);

  // Backups & Trash state
  const [backups, setBackups] = useState<BackupItem[]>([]);
  const [loadingRecovery, setLoadingRecovery] = useState(false);
  const [creatingBackup, setCreatingBackup] = useState(false);
  const [downloadingName, setDownloadingName] = useState<string | null>(null);
  const [trashItems, setTrashItems] = useState<TrashItem[]>([]);
  const [trashTotal, setTrashTotal] = useState(0);
  const [trashHasMore, setTrashHasMore] = useState(false);
  const [loadingMoreTrash, setLoadingMoreTrash] = useState(false);
  const [busyTrashId, setBusyTrashId] = useState<number | null>(null);

  // Doctor state
  const [doctorReport, setDoctorReport] = useState<DoctorReport | null>(null);
  const [runningDoctor, setRunningDoctor] = useState(false);
  const [doctorError, setDoctorError] = useState("");

  const loadData = useCallback(async () => {
    setLoading(true);
    setLoadingUpdateInfo(true);
    const autostartRequest = apiGet<AutostartStatus>("/api/admin/autostart", AbortSignal.timeout(8_000))
      .then(setAutostart)
      .catch(() => {});
    const healthRequest = apiGet<HealthResponse>("/api/admin/health?limit=1", AbortSignal.timeout(8_000))
      .then(setHealthInfo)
      .catch(() => {});
    const updateRequest = apiGet<UpdateStatusResponse>("/api/admin/update", AbortSignal.timeout(8_000))
      .then((upd) => {
        setUpdateInfo(upd);
        setUpdateCheckEnabled(upd.settings.check_enabled);
        setUpdateMirror(upd.settings.mirror || "");
      })
      .catch(() => setUpdateInfo(null))
      .finally(() => setLoadingUpdateInfo(false));
    try {
      const s = await apiGet<SettingsResponse>("/api/admin/settings", AbortSignal.timeout(8_000));
      const prevSettings = settingsRef.current;
      setSettings(s);
      if (!generalDirtyRef.current || !prevSettings) {
        setIntervalMin(String(s.general.summarize_interval_minutes));
        setAudioHours(String(s.general.audio_hours));
        setTimezone(s.general.timezone || "");
        generalDirtyRef.current = false;
        setOverlap("");
        setGeneralConflict(false);
      } else {
        const rebased = rebaseGeneralDraft(prevSettings.general, generalDraftRef.current, s.general);
        setIntervalMin(rebased.draft.intervalMin);
        setAudioHours(rebased.draft.audioHours);
        setTimezone(rebased.draft.timezone);
        generalDirtyRef.current = rebased.hasChanges;
        if (rebased.conflicts.length > 0) {
          setOverlap(rebased.conflicts.join(", "));
          setGeneralConflict(true);
        } else if (!rebased.hasChanges) {
          setOverlap("");
          setGeneralConflict(false);
        }
      }
      setLoadFailed(false);
    } catch {
      setLoadFailed(true);
    } finally {
      setLoading(false);
    }
    await Promise.all([autostartRequest, healthRequest, updateRequest]);
  }, []);

  useEffect(() => {
    void loadData();
  }, [loadData]);

  const livePrepState = (live.status as (StatusResponse & { health?: HealthResponse }) | null)?.health?.preparation?.state;
  const prepState = livePrepState !== undefined ? livePrepState : (healthInfo?.preparation?.state ?? "");
  const isPreparingComponents = PREP_ACTIVE_STATES.has(prepState);

  const staleCheck = !!updateInfo?.checked_at && Date.now() - Date.parse(updateInfo.checked_at) > 6 * 3600_000;
  const updateState = updateInfo?.apply.state;
  const currentVersion = updateInfo?.current_version;
  const operation = updateInfo?.operation;
  useEffect(() => {
    if (!applyingUpdate && !cancelRequestedRef.current && currentVersion && (updateState === "running" || updateState === "restarting")) {
      setApplyingUpdate(true);
      setUpdateAttempt({ operationId: operation?.operation_id, targetVersion: operation?.target, kind: operation?.kind });
    }
  }, [applyingUpdate, currentVersion, updateState, operation]);

  const refreshLiveNow = live.refreshNow;

  useEffect(() => {
    if (!updateAttempt || !viewActive) return;
    let timer: number;
    let controller: AbortController | undefined;
    let disposed = false;
    let restartStartedAt: number | undefined;

    const finish = () => {
      setUpdateAttempt(null);
      setUpdateWait(null);
      setApplyingUpdate(false);
      cancelRequestedRef.current = false;
      setCancelRequested(false);
    };

    const schedule = (waiting = false) => {
      const delay = waiting ? UPDATE_RESTART_POLL_MS : UPDATE_PROGRESS_POLL_MS;
      if (waiting) {
        const now = Date.now();
        restartStartedAt ??= now;
        setUpdateWait({ startedAt: restartStartedAt, nextCheckAt: now + delay });
      } else {
        restartStartedAt = undefined;
        setUpdateWait(null);
      }
      timer = window.setTimeout(() => void poll(), delay);
    };

    const poll = async () => {
      controller = new AbortController();
      const requestTimeout = window.setTimeout(() => controller?.abort(), UPDATE_RESTART_POLL_MS);
      try {
        const [nextStatus, next] = await Promise.all([
          apiGet<StatusResponse>("/api/status", controller.signal),
          apiGet<UpdateStatusResponse>("/api/admin/update", controller.signal),
        ]);
        if (disposed) return;
        if (!next.current_version || !next.apply || !nextStatus.serve?.running) {
          schedule(true);
          return;
        }
        setUpdateInfo(next);
        const result = updateResult(updateAttempt, next, nextStatus.serve.version);
        if (next.apply.state === "running" || next.apply.state === "restarting") {
          schedule(next.apply.state === "restarting");
        } else if (next.apply.state === "error") {
          finish();
          setUpdateOutcomeError(next.apply.message ? tb(next.apply.message) : t("更新失败，请检查日志或回退版本。"));
        } else if (next.apply.state === "idle" && cancelRequestedRef.current && !next.last_diff) {
          finish();
          if (next.apply.message) toast(tb(next.apply.message));
        } else if (next.apply.state === "idle" && result === "hot") {
          finish();
          toast(next.apply.message || t("已完成增量热更新（无需重启）"));
          void refreshLiveNow();
          if (next.last_diff?.categories?.includes("web")) {
            window.location.reload();
          }
        } else if (result === "restarted") {
          window.location.reload();
        } else {
          finish();
          void refreshLiveNow();
          const message = t("未能核实本次更新或回退。当前版本 v{0}，目标版本 v{1}。请检查更新记录。", nextStatus.serve.version, updateAttempt.targetVersion || "?");
          setUpdateOutcomeError(message);
          toast(message, true);
        }
      } catch {
        if (!disposed) schedule(true);
      } finally {
        window.clearTimeout(requestTimeout);
      }
    };

    // A first request right away also covers updates already underway when this page opens.
    void poll();
    return () => {
      disposed = true;
      window.clearTimeout(timer);
      controller?.abort();
    };
  }, [updateAttempt, viewActive, refreshLiveNow, t, tb, toast]);

  const handleCheckUpdate = async () => {
    setCheckingUpdate(true);
    setUpdateOutcomeError("");
    try {
      const [res, hl] = await Promise.all([
        apiPost<UpdateStatusResponse>("/api/admin/update/check", {}),
        apiGet<HealthResponse>("/api/admin/health?limit=1").catch(() => null),
      ]);
      if (hl) setHealthInfo(hl);
      setUpdateInfo(res);
      if (!updateInfo) {
        setUpdateCheckEnabled(res.settings.check_enabled);
        setUpdateMirror(res.settings.mirror || "");
      }
      if (res.check_error) {
        toast(tb(res.check_error), true);
      } else if (res.available && res.latest_version) {
        toast(t("发现正式新版本 v{0}", res.latest_version));
      } else if (res.rules_update?.available) {
        toast(t("发现云端规则更新（可免重启一键同步）"));
      } else {
        toast(t("当前已是最新正式版本"));
      }
      await live.refreshNow();
    } catch (err) {
      setUpdateInfo(null);
      showError(err);
    } finally {
      setCheckingUpdate(false);
    }
  };

  const handleSyncCloudRules = async () => {
    if (!isOwner) return;
    setSyncingRules(true);
    try {
      const res = await apiPost<{ ok: boolean; updated: string[]; update?: UpdateStatusResponse | null }>(
        "/api/admin/update/rules",
        {},
      );
      if (res.update) {
        setUpdateInfo(res.update);
      }
      toast(t("云端规则已同步（免重启生效，自定义规则已保留）"));
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setSyncingRules(false);
    }
  };

  const handleApplyUpdate = async (scope: "all" | "core" | "rules" = "all") => {
    if (!isOwner || isPreparingComponents || !updateInfo?.latest_version || updateInfo.check_error) return;
    const previousId = updateInfo.operation?.operation_id;
    const targetVersion = updateInfo.latest_version;
    const title =
      scope === "rules"
        ? t("仅热更新 Skill 到 v{0}", targetVersion)
        : scope === "core"
          ? t("仅更新核心代码到 v{0}", targetVersion)
          : t("一键增量更新到 v{0}", targetVersion);
    const message =
      scope === "rules"
        ? t("仅更新 Skill 文件，无需重启。整理规则可在「记忆整理设置」更新，MCP 指引可在「Agent 接入管理」更新。确认继续？")
        : scope === "core"
          ? t("仅比对并更新发生变更的核心代码与前端界面（跳过依赖同步），需要重启服务时将在约 {0} 秒/次检查后自动刷新。确认继续？", UPDATE_RESTART_POLL_MS / 1_000)
          : t("即将增量更新 Locket（跳过未变更文件；仅 Skill/界面变动时免重启）。如需重启，页面每 {0} 秒检查一次并自动刷新。", UPDATE_RESTART_POLL_MS / 1_000);
    const ok = await confirm({
      title,
      message,
      confirmLabel: scope === "rules" ? t("确认热更新") : t("确认增量更新"),
    });
    if (!ok) return;
    setUpdateOutcomeError("");
    cancelRequestedRef.current = false;
    setCancelRequested(false);
    setApplyingUpdate(true);
    try {
      const res = await apiPost<UpdateStatusResponse>("/api/admin/update/apply", { scope });
      setUpdateInfo(res);
      setUpdateAttempt({ operationId: res.operation?.operation_id, targetVersion, kind: scope });
    } catch (err) {
      if (err instanceof TypeError) {
        // The server may have accepted the update before the response was interrupted.
        const now = Date.now();
        setUpdateWait({ startedAt: now, nextCheckAt: now + UPDATE_RESTART_POLL_MS });
        setUpdateAttempt({ previousId, targetVersion, kind: scope });
      } else {
        setApplyingUpdate(false);
        showError(err);
      }
    }
  };

  const handleCancelUpdate = async () => {
    if (!isOwner) return;
    cancelRequestedRef.current = true;
    setCancelRequested(true);
    try {
      const res = await apiPost<UpdateStatusResponse>("/api/admin/update/cancel", {});
      setUpdateInfo(res);
      toast(t("已请求取消更新"));
    } catch (err) {
      cancelRequestedRef.current = false;
      setCancelRequested(false);
      showError(err);
    }
  };

  const handleRollbackUpdate = async () => {
    if (!isOwner || isPreparingComponents) return;
    const target = updateInfo?.rollback?.version || "?";
    const ok = await confirm({
      title: t("回退到上一版本"),
      message: t("将把 Locket 恢复为 v{0} 的文件（保留你的数据与配置），并按需重启服务。确认继续？", target),
      confirmLabel: t("确认回退"),
      danger: true,
    });
    if (!ok) return;
    let operationId: string | undefined;
    const targetVersion = updateInfo?.rollback?.version ?? null;
    setUpdateOutcomeError("");
    cancelRequestedRef.current = false;
    setCancelRequested(false);
    try {
      const res = await apiPost<UpdateStatusResponse>("/api/admin/update/rollback", {});
      operationId = res.operation?.operation_id;
      setUpdateInfo(res);
    } catch (err) {
      if (!(err instanceof TypeError)) {
        showError(err);
        return;
      }
      // 服务可能已接受回退并在重启，响应被打断是正常现象
    }
    const now = Date.now();
    setUpdateWait({ startedAt: now, nextCheckAt: now + UPDATE_RESTART_POLL_MS });
    setUpdateAttempt({ operationId, previousId: updateInfo?.operation?.operation_id, targetVersion, kind: "rollback" });
    setApplyingUpdate(true);
  };

  const handleSaveUpdateSettings = async () => {
    if (!isOwner) return;
    setSavingUpdateSettings(true);
    try {
      await act(
        () =>
          apiPost("/api/admin/update/settings", {
            check_enabled: updateCheckEnabled,
            mirror: updateMirror,
          }),
        t("已保存更新设置"),
      );
      await loadData();
    } finally {
      setSavingUpdateSettings(false);
    }
  };

  const [backupError, setBackupError] = useState("");
  const [trashError, setTrashError] = useState("");
  const loadRecovery = useCallback(async () => {
    setLoadingRecovery(true);
    try {
      let nextBackupErr = "";
      let nextTrashErr = "";
      const [bk, tr] = await Promise.all([
        isOwner
          ? apiGet<{ items: BackupItem[] }>("/api/admin/backups").catch(err => { nextBackupErr = te(err); return { items: [] }; })
          : Promise.resolve({ items: [] }),
        apiGet<TrashResponse>("/api/admin/trash?limit=30&offset=0").catch(err => { nextTrashErr = te(err); return ({
          items: [],
          total: 0,
          has_more: false,
        }); }),
      ]);
      setBackupError(nextBackupErr);
      setTrashError(nextTrashErr);
      setBackups(bk.items || []);
      setTrashItems(tr.items || []);
      setTrashTotal(tr.total || 0);
      setTrashHasMore(Boolean(tr.has_more));
    } finally {
      setLoadingRecovery(false);
    }
  }, [isOwner, te]);

  useEffect(() => {
    if (activeTab === "recovery") {
      void loadRecovery();
    }
  }, [activeTab, loadRecovery]);

  const handleCreateBackup = async () => {
    if (!isOwner || creatingBackup) return;
    setCreatingBackup(true);
    try {
      const res = await apiPost<{ ok: boolean; name: string; items: BackupItem[] }>(
        "/api/admin/backups/create",
        {},
      );
      setBackups(res.items || []);
      toast(t("已创建快照备份：{0}", res.name));
    } catch (err) {
      showError(err);
    } finally {
      setCreatingBackup(false);
    }
  };

  const handleDownloadBackup = async (name: string) => {
    if (!isOwner || downloadingName) return;
    setDownloadingName(name);
    try {
      const blob = await apiDownloadBlob(
        `/api/admin/backups/download?${new URLSearchParams({ name }).toString()}`,
      );
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (err) {
      showError(err);
    } finally {
      setDownloadingName(null);
    }
  };

  const handleLoadMoreTrash = async () => {
    if (loadingMoreTrash || !trashHasMore) return;
    setLoadingMoreTrash(true);
    try {
      const res = await apiGet<TrashResponse>(
        `/api/admin/trash?${new URLSearchParams({ limit: "30", offset: String(trashItems.length) })}`,
      );
      setTrashItems((prev) => [...prev, ...(res.items || [])]);
      setTrashTotal(res.total || 0);
      setTrashHasMore(Boolean(res.has_more));
    } catch (err) {
      showError(err);
    } finally {
      setLoadingMoreTrash(false);
    }
  };

  const handleRestoreTrash = async (id: number) => {
    setBusyTrashId(id);
    try {
      await apiPost("/api/admin/trash/restore", { ids: [id] });
      toast(t("已从回收站恢复"));
      await Promise.all([loadRecovery(), live.refreshNow()]);
    } catch (err) {
      showError(err);
    } finally {
      setBusyTrashId(null);
    }
  };

  const handlePurgeTrash = async (id?: number) => {
    const ok = await confirm({
      title: id === undefined ? t("清空回收站") : t("永久删除"),
      message:
        id === undefined
          ? t("永久删除回收站里的全部 {0} 条记录？不可恢复。", trashTotal)
          : t("永久删除这条回收站记录？不可恢复。"),
      confirmLabel: t("永久删除"),
      danger: true,
    });
    if (!ok) return;
    let password: string | undefined;
    if (accessSession?.password_set && id === undefined && trashTotal > 10) {
      const entered = await pwd.prompt({
        message: t("将永久删除回收站里的 {0} 条记录，超过 10 条需要再次输入控制台访问密码。", trashTotal),
        confirmLabel: t("永久删除"),
      });
      if (entered === null) return;
      password = entered;
    }
    setBusyTrashId(id ?? -1);
    try {
      await apiPost(
        "/api/admin/trash/purge",
        id === undefined ? (password ? { password } : {}) : { ids: [id] },
      );
      toast(id === undefined ? t("回收站已清空") : t("已永久删除"));
      await loadRecovery();
    } catch (err) {
      showError(err);
    } finally {
      setBusyTrashId(null);
    }
  };

  const archiveScopeLabel = (scope: ArchiveScope): string => {
    if (scope === "memories") return t("记忆与转写");
    if (scope === "voiceprints") return t("声纹样本");
    return t("系统配置");
  };

  const handleSaveGeneral = async () => {
    if (busyGeneral || !settings) return;
    const interval = parseNumber(intervalMin);
    const hours = parseNumber(audioHours);
    if (interval === null || hours === null) {
      toast(t("请输入有效的数字"), true);
      return;
    }
    const trimmedTimezone = timezone.trim();
    const payload: {
      expected_version?: string;
      summarize_interval_minutes?: number;
      audio_hours?: number;
      timezone?: string;
    } = {};
    if (settings.settings_version) {
      payload.expected_version = settings.settings_version;
    }
    if (interval !== settings.general.summarize_interval_minutes) {
      payload.summarize_interval_minutes = interval;
    }
    if (hours !== settings.general.audio_hours) {
      payload.audio_hours = hours;
    }
    if (trimmedTimezone !== (settings.general.timezone || "")) {
      payload.timezone = trimmedTimezone;
    }
    if (
      payload.summarize_interval_minutes === undefined &&
      payload.audio_hours === undefined &&
      payload.timezone === undefined
    ) {
      toast(t("没有需要保存的修改"));
      return;
    }
    if (generalConflict && overlap && !await confirm({
      title: lang === "en" ? "Overwrite concurrent edits?" : "覆盖其他会话的修改？",
      message: overlap + " · " + t("整理间隔") + " " + settings.general.summarize_interval_minutes +
        " min · " + settings.general.audio_hours + " h · " + (settings.general.timezone || t("系统默认")),
      confirmLabel: t("保存"), danger: true,
    })) return;
    if (hours < settings.general.audio_hours && !await confirm({
      title: lang === "en" ? "Shorten retention?" : "缩短录音保留期？",
      message: lang === "en" ? `Original audio older than ${hours} hours may be permanently deleted.` : `超过 ${hours} 小时的录音原件可能被永久删除。`,
      confirmLabel: t("保存"), danger: true,
    })) return;
    setBusyGeneral(true);
    try {
      const res = await apiPost<GeneralUpdateResponse>("/api/admin/general", payload);
      setGeneralResult(res);
      setGeneralConflict(false);
      setSettings((prev) =>
        prev
          ? {
              ...prev,
              general: res.desired,
              settings_version: res.settings_version,
              restart_needed: res.restart_needed ?? prev.restart_needed,
            }
          : prev,
      );
      generalDirtyRef.current = false;
      setIntervalMin(String(res.desired.summarize_interval_minutes));
      setAudioHours(String(res.desired.audio_hours));
      setTimezone(res.desired.timezone || "");
      if (!live.connected) await live.refreshNow();
      if (res.restart_needed && res.restart_needed.length > 0) {
        toast(
          t("已保存。以下项需要重启服务才会生效:") +
            res.restart_needed.map((item) => tb(item)).join(t("、")),
        );
      } else if (res.mode === "config_only") {
        toast(t("已写入配置文件，将在下次启动服务时生效"));
      } else {
        toast(t("已保存"));
      }
    } catch (err) {
      if (isVersionConflict(err)) {
        try {
          const fresh = await apiGet<SettingsResponse>("/api/admin/settings", AbortSignal.timeout(8_000));
          const base = settings.general, server = fresh.general;
          const minutes = mergeDraft(base.summarize_interval_minutes, interval, server.summarize_interval_minutes);
          const retention = mergeDraft(base.audio_hours, hours, server.audio_hours);
          const zone = mergeDraft(base.timezone || "", trimmedTimezone, server.timezone || "");
          setIntervalMin(String(minutes.value));
          setAudioHours(String(retention.value));
          setTimezone(zone.value);
          setSettings(fresh);
          setOverlap([minutes.conflict && "interval", retention.conflict && "audio", zone.conflict && "timezone"].filter(Boolean).join(", "));
        } catch {
          // 刷新配置版本失败时仍保留当前草稿并提示冲突
        }
        setGeneralConflict(true);
        toast(t("配置版本已更新，已保留你的未保存修改。请核对后重新提交。"), true);
      } else {
        showError(err);
      }
    } finally {
      setBusyGeneral(false);
    }
  };

  const handleToggleAutostart = async (enabled: boolean) => {
    if (!isOwner) return;
    await act(
      () => apiPost("/api/admin/autostart", { enabled }),
      enabled ? t("已设为登录后自动运行") : t("已取消开机自动运行"),
    );
    await loadData();
  };

  const handleRunDoctor = async () => {
    if (runningDoctor) return;
    setRunningDoctor(true);
    setDoctorError("");
    try {
      const report = await apiGet<DoctorReport>("/api/admin/doctor?probe=1");
      setDoctorReport(report);
    } catch (err) {
      setDoctorError(te(err));
      showError(err);
    } finally {
      setRunningDoctor(false);
    }
  };

  const doctorActionHash = (item: DoctorCheckItem): string | null => {
    if (item.action_hash) return item.action_hash;
    if (item.action?.startsWith("#/")) return resolveLegacyHash(item.action) ?? item.action;
    if (item.page) return resolveLegacyHash(`#/${item.page}`) ?? `#/${item.page}`;
    const key = `${item.id ?? ""} ${item.name}`.toLowerCase();
    if (key.includes("asr") || key.includes("whisper") || key.includes("sensevoice")) {
      return "#/console/models?tab=asr";
    }
    if (key.includes("search") || key.includes("embed") || key.includes("semantic")) {
      return "#/console/models?tab=media";
    }
    if (key.includes("llm") || key.includes("organizer")) {
      return "#/journal/settings";
    }
    if (key.includes("mic") || key.includes("portaudio") || key.includes("audio")) {
      return "#/console/devices?tab=capture";
    }
    if (key.includes("tailscale") || key.includes("network") || key.includes("lan") || key.includes("port")) {
      return "#/console/devices?tab=network";
    }
    if (key.includes("agent") || key.includes("mcp") || key.includes("connect")) {
      return "#/console/agents";
    }
    return null;
  };

  const handleExport = async () => {
    if (!isOwner) return;
    if (exportScopes.length === 0) {
      toast(t("请先选择迁移范围"), true);
      return;
    }
    setExporting(true);
    try {
      const blob = await archiveRequest<Blob>("export", {
        scopes: exportScopes.join(","),
        since: exportStart,
        until: exportEnd,
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `locket-${todayStr()}.json`;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 10000);
    } catch (err) {
      showError(err);
    } finally {
      setExporting(false);
    }
  };

  const selection = useRef(0);
  const handleSelectImportFile = async (file: File | null) => {
    const request = ++selection.current;
    setImportScopes([]);
    setImportFile(file);
    setImportPreview(null);
    setPreviewError("");
    setImportResult(null);
    setConsentVoice(false);
    setConfirmCloud(false);
    if (!file) return;

    try {
      const data = await archiveRequest<ArchivePreview>("import", { preview: "1" }, file);
      if (request !== selection.current) return;
      setImportPreview(data);
      const available = (data.scopes as ArchiveScope[]).filter(
        (key) => key !== "settings" || !data.settings_error,
      );
      setImportScopes(available.includes("memories") ? ["memories"] : []);
    } catch (err) {
      if (request === selection.current) setPreviewError(te(err));
    }
  };

  const handleImportSubmit = async () => {
    const request = selection.current;
    if (!isOwner || !importFile || !importPreview || importing ||
        importScopes.some(scope => !availableImportScopes.includes(scope))) return;
    if (importScopes.length === 0) {
      toast(t("请先选择迁移范围"), true);
      return;
    }
    const ok = await confirm({
      title: t("导入所选内容"),
      message: t("将所选内容合并到当前 Locket？导入的设置会替换相应配置。"),
      confirmLabel: t("导入"),
      danger: true,
    });
    if (!ok || request !== selection.current) return;

    setImporting(true);
    try {
      const res = await archiveRequest<ArchiveImportResult>(
        "import",
        {
          scopes: importScopes.join(","),
          confirm_cloud: importScopes.includes("settings") && confirmCloud ? "1" : "0",
          consent_voice: importScopes.includes("voiceprints") && consentVoice ? "1" : "0",
        },
        importFile,
      );
      setImportResult(res);
      await live.refreshNow();
      await loadData();
    } catch (err) {
      showError(err);
    } finally {
      setImporting(false);
    }
  };

  const generalSettings = settings?.general;
  const parsedInterval = parseNumber(intervalMin);
  const parsedHours = parseNumber(audioHours);
  const hasGeneralChanges = Boolean(
    generalSettings &&
      (parsedInterval !== generalSettings.summarize_interval_minutes ||
        parsedHours !== generalSettings.audio_hours ||
        timezone.trim() !== (generalSettings.timezone || "")),
  );

  useEffect(() => {
    registerDirty("system-general", hasGeneralChanges);
    return () => registerDirty("system-general", false);
  }, [hasGeneralChanges, registerDirty]);

  const lastDiscardRef = useRef(discardRevision);
  useEffect(() => {
    if (discardRevision === lastDiscardRef.current) return;
    lastDiscardRef.current = discardRevision;
    generalDirtyRef.current = false;
    setGeneralConflict(false);
    if (generalSettings) {
      setIntervalMin(String(generalSettings.summarize_interval_minutes));
      setAudioHours(String(generalSettings.audio_hours));
      setTimezone(generalSettings.timezone || "");
    }
  }, [discardRevision, generalSettings]);

  // 页签栏独立成块：加载失败时也保留，用户才能切到别的页签。
  const tabHeader = (
    <UnderlineTabs<SystemTab>
      value={activeTab}
      onChange={setTab}
      ariaLabel={t("系统与数据")}
      options={(CONSOLE_TABS.system ?? []).map((tab) => ({
        value: tab.tab as SystemTab,
        label: t(tab.label),
      }))}
    />
  );

  if (loadFailed) {
    return (
      <div className="space-y-4">
        {pwd.modal}
        {tabHeader}
        <ConsoleLoadError retry={loadData} loading={loading} />
      </div>
    );
  }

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

  const g = settings.general;
  const asrLine =
    settings.asr.provider === "local"
      ? t("本地转写，录音不离开电脑")
      : t("云端 {0}:录音会上传到这里", settings.asr.cloud.base_url);
  const llmLine = !settings.llm.enabled
    ? t("未启用")
    : settings.llm.is_local
      ? t("本地 {0}", settings.llm.base_url)
      : t("云端 {0}:转写文本、摘要和画像会发送到这里", settings.llm.base_url);

  const availableImportScopes = importPreview
    ? (importPreview.scopes as ArchiveScope[]).filter(
        (key) => key !== "settings" || !importPreview.settings_error,
      )
    : [];

  return (
    <div className="space-y-4">
      {pwd.modal}
      {tabHeader}

      {/* TAB 1: GENERAL & PRIVACY */}
      {activeTab === "general" && (
        <div className="space-y-4">
          {settings.env_overrides.length > 0 && (
            <Banner tone="warn">
              {t("以下配置被环境变量覆盖,在这里修改不会生效:")}
              {settings.env_overrides.join(t("、"))}
            </Banner>
          )}

          {isLoopbackOrigin() && effectiveSession && (
            <Card title={t("控制台访问密码")}>
              {isOwner && canSetPassword ? (
                effectiveSession.password_set ? (
                  <Badge tone="ok">{t("已开启")}</Badge>
                ) : (
                  <form className="flex flex-wrap items-end gap-2" onSubmit={(e) => {
                    e.preventDefault();
                    void enablePassword();
                  }}>
                    <label className="flex flex-col gap-1 text-xs">
                      {t("访问密码")}
                      <input className="lk-input" type="password" autoComplete="new-password" minLength={6}
                        maxLength={200} required value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
                    </label>
                    <label className="flex flex-col gap-1 text-xs">
                      {t("确认密码")}
                      <input className="lk-input" type="password" autoComplete="new-password" minLength={6}
                        maxLength={200} required value={passwordConfirmation}
                        onChange={(e) => setPasswordConfirmation(e.target.value)} />
                    </label>
                    <Button type="submit" disabled={savingPassword}>{t("开启密码认证")}</Button>
                  </form>
                )
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  <Badge tone={effectiveSession.password_set ? "ok" : "neutral"}>
                    {effectiveSession.password_set ? t("已开启") : t("未开启")}
                  </Badge>
                  <span className="text-xs text-[var(--text-muted)]">
                    {t("控制台访问密码仅限本人（owner）在电脑本地设置或修改。")}
                  </span>
                </div>
              )}
            </Card>
          )}

          <Card title={t("通用")}>
            <p className="mb-3 text-sm">{t("服务端当前值：整理间隔 {0} 分钟 · 录音保留 {1} 小时 · 时区 {2}",
              g.summarize_interval_minutes, g.audio_hours, g.timezone || t("系统默认"))}</p>
            <details className="lk-details">
              <summary>{t("高级设置 · 整理间隔、录音保留与时区")}{hasGeneralChanges && " *"}</summary>
              <div className="space-y-3">
                {generalConflict && (
                  <Banner
                    tone="warn"
                    className="text-xs"
                    actions={
                      <Button
                        size="sm"
                        disabled={busyGeneral}
                        onClick={() => {
                          generalDirtyRef.current = false;
                          setIntervalMin(String(g.summarize_interval_minutes));
                          setAudioHours(String(g.audio_hours));
                          setTimezone(g.timezone || "");
                          setGeneralConflict(false);
                        }}
                      >
                        {t("放弃草稿并使用服务端值")}
                      </Button>
                    }
                  >
                    <div className="space-y-1">
                      <div>
                        {t("配置版本已发生变化，已刷新最新配置并保留你的草稿。请核对后重新点击保存。")}
                      </div>
                      <div className="text-[var(--text-muted)]">
                        {t(
                          "服务端当前值：整理间隔 {0} 分钟 · 录音保留 {1} 小时 · 时区 {2}",
                          g.summarize_interval_minutes,
                          g.audio_hours,
                          g.timezone || t("系统默认"),
                        )}
                      </div>
                    </div>
                  </Banner>
                )}

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                  <label className="flex flex-col justify-between gap-1.5">
                    <span className="text-xs font-medium text-[var(--text-muted)]">
                      {t("整理间隔(分钟)")}
                    </span>
                    <input
                      type="number"
                      min={1}
                      max={1440}
                      disabled={busyGeneral}
                      className="lk-input w-full text-sm tabular-nums"
                      value={intervalMin}
                      onChange={(e) => {
                        generalDirtyRef.current = true;
                        setIntervalMin(e.target.value);
                      }}
                    />
                  </label>

                  <label className="flex flex-col justify-between gap-1.5">
                    <span className="text-xs font-medium text-[var(--text-muted)]">
                      {t("录音保留时长（小时，默认 24）")}
                    </span>
                    <input
                      type="number"
                      min={1}
                      max={8760}
                      disabled={busyGeneral}
                      className="lk-input w-full text-sm tabular-nums"
                      value={audioHours}
                      onChange={(e) => {
                        generalDirtyRef.current = true;
                        setAudioHours(e.target.value);
                      }}
                    />
                  </label>

                  <label className="flex flex-col justify-between gap-1.5">
                    <span className="text-xs font-medium text-[var(--text-muted)]">{t("时区")}</span>
                    <input
                      type="text"
                      disabled={busyGeneral}
                      className="lk-input w-full text-sm"
                      placeholder={t("留空使用系统时区,如 Asia/Shanghai")}
                      value={timezone}
                      onChange={(e) => {
                        generalDirtyRef.current = true;
                        setTimezone(e.target.value);
                      }}
                    />
                  </label>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button variant="primary" disabled={busyGeneral || !hasGeneralChanges} onClick={handleSaveGeneral}>
                    {t("保存")}
                  </Button>
                  {hasGeneralChanges && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busyGeneral}
                      onClick={() => {
                        generalDirtyRef.current = false;
                        setIntervalMin(String(g.summarize_interval_minutes));
                        setAudioHours(String(g.audio_hours));
                        setTimezone(g.timezone || "");
                        setGeneralConflict(false);
                      }}
                    >
                      {t("放弃修改")}
                    </Button>
                  )}
                </div>

                {generalResult && (
                  <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 text-xs">
                    <div className="flex flex-wrap items-center gap-2">
                      <Badge tone={generalResult.mode === "config_only" ? "warn" : "ok"}>
                        {generalResult.mode === "config_only" ? t("仅配置模式") : t("运行中热应用")}
                      </Badge>
                      <span className="text-[var(--text-muted)]">
                        {t("配置版本：{0}", generalResult.settings_version)}
                      </span>
                    </div>
                    <div className="text-[var(--text-primary)]">
                      {t(
                        "目标配置：整理间隔 {0} 分钟 · 录音保留 {1} 小时 · 时区 {2}",
                        generalResult.desired.summarize_interval_minutes,
                        generalResult.desired.audio_hours,
                        generalResult.desired.timezone || t("系统默认"),
                      )}
                    </div>
                    {generalResult.effective ? (
                      <div className="text-[var(--text-muted)]">
                        {t(
                          "当前生效：整理间隔 {0} 分钟 · 录音保留 {1} 小时 · 时区 {2}",
                          generalResult.effective.summarize_interval_minutes,
                          generalResult.effective.audio_hours,
                          generalResult.effective.timezone || t("系统默认"),
                        )}
                      </div>
                    ) : (
                      <div className="text-[var(--warn-fg)]">
                        {t("当前生效：未连接运行中服务（config_only），配置已写入文件，将在下次启动服务时生效。")}
                      </div>
                    )}
                    {generalResult.restart_needed && generalResult.restart_needed.length > 0 && (
                      <Banner
                        tone="warn"
                        className="text-xs"
                        actions={
                          isOwner ? (
                            <Button size="sm" variant="primary" onClick={() => void onRestart("reload")}>
                              {t("重载服务")}
                            </Button>
                          ) : undefined
                        }
                      >
                        {t("以下修改需要重启服务才会生效:")}
                        {generalResult.restart_needed.map((item) => tb(item)).join(t("、"))}
                      </Banner>
                    )}
                  </div>
                )}
              </div>
            </details>
          </Card>

          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Shield className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("数据去哪里")}</span>
              </span>
            }
          >
            <div className="space-y-3">
              <div className="table-wrap">
                <table>
                  <tbody>
                    <tr>
                      <th className="w-36">{t("语音识别")}</th>
                      <td>
                        <Badge tone={settings.asr.provider === "local" ? "local" : "cloud"}>
                          {settings.asr.provider === "local" ? t("本地") : t("云端")}
                        </Badge>{" "}
                        <span className="text-sm">{asrLine}</span>
                      </td>
                    </tr>
                    <tr>
                      <th>{t("记忆整理")}</th>
                      <td>
                        <Badge
                          tone={
                            !settings.llm.enabled
                              ? "warn"
                              : settings.llm.is_local
                                ? "local"
                                : "cloud"
                          }
                        >
                          {!settings.llm.enabled
                            ? t("未启用")
                            : settings.llm.is_local
                              ? t("本地")
                              : t("云端")}
                        </Badge>{" "}
                        <span className="text-sm">{llmLine}</span>
                      </td>
                    </tr>
                    <tr>
                      <th>{t("语音合成")}</th>
                      <td>
                        <Badge tone={settings.tts.provider === "local" ? "local" : "cloud"}>
                          {settings.tts.provider === "local" ? t("本地") : t("云端")}
                        </Badge>{" "}
                        <span className="text-sm">
                          {settings.tts.provider === "local"
                            ? t("本地")
                            : t("云端 {0}", settings.tts.cloud_host)}
                        </span>
                      </td>
                    </tr>
                    <tr>
                      <th>{t("声纹")}</th>
                      <td className="text-sm">
                        {settings.speaker.enrolled ? t("已录入,只存本机") : t("未录入")}
                      </td>
                    </tr>
                    <tr>
                      <th>{t("数据目录")}</th>
                      <td className="font-mono text-xs break-all">{g.data_dir}</td>
                    </tr>
                    <tr>
                      <th>{t("配置文件")}</th>
                      <td className="font-mono text-xs break-all">{g.config_path}</td>
                    </tr>
                  </tbody>
                </table>
              </div>

              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("录音原件按设定时长自动删除，标记保存的录音除外。转写和摘要会继续保留。")}
              </p>
            </div>
          </Card>

          {autostart && autostart.supported && (
            <Card
              title={
                <span className="flex items-center gap-1.5">
                  <HardDrive className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                  <span>{t("开机自动运行")}</span>
                </span>
              }
              subtitle={t(
                "登录电脑后 Locket 在后台自动运行,不用一直开着终端;异常退出时自动重启。",
              )}
            >
              <div className="space-y-3">
                <Switch
                  checked={autostart.installed}
                  disabled={!isOwner}
                  onChange={handleToggleAutostart}
                  label={t("登录后自动运行 Locket")}
                />

                {!isOwner && (
                  <p className="m-0 text-xs text-[var(--text-muted)]">
                    {t("开机自动运行仅限本人（owner）修改。")}
                  </p>
                )}

                {autostart.installed && (
                  <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
                    {autostart.running
                      ? t("现在正在后台运行。")
                      : t(
                          "下次登录时生效。要现在就切换到后台运行:在运行 Locket 的终端按 Ctrl+C 停止,然后运行 uv run locket service start。",
                        )}
                  </p>
                )}

                {autostart.installed && autostart.log_file && (
                  <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
                    <dt className="text-[var(--text-muted)]">{t("日志")}</dt>
                    <dd className="m-0 font-mono break-all">{autostart.log_file}</dd>
                  </dl>
                )}
              </div>
            </Card>
          )}

        </div>
      )}

      {activeTab === "maintenance" && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Stethoscope className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                <span>{t("运行环境体检")}</span>
              </span>
            }
            subtitle={t("按需检测端口服务、存储持久化、麦克风、本地模型、大模型连通性及 Agent 接入状态（仅在点击时执行，无后台探针）。")}
            actions={
              <Button
                size="sm"
                variant="primary"
                disabled={runningDoctor}
                onClick={() => void handleRunDoctor()}
              >
                {runningDoctor ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <Stethoscope className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{doctorReport ? t("重新体检") : t("开始体检")}</span>
              </Button>
            }
          >
            {doctorError && <Banner tone="bad">{doctorError}</Banner>}
            {!doctorReport && !doctorError && (
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {t("点击右上角「开始体检」即时诊断当前运行环境与各项模块配置。")}
              </p>
            )}
            {doctorReport && (
              <div className="space-y-2.5">
                {(doctorReport.checks ?? []).map((item, idx) => {
                  const st = (item.status || "").toLowerCase();
                  const tone =
                    st === "ok" || st === "pass"
                      ? "ok"
                      : st === "warn" || st === "warning"
                        ? "warn"
                        : st === "fail" || st === "error"
                          ? "bad"
                          : "neutral";
                  const statusLabel =
                    tone === "ok"
                      ? t("正常")
                      : tone === "warn"
                        ? t("注意")
                        : tone === "bad"
                          ? t("异常")
                          : t("跳过");
                  const hash = doctorActionHash(item);
                  const detailText = item.detail || item.message || "";
                  return (
                    <div
                      key={item.id || `${item.name}-${idx}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3.5 py-2.5 text-sm"
                    >
                      <div className="min-w-0 flex-1 space-y-0.5">
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge tone={tone}>{statusLabel}</Badge>
                          <span className="font-medium text-[var(--text-primary)]">
                            {tb(item.label || item.name)}
                          </span>
                        </div>
                        {detailText && (
                          <p className="m-0 text-xs text-[var(--text-muted)]">{tb(detailText)}</p>
                        )}
                        {item.hint && (
                          <p className="m-0 text-xs text-[var(--accent-fg)]">{tb(item.hint)}</p>
                        )}
                      </div>
                      {hash && (
                        <Button size="sm" variant="ghost" onClick={() => navigateTo(hash)}>
                          <span>{t("前往检查")}</span>
                          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </Button>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </Card>

          {!updateInfo && (
            <Card title={t("版本与在线更新")} actions={
              <Button size="sm" disabled={checkingUpdate || loadingUpdateInfo} onClick={handleCheckUpdate}>
                {t("检查更新")}
              </Button>
            }>
              <p className="m-0 text-sm text-[var(--text-muted)]">
                {loadingUpdateInfo ? t("正在读取更新状态…") : t("暂时无法读取更新状态。请点击检查更新重试。")}
              </p>
            </Card>
          )}
          {updateInfo && (
            <Card
              title={
                <span className="flex items-center gap-1.5">
                  <ArrowUpCircle className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                  <span>{t("版本与在线更新")}</span>
                </span>
              }
              subtitle={t(
                "仅从 GitHub 官方正式发行版检测（跳过预发布），自动更新会保留 data/、locket.toml、.env 与本地模型。",
              )}
              actions={
                <Button size="sm" disabled={checkingUpdate || applyingUpdate || loadingUpdateInfo} onClick={handleCheckUpdate}>
                  {checkingUpdate ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  )}
                  <span>{t("检查更新")}</span>
                </Button>
              }
            >
              <div className="space-y-3">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="text-[var(--text-muted)]">{t("当前版本：")}</span>
                  <span className="font-mono font-semibold">v{updateInfo.current_version}</span>
                  {staleCheck || updateInfo.check_error || !updateInfo.checked_at || !updateInfo.latest_version ? (
                    <Badge tone="warn">{staleCheck ? (lang === "en" ? "Check expired" : "检查结果已过期") : (lang === "en" ? "Latest version unknown" : "最新版本未知")}</Badge>
                  ) : updateInfo.available ? (
                    <Badge tone="accent">{t("发现新版本 v{0}", updateInfo.latest_version)}</Badge>
                  ) : (
                    <Badge tone="ok">{t("已是最新")}</Badge>
                  )}
                  {updateInfo.attempted_at && <span className="text-xs">{lang === "en" ? "Last attempt" : "最近尝试"} · {fmtTime(updateInfo.attempted_at, lang)}</span>}
                  {updateInfo.checked_at && (
                    <span className="text-xs text-[var(--text-muted)]">
                      {(lang === "en" ? "Last success" : "最后成功") + " · " + fmtTime(updateInfo.checked_at, lang)}
                    </span>
                  )}
                </div>

                {!isOwner && (
                  <Banner tone="info" className="text-xs">
                    {t("在线更新、回退与更新设置仅限本人（owner）操作。你当前可查看版本信息并检查更新。")}
                  </Banner>
                )}

                {isPreparingComponents && (
                  <Banner tone="warn" className="text-xs">
                    {t("后台正在准备组件，完成前暂不能执行在线更新或回退。")}
                  </Banner>
                )}

                {updateOutcomeError && (
                  <Banner tone="bad" className="text-xs">
                    {updateOutcomeError}
                  </Banner>
                )}

                {applyingUpdate && <UpdateWaitBanner updateWait={updateWait} />}

                {updateInfo.check_error && (
                  <Banner tone="warn" className="text-xs">
                    {tb(updateInfo.check_error)}
                  </Banner>
                )}

                {updateInfo.apply.state !== "idle" && updateInfo.apply.message && (
                  <Banner
                    tone={updateInfo.apply.state === "error" ? "bad" : "info"}
                    className="text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>{updateInfo.apply.message}</span>
                      {updateInfo.apply.total_bytes > 0 && updateInfo.apply.state === "running" && (
                        <span className="font-mono tabular-nums">
                          {Math.round((updateInfo.apply.downloaded_bytes / updateInfo.apply.total_bytes) * 100)}%
                        </span>
                      )}
                      {(updateInfo.apply.cancellable ?? updateInfo.apply.state === "running") && (
                        <Button size="sm" disabled={!isOwner || cancelRequested} onClick={() => void handleCancelUpdate()}>
                          <span>{t("取消更新")}</span>
                        </Button>
                      )}
                    </div>
                  </Banner>
                )}

                {!staleCheck && !updateInfo.check_error && updateInfo.available && updateInfo.latest_version && (
                  <div className="space-y-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3">
                    {updateInfo.release_notes && (
                      <details className="lk-details">
                        <summary>
                          {t("查看 v{0} 更新说明", updateInfo.latest_version)}
                        </summary>
                        <pre className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap rounded border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-2.5 font-sans text-xs text-[var(--text-primary)]">
                          {updateInfo.release_notes}
                        </pre>
                      </details>
                    )}

                    {updateInfo.change_summary && updateInfo.change_summary.total_changed > 0 && (
                      <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                        <Badge tone={updateInfo.change_summary.rules_only ? "ok" : "accent"}>
                          {updateInfo.change_summary.rules_only
                            ? t("仅 Skill/界面变更（免重启）")
                            : t("增量预览：仅 {0} 个文件变更", updateInfo.change_summary.total_changed)}
                        </Badge>
                        {!updateInfo.change_summary.deps_changed && (
                          <span>{t("无需重装依赖")}</span>
                        )}
                      </div>
                    )}

                    <div className="flex flex-wrap items-center gap-2">
                      {updateInfo.can_auto_update ? (
                        <>
                          <Button
                            variant="primary"
                            disabled={
                              !isOwner ||
                              isPreparingComponents ||
                              applyingUpdate ||
                              updateInfo.apply.state === "running" ||
                              updateInfo.apply.state === "restarting"
                            }
                            onClick={() => void handleApplyUpdate("all")}
                          >
                            {applyingUpdate || updateInfo.apply.state === "running" ? (
                              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                            ) : (
                              <Download className="h-3.5 w-3.5" aria-hidden="true" />
                            )}
                            <span>{t("一键增量更新到 v{0}", updateInfo.latest_version)}</span>
                          </Button>
                          <Button
                            size="sm"
                            disabled={
                              !isOwner ||
                              isPreparingComponents ||
                              applyingUpdate ||
                              updateInfo.apply.state === "running" ||
                              updateInfo.apply.state === "restarting"
                            }
                            onClick={() => void handleApplyUpdate("core")}
                          >
                            <span>{t("仅更新核心代码")}</span>
                          </Button>
                          <Button
                            size="sm"
                            disabled={
                              !isOwner ||
                              isPreparingComponents ||
                              applyingUpdate ||
                              updateInfo.apply.state === "running" ||
                              updateInfo.apply.state === "restarting"
                            }
                            onClick={() => void handleApplyUpdate("rules")}
                          >
                            <span>{t("仅热更新 Skill（免重启）")}</span>
                          </Button>
                        </>
                      ) : updateInfo.in_container ? (
                        <div className="w-full space-y-2">
                          <CopyBox
                            text="docker compose pull && docker compose up -d"
                            label={t("Docker 容器部署请使用以下升级命令：")}
                          />
                        </div>
                      ) : (
                        updateInfo.auto_update_reason && (
                          <span className="text-xs text-[var(--text-muted)]">
                            {tb(updateInfo.auto_update_reason)}
                          </span>
                        )
                      )}

                      {updateInfo.release_url && (
                        <a
                          href={updateInfo.release_url}
                          target="_blank"
                          rel="noopener"
                          className="lk-btn px-3 py-1.5 text-xs no-underline"
                        >
                          <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("GitHub Release 页面")}</span>
                        </a>
                      )}
                    </div>
                  </div>
                )}

                {updateInfo.rules_update && (
                  <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/25 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="font-semibold text-[var(--text-primary)]">{t("云端规则更新（免重启）")}</span>
                        {updateInfo.rules_update.error ? (
                          <Badge tone="warn">{t("规则检查失败")}</Badge>
                        ) : updateInfo.rules_update.available ? (
                          <Badge tone="accent">{t("发现云端规则更新")}</Badge>
                        ) : (
                          <Badge tone="ok">{t("规则已是最新")}</Badge>
                        )}
                      </div>
                      <Button
                        size="sm"
                        variant={updateInfo.rules_update.available ? "primary" : "default"}
                        disabled={!isOwner || syncingRules || checkingUpdate || applyingUpdate}
                        onClick={() => void handleSyncCloudRules()}
                      >
                        {syncingRules ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                        ) : (
                          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                        )}
                        <span>{t("一键同步云端规则（免重启）")}</span>
                      </Button>
                    </div>
                    <div className="flex flex-wrap gap-2 text-xs text-[var(--text-muted)]">
                      {([
                        ["mcp", t("MCP 同步与交接规则")],
                        ["context", t("上下文整理规则")],
                        ["memory", t("记忆整理规则")],
                      ] as const).map(([key, label]) => {
                        const item = updateInfo.rules_update?.items?.[key];
                        if (!item) return null;
                        const verText = item.available && item.latest
                          ? `${item.current.slice(0, 8)} → ${item.latest.slice(0, 8)}`
                          : item.error
                            ? t("检查失败")
                            : item.current.slice(0, 8);
                        return (
                          <Badge key={key} tone={item.available ? "accent" : item.error ? "warn" : "neutral"}>
                            <span>{label} · </span>
                            <span className="font-mono">{verText}</span>
                          </Badge>
                        );
                      })}
                    </div>
                    <p className="m-0 text-xs text-[var(--text-muted)]">
                      {t("同步仅更新仓库默认模板，会保留你的自定义规则覆盖，无需重启服务。")}
                    </p>
                  </div>
                )}

                {updateInfo.rollback?.available && updateInfo.apply.state !== "running" && (
                  <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-hairline)] pt-3">
                    <Button
                      size="sm"
                      disabled={!isOwner || isPreparingComponents || applyingUpdate}
                      onClick={() => void handleRollbackUpdate()}
                    >
                      <span>{t("回退到上一版本 v{0}", updateInfo.rollback.version || "?")}</span>
                    </Button>
                    <span className="text-xs text-[var(--text-muted)]">
                      {t("把文件恢复到上次更新前，保留你的数据与配置。")}
                    </span>
                  </div>
                )}

                <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                  <Switch
                    checked={updateCheckEnabled}
                    disabled={!isOwner}
                    onChange={setUpdateCheckEnabled}
                    label={t("自动检查 GitHub 正式版更新（仅发公开只读请求，不上传任何个人或设备数据）")}
                  />

                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="url"
                      disabled={!isOwner}
                      className="lk-input min-w-64 flex-1 text-xs"
                      placeholder={t("GitHub 下载镜像前缀（可选，如 https://gh-proxy.com）")}
                      value={updateMirror}
                      onChange={(e) => setUpdateMirror(e.target.value)}
                    />
                    <Button size="sm" disabled={!isOwner || savingUpdateSettings} onClick={handleSaveUpdateSettings}>
                      {savingUpdateSettings ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                      ) : (
                        <span>{t("保存更新设置")}</span>
                      )}
                    </Button>
                  </div>
                </div>
              </div>
            </Card>
          )}

          {isOwner && autostart?.windows_install && (
            <Card title={t("卸载 Windows 后端")}>
              <p className="text-sm break-all">Locket Server ({autostart.windows_install})</p>
              <p className="my-3 text-sm">
                {t("先备份并退出录音客户端，关闭前台服务和 MCP。到服务器的「已安装的应用」中核对目录并卸载 Locket Server。保留数据、配置和模型。录音客户端可单独卸载。")}
              </p>
              {isLoopbackOrigin() && /Windows/i.test(navigator.userAgent) && (
                <a className="text-sm underline" href="ms-settings:appsfeatures">{t("打开已安装的应用")}</a>
              )}
            </Card>
          )}

          <Card
            title={
              <span className="flex items-center gap-1.5">
                <RefreshCw className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("服务运行与重启")}</span>
              </span>
            }
            subtitle={t("配置改动通常无需重启，或仅需「重载服务」；更新了后端代码时请用「完整重启进程」。")}
          >
            <div className="space-y-3">
              {live.status?.serve && (
                <dl className="grid grid-cols-[auto_1fr] gap-x-6 gap-y-1.5 text-xs">
                  <dt className="text-[var(--text-muted)]">{t("版本")}</dt>
                  <dd className="m-0 min-w-0 break-all font-mono">
                    v{live.status.serve.version}
                    {live.status.serve.git_commit ? ` (${live.status.serve.git_commit})` : ""}
                  </dd>
                  {live.status.serve.pid && (
                    <>
                      <dt className="text-[var(--text-muted)]">{t("进程 PID")}</dt>
                      <dd className="m-0 font-mono">{live.status.serve.pid}</dd>
                    </>
                  )}
                </dl>
              )}
              <div className="flex flex-wrap items-center gap-2">
                <Button size="sm" variant="primary" disabled={!isOwner} onClick={() => void onRestart("reload")}>
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("重载服务（应用配置）")}</span>
                </Button>
                <Button size="sm" variant="danger" disabled={!isOwner} onClick={() => void onRestart("process")}>
                  <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("完整重启进程")}</span>
                </Button>
              </div>
              {!isOwner && (
                <p className="m-0 text-xs text-[var(--text-muted)]">
                  {t("服务重载与重启仅限本人（owner）操作。")}
                </p>
              )}
            </div>
          </Card>
        </div>
      )}

      {/* TAB 2: TRANSFER (IMPORT & EXPORT) */}
      {activeTab === "transfer" && (
        <div className="space-y-4">
          <p className="m-0 text-sm text-[var(--text-muted)]">
            {t("迁移档案可在 Windows、macOS 和 Linux 间使用。档案可能包含私密内容，请妥善保管。")}
          </p>

          {!isOwner && (
            <Banner tone="info" className="text-xs">
              {t("导入与导出迁移档案仅限本人（owner）操作。")}
            </Banner>
          )}

          <Card title={t("导出")}>
            <div className="space-y-4">
              <div className="space-y-1">
                {ALL_ARCHIVE_SCOPES.map((scope) => (
                  <CheckboxRow
                    key={scope}
                    checked={exportScopes.includes(scope)}
                    disabled={!isOwner}
                    onChange={(checked) =>
                      setExportScopes((prev) =>
                        checked
                          ? prev.includes(scope)
                            ? prev
                            : [...prev, scope]
                          : prev.filter((item) => item !== scope),
                      )
                    }
                    label={archiveScopeLabel(scope)}
                  />
                ))}
              </div>

              <details className="lk-details">
                <summary>
                  <span>{t("按日期导出记忆")}</span>
                </summary>
                <div className="grid grid-cols-1 gap-3 border-t border-[var(--border-hairline)] p-3.5 sm:grid-cols-2">
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-[var(--text-muted)]">
                      {t("开始日期")}
                    </span>
                    <input
                      type="date"
                      disabled={!isOwner}
                      className="lk-input w-full text-sm"
                      value={exportStart}
                      onChange={(e) => setExportStart(e.target.value)}
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-xs font-medium text-[var(--text-muted)]">
                      {t("结束日期（不含）")}
                    </span>
                    <input
                      type="date"
                      disabled={!isOwner}
                      className="lk-input w-full text-sm"
                      value={exportEnd}
                      onChange={(e) => setExportEnd(e.target.value)}
                    />
                  </label>
                </div>
              </details>

              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("包含选中的内容。原始音频、模型文件、API 密钥和令牌需在目标机器上单独处理。")}
              </p>

              <div>
                <Button variant="primary" disabled={!isOwner || exporting} onClick={handleExport}>
                  <Download className="h-4 w-4" aria-hidden="true" />
                  <span>{t("导出所选内容")}</span>
                </Button>
              </div>
            </div>
          </Card>

          <Card title={t("导入")}>
            <div className="space-y-4">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("选择 Locket 档案")}
                </span>
                <input
                  type="file"
                  accept=".json,application/json"
                  disabled={!isOwner || importing}
                  className="block text-sm"
                  onChange={(e) => void handleSelectImportFile(e.target.files?.[0] ?? null)}
                />
              </label>

              {previewError && <Banner tone="bad">{previewError}</Banner>}

              {importPreview && (
                <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-4">
                  <p className="m-0 text-sm text-[var(--text-muted)] tabular-nums">
                    {t(
                      "档案中有 {0} 条记忆、{1} 句转写、{2} 份声纹。",
                      importPreview.memories,
                      importPreview.segments,
                      importPreview.voiceprints,
                    )}
                  </p>

                  <div className="space-y-1">
                    {availableImportScopes.map((scope) => (
                      <CheckboxRow
                        key={scope}
                        checked={importScopes.includes(scope)}
                        disabled={!isOwner}
                        onChange={(checked) => {
                          selection.current++;
                          setConsentVoice(false);
                          setConfirmCloud(false);
                          setImportScopes((prev) =>
                            checked
                              ? prev.includes(scope)
                                ? prev
                                : [...prev, scope]
                              : prev.filter((item) => item !== scope),
                          ); }
                        }
                        label={archiveScopeLabel(scope)}
                      />
                    ))}
                  </div>

                  {importPreview.settings.length > 0 && (
                    <details className="lk-details">
                      <summary>
                        <span>{t("查看将修改的设置")}</span>
                      </summary>
                      <ul className="m-0 border-t border-[var(--border-hairline)] px-6 py-2 text-xs space-y-1">
                        {importPreview.settings.map((key) => (
                          <li key={key} className="font-mono">
                            {key}
                            {importPreview.endpoints[key]
                              ? ` · ${importPreview.endpoints[key]}`
                              : ""}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}

                  {importPreview.settings_error && (
                    <Banner tone="warn">{importPreview.settings_error}</Banner>
                  )}

                  {importScopes.includes("voiceprints") && (
                    <CheckboxRow
                      checked={consentVoice}
                      disabled={!isOwner}
                      onChange={v => { selection.current++; setConsentVoice(v); }}
                      label={t("如包含他人声纹，我已获得对方同意。")}
                    />
                  )}

                  {importScopes.includes("settings") && importPreview.cloud.length > 0 && (
                    <CheckboxRow
                      checked={confirmCloud}
                      disabled={!isOwner}
                      onChange={v => { selection.current++; setConfirmCloud(v); }}
                      label={t("我同意导入后相应数据可发送到这些云端地址。")}
                      description={importPreview.cloud.join(" · ")}
                    />
                  )}

                  <div>
                    <Button
                      variant="primary"
                      disabled={!isOwner || importScopes.length === 0 || importing || (importScopes.includes("voiceprints") && !consentVoice) || (importScopes.includes("settings") && importPreview.cloud.length > 0 && !confirmCloud)}
                      onClick={handleImportSubmit}
                    >
                      <Upload className="h-4 w-4" aria-hidden="true" />
                      <span>{t("导入所选内容")}</span>
                    </Button>
                  </div>
                </div>
              )}

              {importResult && (
                <div className="space-y-2" role="status">
                  <Banner tone="ok">
                    <div>
                      {t(
                        "已导入 {0} 条记忆、{1} 句转写、{2} 份声纹。",
                        importResult.memories ?? 0,
                        importResult.segments ?? 0,
                        importResult.voiceprints ?? 0,
                      )}
                      {importResult.already_imported && ` ${t("此档案的记忆已导入。")}`}
                    </div>
                  </Banner>
                  {importResult.settings_error && (
                    <Banner tone="warn">{importResult.settings_error}</Banner>
                  )}
                  {importResult.restart_needed && importResult.restart_needed.length > 0 && (
                    <Banner
                      tone="warn"
                      actions={
                        isOwner ? (
                          <Button size="sm" variant="primary" onClick={() => void onRestart("reload")}>
                            {t("重启服务")}
                          </Button>
                        ) : undefined
                      }
                    >
                      {t("应用部分配置需要重启。")}
                    </Banner>
                  )}
                </div>
              )}
            </div>
          </Card>
        </div>
      )}

      {/* TAB 3: BACKUPS & TRASH */}
      {activeTab === "recovery" && (
        <div className="space-y-4">
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Archive className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("自动快照备份")}</span>
              </span>
            }
            subtitle={t("自动快照每半天最多备份一次，保留最近 7 份；升级前备份与手动备份单独计数。快照包含数据库和受管图片，不含外部目录原件、录音文件或加密密钥。")}
            actions={
              <Button size="sm" variant="primary" disabled={!isOwner || creatingBackup} onClick={() => void handleCreateBackup()}>
                {creatingBackup && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                <span>{t("立即备份")}</span>
              </Button>
            }
          >
            {!isOwner ? (
              <Banner tone="info" className="text-xs">
                {t("查看、创建和下载数据库备份仅限本人（owner）操作。")}
              </Banner>
            ) : loadingRecovery && backups.length === 0 ? (
              <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
            ) : backupError ? (<Banner tone="bad" actions={<Button size="sm" onClick={loadRecovery}>{t("重试")}</Button>}>{backupError}</Banner>) : backups.length === 0 ? (
              <EmptyState title={t("还没有生成备份文件。")} className="py-6" />
            ) : (
              <div className="space-y-2">
                {backups.map((bk) => (
                  <div
                    key={bk.name}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3.5 py-2.5 text-sm"
                  >
                    <div className="min-w-0 space-y-0.5">
                      <div className="flex flex-wrap items-center gap-2 text-sm">
                        <Badge tone={bk.kind === "auto" ? "ok" : bk.kind === "migration" ? "warn" : "neutral"}>
                          {bk.kind === "auto"
                            ? t("自动快照")
                            : bk.kind === "migration"
                              ? t("升级前备份")
                              : t("手动备份")}
                        </Badge>
                        <span className="font-medium tabular-nums text-[var(--text-primary)]">
                          {fmtTime(bk.modified_at, lang)}
                        </span>
                        <span className="text-xs tabular-nums text-[var(--text-muted)]">
                          {fmtBytes(bk.bytes)}
                        </span>
                      </div>
                      <span className="block truncate font-mono text-[11px] text-[var(--text-muted)]">
                        {bk.name}
                      </span>
                    </div>
                    <Button
                      size="sm"
                      disabled={downloadingName === bk.name}
                      onClick={() => void handleDownloadBackup(bk.name)}
                    >
                      <Download className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("下载")}</span>
                    </Button>
                  </div>
                ))}
              </div>
            )}
          </Card>

          <details className="lk-details">
            <summary>{t("恢复到新目录")}</summary>
            <div>
            <div className="space-y-2 text-sm text-[var(--text-muted)]">
              <p className="m-0">{t("下载 SQLite 快照，在新电脑或本机的新目录执行下面的命令。快照包括转写、记忆和项目数据。原始录音和服务配置需另行迁移。")}</p>
              <p className="text-sm">{lang === "en" ? "Keep the encryption key (.dbkey), original audio, external files and models separately. Restore into a new data directory." : "加密快照需单独保管 .dbkey。录音原件、外部文件和模型请另行备份。恢复时使用新数据目录。"}</p>
              <CopyBox text={'locket backup --restore "backup.sqlite3" --into "locket-restored"'} />
              <p className="m-0">{t("恢复成功后，将 LOCKET_DATA_DIR 指向新目录，再启动 Locket。")}</p>
              <p>Windows · PowerShell</p>
              <CopyBox text={'$env:LOCKET_DATA_DIR="locket-restored"\nlocket serve'} />
              <p>macOS / Linux</p>
              <CopyBox text={'LOCKET_DATA_DIR="locket-restored" locket serve'} />
            </div>
            </div>
          </details>

          <Card
            title={
              <span className="flex items-center gap-1.5">
                <Trash2 className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("回收站")}</span>
                <Badge>{loadingRecovery || trashError ? "—" : trashTotal}</Badge>
              </span>
            }
            subtitle={t("单条删除的记忆和转写会在此保留 30 天（原始录音文件已在删除时立即清除）。")}
            actions={
              trashItems.length > 0 ? (
                <Button
                  size="sm"
                  variant="danger"
                  disabled={busyTrashId !== null}
                  onClick={() => void handlePurgeTrash()}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("清空回收站")}</span>
                </Button>
              ) : undefined
            }
          >
            {loadingRecovery && trashItems.length === 0 ? (
              <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
            ) : trashError ? (<Banner tone="bad" actions={<Button size="sm" onClick={loadRecovery}>{t("重试")}</Button>}>{trashError}</Banner>) : trashItems.length === 0 ? (
              <EmptyState title={t("回收站为空。")} className="py-6" />
            ) : (
              <div className="space-y-2.5">
                {trashItems.map((entry) => (
                  <div
                    key={entry.id}
                    className="flex flex-col gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5 sm:flex-row sm:items-start sm:justify-between"
                  >
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                        <Badge>{kindLabel(entry.memory_kind || entry.kind, t)}</Badge>
                        {entry.source && <span>{entry.source}</span>}
                        <span>· {t("原时间：{0}", fmtTime(entry.occurred_at, lang))}</span>
                        <span>· {t("删除于：{0}", fmtTime(entry.deleted_at, lang))}</span>
                      </div>
                      {entry.title && (
                        <div className="text-sm font-medium text-[var(--text-primary)]">{entry.title}</div>
                      )}
                      {entry.preview && (
                        <div className="line-clamp-2 text-xs text-[var(--text-muted)]">{entry.preview}</div>
                      )}
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Button
                        size="sm"
                        disabled={busyTrashId !== null}
                        onClick={() => void handleRestoreTrash(entry.id)}
                      >
                        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>{t("恢复")}</span>
                      </Button>
                      <Button
                        size="sm"
                        variant="danger-ghost"
                        disabled={busyTrashId !== null}
                        onClick={() => void handlePurgeTrash(entry.id)}
                      >
                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>{t("永久删除")}</span>
                      </Button>
                    </div>
                  </div>
                ))}

                {trashHasMore && (
                  <div className="flex justify-center pt-1">
                    <Button size="sm" disabled={loadingMoreTrash} onClick={() => void handleLoadMoreTrash()}>
                      {loadingMoreTrash && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                      <span>{loadingMoreTrash ? t("加载中…") : t("加载更多")}</span>
                    </Button>
                  </div>
                )}
              </div>
            )}
          </Card>
        </div>
      )}
    </div>
  );
}
