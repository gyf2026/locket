import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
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
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { OnboardingCard } from "../components/OnboardingCard";
import { usePasswordPrompt } from "../components/PasswordPrompt";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtClock, shiftDate, speakerName, todayStr } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { DayResponse, MemoryItem, SegmentsResponse } from "../lib/types";
import { navigateTo } from "../router";
import { AudioUploadModal } from "./AudioUploadModal";
import { BatchTagModal } from "./BatchTagModal";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";
import { MiniCalendarPopover } from "./MiniCalendarPopover";

export interface TimelineViewProps {
  openTranscript: boolean;
  openEnroll?: boolean;
  dateParam: string | null;
  live: LiveStatusState;
  updatedMemory: MemoryItem | null;
  refreshSignal?: number;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
  onOpenQuickNote?: () => void;
}

type KindFilter = "all" | "conversation" | "summary" | "activity" | "observation";

const PAGE_SIZE = 200;

export function TimelineView({
  openTranscript,
  openEnroll = false,
  dateParam,
  live,
  updatedMemory,
  refreshSignal = 0,
  onInspect,
  onOpenQuickNote,
}: TimelineViewProps) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const pwd = usePasswordPrompt();

  const date = useMemo(() => {
    if (dateParam && /^\d{4}-\d{2}-\d{2}$/.test(dateParam)) return dateParam;
    return todayStr();
  }, [dateParam]);

  const [dayError, setDayError] = useState(false);
  const [canDelete, setCanDelete] = useState<boolean | null>(null);
  const [passwordSet, setPasswordSet] = useState(false);
  const dayRequest = useRef(0);
  const transcriptSection = useRef<HTMLElement>(null);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    apiGet<{ can_delete_day: boolean; password_set: boolean }>("/api/admin/session")
      .then((session) => {
        setCanDelete(session.can_delete_day);
        setPasswordSet(session.password_set);
      })
      .catch(showError);
    if (openTranscript) {
      transcriptSection.current?.scrollIntoView({ behavior: "smooth", block: "start" });
      transcriptSection.current?.focus({ preventScroll: true });
    }
    return () => { mounted.current = false; };
  }, [openTranscript, showError]);

  const [day, setDay] = useState<DayResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [kindFilter, setKindFilter] = useState<KindFilter>("all");
  const [organizing, setOrganizing] = useState(false);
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
  const [keepingId, setKeepingId] = useState<string | null>(null);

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
    navigateTo(`#/journal/timeline?${new URLSearchParams({ date: nextDate })}`);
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
    [date, showError],
  );

  useEffect(() => {
    void loadDay(false);
  }, [loadDay]);

  useEffect(() => {
    if (refreshSignal > 0) {
      void loadDay(true);
    }
  }, [refreshSignal, loadDay]);

  useEffect(() => {
    let cancelled = false;
    apiGet<{ items: MemoryItem[] }>("/api/admin/search?kind=profile&limit=1")
      .then((res) => {
        if (!cancelled) setProfilePreview(res.items?.[0] ?? null);
      })
      .catch(() => {
        if (!cancelled) setProfilePreview(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);



  useEffect(() => {
    if (transcriptOpen) {
      void loadSegments(0);
    }
  }, [transcriptOpen, loadSegments]);

  // Apply updates from Inspector Drawer in-place
  useEffect(() => {
    if (!updatedMemory) return;
    setDay((prev) => {
      if (!prev) return prev;
      const replaceIn = (list: MemoryItem[]) =>
        list.map((m) => (m.id === updatedMemory.id ? updatedMemory : m));
      return {
        ...prev,
        conversations: replaceIn(prev.conversations),
        summaries: replaceIn(prev.summaries),
        activities: replaceIn(prev.activities),
        observations: replaceIn(prev.observations),
      };
    });
  }, [updatedMemory]);

  const handleOrganizeNow = async () => {
    setOrganizing(true);
    try {
      const res = await apiPost<{
        ok: boolean;
        summaries: number | null;
        profile?: boolean;
      }>("/api/admin/organize", {});
      const count = res.summaries ?? 0;
      const msg =
        t("整理完成:新增 {0} 条记忆", count) + (res.profile ? t(",画像已更新") : "");
      toast(msg);
      await Promise.all([loadDay(true), live.refreshNow()]);
    } catch (err) {
      showError(err);
    } finally {
      setOrganizing(false);
    }
  };

  const handleDeletedMemory = (id: string) => {
    setDay((prev) => {
      if (!prev) return prev;
      const removeId = (list: MemoryItem[]) => list.filter((m) => m.id !== id);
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
    setKeepingId(segId);
    try {
      await apiPost("/api/admin/keep", { ids: [segId], keep: true });
      setKeptIds((prev) => ({ ...prev, [segId]: true }));
      toast(t("已保存录音,不会被自动删除"));
    } catch (err) {
      showError(err);
    } finally {
      setKeepingId(null);
    }
  };

  const selectedIdsList = useMemo(
    () => segments.filter((s) => selectedSegIds[s.id]).map((s) => s.id),
    [segments, selectedSegIds],
  );
  const speakerInput = useRef<HTMLInputElement>(null);

  const toggleAllSegments = () => {
    if (selectedIdsList.length === segments.length) {
      setSelectedSegIds({});
    } else {
      const next: Record<string, boolean> = {};
      for (const s of segments) next[s.id] = true;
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
          "录入他人的声纹前必须获得对方的明确同意。请确认已获得同意，且所选片段中只有此人发言。声纹将保存在 Locket 主机，用于匹配同一设备的录音。是否录入？",
        ),
        confirmLabel: t("确定"),
      })) {
        try {
          await apiPost("/api/admin/voice/enroll_segments", {
            ids: selectedIdsList,
            person: saved.person,
            consent: true,
          });
          toast(t("已录入设备声纹"));
        } catch (err) {
          showError(err);
        }
      }
      setSpeakerSavedBanner(true);
      setSelectedSegIds({});
      await Promise.all([loadSegments(segmentsOffset), loadDay(true), live.refreshNow()]);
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

  const filteredItems = useMemo(() => {
    if (kindFilter === "all") return allItems;
    return allItems.filter((item) => item.kind === kindFilter);
  }, [allItems, kindFilter]);

  const organizeDisabled =
    organizing ||
    !live.organize?.enabled ||
    live.organize.busy ||
    (!live.organize.pending && !live.organize.refresh_pending);

  const isToday = date === todayStr();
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

  const selectedMemList = useMemo(
    () => filteredItems.filter((item) => selectedMemIds[item.id]).map((item) => item.id),
    [filteredItems, selectedMemIds],
  );

  const toggleAllMemories = () => {
    if (selectedMemList.length === filteredItems.length) {
      setSelectedMemIds({});
    } else {
      const next: Record<string, boolean> = {};
      for (const item of filteredItems) next[item.id] = true;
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
      const replaceIn = (list: MemoryItem[]) => list.map((m) => byId.get(m.id) ?? m);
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

  const counts = day
    ? {
        conv: day.conversations.length,
        sum: day.summaries.length,
        act: day.activities.length,
        obs: day.observations.length,
        me: day.utterances?.me ?? 0,
        other: day.utterances?.other ?? 0,
      }
    : null;

  return (
    <div className="space-y-6">
      <OnboardingCard live={live} />
      {/* Editorial Day Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div className="flex flex-wrap items-center gap-2">
          <div className="w-full sm:w-auto"><MiniCalendarPopover selectedDate={date} onSelectDate={goDate} /></div>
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
            onClick={() => goDate(todayStr())}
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

        <div className="flex flex-wrap items-center gap-2">
          {onOpenQuickNote && (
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
            disabled={organizeDisabled}
            onClick={handleOrganizeNow}
            title={!live.organize?.enabled ? t("先配置记忆整理模型") : undefined}
          >
            {organizing || live.organize?.busy ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            )}
            <span>
              {organizing || live.organize?.busy
                ? t("整理中…")
                : t(live.organize?.error ? "重试整理" : "立即整理")}
            </span>
          </Button>
        </div>
      </header>

      {/* Quiet Digest Bar */}
      {counts && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-3 text-xs text-[var(--text-muted)]">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <span>
              {t("{0}:交谈 {1},摘要 {2},活动 {3},观察 {4}", date, counts.conv, counts.sum, counts.act, counts.obs)}
            </span>
            {(counts.me > 0 || counts.other > 0) && (
              <span className="text-[var(--text-primary)]">
                {t("我 {0} 句 · 他人 {1} 句", counts.me, counts.other)}
              </span>
            )}
          </div>

          {day && (day.topics.length > 0 || day.people.length > 0) && (
            <div className="flex flex-wrap items-center gap-1.5">
              {day.topics.slice(0, 4).map((tp) => (
                <button
                  key={`dt:${tp.name}`}
                  type="button"
                  onClick={() =>
                    navigateTo(`#/journal/context?${new URLSearchParams({ tab: "facts", entity: tp.name })}`)
                  }
                  className="rounded-full bg-[var(--bg-secondary)] px-2 py-0.5 text-xs text-[var(--text-muted)] hover:text-[var(--accent)] cursor-pointer"
                >
                  #{tp.name}
                </button>
              ))}
              {day.people.slice(0, 4).map((p) => (
                <button
                  key={`dp:${p.name}`}
                  type="button"
                  onClick={() =>
                    navigateTo(`#/journal/context?${new URLSearchParams({ tab: "facts", entity: p.name })}`)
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

      {/* Kind filter + batch manage toggle */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl
          className="max-w-full flex-wrap"
          size="sm"
          value={kindFilter}
          onChange={setKindFilter}
          ariaLabel={t("类型")}
          options={[
            { value: "all", label: t("全部") },
            { value: "conversation", label: t("交谈") },
            { value: "summary", label: t("摘要") },
            { value: "activity", label: t("活动") },
            { value: "observation", label: t("观察") },
          ]}
        />

        {filteredItems.length > 0 && (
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

      {batchMode && filteredItems.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-3.5 py-2.5">
          <Button size="sm" onClick={toggleAllMemories}>
            {selectedMemList.length === filteredItems.length ? t("取消全选") : t("全选")}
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

      {/* Main chronological stream */}
      {loading ? (
        <SkeletonList />
      ) : dayError ? (
        <Banner tone="bad" actions={<Button size="sm" onClick={() => void loadDay()}>{t("重新加载")}</Button>}>
          {t("{0} 的记录加载失败。", date)}
        </Banner>
      ) : allItems.length === 0 ? (
        <EmptyState
          icon={<Sparkles className="h-5 w-5" aria-hidden="true" />}
          title={t("这一天")}
          description={t("这一天还没有整理好的记忆。转写会在对话结束几分钟后整理。")}
          action={
            live.organize?.enabled && (live.organize.pending > 0 || live.organize.refresh_pending > 0) ? (
              <Button variant="primary" size="sm" onClick={handleOrganizeNow} disabled={organizing}>
                {t(live.organize?.error ? "重试整理" : "立即整理")}
              </Button>
            ) : undefined
          }
        />
      ) : filteredItems.length === 0 ? (
        <EmptyState
          title={t("没有找到。")}
          description={t("该筛选条件下没有记忆。")}
        />
      ) : (
        <div className="space-y-4">
          {filteredItems.map((item) => (
            <MemoryCard
              key={item.id}
              item={item}
              selectable={batchMode}
              selected={Boolean(selectedMemIds[item.id])}
              onToggleSelect={(id, checked) =>
                setSelectedMemIds((prev) => ({ ...prev, [id]: checked }))
              }
              onInspect={onInspect}
              onDeleted={handleDeletedMemory}
            />
          ))}
        </div>
      )}

      {/* Collapsible Day's Raw Transcript Section */}
      <section ref={transcriptSection} tabIndex={-1} aria-label={t("当天原始转写")} className="scroll-mt-20 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
        <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-3.5 sm:px-5">
          <button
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
            <span>{t("当天原始转写")}</span>
            {counts && (counts.me > 0 || counts.other > 0) && (
              <span className="text-xs font-normal text-[var(--text-muted)]">
                ({t("我 {0} 句 · 他人 {1} 句", counts.me, counts.other)})
              </span>
            )}
          </button>

          <div className="flex items-center gap-2">
            {transcriptOpen && segments.length > 0 && (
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
              <Banner tone="info">{t("说话人已更正，摘要将在下一轮整理时更新。")}</Banner>
            )}

            {labelingOpen && segments.length > 0 && (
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
                    <span className="font-medium">{t("同时录入该录音设备的声纹")}</span>
                    <span className="block text-[var(--text-muted)]">
                      {t("选择单条超过 15 字的单人清晰长句（或多条合计超过 15 字）即可直接登记该设备声纹。")}
                    </span>
                  </span>
                </label>
              </div>
            )}

            {segmentsLoading ? (
              <SkeletonList />
            ) : segmentsError ? (
              <Banner tone="bad" actions={<Button size="sm" onClick={() => void loadSegments(segmentsOffset)}>{t("重新加载")}</Button>}>
                {t("{0} 的转写加载失败。", date)}
              </Banner>
            ) : segments.length === 0 ? (
              <div className="space-y-2 py-6 text-center text-sm text-[var(--text-muted)]">
                <p className="m-0">{t("当天没有原始转写。")}</p>
                {openEnroll && (
                  <p className="m-0 text-xs">
                    {t("可切换上方日期，选择有超过 15 字单人清晰发言的转写片段登记声纹。")}
                  </p>
                )}
                <Button size="sm" onClick={() => void loadSegments(0)}>{t("刷新转写")}</Button>
              </div>
            ) : (
              <div className="space-y-2">
                {segments.map((seg) => {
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
                            {seg.source && <Badge>{seg.source}</Badge>}
                            {seg.heard_by && seg.heard_by.length > 0 && (
                              <Badge>{t("还被 {0} 听到", seg.heard_by.join(t("、")))}</Badge>
                            )}
                          </div>
                          <p className="m-0 whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
                            {seg.text}
                          </p>
                          {seg.has_audio && (() => {
                            const charCount = seg.text.replace(/\s+/g, "").length;
                            const isLongSentence = charCount > 15;
                            return (
                              <div className="flex flex-wrap items-center gap-2 pt-1">
                                <AudioPlayer segmentId={seg.id} compact />
                                <Button
                                  size="sm"
                                  variant={isLongSentence ? "primary" : "default"}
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
                                  disabled={keepingId === seg.id || kept}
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

      {/* Long-Term Profile Preview */}
      {profilePreview && (
        <Card
          className="bg-[var(--bg-secondary)]/30"
          title={
            <span className="inline-flex items-center gap-2 font-editorial text-base">
              <UserCircle2 className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
              <span>{t("长期画像摘要")}</span>
            </span>
          }
          actions={
            <Button
              size="sm"
              variant="ghost"
              onClick={() => navigateTo("#/journal/context?tab=facts&types=preference")}
            >
              {t("查看完整画像")}
            </Button>
          }
        >
          <p className="m-0 line-clamp-3 whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-muted)]">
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
