import { useEffect, useState } from "react";
import { ArrowRight, FolderGit2, RefreshCw } from "lucide-react";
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
import type { CommitmentsResponse, CommitmentItem, WorkProject, WorkUpdate } from "../lib/types";
import { navigateTo } from "../router";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { commitmentEntryId, factDisplayText, factHash, factsForTodosHash, memoryTone, projectUpdateEntryId, type JournalFact, type OpenMemory } from "./journalContent";
import { AgentSummary } from "./AgentDialogueCard";
import { TimelineRail } from "./JournalTimeline";

const PAGE_SIZE = 30;

function StructuredTodos({ category, done }: { category: "my_todos" | "their_commitments"; done: boolean }) {
  const { t, lang } = useI18n();
  const active = useViewActive();
  const { isHidden } = useMemoryVisibility();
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
  if (!facts.length && !next && !cursor) return null;
  return <Card title={t("手记与整理后的待办")}>
    <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
      {facts.filter((item) => !isHidden(`fact:${item.id}`)).map((item) => <li key={item.id} className="flex items-center gap-2">
        <button type="button" onClick={() => navigateTo(factHash(item.id))}
          className="flex min-w-0 flex-1 flex-wrap items-center gap-3 py-2.5 text-left hover:text-[var(--accent-fg)]">
          <Badge tone={memoryTone("todo")}>{t("待办")}</Badge>
          <span className="min-w-0 flex-1 wrap-anywhere text-sm">{factDisplayText(item, t("暂无整理后的摘要"))}</span>
          {item.state === "proposed" && <Badge tone="warn">{t("待确认")}</Badge>}
          <span className="shrink-0 text-xs text-[var(--text-muted)]">{fmtTime(item.event_at, lang)}</span>
          <ArrowRight className="h-4 w-4 shrink-0" aria-hidden="true" />
        </button>
        <HideMemoryButton id={`fact:${item.id}`} label={factDisplayText(item, t("待办"))} />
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
  const { isHidden } = useMemoryVisibility();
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

  const items = (result?.items ?? []).filter((item) => !isHidden(commitmentEntryId(item)));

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
      </Banner> : items.length ? (
        <Card>
          <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
            {items.map((item) => (
              <li key={`${item.memory_id}:${item.item_key}`} className="flex flex-wrap items-start justify-between gap-2 py-3 first:pt-0 last:pb-0">
                <div className="min-w-0 flex-1">
                  <p className="m-0 whitespace-pre-wrap wrap-anywhere text-sm font-medium"><Badge tone={memoryTone("todo")}>{t("待办")}</Badge> {item.text}</p>
                  <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">{fmtTime(item.time, lang)}{item.source ? ` · ${item.source}` : ""}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button size="sm" variant="ghost" onClick={() => void onOpenMemory(item.memory_id)}>{t("查看原记录")}</Button>
                  <Button size="sm" disabled={saving} onClick={() => void toggleDone(item)}>{t(item.done ? "重新打开" : "标为完成")}</Button>
                  <HideMemoryButton id={commitmentEntryId(item)} label={item.text} />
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
  last_fact?: { id: number; statement: string; display_statement?: string; event_at: string };
}

interface ProjectDetail {
  project: WorkProject;
  updates: WorkUpdate[];
  has_more?: boolean;
}

export function JournalProjects({ projectId, refreshSignal, onOpenMemory }: {
  projectId: string | null;
  refreshSignal: number;
  onOpenMemory: OpenMemory;
}) {
  const { t, lang } = useI18n();
  const active = useViewActive();
  const { isHidden } = useMemoryVisibility();
  const [attempt, setAttempt] = useState(0);
  const [projects, setProjects] = useState<WorkProject[]>([]);
  const [entities, setEntities] = useState<ProjectEntity[]>([]);
  const [projectPage, setProjectPage] = useState(0);
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [history, setHistory] = useState<{ name: string; items: JournalFact[]; has_more: boolean } | null>(null);
  const contextId = projectId?.startsWith("entity:") ? projectId.slice(7) : "";

  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const signal = controller.signal;
    setLoading(true);
    setFailed(false);
    if (contextId) {
      const query = new URLSearchParams({ id: contextId, limit: "30", offset: String(projectPage * 30) });
      apiGet<{ name: string; items: JournalFact[]; has_more: boolean }>(`/api/admin/journal/project-history?${query}`, signal)
        .then((data) => { if (!signal.aborted) setHistory(data); })
        .catch(() => { if (!signal.aborted) setFailed(true); })
        .finally(() => { if (!signal.aborted) setLoading(false); });
    } else if (projectId) {
      const query = new URLSearchParams({ id: projectId, limit: "30", offset: String(projectPage * 30) });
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
  }, [active, attempt, contextId, projectId, projectPage, refreshSignal]);

  const project = detail?.project;
  const historyItems = (history?.items ?? []).filter((item) => !isHidden(`fact:${item.id}`));
  const projectCards = [...projects.map((item) => ({
    id: String(item.id), title: item.display_name || item.name, time: item.last_occurred_at,
    summary: item.display_summary,
  })), ...entities.map((item) => ({
    id: `entity:${item.id}`, title: item.name, time: item.last_fact?.event_at,
    summary: item.last_fact && !isHidden(`fact:${item.last_fact.id}`) ? factDisplayText(item.last_fact, "") : undefined,
  }))].filter((item) => !isHidden(`project:${item.id}`))
    .sort((a, b) => Date.parse(b.time || "1970-01-01") - Date.parse(a.time || "1970-01-01"));
  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{contextId && history?.name ? history.name : t("项目")}</h1>
        {projectId ? <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/projects")}>{t("返回项目列表")}</Button>
          : <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/context?tab=handoff")}>{t("项目交接")}</Button>}
      </header>
      {failed && <Banner tone="warn" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
        <RefreshCw className="h-4 w-4" aria-hidden="true" />{t("重试")}
      </Button>}>{t("部分项目内容加载失败")}</Banner>}
      {loading ? <SkeletonList /> : contextId ? history && !failed && <>
        {historyItems.length ? <TimelineRail
          entries={historyItems.map((item) => ({ ...item, id: String(item.id), occurred_at: item.event_at }))}
          render={(item) => <Card actions={<>
            <Badge tone={memoryTone("project")}>{t("项目")}</Badge>
            <HideMemoryButton id={`fact:${item.id}`} label={factDisplayText(item, t("项目"))} />
          </>}><a className="block wrap-anywhere text-sm hover:underline" href={factHash(Number(item.id))}>
            {factDisplayText(item, t("暂无整理后的摘要"))}
          </a></Card>} /> : <EmptyState title={t("没有匹配的记录")} />}
        {(projectPage > 0 || history.has_more) && <div className="flex justify-end gap-2">
          <Button size="sm" disabled={!projectPage} onClick={() => setProjectPage((n) => n - 1)}>{t("上一页")}</Button>
          <Button size="sm" disabled={!history.has_more} onClick={() => setProjectPage((n) => n + 1)}>{t("下一页")}</Button>
        </div>}
      </> : projectId ? (!failed && project && detail ? <>
        <Card title={project.display_name || project.name} subtitle={project.last_occurred_at ? fmtTime(project.last_occurred_at, lang) : undefined}>
          <AgentSummary summary={project.display_summary} />
        </Card>
        <TimelineRail entries={detail.updates.filter((item) => !isHidden(projectUpdateEntryId(item.id, item.memory_id))).map((item) => ({ ...item, id: String(item.id) }))}
          render={(item) => <Card title={item.display_title || item.source_name} subtitle={item.display_title ? item.source_name : undefined}
            actions={<>
              <Badge tone={memoryTone("project")}>{t("项目")}</Badge>
              {item.memory_id && <Button size="sm" onClick={() => void onOpenMemory(item.memory_id!)}>{t("查看原记录")}</Button>}
              <HideMemoryButton id={projectUpdateEntryId(Number(item.id), item.memory_id)}
                label={item.display_title || item.display_summary || item.source_name} />
            </>}>
            <AgentSummary summary={item.display_summary} />
          </Card>} />
        {(projectPage > 0 || detail.has_more) && <div className="flex justify-end gap-2">
          <Button size="sm" disabled={!projectPage} onClick={() => setProjectPage((n) => n - 1)}>{t("上一页")}</Button>
          <Button size="sm" disabled={!detail.has_more} onClick={() => setProjectPage((n) => n + 1)}>{t("下一页")}</Button>
        </div>}
      </> : null) : projectCards.length ? (
        <div className="space-y-3">
          {projectCards.map((item) => (
            <Card key={item.id} title={item.title}
              actions={<>
                <Badge tone={memoryTone("project")}>{t("项目")}</Badge>
                <Button size="sm" variant="ghost" onClick={() => navigateTo(`#/journal/projects?${new URLSearchParams({ id: item.id })}`)}>
                  {t("查看项目")}<ArrowRight className="h-4 w-4" aria-hidden="true" />
                </Button>
                <HideMemoryButton id={`project:${item.id}`} label={item.title} />
              </>}>
              <AgentSummary summary={item.summary} />
              {item.time && <p className="m-0 mt-2 text-xs text-[var(--text-muted)]">{fmtTime(item.time, lang)}</p>}
            </Card>
          ))}
        </div>
      ) : !failed && <EmptyState title={t("暂无项目")} icon={<FolderGit2 className="h-5 w-5" aria-hidden="true" />} />}
    </div>
  );
}
