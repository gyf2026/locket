import { useCallback, useEffect, useState } from "react";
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
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";

export interface ContextViewProps {
  params?: URLSearchParams;
  refreshSignal?: number;
}

interface MaterialsStatus {
  pending: number;
  done: number;
  failed: number;
  failed_samples: Array<{
    id: number;
    source_type: string;
    source_client: string;
    occurred_at: string;
    error: string;
    preview: string;
  }>;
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
  last_fact?: { id: number; statement: string; event_at: string };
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

export function ContextView({ params, refreshSignal = 0 }: ContextViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const confirm = useConfirm();

  const [tab, setTab] = useState<ContextTab>("facts");
  const [matStatus, setMatStatus] = useState<MaterialsStatus | null>(null);
  const [retryingFailed, setRetryingFailed] = useState(false);

  // ---- Facts tab state ----
  const [queryText, setQueryText] = useState("");
  const [entityInput, setEntityInput] = useState("");
  const [selectedEntityId, setSelectedEntityId] = useState<number | null>(null);
  const [typeFilter, setTypeFilter] = useState("");
  const [stateFilter, setStateFilter] = useState("open");
  const [factsData, setFactsData] = useState<FactsResponse | null>(null);
  const [factsHits, setFactsHits] = useState<FactHit[]>([]);
  const [factsLoading, setFactsLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);

  // ---- Merge candidates (WP11) ----
  const [mergeCandidates, setMergeCandidates] = useState<MergeCandidate[]>([]);
  const [mergeLoading, setMergeLoading] = useState(false);
  const [mergeError, setMergeError] = useState(false);
  const [mergeBusyId, setMergeBusyId] = useState<number | null>(null);

  // Add fact form
  const [showAdd, setShowAdd] = useState(false);
  const [newType, setNewType] = useState<string>("note");
  const [newStatement, setNewStatement] = useState("");
  const [newEntities, setNewEntities] = useState("");
  const [newDueAt, setNewDueAt] = useState("");
  const [newSensitive, setNewSensitive] = useState(false);
  const [adding, setAdding] = useState(false);

  // Per-fact expanded evidence / edits / inline edit
  const [evidenceOpen, setEvidenceOpen] = useState<Record<number, boolean>>({});
  const [evidenceCache, setEvidenceCache] = useState<Record<number, EvidenceData>>({});
  const [editsCache, setEditsCache] = useState<Record<number, FactEditRow[]>>({});
  const [editingFactId, setEditingFactId] = useState<number | null>(null);
  const [editStatement, setEditStatement] = useState("");
  const [editState, setEditState] = useState("");
  const [editDueAt, setEditDueAt] = useState("");
  const [editSensitive, setEditSensitive] = useState(false);
  const [editReason, setEditReason] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);

  // ---- Handoff tab state ----
  const [projects, setProjects] = useState<EntityBrief[]>([]);
  const [selectedProjectId, setSelectedProjectId] = useState<number | null>(null);
  const [handoff, setHandoff] = useState<HandoffResponse | null>(null);
  const [handoffLoading, setHandoffLoading] = useState(false);

  // ---- Entities tab state ----
  const [entities, setEntities] = useState<EntityBrief[]>([]);
  const [duplicates, setDuplicates] = useState<Array<{ a: { id: number; name: string }; b: { id: number; name: string } }>>([]);
  const [entityKindFilter, setEntityKindFilter] = useState("");
  const [entitySearch, setEntitySearch] = useState("");
  const [entitiesLoading, setEntitiesLoading] = useState(false);
  const [aliasInputs, setAliasInputs] = useState<Record<number, string>>({});
  const [editingEntityId, setEditingEntityId] = useState<number | null>(null);
  const [editEntityName, setEditEntityName] = useState("");
  const [editEntityAttrs, setEditEntityAttrs] = useState("");
  const [mergeTargetFor, setMergeTargetFor] = useState<Record<number, number>>({});

  // ---- Metrics tab state ----
  const [metricsDays, setMetricsDays] = useState(7);
  const [metrics, setMetrics] = useState<MetricsResponse | null>(null);
  const [metricsLoading, setMetricsLoading] = useState(false);

  const loadFacts = useCallback(
    async (cursor = "", append = false) => {
      if (append) setLoadingMore(true);
      else setFactsLoading(true);
      try {
        const qs = new URLSearchParams({ limit: "30" });
        if (queryText.trim()) qs.set("q", queryText.trim());
        if (selectedEntityId) qs.set("entity_id", String(selectedEntityId));
        else if (entityInput.trim()) qs.set("entity", entityInput.trim());
        if (typeFilter) qs.set("types", typeFilter);
        if (stateFilter === "all") qs.set("include_closed", "true");
        else if (stateFilter !== "open") qs.set("states", stateFilter);
        if (cursor) qs.set("cursor", cursor);
        const res = await apiGet<FactsResponse>(`/api/admin/context/facts?${qs.toString()}`);
        setFactsData(res);
        setFactsHits((prev) => (append ? [...prev, ...(res.hits || [])] : res.hits || []));
      } catch (err) {
        showError(err);
      } finally {
        setFactsLoading(false);
        setLoadingMore(false);
      }
    },
    [queryText, selectedEntityId, entityInput, typeFilter, stateFilter, showError],
  );

  const loadMergeCandidates = useCallback(async () => {
    setMergeLoading(true);
    try {
      const res = await apiGet<MergeCandidatesResponse>("/api/admin/context/merge_candidates?limit=50");
      setMergeCandidates(res.items || []);
      setMergeError(false);
    } catch (err) {
      setMergeError(true);
      showError(err);
    } finally {
      setMergeLoading(false);
    }
  }, [showError]);

  const loadProjects = useCallback(async () => {
    try {
      const res = await apiGet<{ entities: EntityBrief[] }>("/api/admin/context/entities?kind=project");
      const list = res.entities || [];
      setProjects(list);
      setSelectedProjectId((prev) => (prev && list.some((p) => p.id === prev) ? prev : (list[0]?.id ?? null)));
    } catch (err) {
      showError(err);
    }
  }, [showError]);

  const loadHandoff = useCallback(
    async (pid: number | null) => {
      if (!pid) {
        setHandoff(null);
        return;
      }
      setHandoffLoading(true);
      try {
        const res = await apiGet<HandoffResponse>(`/api/admin/context/handoff?entity_id=${pid}`);
        setHandoff(res);
      } catch (err) {
        showError(err);
      } finally {
        setHandoffLoading(false);
      }
    },
    [showError],
  );

  const loadEntities = useCallback(async () => {
    setEntitiesLoading(true);
    try {
      const qs = new URLSearchParams();
      if (entityKindFilter) qs.set("kind", entityKindFilter);
      if (entitySearch.trim()) qs.set("q", entitySearch.trim());
      const [entRes, dupRes] = await Promise.all([
        apiGet<{ entities: EntityBrief[] }>(`/api/admin/context/entities?${qs.toString()}`),
        apiGet<{ pairs: Array<{ a: { id: number; name: string }; b: { id: number; name: string } }> }>(
          "/api/admin/context/duplicates",
        ),
      ]);
      setEntities(entRes.entities || []);
      setDuplicates(dupRes.pairs || []);
    } catch (err) {
      showError(err);
    } finally {
      setEntitiesLoading(false);
    }
  }, [entityKindFilter, entitySearch, showError]);

  const loadMetrics = useCallback(async () => {
    setMetricsLoading(true);
    try {
      const res = await apiGet<MetricsResponse>(`/api/admin/context/metrics?days=${metricsDays}`);
      setMetrics(res);
    } catch (err) {
      showError(err);
    } finally {
      setMetricsLoading(false);
    }
  }, [metricsDays, showError]);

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
    try {
      await apiPost<{ id: number; status: string }>(
        `/api/admin/context/merge_candidates/${candidate.id}/${action}`,
        {},
      );
      toast(action === "confirm" ? t("已确认合并") : t("已拒绝合并"));
      await Promise.all([loadMergeCandidates(), loadFacts("", false)]);
    } catch (err) {
      showError(err);
    } finally {
      setMergeBusyId(null);
    }
  };

  const paramsKey = params?.toString() ?? "";
  useEffect(() => {
    if (!params) return;
    const tParam = params.get("tab");
    if (tParam === "facts" || tParam === "handoff" || tParam === "entities" || tParam === "metrics") {
      setTab(tParam);
    }
    const qParam = params.get("q");
    if (qParam !== null) {
      if (tParam === "entities") setEntitySearch(qParam);
      else setQueryText(qParam);
    }
    const entParam = params.get("entity");
    if (entParam !== null) {
      setEntityInput(entParam);
      setSelectedEntityId(null);
    }
    const eidParam = params.get("entity_id");
    if (eidParam && /^\d+$/.test(eidParam)) {
      if (tParam === "handoff") setSelectedProjectId(Number(eidParam));
      else setSelectedEntityId(Number(eidParam));
    }
    const typesParam = params.get("types");
    if (typesParam !== null) setTypeFilter(typesParam);
    const kindParam = params.get("kind");
    if (kindParam !== null && tParam === "entities") setEntityKindFilter(kindParam);
    const statesParam = params.get("states");
    if (statesParam !== null) setStateFilter(statesParam);
  }, [paramsKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const loadMaterialsStatus = useCallback(async () => {
    try {
      const res = await apiGet<MaterialsStatus>("/api/admin/context/materials/status");
      setMatStatus(res);
    } catch {
      // Optional status bar; ignore transient failure
    }
  }, []);

  const handleRetryFailedMaterials = async () => {
    setRetryingFailed(true);
    try {
      const res = await apiPost<{ retried: number }>("/api/admin/context/retry_failed", {});
      toast(t("已重置 {0} 条失败材料为待整理", res.retried));
      await loadMaterialsStatus();
    } catch (err) {
      showError(err);
    } finally {
      setRetryingFailed(false);
    }
  };

  useEffect(() => {
    void loadMaterialsStatus();
    if (tab === "facts") {
      void loadFacts("", false);
      void loadMergeCandidates();
    } else if (tab === "handoff") void loadProjects();
    else if (tab === "entities") void loadEntities();
    else if (tab === "metrics") void loadMetrics();
  }, [tab, refreshSignal, loadFacts, loadProjects, loadEntities, loadMetrics, loadMaterialsStatus, loadMergeCandidates]);

  useEffect(() => {
    if (tab === "handoff" && selectedProjectId) void loadHandoff(selectedProjectId);
  }, [tab, selectedProjectId, loadHandoff]);

  const toggleEvidence = async (fact: FactHit) => {
    const fid = fact.id;
    const nextOpen = !evidenceOpen[fid];
    setEvidenceOpen((prev) => ({ ...prev, [fid]: nextOpen }));
    if (!nextOpen) return;
    try {
      const missingMids = fact.evidence_ids.filter((mid) => !evidenceCache[mid]);
      const [evList, editsRes] = await Promise.all([
        Promise.all(missingMids.map((mid) => apiGet<EvidenceData>(`/api/admin/context/evidence?id=${mid}`))),
        apiGet<{ edits: FactEditRow[] }>(`/api/admin/context/fact/edits?fact_id=${fid}`),
      ]);
      if (evList.length > 0) {
        setEvidenceCache((prev) => {
          const next = { ...prev };
          for (const ev of evList) next[ev.material_id] = ev;
          return next;
        });
      }
      setEditsCache((prev) => ({ ...prev, [fid]: editsRes.edits || [] }));
    } catch (err) {
      showError(err);
    }
  };

  const handleConfirmFact = async (factId: number, action: "confirm" | "reject") => {
    try {
      await apiPost("/api/admin/context/confirm", { fact_id: factId, action });
      toast(action === "confirm" ? t("已确认") : t("已驳回"));
      if (tab === "handoff" && selectedProjectId) await loadHandoff(selectedProjectId);
      else await loadFacts("", false);
    } catch (err) {
      showError(err);
    }
  };

  const startEditFact = (fact: FactHit) => {
    setEditingFactId(fact.id);
    setEditStatement(fact.statement);
    setEditState(fact.state);
    setEditDueAt(fact.due_at ? fact.due_at.slice(0, 16) : "");
    setEditSensitive(fact.sensitivity === "sensitive");
    setEditReason("");
  };

  const saveEditFact = async (fact: FactHit) => {
    setSavingEdit(true);
    try {
      await apiPost("/api/admin/context/fact/update", {
        fact_id: fact.id,
        statement: editStatement.trim() || undefined,
        state: editState !== fact.state ? editState : undefined,
        due_at: editDueAt.trim() ? editDueAt.trim() : fact.due_at ? "" : undefined,
        sensitivity: editSensitive ? "sensitive" : "normal",
        reason: editReason.trim(),
      });
      setEditingFactId(null);
      toast(t("事实已更新"));
      await loadFacts("", false);
    } catch (err) {
      showError(err);
    } finally {
      setSavingEdit(false);
    }
  };

  const handleDeleteFact = async (factId: number) => {
    const ok = await confirm({
      title: t("删除事实"),
      message: t("确定永久删除这条事实以及不再被引用的原始材料吗？此操作不可恢复。"),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    try {
      await apiPost("/api/admin/context/fact/delete", { fact_id: factId });
      toast(t("已删除"));
      await loadFacts("", false);
    } catch (err) {
      showError(err);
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
      await apiPost("/api/admin/context/report", {
        sensitivity: newSensitive ? "sensitive" : "normal",
        items: [
          {
            type: newType,
            statement: newStatement.trim(),
            entities: ents,
            due_at: newDueAt.trim() || undefined,
            confirmed: true,
            sensitivity: newSensitive ? "sensitive" : "normal",
          },
        ],
      });
      setNewStatement("");
      setNewEntities("");
      setNewDueAt("");
      setNewSensitive(false);
      setShowAdd(false);
      toast(t("已添加事实"));
      await loadFacts("", false);
    } catch (err) {
      showError(err);
    } finally {
      setAdding(false);
    }
  };

  const handleConfirmAlias = async (entityId: number, alias: string) => {
    if (!alias.trim()) return;
    try {
      await apiPost("/api/admin/context/entity/alias", { entity_id: entityId, alias: alias.trim() });
      setAliasInputs((prev) => ({ ...prev, [entityId]: "" }));
      toast(t("别名已确认"));
      await loadEntities();
    } catch (err) {
      showError(err);
    }
  };

  const startEditEntity = (ent: EntityBrief) => {
    setEditingEntityId(ent.id);
    setEditEntityName(ent.name);
    setEditEntityAttrs(JSON.stringify(ent.attrs || {}, null, 2));
  };

  const saveEditEntity = async (entityId: number) => {
    try {
      const attrs = editEntityAttrs.trim() ? (JSON.parse(editEntityAttrs) as Record<string, unknown>) : {};
      await apiPost("/api/admin/context/entity/update", {
        entity_id: entityId,
        name: editEntityName.trim(),
        attrs,
      });
      setEditingEntityId(null);
      toast(t("对象已更新"));
      await loadEntities();
    } catch (err) {
      showError(err);
    }
  };

  const handleMergeEntities = async (keepId: number, dropId: number, keepName: string, dropName: string) => {
    const ok = await confirm({
      title: t("合并对象"),
      message: t("将「{0}」合并入「{1}」？合并后旧对象的别名与所有事实依据均保留，重定向不可自动撤回。", dropName, keepName),
      confirmLabel: t("确认合并"),
      danger: true,
    });
    if (!ok) return;
    try {
      await apiPost("/api/admin/context/entity/merge", { keep: keepId, drop: dropId });
      toast(t("已合并对象"));
      await loadEntities();
    } catch (err) {
      showError(err);
    }
  };

  const handleFeedback = async (queryId: number, verdict: "hit" | "miss" | "wrong_entity" | "stale") => {
    try {
      await apiPost("/api/admin/context/feedback", { query_id: queryId, verdict });
      toast(t("已标记观测结果"));
      await loadMetrics();
    } catch (err) {
      showError(err);
    }
  };

  const renderFactCard = (fact: FactHit) => {
    const isEditing = editingFactId === fact.id;
    const evOpen = !!evidenceOpen[fact.id];
    const edits = editsCache[fact.id] || [];
    return (
      <Card key={fact.id} className="space-y-2.5">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div className="flex flex-wrap items-center gap-1.5">
            <Badge tone="accent">{factTypeLabel(fact.type, t)}</Badge>
            <Badge tone={stateTone(fact.state)}>{stateLabel(fact.state, t)}</Badge>
            <Badge tone="neutral">{originLabel(fact.origin, t)}</Badge>
            {fact.state === "merged" && <Badge tone="neutral">{t("已合并")}</Badge>}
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
          </div>
        </div>

        {/* 敏感事实在网页端从不折叠，始终完整展示正文 */}
        {isEditing ? (
          <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 p-3">
            <textarea
              className="lk-input w-full min-h-[70px] text-sm"
              value={editStatement}
              onChange={(e) => setEditStatement(e.target.value)}
            />
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              <select className="lk-input text-xs" value={editState} onChange={(e) => setEditState(e.target.value)}>
                {FACT_STATES.map((st) => (
                  <option key={st} value={st}>
                    {stateLabel(st, t)} ({st})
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
              <Button size="sm" onClick={() => setEditingFactId(null)}>
                {t("取消")}
              </Button>
            </div>
          </div>
        ) : (
          <p className="m-0 whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
            {fact.statement}
          </p>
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
                  setTab("facts");
                  setSelectedEntityId(ent.id);
                  setEntityInput(ent.name);
                }}
                className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-2 py-0.5 text-xs text-[var(--text-primary)] hover:border-[var(--accent)] cursor-pointer"
              >
                {ent.name} <span className="text-[var(--text-muted)]">({ent.kind})</span>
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
                <Button size="sm" variant="primary" onClick={() => void handleConfirmFact(fact.id, "confirm")}>
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("确认")}</span>
                </Button>
                <Button size="sm" onClick={() => void handleConfirmFact(fact.id, "reject")}>
                  <X className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("驳回")}</span>
                </Button>
              </>
            )}
            {fact.state !== "done" && fact.state !== "retracted" && fact.state !== "superseded" && fact.state !== "merged" && (
              <Button
                size="sm"
                onClick={() =>
                  void apiPost("/api/admin/context/fact/update", {
                    fact_id: fact.id,
                    state: "done",
                    reason: "web mark done",
                  }).then(() => (tab === "handoff" && selectedProjectId ? loadHandoff(selectedProjectId) : loadFacts("", false)), showError)
                }
              >
                {t("标为已完成")}
              </Button>
            )}
          </div>
          <div className="flex items-center gap-1.5">
            <Button size="sm" variant="ghost" onClick={() => startEditFact(fact)}>
              <Edit3 className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("纠正")}</span>
            </Button>
            <Button size="sm" variant="danger-ghost" onClick={() => void handleDeleteFact(fact.id)}>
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
                        <div className="whitespace-pre-wrap text-[var(--text-primary)]">{ev.body}</div>
                      </>
                    ) : (
                      <div className="text-[var(--text-muted)]">{t("加载中…")}</div>
                    )}
                  </div>
                );
              })
            )}
            <div className="pt-1 font-medium text-[var(--text-primary)]">{t("修改历史")}</div>
            {edits.length === 0 ? (
              <div className="text-[var(--text-muted)]">{t("暂无修改记录")}</div>
            ) : (
              <ul className="m-0 space-y-1 pl-4">
                {edits.map((ed) => (
                  <li key={ed.id} className="text-[var(--text-muted)]">
                    <span className="text-[var(--text-primary)]">{ed.actor}</span> · {fmtTime(ed.at, lang)} ·{" "}
                    <code>{ed.field}</code>: {ed.before ?? "∅"} → {ed.after ?? "∅"}
                    {ed.reason ? `（${ed.reason}）` : ""}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Card>
    );
  };

  // 「最新情况」：取未合并事实中最晚的 event_at(完成/发生时间)。
  const latestFact = factsHits
    .filter((f) => f.state !== "merged")
    .reduce<FactHit | null>(
      (best, f) => (!best || String(f.event_at) > String(best.event_at) ? f : best),
      null,
    );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("上下文与事实")}
          </h1>
          <p className="mt-0.5 text-xs text-[var(--text-muted)]">
            {t("材料 → 事实 → 依据统一视图：可确认、纠正、合并同名对象并查看读取观测。")}
          </p>
        </div>
        <SegmentedControl<ContextTab>
          value={tab}
          onChange={setTab}
          ariaLabel={t("上下文子视图")}
          options={[
            { value: "facts", label: t("事实与依据") },
            { value: "handoff", label: t("项目交接") },
            { value: "entities", label: t("对象与合并") },
            { value: "metrics", label: t("观测") },
          ]}
        />
      </div>

      {matStatus && (matStatus.pending > 0 || matStatus.failed > 0) && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-3.5 py-2.5 text-xs">
          <div className="flex flex-wrap items-center gap-2 text-[var(--text-primary)]">
            {matStatus.pending > 0 && <Badge tone="warn">{t("待整理 {0}", matStatus.pending)}</Badge>}
            {matStatus.failed > 0 && <Badge tone="bad">{t("整理失败 {0}", matStatus.failed)}</Badge>}
            {matStatus.failed > 0 && matStatus.failed_samples[0]?.error && (
              <span className="text-[var(--text-muted)]">{matStatus.failed_samples[0].error}</span>
            )}
          </div>
          {matStatus.failed > 0 && (
            <Button size="sm" disabled={retryingFailed} onClick={() => void handleRetryFailedMaterials()}>
              <RefreshCw className={`h-3.5 w-3.5 ${retryingFailed ? "animate-spin" : ""}`} aria-hidden="true" />
              <span>{t("重试失败材料")}</span>
            </Button>
          )}
        </div>
      )}

      {tab === "facts" && (
        <div className="space-y-3">
          <Card className="space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                className="lk-input min-w-[160px] flex-1 text-sm"
                placeholder={t("关键词搜索事实…")}
                value={queryText}
                onChange={(e) => setQueryText(e.target.value)}
                onKeyDown={(e) => e.key === "Enter" && void loadFacts("", false)}
              />
              <input
                type="text"
                className="lk-input w-40 text-sm"
                placeholder={t("对象名（可选）")}
                value={entityInput}
                onChange={(e) => {
                  setEntityInput(e.target.value);
                  setSelectedEntityId(null);
                }}
                onKeyDown={(e) => e.key === "Enter" && void loadFacts("", false)}
              />
              <select
                className="lk-input text-sm"
                value={typeFilter}
                onChange={(e) => setTypeFilter(e.target.value)}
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
                className="lk-input text-sm"
                value={stateFilter}
                onChange={(e) => setStateFilter(e.target.value)}
              >
                <option value="open">{t("有效中（默认）")}</option>
                <option value="all">{t("全部（含历史）")}</option>
                {FACT_STATES.map((st) => (
                  <option key={st} value={st}>
                    {stateLabel(st, t)}
                  </option>
                ))}
              </select>
              <Button size="sm" variant="primary" onClick={() => void loadFacts("", false)}>
                <RefreshCw className={`h-3.5 w-3.5 ${factsLoading ? "animate-spin" : ""}`} aria-hidden="true" />
                <span>{t("查询")}</span>
              </Button>
              <Button size="sm" onClick={() => setShowAdd((v) => !v)}>
                <Plus className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("新增事实")}</span>
              </Button>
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
                              {f.statement}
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
                          {busy ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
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
                          <X className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("拒绝")}</span>
                        </Button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </Card>

          {latestFact && (
            <Card title={t("最新情况")}>
              <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                <Badge tone="accent">{factTypeLabel(latestFact.type, t)}</Badge>
                <span>#{latestFact.id}</span>
                <span>{fmtTime(latestFact.event_at, lang)}</span>
              </div>
              <p className="m-0 mt-1.5 whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
                {latestFact.statement}
              </p>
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
                        }}
                        className="rounded-md border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-1 text-xs hover:border-[var(--accent)] cursor-pointer"
                      >
                        <span className="font-medium">{cand.name}</span> ({cand.kind})
                        {cand.attrs ? ` ${JSON.stringify(cand.attrs)}` : ""}
                        {cand.last_fact ? ` · ${cand.last_fact.statement}` : ""}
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
                <div key={idx}>
                  <span className="font-mono">{g.type}</span>: {g.detail}
                </div>
              ))}
            </div>
          )}

          {factsLoading ? (
            <SkeletonList count={4} />
          ) : factsHits.length === 0 ? (
            <EmptyState
              title={t("暂无符合条件的事实")}
              description={t("可尝试清除筛选条件，或点击上方「新增事实」记录一条。")}
            />
          ) : (
            <div className="space-y-3">
              {factsHits.map(renderFactCard)}
              {factsData?.has_more && factsData.next_cursor && (
                <div className="flex justify-center pt-2">
                  <Button
                    size="sm"
                    disabled={loadingMore}
                    onClick={() => void loadFacts(factsData.next_cursor || "", true)}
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
        <div className="space-y-3">
          <Card className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FolderGit2 className="h-4 w-4 text-[var(--text-muted)]" />
              <select
                className="lk-input text-sm"
                value={selectedProjectId ?? ""}
                onChange={(e) => setSelectedProjectId(Number(e.target.value) || null)}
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
                  ["blockers", t("阻塞")],
                  ["next", t("下一步")],
                  ["decisions", t("有效决定")],
                  ["disputed", t("待核对冲突")],
                  ["recent_progress", t("近期进展")],
                  ["completed", t("近期完成")],
                ] as const
              ).map(([key, title]) => {
                const list = handoff[key] || [];
                if (list.length === 0) return null;
                return (
                  <div key={key} className="space-y-2">
                    <h2 className="m-0 text-sm font-semibold text-[var(--text-primary)]">
                      {title} ({list.length})
                    </h2>
                    <div className="space-y-2">{list.map(renderFactCard)}</div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}

      {tab === "entities" && (
        <div className="space-y-3">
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
                    <div className="flex items-center gap-1.5">
                      <Button
                        size="sm"
                        onClick={() => void handleMergeEntities(pair.a.id, pair.b.id, pair.a.name, pair.b.name)}
                      >
                        <GitMerge className="h-3.5 w-3.5" />
                        <span>{t("合并到 {0}", pair.a.name)}</span>
                      </Button>
                      <Button
                        size="sm"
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
              className="lk-input min-w-[160px] flex-1 text-sm"
              placeholder={t("搜索对象名…")}
              value={entitySearch}
              onChange={(e) => setEntitySearch(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && void loadEntities()}
            />
            <select
              className="lk-input text-sm"
              value={entityKindFilter}
              onChange={(e) => setEntityKindFilter(e.target.value)}
            >
              <option value="">{t("全部类型")}</option>
              {ENTITY_KINDS.map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </select>
            <Button size="sm" variant="primary" onClick={() => void loadEntities()}>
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
              {entities.map((ent) => (
                <Card key={ent.id} className="space-y-2.5">
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold text-[var(--text-primary)]">{ent.name}</span>
                      <Badge tone="neutral">{ent.kind}</Badge>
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
                        <Button size="sm" variant="primary" onClick={() => void saveEditEntity(ent.id)}>
                          {t("保存")}
                        </Button>
                        <Button size="sm" onClick={() => setEditingEntityId(null)}>
                          {t("取消")}
                        </Button>
                      </div>
                    </div>
                  )}

                  {ent.attrs && Object.keys(ent.attrs).length > 0 && (
                    <div className="font-mono text-xs text-[var(--text-muted)]">{JSON.stringify(ent.attrs)}</div>
                  )}

                  {ent.last_fact && (
                    <div className="text-xs text-[var(--text-muted)]">
                      {t("最近事实：")}
                      {ent.last_fact.statement}（{fmtTime(ent.last_fact.event_at, lang)}）
                    </div>
                  )}

                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-[var(--text-muted)]">{t("别名：")}</span>
                    {(ent.aliases_all || []).map((a) => (
                      <button
                        key={a.alias}
                        type="button"
                        disabled={a.confirmed}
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
                        onChange={(e) =>
                          setMergeTargetFor((prev) => ({ ...prev, [ent.id]: Number(e.target.value) }))
                        }
                      >
                        <option value="">{t("选择目标保留对象…")}</option>
                        {entities
                          .filter((other) => other.id !== ent.id)
                          .map((other) => (
                            <option key={other.id} value={other.id}>
                              {other.name} (#{other.id})
                            </option>
                          ))}
                      </select>
                      <Button
                        size="sm"
                        disabled={!mergeTargetFor[ent.id]}
                        onClick={() => {
                          const keep = entities.find((x) => x.id === mergeTargetFor[ent.id]);
                          if (keep) void handleMergeEntities(keep.id, ent.id, keep.name, ent.name);
                        }}
                      >
                        {t("并入目标")}
                      </Button>
                    </div>
                  )}
                </Card>
              ))}
            </div>
          )}
        </div>
      )}

      {tab === "metrics" && (
        <div className="space-y-3">
          <Card className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 text-sm">
              <BarChart3 className="h-4 w-4 text-[var(--text-muted)]" />
              <span>{t("只读观测汇总（仅采集指标，不触发告警或拦截）")}</span>
            </div>
            <div className="flex items-center gap-2">
              <select
                className="lk-input text-xs"
                value={metricsDays}
                onChange={(e) => setMetricsDays(Number(e.target.value))}
              >
                <option value={7}>{t("最近 7 天")}</option>
                <option value={30}>{t("最近 30 天")}</option>
              </select>
              <Button size="sm" onClick={() => void loadMetrics()}>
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
                            {t("解析分布：")} {JSON.stringify(stat.resolution)}
                          </div>
                        )}
                        {Object.keys(stat.gaps).length > 0 && (
                          <div>
                            {t("缺口分布：")} {JSON.stringify(stat.gaps)}
                          </div>
                        )}
                        {Object.keys(stat.feedback).length > 0 && (
                          <div>
                            {t("人工标注：")} {JSON.stringify(stat.feedback)}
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
                            {row.resolution && <Badge tone="accent">{row.resolution}</Badge>}
                            {row.degraded && <Badge tone="warn">{row.degraded}</Badge>}
                            {row.feedback && <Badge tone="ok">{row.feedback}</Badge>}
                          </div>
                          <div className="text-[var(--text-muted)]">
                            #{row.id} · {fmtTime(row.at, lang)} · {row.hits} {t("条")} · {row.bytes} B · {row.elapsed_ms} ms
                            {row.gap ? ` · gap=${row.gap}` : ""}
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
