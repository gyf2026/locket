import { useCallback, useEffect, useMemo, useState } from "react";
import { ArrowRight, CheckCircle2, ClipboardCheck, Handshake, Loader2, RefreshCw } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime, kindLabel } from "../lib/format";
import type { MemoryItem } from "../lib/types";
import { navigateTo } from "../router";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface CommitmentsViewProps {
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

interface ExtractedItem {
  key: string;
  text: string;
  memory: MemoryItem;
}

export function CommitmentsView({ updatedMemory, onInspect }: CommitmentsViewProps) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const [memories, setMemories] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(true);

  const loadMemories = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiGet<{ items: MemoryItem[] }>("/api/memories?limit=100");
      setMemories(res.items || []);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }, [showError]);

  useEffect(() => {
    void loadMemories();
  }, [loadMemories]);

  useEffect(() => {
    if (!updatedMemory) return;
    setMemories((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const groups = useMemo(() => {
    const myTodos: ExtractedItem[] = [];
    const theirCommitments: ExtractedItem[] = [];
    const decisions: ExtractedItem[] = [];
    const nextSteps: ExtractedItem[] = [];

    for (const mem of memories) {
      const d = mem.details;
      if (!d) continue;
      d.my_todos?.forEach((text, i) => {
        myTodos.push({ key: `${mem.id}:todo:${i}`, text, memory: mem });
      });
      d.their_commitments?.forEach((text, i) => {
        theirCommitments.push({ key: `${mem.id}:their:${i}`, text, memory: mem });
      });
      d.decisions?.forEach((text, i) => {
        decisions.push({ key: `${mem.id}:dec:${i}`, text, memory: mem });
      });
      if (mem.kind === "activity") {
        d.next?.forEach((text, i) => {
          nextSteps.push({ key: `${mem.id}:next:${i}`, text, memory: mem });
        });
      }
    }
    return { myTodos, theirCommitments, decisions, nextSteps };
  }, [memories]);

  const openSource = (mem: MemoryItem) => {
    const tab: InspectorTab =
      mem.kind === "conversation" || mem.kind === "summary" ? "transcript" : "edit";
    onInspect(mem, tab);
  };

  const renderSection = (
    title: string,
    icon: React.ReactNode,
    items: ExtractedItem[],
    emptyText: string,
    borderClass: string,
  ) => (
    <Card
      title={
        <span className="inline-flex items-center gap-2 font-editorial text-lg">
          {icon}
          <span>{title}</span>
          <Badge>{t("共 {0} 项", items.length)}</Badge>
        </span>
      }
    >
      {items.length === 0 ? (
        <p className="m-0 text-sm text-[var(--text-muted)]">{emptyText}</p>
      ) : (
        <div className="space-y-2.5">
          {items.map((entry) => {
            const people = entry.memory.tags?.person ?? [];
            return (
              <div
                key={entry.key}
                className={`flex flex-col gap-2 rounded-lg border border-[var(--border-hairline)] border-l-4 ${borderClass} bg-[var(--bg-canvas)] p-3.5 sm:flex-row sm:items-start sm:justify-between`}
              >
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="text-sm font-medium leading-relaxed text-[var(--text-primary)]">
                    {entry.text}
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs text-[var(--text-muted)]">
                    <Badge>{kindLabel(entry.memory.kind, t)}</Badge>
                    <span>{fmtTime(entry.memory.time, lang)}</span>
                    {entry.memory.source && <span>· {entry.memory.source}</span>}
                    {entry.memory.title && (
                      <span className="truncate font-medium text-[var(--text-primary)]/80">
                        · {entry.memory.title}
                      </span>
                    )}
                  </div>
                  {people.length > 0 && (
                    <div className="flex flex-wrap gap-1 pt-0.5">
                      {people.map((person) => (
                        <button
                          key={person}
                          type="button"
                          onClick={() =>
                            navigateTo(`#/journal/search?${new URLSearchParams({ person })}`)
                          }
                          className="rounded-full bg-[var(--accent-soft)]/60 px-2 py-0.5 text-[11px] text-[var(--accent)] hover:underline cursor-pointer"
                        >
                          @{person}
                        </button>
                      ))}
                    </div>
                  )}
                </div>

                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => openSource(entry.memory)}
                  className="shrink-0 self-start"
                >
                  <span>{t("查看来源记忆")}</span>
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Button>
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("待办与决定")}
          </h1>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("从最近记忆中提取的待办、承诺、决定与后续计划。")}
          </p>
        </div>

        <Button size="sm" onClick={loadMemories} disabled={loading}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          <span>{t("刷新")}</span>
        </Button>
      </header>

      {loading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          <span>{t("加载中…")}</span>
        </div>
      ) : groups.myTodos.length === 0 &&
        groups.theirCommitments.length === 0 &&
        groups.decisions.length === 0 &&
        groups.nextSteps.length === 0 ? (
        <EmptyState
          icon={<ClipboardCheck className="h-5 w-5" aria-hidden="true" />}
          title={t("待办与决定")}
          description={t("还没有写入任何记忆。")}
        />
      ) : (
        <div className="space-y-5">
          {renderSection(
            t("我的待办"),
            <CheckCircle2 className="h-4 w-4 text-[var(--ok-fg)]" aria-hidden="true" />,
            groups.myTodos,
            t("暂无待办事项。"),
            "border-l-[var(--ok-fg)]",
          )}
          {renderSection(
            t("对方答应"),
            <Handshake className="h-4 w-4 text-[var(--cloud-fg)]" aria-hidden="true" />,
            groups.theirCommitments,
            t("暂无对方答应事项。"),
            "border-l-[var(--cloud-fg)]",
          )}
          {renderSection(
            t("决定"),
            <ClipboardCheck className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />,
            groups.decisions,
            t("暂无决定记录。"),
            "border-l-[var(--accent)]",
          )}
          {groups.nextSteps.length > 0 &&
            renderSection(
              t("下一步"),
              <ArrowRight className="h-4 w-4 text-[var(--warn-fg)]" aria-hidden="true" />,
              groups.nextSteps,
              t("暂无后续计划。"),
              "border-l-[var(--warn-fg)]",
            )}
        </div>
      )}
    </div>
  );
}
