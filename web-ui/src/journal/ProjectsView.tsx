import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowLeft,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  FolderGit2,
  FolderKanban,
  GitMerge,
  History,
  Loader2,
  MapPin,
  Pencil,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { Badge, type BadgeTone } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { clientLabel, fmtTime, splitLines, type TranslateFn } from "../lib/format";
import type {
  ProfileFact,
  ProjectDecision,
  ProjectMergeRecord,
  ProjectMergeSuggestion,
  ProjectStatus,
  WorkProject,
  WorkUpdate,
} from "../lib/types";
import { navigateTo } from "../router";

export interface ProjectsViewProps {
  selectedParam?: string | null;
  refreshSignal?: number;
}

type StatusFilter = "active" | "paused" | "done" | "archived" | "all";

function projectStatusTone(status: string): BadgeTone {
  switch (status) {
    case "active":
      return "ok";
    case "paused":
      return "warn";
    case "done":
      return "local";
    default:
      return "neutral";
  }
}

function projectStatusLabel(status: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    active: t("进行中"),
    paused: t("已暂停"),
    done: t("已完成"),
    archived: t("已归档"),
  };
  return map[status] ?? status;
}

function projectStageLabel(
  stage: string,
  t: TranslateFn,
  options?: { projectStatus?: string },
): string {
  const raw = (stage || "").trim();
  if (!raw) return "";
  const releasedMatch = /^released[\s._-]+(v?\d+(?:\.\d+)*.*)$/i.exec(raw);
  if (releasedMatch) {
    return t("已发布 {0}", releasedMatch[1]);
  }
  const key = raw.toLowerCase().replace(/[\s-]+/g, "_");
  switch (key) {
    case "planning":
    case "design":
    case "scoping":
    case "discovery":
      return t("规划中");
    case "setup":
    case "init":
    case "onboarding":
    case "configuring":
      return t("环境配置");
    case "implementing":
    case "developing":
    case "in_progress":
    case "building":
    case "coding":
      return t("开发中");
    case "reviewing":
    case "review":
      return t("评审中");
    case "testing":
    case "verifying":
    case "qa":
    case "debugging":
      return t("测试验证");
    case "releasing":
    case "deploying":
    case "shipping":
    case "rollout":
      return t("发布中");
    case "released":
    case "deployed":
    case "shipped":
      return t("已发布");
    case "blocked":
    case "stuck":
      return t("阻塞中");
    case "paused":
    case "on_hold":
      return t("已暂停");
    case "maintaining":
    case "maintenance":
    case "monitoring":
      return t("维护中");
    case "done":
    case "completed":
    case "finished":
      return options?.projectStatus === "active" ? t("阶段已完成") : t("已完成");
    default:
      if (/[\u3400-\u9fff]/.test(raw)) return raw;
      if (/^[a-z0-9_.-]+$/i.test(raw) && raw.includes("_")) {
        return raw.replace(/_/g, " ");
      }
      return raw;
  }
}

function reportKindLabel(kind: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    checkpoint: t("阶段检查点"),
    turn: t("单轮汇报"),
    digest: t("定时汇总"),
    handoff: t("跨端交接"),
  };
  return map[kind] ?? kind;
}

const DEVICE_SUFFIXES: Record<string, RegExp> = {
  Windows: /[\s._-]+(?:windows|win(?:10|11)?)$/i,
  macOS: /[\s._-]+(?:mac|macos|darwin|osx)$/i,
  Linux: /[\s._-]+(?:linux|ubuntu|debian|fedora)$/i,
};

function resolveProjectOrigins(project: WorkProject) {
  return (
    project.origins ?? [
      ...(project.devices ?? []).map((device) => ({ device, sources: [] })),
      ...(project.sources?.length ? [{ device: "", sources: project.sources }] : []),
    ]
  );
}

function formatOriginSource(source: string, device: string, t: TranslateFn): string {
  const suffix = DEVICE_SUFFIXES[device];
  const stripped = suffix ? source.replace(suffix, "").trim() || source : source;
  return clientLabel(stripped, t);
}

function ProjectOriginTags({ project, compact = false }: { project: WorkProject; compact?: boolean }) {
  const { t, lang } = useI18n();
  const origins = resolveProjectOrigins(project);
  const separator = lang === "zh" ? "、" : ", ";

  return origins.map(({ device, sources }) => {
    const label = device || t("未知设备");
    const names = Array.from(new Set(sources.map((source) => formatOriginSource(source, device, t))));
    const shown = compact && names.length > 2 ? names.slice(0, 1) : names;
    const fullLabel = sources.length ? `${label} · ${sources.join(separator)}` : label;
    return (
      <span key={device} className="lk-project-origin" data-device={device} title={fullLabel}>
        <span className="shrink-0 font-semibold">{label}</span>
        {shown.length > 0 && (
          <>
            <span aria-hidden="true">·</span>
            <span className={compact ? "truncate" : "min-w-0 [overflow-wrap:anywhere]"}>{shown.join(separator)}</span>
            {shown.length < names.length && <span className="shrink-0">+{names.length - shown.length}</span>}
          </>
        )}
      </span>
    );
  });
}

function DecisionRow({
  decision,
  lang,
}: {
  decision: ProjectDecision;
  lang: "zh" | "en";
}) {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState(false);
  const history = decision.history ?? [];

  return (
    <div
      className={`rounded-lg border p-3 text-sm ${
        decision.status === "conflict"
          ? "border-[var(--bad-border)] bg-[var(--bad-bg)]/25"
          : "border-[var(--border-hairline)] bg-[var(--bg-canvas)]"
      }`}
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0 flex-1 space-y-1">
          <div className="flex flex-wrap items-center gap-1.5">
            {decision.key && (
              <span className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                {decision.key}
              </span>
            )}
            {decision.status === "conflict" && (
              <Badge tone="bad">{t("存在冲突")}</Badge>
            )}
          </div>
          <div className="leading-relaxed text-[var(--text-primary)]">{decision.text}</div>
        </div>
      </div>

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
        <div className="flex flex-wrap items-center gap-2">
          {decision.source && <Badge>{decision.source}</Badge>}
          <span>{t("生效于 {0}", fmtTime(decision.valid_from, lang))}</span>
          {decision.sources && decision.sources.length > 1 && (
            <span>{t("（{0} 处来源印证）", decision.sources.length)}</span>
          )}
        </div>

        {history.length > 0 && (
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-xs font-medium text-[var(--accent)] hover:underline"
          >
            <History className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("历史版本 ({0})", history.length)}</span>
            {expanded ? (
              <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
            )}
          </button>
        )}
      </div>

      {expanded && history.length > 0 && (
        <div className="mt-2.5 space-y-2 border-t border-[var(--border-hairline)]/80 pt-2.5">
          {history.map((h, idx) => (
            <div
              key={`${h.valid_from}-${idx}`}
              className="rounded border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 px-2.5 py-2 text-xs text-[var(--text-muted)]"
            >
              <div className="line-through">{h.text}</div>
              <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px]">
                {h.source && <Badge>{h.source}</Badge>}
                <span>
                  {fmtTime(h.valid_from, lang)} → {h.valid_until ? fmtTime(h.valid_until, lang) : "—"}
                </span>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export function ProjectsView({ selectedParam, refreshSignal = 0 }: ProjectsViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const confirm = useConfirm();

  const [statusFilter, setStatusFilter] = useState<StatusFilter>("active");
  const [queryInput, setQueryInput] = useState("");
  const [query, setQuery] = useState("");

  const [projects, setProjects] = useState<WorkProject[]>([]);
  const [suggestions, setSuggestions] = useState<ProjectMergeSuggestion[]>([]);
  const [mergeHistory, setMergeHistory] = useState<ProjectMergeRecord[]>([]);
  const [suggestionTargets, setSuggestionTargets] = useState<Record<number, number>>({});
  const [undoingId, setUndoingId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [organizing, setOrganizing] = useState(false);
  const [resolvingId, setResolvingId] = useState<number | null>(null);

  // Detail state
  const [selectedId, setSelectedId] = useState<string | null>(selectedParam ?? null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailProject, setDetailProject] = useState<WorkProject | null>(null);
  const [detailUpdates, setDetailUpdates] = useState<WorkUpdate[]>([]);
  const [detailFacts, setDetailFacts] = useState<ProfileFact[]>([]);

  // Owner Edit modal
  const [editOpen, setEditOpen] = useState(false);
  const [editName, setEditName] = useState("");
  const [editStatus, setEditStatus] = useState<ProjectStatus>("active");
  const [editStage, setEditStage] = useState("");
  const [editGoal, setEditGoal] = useState("");
  const [editWhere, setEditWhere] = useState("");
  const [editBlockers, setEditBlockers] = useState("");
  const [editNextSteps, setEditNextSteps] = useState("");
  const [savingEdit, setSavingEdit] = useState(false);
  const [editBaseline, setEditBaseline] = useState("");
  const editDirty =
    editBaseline !== "" &&
    editBaseline !== JSON.stringify([editName, editStatus, editStage, editGoal, editWhere, editBlockers, editNextSteps]);
  const closeEdit = async () => {
    if (editDirty) {
      const ok = await confirm({
        title: t("放弃未保存的修改？"),
        message: t("关闭后这些修改不会保存。"),
        confirmLabel: t("放弃修改"),
        danger: true,
      });
      if (!ok) return;
    }
    setEditOpen(false);
  };

  // Manual Merge modal
  const [mergeOpen, setMergeOpen] = useState(false);
  const [allProjectsForMerge, setAllProjectsForMerge] = useState<WorkProject[]>([]);
  const [mergeTargetId, setMergeTargetId] = useState("");
  const [merging, setMerging] = useState(false);

  useEffect(() => {
    setSelectedId(selectedParam ?? null);
  }, [selectedParam]);

  // 筛选或选中项变化时会连续发起请求;只让最后一次请求写回,避免显示旧项目的数据。
  const listSeq = useRef(0);
  const detailSeq = useRef(0);

  const loadListAndSuggestions = useCallback(async () => {
    const seq = ++listSeq.current;
    setLoading(true);
    try {
      const qs = new URLSearchParams({ status: statusFilter });
      if (query.trim()) qs.set("q", query.trim());
      const [projRes, sugRes, historyRes] = await Promise.all([
        apiGet<{ items: WorkProject[]; pending_suggestions_count?: number }>(
          `/api/admin/projects?${qs.toString()}`,
        ),
        apiGet<{ items: ProjectMergeSuggestion[] }>(
          "/api/admin/projects/merge_suggestions?status=pending",
        ),
        apiGet<{ items: ProjectMergeRecord[] }>("/api/admin/projects/merges"),
      ]);
      if (seq !== listSeq.current) return;
      setMergeHistory(historyRes.items ?? []);
      setProjects(projRes.items ?? []);
      setSuggestions(sugRes.items ?? []);
    } catch (err) {
      if (seq !== listSeq.current) return;
      showError(err);
    } finally {
      if (seq === listSeq.current) setLoading(false);
    }
  }, [statusFilter, query, showError]);

  const loadDetail = useCallback(
    async (idOrSlug: string) => {
      const seq = ++detailSeq.current;
      setDetailLoading(true);
      try {
        const res = await apiGet<{
          project: WorkProject;
          updates: WorkUpdate[];
          facts: ProfileFact[];
        }>(`/api/admin/projects/detail?${new URLSearchParams({ id: idOrSlug })}`);
        if (seq !== detailSeq.current) return;
        setDetailProject(res.project);
        setDetailUpdates(res.updates ?? []);
        setDetailFacts(res.facts ?? []);
      } catch (err) {
        if (seq !== detailSeq.current) return;
        showError(err);
        setDetailProject(null);
      } finally {
        if (seq === detailSeq.current) setDetailLoading(false);
      }
    },
    [showError],
  );

  useEffect(() => {
    void loadListAndSuggestions();
  }, [loadListAndSuggestions, refreshSignal]);

  useEffect(() => {
    if (selectedId) {
      void loadDetail(selectedId);
    } else {
      setDetailProject(null);
      setDetailUpdates([]);
      setDetailFacts([]);
    }
  }, [selectedId, loadDetail, refreshSignal]);

  const openProject = (proj: WorkProject) => {
    setSelectedId(String(proj.id));
    navigateTo(`#/journal/projects?selected=${proj.id}`);
  };

  const backToList = () => {
    setSelectedId(null);
    navigateTo("#/journal/projects");
  };

  const handleOrganizeProjects = async () => {
    setOrganizing(true);
    try {
      const res = await apiPost<{
        organized?: number | null;
        suggestions_created?: number;
        llm_enabled?: boolean;
      }>("/api/admin/projects/organize", {});
      if (!res.llm_enabled) {
        toast(t("请先在控制台启用记忆整理模型"), true);
      } else {
        toast(
          t(
            "已整理 {0} 个项目，新增 {1} 条合并建议",
            res.organized ?? 0,
            res.suggestions_created ?? 0,
          ),
        );
      }
      await loadListAndSuggestions();
      if (selectedId) await loadDetail(selectedId);
    } catch (err) {
      showError(err);
    } finally {
      setOrganizing(false);
    }
  };

  const handleResolveSuggestion = async (id: number, action: "accept" | "dismiss") => {
    setResolvingId(id);
    try {
      await apiPost("/api/admin/projects/merge_suggestions/resolve", {
        id, action, target_id: action === "accept" ? suggestionTargets[id] : undefined,
      });
      setSuggestionTargets((targets) => {
        const next = { ...targets };
        delete next[id];
        return next;
      });
      toast(action === "accept" ? t("已合并为同一项目") : t("已忽略合并建议"));
      await loadListAndSuggestions();
    } catch (err) {
      showError(err);
    } finally {
      setResolvingId(null);
    }
  };

  const handleUndoMerge = async (id: number) => {
    setUndoingId(id);
    try {
      await apiPost("/api/admin/projects/merges/undo", { id });
      toast(t("已撤销合并"));
      await loadListAndSuggestions();
    } catch (err) {
      showError(err);
    } finally {
      setUndoingId(null);
    }
  };

  const openEditModal = () => {
    if (!detailProject) return;
    setEditName(detailProject.display_name || "");
    setEditStatus((detailProject.status as ProjectStatus) || "active");
    setEditStage(detailProject.stage || "");
    setEditGoal(detailProject.goal || "");
    setEditWhere(detailProject.where_to_resume || "");
    setEditBlockers((detailProject.blockers || []).join("\n"));
    setEditNextSteps((detailProject.next_steps || []).join("\n"));
    setEditBaseline(
      JSON.stringify([
        detailProject.display_name || "",
        (detailProject.status as ProjectStatus) || "active",
        detailProject.stage || "",
        detailProject.goal || "",
        detailProject.where_to_resume || "",
        (detailProject.blockers || []).join("\n"),
        (detailProject.next_steps || []).join("\n"),
      ]),
    );
    setEditOpen(true);
  };

  const handleSaveEdit = async () => {
    if (!detailProject) return;
    setSavingEdit(true);
    try {
      const res = await apiPost<{ project: WorkProject }>("/api/admin/projects/update", {
        id: detailProject.id,
        display_name: editName.trim(),
        status: editStatus,
        stage: editStage.trim(),
        goal: editGoal.trim(),
        where_to_resume: editWhere.trim(),
        blockers: splitLines(editBlockers),
        next_steps: splitLines(editNextSteps),
      });
      setDetailProject(res.project);
      setEditOpen(false);
      toast(t("项目状态已更新"));
      await loadListAndSuggestions();
    } catch (err) {
      showError(err);
    } finally {
      setSavingEdit(false);
    }
  };

  const openMergeModal = async () => {
    if (!detailProject) return;
    setMergeOpen(true);
    try {
      const res = await apiGet<{ items: WorkProject[] }>("/api/admin/projects?status=all");
      const candidates = (res.items ?? []).filter((p) => p.id !== detailProject.id);
      setAllProjectsForMerge(candidates);
      setMergeTargetId(candidates[0] ? String(candidates[0].id) : "");
    } catch {
      const candidates = projects.filter((p) => p.id !== detailProject.id);
      setAllProjectsForMerge(candidates);
      setMergeTargetId(candidates[0] ? String(candidates[0].id) : "");
    }
  };

  const handleConfirmMerge = async () => {
    if (!detailProject || !mergeTargetId) return;
    setMerging(true);
    try {
      const targetNum = Number(mergeTargetId);
      const res = await apiPost<{ project: WorkProject }>("/api/admin/projects/merge", {
        source_id: detailProject.id,
        target_id: targetNum,
      });
      setMergeOpen(false);
      toast(t("项目已合并"));
      await loadListAndSuggestions();
      const target = res.project;
      if (target?.id) {
        setSelectedId(String(target.id));
        navigateTo(`#/journal/projects?selected=${target.id}`);
      } else {
        backToList();
      }
    } catch (err) {
      showError(err);
    } finally {
      setMerging(false);
    }
  };

  const sortedUpdates = useMemo(() => {
    return [...detailUpdates].sort((a, b) => {
      if (a.occurred_at !== b.occurred_at) {
        return a.occurred_at > b.occurred_at ? -1 : 1;
      }
      return b.id - a.id;
    });
  }, [detailUpdates]);

  if (selectedId) {
    return (
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
          <div className="flex items-center gap-2">
            <Button size="sm" onClick={backToList}>
              <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("返回项目列表")}</span>
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" onClick={() => void loadDetail(selectedId)} disabled={detailLoading}>
              <RefreshCw
                className={`h-3.5 w-3.5 ${detailLoading ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              <span>{t("刷新")}</span>
            </Button>
            {detailProject && (
              <>
                <Button size="sm" onClick={openEditModal}>
                  <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("编辑状态")}</span>
                </Button>
                <Button size="sm" onClick={openMergeModal}>
                  <GitMerge className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t("手动合并")}</span>
                </Button>
              </>
            )}
          </div>
        </div>

        {detailLoading && !detailProject ? (
          <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            <span>{t("加载中…")}</span>
          </div>
        ) : !detailProject ? (
          <EmptyState
            icon={<FolderKanban className="h-5 w-5" aria-hidden="true" />}
            title={t("没有找到该项目")}
            action={<Button onClick={backToList}>{t("返回项目列表")}</Button>}
          />
        ) : (
          <div className="space-y-6">
            {/* Project Title & Metadata */}
            <header className="space-y-2">
              <div className="flex flex-wrap items-center gap-2">
                <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
                  {detailProject.display_name || detailProject.name}
                </h1>
                <Badge tone={projectStatusTone(detailProject.status)}>
                  {projectStatusLabel(detailProject.status, t)}
                </Badge>
                {(() => {
                  const stageText = projectStageLabel(detailProject.stage, t, {
                    projectStatus: detailProject.status,
                  });
                  if (!stageText || stageText === projectStatusLabel(detailProject.status, t)) return null;
                  return (
                    <Badge tone="accent">
                      <span title={detailProject.stage}>{stageText}</span>
                    </Badge>
                  );
                })()}
              </div>

              <div className="flex flex-wrap items-center gap-2 text-xs text-[var(--text-muted)]">
                {detailProject.repo_fingerprint && (
                  <span className="inline-flex items-center gap-1 rounded bg-[var(--bg-secondary)] px-2 py-0.5 font-mono">
                    <FolderGit2 className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{detailProject.repo_fingerprint}</span>
                  </span>
                )}
                <ProjectOriginTags project={detailProject} />
                {detailProject.last_occurred_at && (
                  <span>
                    · {t("最近事件：")}
                    {fmtTime(detailProject.last_occurred_at, lang)}
                  </span>
                )}
              </div>

              {detailProject.workspace_paths.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                  <span>{t("关联目录：")}</span>
                  {detailProject.workspace_paths.map((p) => (
                    <span key={p} className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-[11px]">
                      {p}
                    </span>
                  ))}
                </div>
              )}
            </header>

            {/* Live State Card */}
            <Card
              className="p-5 sm:p-6"
              title={<span className="font-editorial text-xl">{t("当前项目实时状态")}</span>}
              subtitle={t("按事件真实发生时间严格重算，任何历史补录不会覆盖最新进展。")}
            >
              <div className="space-y-5">
                {detailProject.current_summary && (
                  <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3.5 text-sm leading-relaxed text-[var(--text-primary)]">
                    {detailProject.current_summary}
                  </div>
                )}

                <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className="space-y-1">
                    <dt className="text-xs font-medium text-[var(--text-muted)]">{t("项目目标")}</dt>
                    <dd className="m-0 text-sm text-[var(--text-primary)]">
                      {detailProject.goal || <span className="text-[var(--text-muted)]">—</span>}
                    </dd>
                  </div>
                  <div className="space-y-1">
                    <dt className="text-xs font-medium text-[var(--text-muted)]">{t("恢复断点")}</dt>
                    <dd className="m-0 flex items-start gap-1.5 text-sm text-[var(--text-primary)]">
                      {detailProject.where_to_resume ? (
                        <>
                          <MapPin className="mt-0.5 h-4 w-4 shrink-0 text-[var(--accent)]" aria-hidden="true" />
                          <span>{detailProject.where_to_resume}</span>
                        </>
                      ) : (
                        <span className="text-[var(--text-muted)]">—</span>
                      )}
                    </dd>
                  </div>
                </dl>

                {/* Active Decisions */}
                <section className="space-y-2 border-t border-[var(--border-hairline)]/80 pt-4">
                  <div className="flex items-center justify-between gap-2">
                    <h3 className="m-0 text-sm font-semibold text-[var(--text-primary)]">
                      {t("有效技术与产品决策 ({0})", detailProject.decisions.length)}
                    </h3>
                  </div>
                  {detailProject.decisions.length > 0 ? (
                    <div className="space-y-2">
                      {detailProject.decisions.map((dec, idx) => (
                        <DecisionRow key={`${dec.key}-${idx}`} decision={dec} lang={lang} />
                      ))}
                    </div>
                  ) : (
                    <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无已记录的决策。")}</p>
                  )}
                </section>

                {/* Blockers / Completed / Next Steps */}
                <div className="grid grid-cols-1 gap-4 border-t border-[var(--border-hairline)]/80 pt-4 md:grid-cols-3">
                  <div className="space-y-2">
                    <h3 className="m-0 flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                      <AlertTriangle className="h-4 w-4 text-[var(--warn-fg)]" aria-hidden="true" />
                      <span>{t("当前阻塞 ({0})", detailProject.blockers.length)}</span>
                    </h3>
                    {detailProject.blockers.length > 0 ? (
                      <ul className="m-0 space-y-1.5 pl-4 text-xs leading-relaxed text-[var(--warn-fg)]">
                        {detailProject.blockers.map((b, i) => (
                          <li key={i}>{b}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无阻塞")}</p>
                    )}
                  </div>

                  <div className="space-y-2">
                    <h3 className="m-0 flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                      <CheckCircle2 className="h-4 w-4 text-[var(--ok-fg)]" aria-hidden="true" />
                      <span>{t("已完成 ({0})", detailProject.completed.length)}</span>
                    </h3>
                    {detailProject.completed.length > 0 ? (
                      <ul className="m-0 space-y-1.5 pl-4 text-xs leading-relaxed text-[var(--text-primary)]">
                        {detailProject.completed.map((c, i) => (
                          <li key={i}>{c}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无完成项")}</p>
                    )}
                  </div>

                  <div className="space-y-2">
                    <h3 className="m-0 flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
                      <Clock className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                      <span>{t("下一步 ({0})", detailProject.next_steps.length)}</span>
                    </h3>
                    {detailProject.next_steps.length > 0 ? (
                      <ul className="m-0 space-y-1.5 pl-4 text-xs leading-relaxed text-[var(--text-primary)]">
                        {detailProject.next_steps.map((n, i) => (
                          <li key={i}>{n}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无下一步计划")}</p>
                    )}
                  </div>
                </div>
              </div>
            </Card>

            {/* Project-scoped profile facts if any */}
            {detailFacts.length > 0 && (
              <Card title={t("项目专属偏好与约束 ({0})", detailFacts.length)}>
                <div className="space-y-2">
                  {detailFacts.map((fact) => (
                    <div
                      key={fact.id}
                      className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-xs"
                    >
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge>{fact.category}</Badge>
                        {fact.fact_key && (
                          <span className="font-mono text-[11px] text-[var(--text-muted)]">
                            {fact.fact_key}
                          </span>
                        )}
                        <span className="text-[var(--text-primary)]">{fact.statement}</span>
                      </div>
                      <div className="flex items-center gap-1.5 text-[var(--text-muted)]">
                        {fact.verified_by_owner && <Badge tone="ok">{t("已锁定")}</Badge>}
                        <span>{fact.source_name}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </Card>
            )}

            {/* Strict Event-Time Cross-Agent Timeline */}
            <section className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="font-editorial m-0 text-xl font-semibold text-[var(--text-primary)]">
                  {t("跨端事件时间线 ({0})", sortedUpdates.length)}
                </h2>
                <span className="text-xs text-[var(--text-muted)]">
                  {t("严格按事件发生时间倒序排列")}
                </span>
              </div>

              {sortedUpdates.length === 0 ? (
                <EmptyState
                  icon={<Clock className="h-5 w-5" aria-hidden="true" />}
                  title={t("还没有跨端进展记录。")}
                  description={t("当各客户端调用 report_work_progress 上报进展后，会在此按发生时间汇合。")}
                />
              ) : (
                <div className="space-y-3">
                  {sortedUpdates.map((upd) => (
                    <Card key={upd.id} className="p-4 sm:p-5">
                      <div className="space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            <span className="font-semibold text-[var(--text-primary)]">
                              {t("发生时间")}：{fmtTime(upd.occurred_at, lang)}
                            </span>
                            {upd.is_backfill && (
                              <Badge tone="warn">
                                {t("补录 · 上报于 {0}", fmtTime(upd.ingested_at, lang))}
                              </Badge>
                            )}
                          </div>

                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge tone="accent">{t("来源 {0}", upd.source_name)}</Badge>
                            <Badge>{t("设备 {0}", upd.device || t("未知设备"))}</Badge>
                            {upd.client_type && upd.client_type !== upd.source_name && (
                              <Badge>{clientLabel(upd.client_type, t)}</Badge>
                            )}
                            <Badge>{reportKindLabel(upd.report_kind, t)}</Badge>
                            {upd.stage && (
                              <Badge tone="local">
                                <span title={upd.stage}>{projectStageLabel(upd.stage, t)}</span>
                              </Badge>
                            )}
                          </div>
                        </div>

                        {upd.title && (
                          <div className="font-medium text-[var(--text-primary)]">{upd.title}</div>
                        )}
                        <div className="whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
                          {upd.summary}
                        </div>

                        {upd.where && (
                          <div className="flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
                            <MapPin className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                            <span>{upd.where}</span>
                          </div>
                        )}

                        {(upd.decisions.length > 0 ||
                          upd.completed.length > 0 ||
                          upd.blockers.length > 0 ||
                          upd.resolved_blockers.length > 0) && (
                          <div className="flex flex-wrap gap-3 border-t border-[var(--border-hairline)]/60 pt-2 text-xs text-[var(--text-muted)]">
                            {upd.decisions.length > 0 && (
                              <span>
                                {t("决策：")}
                                {upd.decisions.map((d) => d.text).join(t("；"))}
                              </span>
                            )}
                            {upd.completed.length > 0 && (
                              <span>
                                {t("完成：")}
                                {upd.completed.join(t("、"))}
                              </span>
                            )}
                            {upd.blockers.length > 0 && (
                              <span className="text-[var(--warn-fg)]">
                                {t("新增阻塞：")}
                                {upd.blockers.join(t("、"))}
                              </span>
                            )}
                            {upd.resolved_blockers.length > 0 && (
                              <span className="text-[var(--ok-fg)]">
                                {t("已解除阻塞：")}
                                {upd.resolved_blockers.join(t("、"))}
                              </span>
                            )}
                          </div>
                        )}

                        {upd.merged_sources && upd.merged_sources.length > 1 && (
                          <div className="rounded bg-[var(--bg-secondary)]/45 px-2.5 py-1.5 text-[11px] text-[var(--text-muted)]">
                            {t("已折叠同源/去重上报 ({0})：", upd.merged_sources.length)}
                            {upd.merged_sources
                              .map(
                                (ms) =>
                                  `${ms.source}${ms.device ? ` · ${ms.device}` : ""}${ms.at ? ` (${fmtTime(ms.at, lang)})` : ""}`,
                              )
                              .join(" · ")}
                          </div>
                        )}
                      </div>
                    </Card>
                  ))}
                </div>
              )}
            </section>
          </div>
        )}

        {/* Owner Edit Project Modal */}
        <Modal
          open={editOpen}
          onClose={closeEdit}
          title={t("编辑项目状态")}
          footer={
            <>
              <Button onClick={closeEdit}>{t("取消")}</Button>
              <Button variant="primary" disabled={savingEdit} onClick={handleSaveEdit}>
                {savingEdit && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                <span>{t("保存")}</span>
              </Button>
            </>
          }
        >
          <div className="space-y-3">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("看板显示名称")}</span>
                <input
                  type="text"
                  className="lk-input w-full text-sm"
                  value={editName}
                  placeholder={detailProject?.name}
                  maxLength={120}
                  onChange={(e) => setEditName(e.target.value)}
                />
              </label>
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">{t("状态")}</span>
                <select
                  className="lk-input w-full text-sm"
                  value={editStatus}
                  onChange={(e) => setEditStatus(e.target.value as ProjectStatus)}
                >
                  <option value="active">{t("进行中")}</option>
                  <option value="paused">{t("已暂停")}</option>
                  <option value="done">{t("已完成")}</option>
                  <option value="archived">{t("已归档")}</option>
                </select>
              </label>
            </div>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("当前阶段")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                placeholder={t("如：设计评审 / 开发联调 / 灰度发布")}
                value={editStage}
                onChange={(e) => setEditStage(e.target.value)}
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("项目目标")}</span>
              <textarea
                rows={2}
                className="lk-input w-full text-sm"
                value={editGoal}
                onChange={(e) => setEditGoal(e.target.value)}
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("恢复断点")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                placeholder={t("下次接手时从哪里继续…")}
                value={editWhere}
                onChange={(e) => setEditWhere(e.target.value)}
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">
                {t("当前阻塞（每行一条）")}
              </span>
              <textarea
                rows={3}
                className="lk-input w-full text-sm"
                value={editBlockers}
                onChange={(e) => setEditBlockers(e.target.value)}
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">
                {t("下一步计划（每行一条）")}
              </span>
              <textarea
                rows={3}
                className="lk-input w-full text-sm"
                value={editNextSteps}
                onChange={(e) => setEditNextSteps(e.target.value)}
              />
            </label>
          </div>
        </Modal>

        {/* Manual Merge Modal */}
        <Modal
          open={mergeOpen}
          onClose={() => setMergeOpen(false)}
          title={t("手动合并项目")}
          footer={
            <>
              <Button onClick={() => setMergeOpen(false)}>{t("取消")}</Button>
              <Button
                variant="primary"
                disabled={merging || !mergeTargetId}
                onClick={handleConfirmMerge}
              >
                {merging && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
                <span>{t("确认合并")}</span>
              </Button>
            </>
          }
        >
          <div className="space-y-3">
            <Banner tone="warn" className="text-xs">
              {t(
                "将「{0}」的所有跨端进展、关联路径与别名并入目标项目，并按事件发生时间重算项目状态。",
                detailProject?.name ?? "",
              )}
            </Banner>

            {allProjectsForMerge.length === 0 ? (
              <p className="m-0 text-sm text-[var(--text-muted)]">{t("没有其他可合并的项目。")}</p>
            ) : (
              <label className="block space-y-1">
                <span className="text-xs font-medium text-[var(--text-muted)]">
                  {t("合并到目标项目")}
                </span>
                <select
                  className="lk-input w-full text-sm"
                  value={mergeTargetId}
                  onChange={(e) => setMergeTargetId(e.target.value)}
                >
                  {allProjectsForMerge.map((p) => (
                    <option key={p.id} value={String(p.id)}>
                      {p.display_name || p.name} ({projectStatusLabel(p.status, t)}
                      {p.repo_fingerprint ? ` · ${p.repo_fingerprint}` : ""})
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
        </Modal>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("项目进展")}
          </h1>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("跨客户端共享的工作上下文与决策历史，按事件发生时间自动汇合接力。")}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={handleOrganizeProjects} disabled={organizing}>
            {organizing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
            ) : (
              <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" aria-hidden="true" />
            )}
            <span>{t("整理项目与检测重复")}</span>
          </Button>
          <Button size="sm" onClick={loadListAndSuggestions} disabled={loading}>
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
            <span>{t("刷新")}</span>
          </Button>
        </div>
      </header>

      {/* Pending LLM Merge Suggestions */}
      {suggestions.length > 0 && (
        <section className="space-y-2.5">
          <h2 className="m-0 flex items-center gap-1.5 text-sm font-semibold text-[var(--text-primary)]">
            <GitMerge className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
            <span>{t("待确认的项目合并建议 ({0})", suggestions.length)}</span>
          </h2>
          <div className="space-y-2.5">
            {suggestions.map((sug) => (
              <Banner
                key={sug.id}
                tone="info"
                actions={
                  <div className="flex flex-wrap items-center gap-1.5">
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={resolvingId !== null || !suggestionTargets[sug.id]}
                      onClick={() => handleResolveSuggestion(sug.id, "accept")}
                    >
                      {t("合并为同一项目")}
                    </Button>
                    <Button
                      size="sm"
                      disabled={resolvingId !== null}
                      onClick={() => handleResolveSuggestion(sug.id, "dismiss")}
                    >
                      {t("忽略")}
                    </Button>
                  </div>
                }
              >
                <div className="space-y-1 text-xs">
                  <div className="flex flex-wrap items-center gap-1.5 font-medium">
                    <label className="flex flex-wrap items-center gap-2">
                      <span>{t("选择保留的项目")}</span>
                      <select
                        className="lk-input text-xs"
                        value={suggestionTargets[sug.id] ?? ""}
                        disabled={resolvingId !== null}
                        onChange={(event) => setSuggestionTargets((prev) => ({
                          ...prev, [sug.id]: Number(event.target.value),
                        }))}
                      >
                        <option value="">{t("待选合并方向")}</option>
                        {[[sug.source_project, sug.target_project], [sug.target_project, sug.source_project]].map(([source, target]) => (
                          <option value={target.id} key={target.id}>
                            {t("将 {0} 合并到 {1}", source.display_name || source.name, target.display_name || target.name)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <Badge tone="accent">
                      {t("置信度 {0}%", Math.round(sug.confidence * 100))}
                    </Badge>
                  </div>
                  <div className="opacity-90">{sug.reason}</div>
                </div>
              </Banner>
            ))}
          </div>
        </section>
      )}

      {mergeHistory.length > 0 && (
        <details className="lk-card px-4 py-3 text-sm">
          <summary className="cursor-pointer font-medium">{t("合并记录")}</summary>
          <ul className="m-0 mt-2 list-none divide-y divide-[var(--border-hairline)] p-0">
            {mergeHistory.map((record) => (
              <li key={record.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <div>
                  <div>{t("将 {0} 合并到 {1}", record.source_name, record.target_name)}</div>
                  <div className="text-xs text-[var(--text-muted)]">{fmtTime(record.merged_at, lang)}</div>
                </div>
                {record.undone_at ? (
                  <Badge>{t("已撤销合并")} · {fmtTime(record.undone_at, lang)}</Badge>
                ) : (
                  <Button
                    size="sm"
                    disabled={!record.can_undo || undoingId !== null}
                    title={record.can_undo ? undefined : t("先撤销目标项目的后续合并")}
                    onClick={() => void handleUndoMerge(record.id)}
                  >
                    {t("撤销合并")}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}

      {/* Filter Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <SegmentedControl<StatusFilter>
          value={statusFilter}
          onChange={setStatusFilter}
          size="sm"
          ariaLabel={t("项目状态筛选")}
          options={[
            { value: "active", label: t("进行中") },
            { value: "paused", label: t("已暂停") },
            { value: "done", label: t("已完成") },
            { value: "archived", label: t("已归档") },
            { value: "all", label: t("全部") },
          ]}
        />

        <form
          className="flex items-center gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            setQuery(queryInput);
          }}
        >
          <div className="relative">
            <Search
              className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-[var(--text-muted)]"
              aria-hidden="true"
            />
            <input
              type="text"
              className="lk-input pl-8 text-sm"
              placeholder={t("搜索项目名、仓库或摘要…")}
              value={queryInput}
              onChange={(e) => setQueryInput(e.target.value)}
            />
          </div>
          <Button size="sm" type="submit">
            {t("筛选")}
          </Button>
        </form>
      </div>

      {/* Project Cards Grid */}
      {loading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : projects.length === 0 ? (
        <EmptyState
          icon={<FolderKanban className="h-5 w-5" aria-hidden="true" />}
          title={t("暂无匹配的项目。")}
          description={t("当接入的编程 Agent 或助手上报项目进展后，会在此自动聚合为共享项目卡片。")}
        />
      ) : (
        <div className="@container">
          <div className="grid gap-3 @min-[49rem]:grid-cols-2">
            {projects.map((project) => (
              <ProjectCard
                key={project.id}
                project={project}
                showStatus={statusFilter === "all"}
                onOpen={() => openProject(project)}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

function ProjectCard({
  project,
  showStatus = true,
  onOpen,
}: {
  project: WorkProject;
  showStatus?: boolean;
  onOpen: () => void;
}) {
  const { t, lang } = useI18n();
  const name = project.display_name || project.name;
  const summary = project.latest_summary || project.current_summary || project.where_to_resume || project.goal;
  const next = project.next_steps.find((step) => step !== summary);
  const decisions = project.decisions.filter((decision) => decision.status === "active").length;
  const conflicts = project.decisions.filter((decision) => decision.status === "conflict").length;
  const blockers = project.blockers.length;
  const titleId = `project-card-title-${project.id}`;
  const hasOrigins = resolveProjectOrigins(project).length > 0;
  const hasCounters = decisions > 0 || blockers > 0 || conflicts > 0;
  const hasRightColumn = showStatus || hasOrigins || hasCounters;

  return (
    <button
      type="button"
      aria-labelledby={titleId}
      onClick={onOpen}
      className="lk-card lk-project-card @container flex min-w-0 cursor-pointer items-start p-3.5 text-left transition-colors hover:border-[var(--accent)] sm:p-4"
    >
      <div
        className={`grid w-full min-w-0 items-start gap-3 ${
          hasRightColumn ? "@min-[22rem]:grid-cols-[minmax(0,1fr)_minmax(0,38%)]" : ""
        }`}
      >
        <div className="min-w-0">
          <h2 id={titleId} title={name} className="font-editorial m-0 truncate text-lg font-semibold leading-tight">
            {name}
          </h2>
          {project.repo_fingerprint && (
            <span title={project.repo_fingerprint} className="mt-1 flex items-center gap-1 text-[11px] text-[var(--text-muted)]">
              <FolderGit2 className="h-3 w-3 shrink-0" aria-hidden="true" />
              <span className="truncate font-mono">{project.repo_fingerprint}</span>
            </span>
          )}
          {summary && (
            <p className="mt-2 mb-0 line-clamp-4 text-sm leading-snug whitespace-pre-line [overflow-wrap:anywhere]">
              {summary}
            </p>
          )}
          {next && (
            <p className="mt-1.5 mb-0 line-clamp-2 text-xs leading-snug text-[var(--text-muted)] [overflow-wrap:anywhere]">
              <span className="mr-1.5 font-semibold text-[var(--accent)]">{t("下一步")}</span>{next}
            </p>
          )}
          {project.last_occurred_at && (
            <time dateTime={project.last_occurred_at} className="mt-2 block text-[11px] tabular-nums text-[var(--text-muted)]">
              {fmtTime(project.last_occurred_at, lang)}
            </time>
          )}
        </div>

        {hasRightColumn && (
          <div className="flex w-full min-w-0 flex-wrap items-center justify-end gap-1.5 border-t border-[var(--border-hairline)] pt-2 @min-[22rem]:flex-col @min-[22rem]:items-end @min-[22rem]:justify-start @min-[22rem]:self-stretch @min-[22rem]:border-t-0 @min-[22rem]:border-l @min-[22rem]:pt-0 @min-[22rem]:pl-2.5">
            {showStatus && (
              <div className="flex min-w-0 max-w-full flex-wrap justify-end gap-1">
                <Badge tone={projectStatusTone(project.status)}>{projectStatusLabel(project.status, t)}</Badge>
              </div>
            )}
            <ProjectOriginTags project={project} compact />
            {hasCounters && (
              <div className="flex min-w-0 max-w-full flex-wrap justify-end gap-1 @min-[22rem]:mt-auto">
                {decisions > 0 && <Badge>{t("{0} 决策", decisions)}</Badge>}
                {blockers > 0 && <Badge tone="warn">{t("{0} 阻塞", blockers)}</Badge>}
                {conflicts > 0 && <Badge tone="bad">{t("{0} 冲突", conflicts)}</Badge>}
              </div>
            )}
          </div>
        )}
      </div>
    </button>
  );
}
