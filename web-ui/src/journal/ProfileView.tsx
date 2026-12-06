import { useCallback, useEffect, useMemo, useState } from "react";
import { History, Loader2, Pencil, RefreshCw, Sparkles, UserCircle2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { editorName, fmtTime } from "../lib/format";
import type { MemoryItem } from "../lib/types";
import { MemoryCard } from "./MemoryCard";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface ProfileViewProps {
  updatedMemory: MemoryItem | null;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function ProfileView({ updatedMemory, onInspect }: ProfileViewProps) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const [items, setItems] = useState<MemoryItem[]>([]);
  const [loading, setLoading] = useState(true);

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

  useEffect(() => {
    void loadProfiles();
  }, [loadProfiles]);

  useEffect(() => {
    if (!updatedMemory) return;
    setItems((prev) => prev.map((m) => (m.id === updatedMemory.id ? updatedMemory : m)));
  }, [updatedMemory]);

  const { primary, agentNotes } = useMemo(() => {
    const sys = items.find((m) => m.source_kind === "system") ?? null;
    const notes = items.filter((m) => m.id !== sys?.id);
    return { primary: sys, agentNotes: notes };
  }, [items]);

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
        </div>

        <Button size="sm" onClick={loadProfiles} disabled={loading}>
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />
          <span>{t("刷新")}</span>
        </Button>
      </header>

      {loading ? (
        <div className="flex items-center gap-2 py-12 text-sm text-[var(--text-muted)]">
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
              subtitle={t("最后更新：{0}", fmtTime(primary.edited || primary.time, lang))}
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

          {agentNotes.length > 0 && (
            <section className="space-y-3">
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
        </div>
      )}
    </div>
  );
}
