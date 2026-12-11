import { useEffect, useState } from "react";
import { ArrowRight, FolderGit2, MessageSquare, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { CommitmentsResponse, CommitmentItem, MemoryItem, WorkProject, WorkUpdate } from "../lib/types";
import { navigateTo } from "../router";
import { factHash, factsForTodosHash, type InspectMemory, type JournalFact, type JournalPage, type OpenMemory } from "./journalContent";
import { MemoryCard } from "./MemoryCard";

const PAGE_SIZE = 30;

export function JournalConversations({ refreshSignal, onInspect }: { refreshSignal: number; onInspect: InspectMemory }) {
  const { t } = useI18n();
  const active = useViewActive();
  const [kind, setKind] = useState<"conversation" | "summary">("conversation");
  const [page, setPage] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<JournalPage<MemoryItem> | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    apiGet<JournalPage<MemoryItem>>(`/api/admin/search?kind=${kind}&limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`, controller.signal)
      .then((res) => { if (!controller.signal.aborted) setResult(res); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, kind, page, refreshSignal, attempt]);

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("交谈")}</h1>
        <SegmentedControl value={kind} ariaLabel={t("类型")} options={[
          { value: "conversation", label: t("交谈") }, { value: "summary", label: t("摘要") },
        ]} onChange={(value) => { setKind(value); setPage(0); }} />
      </header>
      {loading ? <SkeletonList /> : failed ? <Banner tone="bad"
        actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
        {t("交谈加载失败。")}
      </Banner> : result?.items.length ? (
        <div className="space-y-3">
          {result.items.map((item) => <MemoryCard item={item} key={item.id} showDate onInspect={onInspect}
            onDeleted={() => setAttempt((n) => n + 1)} />)}
        </div>
      ) : <EmptyState title={t(kind === "conversation" ? "暂无交谈" : "暂无摘要")}
        icon={<MessageSquare className="h-5 w-5" aria-hidden="true" />} />}
      {(page > 0 || result?.has_more) && <div className="flex justify-between">
        <Button size="sm" disabled={!page || loading} onClick={() => setPage((n) => n - 1)}>{t("上一页")}</Button>
        <Button size="sm" disabled={loading || failed || !result?.has_more} onClick={() => setPage((n) => n + 1)}>{t("下一页")}</Button>
      </div>}
    </div>
  );
}

function StructuredTodos({ category, done }: { category: "my_todos" | "their_commitments"; done: boolean }) {
  const { t, lang } = useI18n();
  const active = useViewActive();
  const [facts, setFacts] = useState<JournalFact[]>([]);
  const [cursor, setCursor] = useState("");
  const [next, setNext] = useState("");
  const [retry, setRetry] = useState(0);
  const [failed, setFailed] = useState(false);
  const [loading, setLoading] = useState(true);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const params = new URLSearchParams({ types: category === "my_todos" ? "todo" : "commitment", limit: "30" });
    params.set("states", done ? "done" : "confirmed");
    if (cursor) params.set("cursor", cursor);
    setLoading(true);
    setFailed(false);
    apiGet<{ hits: JournalFact[]; next_cursor?: string }>(`/api/admin/context/facts?${params}`, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        setFacts(res.hits);
        setNext(res.next_cursor || "");
      })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, category, cursor, done, retry]);

  if (failed) return <Banner tone="warn" actions={<Button size="sm" onClick={() => setRetry((n) => n + 1)}>{t("重试")}</Button>}>
    {t("待办事实加载失败。")}
  </Banner>;
  if (loading && !facts.length) return <SkeletonList count={1} />;
  if (!facts.length) return null;
  return <Card title={t("手记与整理后的待办")}>
    <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
      {facts.map((item) => <li key={item.id}>
        <button type="button" onClick={() => navigateTo(factHash(item.id))}
          className="flex w-full items-center gap-3 py-2.5 text-left hover:text-[var(--accent-fg)]">
          <span className="min-w-0 flex-1 break-words text-sm">{item.statement}</span>
          {item.state === "proposed" && <Badge tone="warn">{t("待确认")}</Badge>}
          <span className="shrink-0 text-xs text-[var(--text-muted)]">{fmtTime(item.event_at, lang)}</span>
          <ArrowRight className="h-4 w-4 shrink-0" aria-hidden="true" />
        </button>
      </li>)}
    </ul>
    {(next || cursor) && <div className="flex justify-end gap-2 pt-2">
      {cursor && <Button size="sm" disabled={loading} onClick={() => setCursor("")}>{t("回到第一页")}</Button>}
      {next && <Button size="sm" disabled={loading} onClick={() => setCursor(next)}>{t("下一页")}</Button>}
    </div>}
  </Card>;
}

export function JournalTodos({ refreshSignal, onOpenMemory }: { refreshSignal: number; onOpenMemory: OpenMemory }) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const active = useViewActive();
  const [category, setCategory] = useState<"my_todos" | "their_commitments">("my_todos");
  const [done, setDone] = useState(false);
  const [page, setPage] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<CommitmentsResponse | null>(null);
  const [saving, setSaving] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    const query = new URLSearchParams({ category, status: done ? "done" : "open", limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) });
    apiGet<CommitmentsResponse>(`/api/commitments?${query}`, controller.signal)
      .then((res) => { if (!controller.signal.aborted) setResult(res); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, attempt, category, done, page, refreshSignal]);

  const toggleDone = async (item: CommitmentItem) => {
    setSaving(true);
    try {
      await apiPost("/api/admin/commitments/toggle", {
        memory_id: item.memory_id, category: item.category, item_key: item.item_key, done: !item.done,
      });
      setAttempt((n) => n + 1);
    } catch (err) {
      showError(err);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("待办")}</h1>
        <Button size="sm" variant="ghost" onClick={() => navigateTo(factsForTodosHash(done))}>
          {t("查看待办事实")}<ArrowRight className="h-4 w-4" aria-hidden="true" />
        </Button>
      </header>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <SegmentedControl value={category} ariaLabel={t("类型")} options={[
          { value: "my_todos", label: t("我的待办") }, { value: "their_commitments", label: t("他人承诺") },
        ]} onChange={(value) => { setCategory(value); setPage(0); }} />
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={done}
          onChange={(e) => { setDone(e.target.checked); setPage(0); }} />{t("已完成")}</label>
      </div>
      <StructuredTodos key={`${category}:${done}:${refreshSignal}`} category={category} done={done} />
      {loading ? <SkeletonList /> : failed ? <Banner tone="bad"
        actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
        {t("待办加载失败。")}
      </Banner> : result?.items.length ? (
        <Card>
          <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
            {result.items.map((item) => (
              <li key={`${item.memory_id}:${item.item_key}`} className="flex flex-wrap items-start justify-between gap-2 py-3 first:pt-0 last:pb-0">
                <div className="min-w-[12rem] flex-1">
                  <p className="m-0 whitespace-pre-wrap break-words text-sm font-medium">{item.text}</p>
                  <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">{fmtTime(item.time, lang)}{item.source ? ` · ${item.source}` : ""}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="ghost" onClick={() => void onOpenMemory(item.memory_id)}>{t("查看原记录")}</Button>
                  <Button size="sm" disabled={saving} onClick={() => void toggleDone(item)}>{t(item.done ? "重新打开" : "标为完成")}</Button>
                </div>
              </li>
            ))}
          </ul>
        </Card>
      ) : <p className="m-0 text-sm text-[var(--text-muted)]">{t("暂无从交谈提取的待办")}</p>}
      {(page > 0 || result?.has_more) && <div className="flex justify-between">
        <Button size="sm" disabled={!page || loading} onClick={() => setPage((n) => n - 1)}>{t("上一页")}</Button>
        <Button size="sm" disabled={loading || failed || !result?.has_more} onClick={() => setPage((n) => n + 1)}>{t("下一页")}</Button>
      </div>}
    </div>
  );
}

interface ProjectEntity {
  id: number;
  name: string;
  last_fact?: { statement: string; event_at: string };
}

interface ProjectDetail {
  project: WorkProject;
  updates: WorkUpdate[];
}

export function JournalProjects({ projectId, refreshSignal, onOpenMemory }: {
  projectId: string | null;
  refreshSignal: number;
  onOpenMemory: OpenMemory;
}) {
  const { t, lang } = useI18n();
  const active = useViewActive();
  const [attempt, setAttempt] = useState(0);
  const [projects, setProjects] = useState<WorkProject[]>([]);
  const [entities, setEntities] = useState<ProjectEntity[]>([]);
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setLoading(true);
    setFailed(false);
    if (projectId) {
      const query = new URLSearchParams({ id: projectId });
      apiGet<ProjectDetail>(`/api/admin/projects/detail?${query}`, signal)
        .then((res) => { if (!signal.aborted) setDetail(res); })
        .catch(() => { if (!signal.aborted) setFailed(true); })
        .finally(() => { if (!signal.aborted) setLoading(false); });
    } else {
      void Promise.allSettled([
        apiGet<{ items: WorkProject[] }>("/api/admin/projects?status=active", signal),
        apiGet<{ entities: ProjectEntity[] }>("/api/admin/context/entities?kind=project&formal=1", signal),
      ]).then(([work, context]) => {
        if (signal.aborted) return;
        if (work.status === "fulfilled") setProjects(work.value.items);
        if (context.status === "fulfilled") setEntities(context.value.entities);
        setFailed(work.status === "rejected" || context.status === "rejected");
        setLoading(false);
      });
    }
    return () => controller.abort();
  }, [active, attempt, projectId, refreshSignal]);

  const project = detail?.project;
  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("项目")}</h1>
        {projectId ? <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/projects")}>{t("返回项目列表")}</Button>
          : <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/context?tab=handoff")}>{t("项目交接")}</Button>}
      </header>
      {failed && <Banner tone="warn" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
        <RefreshCw className="h-4 w-4" aria-hidden="true" />{t("重试")}
      </Button>}>{t("部分项目内容加载失败")}</Banner>}
      {loading ? <SkeletonList /> : projectId ? (!failed && project && detail ? <>
        <Card title={project.display_name || project.name} subtitle={project.last_occurred_at ? fmtTime(project.last_occurred_at, lang) : undefined}>
          {project.goal && <p className="m-0 text-sm text-[var(--text-muted)]">{project.goal}</p>}
          <p className="m-0 mt-2 whitespace-pre-wrap break-words text-sm leading-relaxed">{project.current_summary || project.latest_summary || project.where_to_resume}</p>
          {project.next_steps?.length > 0 && (
            <ul className="mb-0 text-sm">{project.next_steps.map((step, i) => <li key={i}>{step}</li>)}</ul>
          )}
        </Card>
        {detail.updates.map((item) => (
          <Card key={item.id} title={item.title || item.source_name}
            subtitle={`${fmtTime(item.occurred_at, lang)} · ${item.source_name}`}
            actions={item.memory_id && <Button size="sm" onClick={() => void onOpenMemory(item.memory_id as string)}>{t("查看原记录")}</Button>}>
            <p className="m-0 whitespace-pre-wrap break-words text-sm leading-relaxed">{item.summary}</p>
          </Card>
        ))}
      </> : null) : projects.length || entities.length ? (
        <div className="grid gap-3 sm:grid-cols-2">
          {projects.map((item) => (
            <Card key={item.id} title={item.display_name || item.name}
              actions={<Button size="sm" variant="ghost" onClick={() => navigateTo(`#/journal/projects?id=${item.id}`)}>
                {t("查看项目")}<ArrowRight className="h-4 w-4" aria-hidden="true" />
              </Button>}>
              <p className="m-0 whitespace-pre-wrap break-words text-sm leading-relaxed">{item.current_summary || item.latest_summary || item.goal}</p>
              {item.last_occurred_at && <p className="m-0 mt-2 text-xs text-[var(--text-muted)]">{fmtTime(item.last_occurred_at, lang)}</p>}
            </Card>
          ))}
          {entities.map((entity) => (
            <Card key={`entity:${entity.id}`} title={entity.name} actions={<Button size="sm" variant="ghost"
              onClick={() => navigateTo(`#/journal/context?tab=handoff&entity_id=${entity.id}`)}>
              {t("查看项目记录")}<ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Button>}>
              {entity.last_fact && <>
                <p className="m-0 break-words text-sm">{entity.last_fact.statement}</p>
                <p className="mb-0 mt-2 text-xs text-[var(--text-muted)]">{fmtTime(entity.last_fact.event_at, lang)}</p>
              </>}
            </Card>
          ))}
        </div>
      ) : !failed && <EmptyState title={t("暂无项目")} icon={<FolderGit2 className="h-5 w-5" aria-hidden="true" />} />}
    </div>
  );
}
