import { useCallback, useEffect, useMemo, useState } from "react";
import { GitCompare, History, Loader2, Pencil, RefreshCw, Sparkles, UserCircle2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { diffLines } from "../lib/diff";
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
  const [baseId, setBaseId] = useState("");
  const [targetId, setTargetId] = useState("");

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
