import { RecordingDownload } from "./RecordingDownload";
import { TranscriptReading } from "./TranscriptReading";
import { PropagationBar } from "./PropagationBar";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { CheckSquare, History, Loader2, MessageSquareText, Pencil, RotateCcw, Sparkles, UserCheck } from "lucide-react";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { Drawer } from "../components/Drawer";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { editorName, fmtClock, fmtTime, kindLabel, speakerName, splitLines, splitTags } from "../lib/format";
import type { ConversationResponse, MemoryDetails, MemoryEditEntry, MemoryItem, PropagationInfo } from "../lib/types";

export type InspectorTab = "transcript" | "correct" | "edit" | "history";

export interface MemoryInspectorDrawerProps {
  item: MemoryItem | null;
  tab: InspectorTab;
  onTabChange: (tab: InspectorTab) => void;
  onClose: () => void;
  onUpdated: (updated: MemoryItem) => void;
}

export function MemoryInspectorDrawer({
  item,
  tab,
  onTabChange,
  onClose,
  onUpdated,
}: MemoryInspectorDrawerProps) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();

  const hasTranscript = item?.kind === "conversation" || item?.kind === "summary";
  const singleSegment = item?.kind === "segment";
  const activeTab: InspectorTab = singleSegment ? "transcript" :
    tab === "transcript" && !hasTranscript ? "correct" : tab;

  // Transcript tab state
  const [transcriptLoading, setTranscriptLoading] = useState(false);
  const [transcript, setTranscript] = useState<MemoryItem[]>([]);
  const [transcriptCursor, setTranscriptCursor] = useState<string | null>(null);
  const [transcriptFailed, setTranscriptFailed] = useState(false);
  const [memoryDetails, setMemoryDetails] = useState<MemoryDetails | undefined>(item?.details);
  const [transcriptView, setTranscriptView] = useState<"polished" | "raw">(
    (item?.details?.polished_transcript?.length ?? 0) > 0 ? "polished" : "raw",
  );
  const transcriptRequest = useRef<AbortController | null>(null);
  const [labelingMode, setLabelingMode] = useState(false);
  const [selectedSegIds, setSelectedSegIds] = useState<Record<string, boolean>>({});
  const [speakerPerson, setSpeakerPerson] = useState("");
  const [alsoEnroll, setAlsoEnroll] = useState(false);
  const [savingSpeaker, setSavingSpeaker] = useState(false);
  const [speakerUpdatedBanner, setSpeakerUpdatedBanner] = useState(false);
  const speakerInputRef = useRef<HTMLInputElement | null>(null);

  // Correct tab state
  const [correctNote, setCorrectNote] = useState("");
  const [correcting, setCorrecting] = useState(false);

  // Edit tab state
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [decisions, setDecisions] = useState("");
  const [myTodos, setMyTodos] = useState("");
  const [theirCommitments, setTheirCommitments] = useState("");
  const [whereField, setWhereField] = useState("");
  const [nextSteps, setNextSteps] = useState("");
  const [topics, setTopics] = useState("");
  const [people, setPeople] = useState("");
  const [reason, setReason] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);

  // History tab state
  const formId = useId();
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState(false);
  const [historyEntries, setHistoryEntries] = useState<MemoryEditEntry[]>([]);
  const [revertingId, setRevertingId] = useState<number | null>(null);
  const [propagation, setPropagation] = useState<PropagationInfo | null>(null);
  const confirmingCloseRef = useRef(false);

  // 关闭前确认未保存的修改
  const editDirty = useMemo(() => {
    if (!item) return false;
    return (
      title !== (item.title ?? "") ||
      body !== (item.body ?? item.text ?? "") ||
      decisions !== (item.details?.decisions ?? []).join("\n") ||
      myTodos !== (item.details?.my_todos ?? []).join("\n") ||
      theirCommitments !== (item.details?.their_commitments ?? []).join("\n") ||
      whereField !== (item.details?.where ?? "") ||
      nextSteps !== (item.details?.next ?? []).join("\n") ||
      topics !== (item.tags?.topic ?? []).join(", ") ||
      people !== (item.tags?.person ?? []).join(", ") ||
      reason.trim() !== "" ||
      correctNote.trim() !== ""
    );
  }, [item, title, body, decisions, myTodos, theirCommitments, whereField, nextSteps, topics, people, reason, correctNote]);

  const requestClose = async () => {
    if (correcting || savingEdit || confirmingCloseRef.current) return;
    if (editDirty) {
      confirmingCloseRef.current = true;
      try {
        const ok = await confirm({
          title: t("放弃未保存的修改？"),
          message: t("关闭后这些修改不会保存。"),
          confirmLabel: t("放弃修改"),
          danger: true,
        });
        if (!ok) return;
      } finally {
        confirmingCloseRef.current = false;
      }
    }
    onClose();
  };

  // 切换记忆或切换页签时会连续发起请求;只让最后一次请求写回。
  const loadSeq = useRef(0);

  // item 身份会随 onUpdated 变化（内容更新），但那不是「换了一条记忆」。
  // 表单只在换记忆或显式 bump 版本号时重新同步，转写/历史也只在换记忆、换页签或 bump 时拉取。
  const itemId = item?.id ?? null;
  const currentItemId = useRef(itemId);
  currentItemId.current = itemId;
  const [syncVersion, setSyncVersion] = useState(0);
  // Sync structured edit form whenever item changes
  useEffect(() => {
    if (!item) return;
    setTitle(item.title ?? "");
    setBody(item.body ?? item.text ?? "");
    setDecisions((item.details?.decisions ?? []).join("\n"));
    setMyTodos((item.details?.my_todos ?? []).join("\n"));
    setTheirCommitments((item.details?.their_commitments ?? []).join("\n"));
    setWhereField(item.details?.where ?? "");
    setNextSteps((item.details?.next ?? []).join("\n"));
    setTopics((item.tags?.topic ?? []).join(", "));
    setPeople((item.tags?.person ?? []).join(", "));
    setReason("");
    setCorrectNote("");
  }, [itemId, syncVersion]);

  // 只有换了一条记忆才重置说话人标注状态和「说话人已更正」横幅。
  const prevItemId = useRef<string | null>(null);
  useEffect(() => {
    if (prevItemId.current === itemId) return;
    prevItemId.current = itemId;
    setLabelingMode(false);
    setSelectedSegIds({});
    setSpeakerPerson("");
    setAlsoEnroll(false);
    setSpeakerUpdatedBanner(false);
    setPropagation(null);
    setMemoryDetails(item?.details);
    setTranscriptView((item?.details?.polished_transcript?.length ?? 0) > 0 ? "polished" : "raw");
  }, [itemId]);

  const loadTranscript = useCallback(async (memoryId: string, cursor?: string | null) => {
    transcriptRequest.current?.abort();
    const request = new AbortController();
    transcriptRequest.current = request;
    setTranscriptLoading(true);
    setTranscriptFailed(false);
    if (!cursor) {
      setTranscript([]);
      setTranscriptCursor(null);
    }
    const params = new URLSearchParams({ id: memoryId });
    if (cursor) params.set("cursor", cursor);
    try {
      const res = await apiGet<ConversationResponse>(`/api/admin/conversation/transcript?${params}`, request.signal);
      if (request.signal.aborted) return;
      setTranscript((previous) => cursor ? [...previous, ...res.transcript] : res.transcript);
      setTranscriptCursor(res.next_cursor ?? null);
      if (res.memory?.details) {
        setMemoryDetails(res.memory.details);
        if (!cursor && (res.memory.details.polished_transcript?.length ?? 0) > 0) {
          setTranscriptView("polished");
        }
      }
    } catch {
      if (!request.signal.aborted) setTranscriptFailed(true);
    } finally {
      if (!request.signal.aborted) setTranscriptLoading(false);
    }
  }, []);

  const loadHistory = useCallback(async (memoryId: string) => {
    const seq = ++loadSeq.current;
    setHistoryLoading(true);
    setHistoryError(false);
    try {
      const res = await apiGet<{ history: MemoryEditEntry[] }>(
        `/api/admin/memories/history?${new URLSearchParams({ id: memoryId })}`,
      );
      if (seq !== loadSeq.current) return;
      setHistoryEntries(res.history || []);
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setHistoryError(true);
      showError(err);
      setHistoryEntries([]);
    } finally {
      if (seq === loadSeq.current) setHistoryLoading(false);
    }
  }, [showError]);

  useEffect(() => {
    if (!itemId) return;
    if (activeTab === "transcript" && hasTranscript) {
      void loadTranscript(itemId);
      return () => transcriptRequest.current?.abort();
    }
    if (activeTab === "history") void loadHistory(itemId);
  }, [itemId, activeTab, hasTranscript, loadTranscript, loadHistory]);

  const tabOptions = useMemo(() => {
    const opts: Array<{ value: InspectorTab; label: React.ReactNode }> = [];
    if (hasTranscript) {
      opts.push({
        value: "transcript",
        label: (
          <span className="inline-flex items-center gap-1.5">
            <MessageSquareText className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("原文")}</span>
          </span>
        ),
      });
    }
    opts.push(
      {
        value: "correct",
        label: (
          <span className="inline-flex items-center gap-1.5">
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("智能纠正")}</span>
          </span>
        ),
      },
      {
        value: "edit",
        label: (
          <span className="inline-flex items-center gap-1.5">
            <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("编辑")}</span>
          </span>
        ),
      },
      {
        value: "history",
        label: (
          <span className="inline-flex items-center gap-1.5">
            <History className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("修改历史")}</span>
          </span>
        ),
      },
    );
    return opts;
  }, [hasTranscript, t]);

  const selectedIdsList = useMemo(
    () => transcript.filter((seg) => selectedSegIds[seg.id]).map((seg) => seg.id),
    [transcript, selectedSegIds],
  );

  const toggleAllSegments = () => {
    if (selectedIdsList.length === Math.min(transcript.length, 500)) {
      setSelectedSegIds({});
    } else {
      const next: Record<string, boolean> = {};
      for (const seg of transcript.slice(0, 500)) next[seg.id] = true;
      setSelectedSegIds(next);
    }
  };

  const handleLabelSegments = async () => {
    if (!item) return;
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
      if (currentItemId.current !== item.id) return;
      setSelectedSegIds({});
      setSpeakerUpdatedBanner(true);
      const selected = new Set(selectedIdsList);
      const label = saved.person === "me" ? "me" : `person:${saved.person}`;
      setTranscript((previous) => previous.map((segment) => selected.has(segment.id)
        ? { ...segment, speaker: saved.person === "me" ? "me" : "other", speaker_label: label, speaker_confirmed: true }
        : segment));
      const response = await apiGet<{ items: MemoryItem[] }>(`/api/admin/items?${new URLSearchParams({ ids: item.id })}`);
      if (currentItemId.current === item.id && response.items[0]) onUpdated(response.items[0]);

    } catch (err) {
      showError(err);
    } finally {
      setSavingSpeaker(false);
    }
  };

  const handleCorrectSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!item) return;
    const note = correctNote.trim();
    if (!note) return;
    setCorrecting(true);
    try {
      const updated = await apiPost<MemoryItem>("/api/admin/memories/correct", {
        id: item.id,
        note,
      });
      toast(t("已纠正"));
      setCorrectNote("");
      setPropagation(updated.propagation ?? null);
      onUpdated(updated);
      setSyncVersion((v) => v + 1);
    } catch (err) {
      showError(err);
    } finally {
      setCorrecting(false);
    }
  };

  const handleEditSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!item) return;
    const payload: Record<string, unknown> = {
      id: item.id,
      title: title.trim(),
      text: body.trim(),
      topics: splitTags(topics),
      people: splitTags(people),
      reason: reason.trim(),
    };
    if (item.kind === "conversation" || item.kind === "summary") {
      payload.decisions = splitLines(decisions);
      payload.my_todos = splitLines(myTodos);
      payload.their_commitments = splitLines(theirCommitments);
    } else if (item.kind === "activity") {
      payload.where = whereField.trim();
      payload.next_steps = splitLines(nextSteps);
    }

    setSavingEdit(true);
    try {
      const updated = await apiPost<MemoryItem>("/api/admin/memories/update", payload);
      toast(t("已保存,可以在修改历史里恢复"));
      setPropagation(updated.propagation ?? null);
      onUpdated(updated);
      setSyncVersion((v) => v + 1);
    } catch (err) {
      showError(err);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleRevert = async (editId: number) => {
    if (!item || revertingId !== null) return;
    const ok = await confirm({
      title: t("恢复到修改前"),
      message: t("恢复到这次修改之前的内容?当前内容会进入修改历史。"),
      confirmLabel: t("恢复到修改前"),
    });
    if (!ok) return;
    setRevertingId(editId);
    try {
      const updated = await apiPost<MemoryItem>("/api/admin/memories/revert", {
        id: item.id,
        edit_id: editId,
      });
      toast(t("已保存,可以在修改历史里恢复"));
      onUpdated(updated);
      setSyncVersion((v) => v + 1);
      await loadHistory(item.id);
    } catch (err) {
      showError(err);
    } finally {
      setRevertingId(null);
    }
  };

  return (
    <Drawer
      open={item !== null}
      closeOnEscape={!correcting && !savingEdit}
      onClose={requestClose}
      widthClass="max-w-2xl"
      title={
        item ? (
          <div className="min-w-0 space-y-0.5">
            <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
              <Badge tone="accent">{kindLabel(item.kind, t)}</Badge>
              <span>{fmtTime(item.time, lang)}</span>
            </div>
            <div className="font-editorial truncate text-lg font-semibold text-[var(--text-primary)]">
              {(item.source_kind === "agent" ? item.display_title : item.title) || t("记忆详情")}
            </div>
          </div>
        ) : (
          t("记忆详情")
        )
      }
      footer={
        // 页脚常驻：没有操作按钮的页签也渲染一个「关闭」，内容区高度不随页签跳动。
        item && activeTab === "correct" ? (
          <>
            <Button disabled={correcting} onClick={requestClose}>{t("取消")}</Button>
            <Button
              type="submit"
              form="lk-inspector-correct"
              variant="primary"
              disabled={correcting || !correctNote.trim()}
            >
              <Sparkles className="h-4 w-4" aria-hidden="true" />
              <span>{correcting ? t("正在纠正…") : t("提交纠正")}</span>
            </Button>
          </>
        ) : item && activeTab === "edit" ? (
          <>
            <Button disabled={savingEdit} onClick={requestClose}>{t("取消")}</Button>
            <Button
              type="submit"
              form="lk-inspector-edit"
              variant="primary"
              disabled={savingEdit || !body.trim() || !editDirty}
            >
              <span>{savingEdit ? t("正在保存…") : t("保存")}</span>
            </Button>
          </>
        ) : (
          <Button onClick={requestClose}>{t("关闭窗口")}</Button>
        )
      }
    >
      {item && (
        <div className="space-y-4">
          <PropagationBar
            info={propagation}
            excludeMemoryId={item.id}
            onDismiss={() => setPropagation(null)}
            onChanged={() => {
              void apiGet<{ items: MemoryItem[] }>(`/api/admin/items?${new URLSearchParams({ ids: item.id })}`)
                .then((res) => { if (currentItemId.current === item.id && res.items[0]) onUpdated(res.items[0]); })
                .catch(() => {});
              if (activeTab === "transcript" && hasTranscript) void loadTranscript(item.id);
              if (activeTab === "history") void loadHistory(item.id);
            }}
          />
          {singleSegment ? <div className="space-y-3">
            <TranscriptReading key={item.id} segment={item} />
            {item.has_audio && <AudioPlayer segmentId={item.id} />}
          </div> : (
            <div className="max-w-full overflow-x-auto lk-nav-scroll">
              <SegmentedControl
                value={activeTab}
                onChange={onTabChange}
                options={tabOptions}
                size="sm"
                ariaLabel={t("记忆详情")}
              />
            </div>
          )}

          {/* Tab 1: Transcript */}
          {activeTab === "transcript" && hasTranscript && (() => {
            const polishedBlocks = memoryDetails?.polished_transcript ?? [];
            const showPolished = !labelingMode && polishedBlocks.length > 0 && transcriptView === "polished";
            return (
            <div role="tabpanel" className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  {polishedBlocks.length > 0 && !labelingMode && (
                    <SegmentedControl
                      value={transcriptView}
                      ariaLabel={t("整理稿")}
                      options={[
                        { value: "polished", label: t("整理稿") },
                        { value: "raw", label: t("原始转写") },
                      ]}
                      onChange={(v) => setTranscriptView(v as "polished" | "raw")}
                    />
                  )}
                  <div className="text-xs text-[var(--text-muted)]">
                    {showPolished
                      ? `${t("整理稿")} · ${polishedBlocks.length} · ${t("已按语义自然衔接，音频对应大致区间")}`
                      : `${t("整理后文字记录")} · ${transcript.length} · ${transcript.some(s => s.original_text)
                        ? t("含已校对片段，未修订处保留原文") : t("当前已加载片段为原始转写")}`}
                  </div>
                </div>
                <RecordingDownload key={item.id} id={item.id} />
                <Button
                  size="sm"
                  variant={labelingMode ? "primary" : "default"}
                  onClick={() => {
                    const next = !labelingMode;
                    setLabelingMode(next);
                    if (next) setTranscriptView("raw");
                  }}
                >
                  <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("标记说话人")}</span>
                </Button>
              </div>

              {speakerUpdatedBanner && (
                <Banner tone="info">{t("说话人已更正，下一轮整理将更新未手动编辑的摘要。已编辑的摘要请在纠正或修改中同步调整。")}</Banner>
              )}

              {labelingMode && (
                <div className="space-y-3 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/55 p-3.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <Button size="sm" onClick={toggleAllSegments}>
                      <CheckSquare className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("全选／取消全选")}</span>
                    </Button>
                    <input
                      ref={speakerInputRef}
                      type="text"
                      value={speakerPerson}
                      onChange={(e) => setSpeakerPerson(e.target.value)}
                      placeholder={t("姓名或「我」")}
                      className="lk-input min-w-40 flex-1 text-sm"
                    />
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={savingSpeaker}
                      onClick={handleLabelSegments}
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

              {showPolished ? (
                <div className="space-y-2.5">
                  {polishedBlocks.map((block, index) => {
                    const startClock = block.started_at ? fmtClock(block.started_at, lang) : "";
                    const endClock = block.ended_at ? fmtClock(block.ended_at, lang) : "";
                    const timeRange = startClock && endClock && startClock !== endClock
                      ? `${startClock}–${endClock}`
                      : startClock || endClock;
                    const audioTarget = block.audio_segment_id ?? block.start_segment_id;
                    return (
                      <div
                        key={`${block.start_segment_id}-${index}`}
                        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 space-y-1.5"
                      >
                        <div className="flex flex-wrap items-center gap-1.5 text-xs">
                          {timeRange && <span className="font-mono text-[var(--text-muted)]">{timeRange}</span>}
                          {block.speaker && (
                            <Badge tone={block.speaker === "我" ? "accent" : "neutral"}>{block.speaker}</Badge>
                          )}
                        </div>
                        <p className="m-0 whitespace-pre-wrap break-words text-sm leading-relaxed text-[var(--text-primary)]">
                          {block.text}
                        </p>
                        {block.has_audio && audioTarget && (
                          <div className="pt-1">
                            <AudioPlayer segmentId={audioTarget} compact />
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ) : transcriptFailed && (
                <Banner tone="warn" actions={<Button size="sm" onClick={() => itemId && void loadTranscript(itemId, transcriptCursor)}>
                  {t("重试")}
                </Button>}>{t("原始录音转写加载失败。")}</Banner>
              )}
              {!showPolished && (transcriptLoading && !transcript.length ? (
                <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
                  <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                  <span>{t("加载中…")}</span>
                </div>
              ) : transcript.length === 0 ? !transcriptFailed && (
                <div className="rounded-lg border border-dashed border-[var(--border-hairline)] p-6 text-center text-sm text-[var(--text-muted)]">
                  {t("这条记忆没有对应的原始转写。")}
                </div>
              ) : (
                <div className="space-y-2.5">
                  {transcript.map((seg) => {
                    const who = speakerName(seg, t);
                    const clock = fmtClock(seg.time, lang);
                    const checked = Boolean(selectedSegIds[seg.id]);
                    return (
                      <div
                        key={seg.id}
                        className={`rounded-xl border p-3 transition-colors ${
                          checked
                            ? "border-[var(--accent)] bg-[var(--accent-soft)]/35"
                            : "border-[var(--border-hairline)] bg-[var(--bg-canvas)]"
                        }`}
                      >
                        <div className="flex items-start gap-2.5">
                          {labelingMode && (
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={!checked && selectedIdsList.length >= 500}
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
                            <TranscriptReading key={seg.text} segment={seg} />
                            {seg.has_audio && (() => {
                              const charCount = (seg.text ?? "").replace(/\s+/g, "").length;
                              const isLongSentence = charCount > 15;
                              return (
                                <div className="flex flex-wrap items-center gap-2 pt-1">
                                  <AudioPlayer segmentId={seg.id} compact />
                                  <Button
                                    size="sm"
                                    variant={isLongSentence ? "primary" : "default"}
                                    disabled={!checked && selectedIdsList.length >= 500}
                                    title={
                                      isLongSentence
                                        ? t("长句可直接登记声纹")
                                        : t("选择多条合计超过 15 字或选长句")
                                    }
                                    onClick={() => {
                                      setLabelingMode(true);
                                      setAlsoEnroll(true);
                                      setSelectedSegIds((prev) => ({ ...prev, [seg.id]: true }));
                                      requestAnimationFrame(() => speakerInputRef.current?.focus());
                                    }}
                                  >
                                    <UserCheck className="h-3.5 w-3.5" aria-hidden="true" />
                                    <span>{t("登记声纹")}</span>
                                  </Button>
                                </div>
                              );
                            })()}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                  {transcriptCursor && !transcriptFailed && <Button
                    size="sm" disabled={transcriptLoading || savingSpeaker}
                    onClick={() => itemId && void loadTranscript(itemId, transcriptCursor)}>
                    {t(transcriptLoading ? "加载中…" : "加载更早的转写")}
                  </Button>}
                </div>
              ))}
            </div>
            );
          })()}

          {/* Tab 2: Natural-language correction */}
          {activeTab === "correct" && (
            <form id="lk-inspector-correct" role="tabpanel" onSubmit={handleCorrectSubmit} className="space-y-4">
              <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/45 p-3 text-xs leading-relaxed text-[var(--text-muted)]">
                {(item.source_kind === "agent" ? item.display_title : item.title) &&
                  <div className="font-medium text-[var(--text-primary)]">
                    {item.source_kind === "agent" ? item.display_title : item.title}
                  </div>}
                <div className="mt-1 line-clamp-4 whitespace-pre-wrap break-words">
                  {item.source_kind === "agent" ? item.display_summary || t("暂无整理后的摘要") : item.body || item.text}
                </div>
              </div>

              <div className="space-y-1.5">
                <label htmlFor={`${formId}-correct`} className="block text-sm font-medium text-[var(--text-primary)]">
                  {t("智能纠正")}
                </label>
                <textarea
                  id={`${formId}-correct`}
                  rows={4}
                  maxLength={1000}
                  value={correctNote}
                  onChange={(e) => setCorrectNote(e.target.value)}
                  placeholder={t("说说哪里需要改")}
                  className="lk-input w-full resize-y text-sm"
                />
              </div>

            </form>
          )}

          {/* Tab 3: Structured edit */}
          {activeTab === "edit" && (
            <form id="lk-inspector-edit" role="tabpanel" onSubmit={handleEditSubmit} className="space-y-3.5">
              <div className="space-y-1">
                <label htmlFor={`${formId}-title`} className="block text-xs font-medium text-[var(--text-muted)]">{t("标题")}</label>
                <input
                  id={`${formId}-title`}
                  type="text"
                  value={title}
                  onChange={(e) => setTitle(e.target.value)}
                  className="lk-input w-full text-sm"
                />
              </div>

              <div className="space-y-1">
                <label htmlFor={`${formId}-body`} className="block text-xs font-medium text-[var(--text-muted)]">{t("正文")}</label>
                <textarea
                  id={`${formId}-body`}
                  rows={5}
                  value={body}
                  onChange={(e) => setBody(e.target.value)}
                  className="lk-input w-full resize-y text-sm leading-relaxed"
                />
              </div>

              {(item.kind === "conversation" || item.kind === "summary") && (
                <>
                  <div className="space-y-1">
                    <label htmlFor={`${formId}-decisions`} className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("决定")}
                    </label>
                    <textarea
                      id={`${formId}-decisions`}
                      rows={2}
                      value={decisions}
                      onChange={(e) => setDecisions(e.target.value)}
                      placeholder={t("每行一项")}
                      className="lk-input w-full resize-y text-sm"
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor={`${formId}-todos`} className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("我的待办")}
                    </label>
                    <textarea
                      id={`${formId}-todos`}
                      rows={2}
                      value={myTodos}
                      onChange={(e) => setMyTodos(e.target.value)}
                      placeholder={t("每行一项")}
                      className="lk-input w-full resize-y text-sm"
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor={`${formId}-commitments`} className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("对方答应")}
                    </label>
                    <textarea
                      id={`${formId}-commitments`}
                      rows={2}
                      value={theirCommitments}
                      onChange={(e) => setTheirCommitments(e.target.value)}
                      placeholder={t("每行一项")}
                      className="lk-input w-full resize-y text-sm"
                    />
                  </div>
                </>
              )}

              {item.kind === "activity" && (
                <>
                  <div className="space-y-1">
                    <label htmlFor={`${formId}-where`} className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("在哪里接着做")}
                    </label>
                    <input
                      id={`${formId}-where`}
                      type="text"
                      value={whereField}
                      onChange={(e) => setWhereField(e.target.value)}
                      placeholder={t("项目路径、仓库或链接")}
                      className="lk-input w-full font-mono text-sm"
                    />
                  </div>
                  <div className="space-y-1">
                    <label htmlFor={`${formId}-next`} className="block text-xs font-medium text-[var(--text-muted)]">
                      {t("下一步")}
                    </label>
                    <textarea
                      id={`${formId}-next`}
                      rows={2}
                      value={nextSteps}
                      onChange={(e) => setNextSteps(e.target.value)}
                      placeholder={t("每行一项")}
                      className="lk-input w-full resize-y text-sm"
                    />
                  </div>
                </>
              )}

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="space-y-1">
                  <label htmlFor={`${formId}-topics`} className="block text-xs font-medium text-[var(--text-muted)]">{t("主题")}</label>
                  <input
                    id={`${formId}-topics`}
                    type="text"
                    value={topics}
                    onChange={(e) => setTopics(e.target.value)}
                    placeholder={t("用逗号分开")}
                    className="lk-input w-full text-sm"
                  />
                </div>
                <div className="space-y-1">
                  <label htmlFor={`${formId}-people`} className="block text-xs font-medium text-[var(--text-muted)]">{t("人物")}</label>
                  <input
                    id={`${formId}-people`}
                    type="text"
                    value={people}
                    onChange={(e) => setPeople(e.target.value)}
                    placeholder={t("用逗号分开")}
                    className="lk-input w-full text-sm"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label htmlFor={`${formId}-reason`} className="block text-xs font-medium text-[var(--text-muted)]">{t("理由")}</label>
                <input
                  id={`${formId}-reason`}
                  type="text"
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder={t("为什么改(可不填)")}
                  className="lk-input w-full text-sm"
                />
              </div>

            </form>
          )}

          {/* Tab 4: Edit history */}
          {activeTab === "history" && (
            <div role="tabpanel" className="space-y-3">
              {historyLoading ? (
                <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
                  <Loader2 className="h-4 w-4 motion-safe:animate-spin" aria-hidden="true" />
                  <span>{t("加载中…")}</span>
                </div>
              ) : historyError ? (
                <Banner
                  tone="warn"
                  actions={
                    <Button size="sm" onClick={() => item && void loadHistory(item.id)}>
                      {t("重试")}
                    </Button>
                  }
                >
                  {t("修改历史加载失败")}
                </Banner>
              ) : historyEntries.length === 0 ? (
                <div className="rounded-lg border border-dashed border-[var(--border-hairline)] p-6 text-center text-sm text-[var(--text-muted)]">
                  {t("没有修改记录。")}
                </div>
              ) : (
                <div className="space-y-3">
                  {historyEntries.map((entry) => (
                    <div
                      key={entry.id}
                      className="space-y-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                          <Badge>{editorName(entry.editor, t)}</Badge>
                          <span>{fmtTime(entry.at, lang)}</span>
                        </div>
                        <Button
                          size="sm"
                          disabled={revertingId !== null}
                          onClick={() => handleRevert(entry.id)}
                        >
                          <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("恢复到修改前")}</span>
                        </Button>
                      </div>

                      {entry.reason && (
                        <div className="text-xs text-[var(--text-muted)]">
                          <span className="font-medium">{t("理由")}: </span>
                          <span>{entry.reason}</span>
                        </div>
                      )}

                      <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/45 p-2.5 text-xs space-y-1">
                        <div className="font-medium text-[var(--text-muted)]">{t("修改前:")}</div>
                        {entry.before.title && (
                          <div className="font-editorial text-sm font-semibold text-[var(--text-primary)]">
                            {entry.before.title}
                          </div>
                        )}
                        <div className="whitespace-pre-wrap break-words text-[var(--text-primary)]">
                          {entry.before.text}
                        </div>
                        {(entry.before.tags?.topic?.length || entry.before.tags?.person?.length) && (
                          <div className="flex flex-wrap gap-1 pt-1 text-xs text-[var(--text-muted)]">
                            {entry.before.tags?.topic?.map((tag) => (
                              <span key={`ht:${tag}`}>#{tag}</span>
                            ))}
                            {entry.before.tags?.person?.map((p) => (
                              <span key={`hp:${p}`}>@{p}</span>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </Drawer>
  );
}
