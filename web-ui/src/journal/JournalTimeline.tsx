import { useEffect, useState, type ReactNode } from "react";
import { BookOpen, FileAudio } from "lucide-react";
import type { ConversationResponse } from "../lib/types";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtClock, speakerName } from "../lib/format";
import type { MemoryItem } from "../lib/types";
import { navigateTo } from "../router";
import { AudioUploadModal } from "./AudioUploadModal";
import { MemoryCard } from "./MemoryCard";
import { TranscriptReading } from "./TranscriptReading";
import { factHash, type InspectMemory, type JournalPage } from "./journalContent";

type FeedEntry = { id: string; occurred_at: string; kind: string; body?: string; source?: string; memory?: MemoryItem };
const LIMIT = 30;
const kinds = [
  ["", "全部类型"], ["project", "项目"], ["dialogue", "对话"], ["recording", "录音记忆"],
  ["todo", "待办"], ["person", "人物"], ["note", "手记"], ["agent", "Agent 上报"],
];

export function TimelineRail<T extends { id: string; occurred_at: string }>({
  entries, render,
}: { entries: T[]; render: (entry: T) => ReactNode }) {
  const { lang } = useI18n();
  const dayLabel = new Intl.DateTimeFormat(lang === "zh" ? "zh-CN" : "en-US", { dateStyle: "full", timeZone: "UTC" });
  return <ol className="m-0 list-none border-l border-[var(--border-hairline)] p-0 pl-4 sm:pl-6">
    {entries.map((entry, index) => {
      const date = entry.occurred_at.slice(0, 10);
      const newDay = date !== entries[index - 1]?.occurred_at.slice(0, 10);
      return <li key={entry.id} className="relative pb-4">
        {newDay && <h2 className="mb-3 text-sm font-semibold">
          {dayLabel.format(new Date(`${date}T12:00:00Z`))}
        </h2>}
        <time dateTime={entry.occurred_at}
          className="relative mb-1.5 block font-mono text-xs tabular-nums text-[var(--text-muted)] before:absolute before:-left-[21px] before:top-1 before:h-2 before:w-2 before:rounded-full before:bg-[var(--accent)] sm:before:-left-[29px]">
          {entry.occurred_at.slice(11, 16)}
        </time>
        {render(entry)}
      </li>;
    })}
  </ol>;
}

/** 整理后的记忆本身不展示原始转写;用户点开后才按需拉取这条记录的原始录音转写。 */
function RecordingTranscript({ memoryId }: { memoryId: string }) {
  const { t, lang } = useI18n();
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [transcript, setTranscript] = useState<MemoryItem[] | null>(null);
  const [truncated, setTruncated] = useState(false);

  async function load() {
    setLoading(true);
    setFailed(false);
    try {
      const res = await apiGet<ConversationResponse>(`/api/admin/conversation?${new URLSearchParams({ id: memoryId })}`);
      setTranscript(res.transcript || []);
      setTruncated(Boolean(res.transcript_truncated));
    } catch {
      setFailed(true);
    } finally {
      setLoading(false);
    }
  }

  function toggle() {
    const next = !open;
    setOpen(next);
    if (next && transcript === null && !loading) void load();
  }

  return <div className="pt-1">
    <Button size="sm" variant="ghost" aria-expanded={open} onClick={toggle}>
      <FileAudio className="h-3.5 w-3.5" aria-hidden="true" />
      <span>{open ? t("收起原始录音转写") : t("查看原始录音转写")}</span>
    </Button>
    {open && <div className="mt-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3">
      {loading ? <SkeletonList count={1} /> : failed ? (
        <Banner tone="warn" actions={<Button size="sm" onClick={() => void load()}>{t("重试")}</Button>}>
          {t("原始录音转写加载失败。")}
        </Banner>
      ) : !transcript || transcript.length === 0 ? (
        <p className="m-0 text-xs text-[var(--text-muted)]">{t("这条记录暂时没有可显示的原始转写。")}</p>
      ) : (
        <ol className="m-0 list-none space-y-2 p-0">
          {transcript.map((seg) => {
            const who = speakerName(seg, t);
            return <li key={seg.id} className="space-y-1">
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                <span className="font-mono">{fmtClock(seg.time, lang)}</span>
                {who && <Badge tone={seg.speaker === "me" ? "accent" : "neutral"}>{who}</Badge>}
              </div>
              <TranscriptReading segment={seg} />
              {seg.has_audio && <AudioPlayer segmentId={seg.id} compact />}
            </li>;
          })}
        </ol>
      )}
      {truncated && <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">{t("只显示最近的 500 句转写。")}</p>}
    </div>}
  </div>;
}

export function JournalTimeline({ view, params, refreshSignal, onInspect, onOpenQuickNote }: {
  view: string; params: URLSearchParams; refreshSignal: number; onInspect: InspectMemory; onOpenQuickNote?: () => void;
}) {
  const { t } = useI18n();
  const active = useViewActive();
  const recordingMode = view === "conversations" || params.get("section") === "transcript";
  const filterKey = params.toString();
  const date = params.get("date") ?? "";
  const source = params.get("source") ?? "";
  const [draft, setDraft] = useState(params.get("q") ?? "");
  const [page, setPage] = useState<{ items: FeedEntry[]; has_more: boolean; key: string } | null>(null);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [sources, setSources] = useState<{ name: string; alias?: string }[]>([]);
  const [uploadOpen, setUploadOpen] = useState(false);

  function setFilters(values: Record<string, string>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    const query = next.toString();
    navigateTo(`#/journal/${view}${query ? `?${query}` : ""}`);
  }

  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    const target = new URLSearchParams(filterKey);
    // Request just the selected page. The filters always apply to the whole store.
    target.set("limit", String(LIMIT));
    target.set("offset", String(offset));
    if (recordingMode) target.set("kind", "recording");
    setLoading(true);
    setFailed(false);
    void apiGet<JournalPage<FeedEntry>>(`/api/admin/journal/timeline?${target}`, abort.signal)
      .then((res) => {
        if (abort.signal.aborted) return;
        setPage((previous) => {
          if (!offset || previous?.key !== filterKey) return { ...res, key: filterKey };
          const seen = new Set(previous.items.map((item) => item.id));
          return { ...res, key: filterKey, items: [...previous.items, ...res.items.filter((item) => !seen.has(item.id))] };
        });
      })
      .catch(() => { if (!abort.signal.aborted) setFailed(true); })
      .finally(() => { if (!abort.signal.aborted) setLoading(false); });
    return () => abort.abort();
  }, [active, attempt, filterKey, recordingMode, refreshSignal, offset]);

  useEffect(() => {
    if (!recordingMode || !active) return;
    const abort = new AbortController();
    void apiGet<{ sources: { name: string; alias?: string; segments: number }[] }>("/api/sources", abort.signal)
      .then((res) => { if (!abort.signal.aborted) setSources(res.sources.filter((row) => row.segments > 0)); })
      .catch(() => undefined);
    return () => abort.abort();
  }, [active, recordingMode, refreshSignal]);

  const items = page?.key === filterKey ? page.items : [];
  const title = view === "conversations" ? t("声音转写") : recordingMode ? t("录音来源") : t("按时间线");
  const hasFilters = ["q", "date", "source", "kind", "topic", "person"].some((key) => params.has(key));

  function manageDay(day: string, device = source) {
    const query = new URLSearchParams({ manage: "1" });
    if (day) query.set("date", day);
    if (recordingMode) query.set("section", "transcript");
    if (device) query.set("source", device);
    navigateTo(`#/journal/timeline?${query}`);
  }

  return <div className="space-y-5">
    <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
      <h1 className="font-editorial text-2xl font-semibold">{title}</h1>
      <div className="flex flex-wrap gap-2">
        {!recordingMode && onOpenQuickNote && <Button size="sm" onClick={onOpenQuickNote}>{t("记一条")}</Button>}
        <Button size="sm" onClick={() => setUploadOpen(true)}>{t("上传音频")}</Button>
        {recordingMode
          ? <Button size="sm" onClick={() => manageDay(date)}>{date ? t("标记说话人") : t("按天查看录音")}</Button>
          : date && <Button size="sm" onClick={() => manageDay(date)}>{t("管理当天记录")}</Button>}
      </div>
    </header>
    <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); setFilters({ q: draft.trim() }); }}>
      <label className="min-w-44 flex-1 text-xs text-[var(--text-muted)]">{t("关键词")}
        <input type="search" value={draft} onChange={(event) => setDraft(event.target.value)}
          className="lk-input mt-1 block w-full text-sm" placeholder={t("搜索时间线")} />
      </label>
      <label className="text-xs text-[var(--text-muted)]">{t("日期")}
        <input type="date" className="lk-input mt-1 block text-sm" value={date}
          onChange={(event) => setFilters({ date: event.target.value })} />
      </label>
      {recordingMode && <label className="text-xs text-[var(--text-muted)]">{t("设备")}
        <select aria-label={t("设备")} className="lk-input mt-1 block max-w-48 text-sm" value={source}
          onChange={(event) => setFilters({ source: event.target.value })}>
          <option value="">{t("全部录音来源")}</option>
          {source && !sources.some((item) => item.name === source) && <option>{source}</option>}
          {sources.map((item) => <option key={item.name} value={item.name}>{item.alias || item.name}</option>)}
        </select>
      </label>}
      <Button type="submit" variant="primary">{t("搜索")}</Button>
      {hasFilters && <Button onClick={() => setFilters({ q: "", date: "", source: "", kind: "", topic: "", person: "" })}>{t("清除筛选")}</Button>}
    </form>
    {!recordingMode && <div className="flex flex-wrap items-center gap-2">
      {["topic", "person"].map((key) => {
        const value = params.get(key);
        return value && <Button size="sm" variant="primary" key={key} onClick={() => setFilters({ [key]: "" })}>
          {key === "topic" ? "#" : "@"}{value} ×
        </Button>;
      })}
      {kinds.map(([key, label]) => {
        const activeKind = params.get("kind") ?? "";
        return <Button size="sm" key={`kind:${key}`} variant={activeKind === key ? "primary" : "ghost"}
          aria-pressed={activeKind === key} onClick={() => setFilters({ kind: key })}>
          {t(label)}
        </Button>;
      })}
    </div>}
    {failed ? <Banner tone="warn" actions={<Button onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
      {t("时间线加载失败。")}
    </Banner> : loading && !items.length ? <SkeletonList count={3} /> : !items.length ?
      <EmptyState icon={recordingMode ? <FileAudio /> : <BookOpen />} title={t("没有匹配的记录")} /> :
      <TimelineRail entries={items} render={(entry) => {
        const item = entry.memory;
        if (item?.kind === "segment") {
          const who = speakerName(item, t);
          return <Card subtitle={[item.source, who].filter(Boolean).join(" · ")}
            actions={<Button size="sm" variant="ghost" onClick={() => manageDay(entry.occurred_at.slice(0, 10), source || item.source)}>
              {t("当天录音与声纹")}
            </Button>}>
            <TranscriptReading segment={item} />
            {item.has_audio && <AudioPlayer segmentId={item.id} compact />}
          </Card>;
        }
        if (item) {
          const card = <MemoryCard item={item} onInspect={onInspect}
            onTagClick={(key, value) => setFilters({ [key]: value })} onDeleted={() => setAttempt((n) => n + 1)} />;
          if (!recordingMode) return card;
          return <div className="space-y-1.5">{card}<RecordingTranscript key={item.id} memoryId={item.id} /></div>;
        }
        return <Card subtitle={entry.source} actions={<Badge>{t(kinds.find(([key]) => key === entry.kind)?.[1] ?? "记忆")}</Badge>}>
          <p className="m-0 whitespace-pre-wrap break-words text-sm">{entry.body}</p>
          {entry.id.startsWith("f:") && <a className="mt-2 inline-block text-xs text-[var(--accent-fg)]"
            href={factHash(Number(entry.id.slice(2)))}>{t("查看依据与历史")}</a>}
        </Card>;
      }} />}
    {page?.has_more && <div className="flex justify-center">
      <Button size="sm" disabled={loading || failed} onClick={() => setOffset((n) => n + LIMIT)}>{t("加载更早的记录")}</Button>
    </div>}
    <AudioUploadModal open={uploadOpen} onClose={() => setUploadOpen(false)}
      onUploaded={() => setAttempt((n) => n + 1)} />
  </div>;
}
