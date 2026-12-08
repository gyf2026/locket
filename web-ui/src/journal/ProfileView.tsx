import { useCallback, useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  GitCompare,
  History,
  Loader2,
  Lock,
  LockOpen,
  Pencil,
  Plus,
  RefreshCw,
  Sparkles,
  Trash2,
  UserCircle2,
} from "lucide-react";
import { Badge } from "../components/Badge";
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
import { diffLines } from "../lib/diff";
import { editorName, fmtTime, type TranslateFn } from "../lib/format";
import type { MemoryItem, ProfileFact, ProfileFactCategory, WorkProject } from "../lib/types";
import { MemoryCard } from "./MemoryCard";
import { useJournalReview } from "./useJournalReview";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface ProfileViewProps {
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

type CategoryFilter = "all" | ProfileFactCategory;

const FACT_CATEGORIES: ProfileFactCategory[] = [
  "identity",
  "preference",
  "workflow",
  "tech_stack",
  "constraint",
  "goal",
];

function factCategoryLabel(cat: string, t: TranslateFn): string {
  const map: Record<string, string> = {
    all: t("全部"),
    identity: t("身份背景"),
    preference: t("交互偏好"),
    workflow: t("工作流程"),
    tech_stack: t("技术栈"),
    constraint: t("硬性约束"),
    goal: t("长期目标"),
  };
  return map[cat] ?? cat;
}

export function ProfileView({ updatedMemory, onInspect }: ProfileViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();
  const confirm = useConfirm();

  const reviewedAt = useJournalReview("profile");

  // Narrative profile state
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [baseId, setBaseId] = useState("");
  const [targetId, setTargetId] = useState("");

  // Structured facts state
  const [factCategory, setFactCategory] = useState<CategoryFilter>("all");
  const [facts, setFacts] = useState<ProfileFact[]>([]);
  const [conflicts, setConflicts] = useState<ProfileFact[]>([]);
  const [projects, setProjects] = useState<WorkProject[]>([]);
  const [factsLoading, setFactsLoading] = useState(true);
  const [togglingVerifyId, setTogglingVerifyId] = useState<number | null>(null);
  const [resolvingConflictId, setResolvingConflictId] = useState<number | null>(null);

  // Upsert fact modal
  const [factModalOpen, setFactModalOpen] = useState(false);
  const [editingFact, setEditingFact] = useState<ProfileFact | null>(null);
  const [formCategory, setFormCategory] = useState<ProfileFactCategory>("preference");
  const [formKey, setFormKey] = useState("");
  const [formStatement, setFormStatement] = useState("");
  const [formProjectId, setFormProjectId] = useState<string>("");
  const [formVerified, setFormVerified] = useState(true);
  const [savingFact, setSavingFact] = useState(false);

  const loadProfiles = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiGet<{ items: MemoryItem[] }>(
        "/api/admin/search?kind=profile&limit=20",
      );
      setItems(res.items || []);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }, [showError]);

  const loadFacts = useCallback(async () => {
    setFactsLoading(true);
    try {
      const qs = new URLSearchParams({ status: "active" });
      if (factCategory !== "all") {
        qs.set("category", factCategory);
      }
      const [factsRes, projRes] = await Promise.all([
        apiGet<{ items: ProfileFact[]; conflicts: ProfileFact[] }>(
          `/api/admin/profile/facts?${qs.toString()}`,
        ),
        apiGet<{ items: WorkProject[] }>("/api/admin/projects?status=all").catch(() => ({
          items: [],
        })),
      ]);
      setFacts(factsRes.items ?? []);
      setConflicts(factsRes.conflicts ?? []);
      setProjects(projRes.items ?? []);
    } catch (err) {
      showError(err);
    } finally {
      setFactsLoading(false);
    }
  }, [factCategory, showError]);

  useEffect(() => {
    void loadProfiles();
  }, [loadProfiles, reviewedAt]);

  useEffect(() => {
    void loadFacts();
  }, [loadFacts, reviewedAt]);

  useEffect(() => {
    if (!updatedMemory) return;
    setItems((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const projectNameMap = useMemo(() => {
    const map: Record<number, string> = {};
    for (const p of projects) {
      map[p.id] = p.name;
    }
    return map;
  }, [projects]);

  const factById = useMemo(() => {
    const map: Record<number, ProfileFact> = {};
    for (const f of facts) {
      map[f.id] = f;
    }
    return map;
  }, [facts]);

  const { primary, systemVersions, agentNotes } = useMemo(() => {
    const sysList = items.filter((m) => m.source_kind === "system");
    const sys = sysList[0] ?? null;
    const notes = items.filter((m) => m.source_kind !== "system");
    return { primary: sys, systemVersions: sysList, agentNotes: notes };
  }, [items]);

  useEffect(() => {
    if (systemVersions.length >= 2) {
      setTargetId((prev) =>
        systemVersions.some((v) => v.id === prev) ? prev : systemVersions[0].id,
      );
      setBaseId((prev) =>
        systemVersions.some((v) => v.id === prev) ? prev : systemVersions[1].id,
      );
    } else {
      setBaseId("");
      setTargetId("");
    }
  }, [systemVersions]);

  const diffResult = useMemo(() => {
    if (systemVersions.length < 2) return null;
    const base = systemVersions.find((v) => v.id === baseId) ?? systemVersions[1];
    const target = systemVersions.find((v) => v.id === targetId) ?? systemVersions[0];
    return {
      base,
      target,
      lines: diffLines(base.body || base.text || "", target.body || target.text || ""),
    };
  }, [systemVersions, baseId, targetId]);

  const handleRefreshAll = async () => {
    await Promise.all([loadProfiles(), loadFacts()]);
  };

  const openAddFactModal = () => {
    setEditingFact(null);
    setFormCategory(factCategory === "all" ? "preference" : factCategory);
    setFormKey("");
    setFormStatement("");
    setFormProjectId("");
    setFormVerified(true);
    setFactModalOpen(true);
  };

  const openEditFactModal = (fact: ProfileFact) => {
    setEditingFact(fact);
    setFormCategory(
      FACT_CATEGORIES.includes(fact.category as ProfileFactCategory)
        ? (fact.category as ProfileFactCategory)
        : "preference",
    );
    setFormKey(fact.fact_key || "");
    setFormStatement(fact.statement);
    setFormProjectId(fact.scope_project_id !== null ? String(fact.scope_project_id) : "");
    setFormVerified(fact.verified_by_owner);
    setFactModalOpen(true);
  };

  const handleSaveFact = async () => {
    if (!formStatement.trim()) {
      toast(t("请填写偏好或画像陈述"), true);
      return;
    }
    setSavingFact(true);
    try {
      await apiPost("/api/admin/profile/facts/upsert", {
        ...(editingFact ? { id: editingFact.id } : {}),
        category: formCategory,
        fact_key: formKey.trim(),
        statement: formStatement.trim(),
        scope_project_id: formProjectId ? Number(formProjectId) : null,
        verified_by_owner: formVerified,
      });
      setFactModalOpen(false);
      toast(editingFact ? t("已更新画像条目") : t("已添加画像条目"));
      await loadFacts();
    } catch (err) {
      showError(err);
    } finally {
      setSavingFact(false);
    }
  };

  const handleToggleVerify = async (fact: ProfileFact) => {
    setTogglingVerifyId(fact.id);
    try {
      const nextVerified = !fact.verified_by_owner;
      const res = await apiPost<{ fact: ProfileFact }>("/api/admin/profile/facts/verify", {
        id: fact.id,
        verified: nextVerified,
      });
      setFacts((prev) => prev.map((f) => (f.id === fact.id ? res.fact : f)));
      toast(nextVerified ? t("已锁定为权威事实") : t("已解除权威锁定"));
    } catch (err) {
      showError(err);
    } finally {
      setTogglingVerifyId(null);
    }
  };

  const handleResolveConflict = async (
    conflictId: number,
    action: "accept_incoming" | "keep_existing",
  ) => {
    setResolvingConflictId(conflictId);
    try {
      await apiPost("/api/admin/profile/facts/resolve_conflict", {
        conflict_id: conflictId,
        action,
      });
      toast(action === "accept_incoming" ? t("已采纳新事实") : t("已保留原有事实"));
      await loadFacts();
    } catch (err) {
      showError(err);
    } finally {
      setResolvingConflictId(null);
    }
  };

  const handleDeleteFact = async (fact: ProfileFact) => {
    const ok = await confirm({
      title: t("删除画像条目"),
      message: t("确定删除「{0}」吗？删除后 Agent 将不再读取该条目。", fact.statement),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    try {
      await apiPost("/api/admin/profile/facts/delete", { id: fact.id });
      toast(t("已删除"));
      await loadFacts();
    } catch (err) {
      showError(err);
    }
  };

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("长期画像")}
          </h1>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("由系统根据你的长期对话、活动和观察自动综合而成。")}
          </p>
          <p className="mt-1 text-xs text-[var(--text-muted)]">
            {reviewedAt ? t("最近自动复核：{0}", fmtTime(reviewedAt, lang)) : t("每 6 小时复核")}
          </p>
        </div>

        <Button size="sm" onClick={handleRefreshAll} disabled={loading || factsLoading}>
          <RefreshCw
            className={`h-3.5 w-3.5 ${loading || factsLoading ? "animate-spin" : ""}`}
            aria-hidden="true"
          />
          <span>{t("刷新")}</span>
        </Button>
      </header>

      {/* Narrative Long-Term Profile & Diff */}
      {loading ? (
        <div className="flex items-center gap-2 py-8 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : !primary && agentNotes.length === 0 ? (
        <EmptyState
          icon={<UserCircle2 className="h-5 w-5" aria-hidden="true" />}
          title={t("还没有生成长期画像。")}
          description={t("开启模型并积累一些记忆后，点击「立即整理」即可生成你的长期画像。")}
        />
      ) : (
        <div className="space-y-6">
          {primary && (
            <Card
              className="p-5 sm:p-7"
              title={
                <span className="font-editorial text-xl">
                  {primary.title || t("长期画像")}
                </span>
              }
              subtitle={t("最后更新：{0}", fmtTime(primary.edited || primary.ended || primary.time, lang))}
              actions={
                primary.edited_by ? (
                  <Badge>{t("已由 {0} 修改", editorName(primary.edited_by, t))}</Badge>
                ) : undefined
              }
            >
              <div className="space-y-4">
                <div className="whitespace-pre-wrap text-[15px] leading-relaxed text-[var(--text-primary)]">
                  {primary.body || primary.text}
                </div>

                <div className="flex flex-wrap items-center gap-1.5 border-t border-[var(--border-hairline)]/70 pt-3">
                  <Button size="sm" variant="ghost" onClick={() => onInspect(primary, "correct")}>
                    <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("纠正")}</span>
                  </Button>
                  <Button size="sm" variant="ghost" onClick={() => onInspect(primary, "edit")}>
                    <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("修改")}</span>
                  </Button>
                  {primary.edited_by && (
                    <Button size="sm" variant="ghost" onClick={() => onInspect(primary, "history")}>
                      <History className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("修改历史")}</span>
                    </Button>
                  )}
                </div>
              </div>
            </Card>
          )}

          {diffResult && (
            <Card
              title={
                <span className="inline-flex items-center gap-2 font-editorial text-lg">
                  <GitCompare className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                  <span>{t("画像版本差异对比")}</span>
                </span>
              }
              subtitle={t("对比不同日期自动生成或手动修改的长期画像变化。")}
            >
              <div className="space-y-3">
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="block space-y-1">
                    <span className="text-xs text-[var(--text-muted)]">{t("基准版本（旧）")}</span>
                    <select
                      value={diffResult.base.id}
                      onChange={(e) => setBaseId(e.target.value)}
                      className="lk-select w-full text-sm"
                    >
                      {systemVersions.map((ver) => (
                        <option key={ver.id} value={ver.id}>
                          {fmtTime(ver.edited || ver.time, lang)} ({ver.id})
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="block space-y-1">
                    <span className="text-xs text-[var(--text-muted)]">{t("目标版本（新）")}</span>
                    <select
                      value={diffResult.target.id}
                      onChange={(e) => setTargetId(e.target.value)}
                      className="lk-select w-full text-sm"
                    >
                      {systemVersions.map((ver) => (
                        <option key={ver.id} value={ver.id}>
                          {fmtTime(ver.edited || ver.time, lang)} ({ver.id})
                        </option>
                      ))}
                    </select>
                  </label>
                </div>

                <div className="max-h-80 overflow-y-auto rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 font-mono text-xs leading-relaxed">
                  {diffResult.lines.every((l) => l.type === "same") ? (
                    <div className="text-[var(--text-muted)]">{t("两个版本的画像内容完全一致。")}</div>
                  ) : (
                    diffResult.lines.map((line, idx) => (
                      <div
                        key={idx}
                        className={
                          line.type === "add"
                            ? "rounded bg-[var(--ok-bg)] px-2 py-0.5 text-[var(--ok-fg)]"
                            : line.type === "del"
                              ? "rounded bg-[var(--bad-bg)] px-2 py-0.5 text-[var(--bad-fg)] line-through"
                              : "px-2 py-0.5 text-[var(--text-muted)]"
                        }
                      >
                        <span className="mr-2 select-none">
                          {line.type === "add" ? "+" : line.type === "del" ? "-" : " "}
                        </span>
                        <span>{line.text || " "}</span>
                      </div>
                    ))
                  )}
                </div>
              </div>
            </Card>
          )}
        </div>
      )}

      {/* Structured Profile & Preferences Section */}
      <section className="space-y-4 border-t border-[var(--border-hairline)] pt-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h2 className="font-editorial m-0 text-xl font-semibold text-[var(--text-primary)]">
              {t("结构化画像与偏好")}
            </h2>
            <p className="mt-1 mb-0 text-xs text-[var(--text-muted)]">
              {t("跨 Agent 共享的用户偏好、技术栈与硬性约束；已锁定条目不会被 Agent 自动覆盖。")}
            </p>
          </div>
          <Button size="sm" variant="primary" onClick={openAddFactModal}>
            <Plus className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("添加偏好/画像")}</span>
          </Button>
        </div>

        {/* Conflict Resolution Alert Cards */}
        {conflicts.length > 0 && (
          <div className="space-y-2.5">
            {conflicts.map((conflict) => {
              const existing =
                conflict.supersedes_id !== null ? factById[conflict.supersedes_id] : undefined;
              return (
                <Banner
                  key={conflict.id}
                  tone="warn"
                  actions={
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={resolvingConflictId === conflict.id}
                        onClick={() => handleResolveConflict(conflict.id, "accept_incoming")}
                      >
                        {t("采纳新事实")}
                      </Button>
                      <Button
                        size="sm"
                        disabled={resolvingConflictId === conflict.id}
                        onClick={() => handleResolveConflict(conflict.id, "keep_existing")}
                      >
                        {t("保留现有")}
                      </Button>
                    </div>
                  }
                >
                  <div className="space-y-1 text-xs">
                    <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                      <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("检测到画像冲突（新观察与已锁定或同键事实不一致）")}</span>
                      <Badge>{factCategoryLabel(conflict.category, t)}</Badge>
                      {conflict.fact_key && (
                        <span className="font-mono text-[11px]">{conflict.fact_key}</span>
                      )}
                    </div>
                    <div>
                      <span className="font-medium">{t("新上报：")}</span>
                      <span>{conflict.statement}</span>
                      <span className="ml-2 opacity-80">
                        ({conflict.source_name} · {fmtTime(conflict.observed_at, lang)})
                      </span>
                    </div>
                    {existing && (
                      <div className="opacity-85">
                        <span className="font-medium">{t("当前锁定：")}</span>
                        <span>{existing.statement}</span>
                      </div>
                    )}
                  </div>
                </Banner>
              );
            })}
          </div>
        )}

        {/* Category Filter Tabs */}
        <div className="overflow-x-auto pb-1">
          <SegmentedControl<CategoryFilter>
            value={factCategory}
            onChange={setFactCategory}
            size="sm"
            ariaLabel={t("结构化画像分类筛选")}
            options={[
              { value: "all", label: t("全部") },
              ...FACT_CATEGORIES.map((cat) => ({
                value: cat,
                label: factCategoryLabel(cat, t),
              })),
            ]}
          />
        </div>

        {/* Fact Cards */}
        {factsLoading ? (
          <div className="flex items-center gap-2 py-6 text-sm text-[var(--text-muted)]">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            <span>{t("加载中…")}</span>
          </div>
        ) : facts.length === 0 ? (
          <EmptyState
            icon={<UserCircle2 className="h-5 w-5" aria-hidden="true" />}
            title={t("暂无结构化偏好或画像条目。")}
            description={t("你可以手动添加常用偏好与约束，或开启 Agent 自动画像同步后由助手上报。")}
          />
        ) : (
          <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
            {facts.map((fact) => {
              const scopeName =
                fact.scope_project_id !== null
                  ? projectNameMap[fact.scope_project_id] ?? `#${fact.scope_project_id}`
                  : t("全局");
              const sourcesList =
                fact.evidence_sources.length > 0 ? fact.evidence_sources : [fact.source_name];
              return (
                <Card key={fact.id} className="p-4">
                  <div className="flex h-full flex-col justify-between gap-3">
                    <div className="space-y-2">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <Badge tone="accent">{factCategoryLabel(fact.category, t)}</Badge>
                          {fact.fact_key && (
                            <span className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-muted)]">
                              {fact.fact_key}
                            </span>
                          )}
                          <Badge tone={fact.scope_project_id !== null ? "local" : "neutral"}>
                            {scopeName}
                          </Badge>
                        </div>

                        <button
                          type="button"
                          disabled={togglingVerifyId === fact.id}
                          onClick={() => handleToggleVerify(fact)}
                          className={`lk-pill cursor-pointer transition-colors ${
                            fact.verified_by_owner ? "lk-pill-ok" : "hover:bg-[var(--bg-elevated)]"
                          }`}
                          title={
                            fact.verified_by_owner
                              ? t("点击解除权威锁定")
                              : t("点击锁定为权威事实")
                          }
                        >
                          {fact.verified_by_owner ? (
                            <Lock className="h-3 w-3" aria-hidden="true" />
                          ) : (
                            <LockOpen className="h-3 w-3" aria-hidden="true" />
                          )}
                          <span>
                            {fact.verified_by_owner ? t("已锁定权威") : t("未锁定")}
                          </span>
                        </button>
                      </div>

                      <div className="text-sm leading-relaxed text-[var(--text-primary)]">
                        {fact.statement}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-hairline)]/70 pt-2.5 text-xs text-[var(--text-muted)]">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span>{t("来源：{0}", sourcesList.join("、"))}</span>
                        <span>· {Math.round(fact.confidence * 100)}%</span>
                      </div>

                      <div className="flex items-center gap-1">
                        <Button size="sm" variant="ghost" onClick={() => openEditFactModal(fact)}>
                          <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>{t("编辑")}</span>
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => handleDeleteFact(fact)}>
                          <Trash2 className="h-3.5 w-3.5 text-[var(--bad-fg)]" aria-hidden="true" />
                          <span>{t("删除")}</span>
                        </Button>
                      </div>
                    </div>
                  </div>
                </Card>
              );
            })}
          </div>
        )}
      </section>

      {agentNotes.length > 0 && (
        <section className="space-y-3 border-t border-[var(--border-hairline)] pt-6">
          <h2 className="font-editorial m-0 text-lg font-semibold text-[var(--text-primary)]">
            {t("Agent 补充画像")}
          </h2>
          <div className="space-y-4">
            {agentNotes.map((note) => (
              <MemoryCard
                key={note.id}
                item={note}
                showDate
                onInspect={onInspect}
                onDeleted={(id) => setItems((prev) => prev.filter((m) => m.id !== id))}
              />
            ))}
          </div>
        </section>
      )}

      {/* Add / Edit Fact Modal */}
      <Modal
        open={factModalOpen}
        onClose={() => setFactModalOpen(false)}
        title={editingFact ? t("编辑偏好 / 画像") : t("添加偏好 / 画像")}
        footer={
          <>
            <Button onClick={() => setFactModalOpen(false)}>{t("取消")}</Button>
            <Button variant="primary" disabled={savingFact} onClick={handleSaveFact}>
              {savingFact && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
              <span>{t("保存")}</span>
            </Button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("类别")}</span>
              <select
                className="lk-input w-full text-sm"
                value={formCategory}
                onChange={(e) => setFormCategory(e.target.value as ProfileFactCategory)}
              >
                {FACT_CATEGORIES.map((cat) => (
                  <option key={cat} value={cat}>
                    {factCategoryLabel(cat, t)}
                  </option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">
                {t("键名（可选）")}
              </span>
              <input
                type="text"
                className="lk-input w-full font-mono text-sm"
                placeholder={t("如 package_manager、reply_lang")}
                value={formKey}
                onChange={(e) => setFormKey(e.target.value)}
              />
            </label>
          </div>

          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("偏好或事实陈述")}</span>
            <textarea
              rows={3}
              className="lk-input w-full text-sm"
              placeholder={t("如：Python 项目优先使用 uv 管理依赖；代码注释和提交信息保持简洁。")}
              value={formStatement}
              onChange={(e) => setFormStatement(e.target.value)}
            />
          </label>

          <label className="block space-y-1">
            <span className="text-xs font-medium text-[var(--text-muted)]">{t("作用范围")}</span>
            <select
              className="lk-input w-full text-sm"
              value={formProjectId}
              onChange={(e) => setFormProjectId(e.target.value)}
            >
              <option value="">{t("全局（适用所有项目与对话）")}</option>
              {projects.map((p) => (
                <option key={p.id} value={String(p.id)}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>

          <label className="flex items-center gap-2 text-xs cursor-pointer">
            <input
              type="checkbox"
              checked={formVerified}
              onChange={(e) => setFormVerified(e.target.checked)}
            />
            <span>{t("锁定为权威事实（防止被 Agent 自动观察覆盖）")}</span>
          </label>
        </div>
      </Modal>
    </div>
  );
}
