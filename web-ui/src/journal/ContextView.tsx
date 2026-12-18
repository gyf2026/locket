import { TurnReading } from "./TurnReading";
import { duePatch } from "../lib/editSafety";
import { MaterialFailures } from "./MaterialFailures";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  AlertTriangle,
  BarChart3,
  Check,
  ChevronDown,
  ChevronUp,
  Edit3,
  Eye,
  FolderGit2,
  GitMerge,
  Loader2,
  Plus,
  RefreshCw,
  Trash2,
  Users,
  X,
} from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { ApiError, apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { FactSharing } from "../console/AgentAccess";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { factDisplayText, factMemoryKind, memoryTone } from "./journalContent";

export interface ContextViewProps {
  params?: URLSearchParams;
  refreshSignal?: number;
}

type ContextTab = "facts" | "handoff" | "entities" | "metrics";

interface EntityRef {
  id: number;
  name: string;
  kind: string;
}

interface MergeCandidateFact {
  id: number;
  type: string;
  statement: string;
  display_statement?: string;
  state: string;
  event_at: string;
}

interface MergeCandidate {
  id: number;
  category: string;
  similarity: number;
  created_at: string;
  fact_a: MergeCandidateFact;
  fact_b: MergeCandidateFact;
}

interface MergeCandidatesResponse {
  items: MergeCandidate[];
}

interface FactHit {
  id: number;
  type: string;
  statement: string;
  display_statement?: string;
  state: string;
  origin: string;
  event_at: string;
  received_at: string;
  due_at?: string;
  sensitivity?: "sensitive";
  supersedes?: number;
  conflict_of?: number;
  duplicate_of?: number;
  topic_key?: string;
  requirement_status?: "current" | "historical" | "review";
  condition?: string;
  expressed_at?: string;
  review_reason?: string;
  entities: EntityRef[];
  evidence_ids: number[];
}

interface EntityBrief {
  id: number;
  kind: string;
  name: string;
  confirmed: boolean;
  attrs?: Record<string, unknown>;
  aliases?: string[];
  aliases_all?: Array<{ alias: string; confirmed: boolean }>;
  last_fact?: { id: number; statement: string; display_statement?: string; event_at: string };
}

interface Resolution {
  status: "resolved" | "ambiguous" | "unmatched";
  match?: string;
  entity?: EntityBrief;
  candidates?: EntityBrief[];
}

interface FactsResponse {
  resolution?: Resolution;
  hits: FactHit[];
  leads?: Array<{ fact_id?: number; why: string }>;
  gaps?: Array<{ type: string; detail: string }>;
  has_more: boolean;
  next_cursor?: string;
  degraded?: string[];
  query_id?: number;
}

interface EvidenceData {
  material_id: number;
  source_type: string;
  source_client: string;
  occurred_at: string;
  received_at: string;
  organize_state: string;
  body: string;
  sensitivity: string;
  fact_ids: number[];
}

interface FactEditRow {
  id: number;
  at: string;
  actor: string;
  field: string;
  before: string | null;
  after: string | null;
  reason: string;
}

interface HandoffResponse {
  project?: { id: number; name: string; attrs: Record<string, unknown> };
  resolution?: Resolution;
  gaps?: Array<{ type: string; detail: string }>;
  goal?: FactHit[];
  decisions?: FactHit[];
  requirements?: FactHit[];
  next_requirement_offset?: number | null;
  failed_attempts?: FactHit[];
  verification?: FactHit[];
  blockers?: FactHit[];
  next?: FactHit[];
  recent_progress?: FactHit[];
  completed?: FactHit[];
  disputed?: FactHit[];
}

interface MetricsToolSummary {
  count: number;
  latency_ms: { p50: number; p95: number };
  bytes: { p50: number; p95: number };
  resolution: Record<string, number>;
  degraded: number;
  gaps: Record<string, number>;
  feedback: Record<string, number>;
}

interface MetricRecentRow {
  id: number;
  at: string;
  tool: string;
  token_name: string;
  resolution: string;
  hits: number;
  bytes: number;
  elapsed_ms: number;
  degraded: string;
  gap: string;
  scope: string;
  feedback: string;
}

interface MetricsResponse {
  since: string;
  tools: Record<string, MetricsToolSummary>;
  duplicate_change_fetches: number;
  recent: MetricRecentRow[];
}

const FACT_TYPES = [
  "goal",
  "progress",
  "decision",
  "blocker",
  "next",
  "todo",
  "commitment",
  "appointment",
  "preference",
  "event",
  "note",
] as const;

const FACT_STATES = [
  "proposed",
  "confirmed",
  "disputed",
  "done",
  "cancelled",
  "superseded",
  "retracted",
  "merged",
] as const;

const ENTITY_KINDS = ["person", "project", "place", "event", "topic", "other"] as const;

/** 对象列表每次向后端要的上限；后端目前不按它分页，一次最多返回 500 条。 */
const ENTITY_FETCH_LIMIT = 100;
/** 对象卡片先渲染这么多条，点「加载更多」再往下放，避免一次渲染整页。 */
const ENTITY_PAGE = 50;

type TranslateFn = (k: string) => string;

/** 已提交（防抖后）的事实查询条件；输入框里的草稿不算。 */
interface FactsQuery {
  factId: number | null;
  q: string;
  entity: string;
  entityId: number | null;
  types: string;
  states: string;
}

function sameFactsQuery(a: FactsQuery, b: FactsQuery): boolean {
  return (
    a.factId === b.factId && a.q === b.q && a.entity === b.entity && a.entityId === b.entityId && a.types === b.types && a.states === b.states
  );
}

interface EntitiesQuery {
  kind: string;
  q: string;
}

/** 地址栏参数 → 视图状态。缺省的参数一律回到默认值，避免旧筛选被静默沿用。 */
interface UrlState {
  tab: ContextTab;
  factsQuery: FactsQuery;
  entitiesQuery: EntitiesQuery;
  entityId: number | null;
  projectId: number | null;
  factId: number | null;
  metricsDays: number;
}

function readUrlState(params: URLSearchParams | undefined): UrlState {
  const tabParam = params?.get("tab");
  const tab: ContextTab =
    tabParam === "handoff" || tabParam === "entities" || tabParam === "metrics" ? tabParam : "facts";
  const q = params?.get("q") ?? "";
  const eidParam = params?.get("entity_id");
  const eid = eidParam && /^\d+$/.test(eidParam) ? Number(eidParam) : null;
  const fidParam = params?.get("fact_id");
  const factId = fidParam && /^[1-9]\d*$/.test(fidParam) ? Number(fidParam) : null;
  return {
    tab,
    factsQuery: {
      factId,
      q: tab === "entities" ? "" : q,
      entity: params?.get("entity") ?? "",
      entityId: tab === "handoff" ? null : eid,
      types: params?.get("types") ?? "",
      states: params?.get("states") ?? "open",
    },
    entitiesQuery: {
      kind: tab === "entities" ? (params?.get("kind") ?? "") : "",
      q: tab === "entities" ? q : "",
    },
    entityId: tab === "handoff" ? null : eid,
    projectId: tab === "handoff" ? eid : null,
    metricsDays: params?.get("days") === "30" ? 30 : 7,
    factId,
  };
}

function stateTone(state: string): BadgeTone {
  switch (state) {
    case "confirmed":
      return "ok";
    case "disputed":
      return "bad";
    case "proposed":
      return "warn";
    default:
      return "neutral";
  }
}

function stateLabel(state: string, t: (k: string) => string): string {
  const map: Record<string, string> = {
    proposed: t("待确认"),
    confirmed: t("已确认"),
    disputed: t("有冲突"),
    done: t("已完成"),
    cancelled: t("已取消"),
    superseded: t("已替代"),
    retracted: t("已驳回"),
    merged: t("已合并"),
  };
  return map[state] ?? state;
}

function originLabel(origin: string, t: (k: string) => string): string {
  const map: Record<string, string> = {
    user_confirmed: t("用户确认"),
    user_stated: t("用户手记"),
    agent_reported: t("Agent 上报"),
    organizer_inferred: t("后台整理"),
  };
  return map[origin] ?? origin;
}

function factTypeLabel(type: string, t: (k: string) => string): string {
  const map: Record<string, string> = {
    goal: t("目标"),
    progress: t("进展"),
    decision: t("决定"),
    blocker: t("阻塞"),
    next: t("下一步"),
    todo: t("待办"),
    commitment: t("承诺"),
    appointment: t("约定"),
    preference: t("偏好"),
    event: t("事件"),
    note: t("手记"),
  };
  return map[type] ?? type;
}

function entityKindLabel(kind: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    person: t("人物"),
    project: t("项目"),
    place: t("地点"),
    event: t("事件"),
    topic: t("主题"),
    other: t("其他"),
  };
  return map[kind] ?? kind;
}

function resolutionLabel(status: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    resolved: t("精确命中"),
    ambiguous: t("多个候选"),
    unmatched: t("未匹配"),
  };
  return map[status] ?? status;
}

function gapLabel(gap: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    entity_ambiguous: t("对象有歧义"),
    entity_unmatched: t("对象未匹配"),
    no_match: t("没有匹配记录"),
  };
  return map[gap] ?? gap;
}

function degradedLabel(value: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    keyword_only: t("仅关键词检索"),
    semantic_unavailable: t("语义检索不可用"),
  };
  return map[value] ?? value;
}

function feedbackLabel(value: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    hit: t("命中"),
    miss: t("漏召"),
    wrong_entity: t("错对象"),
    stale: t("过时"),
  };
  return map[value] ?? value;
}

/** 指标里 degraded / gap 可能是逗号拼接的多个枚举，逐个翻译后拼回去。 */
function joinEnumLabels(value: string, label: (v: string) => string): string {
  return value
    .split(",")
    .map((part) => part.trim())
    .filter(Boolean)
    .map(label)
    .join(" / ");
}

/** 指标分布：键值对逐项渲染并翻译键名，不再直接甩一段 JSON。 */
function DistributionPairs({ dist, label }: { dist: Record<string, number>; label: (k: string) => string }) {
  const entries = Object.entries(dist);
  if (entries.length === 0) return null;
  return (
    <span className="break-all">
      {entries.map(([key, count], idx) => (
        <span key={key}>
          {idx > 0 ? " · " : ""}
          {label(key)} {count}
        </span>
      ))}
    </span>
  );
}

export function ContextView({ params, refreshSignal = 0 }: ContextViewProps) {
  const { isHidden } = useMemoryVisibility();
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const confirm = useConfirm();

  const viewActive = useViewActive();

  // 首次挂载时地址栏里的筛选直接作为初始状态，省掉一次「先拉默认再拉深链」的多余请求。
  const [initialUrl] = useState(() => readUrlState(params));

  const [tab, setTab] = useState<ContextTab>(initialUrl.tab);
  // ---- Facts tab state ----
  // 输入框里的是草稿；停手约 300ms 后才提交成 factsQuery，请求只认已提交的那份。
  const [queryText, setQueryText] = useState(initialUrl.factsQuery.q);
  const [entityInput, setEntityInput] = useState(initialUrl.factsQuery.entity);
  const [selectedEntityId, setSelectedEntityId] = useState<number | null>(initialUrl.entityId);
  const [typeFilter, setTypeFilter] = useState(initialUrl.factsQuery.types);
  const [stateFilter, setStateFilter] = useState(initialUrl.factsQuery.states);
  const [factsQuery, setFactsQuery] = useState<FactsQuery>(initialUrl.factsQuery);
  const [factsReload, setFactsReload] = useState(0);
  const [factsData, setFactsData] = useState<FactsResponse | null>(null);
  const [factsHits, setFactsHits] = useState<FactHit[]>([]);
  const [factsLoading, setFactsLoading] = useState(true);
  const [factsError, setFactsError] = useState<"missing" | "failed" | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // 命令面板深链：滚动到这条事实并短暂高亮。
  const [highlightFactId, setHighlightFactId] = useState<number | null>(initialUrl.factId);
  const [highlightOn, setHighlightOn] = useState(false);

  // ---- Merge candidates (WP11) ----
  const [mergeCandidates, setMergeCandidates] = useState<MergeCandidate[]>([]);
  const [mergeLoading, setMergeLoading] = useState(false);
  const [mergeError, setMergeError] = useState(false);
  const [mergeBusyId, setMergeBusyId] = useState<number | null>(null);
  const [mergeBusyAction, setMergeBusyAction] = useState<"confirm" | "reject" | null>(null);
  const [busyFactIds, setBusyFactIds] = useState<Set<number>>(() => new Set());
  const [busyEntityIds, setBusyEntityIds] = useState<Set<number>>(() => new Set());
  const [loadingMoreReqs, setLoadingMoreReqs] = useState(false);
  const [busyMetricIds, setBusyMetricIds] = useState<Set<number>>(() => new Set());

  // Add fact form
  const [showAdd, setShowAdd] = useState(false);
  const [newType, setNewType] = useState<string>("note");
  const [newStatement, setNewStatement] = useState("");
  const [newProject, setNewProject] = useState("");
  const [newEntities, setNewEntities] = useState("");
  const [newDueAt, setNewDueAt] = useState("");
  const [newSensitive, setNewSensitive] = useState(false);
  const [adding, setAdding] = useState(false);

  // Per-fact expanded evidence / edits / inline edit
  const [evidenceOpen, setEvidenceOpen] = useState<Record<number, boolean>>({});
  const [evidenceCache, setEvidenceCache] = useState<Record<number, EvidenceData>>({});
  const [evidenceError, setEvidenceError] = useState<Record<number, boolean>>({});
  const [editsCache, setEditsCache] = useState<Record<number, FactEditRow[]>>({});
  const [editsLoaded, setEditsLoaded] = useState<Record<number, boolean>>({});
  const [editsError, setEditsError] = useState<Record<number, boolean>>({});
  const [editingFactId, setEditingFactId] = useState<number | null>(null);
  const [editStatement, setEditStatement] = useState("");
  const [editPerson, setEditPerson] = useState("");
  const [editState, setEditState] = useState("");
  const [editDueAt, setEditDueAt] = useState("");
  const [editSensitive, setEditSensitive] = useState(false);
  const [editReason, setEditReason] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);

  // ---- Handoff tab state ----
  const [projects, setProjects] = useState<EntityBrief[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(initialUrl.projectId);
  const [handoff, setHandoff] = useState<HandoffResponse | null>(null);
  const [handoffLoading, setHandoffLoading] = useState(false);

  // ---- Entities tab state ----
  const [entities, setEntities] = useState<EntityBrief[]>([]);
  const [duplicates, setDuplicates] = useState<Array<{ a: { id: number; name: string }; b: { id: number; name: string } }>>([]);
  const [entityKindFilter, setEntityKindFilter] = useState(initialUrl.entitiesQuery.kind);
  const [entitySearch, setEntitySearch] = useState(initialUrl.entitiesQuery.q);
  const [entitiesQuery, setEntitiesQuery] = useState<EntitiesQuery>(initialUrl.entitiesQuery);
  const [entitiesReload, setEntitiesReload] = useState(0);
  const [entitiesVisible, setEntitiesVisible] = useState(ENTITY_PAGE);
  const [entitiesLoading, setEntitiesLoading] = useState(false);
  const [aliasInputs, setAliasInputs] = useState<Record<number, string>>({});
  const [editingEntityId, setEditingEntityId] = useState<number | null>(null);
  const [editEntityName, setEditEntityName] = useState("");
  const [editEntityAttrs, setEditEntityAttrs] = useState("");
  const [mergeTargetFor, setMergeTargetFor] = useState<Record<number, number>>({});
  // 手动合并的目标下拉：聚焦/展开后才渲染 option，避免每张卡片都铺一份全量列表。
  const [mergePickerOpen, setMergePickerOpen] = useState<Record<number, boolean>>({});

  // ---- Metrics tab state ----
  const [metricsDays, setMetricsDays] = useState(initialUrl.metricsDays);
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [metricsLoading, setMetricsLoading] = useState(false);

  // 请求序号：只有最后一次请求能写回 state，慢的旧响应直接丢弃。
  const factsRequest = useRef(0);
  const mergeRequest = useRef(0);
  const projectsRequest = useRef(0);
  const handoffRequest = useRef(0);
  const entitiesRequest = useRef(0);
  const metricsRequest = useRef(0);
  const factCardRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const highlightDoneRef = useRef<number | null>(null);

  // 事件处理里要用「当前已提交的查询条件」，用 ref 读最新的那份。
  const factsQueryRef = useRef(factsQuery);
  factsQueryRef.current = factsQuery;
  const entitiesQueryRef = useRef(entitiesQuery);
  entitiesQueryRef.current = entitiesQuery;
  const selectedProjectIdRef = useRef(selectedProjectId);
  selectedProjectIdRef.current = selectedProjectId;
  const metricsDaysRef = useRef(metricsDays);
  metricsDaysRef.current = metricsDays;

  const loadFacts = useCallback(
    async (query: FactsQuery, cursor = "", append = false, silent = false) => {
      const request = ++factsRequest.current;
      if (append) setLoadingMore(true);
      else if (!silent) setFactsLoading(true);
      setFactsError(null);
      try {
        if (query.factId) {
          const { fact } = await apiGet<{ fact: FactHit }>(`/api/admin/context/fact?fact_id=${query.factId}`);
          if (request !== factsRequest.current) return;
          setFactsData(null);
          setFactsHits([fact]);
          return;
        }
        const qs = new URLSearchParams({ limit: "30" });
        if (query.q) qs.set("q", query.q);
        if (query.entityId) qs.set("entity_id", String(query.entityId));
        else if (query.entity) qs.set("entity", query.entity);
        if (query.types) qs.set("types", query.types);
        if (query.states === "all") qs.set("include_closed", "true");
        else if (query.states !== "open") qs.set("states", query.states);
        if (cursor) qs.set("cursor", cursor);
        const res = await apiGet<FactsResponse>(`/api/admin/context/facts?${qs.toString()}`);
        if (request !== factsRequest.current) return;
        setFactsData(res);
        setFactsHits((prev) => (append ? [...prev, ...(res.hits || [])] : res.hits || []));
      } catch (err) {
        if (request !== factsRequest.current) return;
        if (!append) {
          setFactsData(null);
          setFactsHits([]);
          setFactsError(err instanceof ApiError && (err.code === "not_found" || err.status === 404) ? "missing" : "failed");
        } else {
          showError(err);
        }
      } finally {
        if (request === factsRequest.current) {
          setFactsLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [showError],
  );

  const loadMergeCandidates = useCallback(async () => {
    const request = ++mergeRequest.current;
    setMergeLoading(true);
    try {
      const res = await apiGet<MergeCandidatesResponse>("/api/admin/context/merge_candidates?limit=50");
      if (request !== mergeRequest.current) return;
      setMergeCandidates(res.items || []);
      setMergeError(false);
    } catch (err) {
      if (request !== mergeRequest.current) return;
      setMergeError(true);
      showError(err);
    } finally {
      if (request === mergeRequest.current) setMergeLoading(false);
    }
  }, [showError]);

  const loadProjects = useCallback(async () => {
    const request = ++projectsRequest.current;
    try {
      const res = await apiGet<{ entities: EntityBrief[] }>("/api/admin/context/entities?kind=project");
      if (request !== projectsRequest.current) return;
      const list = res.entities || [];
      setProjects(list);
      setSelectedProjectId((prev) => (prev && list.some((p) => p.id === prev) ? prev : (list[0]?.id ?? null)));
    } catch (err) {
      if (request !== projectsRequest.current) return;
      showError(err);
    }
  }, [showError]);

  const loadHandoff = useCallback(
    async (pid: number | null, silent = false, offset = 0) => {
      const request = ++handoffRequest.current;
      if (!pid) {
        setHandoff(null);
        setHandoffLoading(false);
        return;
      }
      if (!silent) setHandoffLoading(true);
      try {
        const res = await apiGet<HandoffResponse>(`/api/admin/context/handoff?entity_id=${pid}&requirement_offset=${offset}`);
        if (request !== handoffRequest.current) return;
        setHandoff(prev => {
          if (!offset || prev?.project?.id !== res.project?.id) return res;
          const combined = [...(prev?.requirements ?? []), ...(res.requirements ?? [])];
          return { ...res, requirements: Array.from(new Map(combined.map(f => [f.id, f])).values()) };
        });
      } catch (err) {
        if (request !== handoffRequest.current) return;
        setHandoff(null);
        showError(err);
      } finally {
        if (request === handoffRequest.current) setHandoffLoading(false);
      }
    },
    [showError],
  );

  const loadEntities = useCallback(
    async (query: EntitiesQuery, silent = false) => {
      const request = ++entitiesRequest.current;
      if (!silent) setEntitiesLoading(true);
      try {
        const qs = new URLSearchParams({ limit: String(ENTITY_FETCH_LIMIT) });
        if (query.kind) qs.set("kind", query.kind);
        if (query.q) qs.set("q", query.q);
        const [entRes, dupRes] = await Promise.all([
          apiGet<{ entities: EntityBrief[] }>(`/api/admin/context/entities?${qs.toString()}`),
          apiGet<{ pairs: Array<{ a: { id: number; name: string }; b: { id: number; name: string } }> }>(
            "/api/admin/context/duplicates",
          ),
        ]);
        if (request !== entitiesRequest.current) return;
        setEntities(entRes.entities || []);
        setDuplicates(dupRes.pairs || []);
        setEntitiesVisible(ENTITY_PAGE);
      } catch (err) {
        if (request !== entitiesRequest.current) return;
        showError(err);
      } finally {
        if (request === entitiesRequest.current) setEntitiesLoading(false);
      }
    },
    [showError],
  );

  const loadMetrics = useCallback(
    async (days: number, silent = false) => {
      const request = ++metricsRequest.current;
      if (!silent) setMetricsLoading(true);
      try {
        const res = await apiGet<MetricsResponse>(`/api/admin/context/metrics?days=${days}`);
        if (request !== metricsRequest.current) return;
        setMetrics(res);
      } catch (err) {
        if (request !== metricsRequest.current) return;
        showError(err);
      } finally {
        if (request === metricsRequest.current) setMetricsLoading(false);
      }
    },
    [showError],
  );

  const handleMergeCandidate = async (candidate: MergeCandidate, action: "confirm" | "reject") => {
    if (mergeBusyId !== null) return;
    if (action === "confirm") {
      const ok = await confirm({
        title: t("确认合并"),
        message: t("确认把这两条事实合并为一条？合并后其中一条会标记为已合并，保留最新的一条。"),
        confirmLabel: t("确认合并"),
      });
      if (!ok) return;
    }
    setMergeBusyId(candidate.id);
    setMergeBusyAction(action);
    try {
      await apiPost<{ id: number; status: string }>(
        `/api/admin/context/merge_candidates/${candidate.id}/${action}`,
        {},
      );
      toast(action === "confirm" ? t("已确认合并") : t("已拒绝合并"));
      invalidateFactCache(candidate.fact_a.id);
      invalidateFactCache(candidate.fact_b.id);
      await Promise.all([loadMergeCandidates(), loadFacts(factsQueryRef.current, "", false, true)]);
    } catch (err) {
      showError(err);
    } finally {
      setMergeBusyId(null);
      setMergeBusyAction(null);
    }
  };

  // 把页签/筛选写回地址栏，但不触发 hashchange：路由只在换页签时回顶部，
  // 这里只想让地址可分享、可刷新。隐藏视图不写，免得盖掉别的视图的地址。
  // 基准取当前地址栏而不是 params（props 在 replaceState 后不会更新）。
  const syncUrl = useCallback(
    (patch: Record<string, string | null>) => {
      if (!viewActive) return;
      const raw = window.location.hash.replace(/^#/, "");
      const qIndex = raw.indexOf("?");
      const path = (qIndex >= 0 ? raw.slice(0, qIndex) : raw).replace(/^\/+/, "");
      if (path !== "journal/context") return;
      const next = new URLSearchParams(qIndex >= 0 ? raw.slice(qIndex + 1) : "");
      for (const [key, value] of Object.entries(patch)) {
        if (value) next.set(key, value);
        else next.delete(key);
      }
      const qs = next.toString();
      const target = `#/${path}${qs ? `?${qs}` : ""}`;
      if (window.location.hash !== target) window.history.replaceState(null, "", target);
    },
    [viewActive],
  );

  useEffect(() => {
    if (!params) return;
    const next = readUrlState(params);
    setTab(next.tab);
    if (next.tab === "facts") {
      setQueryText(next.factsQuery.q);
      setEntityInput(next.factsQuery.entity);
      setSelectedEntityId(next.entityId);
      setTypeFilter(next.factsQuery.types);
      setStateFilter(next.factsQuery.states);
      setFactsQuery((prev) => (sameFactsQuery(prev, next.factsQuery) ? prev : next.factsQuery));
    }
    if (next.tab === "entities") {
      setEntitySearch(next.entitiesQuery.q);
      setEntityKindFilter(next.entitiesQuery.kind);
      setEntitiesQuery((prev) =>
        prev.kind === next.entitiesQuery.kind && prev.q === next.entitiesQuery.q ? prev : next.entitiesQuery,
      );
    }
    if (next.tab === "handoff") setSelectedProjectId(next.projectId);
    if (next.tab === "metrics") setMetricsDays(next.metricsDays);
    highlightDoneRef.current = null;
    setHighlightOn(false);
    setHighlightFactId(next.factId);
  }, [params]);

  // 输入框防抖：停手约 300ms 才把草稿提交成查询条件，敲字不再逐字符发请求。
  useEffect(() => {
    if (tab !== "facts") return;
    const timer = window.setTimeout(() => {
      const next: FactsQuery = {
        factId: highlightFactId,
        q: queryText.trim(),
        entity: entityInput.trim(),
        entityId: selectedEntityId,
        types: typeFilter,
        states: stateFilter,
      };
      setFactsQuery((prev) => (sameFactsQuery(prev, next) ? prev : next));
      syncUrl({
        q: next.q || null,
        entity: next.entity || null,
        entity_id: next.entityId ? String(next.entityId) : null,
      });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [tab, queryText, entityInput, selectedEntityId, typeFilter, stateFilter, highlightFactId, syncUrl]);

  useEffect(() => {
    if (tab !== "entities") return;
    const timer = window.setTimeout(() => {
      const next: EntitiesQuery = { kind: entityKindFilter, q: entitySearch.trim() };
      setEntitiesQuery((prev) => (prev.kind === next.kind && prev.q === next.q ? prev : next));
      syncUrl({ q: next.q || null });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [tab, entityKindFilter, entitySearch, syncUrl]);

  // 回车 / 点「查询」「刷新」：不等防抖，立刻按当前草稿拉一次。
  const submitFactsQuery = () => {
    const next: FactsQuery = {
      factId: highlightFactId,
      q: queryText.trim(),
      entity: entityInput.trim(),
      entityId: selectedEntityId,
      types: typeFilter,
      states: stateFilter,
    };
    setFactsQuery((prev) => (sameFactsQuery(prev, next) ? prev : next));
    syncUrl({
      q: next.q || null,
      entity: next.entity || null,
      entity_id: next.entityId ? String(next.entityId) : null,
    });
    setFactsReload((n) => n + 1);
  };

  const submitEntitiesQuery = () => {
    const next: EntitiesQuery = { kind: entityKindFilter, q: entitySearch.trim() };
    setEntitiesQuery((prev) => (prev.kind === next.kind && prev.q === next.q ? prev : next));
    syncUrl({ q: next.q || null });
    setEntitiesReload((n) => n + 1);
  };

  // 隐藏视图不响应刷新信号：只记下欠账，切回前台再补拉一次；单纯切回前台不重拉。
  const refreshGate = useRef({ active: viewActive, signal: refreshSignal, pending: false });

  // 页签级加载：合并候选、项目列表；刷新信号变化时再静默补拉当前页签的数据。
  useEffect(() => {
    const gate = refreshGate.current;
    const becameActive = viewActive && !gate.active;
    gate.active = viewActive;
    if (!viewActive) {
      if (refreshSignal !== gate.signal) {
        gate.signal = refreshSignal;
        gate.pending = true;
      }
      return;
    }
    const signalChanged = refreshSignal !== gate.signal;
    gate.signal = refreshSignal;
    const catchUp = gate.pending;
    gate.pending = false;
    if (becameActive && !catchUp) return;
    const refreshOnly = signalChanged || catchUp;
    if (tab === "facts") {
      void loadMergeCandidates();
      if (refreshOnly) void loadFacts(factsQueryRef.current, "", false, true);
    } else if (tab === "handoff") {
      void loadProjects();
      if (refreshOnly) void loadHandoff(selectedProjectIdRef.current, true);
    } else if (tab === "entities") {
      if (refreshOnly) void loadEntities(entitiesQueryRef.current, true);
    } else if (tab === "metrics") {
      if (refreshOnly) void loadMetrics(metricsDaysRef.current, true);
    }
  }, [
    tab,
    refreshSignal,
    viewActive,
    loadMergeCandidates,
    loadFacts,
    loadProjects,
    loadHandoff,
    loadEntities,
    loadMetrics,
  ]);

  // 事实列表只认已提交的查询条件；切换筛选用骨架屏，变更后的刷新走静默。
  const factsActiveRef = useRef(viewActive);
  useEffect(() => {
    if (tab !== "facts") return;
    const becameActive = viewActive && !factsActiveRef.current;
    factsActiveRef.current = viewActive;
    if (!viewActive || becameActive) return;
    void loadFacts(factsQuery, "", false);
  }, [tab, factsQuery, factsReload, viewActive, loadFacts]);

  const entitiesActiveRef = useRef(viewActive);
  useEffect(() => {
    if (tab !== "entities") return;
    const becameActive = viewActive && !entitiesActiveRef.current;
    entitiesActiveRef.current = viewActive;
    if (!viewActive || becameActive) return;
    void loadEntities(entitiesQuery, false);
  }, [tab, entitiesQuery, entitiesReload, viewActive, loadEntities]);

  const metricsActiveRef = useRef(viewActive);
  useEffect(() => {
    if (tab !== "metrics") return;
    const becameActive = viewActive && !metricsActiveRef.current;
    metricsActiveRef.current = viewActive;
    if (!viewActive || becameActive) return;
    void loadMetrics(metricsDays, false);
  }, [tab, metricsDays, viewActive, loadMetrics]);

  useEffect(() => {
    if (tab === "handoff" && selectedProjectId) void loadHandoff(selectedProjectId);
  }, [tab, selectedProjectId, loadHandoff]);

  // 命令面板深链：列表里有这条事实就滚过去并高亮几秒；找不到就什么都不做。
  useEffect(() => {
    if (highlightFactId === null) return;
    if (highlightDoneRef.current === highlightFactId) return;
    if (!factsHits.some((f) => f.id === highlightFactId)) return;
    highlightDoneRef.current = highlightFactId;
    setHighlightOn(true);
    const node = factCardRefs.current[highlightFactId];
    window.requestAnimationFrame(() => node?.scrollIntoView({ behavior: "smooth", block: "center" }));
  }, [factsHits, highlightFactId]);

  useEffect(() => {
    if (!highlightOn) return;
    const timer = window.setTimeout(() => setHighlightOn(false), 3000);
    return () => window.clearTimeout(timer);
  }, [highlightOn]);

  const fetchEvidence = async (mids: number[]) => {
    if (mids.length === 0) return;
    setEvidenceError((prev) => {
      const next = { ...prev };
      for (const mid of mids) delete next[mid];
      return next;
    });
    const results = await Promise.allSettled(
      mids.map((mid) => apiGet<EvidenceData>(`/api/admin/context/evidence?id=${mid}`)),
    );
    const loaded: EvidenceData[] = [];
    const failed: number[] = [];
    results.forEach((res, idx) => {
      if (res.status === "fulfilled") loaded.push(res.value);
      else failed.push(mids[idx]);
    });
    if (loaded.length > 0) {
      setEvidenceCache((prev) => {
        const next = { ...prev };
        for (const ev of loaded) next[ev.material_id] = ev;
        return next;
      });
    }
    if (failed.length > 0) {
      setEvidenceError((prev) => {
        const next = { ...prev };
        for (const mid of failed) next[mid] = true;
        return next;
      });
      const firstRejected = results.find((r): r is PromiseRejectedResult => r.status === "rejected");
      if (firstRejected) showError(firstRejected.reason);
    }
  };

  const fetchEdits = async (fid: number) => {
    setEditsError((prev) => ({ ...prev, [fid]: false }));
    try {
      const res = await apiGet<{ edits: FactEditRow[] }>(`/api/admin/context/fact/edits?fact_id=${fid}`);
      setEditsCache((prev) => ({ ...prev, [fid]: res.edits || [] }));
      setEditsLoaded((prev) => ({ ...prev, [fid]: true }));
    } catch (err) {
      setEditsError((prev) => ({ ...prev, [fid]: true }));
      showError(err);
    }
  };

  // 保存/纠正/确认之后清掉这条事实的修改历史缓存；面板开着就立刻重拉。
  const invalidateFactCache = (factId: number, refetch = true) => {
    setEditsCache((prev) => {
      const next = { ...prev };
      delete next[factId];
      return next;
    });
    setEditsLoaded((prev) => {
      const next = { ...prev };
      delete next[factId];
      return next;
    });
    setEditsError((prev) => {
      const next = { ...prev };
      delete next[factId];
      return next;
    });
    if (refetch && evidenceOpen[factId]) void fetchEdits(factId);
  };

  const toggleEvidence = async (fact: FactHit) => {
    const fid = fact.id;
    const nextOpen = !evidenceOpen[fid];
    setEvidenceOpen((prev) => ({ ...prev, [fid]: nextOpen }));
    if (!nextOpen) return;
    // 依据按材料缓存、修改历史按事实缓存：展开过就不再重拉，失败的那几条留着重试。
    const missingMids = fact.evidence_ids.filter((mid) => !evidenceCache[mid] && !evidenceError[mid]);
    const jobs: Array<Promise<void>> = [];
    if (missingMids.length > 0) jobs.push(fetchEvidence(missingMids));
    if (!editsLoaded[fid] && !editsError[fid]) jobs.push(fetchEdits(fid));
    await Promise.all(jobs);
  };

  const handleConfirmFact = async (factId: number, action: "confirm" | "reject") => {
    if (busyFactIds.has(factId)) return;
    setBusyFactIds((prev) => new Set(prev).add(factId));
    try {
      await apiPost("/api/admin/context/confirm", { fact_id: factId, action });
      toast(action === "confirm" ? t("已确认") : t("已驳回"));
      invalidateFactCache(factId);
      if (tab === "handoff" && selectedProjectId) await loadHandoff(selectedProjectId, true);
      else await loadFacts(factsQueryRef.current, "", false, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyFactIds((prev) => { const n = new Set(prev); n.delete(factId); return n; });
    }
  };

  const handleMarkDone = async (fact: FactHit) => {
    if (busyFactIds.has(fact.id)) return;
    setBusyFactIds((prev) => new Set(prev).add(fact.id));
    try {
      await apiPost("/api/admin/context/fact/update", {
        fact_id: fact.id,
        state: "done",
        reason: t("网页标记完成"),
      });
      toast(t("已标记为完成"));
      invalidateFactCache(fact.id);
      if (tab === "handoff" && selectedProjectId) await loadHandoff(selectedProjectId, true);
      else await loadFacts(factsQueryRef.current, "", false, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyFactIds((prev) => { const n = new Set(prev); n.delete(fact.id); return n; });
    }
  };

  const startEditFact = (fact: FactHit) => {
    setEditingFactId(fact.id);
    setEditStatement(fact.statement);
    setEditPerson(fact.entities.find((entity) => entity.kind === "person")?.name ?? "");
    setEditState(fact.state);
    setEditDueAt(fact.due_at || "");
    setEditSensitive(fact.sensitivity === "sensitive");
    setEditReason("");
  };

  const saveEditFact = async (fact: FactHit) => {
    setSavingEdit(true);
    try {
      await apiPost("/api/admin/context/fact/update", {
        fact_id: fact.id,
        statement: editStatement.trim() || undefined,
        person_name: fact.type === "note" && fact.entities.filter((entity) => entity.kind === "person").length === 1
          ? editPerson.trim() || undefined : undefined,
        state: editState !== fact.state ? editState : undefined,
        due_at: duePatch(fact.due_at, editDueAt),
        sensitivity: editSensitive ? "sensitive" : "normal",
        reason: editReason.trim(),
      });
      setEditingFactId(null);
      toast(t("事实已更新"));
      invalidateFactCache(fact.id);
      if (tab === "handoff" && selectedProjectId) await loadHandoff(selectedProjectId, true);
      else await loadFacts(factsQueryRef.current, "", false, true);
    } catch (err) {
      showError(err);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDeleteFact = async (factId: number) => {
    if (busyFactIds.has(factId)) return;
    const ok = await confirm({
      title: t("删除事实"),
      message: t("确定永久删除这条事实以及不再被引用的原始材料吗？此操作不可恢复。"),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    setBusyFactIds((prev) => new Set(prev).add(factId));
    try {
      await apiPost("/api/admin/context/fact/delete", { fact_id: factId });
      toast(t("已删除"));
      invalidateFactCache(factId, false);
      if (factsQueryRef.current.factId === factId) {
        navigateTo("#/journal/context?tab=facts");
      } else if (tab === "handoff" && selectedProjectId) {
        await loadHandoff(selectedProjectId, true);
      } else {
        await loadFacts(factsQueryRef.current, "", false, true);
      }
    } catch (err) {
      showError(err);
    } finally {
      setBusyFactIds((prev) => { const n = new Set(prev); n.delete(factId); return n; });
    }
  };

  const handleCreateFact = async () => {
    if (!newStatement.trim()) return;
    setAdding(true);
    try {
      const ents = newEntities
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean)
        .map((name) => ({ name }));
      const { fact_id } = await apiPost<{ fact_id: number }>("/api/admin/context/fact", {
        type: newType,
        statement: newStatement.trim(),
        entities: newProject.trim() ? [{ kind: "project", name: newProject.trim() }, ...ents] : ents,
        due_at: newDueAt.trim() || undefined,
        sensitivity: newSensitive ? "sensitive" : "normal",
      });
      setNewStatement("");
      setNewProject("");
      setNewEntities("");
      setNewDueAt("");
      setNewSensitive(false);
      setShowAdd(false);
      toast(t("已添加事实"));
      navigateTo(`#/journal/context?tab=facts&fact_id=${fact_id}`);
    } catch (err) {
      showError(err);
    } finally {
      setAdding(false);
    }
  };

  const handleConfirmAlias = async (entityId: number, alias: string) => {
    if (!alias.trim() || busyEntityIds.has(entityId)) return;
    setBusyEntityIds((prev) => new Set(prev).add(entityId));
    try {
      await apiPost("/api/admin/context/entity/alias", { entity_id: entityId, alias: alias.trim() });
      setAliasInputs((prev) => ({ ...prev, [entityId]: "" }));
      toast(t("别名已确认"));
      await loadEntities(entitiesQueryRef.current, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyEntityIds((prev) => { const n = new Set(prev); n.delete(entityId); return n; });
    }
  };

  const startEditEntity = (ent: EntityBrief) => {
    setEditingEntityId(ent.id);
    setEditEntityName(ent.name);
    setEditEntityAttrs(JSON.stringify(ent.attrs || {}, null, 2));
  };

  const saveEditEntity = async (entityId: number) => {
    if (!editEntityName.trim() || busyEntityIds.has(entityId)) return;
    let attrs: Record<string, unknown> = {};
    if (editEntityAttrs.trim()) {
      try {
        attrs = JSON.parse(editEntityAttrs) as Record<string, unknown>;
      } catch {
        toast(t("属性 JSON 格式有误"), true);
        return;
      }
    }
    setBusyEntityIds((prev) => new Set(prev).add(entityId));
    try {
      await apiPost("/api/admin/context/entity/update", {
        entity_id: entityId,
        name: editEntityName.trim(),
        attrs,
      });
      setEditingEntityId(null);
      toast(t("对象已更新"));
      await loadEntities(entitiesQueryRef.current, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyEntityIds((prev) => { const n = new Set(prev); n.delete(entityId); return n; });
    }
  };

  const handleMergeEntities = async (keepId: number, dropId: number, keepName: string, dropName: string) => {
    if (busyEntityIds.has(keepId) || busyEntityIds.has(dropId)) return;
    const ok = await confirm({
      title: t("合并对象"),
      message: t("将「{0}」合并入「{1}」？合并后旧对象的别名与所有事实依据均保留，重定向不可自动撤回。", dropName, keepName),
      confirmLabel: t("确认合并"),
      danger: true,
    });
    if (!ok) return;
    setBusyEntityIds((prev) => { const n = new Set(prev); n.add(keepId); n.add(dropId); return n; });
    try {
      await apiPost("/api/admin/context/entity/merge", { keep: keepId, drop: dropId });
      toast(t("已合并对象"));
      await loadEntities(entitiesQueryRef.current, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyEntityIds((prev) => { const n = new Set(prev); n.delete(keepId); n.delete(dropId); return n; });
    }
  };

  const handleFeedback = async (queryId: number, verdict: "hit" | "miss" | "wrong_entity" | "stale") => {
    if (busyMetricIds.has(queryId)) return;
    setBusyMetricIds((prev) => new Set(prev).add(queryId));
    try {
      await apiPost("/api/admin/context/feedback", { query_id: queryId, verdict });
      toast(t("已标记观测结果"));
      await loadMetrics(metricsDaysRef.current, true);
    } catch (err) {
      showError(err);
    } finally {
      setBusyMetricIds((prev) => { const n = new Set(prev); n.delete(queryId); return n; });
    }
  };

  const visibleFacts = factsHits.filter((fact) =>
    factsQuery.q.trim() || factsQuery.factId || !isHidden(`fact:${fact.id}`));
  const renderFactCard = (fact: FactHit) => {
    const isEditing = editingFactId === fact.id;
    const factBusy = busyFactIds.has(fact.id);
    const evOpen = !!evidenceOpen[fact.id];
    const edits = editsCache[fact.id] || [];
    const isHighlighted = highlightOn && highlightFactId === fact.id;
    return (
      <div
        key={fact.id}
        ref={(node) => {
          factCardRefs.current[fact.id] = node;
        }}
      >
        <Card
          className={`space-y-2.5 transition-colors duration-700 ${
            isHighlighted ? "bg-[var(--accent-soft)]/40 ring-2 ring-[var(--accent)]" : ""
          }`}
        >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone={memoryTone(factMemoryKind(fact))}>{fact.type === "note" && fact.entities.some((entity) => entity.kind === "person")
              ? t("人物") : factTypeLabel(fact.type, t)}</Badge>
            <Badge tone={stateTone(fact.state)}>{stateLabel(fact.state, t)}</Badge>
            <Badge tone="neutral">{originLabel(fact.origin, t)}</Badge>
            {fact.sensitivity === "sensitive" && <Badge tone="warn">{t("敏感")}</Badge>}
            <span className="text-xs text-[var(--text-muted)]">#{fact.id}</span>
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
            <span>{fmtTime(fact.event_at, lang)}</span>
            {fact.due_at && (
              <span className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5">
                {t("期限：")}
                {fmtTime(fact.due_at, lang)}
              </span>
            )}
            <FactSharing id={fact.id} />
            <HideMemoryButton id={`fact:${fact.id}`} label={factDisplayText(fact, t("记忆"))} />
          </div>
        </div>

        {/* 敏感事实在网页端从不折叠，始终完整展示正文 */}
        {isEditing ? (
          <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 p-3">
            {fact.type === "note" && fact.entities.filter((entity) => entity.kind === "person").length === 1 &&
              <label className="block text-xs text-[var(--text-muted)]">
                {t("人物姓名")}
                <input className="lk-input mt-1 w-full text-sm" value={editPerson}
                  onChange={(event) => setEditPerson(event.target.value)} />
              </label>}
            <textarea
              className="lk-input w-full min-h-[70px] text-sm"
              value={editStatement}
              onChange={(e) => setEditStatement(e.target.value)}
            />
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <select className="lk-input text-xs" value={editState} onChange={(e) => setEditState(e.target.value)}>
                {FACT_STATES.map((st) => (
                  <option key={st} value={st}>
                    {stateLabel(st, t)}
                  </option>
                ))}
              </select>
              <input
                type="text"
                className="lk-input text-xs"
                placeholder={t("期限 ISO 8601（可选）")}
                value={editDueAt}
                onChange={(e) => setEditDueAt(e.target.value)}
              />
              <label className="flex items-center gap-2 text-xs text-[var(--text-primary)]">
                <input
                  type="checkbox"
                  checked={editSensitive}
                  onChange={(e) => setEditSensitive(e.target.checked)}
                />
                <span>{t("标记为敏感")}</span>
              </label>
            </div>
            <input
              type="text"
              className="lk-input w-full text-xs"
              placeholder={t("修改原因（建议填写）")}
              value={editReason}
              onChange={(e) => setEditReason(e.target.value)}
            />
            <div className="flex items-center gap-2">
              <Button size="sm" variant="primary" disabled={savingEdit} onClick={() => void saveEditFact(fact)}>
                {t("保存")}
              </Button>
              <Button size="sm" disabled={savingEdit} onClick={() => setEditingFactId(null)}>
                {t("取消")}
              </Button>
            </div>
          </div>
        ) : (
          <p className="m-0 whitespace-pre-wrap break-words text-sm leading-relaxed text-[var(--text-primary)]">
            {fact.requirement_status ? fact.statement : factDisplayText(fact, t("暂无整理后的摘要"))}
          </p>
        )}

        {!isEditing && fact.requirement_status && (
          <div className="space-y-2 text-xs text-[var(--text-muted)]">
            <Badge tone={fact.requirement_status === "review" ? "warn" : "neutral"}>
              {fact.requirement_status === "current" ? t("当前要求") :
                fact.requirement_status === "historical" ? t("历史要求") : t("要求待核对")}
            </Badge>
            <span className="ml-2 break-all">{fact.topic_key}</span>
            {fact.expressed_at && <p>{fact.condition} · {t("原话时间")} {fmtTime(fact.expressed_at, lang)} · {fact.review_reason}</p>}
            {fact.requirement_status === "review" && ["proposed", "confirmed", "disputed"].includes(fact.state) &&
              <details>
                <summary className="cursor-pointer text-[var(--accent)]">{t("核对原话与适用条件")}</summary>
                <form className="mt-2 grid gap-2" onSubmit={async e => {
                  e.preventDefault();
                  if (busyFactIds.has(fact.id)) return;
                  const data = new FormData(e.currentTarget);
                  setBusyFactIds((prev) => new Set(prev).add(fact.id));
                  try {
                    await apiPost("/api/admin/context/requirement/review", {
                      fact_id: fact.id, project_id: fact.entities.find(e => e.kind === "project")?.id,
                      expected: fact.statement, condition: data.get("condition"),
                      expressed_at: new Date(String(data.get("time"))).toISOString(), reason: data.get("reason"),
                    });
                    toast(t("核对结果已保存"));
                    invalidateFactCache(fact.id);
                    if (tab === "handoff" && selectedProjectId) await loadHandoff(selectedProjectId, true);
                    else await loadFacts(factsQueryRef.current, "", false, true);
                  } catch (err) { showError(err); }
                  finally {
                    setBusyFactIds((prev) => { const n = new Set(prev); n.delete(fact.id); return n; });
                  }
                }}>
                  <p>{t("只核对一条要求。相同项目、主题和条件下，较新的原话将替代旧要求。兼容条款请分开填写。")}</p>
                  <label>{t("原话时间（本机时区）")}<input name="time" type="datetime-local" step="0.001" required className="lk-input mt-1 w-full" /></label>
                  <label>{t("适用条件")}<input name="condition" maxLength={100} required defaultValue={fact.condition} className="lk-input mt-1 w-full" /></label>
                  <label>{t("核对依据或变更原因（随事实共享）")}<input name="reason" maxLength={500} required className="lk-input mt-1 w-full" /></label>
                  <Button type="submit" size="sm" variant="primary" disabled={factBusy}>{t("保存核对结果")}</Button>
                </form>
              </details>}
          </div>
        )}

        {fact.state === "merged" && (
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {fact.duplicate_of ? t("已合并入 #{0}", fact.duplicate_of) : t("已合并入其他事实")}
          </p>
        )}

        {fact.entities.length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5">
            {fact.entities.map((ent) => (
              <button
                key={ent.id}
                type="button"
                onClick={() => {
                  navigateTo(`#/journal/context?${new URLSearchParams({
                    tab: "facts", entity: ent.name, entity_id: String(ent.id),
                  })}`);
                }}
                className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-2 py-0.5 text-xs text-[var(--text-primary)] hover:border-[var(--accent)] cursor-pointer"
              >
                {ent.name} <span className="text-[var(--text-muted)]">({entityKindLabel(ent.kind, t)})</span>
              </button>
            ))}
          </div>
        )}

        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-hairline)]/70 pt-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Button size="sm" variant="ghost" onClick={() => void toggleEvidence(fact)}>
              <Eye className="h-3.5 w-3.5" aria-hidden="true" />
              <span>
                {t("依据与历史")} ({fact.evidence_ids.length})
              </span>
              {evOpen ? <ChevronUp className="h-3.5 w-3.5" /> : <ChevronDown className="h-3.5 w-3.5" />}
            </Button>
            {(fact.state === "proposed" || fact.state === "disputed") && (
              <>
                {!fact.requirement_status && <Button size="sm" variant="primary" disabled={factBusy} onClick={() => void handleConfirmFact(fact.id, "confirm")}>
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("确认")}</span>
                </Button>}
                <Button size="sm" disabled={factBusy} onClick={() => void handleConfirmFact(fact.id, "reject")}>
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("驳回")}</span>
                </Button>
              </>
            )}
            {fact.state === "confirmed" && ["todo", "commitment", "appointment", "next", "blocker", "goal"].includes(fact.type) && (
              <Button size="sm" disabled={factBusy} onClick={() => void handleMarkDone(fact)}>
                {t("标为已完成")}
              </Button>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button size="sm" variant="ghost" disabled={factBusy} onClick={() => startEditFact(fact)}>
              <Edit3 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("纠正")}</span>
            </Button>
            <Button size="sm" variant="danger-ghost" disabled={factBusy} onClick={() => void handleDeleteFact(fact.id)}>
              <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("删除")}</span>
            </Button>
          </div>
        </div>

        {evOpen && (
          <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/30 p-3 text-xs">
            <div className="font-medium text-[var(--text-primary)]">{t("原始材料依据")}</div>
            {fact.evidence_ids.length === 0 ? (
              <div className="text-[var(--text-muted)]">{t("暂无关联材料")}</div>
            ) : (
              fact.evidence_ids.map((mid) => {
                const ev = evidenceCache[mid];
                return (
                  <div key={mid} className="rounded border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-2">
                    {ev ? (
                      <>
                        <div className="mb-1 flex flex-wrap items-center gap-2 text-[var(--text-muted)]">
                          <span>#{ev.material_id}</span>
                          <span>
                            {ev.source_type}
                            {ev.source_client ? ` / ${ev.source_client}` : ""}
                          </span>
                          <span>
                            {t("发生：")}
                            {fmtTime(ev.occurred_at, lang)}
                          </span>
                          <span>
                            {t("接收：")}
                            {fmtTime(ev.received_at, lang)}
                          </span>
                          {ev.sensitivity === "sensitive" && <Badge tone="warn">{t("敏感")}</Badge>}
                        </div>
                        <div className="whitespace-pre-wrap break-words text-[var(--text-primary)]"><TurnReading body={ev.body} /></div>
                      </>
                    ) : evidenceError[mid] ? (
                      <div className="flex flex-wrap items-center gap-2 text-[var(--bad-fg)]">
                        <span>{t("依据加载失败")}</span>
                        <button
                          type="button"
                          className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent-fg)] underline"
                          onClick={() => void fetchEvidence([mid])}
                        >
                          {t("重试")}
                        </button>
                      </div>
                    ) : (
                      <div className="text-[var(--text-muted)]">{t("加载中…")}</div>
                    )}
                  </div>
                );
              })
            )}
            <div className="pt-1 font-medium text-[var(--text-primary)]">{t("修改历史")}</div>
            {editsError[fact.id] ? (
              <div className="flex flex-wrap items-center gap-2 text-[var(--bad-fg)]">
                <span>{t("修改历史加载失败")}</span>
                <button
                  type="button"
                  className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent-fg)] underline"
                  onClick={() => void fetchEdits(fact.id)}
                >
                  {t("重试")}
                </button>
              </div>
            ) : !editsLoaded[fact.id] ? (
              <div className="text-[var(--text-muted)]">{t("加载中…")}</div>
            ) : edits.length === 0 ? (
              <div className="text-[var(--text-muted)]">{t("暂无修改记录")}</div>
            ) : (
              <ul className="m-0 space-y-1 pl-4">
                {edits.map((ed) => (
                  <li key={ed.id} className="break-words text-[var(--text-muted)]">
                    <span className="text-[var(--text-primary)]">{ed.actor}</span> · {fmtTime(ed.at, lang)} ·{" "}
                    <span>{ed.field === "person_name" ? t("人物姓名") : ed.field === "statement" ? t("事实陈述")
                      : ed.field === "due_at" ? t("截止时间") : ed.field}</span>{" · "}
                    {ed.before ?? "∅"} → {ed.after ?? "∅"}
                    {ed.reason ? `（${ed.reason}）` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        </Card>
      </div>
    );
  };

  // 「最新情况」：取未合并事实中最晚的 event_at(完成/发生时间)。
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("上下文与事实")}
          </h1>
          <Button size="sm" variant="ghost" onClick={() => navigateTo("#/journal/timeline?section=transcript")}>
            {t("查看录音转写")}
          </Button>
        </div>
        <div className="max-w-full overflow-x-auto lk-nav-scroll">
          <SegmentedControl<ContextTab>
            value={tab}
            onChange={(next) => {
              const target = new URLSearchParams({ tab: next });
              if (next === "facts") {
                if (queryText.trim()) target.set("q", queryText.trim());
                if (entityInput.trim()) target.set("entity", entityInput.trim());
                if (selectedEntityId) target.set("entity_id", String(selectedEntityId));
                if (typeFilter) target.set("types", typeFilter);
                if (stateFilter !== "open") target.set("states", stateFilter);
              } else if (next === "entities") {
                if (entitySearch.trim()) target.set("q", entitySearch.trim());
                if (entityKindFilter) target.set("kind", entityKindFilter);
              } else if (next === "handoff" && selectedProjectId) {
                target.set("entity_id", String(selectedProjectId));
              } else if (next === "metrics" && metricsDays !== 7) {
                target.set("days", String(metricsDays));
              }
              navigateTo(`#/journal/context?${target}`);
            }}
            ariaLabel={t("上下文子视图")}
            options={[
              { value: "facts", label: t("事实与依据") },
              { value: "handoff", label: t("项目交接") },
              { value: "entities", label: t("对象与合并") },
              { value: "metrics", label: t("观测") },
            ]}
          />
        </div>
      </div>

      <MaterialFailures context refreshSignal={refreshSignal} />

      {tab === "facts" && (
        <div role="tabpanel" className="space-y-3">
          {highlightFactId ? (
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-sm font-medium">{t("事实 #{0}", highlightFactId)}</h2>
              <Button size="sm" onClick={() => navigateTo("#/journal/context?tab=facts")}>{t("返回事实列表")}</Button>
            </div>
          ) : (
          <Card className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                className="lk-input min-w-[220px] flex-1 basis-full text-sm sm:basis-auto"
                placeholder={t("关键词搜索事实…")}
                value={queryText}
                onChange={(e) => setQueryText(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && submitFactsQuery()}
              />
              <input
                type="text"
                className="lk-input min-w-[140px] flex-1 text-sm sm:w-44 sm:flex-none"
                placeholder={t("对象名（可选）")}
                value={entityInput}
                onChange={(e) => {
                  setEntityInput(e.target.value);
                  setSelectedEntityId(null);
                }}
                onKeyDown={(e) => e.key === "Enter" && submitFactsQuery()}
              />
              <select
                className="lk-input min-w-[140px] flex-1 text-sm sm:w-auto sm:flex-none"
                value={typeFilter}
                onChange={(e) => {
                  setTypeFilter(e.target.value);
                  syncUrl({ types: e.target.value });
                }}
              >
                <option value="">{t("全部类型")}</option>
                <option value="todo,commitment,decision">{t("待办与决定")}</option>
                {FACT_TYPES.map((ft) => (
                  <option key={ft} value={ft}>
                    {factTypeLabel(ft, t)}
                  </option>
                ))}
              </select>
              <select
                className="lk-input min-w-[140px] flex-1 text-sm sm:w-auto sm:flex-none"
                value={stateFilter}
                onChange={(e) => {
                  setStateFilter(e.target.value);
                  syncUrl({ states: e.target.value === "open" ? null : e.target.value });
                }}
              >
                <option value="open">{t("有效中（默认）")}</option>
                <option value="all">{t("全部（含历史）")}</option>
                {FACT_STATES.map((st) => (
                  <option key={st} value={st}>
                    {stateLabel(st, t)}
                  </option>
                ))}
              </select>
              <div className="flex shrink-0 items-center gap-2">
                <Button size="sm" variant="primary" onClick={submitFactsQuery}>
                  <RefreshCw className={`h-3.5 w-3.5 ${factsLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                  <span>{t("查询")}</span>
                </Button>
                <Button size="sm" onClick={() => setShowAdd((v) => !v)}>
                  <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("新增事实")}</span>
                </Button>
              </div>
            </div>

            {selectedEntityId && (
              <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                <span>
                  {t("已锁定对象 ID:")} #{selectedEntityId}
                </span>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setSelectedEntityId(null);
                    setEntityInput("");
                    syncUrl({ entity: null, entity_id: null });
                  }}
                >
                  {t("清除对象筛选")}
                </Button>
              </div>
            )}

            {showAdd && (
              <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 p-3">
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                  <select className="lk-input text-xs" value={newType} onChange={(e) => setNewType(e.target.value)}>
                    {FACT_TYPES.map((ft) => (
                      <option key={ft} value={ft}>
                        {factTypeLabel(ft, t)}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    className="lk-input text-xs"
                    placeholder={t("关联对象（逗号分隔）")}
                    value={newEntities}
                    onChange={(e) => setNewEntities(e.target.value)}
                  />
                  <input
                    type="text"
                    className="lk-input text-xs"
                    placeholder={t("约定/截止时间 ISO（可选）")}
                    value={newDueAt}
                    onChange={(e) => setNewDueAt(e.target.value)}
                  />
                </div>
                <input
                  className="lk-input w-full text-xs"
                  aria-label={t("项目名称（可选，可填新项目）")}
                  placeholder={t("项目名称（可选，可填新项目）")}
                  value={newProject}
                  onChange={(e) => setNewProject(e.target.value)}
                />
                <textarea
                  className="lk-input w-full min-h-[64px] text-sm"
                  placeholder={t("一句话记录事实（默认以用户本人确认状态保存）")}
                  value={newStatement}
                  onChange={(e) => setNewStatement(e.target.value)}
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="flex items-center gap-2 text-xs">
                    <input
                      type="checkbox"
                      checked={newSensitive}
                      onChange={(e) => setNewSensitive(e.target.checked)}
                    />
                    <span>{t("标为敏感事实（不折叠显示，仅限制无权 MCP 令牌读取）")}</span>
                  </label>
                  <Button size="sm" variant="primary" disabled={adding} onClick={() => void handleCreateFact()}>
                    {t("保存事实")}
                  </Button>
                </div>
              </div>
            )}
          </Card>
          )}

          {!highlightFactId && (mergeCandidates.length > 0 || mergeError) && (
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <GitMerge className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
                <span>{t("待确认合并")}</span>
                {mergeCandidates.length > 0 && <Badge tone="warn">{mergeCandidates.length}</Badge>}
              </span>
            }
            subtitle={t("系统发现可能重复的事实，确认后合并为一条，拒绝后不再提示。")}
            actions={
              <Button size="sm" variant="ghost" disabled={mergeLoading} onClick={() => void loadMergeCandidates()}>
                <RefreshCw className={`h-3.5 w-3.5 ${mergeLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                <span>{t("刷新")}</span>
              </Button>
            }
          >
            {mergeError ? (
              <Banner tone="bad">
                {t("加载待确认合并失败。")}{" "}
                <button
                  type="button"
                  className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent-fg)] underline"
                  onClick={() => void loadMergeCandidates()}
                >
                  {t("重试")}
                </button>
              </Banner>
            ) : mergeLoading && mergeCandidates.length === 0 ? (
              <SkeletonList count={1} />
            ) : mergeCandidates.length === 0 ? (
              <p className="m-0 text-sm text-[var(--text-muted)]">{t("没有待确认的合并项。")}</p>
            ) : (
              <div className="space-y-2.5">
                {mergeCandidates.map((cand) => {
                  const busy = mergeBusyId === cand.id;
                  return (
                    <div
                      key={cand.id}
                      className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3"
                    >
                      <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                        <span>#{cand.id}</span>
                        <Badge tone="neutral">{t("来源分类：{0}", cand.category)}</Badge>
                        <Badge tone="warn">{t("相似度 {0}", `${Math.round(cand.similarity * 100)}%`)}</Badge>
                        <span>{fmtTime(cand.created_at, lang)}</span>
                      </div>
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        {[cand.fact_a, cand.fact_b].map((f, idx) => (
                          <div
                            key={`${f.id}-${idx}`}
                            className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-2 text-sm"
                          >
                            <div className="mb-1 flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                              <Badge tone="accent">{factTypeLabel(f.type, t)}</Badge>
                              <span>#{f.id}</span>
                              <span>{fmtTime(f.event_at, lang)}</span>
                            </div>
                            <p className="m-0 whitespace-pre-wrap leading-relaxed text-[var(--text-primary)]">
                              {factDisplayText(f, t("暂无整理后的摘要"))}
                            </p>
                          </div>
                        ))}
                      </div>
                      <div className="flex flex-wrap items-center justify-end gap-2">
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={busy || mergeBusyId !== null}
                          onClick={() => void handleMergeCandidate(cand, "confirm")}
                        >
                          {busy && mergeBusyAction === "confirm" ? (
                            <Loader2 className="h-3.5 w-3.5 motion-safe:animate-spin" aria-hidden="true" />
                          ) : (
                            <Check className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          <span>{t("确认合并")}</span>
                        </Button>
                        <Button
                          size="sm"
                          disabled={busy || mergeBusyId !== null}
                          onClick={() => void handleMergeCandidate(cand, "reject")}
                        >
                          {busy && mergeBusyAction === "reject" ? (
                            <Loader2 className="h-3.5 w-3.5 motion-safe:animate-spin" aria-hidden="true" />
                          ) : (
                            <X className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          <span>{t("拒绝")}</span>
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Card>
          )}

          {factsData?.resolution && factsData.resolution.status !== "resolved" && (
            <Card className="border-[var(--warn-border)] bg-[var(--warn-bg)]/30">
              <div className="flex items-start gap-2 text-sm">
                <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-[var(--warn-fg)]" />
                <div className="space-y-1.5">
                  <div className="font-medium">
                    {factsData.resolution.status === "ambiguous"
                      ? t("匹配到多个同名对象，请选择具体对象：")
                      : t("未精确匹配到该对象（未代入相似对象）：")}
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {(factsData.resolution.candidates || []).map((cand) => (
                      <button
                        key={cand.id}
                        type="button"
                        onClick={() => {
                          setSelectedEntityId(cand.id);
                          setEntityInput(cand.name);
                          syncUrl({ tab: "facts", entity: cand.name, entity_id: String(cand.id) });
                        }}
                        className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-1 text-xs hover:border-[var(--accent)] cursor-pointer"
                      >
                        <span className="font-medium">{cand.name}</span> ({entityKindLabel(cand.kind, t)})
                        {cand.attrs && Object.keys(cand.attrs).length > 0 ? (
                          <span className="break-all"> {JSON.stringify(cand.attrs)}</span>
                        ) : (
                          ""
                        )}
                        {cand.last_fact ? ` · ${factDisplayText(cand.last_fact, t("暂无整理后的摘要"))}` : ""}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            </Card>
          )}

          {factsData?.leads && factsData.leads.length > 0 && (
            <div className="space-y-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 px-3 py-2 text-xs text-[var(--text-muted)]">
              {factsData.leads.map((l, idx) => (
                <div key={idx}>
                  {l.fact_id ? `#${l.fact_id}: ` : ""}
                  {l.why}
                </div>
              ))}
            </div>
          )}

          {factsData?.gaps && factsData.gaps.length > 0 && (
            <div className="space-y-1 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs text-[var(--text-muted)]">
              {factsData.gaps.map((g, idx) => (
                <div key={idx} className="break-words">
                  <span className="font-mono">{gapLabel(g.type, t)}</span>: {g.detail}
                </div>
              ))}
            </div>
          )}

          {factsLoading ? (
            <SkeletonList count={4} />
          ) : factsError ? (
            <Banner tone={factsError === "missing" ? "warn" : "bad"}
              actions={factsError === "failed" ? (
                <Button size="sm" onClick={submitFactsQuery}>{t("重新加载")}</Button>
              ) : undefined}>
              {t(factsError === "missing" ? "此事实已删除或当前账号无法查看。" : "事实加载失败。")}
            </Banner>
          ) : visibleFacts.length === 0 && !factsData?.has_more ? (
            <EmptyState
              title={t("暂无符合条件的事实")}
              description={t("可尝试清除筛选条件，或点击上方「新增事实」记录一条。")}
            />
          ) : (
            <div className="space-y-3">
              {visibleFacts.map(renderFactCard)}
              {factsData?.has_more && factsData.next_cursor && (
                <div className="flex justify-center pt-2">
                  <Button
                    size="sm"
                    disabled={loadingMore}
                    onClick={() => void loadFacts(factsQuery, factsData.next_cursor || "", true)}
                  >
                    {loadingMore ? t("加载中…") : t("加载更多")}
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "handoff" && (
        <div role="tabpanel" className="space-y-3">
          <Card className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FolderGit2 className="h-4 w-4 text-[var(--text-muted)]" />
              <select
                className="lk-input text-sm"
                value={selectedProjectId ?? ""}
                onChange={(e) => {
                  setSelectedProjectId(Number(e.target.value) || null);
                  syncUrl({ entity_id: e.target.value });
                }}
              >
                {projects.length === 0 ? (
                  <option value="">{t("暂无项目对象")}</option>
                ) : (
                  projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name} (#{p.id})
                    </option>
                  ))
                )}
              </select>
            </div>
            <Button size="sm" onClick={() => void loadHandoff(selectedProjectId)}>
              <RefreshCw className={`h-3.5 w-3.5 ${handoffLoading ? "animate-spin" : ""}`} />
              <span>{t("刷新交接")}</span>
            </Button>
          </Card>

          {handoffLoading ? (
            <SkeletonList count={3} />
          ) : !handoff || !handoff.project ? (
            <EmptyState title={t("暂无项目上下文")} description={t("Agent 上报项目事实后将在此聚合目标、阻塞与下一步。")} />
          ) : (
            <div className="space-y-4">
              {(
                [
                  ["goal", t("目标")],
                  ["requirements", t("要求与纠正")],
                  ["failed_attempts", t("失败与否定原因")],
                  ["verification", t("验证记录")],
                  ["blockers", t("阻塞")],
                  ["next", t("下一步")],
                  ["decisions", t("有效决定")],
                  ["disputed", t("待核对冲突")],
                  ["recent_progress", t("近期进展")],
                  ["completed", t("近期完成")],
                ] as const
              ).map(([key, title]) => {
                const highlighted = key === "decisions" || key === "disputed" ? handoff.requirements
                  : key === "recent_progress" ? [...(handoff.failed_attempts ?? []), ...(handoff.verification ?? [])] : [];
                const list = (handoff[key] ?? [])
                  .filter(fact => !highlighted?.some(h => h.id === fact.id))
                  .filter((fact) => !isHidden(`fact:${fact.id}`));
                if (list.length === 0) return null;
                return (
                  <div key={key} className="space-y-2">
                    <h2 className="m-0 text-sm font-semibold text-[var(--text-primary)]">
                      {title} ({list.length})
                    </h2>
                    <div className="space-y-2">{list.map(renderFactCard)}</div>
                    {key === "requirements" && handoff.next_requirement_offset != null &&
                      <Button
                        size="sm"
                        disabled={loadingMoreReqs}
                        onClick={() => {
                          setLoadingMoreReqs(true);
                          void loadHandoff(selectedProjectId, true, handoff.next_requirement_offset ?? 0).finally(() => setLoadingMoreReqs(false));
                        }}
                      >
                        {t("加载更多要求")}
                      </Button>}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {tab === "entities" && (
        <div role="tabpanel" className="space-y-3">
          {duplicates.length > 0 && (
            <Card title={t("疑似重复对象（需人工确认合并）")} subtitle={t("模型与系统只提供提示，不会自动合并实体。")}>
              <div className="space-y-2">
                {duplicates.map((pair, idx) => (
                  <div
                    key={idx}
                    className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs"
                  >
                    <div>
                      <span className="font-medium">
                        {pair.a.name} (#{pair.a.id})
                      </span>
                      <span className="mx-2 text-[var(--text-muted)]">↔</span>
                      <span className="font-medium">
                        {pair.b.name} (#{pair.b.id})
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        size="sm"
                        disabled={busyEntityIds.has(pair.a.id) || busyEntityIds.has(pair.b.id)}
                        onClick={() => void handleMergeEntities(pair.a.id, pair.b.id, pair.a.name, pair.b.name)}
                      >
                        <GitMerge className="h-3.5 w-3.5" />
                        <span>{t("合并到 {0}", pair.a.name)}</span>
                      </Button>
                      <Button
                        size="sm"
                        disabled={busyEntityIds.has(pair.a.id) || busyEntityIds.has(pair.b.id)}
                        onClick={() => void handleMergeEntities(pair.b.id, pair.a.id, pair.b.name, pair.a.name)}
                      >
                        <GitMerge className="h-3.5 w-3.5" />
                        <span>{t("合并到 {0}", pair.b.name)}</span>
                      </Button>
                    </div>
                  </div>
                ))}
              </div>
            </Card>
          )}

          <Card className="flex flex-wrap items-center gap-2">
            <Users className="h-4 w-4 text-[var(--text-muted)]" />
            <input
              type="text"
              className="lk-input min-w-[200px] flex-1 basis-full text-sm sm:basis-auto"
              placeholder={t("搜索对象名…")}
              value={entitySearch}
              onChange={(e) => setEntitySearch(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && submitEntitiesQuery()}
            />
            <select
              className="lk-input min-w-[140px] flex-1 text-sm sm:w-auto sm:flex-none"
              value={entityKindFilter}
              onChange={(e) => {
                setEntityKindFilter(e.target.value);
                syncUrl({ kind: e.target.value });
              }}
            >
              <option value="">{t("全部类型")}</option>
              {ENTITY_KINDS.map((k) => (
                <option key={k} value={k}>
                  {entityKindLabel(k, t)}
                </option>
              ))}
            </select>
            <Button size="sm" variant="primary" onClick={submitEntitiesQuery}>
              <RefreshCw className={`h-3.5 w-3.5 ${entitiesLoading ? "animate-spin" : ""}`} />
              <span>{t("刷新")}</span>
            </Button>
          </Card>

          {entitiesLoading ? (
            <SkeletonList count={4} />
          ) : entities.length === 0 ? (
            <EmptyState title={t("暂无对象")} description={t("上报事实或整理材料后会自动生成对象。")} />
          ) : (
            <div className="space-y-3">
              {entities.slice(0, entitiesVisible).map((ent) => {
                const mergeTargetId = mergeTargetFor[ent.id];
                const mergeTarget = mergeTargetId ? entities.find((x) => x.id === mergeTargetId) : undefined;
                const mergeOptionsOpen = !!mergePickerOpen[ent.id];
                const entityBusy = busyEntityIds.has(ent.id);
                return (
                <Card key={ent.id} className="space-y-2.5">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-[var(--text-primary)]">{ent.name}</span>
                      <Badge tone="neutral">{entityKindLabel(ent.kind, t)}</Badge>
                      <Badge tone={ent.confirmed ? "ok" : "warn"}>
                        {ent.confirmed ? t("已确认") : t("未确认")}
                      </Badge>
                      <span className="text-xs text-[var(--text-muted)]">#{ent.id}</span>
                    </div>
                    <Button size="sm" variant="ghost" onClick={() => startEditEntity(ent)}>
                      <Edit3 className="h-3.5 w-3.5" />
                      <span>{t("编辑")}</span>
                    </Button>
                  </div>

                  {editingEntityId === ent.id && (
                    <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 p-3">
                      <input
                        type="text"
                        className="lk-input w-full text-sm"
                        value={editEntityName}
                        onChange={(e) => setEditEntityName(e.target.value)}
                      />
                      <textarea
                        className="lk-input w-full min-h-[60px] font-mono text-xs"
                        value={editEntityAttrs}
                        onChange={(e) => setEditEntityAttrs(e.target.value)}
                      />
                      <div className="flex gap-2">
                        <Button size="sm" variant="primary" disabled={entityBusy || !editEntityName.trim()} onClick={() => void saveEditEntity(ent.id)}>
                          {t("保存")}
                        </Button>
                        <Button size="sm" disabled={entityBusy} onClick={() => setEditingEntityId(null)}>
                          {t("取消")}
                        </Button>
                      </div>
                    </div>
                  )}

                  {ent.attrs && Object.keys(ent.attrs).length > 0 && (
                    <div className="break-all font-mono text-xs text-[var(--text-muted)]">{JSON.stringify(ent.attrs)}</div>
                  )}

                  {ent.last_fact && !isHidden(`fact:${ent.last_fact.id}`) && (
                    <div className="break-words text-xs text-[var(--text-muted)]">
                      {t("最近事实：")}
                      {factDisplayText(ent.last_fact, t("暂无整理后的摘要"))}（{fmtTime(ent.last_fact.event_at, lang)}）
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-[var(--text-muted)]">{t("别名：")}</span>
                    {(ent.aliases_all || []).map((a) => (
                      <button
                        key={a.alias}
                        type="button"
                        disabled={a.confirmed || entityBusy}
                        onClick={() => void handleConfirmAlias(ent.id, a.alias)}
                        className={`rounded px-2 py-0.5 text-xs border ${
                          a.confirmed
                            ? "border-[var(--border-hairline)] bg-[var(--bg-secondary)] text-[var(--text-primary)]"
                            : "border-[var(--warn-border)] bg-[var(--warn-bg)]/40 text-[var(--text-primary)] cursor-pointer"
                        }`}
                        title={a.confirmed ? t("已确认别名") : t("点击确认此别名")}
                      >
                        {a.alias}
                        {!a.confirmed && ` (${t("点击确认")})`}
                      </button>
                    ))}
                    <div className="flex items-center gap-1">
                      <input
                        type="text"
                        className="lk-input w-28 px-2 py-0.5 text-xs"
                        placeholder={t("添加别名")}
                        value={aliasInputs[ent.id] || ""}
                        onChange={(e) => setAliasInputs((prev) => ({ ...prev, [ent.id]: e.target.value }))}
                        onKeyDown={(e) =>
                          e.key === "Enter" && void handleConfirmAlias(ent.id, aliasInputs[ent.id] || "")
                        }
                      />
                      <Button
                        size="sm"
                        disabled={entityBusy || !(aliasInputs[ent.id] || "").trim()}
                        onClick={() => void handleConfirmAlias(ent.id, aliasInputs[ent.id] || "")}
                      >
                        {t("确认别名")}
                      </Button>
                    </div>
                  </div>

                  {entities.length > 1 && (
                    <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border-hairline)]/60 pt-2 text-xs">
                      <span className="text-[var(--text-muted)]">{t("手动合并：")}</span>
                      <select
                        className="lk-input px-2 py-1 text-xs"
                        value={mergeTargetFor[ent.id] ?? ""}
                        onFocus={() => setMergePickerOpen((prev) => ({ ...prev, [ent.id]: true }))}
                        onMouseDown={() => setMergePickerOpen((prev) => ({ ...prev, [ent.id]: true }))}
                        onBlur={() => setMergePickerOpen((prev) => ({ ...prev, [ent.id]: false }))}
                        onChange={(e) =>
                          setMergeTargetFor((prev) => ({ ...prev, [ent.id]: Number(e.target.value) }))
                        }
                      >
                        <option value="">{t("选择目标保留对象…")}</option>
                        {/* 只在展开时渲染全部候选；收起时保留已选中的那一条，免得显示成空。 */}
                        {!mergeOptionsOpen && mergeTarget && (
                          <option value={mergeTarget.id}>
                            {mergeTarget.name} (#{mergeTarget.id})
                          </option>
                        )}
                        {mergeOptionsOpen &&
                          entities
                            .filter((other) => other.id !== ent.id)
                            .map((other) => (
                              <option key={other.id} value={other.id}>
                                {other.name} (#{other.id})
                              </option>
                            ))}
                      </select>
                      <Button
                        size="sm"
                        disabled={!mergeTargetFor[ent.id] || entityBusy || (mergeTarget ? busyEntityIds.has(mergeTarget.id) : false)}
                        onClick={() => {
                          if (mergeTarget) void handleMergeEntities(mergeTarget.id, ent.id, mergeTarget.name, ent.name);
                        }}
                      >
                        {t("并入目标")}
                      </Button>
                    </div>
                  )}
                </Card>
                );
              })}
              {entities.length > entitiesVisible && (
                <div className="flex justify-center pt-2">
                  <Button size="sm" onClick={() => setEntitiesVisible((n) => n + ENTITY_PAGE)}>
                    {t("加载更多")}
                  </Button>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {tab === "metrics" && (
        <div role="tabpanel" className="space-y-3">
          <Card className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm">
              <BarChart3 className="h-4 w-4 text-[var(--text-muted)]" />
              <span>{t("只读观测汇总（仅采集指标，不触发告警或拦截）")}</span>
            </div>
            <div className="flex items-center gap-2">
              <select
                className="lk-input text-xs"
                value={metricsDays}
                onChange={(e) => {
                  setMetricsDays(Number(e.target.value));
                  syncUrl({ days: e.target.value === "7" ? null : e.target.value });
                }}
              >
                <option value={7}>{t("最近 7 天")}</option>
                <option value={30}>{t("最近 30 天")}</option>
              </select>
              <Button size="sm" onClick={() => void loadMetrics(metricsDays)}>
                <RefreshCw className={`h-3.5 w-3.5 ${metricsLoading ? "animate-spin" : ""}`} />
                <span>{t("刷新")}</span>
              </Button>
            </div>
          </Card>

          {metricsLoading ? (
            <SkeletonList count={3} />
          ) : !metrics ? (
            <EmptyState title={t("暂无观测数据")} description={t("通过 MCP 或网页查询事实后将自动记录指标。")} />
          ) : (
            <div className="space-y-3">
              <Card>
                <div className="flex flex-wrap gap-4 text-xs">
                  <div>
                    <span className="text-[var(--text-muted)]">{t("统计起点：")}</span>
                    <span>{fmtTime(metrics.since, lang)}</span>
                  </div>
                  <div>
                    <span className="text-[var(--text-muted)]">{t("变更重复拉取次数：")}</span>
                    <span className="font-semibold">{metrics.duplicate_change_fetches}</span>
                  </div>
                </div>
              </Card>

              {Object.keys(metrics.tools).length > 0 && (
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  {Object.entries(metrics.tools).map(([toolName, stat]) => (
                    <Card key={toolName} title={toolName} subtitle={`${t("调用次数：")} ${stat.count}`}>
                      <div className="space-y-1.5 text-xs">
                        <div>
                          {t("延迟 (ms)")}: P50 {stat.latency_ms.p50} / P95 {stat.latency_ms.p95}
                        </div>
                        <div>
                          {t("响应体积 (bytes)")}: P50 {stat.bytes.p50} / P95 {stat.bytes.p95}
                        </div>
                        <div>
                          {t("降级次数：")} {stat.degraded}
                        </div>
                        {Object.keys(stat.resolution).length > 0 && (
                          <div>
                            {t("解析分布：")}{" "}
                            <DistributionPairs dist={stat.resolution} label={(k) => resolutionLabel(k, t)} />
                          </div>
                        )}
                        {Object.keys(stat.gaps).length > 0 && (
                          <div>
                            {t("缺口分布：")} <DistributionPairs dist={stat.gaps} label={(k) => gapLabel(k, t)} />
                          </div>
                        )}
                        {Object.keys(stat.feedback).length > 0 && (
                          <div>
                            {t("人工标注：")} <DistributionPairs dist={stat.feedback} label={(k) => feedbackLabel(k, t)} />
                          </div>
                        )}
                      </div>
                    </Card>
                  ))}
                </div>
              )}

              <Card title={t("最近查询记录（人工标注命中/误引）")}>
                {metrics.recent.length === 0 ? (
                  <div className="text-xs text-[var(--text-muted)]">{t("暂无查询记录")}</div>
                ) : (
                  <div className="space-y-2">
                    {metrics.recent.map((row) => (
                      <div
                        key={row.id}
                        className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--border-hairline)] px-3 py-2 text-xs"
                      >
                        <div className="space-y-0.5">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-mono font-medium">{row.tool}</span>
                            <Badge tone="neutral">{row.token_name || "-"}</Badge>
                            {row.resolution && <Badge tone="accent">{resolutionLabel(row.resolution, t)}</Badge>}
                            {row.degraded && (
                              <Badge tone="warn">{joinEnumLabels(row.degraded, (v) => degradedLabel(v, t))}</Badge>
                            )}
                            {row.feedback && <Badge tone="ok">{feedbackLabel(row.feedback, t)}</Badge>}
                          </div>
                          <div className="text-[var(--text-muted)]">
                            #{row.id} · {fmtTime(row.at, lang)} · {row.hits} {t("条")} · {row.bytes} B · {row.elapsed_ms} ms
                            {row.gap ? ` · ${joinEnumLabels(row.gap, (v) => gapLabel(v, t))}` : ""}
                          </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-1">
                          {(
                            [
                              ["hit", t("命中")],
                              ["miss", t("漏召")],
                              ["wrong_entity", t("错对象")],
                              ["stale", t("过时")],
                            ] as const
                          ).map(([v, lbl]) => (
                            <Button
                              key={v}
                              size="sm"
                              disabled={busyMetricIds.has(row.id)}
                              variant={row.feedback === v ? "primary" : "ghost"}
                              onClick={() => void handleFeedback(row.id, v)}
                            >
                              {lbl}
                            </Button>
                          ))}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </Card>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
