import { TurnReading } from "./TurnReading";
import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowLeftRight, ArrowRight, ChevronRight, FolderGit2, GitMerge, GripVertical, MessageSquare, Pencil, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { clientLabel, fmtTime } from "../lib/format";
import { JOURNAL_NAV_HASH, navigateTo } from "../router";
import { AgentSummary, dialogueHash } from "./AgentDialogueCard";
import { FactEvidenceInline } from "./FactEvidenceInline";
import { useJournalNav } from "./JournalNavContext";
import { journalEntryId, memoryTone, PROJECTS_HASH, type OpenMemory } from "./journalContent";
import { TimelineRail } from "./JournalTimeline";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import {
  buildSessionCards,
  cleanSessionTitle,
  matchesSessionFilter,
  parseSessionFilterKey,
  sessionFilterKey,
  type ProjectSessionSummary,
} from "./projectSessions";

interface Project {
  id: string;
  name: string;
  report_id: string | null;
  memory_id: string | null;
  occurred_at: string | null;
  summary: string | null;
  report_state: string | null;
  needs_review?: boolean;
}

interface Report {
  body?: string;
  reports?: string[];
  id: string;
  fact_id: number | null;
  memory_id: string | null;
  agent: string | null;
  source: string;
  client: string;
  occurred_at: string;
  received_at: string;
  summary: string;
  state: string;
  session_id?: string;
  session_title?: string;
}

interface ProjectClients {
  id: string;
  name: string;
  clients: Report[];
}

interface ProjectOverview {
  total_items: number;
  session_count?: number;
  first_occurred_at: string | null;
  last_occurred_at: string | null;
  goal?: string;
  stage?: string;
  description?: string;
}

interface ProjectDetail extends ProjectClients {
  items: Report[];
  has_more: boolean;
  overview?: ProjectOverview;
  sessions?: ProjectSessionSummary[];
}

interface SessionCacheEntry {
  items: Report[];
  loading: boolean;
  failed: boolean;
}

interface MergePreview {
  source: ProjectClients;
  target: ProjectClients;
}

const PAGE_SIZE = 30;
const PROJECTS_API = "/api/admin/journal/projects";
const DRAG_TYPE = "application/x-locket-project";

const projectHash = (id: string) => `${PROJECTS_HASH}?${new URLSearchParams({ id })}`;
const reportKey = (report: { id: string; memory_id: string | null }) =>
  report.memory_id ? journalEntryId(report.memory_id) : report.id;

function normalizeLabel(value: string): string {
  return value.toLowerCase().replace(/[\s_-]+/g, "");
}

function cleanProgressHeading(summary: string, body?: string): string {
  const firstLine = (summary || "").split(/\r?\n/).find((line) => line.trim())?.trim() ?? "";
  if (!firstLine || /^[{\[]|"turn"\s*:/.test(firstLine)) return "";
  const cleaned = firstLine
    .replace(/^\[[a-z]+\]\s+/i, "")
    .replace(/（涉及:[^（）]*）$/u, "")
    .trim();
  if (!cleaned) return "";
  // Avoid repeating the exact reply text already rendered right beneath in TurnReading.
  if (body) {
    const match = /(?:^|\n)\s*(\{\s*"turn"\s*:[\s\S]+)$/.exec(body.trim());
    if (match) {
      try {
        const turn = JSON.parse(match[1]).turn;
        const reply = typeof turn?.reply === "string" ? turn.reply.trim() : "";
        if (reply && cleaned === reply) return "";
      } catch { /* ignore malformed turn */ }
    }
  }
  if (cleaned.length <= 42) return cleaned;
  const punct = /(?:[：；。，]|[;,.:](?=\s|$))/u.exec(cleaned.slice(16, 43));
  if (punct) {
    const head = cleaned.slice(0, 16 + punct.index).trim();
    return punct[0] === "，" || punct[0] === "," ? `${head}…` : head;
  }
  return `${cleaned.slice(0, 42)}…`;
}

const projectNameCache = new Map<string, string>();

function ClientReports({ clients, projectName }: { clients: Report[]; projectName?: string }) {
  const { t, lang } = useI18n();
  if (!clients.length) return <p className="m-0 text-sm text-[var(--text-muted)]">{t("暂无 Agent 上报")}</p>;
  return <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
    {clients.map((item) => {
      const displaySource = item.source || item.agent || "";
      const clientText = item.client ? clientLabel(item.client, t) : "";
      const duplicateClient = Boolean(clientText && displaySource && (
        normalizeLabel(clientText) === normalizeLabel(displaySource)
        || normalizeLabel(displaySource).includes(normalizeLabel(clientText))
      ));
      return <li key={JSON.stringify([item.agent, item.source, item.client])}
        className="space-y-1.5 py-2.5 first:pt-0 last:pb-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="wrap-anywhere text-sm font-medium">{displaySource}</span>
          {item.agent && item.source && normalizeLabel(item.agent) !== normalizeLabel(item.source) && (
            <span className="wrap-anywhere text-xs text-[var(--text-muted)]">{item.agent}</span>
          )}
          {clientText && !duplicateClient && <Badge>{clientText}</Badge>}
          {item.state === "disputed" && (
            <a
              href={projectName ? `#/journal/review?${new URLSearchParams({ project: projectName })}` : "#/journal/review"}
              className="inline-flex focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
            >
              <Badge tone="warn" className="hover:underline">{t("存在冲突 · 去确认")}</Badge>
            </a>
          )}
          {item.state === "pending" && <Badge tone="warn">{t("待整理")}</Badge>}
          {item.state === "failed" && <Badge tone="bad">{t("整理失败")}</Badge>}
          <span className="ml-auto text-xs text-[var(--text-muted)]">
            {t("最近发生于 {0}", fmtTime(item.occurred_at || item.received_at, lang))}
          </span>
        </div>
        <AgentSummary summary={item.summary.replace(/（涉及:[^（）]*）$/u, "").trim()} />
      </li>;
    })}
  </ul>;
}

function ProjectMergeDialog({ projects, source, target, onTarget, onClose, onMerged }: {
  projects: Project[];
  source: string;
  target: string;
  onTarget: (id: string) => void;
  onClose: () => void;
  onMerged: (id: string) => void;
}) {
  const { t } = useI18n();
  const { showError, toast } = useToast();
  const [preview, setPreview] = useState<MergePreview | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setPreview(null);
    setFailed(false);
    if (!target) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ source, target });
    apiGet<MergePreview>(`${PROJECTS_API}/merge-preview?${query}`, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setPreview(result); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [source, target, attempt]);

  const ready = preview?.source.id === source && preview?.target.id === target;

  async function confirmMerge() {
    if (!ready || saving) return;
    setSaving(true);
    try {
      const result = await apiPost<{ id: string }>(`${PROJECTS_API}/merge`, { source, target });
      toast(t("项目已合并"));
      onMerged(result.id);
    } catch (error) {
      showError(error);
      setSaving(false);
    }
  }

  return <Modal open onClose={() => { if (!saving) onClose(); }} title={t("合并项目")}
    maxWidthClass="max-w-3xl" hideCloseButton={saving}
    footer={<>
      <Button disabled={saving} onClick={onClose}>{t("取消")}</Button>
      <Button variant="primary" disabled={saving || !ready} onClick={() => void confirmMerge()}>{t("确认合并")}</Button>
    </>}>
    <div className="space-y-4">
      <label className="block text-sm">
        {t("合并到")}
        <select className="lk-input mt-1 block w-full" value={target} disabled={saving}
          onChange={(event) => onTarget(event.target.value)}>
          <option value="">{t("选择要保留的项目")}</option>
          {projects.filter((item) => item.id !== source).map((item) =>
            <option key={item.id} value={item.id}>
              {item.name} · {t(item.id.startsWith("entity:") ? "项目实体" : "历史工作项目")}
            </option>)}
        </select>
      </label>
      {failed ? <Banner tone="warn" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
        {t("合并详情加载失败。")}
      </Banner> : target && !ready ? <SkeletonList count={2} /> : null}
      {ready && <div className="space-y-4">
        <p className="m-0 text-sm">
          {t("将「{0}」合并到「{1}」。记忆仓库会在「{1}」下显示双方的历史和后续更新。", preview.source.name, preview.target.name)}
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          {([["并入的项目", preview.source], ["保留的项目", preview.target]] as const).map(([label, side]) => (
            <Card key={label} title={side.name} subtitle={t(label)}>
              <ClientReports clients={side.clients} />
            </Card>
          ))}
        </div>
      </div>}
    </div>
  </Modal>;
}

function RenameProjectDialog({ project, onClose, onRenamed }: {
  project: ProjectClients;
  onClose: () => void;
  onRenamed: (id: string) => void;
}) {
  const { t } = useI18n();
  const { showError, toast } = useToast();
  const [name, setName] = useState(project.name);
  const [saving, setSaving] = useState(false);
  const canSave = name.trim() && name.trim() !== project.name && !saving;

  async function save() {
    if (!canSave) return;
    setSaving(true);
    try {
      const result = await apiPost<{ id: string }>(`${PROJECTS_API}/rename`, { id: project.id, name: name.trim() });
      toast(t("项目名称已更新"));
      onRenamed(result.id);
    } catch (error) {
      showError(error);
      setSaving(false);
    }
  }

  return <Modal open title={t("重命名项目")} onClose={() => { if (!saving) onClose(); }} hideCloseButton={saving}
    footer={<>
      <Button onClick={onClose} disabled={saving}>{t("取消")}</Button>
      <Button variant="primary" type="submit" form="rename-journal-project" disabled={!canSave}>{t("保存")}</Button>
    </>}>
    <form id="rename-journal-project" onSubmit={(event) => { event.preventDefault(); void save(); }} className="space-y-3">
      <label className="block text-sm">
        {t("项目名称")}
        <input className="lk-input mt-1 block w-full" value={name} onChange={(event) => setName(event.target.value)}
          required maxLength={60} disabled={saving} />
      </label>
      <p className="m-0 text-sm text-[var(--text-muted)]">{t("旧名称会保留为别名，Agent 继续使用旧名称上报时，也会归到这个项目。")}</p>
    </form>
  </Modal>;
}

export function JournalProjects({ projectId, refreshSignal, onOpenMemory, onChange }: {
  projectId: string | null;
  refreshSignal: number;
  onOpenMemory: OpenMemory;
  onChange: () => void;
}) {
  const { t, lang } = useI18n();
  const { externalNav, drillHref, drillTo, goBack } = useJournalNav();
  const { showError } = useToast();
  const active = useViewActive();
  const scopedProjectHash = (id: string, extra?: Record<string, string>) =>
    drillHref(`${PROJECTS_HASH}?${new URLSearchParams({ id, ...extra })}`);
  const { isHidden } = useMemoryVisibility();
  const [projects, setProjects] = useState<Project[]>([]);
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [page] = useState(() => Math.max(0, Number(new URLSearchParams(window.location.hash.split("?")[1]).get("page")) || 0));
  const [attempt, setAttempt] = useState(0);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [merge, setMerge] = useState<{ source: string; target: string } | null>(null);
  const [renaming, setRenaming] = useState(false);
  const [dragSource, setDragSource] = useState("");
  const [dragTarget, setDragTarget] = useState("");
  const [filterText, setFilterText] = useState("");
  const [filterSource, setFilterSource] = useState("");
  const [filterSession, setFilterSession] = useState("");
  const [viewMode, setViewMode] = useState<"timeline" | "sessions">(() =>
    new URLSearchParams(window.location.hash.split("?")[1]).get("view") === "sessions" ? "sessions" : "timeline",
  );
  const [sessionCache, setSessionCache] = useState<Record<string, SessionCacheEntry>>({});
  const [openSessions, setOpenSessions] = useState<Record<string, boolean>>({});
  const sessionControllers = useRef<Record<string, AbortController>>({});

  useEffect(() => {
    for (const ctrl of Object.values(sessionControllers.current)) ctrl.abort();
    sessionControllers.current = {};
    setSessionCache({});
    setOpenSessions({});
    setFilterSession("");
    setFilterText("");
    setFilterSource("");
    setViewMode(
      new URLSearchParams(window.location.hash.split("?")[1]).get("view") === "sessions" ? "sessions" : "timeline",
    );
    return () => {
      for (const ctrl of Object.values(sessionControllers.current)) ctrl.abort();
      sessionControllers.current = {};
    };
  }, [projectId]);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const { signal } = controller;
    setLoading(true);
    setFailed(false);
    const request = projectId
      ? apiGet<ProjectDetail>(`${PROJECTS_API}/detail?${new URLSearchParams({
          id: projectId, limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE),
        })}`, signal).then((data) => {
          if (!signal.aborted) {
            projectNameCache.set(data.id, data.name);
            setDetail(data);
          }
        })
      : apiGet<{ items: Project[] }>(PROJECTS_API, signal)
          .then((data) => { if (signal.aborted) return;
            for (const item of data.items) projectNameCache.set(item.id, item.name);
            const name = new URLSearchParams(window.location.hash.split("?")[1]).get("name");
            const matches = data.items.filter(item => item.name === name);
            if (matches.length === 1) navigateTo(scopedProjectHash(matches[0].id));
            else setProjects(matches.length ? matches : data.items); });
    request.catch(() => { if (!signal.aborted) setFailed(true); })
      .finally(() => { if (!signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, attempt, page, projectId, refreshSignal]);

  const targetReport = new URLSearchParams(window.location.hash.split("?")[1]).get("report");
  useEffect(() => {
    if (!active || loading || !targetReport || !detail) return;
    const entry = detail.items.find(item => item.id === targetReport || item.reports?.includes(targetReport));
    if (entry) document.getElementById(entry.id)?.scrollIntoView({block: "center"});
  }, [active, loading, targetReport, detail]);
  const visible = projects.filter((item) => !isHidden(`project:${item.id}`));
  const timeline = detail?.items.filter((item) => !isHidden(reportKey(item))) ?? [];
  const sessions = detail?.sessions ?? [];
  const namedSessions = sessions.filter((item) => Boolean(item.session_id));
  const hasNamedSessions = namedSessions.length > 0;
  const sessionTitleByKey = new Map<string, string>();
  for (const s of sessions) {
    const label = cleanSessionTitle(s.title, s.session_id);
    if (label) sessionTitleByKey.set(sessionFilterKey(s.agent, s.session_id), label);
  }
  const sourceOptions = [
    ...new Set([
      ...timeline.map((item) => item.source || item.agent || ""),
      ...sessions.map((item) => item.source || item.agent || ""),
    ].filter(Boolean)),
  ];
  const multiAgent = sourceOptions.length > 1 || (detail?.clients.length ?? 0) > 1;
  const trimmedFilter = filterText.trim().toLowerCase();

  function loadSessionItems(key: string) {
    if (!projectId) return;
    const parsed = parseSessionFilterKey(key);
    if (!parsed) return;
    sessionControllers.current[key]?.abort();
    const controller = new AbortController();
    sessionControllers.current[key] = controller;
    setSessionCache((prev) => ({
      ...prev,
      [key]: { items: prev[key]?.items ?? [], loading: true, failed: false },
    }));
    const query = new URLSearchParams({
      id: projectId,
      session: parsed.sessionId,
      limit: "50",
      offset: "0",
    });
    if (parsed.sessionId !== "__standalone__") {
      query.set("agent", parsed.agent);
    }
    apiGet<ProjectDetail>(`${PROJECTS_API}/detail?${query}`, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        setSessionCache((prev) => ({
          ...prev,
          [key]: { items: res.items, loading: false, failed: false },
        }));
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setSessionCache((prev) => ({
          ...prev,
          [key]: { items: prev[key]?.items ?? [], loading: false, failed: true },
        }));
      });
  }

  const fetchedByKey: Record<string, Report[] | undefined> = {};
  for (const [key, entry] of Object.entries(sessionCache)) {
    if (!entry.loading && !entry.failed) fetchedByKey[key] = entry.items;
  }

  // Trigger on-demand fetch when filtering Timeline to a session that has items outside the current page.
  useEffect(() => {
    if (!active || !projectId || viewMode !== "timeline" || !filterSession) return;
    const summary = sessions.find((s) => sessionFilterKey(s.agent, s.session_id) === filterSession);
    if (!summary) return;
    const loadedCount = (detail?.items ?? []).filter((item) => matchesSessionFilter(item, filterSession)).length;
    if (summary.count > loadedCount && !sessionCache[filterSession]) {
      loadSessionItems(filterSession);
    }
  }, [active, projectId, viewMode, filterSession, sessions, detail, sessionCache]);

  const timelineBaseItems = filterSession && sessionCache[filterSession] && !sessionCache[filterSession].loading && !sessionCache[filterSession].failed
    ? sessionCache[filterSession].items.filter((item) => !isHidden(reportKey(item)))
    : timeline;

  const filteredTimeline = timelineBaseItems.filter((item) => {
    if (filterSource && (item.source || item.agent || "") !== filterSource) return false;
    if (filterSession && !matchesSessionFilter(item, filterSession)) return false;
    if (!trimmedFilter) return true;
    const sKey = sessionFilterKey(item.agent, item.session_id);
    const sTitle = cleanSessionTitle(item.session_title, item.session_id) || sessionTitleByKey.get(sKey) || "";
    return `${item.summary || ""} ${item.body || ""} ${item.source || ""} ${sTitle}`.toLowerCase().includes(trimmedFilter);
  });

  const sessionCards = buildSessionCards(sessions, detail?.items ?? [], fetchedByKey, {
    isHidden: (item) => isHidden(reportKey(item)),
    filterText,
    filterSource,
  });

  // Default: keep the most recent session expanded in "By session" view.
  useEffect(() => {
    if (!active || !projectId || viewMode !== "sessions" || sessionCards.length === 0) return;
    if (Object.keys(openSessions).length > 0) return;
    const first = sessionCards[0];
    setOpenSessions({ [first.key]: true });
    if (first.needsFetch && !sessionCache[first.key]) {
      loadSessionItems(first.key);
    }
  }, [active, projectId, viewMode, sessionCards.length]);

  const allSessionsOpen = sessionCards.length > 0 && sessionCards.every((card) => Boolean(openSessions[card.key]));

  function toggleAllSessions() {
    if (allSessionsOpen) {
      const next: Record<string, boolean> = {};
      for (const card of sessionCards) next[card.key] = false;
      setOpenSessions(next);
      return;
    }
    const next: Record<string, boolean> = {};
    for (const card of sessionCards) {
      next[card.key] = true;
      if (card.needsFetch && !sessionCache[card.key]) {
        loadSessionItems(card.key);
      }
    }
    setOpenSessions(next);
  }

  function handleSessionToggle(key: string, nextOpen: boolean, needsFetch: boolean) {
    setOpenSessions((prev) => (prev[key] === nextOpen ? prev : { ...prev, [key]: nextOpen }));
    if (nextOpen && needsFetch && !sessionCache[key]) {
      loadSessionItems(key);
    }
  }

  function renderTurnCard(item: Report, showSessionPill: boolean) {
    const heading = cleanProgressHeading(item.summary, item.body);
    const sKey = sessionFilterKey(item.agent, item.session_id);
    const sessionLabel = showSessionPill && item.session_id
      ? cleanSessionTitle(item.session_title, item.session_id) || sessionTitleByKey.get(sKey) || t("未命名会话")
      : "";
    const sessionActive = Boolean(filterSession && filterSession === sKey);
    return (
      <Card title={heading || undefined} actions={<>
        {sessionLabel && (
          <button
            type="button"
            title={sessionActive ? t("取消会话筛选") : t("仅看该会话")}
            onClick={() => setFilterSession((prev) => (prev === sKey ? "" : sKey))}
            className={`inline-flex max-w-44 cursor-pointer items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-medium transition-colors ${
              sessionActive
                ? "border-[var(--accent)] bg-[var(--accent-soft,rgba(26,115,82,0.12))] text-[var(--accent-fg)]"
                : "border-[var(--border-hairline)] bg-[var(--bg-secondary)] text-[var(--text-muted)] hover:border-[var(--accent)]/50 hover:text-[var(--text-primary)]"
            }`}
          >
            <MessageSquare className="h-3 w-3 shrink-0" aria-hidden="true" />
            <span className="truncate">{sessionLabel}</span>
          </button>
        )}
        {multiAgent && item.source && <Badge tone="agent">{item.source}</Badge>}
        {item.memory_id && <Button size="sm" variant="ghost" onClick={() => void onOpenMemory(item.memory_id!)}>{t("查看原记录")}</Button>}
        <HideMemoryButton id={reportKey(item)} label={heading || item.source || detail?.name || ""} />
      </>}>
        <div id={item.id} className={targetReport && (item.reports?.includes(targetReport) || item.id === targetReport) ? "rounded-lg p-2 ring-2 ring-[var(--accent)]" : ""}>
          <TurnReading body={item.body} summary={item.summary} hideHints />
          {item.fact_id && (
            <FactEvidenceInline factId={item.fact_id} shownBody={item.body} currentProjectId={projectId ?? undefined} />
          )}
        </div>
      </Card>
    );
  }

  function formatSessionRange(first: string | null, last: string | null): string {
    if (!first && !last) return "";
    if (!first || !last || first === last) return fmtTime(last || first || "", lang);
    const firstDate = first.slice(0, 10);
    const lastDate = last.slice(0, 10);
    if (firstDate === lastDate) {
      return `${fmtTime(first, lang)} — ${last.slice(11, 16)}`;
    }
    return `${fmtTime(first, lang)} — ${fmtTime(last, lang)}`;
  }

  async function openDetailMerge() {
    if (!projectId) return;
    if (!projects.length) {
      try {
        const data = await apiGet<{ items: Project[] }>(PROJECTS_API);
        setProjects(data.items);
      } catch (err) {
        showError(err);
        return;
      }
    }
    setMerge({ source: projectId, target: "" });
  }
  function finishMerge(id: string) {
    setMerge(null);
    onChange();
    navigateTo(scopedProjectHash(id));
  }

  function finishRename(id: string) {
    setRenaming(false);
    onChange();
    navigateTo(scopedProjectHash(id));
  }

  return <div className="space-y-4">
    <header className={projectId
      ? "flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] bg-[var(--bg-canvas)]/95 px-2 py-2.5 backdrop-blur-sm md:sticky md:top-[var(--lk-topbar-h)] md:z-[calc(var(--lk-z-sticky)-1)] md:-mx-2"
      : "flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4"}>
      <div className="flex min-w-0 flex-wrap items-center gap-2">
        {projectId && (
          <Button size="sm" variant="ghost" onClick={() => goBack(externalNav ? JOURNAL_NAV_HASH[externalNav] : PROJECTS_HASH)}>
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            {t(externalNav ? "返回上一级" : "返回项目列表")}
          </Button>
        )}
        <h1 className={projectId ? "m-0 text-xl font-semibold tracking-tight sm:text-2xl" : "font-editorial m-0 text-2xl font-semibold"}>
          {projectId ? (detail?.name || projectNameCache.get(projectId) || t("项目")) : t("项目")}
        </h1>
      </div>
      {projectId ? <div className="flex flex-wrap gap-1.5">
        {detail && !loading && !failed && (
          <>
            <Button size="sm" variant="ghost" onClick={() => setRenaming(true)}>
              <Pencil className="h-4 w-4" aria-hidden="true" />{t("重命名项目")}
            </Button>
            <Button size="sm" variant="ghost" onClick={() => void openDetailMerge()}>
              <GitMerge className="h-4 w-4" aria-hidden="true" />{t("合并项目")}
            </Button>
          </>
        )}
        {projectId.startsWith("entity:") && (
          <Button size="sm" variant="ghost" onClick={() => drillTo("#/journal/context?tab=handoff&entity_id=" + projectId.slice(7))}>
            <ArrowLeftRight className="h-4 w-4" aria-hidden="true" />{t("项目交接")}
          </Button>
        )}
      </div>
        : null}
    </header>
    {failed ? <Banner tone="warn" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
      <RefreshCw className="h-4 w-4" aria-hidden="true" />{t("重试")}
    </Button>}>{t("部分项目内容加载失败")}</Banner>
    : loading ? <SkeletonList />
    : projectId ? detail && <>
      <Card title={t("项目概览")} actions={detail.overview ? (
        <span className="text-xs text-[var(--text-muted)]">
          {detail.overview.session_count && detail.overview.session_count > 0
            ? t("共 {0} 条记录 · {1} 个会话", detail.overview.total_items, detail.overview.session_count)
            : t("共 {0} 条记录", detail.overview.total_items)}
        </span>
      ) : undefined}>
        <div className="space-y-3">
          {(detail.overview?.goal || detail.overview?.description || detail.overview?.stage) && (
            <div className="space-y-1 border-b border-[var(--border-hairline)] pb-2.5 text-sm">
              {detail.overview.stage && <Badge tone="cloud">{detail.overview.stage}</Badge>}
              {detail.overview.goal && <p className="m-0">{detail.overview.goal}</p>}
              {detail.overview.description && <p className="m-0 text-[var(--text-muted)]">{detail.overview.description}</p>}
            </div>
          )}
          {detail.overview?.first_occurred_at && detail.overview?.last_occurred_at && (
            <p className="m-0 text-xs text-[var(--text-muted)]">
              {fmtTime(detail.overview.first_occurred_at, lang)} — {fmtTime(detail.overview.last_occurred_at, lang)}
            </p>
          )}
          <ClientReports clients={detail.clients.filter((item) => !isHidden(reportKey(item)))} projectName={detail.name} />
        </div>
      </Card>
      {(hasNamedSessions || timeline.length > 3 || trimmedFilter || filterSource || filterSession) && (
        <div className="flex flex-wrap items-center gap-2">
          {hasNamedSessions && (
            <SegmentedControl
              role="group"
              size="sm"
              value={viewMode}
              onChange={(next) => setViewMode(next)}
              options={[
                { value: "timeline", label: t("按时间线") },
                { value: "sessions", label: `${t("按会话")} (${namedSessions.length})` },
              ]}
            />
          )}
          <input
            type="search"
            value={filterText}
            onChange={(event) => setFilterText(event.target.value)}
            placeholder={hasNamedSessions ? t("筛选记录或会话") : t("筛选本页记录")}
            aria-label={hasNamedSessions ? t("筛选记录或会话") : t("筛选本页记录")}
            className="lk-input min-w-44 flex-1 text-sm"
          />
          {multiAgent && (
            <select
              value={filterSource}
              onChange={(event) => setFilterSource(event.target.value)}
              aria-label={t("全部来源")}
              className="lk-input max-w-44 text-sm"
            >
              <option value="">{t("全部来源")}</option>
              {sourceOptions.map((src) => <option key={src} value={src}>{src}</option>)}
            </select>
          )}
          {viewMode === "timeline" && hasNamedSessions && (
            <select
              value={filterSession}
              onChange={(event) => setFilterSession(event.target.value)}
              aria-label={t("全部会话")}
              className="lk-input max-w-56 text-sm"
            >
              <option value="">{t("全部会话")}</option>
              {sessions.map((s) => {
                const key = sessionFilterKey(s.agent, s.session_id);
                const label = s.session_id
                  ? cleanSessionTitle(s.title, s.session_id) || t("未命名会话")
                  : t("独立记录");
                return <option key={key} value={key}>{label} · {s.count}</option>;
              })}
            </select>
          )}
          {viewMode === "sessions" && sessionCards.length > 1 && (
            <Button size="sm" variant="ghost" aria-expanded={allSessionsOpen} onClick={toggleAllSessions}>
              {allSessionsOpen ? t("全部收起") : t("展开全部")}
            </Button>
          )}
        </div>
      )}
      {targetReport && viewMode === "timeline" && !timeline.some(item => item.id === targetReport || item.reports?.includes(targetReport)) &&
        <Banner tone="warn">{lang === "en" ? "This entry is not visible on this page." : "本页未找到该轮记录，可能位于其他页、已隐藏或无权查看。"}</Banner>}
      {viewMode === "sessions" && hasNamedSessions ? (
        sessionCards.length ? (
          <div className="space-y-3">
            {sessionCards.map((card) => {
              const { key, session, items, needsFetch } = card;
              const isOpen = Boolean(openSessions[key]);
              const cached = sessionCache[key];
              const isStandalone = !session.session_id;
              const displayTitle = isStandalone
                ? t("独立记录")
                : cleanSessionTitle(session.title, session.session_id) || t("未命名会话");
              const previewSummary = session.latest_summary
                ? session.latest_summary.replace(/^\[[a-z]+\]\s+/i, "").replace(/（涉及:[^（）]*）$/u, "").trim()
                : "";
              return (
                <details
                  key={key}
                  open={isOpen}
                  onToggle={(event) => handleSessionToggle(key, event.currentTarget.open, needsFetch)}
                  className="group overflow-hidden rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] shadow-xs"
                >
                  <summary className="cursor-pointer list-none px-4 py-3 transition-colors hover:bg-[var(--bg-secondary)]/55 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent)] [&::-webkit-details-marker]:hidden">
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5">
                      <ChevronRight
                        className="h-4 w-4 shrink-0 text-[var(--text-muted)] transition-transform duration-200 group-open:rotate-90 motion-reduce:transition-none"
                        aria-hidden="true"
                      />
                      <span className="wrap-anywhere text-sm font-semibold text-[var(--text-primary)]">{displayTitle}</span>
                      {!isStandalone && session.source && <Badge tone="agent">{session.source}</Badge>}
                      <Badge>{isStandalone ? t("共 {0} 条", session.count) : t("共 {0} 轮", session.count)}</Badge>
                      <span className="ml-auto text-xs tabular-nums text-[var(--text-muted)]">
                        {formatSessionRange(session.first_occurred_at, session.last_occurred_at)}
                      </span>
                    </div>
                    {previewSummary && (
                      <p className="m-0 mt-1.5 line-clamp-2 pl-6 text-xs leading-relaxed text-[var(--text-muted)]">
                        {previewSummary}
                      </p>
                    )}
                  </summary>
                  <div className="space-y-3 border-t border-[var(--border-hairline)] bg-[var(--bg-canvas)]/60 px-4 py-3">
                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => {
                          setFilterSession(key);
                          setViewMode("timeline");
                        }}
                      >
                        {t("在时间线中仅看此会话")}
                      </Button>
                      {!isStandalone && session.agent && (
                        <a
                          href={drillHref(dialogueHash(session.agent, session.session_id))}
                          className="inline-flex items-center gap-1 text-[var(--accent-fg)] hover:underline"
                        >
                          {t("查看完整对话")}
                          <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                        </a>
                      )}
                    </div>
                    {cached?.loading ? (
                      <SkeletonList count={2} />
                    ) : cached?.failed ? (
                      <Banner tone="warn" actions={<Button size="sm" onClick={() => loadSessionItems(key)}>{t("重试")}</Button>}>
                        {t("会话记录加载失败。")}
                      </Banner>
                    ) : items.length ? (
                      <TimelineRail entries={items}
                        toneOf={(item) => memoryTone(item.fact_id ? "project" : "dialogue")}
                        render={(item) => renderTurnCard(item, false)} />
                    ) : (
                      <EmptyState title={t("暂无会话记录")} />
                    )}
                  </div>
                </details>
              );
            })}
          </div>
        ) : (
          <EmptyState title={t("没有匹配的记录")} />
        )
      ) : filterSession && sessionCache[filterSession]?.loading ? (
        <SkeletonList count={2} />
      ) : filterSession && sessionCache[filterSession]?.failed ? (
        <Banner tone="warn" actions={<Button size="sm" onClick={() => loadSessionItems(filterSession)}>{t("重试")}</Button>}>
          {t("会话记录加载失败。")}
        </Banner>
      ) : filteredTimeline.length ? (
        <TimelineRail entries={filteredTimeline}
          toneOf={(item) => memoryTone(item.fact_id ? "project" : "dialogue")}
          render={(item) => renderTurnCard(item, hasNamedSessions)} />
      ) : (
        <EmptyState title={t("没有匹配的记录")} />
      )}
      {viewMode === "timeline" && !filterSession && (page > 0 || detail.has_more) && <div className="flex justify-end gap-2">
        <Button size="sm" disabled={!page} onClick={() => navigateTo(scopedProjectHash(projectId, { page: String(page - 1) }))}>{t("上一页")}</Button>
        <Button size="sm" disabled={!detail.has_more} onClick={() => navigateTo(scopedProjectHash(projectId, { page: String(page + 1) }))}>{t("下一页")}</Button>
      </div>}
    </> : visible.length ? <>
      {visible.length > 1 && <p className="m-0 text-sm text-[var(--text-muted)]">
        {t("把项目拖到要保留的项目上，或点击「合并项目」。")}
      </p>}
      <div className="space-y-3">
        {visible.map((item) => <div key={item.id}
          onClick={event => {
            if ((event.target as HTMLElement).closest("button,a,[draggable],input,summary") || window.getSelection()?.toString()) return;
            navigateTo(projectHash(item.id));
          }}
          className={`lk-project-row rounded-xl ${dragTarget === item.id ? "outline-2 outline-offset-2 outline-[var(--accent)]" : ""}`}
          onDragStart={(event) => {
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData(DRAG_TYPE, item.id);
            setDragSource(item.id);
          }}
          onDragEnd={() => { setDragSource(""); setDragTarget(""); }}
          onDragOver={(event) => {
            if (!dragSource || dragSource === item.id) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            setDragTarget(item.id);
          }}
          onDragLeave={(event) => {
            if (!(event.relatedTarget instanceof Node) || !event.currentTarget.contains(event.relatedTarget)) setDragTarget("");
          }}
          onDrop={(event) => {
            if (!dragSource) return;
            event.preventDefault();
            const source = event.dataTransfer.getData(DRAG_TYPE);
            setDragSource("");
            setDragTarget("");
            if (source !== item.id && visible.some((project) => project.id === source)) {
              setMerge({ source, target: item.id });
            }
          }}>
          <Card title={<span className="flex items-center gap-2">
            {visible.length > 1 && <span draggable className="cursor-grab text-[var(--text-muted)] active:cursor-grabbing"
              aria-hidden="true">
              <GripVertical className="h-4 w-4" />
            </span>}
            <a href={projectHash(item.id)} className="inline-flex items-center gap-1 hover:text-[var(--accent-fg)] hover:underline">
              <span>{item.name}</span>
              <ChevronRight className="lk-project-arrow h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
            </a>
          </span>} actions={<>
            {!item.id.startsWith("entity:") && <Badge>{t("历史工作项目")}</Badge>}
            {visible.length > 1 && <Button size="sm" variant="ghost" onClick={() => setMerge({ source: item.id, target: "" })}>
              <GitMerge className="h-4 w-4" aria-hidden="true" />{t("合并项目")}
            </Button>}
            <HideMemoryButton id={`project:${item.id}`} label={item.name} />
          </>}>
            {item.report_id && !isHidden(reportKey({ id: item.report_id, memory_id: item.memory_id })) && <>
              {item.needs_review && (
                <div className="mb-1.5">
                  <a
                    href={`#/journal/review?${new URLSearchParams({ project: item.name })}`}
                    className="inline-flex focus-visible:outline-2 focus-visible:outline-[var(--accent)]"
                  >
                    <Badge tone="warn" className="hover:underline">{t("存在冲突 · 去确认")}</Badge>
                  </a>
                </div>
              )}
              <AgentSummary summary={item.summary ?? undefined} />
              {item.occurred_at && <p className="m-0 mt-2 text-xs text-[var(--text-muted)]">{fmtTime(item.occurred_at, lang)}</p>}
            </>}
          </Card>
        </div>)}
      </div>
    </> : <EmptyState title={t("暂无项目")} icon={<FolderGit2 className="h-5 w-5" aria-hidden="true" />} />}
    {merge && <ProjectMergeDialog projects={visible} {...merge}
      onTarget={(target) => setMerge({ ...merge, target })} onClose={() => setMerge(null)} onMerged={finishMerge} />}
    {renaming && detail && <RenameProjectDialog project={detail}
      onClose={() => setRenaming(false)} onRenamed={finishRename} />}
  </div>;
}
