import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Cpu, Loader2, MessageSquare, Send, Sparkles, Trash2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { fmtTime, kindLabel } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { AskMessage } from "../lib/types";
import { navigateTo } from "../router";

export interface AskViewProps {
  live: LiveStatusState;
}

interface PendingDeleteItem {
  id: string;
  kind?: string;
  title?: string;
  text?: string;
  time?: string;
}

interface NormalizedPendingDelete {
  ids: string[];
  items: PendingDeleteItem[];
  summary?: string;
}

interface PendingRangeData {
  since: string;
  until: string;
  counts?: Record<string, number>;
}

interface ChatTurn {
  id: number;
  role: "user" | "assistant";
  content: string;
  pendingDelete?: NormalizedPendingDelete | null;
  pendingRange?: PendingRangeData | null;
  resolvedNote?: string | null;
}

function normalizePendingDelete(raw: unknown): NormalizedPendingDelete | null {
  if (!raw) return null;
  if (Array.isArray(raw)) {
    const items = raw.filter(
      (x): x is PendingDeleteItem => Boolean(x && typeof x === "object" && typeof (x as PendingDeleteItem).id === "string"),
    );
    if (items.length === 0) return null;
    return { ids: items.map((i) => i.id), items };
  }
  if (typeof raw === "object") {
    const obj = raw as { ids?: unknown; summary?: unknown };
    const ids = Array.isArray(obj.ids)
      ? obj.ids.filter((id): id is string => typeof id === "string")
      : [];
    if (ids.length === 0) return null;
    return {
      ids,
      items: [],
      summary: typeof obj.summary === "string" ? obj.summary : undefined,
    };
  }
  return null;
}

export function AskView({ live }: AskViewProps) {
  const { t, lang } = useI18n();
  const { toast, showError } = useToast();

  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [input, setInput] = useState("");
  const [asking, setAsking] = useState(false);
  const [confirmingTurnId, setConfirmingTurnId] = useState<number | null>(null);
  const nextIdRef = useRef(1);
  const bottomRef = useRef<HTMLDivElement | null>(null);

  const llmOff = !live.status || live.status.privacy.llm.mode === "off";

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns.length, asking]);

  const starterPrompts = [
    t("今天有哪些待办？"),
    t("最近一周的重要决定"),
    t("总结最近的交谈"),
  ];

  const sendQuestion = async (questionText: string) => {
    const q = questionText.trim();
    if (!q || asking) return;

    const history: AskMessage[] = turns.slice(-20).map((turn) => ({
      role: turn.role,
      content: turn.content,
    }));

    const userTurn: ChatTurn = {
      id: nextIdRef.current++,
      role: "user",
      content: q,
    };

    setTurns((prev) => [...prev, userTurn]);
    setInput("");
    setAsking(true);

    try {
      const res = await apiPost<{
        answer: string;
        pending_delete?: unknown;
        pending_range?: PendingRangeData | null;
      }>("/api/admin/ask", { question: q, history });

      const assistantTurn: ChatTurn = {
        id: nextIdRef.current++,
        role: "assistant",
        content: res.answer || "",
        pendingDelete: normalizePendingDelete(res.pending_delete),
        pendingRange: res.pending_range ?? null,
      };
      setTurns((prev) => [...prev, assistantTurn]);
    } catch (err) {
      showError(err);
    } finally {
      setAsking(false);
    }
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    void sendQuestion(input);
  };

  const handleConfirmDelete = async (turn: ChatTurn) => {
    setConfirmingTurnId(turn.id);
    try {
      if (turn.pendingDelete) {
        await apiPost("/api/admin/forget", { ids: turn.pendingDelete.ids });
      }
      if (turn.pendingRange) {
        await apiPost("/api/admin/forget_range", {
          since: turn.pendingRange.since,
          until: turn.pendingRange.until,
        });
      }
      toast(t("已确认删除"));
      setTurns((prev) =>
        prev.map((item) =>
          item.id === turn.id
            ? { ...item, pendingDelete: null, pendingRange: null, resolvedNote: t("已确认删除") }
            : item,
        ),
      );
      await live.refreshNow();
    } catch (err) {
      showError(err);
    } finally {
      setConfirmingTurnId(null);
    }
  };

  const handleCancelDelete = (turnId: number) => {
    setTurns((prev) =>
      prev.map((item) =>
        item.id === turnId
          ? { ...item, pendingDelete: null, pendingRange: null, resolvedNote: t("已取消删除") }
          : item,
      ),
    );
  };

  return (
    <div className="space-y-5">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
        <div>
          <h1 className="font-editorial m-0 text-2xl font-semibold text-[var(--text-primary)]">
            {t("问记忆")}
          </h1>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("向你的记忆提问，AI 会检索相关上下文并回答。")}
          </p>
        </div>

        {turns.length > 0 && (
          <Button size="sm" variant="ghost" onClick={() => setTurns([])} disabled={asking}>
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("清空对话")}</span>
          </Button>
        )}
      </header>

      {llmOff ? (
        <EmptyState
          icon={<Cpu className="h-5 w-5" aria-hidden="true" />}
          title={t("还没有启用记忆整理模型")}
          description={t("问记忆需要先在控制台配置并启用一个大语言模型。")}
          action={
            <Button variant="primary" onClick={() => navigateTo("#/console/models")}>
              {t("前往配置模型")}
            </Button>
          }
        />
      ) : (
        <div className="flex flex-col gap-4">
          {/* Starter prompts & conversation stream */}
          {turns.length === 0 ? (
            <EmptyState
              icon={<MessageSquare className="h-5 w-5" aria-hidden="true" />}
              title={t("问记忆")}
              description={t("试试直接提问，或点击下面的示例问题。")}
              action={
                <div className="flex flex-wrap justify-center gap-2">
                  {starterPrompts.map((prompt) => (
                    <Button key={prompt} size="sm" onClick={() => void sendQuestion(prompt)}>
                      <Sparkles className="h-3.5 w-3.5 text-[var(--accent)]" aria-hidden="true" />
                      <span>{prompt}</span>
                    </Button>
                  ))}
                </div>
              }
            />
          ) : (
            <div className="space-y-4">
              {turns.map((turn) => (
                <div
                  key={turn.id}
                  className={`flex flex-col gap-2 rounded-xl border p-4 sm:p-5 ${
                    turn.role === "user"
                      ? "ml-auto max-w-2xl border-[var(--accent)]/35 bg-[var(--accent-soft)]/40"
                      : "border-[var(--border-hairline)] bg-[var(--bg-elevated)]"
                  }`}
                >
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                    {turn.role === "user" ? t("我") : t("记忆手记")}
                  </div>
                  <div className="whitespace-pre-wrap text-sm leading-relaxed text-[var(--text-primary)]">
                    {turn.content}
                  </div>

                  {/* Pending Delete Confirmation Card */}
                  {(turn.pendingDelete || turn.pendingRange) && (
                    <div className="mt-2 space-y-3 rounded-xl border border-[var(--bad-border)] bg-[var(--bad-bg)]/55 p-3.5">
                      <div className="flex items-start gap-2 text-sm font-semibold text-[var(--bad-fg)]">
                        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
                        <span>
                          {turn.pendingRange
                            ? t("确认删除这个时间范围内的记录？")
                            : t("确认删除这些记录？")}
                        </span>
                      </div>

                      {turn.pendingDelete && (
                        <div className="space-y-2 text-xs text-[var(--text-primary)]">
                          <div className="font-medium">
                            {t("将删除 {0} 条记忆", turn.pendingDelete.ids.length)}
                          </div>
                          {turn.pendingDelete.summary && (
                            <p className="m-0 text-[var(--text-muted)]">{turn.pendingDelete.summary}</p>
                          )}
                          {turn.pendingDelete.items.length > 0 && (
                            <div className="max-h-48 space-y-1.5 overflow-y-auto">
                              {turn.pendingDelete.items.map((item) => (
                                <div
                                  key={item.id}
                                  className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-2"
                                >
                                  <div className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                                    {item.kind && <Badge>{kindLabel(item.kind, t)}</Badge>}
                                    {item.time && <span>{fmtTime(item.time, lang)}</span>}
                                  </div>
                                  <div className="mt-1 line-clamp-2 text-xs text-[var(--text-primary)]">
                                    {item.title || item.text || item.id}
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}
                        </div>
                      )}

                      {turn.pendingRange && (
                        <div className="space-y-1 text-xs text-[var(--text-primary)]">
                          <div>
                            {t("时间范围：{0} 至 {1}", turn.pendingRange.since, turn.pendingRange.until)}
                          </div>
                          {turn.pendingRange.counts && (
                            <div className="text-[var(--text-muted)]">
                              {t(
                                "将删除 {0} 条转写、{1} 条记忆、{2} 段录音,不可恢复。确定?",
                                turn.pendingRange.counts.segments ?? 0,
                                turn.pendingRange.counts.memories ?? 0,
                                turn.pendingRange.counts.audio ?? 0,
                              )}
                            </div>
                          )}
                        </div>
                      )}

                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          size="sm"
                          variant="danger"
                          disabled={confirmingTurnId === turn.id}
                          onClick={() => void handleConfirmDelete(turn)}
                        >
                          {confirmingTurnId === turn.id ? (
                            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                          ) : (
                            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                          )}
                          <span>{t("确认删除")}</span>
                        </Button>
                        <Button
                          size="sm"
                          disabled={confirmingTurnId === turn.id}
                          onClick={() => handleCancelDelete(turn.id)}
                        >
                          {t("取消")}
                        </Button>
                      </div>
                    </div>
                  )}

                  {turn.resolvedNote && (
                    <div className="text-xs text-[var(--text-muted)]">{turn.resolvedNote}</div>
                  )}
                </div>
              ))}

              {asking && (
                <div className="flex items-center gap-2 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] p-4 text-sm text-[var(--text-muted)]">
                  <Loader2 className="h-4 w-4 animate-spin text-[var(--accent)]" aria-hidden="true" />
                  <span>{t("思考中…")}</span>
                </div>
              )}
              <div ref={bottomRef} />
            </div>
          )}

          {/* Input composer */}
          <form
            onSubmit={handleSubmit}
            className="lk-card sticky bottom-4 flex flex-col gap-2 p-3 sm:flex-row sm:items-end"
          >
            <textarea
              rows={2}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void sendQuestion(input);
                }
              }}
              placeholder={t("输入你想问记忆的问题…（Enter 发送，Shift+Enter 换行）")}
              className="lk-input min-h-11 flex-1 resize-none border-0 bg-transparent text-sm"
            />
            <Button
              type="submit"
              variant="primary"
              disabled={asking || !input.trim()}
              className="shrink-0"
            >
              <Send className="h-4 w-4" aria-hidden="true" />
              <span>{t("发送")}</span>
            </Button>
          </form>
        </div>
      )}
    </div>
  );
}
