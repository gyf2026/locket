import { TranscriptReading } from "./TranscriptReading";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowLeft,
  BookmarkCheck,
  BookmarkPlus,
  CheckSquare,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Loader2,
  PenLine,
  RefreshCw,
  Sparkles,
  Tags,
  Trash2,
  Upload,
  UserCheck,
  UserCircle2,
} from "lucide-react";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DeviceSourceBadges } from "../components/DeviceSourceBadges";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { usePasswordPrompt } from "../components/PasswordPrompt";
import { useToast } from "../components/Toast";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtClock, shiftDate, speakerName, todayStr } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { DayResponse, MemoryItem, SegmentsResponse } from "../lib/types";
import { JOURNAL_NAV_HASH, navigateTo } from "../router";
import { TranscriptionFailures } from "../console/TranscriptionFailures";
import { AgentMaterialCard } from "./AgentMaterialsView";
import { useJournalNav } from "./JournalNavContext";
import { AGENT_MATERIALS_PATH, factDisplayText, factHash, factMemoryKind, journalEntryId, memoryTone, recordingHeading, type AgentMaterial, type JournalFact, type JournalPage } from "./journalContent";
import { AudioUploadModal } from "./AudioUploadModal";
import { BatchTagModal } from "./BatchTagModal";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";
import { MiniCalendarPopover } from "./MiniCalendarPopover";
import type { OrganizeController } from "./useOrganize";

export interface TimelineViewProps {
  openTranscript: boolean;
  openEnroll?: boolean;
  openFailures?: boolean;
  dateParam: string | null;
  source: string | null;
  live: LiveStatusState;
  /** 「立即整理」由外层统一实现（侧栏与页头共用同一个进行中状态）。 */
  organize: OrganizeController;
  updatedMemory: MemoryItem | null;
  refreshSignal?: number;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
  onOpenQuickNote?: () => void;
}


const PAGE_SIZE = 200;

type TimelineFact = JournalFact & { type: string; entities: { kind: string }[] };

const factLabels: Record<string, string> = { todo: "待办", project: "项目", person: "人物", note: "手记" };

export function TimelineView({
  openTranscript,
  openEnroll = false,
  openFailures = false,
  dateParam,
  source,
  live,
  organize,
  updatedMemory,
  refreshSignal = 0,
  onInspect,
  onOpenQuickNote,
}: TimelineViewProps) {
  const { t, lang } = useI18n();
  const { externalNav, drillHref, drillTo, goBack } = useJournalNav();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const pwd = usePasswordPrompt();
  const viewActive = useViewActive();
  const { isHidden } = useMemoryVisibility();

  const today = todayStr(live.status?.timezone);
  const explicitDate = dateParam && /^\d{4}-\d{2}-\d{2}$/.test(dateParam) ? dateParam : null;
  const useLatest = openTranscript && !openEnroll && !explicitDate;
  const [latestDate, setLatestDate] = useState<string | null>(null);
  const [loadingLatest, setLoadingLatest] = useState(useLatest);
  const [latestError, setLatestError] = useState(false);
  const [latestAttempt, setLatestAttempt] = useState(0);
  const date = explicitDate || latestDate || today;
  const transcriptTitle = source ? t("{0} 的录音转写", source) : t("录音转写");

  useEffect(() => {
    if (!useLatest) return;
    const controller = new AbortController();
    const query = source ? `?${new URLSearchParams({ source })}` : "";
    setLoadingLatest(true);
    setLatestError(false);
    apiGet<{ date: string | null }>(`/api/admin/segments/latest${query}`, controller.signal)
      .then((res) => { if (!controller.signal.aborted) setLatestDate(res.date); })
      .catch(() => { if (!controller.signal.aborted) setLatestError(true); })
      .finally(() => { if (!controller.signal.aborted) setLoadingLatest(false); });
    return () => controller.abort();
  }, [useLatest, source, latestAttempt]);

  const [recordingSources, setRecordingSources] = useState<Array<{ name: string; alias?: string }>>([]);
  useEffect(() => {
    if (!openTranscript || !viewActive) return;
    const controller = new AbortController();
    apiGet<{ sources: Array<{ name: string; alias?: string; segments: number }> }>("/api/sources", controller.signal)
      .then(({ sources }) => {
        if (!controller.signal.aborted) setRecordingSources(sources.filter((item) => item.segments > 0));
      })
      .catch(() => { if (!controller.signal.aborted) setRecordingSources([]); });
    return () => controller.abort();
  }, [openTranscript, viewActive]);

  const selectRecordingSource = (value: string) => {
    const next = new URLSearchParams({ section: "transcript", manage: "1" });
    if (value) next.set("source", value);
    if (explicitDate) next.set("date", explicitDate);
    drillTo(`#/journal/timeline?${next}`);
  };

  const failuresRef = useRef<HTMLElement>(null);
  const hasTranscriptionFailures = (live.status?.pipeline.retryable ?? 0) > 0;
  useEffect(() => {
    if (!openFailures || !hasTranscriptionFailures || !viewActive) return;
    const frame = requestAnimationFrame(() => failuresRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [openFailures, hasTranscriptionFailures, viewActive]);

  const [agentDay, setAgentDay] = useState<{ date: string; items: AgentMaterial[]; hasMore: boolean } | null>(null);
  const [agentDayError, setAgentDayError] = useState(false);
  const [agentAttempt, setAgentAttempt] = useState(0);
  useEffect(() => {
    if (!viewActive || openTranscript || source) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ date, modern: "1", limit: "100" });
    setAgentDayError(false);
    apiGet<JournalPage<AgentMaterial>>(`${AGENT_MATERIALS_PATH}?${query}`, controller.signal)
      .then((data) => {
        if (!controller.signal.aborted) setAgentDay({ date, items: data.items, hasMore: data.has_more });
      })
      .catch(() => { if (!controller.signal.aborted) setAgentDayError(true); });
    return () => controller.abort();
  }, [date, openTranscript, source, viewActive, refreshSignal, agentAttempt]);
  const datedMaterials = agentDay?.date === date ? agentDay.items.filter((item) => !isHidden(journalEntryId(item.id))) : [];
  const [formalDay, setFormalDay] = useState<{ date: string; hits: TimelineFact[]; next_cursor?: string } | null>(null);
  const [formalError, setFormalError] = useState(false);
  const [formalLoading, setFormalLoading] = useState(false);
  const formalRequest = useRef(0);
  const loadFormalDay = useCallback(async (cursor = "", signal?: AbortSignal) => {
    const request = ++formalRequest.current;
    const params = new URLSearchParams({
      since: date, until: `${date}T23:59:59.999`, states: "confirmed,done", limit: "50",
    });
    if (cursor) params.set("cursor", cursor);
    setFormalError(false);
    setFormalLoading(true);
    try {
      const response = await apiGet<{ hits: TimelineFact[]; next_cursor?: string }>(`/api/admin/context/facts?${params}`, signal);
      if (request !== formalRequest.current || signal?.aborted) return;
      setFormalDay((prev) => ({
        ...response,
        date,
        hits: cursor && prev?.date === date ? [...prev.hits, ...response.hits.filter((item) => !prev.hits.some((old) => old.id === item.id))]
          : response.hits,
      }));
    } catch {
      if (request === formalRequest.current && !signal?.aborted) setFormalError(true);
    } finally {
      if (request === formalRequest.current && !signal?.aborted) setFormalLoading(false);
    }
  }, [date]);
  useEffect(() => {
    if (!viewActive || openTranscript || source) return;
    const controller = new AbortController();
    void loadFormalDay("", controller.signal);
    return () => controller.abort();
  }, [loadFormalDay, openTranscript, refreshSignal, source, viewActive]);
  const datedFacts = formalDay?.date === date ? formalDay.hits.filter((item) => !isHidden(`fact:${item.id}`)) : [];


  const [dayError, setDayError] = useState(false);
  const [canDelete, setCanDelete] = useState<boolean | null>(null);
  const [passwordSet, setPasswordSet] = useState(false);
  const dayRequest = useRef(0);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    apiGet<{ can_delete_day: boolean; password_set: boolean }>("/api/admin/session")
      .then((session) => {
        setCanDelete(session.can_delete_day);
        setPasswordSet(session.password_set);
      })
      .catch(showError);
    return () => { mounted.current = false; };
  }, [showError]);

  const [day, setDay] = useState<DayResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [profilePreview, setProfilePreview] = useState<MemoryItem | null>(null);

  // Raw transcript collapsible section state
  const [transcriptOpen, setTranscriptOpen] = useState(openTranscript);
  const [segments, setSegments] = useState<MemoryItem[]>([]);
  const [segmentsError, setSegmentsError] = useState(false);
  const segmentRequest = useRef(0);
  const [segmentsLoading, setSegmentsLoading] = useState(false);
  const [segmentsOffset, setSegmentsOffset] = useState(0);
  const [segmentsHasMore, setSegmentsHasMore] = useState(false);
  const [keptIds, setKeptIds] = useState<Record<string, boolean>>({});
  const [keepingIds, setKeepingIds] = useState<Set<string>>(() => new Set());

  // Batch speaker labeling in raw transcript
  const [labelingOpen, setLabelingOpen] = useState(Boolean(openTranscript && openEnroll));
  const [selectedSegIds, setSelectedSegIds] = useState<Record<string, boolean>>({});
  const [speakerPerson, setSpeakerPerson] = useState("");
  const [alsoEnroll, setAlsoEnroll] = useState(Boolean(openTranscript && openEnroll));
  const [savingSpeaker, setSavingSpeaker] = useState(false);
  const [speakerSavedBanner, setSpeakerSavedBanner] = useState(false);
  const [previewText, setPreviewText] = useState("");
  const [deletingDay, setDeletingDay] = useState(false);

  // Batch manage memories & live new-content watermark
  const [batchMode, setBatchMode] = useState(false);
  const [selectedMemIds, setSelectedMemIds] = useState<Record<string, boolean>>({});
  const [batchTagOpen, setBatchTagOpen] = useState(false);
  const [batchDeleting, setBatchDeleting] = useState(false);
  const [loadedMark, setLoadedMark] = useState<{
    segAt: string | null;
    sumAt: string | null;
    convAt: string | null;
    segCount: number;
    sumCount: number;
    convCount: number;
  } | null>(null);
  const latestStatusRef = useRef(live.status);
  latestStatusRef.current = live.status;

  const goDate = (nextDate: string) => {
    const query = new URLSearchParams({ date: nextDate, manage: "1" });
    if (openTranscript) query.set("section", "transcript");
    if (source) query.set("source", source);
    drillTo(`#/journal/timeline?${query}`);
  };

  const loadDay = useCallback(
    async (silent = false) => {
      const request = ++dayRequest.current;
      if (!silent) setLoading(true);
      try {
        const res = await apiGet<DayResponse>(`/api/day?${new URLSearchParams({ date })}`);
        if (request !== dayRequest.current) return;
        setDayError(false);
        setDay(res);
        const st = latestStatusRef.current;
        if (st) {
          setLoadedMark({
            segAt: st.last?.segment ?? null,
            sumAt: st.last?.summary ?? null,
            convAt: st.last?.conversation ?? null,
            segCount: st.counts?.segments ?? 0,
            sumCount: st.counts?.summaries ?? 0,
            convCount: st.counts?.conversations ?? 0,
          });
        }
      } catch (err) {
        if (request !== dayRequest.current || !mounted.current) return;
        setDayError(true);
        setDay(null);
        if (!silent) showError(err);
      } finally {
        if (request === dayRequest.current) setLoading(false);
      }
    },
    [date, showError],
  );

  const loadSegments = useCallback(
    async (offset: number) => {
      const request = ++segmentRequest.current;
      setSegmentsError(false);
      setSegmentsLoading(true);
      try {
        const until = shiftDate(date, 1);
        const res = await apiGet<SegmentsResponse>(
          `/api/admin/segments?${new URLSearchParams({
            since: date,
            until,
            offset: String(offset),
            newest: "1",
            ...(source ? { source } : {}),
          })}`,
        );
        if (request !== segmentRequest.current) return;
        setSegments(res.items || []);
        setSegmentsHasMore(Boolean(res.has_more));
        setSegmentsOffset(offset);
      } catch (err) {
        if (request !== segmentRequest.current || !mounted.current) return;
        setSegmentsError(true);
        showError(err);
      } finally {
        if (request === segmentRequest.current) setSegmentsLoading(false);
      }
    },
    [date, showError, source],
  );

  useEffect(() => {
    if (!loadingLatest && !source && !openTranscript) void loadDay(false);
  }, [loadDay, loadingLatest, source, openTranscript]);

  // 整理完成后的刷新由外层递增 refreshSignal 驱动。
  // 记住上一次处理过的值：切换日期会重挂载本组件，挂载时不会把同一个 signal 再处理一遍。
  const handledSignal = useRef(refreshSignal);
  const missedRefresh = useRef(false);

  const profileRequest = useRef(0);
  const loadProfile = useCallback(async () => {
    const request = ++profileRequest.current;
    try {
      const res = await apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=profile&limit=1");
      if (request !== profileRequest.current) return;
      setProfilePreview(res.items?.[0] ?? null);
    } catch {
      if (request !== profileRequest.current) return;
      setProfilePreview(null);
    }
  }, []);

  useEffect(() => {
    void loadProfile();
  }, [loadProfile]);

  useEffect(() => {
    if (refreshSignal === handledSignal.current) return;
    handledSignal.current = refreshSignal;
    // 视图在后台时不发请求，切回前台时补拉一次。
    if (!viewActive) {
      missedRefresh.current = true;
      return;
    }
    void loadDay(true);
    void loadProfile();
  }, [refreshSignal, viewActive, loadDay, loadProfile]);

  useEffect(() => {
    if (!viewActive || !missedRefresh.current) return;
    missedRefresh.current = false;
    void loadDay(true);
    void loadProfile();
  }, [viewActive, loadDay, loadProfile]);


  useEffect(() => {
    if (transcriptOpen && !loadingLatest && !latestError) void loadSegments(0);
  }, [transcriptOpen, loadSegments, loadingLatest, latestError]);

  // Apply updates from Inspector Drawer in-place
  useEffect(() => {
    if (!updatedMemory) return;
    setDay((prev) => {
      if (!prev) return prev;
      const replaceIn = (list: MemoryItem[] | undefined) =>
        (list ?? []).map((m) => (m.id === updatedMemory.id ? updatedMemory : m));
      return {
        ...prev,
        conversations: replaceIn(prev.conversations),
        summaries: replaceIn(prev.summaries),
        activities: replaceIn(prev.activities),
        observations: replaceIn(prev.observations),
      };
    });
  }, [updatedMemory]);

  const handleDeletedMemory = (id: string) => {
    setDay((prev) => {
      if (!prev) return prev;
      const removeId = (list: MemoryItem[] | undefined) => (list ?? []).filter((m) => m.id !== id);
      return {
        ...prev,
        conversations: removeId(prev.conversations),
        summaries: removeId(prev.summaries),
        activities: removeId(prev.activities),
        observations: removeId(prev.observations),
      };
    });
  };

  const handleKeepSegment = async (segId: string) => {
    if (keepingIds.has(segId)) return;
    setKeepingIds((prev) => new Set(prev).add(segId));
    try {
      await apiPost("/api/admin/keep", { ids: [segId], keep: true });
      setKeptIds((prev) => ({ ...prev, [segId]: true }));
      toast(t("已保存录音,不会被自动删除"));
    } catch (err) {
      showError(err);
    } finally {
      setKeepingIds((prev) => {
        const next = new Set(prev);
        next.delete(segId);
        return next;
      });
    }
  };

  const selectedIdsList = useMemo(
    () => segments.filter((s) => selectedSegIds[s.id] && !isHidden(s.id)).map((s) => s.id),
    [segments, selectedSegIds, isHidden],
  );
  const speakerInput = useRef<HTMLInputElement>(null);

  const toggleAllSegments = () => {
    if (selectedIdsList.length === visibleSegments.length) {
      setSelectedSegIds({});
    } else {
      const next: Record<string, boolean> = {};
      for (const s of visibleSegments) next[s.id] = true;
      setSelectedSegIds(next);
    }
  };

  const handleBatchLabel = async () => {
    const person = speakerPerson.trim();
    if (!person || selectedIdsList.length === 0) {
      toast(t("请输入说话人姓名并选择转写片段"), true);
      return;
    }
    setSavingSpeaker(true);
    try {
      const saved = await apiPost<{ person: string }>(
        "/api/admin/segments/speaker",
        { ids: selectedIdsList, person },
      );
      toast(t("已保存说话人标记"));
      if (alsoEnroll && await confirm({
        title: t("标注说话人"),
        message: t(
          "录入他人的声纹前必须获得对方的明确同意。请确认已获得同意，且所选片段中只有此人发言。声纹将保存在 Locket 主机，跨设备共享识别（同设备样本优先）。是否录入？",
        ),
        confirmLabel: t("确定"),
      })) {
        try {
          await apiPost("/api/admin/voice/enroll_segments", {
            ids: selectedIdsList,
            person: saved.person,
            consent: true,
          });
          toast(t("已录入声纹"));
        } catch (err) {
          showError(err);
        }
      }
      setSpeakerSavedBanner(true);
      setSelectedSegIds({});
      await Promise.all([loadSegments(segmentsOffset), source ? undefined : loadDay(true), live.refreshNow()]);
    } catch (err) {
      showError(err);
    } finally {
      setSavingSpeaker(false);
    }
  };

  const handleDeleteDay = async () => {
    setDeletingDay(true);
    try {
      const until = shiftDate(date, 1);
      const preview = await apiPost<{
        since: string;
        until: string;
        counts: { segments?: number; memories?: number; audio?: number };
      }>("/api/admin/forget_range/preview", { since: date, until });
      if (!mounted.current) return;
      const counts = preview.counts || {};
      if (!canDelete) {
        setPreviewText(t("{0} 有 {1} 条转写、{2} 条记忆、{3} 段录音。", date, counts.segments ?? 0, counts.memories ?? 0, counts.audio ?? 0));
        return;
      }
      const confirmed = await confirm({
        title: t("删除 {0} 的全部记录", date),
        message: t(
          "将把 {0} 条转写和 {1} 条记忆移入回收站，并永久删除 {2} 段录音。确定？",
          counts.segments ?? 0,
          counts.memories ?? 0,
          counts.audio ?? 0,
        ),
        confirmLabel: t("删除 {0} 的记录", date),
        danger: true,
      });
      if (!confirmed || !mounted.current) return;
      const totalCount = (counts.segments ?? 0) + (counts.memories ?? 0) + (counts.audio ?? 0);
      let password: string | undefined;
      if (passwordSet && totalCount > 10) {
        const entered = await pwd.prompt({
          message: t("将删除 {0} 条记录，超过 10 条需要再次输入控制台访问密码。", totalCount),
          confirmLabel: t("删除"),
        });
        if (entered === null) return;
        password = entered;
      }
      await apiPost(
        "/api/admin/forget_range",
        password ? { since: date, until, password } : { since: date, until },
      );
      toast(t("已删除该日记录"));
      setSegments([]);
      await Promise.all([loadDay(false), live.refreshNow()]);
    } catch (err) {
      showError(err);
    } finally {
      setDeletingDay(false);
    }
  };

  const allItems = useMemo(() => {
    if (!day) return [];
    const combined = [
      ...(day.conversations || []),
      ...(day.summaries || []),
      ...(day.activities || []),
      ...(day.observations || []),
    ];
    return combined.sort((a, b) => a.time.localeCompare(b.time));
  }, [day]);

  const visibleItems = allItems.filter((item) => !isHidden(journalEntryId(item.id)));
  const visibleSegments = segments.filter((item) => !isHidden(item.id));

  const organizeAvailable =
    Boolean(live.organize?.enabled) &&
    ((live.organize?.pending ?? 0) > 0 || (live.organize?.refresh_pending ?? 0) > 0 ||
      (live.organize?.materials_pending ?? 0) > 0);

  const isToday = date === today;
  const hasNewContent = useMemo(() => {
    if (!isToday || !loadedMark || !live.status) return false;
    const st = live.status;
    return (
      (st.last?.segment ?? null) !== loadedMark.segAt ||
      (st.last?.summary ?? null) !== loadedMark.sumAt ||
      (st.last?.conversation ?? null) !== loadedMark.convAt ||
      (st.counts?.segments ?? 0) > loadedMark.segCount ||
      (st.counts?.summaries ?? 0) > loadedMark.sumCount ||
      (st.counts?.conversations ?? 0) > loadedMark.convCount
    );
  }, [isToday, loadedMark, live.status]);

  const selectedMemList = visibleItems.filter((item) => selectedMemIds[item.id]).map((item) => item.id);

  const toggleAllMemories = () => {
    if (selectedMemList.length === visibleItems.length) {
      setSelectedMemIds({});
    } else {
      const next: Record<string, boolean> = {};
      for (const item of visibleItems) next[item.id] = true;
      setSelectedMemIds(next);
    }
  };

  const handleBatchDeleteMemories = async () => {
    if (selectedMemList.length === 0 || batchDeleting) return;
    const ok = await confirm({
      title: t("批量删除"),
      message: t("将选中的 {0} 条记忆移入回收站？（30 天内可在控制台恢复）", selectedMemList.length),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    let password: string | undefined;
    if (passwordSet && selectedMemList.length > 10) {
      const entered = await pwd.prompt({
        message: t("将删除选中的 {0} 条记忆，超过 10 条需要再次输入控制台访问密码。", selectedMemList.length),
        confirmLabel: t("删除"),
      });
      if (entered === null) return;
      password = entered;
    }
    setBatchDeleting(true);
    try {
      await apiPost(
        "/api/admin/forget",
        password ? { ids: selectedMemList, password } : { ids: selectedMemList },
      );
      toast(t("已移入回收站"));
      setSelectedMemIds({});
      await Promise.all([loadDay(true), live.refreshNow()]);
    } catch (err) {
      showError(err);
    } finally {
      setBatchDeleting(false);
    }
  };

  const handleBatchTagged = (updatedList: MemoryItem[]) => {
    const byId = new Map(updatedList.map((m) => [m.id, m]));
    setDay((prev) => {
      if (!prev) return prev;
      const replaceIn = (list: MemoryItem[] | undefined) => (list ?? []).map((m) => byId.get(m.id) ?? m);
      return {
        ...prev,
        conversations: replaceIn(prev.conversations),
        summaries: replaceIn(prev.summaries),
        activities: replaceIn(prev.activities),
        observations: replaceIn(prev.observations),
      };
    });
    setSelectedMemIds({});
  };

  const counts = { me: day?.utterances?.me ?? 0, other: day?.utterances?.other ?? 0 };
  const hasTopics = Boolean(day?.topics?.length || day?.people?.length);
  const backFallback = externalNav
    ? JOURNAL_NAV_HASH[externalNav]
    : `#/journal/timeline?${new URLSearchParams({
        ...(openTranscript ? { section: "transcript" } : {}),
        ...(source ? { source } : {}),
        date,
      })}`;

  return (
    <div className="space-y-6">
      <Button size="sm" variant="ghost" onClick={() => goBack(backFallback)}>
        <ArrowLeft className="h-4 w-4" aria-hidden="true" />
        {t(externalNav ? "返回上一级" : "返回时间线")}
      </Button>
      {/* Editorial Day Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        {source && (
          <div className="flex w-full items-center justify-between gap-2">
            <h1 className="text-xl font-semibold">{transcriptTitle}</h1>
            <Button size="sm" onClick={() => drillTo(`#/journal/timeline?${new URLSearchParams({ manage: "1", section: "transcript", date })}`)}>
              {t("查看当天全部来源")}
            </Button>
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-full sm:w-auto"><MiniCalendarPopover selectedDate={date} source={source} today={today} refreshSignal={refreshSignal} onSelectDate={goDate} /></div>
          {openTranscript && (recordingSources.length > 0 || source) && (
            <label className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
              {t("录音来源")}
              <select className="lk-input max-w-44 truncate text-sm" aria-label={t("录音来源")} value={source || ""}
                onChange={(event) => selectRecordingSource(event.target.value)}>
                <option value="">{t("全部录音来源")}</option>
                {source && !recordingSources.some((item) => item.name === source) && <option value={source}>{source}</option>}
                {recordingSources.map((item) => <option key={item.name} value={item.name}>{item.alias || item.name}</option>)}
              </select>
            </label>
          )}
          <Button
            size="sm"
            variant="ghost"
            className="whitespace-nowrap"
            onClick={() => goDate(shiftDate(date, -1))}
            aria-label={t("前一天")}
          >
            <ChevronLeft className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{t("前一天")}</span>
          </Button>

          <Button
            size="sm"
            variant={isToday ? "primary" : "default"}
            className="whitespace-nowrap"
            onClick={() => goDate(today)}
          >
            {t("今天")}
          </Button>

          <Button
            size="sm"
            variant="ghost"
            className="whitespace-nowrap"
            onClick={() => goDate(shiftDate(date, 1))}
            aria-label={t("后一天")}
          >
            <span>{t("后一天")}</span>
            <ChevronRight className="h-4 w-4 shrink-0" aria-hidden="true" />
          </Button>
        </div>

        {!source && <div className="flex flex-wrap items-center gap-2">
          {onOpenQuickNote && !openTranscript && (
            <Button size="sm" onClick={onOpenQuickNote}>
              <PenLine className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("记一条")}</span>
            </Button>
          )}
          <Button size="sm" onClick={() => setUploadOpen(true)}>
            <Upload className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("上传音频")}</span>
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={organize.disabled}
            onClick={() => void organize.run()}
            title={!live.organize?.enabled ? t("先配置记忆整理模型") : undefined}
          >
            {organize.busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>{organize.label}</span>
          </Button>
        </div>}
      </header>

      {hasTopics && !openTranscript && (
        <div className="flex flex-wrap gap-2 text-xs">
          {day && ((day.topics?.length ?? 0) > 0 || (day.people?.length ?? 0) > 0) && (
            <div className="flex flex-wrap items-center gap-1.5">
              {(day.topics ?? []).slice(0, 4).map((tp) => (
                <button
                  key={`dt:${tp.name}`}
                  type="button"
                  onClick={() =>
                    navigateTo(`#/journal/timeline?${new URLSearchParams({ date, topic: tp.name })}`)
                  }
                  className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5 text-xs text-[var(--text-muted)] hover:text-[var(--accent)] cursor-pointer"
                >
                  #{tp.name}
                </button>
              ))}
              {(day.people ?? []).slice(0, 4).map((p) => (
                <button
                  key={`dp:${p.name}`}
                  type="button"
                  onClick={() =>
                    navigateTo(`#/journal/timeline?${new URLSearchParams({ date, person: p.name })}`)
                  }
                  className="rounded-full bg-[var(--accent-soft)]/60 px-2 py-0.5 text-xs text-[var(--accent)] cursor-pointer"
                >
                  @{p.name}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {/* Live new-content indicator */}
      {hasNewContent && (
        <Banner
          tone="info"
          actions={
            <Button
              size="sm"
              variant="primary"
              onClick={() => {
                void loadDay(true);
                if (transcriptOpen) void loadSegments(0);
              }}
            >
              <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("立即加载")}</span>
            </Button>
          }
        >
          {t("检测到新的记忆或转写更新。")}
        </Banner>
      )}

      {openTranscript && hasTranscriptionFailures && (
        <section ref={failuresRef} tabIndex={-1} aria-label={t("转写失败")}>
          <TranscriptionFailures live={live} />
        </section>
      )}
      {/* Collapsible Day's Raw Transcript Section */}
      <section aria-label={transcriptTitle} className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3.5 sm:px-5">
          {openTranscript ? <h2 className="m-0 text-sm font-semibold">{t("录音转写")}</h2> : <button
            type="button"
            aria-expanded={transcriptOpen}
            onClick={() => setTranscriptOpen((v) => !v)}
            className="flex items-center gap-2 text-left text-sm font-semibold text-[var(--text-primary)] cursor-pointer"
          >
            {transcriptOpen ? (
              <ChevronUp className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            ) : (
              <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            )}
            <span>{t("录音转写")}</span>
            {counts && (counts.me > 0 || counts.other > 0) && (
              <span className="text-xs font-normal text-[var(--text-muted)]">
                ({t("我 {0} 句 · 他人 {1} 句", counts.me, counts.other)})
              </span>
            )}
          </button>}

          <div className="flex items-center gap-2">
            {transcriptOpen && visibleSegments.length > 0 && (
              <Button
                size="sm"
                variant={labelingOpen ? "primary" : "default"}
                onClick={() => setLabelingOpen((v) => !v)}
              >
                <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("标记说话人")}</span>
              </Button>
            )}

          </div>
        </div>

        {transcriptOpen && (
          <div className="space-y-3 border-t border-[var(--border-hairline)] p-4 sm:p-5">
            {speakerSavedBanner && (
              <Banner tone="info">{t("说话人已更正，下一轮整理将更新未手动编辑的摘要。已编辑的摘要请在纠正或修改中同步调整。")}</Banner>
            )}

            {labelingOpen && visibleSegments.length > 0 && (
              <div className="space-y-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/55 p-3.5">
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" onClick={toggleAllSegments}>
                    <CheckSquare className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("全选／取消全选")}</span>
                  </Button>
                  <input
                    type="text"
                    ref={speakerInput}
                    value={speakerPerson}
                    onChange={(e) => setSpeakerPerson(e.target.value)}
                    placeholder={t("姓名或「我」")}
                    className="lk-input min-w-44 flex-1 text-sm"
                  />
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={savingSpeaker}
                    onClick={handleBatchLabel}
                  >
                    {savingSpeaker ? t("正在保存…") : t("标记选中片段")}
                  </Button>
                </div>
                <label className="flex items-start gap-2 text-xs text-[var(--text-primary)] cursor-pointer">
                  <input
                    type="checkbox"
                    checked={alsoEnroll}
                    onChange={(e) => setAlsoEnroll(e.target.checked)}
                    className="mt-0.5"
                  />
                  <span>
                    <span className="font-medium">{t("同时录入声纹（记录来源设备）")}</span>
                    <span className="block text-[var(--text-muted)]">
                      {t("选择单条超过 15 字的单人清晰长句（或多条合计超过 15 字）即可直接登记声纹，后端内跨设备共享识别。")}
                    </span>
                  </span>
                </label>
              </div>
            )}

            {loadingLatest || segmentsLoading ? (
              <SkeletonList />
            ) : latestError ? (
              <Banner tone="bad" actions={<Button size="sm" onClick={() => setLatestAttempt((n) => n + 1)}>{t("重试")}</Button>}>
                {t("无法查找最近的录音转写。")}
              </Banner>
            ) : segmentsError ? (
              <Banner tone="bad" actions={<Button size="sm" onClick={() => void loadSegments(segmentsOffset)}>{t("重新加载")}</Button>}>
                {t("{0} 的转写加载失败。", date)}
              </Banner>
            ) : visibleSegments.length === 0 ? (
              <div className="space-y-2 py-6 text-center text-sm text-[var(--text-muted)]">
                <p className="m-0">{t(source ? "此设备在所选日期没有转写。" : "所选日期没有录音转写。")}</p>
                {!useLatest && (
                  <Button size="sm" onClick={() => drillTo(`#/journal/timeline?${new URLSearchParams({
                    manage: "1", section: "transcript", ...(source ? { source } : {}),
                  })}`)}>{t("查看最近有转写的一天")}</Button>
                )}
                {openEnroll && (
                  <p className="m-0 text-xs">
                    {t("可切换上方日期，选择有超过 15 字单人清晰发言的转写片段登记声纹。")}
                  </p>
                )}
                <Button size="sm" onClick={() => void loadSegments(0)}>{t("刷新转写")}</Button>
              </div>
            ) : (
              <div className="space-y-2">
                {visibleSegments.map((seg) => {
                  const { kind, devices, deviceList, title } = recordingHeading(seg, t);
                  const clock = fmtClock(seg.time, lang);
                  const who = speakerName(seg, t);
                  const checked = Boolean(selectedSegIds[seg.id]);
                  const kept = Boolean(keptIds[seg.id]);

                  return (
                    <div
                      key={seg.id}
                      className={`rounded-lg border p-3 ${
                        checked
                          ? "border-[var(--accent)] bg-[var(--accent-soft)]/35"
                          : "border-[var(--border-hairline)] bg-[var(--bg-canvas)]"
                      }`}
                    >
                      <div className="flex items-start gap-2.5">
                        {labelingOpen && (
                          <input
                            type="checkbox"
                            checked={checked}
                            aria-label={t("选择片段 {0}", clock)}
                            onChange={(e) =>
                              setSelectedSegIds((prev) => ({
                                ...prev,
                                [seg.id]: e.target.checked,
                              }))
                            }
                            className="mt-1 shrink-0"
                          />
                        )}
                        <div className="min-w-0 flex-1 space-y-1.5">
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            <span className="font-mono text-[var(--text-muted)]">{clock}</span>
                            {who && (
                              <Badge tone={seg.speaker === "me" ? "accent" : "neutral"}>{who}</Badge>
                            )}
                            {seg.speaker_confirmed && <Badge tone="ok">{t("已确认")}</Badge>}

                            {seg.heard_by && seg.heard_by.length > 0 && (
                              <Badge>{t("还被 {0} 听到", seg.heard_by.join(t("、")))}</Badge>
                            )}
                          </div>
                          <div className="flex flex-wrap items-start justify-between gap-2">
                            <h3 className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-1 wrap-anywhere text-sm font-medium">
                              <Badge tone={memoryTone("recording")}>{kind}</Badge>
                              <span>{title}</span>
                              <DeviceSourceBadges devices={deviceList} />
                            </h3>
                            <HideMemoryButton id={seg.id} label={seg.text || `${devices} · ${title}`} />
                          </div>
                          <TranscriptReading key={seg.id} segment={seg} />
                          {seg.has_audio && (() => {
                            const charCount = (seg.text ?? "").replace(/\s+/g, "").length;
                            const isLongSentence = charCount > 15;
                            return (
                              <div className="flex flex-wrap items-center gap-2 pt-1">
                                <AudioPlayer segmentId={seg.id} compact />
                                <Button
                                  size="sm"
                                  variant={isLongSentence ? "default" : "ghost"}
                                  title={
                                    isLongSentence
                                      ? t("长句可直接登记声纹")
                                      : t("选择多条合计超过 15 字或选长句")
                                  }
                                  onClick={() => {
                                    setLabelingOpen(true);
                                    setAlsoEnroll(true);
                                    setSelectedSegIds((prev) => ({ ...prev, [seg.id]: true }));
                                    requestAnimationFrame(() => speakerInput.current?.focus());
                                  }}
                                >
                                  <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
                                  <span>{t("登记声纹")}</span>
                                </Button>
                                <Button
                                  size="sm"
                                  disabled={keepingIds.has(seg.id) || kept}
                                  onClick={() => handleKeepSegment(seg.id)}
                                >
                                  {kept ? (
                                    <BookmarkCheck className="h-3.5 w-3.5 text-[var(--ok-fg)]" aria-hidden="true" />
                                  ) : (
                                    <BookmarkPlus className="h-3.5 w-3.5" aria-hidden="true" />
                                  )}
                                  <span>{kept ? t("已保存录音,不会被自动删除") : t("保存录音")}</span>
                                </Button>
                              </div>
                            );
                          })()}
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {(segmentsOffset > 0 || segmentsHasMore) && (
              <div className="flex items-center justify-between pt-2">
                <Button
                  size="sm"
                  disabled={segmentsOffset === 0 || segmentsLoading}
                  onClick={() => void loadSegments(Math.max(0, segmentsOffset - PAGE_SIZE))}
                >
                  {t("上一页")}
                </Button>
                <Button
                  size="sm"
                  disabled={!segmentsHasMore || segmentsLoading}
                  onClick={() => void loadSegments(segmentsOffset + PAGE_SIZE)}
                >
                  {t("下一页")}
                </Button>
              </div>
            )}
          </div>
        )}
      </section>

      {!source && !openTranscript && <>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="m-0 text-base font-semibold">{t("当天的记忆")}</h2>
        {(batchMode || visibleItems.length > 0) && (
          <Button
            size="sm"
            variant={batchMode ? "primary" : "ghost"}
            onClick={() => {
              setBatchMode((v) => !v);
              setSelectedMemIds({});
            }}
          >
            <CheckSquare className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{batchMode ? t("退出批量") : t("批量管理")}</span>
          </Button>
        )}
      </div>

      {batchMode && visibleItems.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
          <Button size="sm" onClick={toggleAllMemories}>
            {selectedMemList.length === visibleItems.length ? t("取消全选") : t("全选")}
          </Button>
          <span className="text-xs text-[var(--text-muted)]">
            {t("已选 {0} 条", selectedMemList.length)}
          </span>
          <div className="ml-auto flex flex-wrap items-center gap-2">
            <Button
              size="sm"
              disabled={selectedMemList.length === 0}
              onClick={() => setBatchTagOpen(true)}
            >
              <Tags className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("批量打标签")}</span>
            </Button>
            <Button
              size="sm"
              variant="danger"
              disabled={selectedMemList.length === 0 || batchDeleting}
              onClick={() => void handleBatchDeleteMemories()}
            >
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("批量删除")}</span>
            </Button>
          </div>
        </div>
      )}

      {agentDayError && !openTranscript && (
        <Banner tone="warn" actions={<Button size="sm" onClick={() => setAgentAttempt((n) => n + 1)}>{t("重试")}</Button>}>
          {t("Agent 来源加载失败。")}
        </Banner>
      )}
      {formalError && <Banner tone="warn" actions={<Button size="sm" onClick={() => void loadFormalDay()}>
        {t("重试")}
      </Button>}>{t("已收录的记忆加载失败。")}</Banner>}
      {/* Main chronological stream */}
      {loading || (agentDay?.date !== date && !agentDayError) || (formalDay?.date !== date && !formalError) ? (
        <SkeletonList />
      ) : dayError ? (
        <Banner tone="bad" actions={<Button size="sm" onClick={() => void loadDay()}>{t("重新加载")}</Button>}>
          {t("{0} 的记录加载失败。", date)}
        </Banner>
      ) : !visibleItems.length && !datedMaterials.length && !datedFacts.length ? (
        <EmptyState
          icon={<Sparkles className="h-5 w-5" aria-hidden="true" />}
          title={t("这一天")}
          description={t("这一天还没有整理好的记忆。转写会在对话结束几分钟后整理。")}
          action={
            organizeAvailable ? (
              <Button
                variant="primary"
                size="sm"
                onClick={() => void organize.run()}
                disabled={organize.disabled}
              >
                {organize.label}
              </Button>
            ) : undefined
          }
        />
      ) : (
        <div className="space-y-4">
          {[
            ...visibleItems.map((item) => ({ id: item.id, time: item.time, memory: item })),
            ...datedMaterials.map((item) => ({ id: item.id, time: item.occurred_at, material: item })),
            ...datedFacts.map((item) => ({ id: `fact:${item.id}`, time: item.event_at, fact: item })),
          ].sort((a, b) => Date.parse(a.time) - Date.parse(b.time)).map((row) => "material" in row ? (
            <AgentMaterialCard key={row.id} item={row.material} />
          ) : "fact" in row ? (
            <Card key={row.id} subtitle={fmtClock(row.time, lang)} actions={<>
              <Badge tone={memoryTone(factMemoryKind(row.fact))}>{t(factLabels[factMemoryKind(row.fact)])}</Badge>
              <HideMemoryButton id={row.id} label={factDisplayText(row.fact, t("记忆"))} />
            </>}>
              <a href={drillHref(factHash(row.fact.id))} className="block whitespace-pre-wrap break-words text-sm hover:text-[var(--accent-fg)] hover:underline">
                {factDisplayText(row.fact, t("暂无整理后的摘要"))}
              </a>
            </Card>
          ) : (
            <MemoryCard
              key={row.id}
              item={row.memory}
              selectable={batchMode}
              selected={Boolean(selectedMemIds[row.id])}
              reorganizeStatus={live.organize?.queue?.items.find(
                (q) => q.target === row.memory.id && (q.status === "queued" || q.status === "running" || q.status === "paused" || q.status === "cancelling"),
              )?.status}
              onToggleSelect={(id, checked) =>
                setSelectedMemIds((prev) => ({ ...prev, [id]: checked }))
              }
              onInspect={onInspect}
              onReorganized={() => { void loadDay(true); void live.refreshNow(); }}
              onDeleted={handleDeletedMemory}
            />
          ))}
        </div>
      )}

      {formalDay?.next_cursor && <Button size="sm" variant="ghost" disabled={formalLoading}
        onClick={() => void loadFormalDay(formalDay.next_cursor)}>{t("查看更多收录记录")}</Button>}
      {agentDay?.date === date && agentDay.hasMore && (
        <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/agents")}>{t("查看全部 Agent 来源")}</Button>
      )}
      </>}

      {/* Long-Term Profile Preview */}
      {!source && !openTranscript && profilePreview && !isHidden(journalEntryId(profilePreview.id)) && (
        <Card
          className="bg-[var(--bg-secondary)]/30"
          title={
            <span className="inline-flex items-center gap-2 font-editorial text-base">
              <UserCircle2 className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
              <span>{t("长期画像摘要")}</span>
            </span>
          }
          actions={
            <>
              <Button size="sm" variant="ghost" onClick={() => drillTo("#/journal/context?tab=facts&types=preference")}>
                {t("查看完整画像")}
              </Button>
              <HideMemoryButton id={journalEntryId(profilePreview.id)} label={profilePreview.title || t("长期画像摘要")} />
            </>
          }
        >
          <p className="m-0 line-clamp-3 whitespace-pre-wrap break-words text-sm leading-relaxed text-[var(--text-muted)]">
            {profilePreview.body || profilePreview.text}
          </p>
        </Card>
      )}

      {day && canDelete !== null && (
        <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-hairline)] pt-4">
          <span className="text-sm text-[var(--text-muted)]">
            {canDelete ? t("管理 {0} 的记录", date) : t("按日删除记录，请在运行 Locket 的电脑上打开控制台。")}
          </span>
          {canDelete && (
            <Button size="sm" variant="danger" disabled={loading || deletingDay} onClick={handleDeleteDay}>
              <Trash2 className="h-4 w-4" aria-hidden="true" />
              {t("删除这一天")}
            </Button>
          )}
          {canDelete === false && (
            <Button size="sm" disabled={deletingDay} onClick={handleDeleteDay}>{t("查看当天记录数量")}</Button>
          )}
          {previewText && <p role="status" className="m-0 w-full text-sm">{previewText}</p>}
        </footer>
      )}

      <AudioUploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        onUploaded={() => {
          void live.refreshNow();
        }}
      />
      <BatchTagModal
        open={batchTagOpen}
        ids={selectedMemList}
        onClose={() => setBatchTagOpen(false)}
        onUpdated={handleBatchTagged}
      />
      {pwd.modal}
    </div>
  );
}
