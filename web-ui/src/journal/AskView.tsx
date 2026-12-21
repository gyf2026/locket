import { hasTaskModel } from "../lib/setupModel";
import { Squirrel } from "../components/Squirrel";
import { ASK_HISTORY_KEY, clearAskHistory } from "../lib/askHistory";
import { useEffect, useRef, useState } from "react";
import { AlertTriangle, BookOpen, Cpu, Loader2, MessageSquare, Send, Sparkles, Square, Trash2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { usePasswordPrompt } from "../components/PasswordPrompt";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost, apiPostStream } from "../lib/api";
import { fmtTime, kindLabel } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";
import type { AskMessage, CitationItem, MemoryItem } from "../lib/types";
import { navigateTo } from "../router";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface AskViewProps {
  live: LiveStatusState;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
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
  steps?: string[];
  citations?: CitationItem[];
  pendingDelete?: NormalizedPendingDelete | null;
  pendingRange?: PendingRangeData | null;
  resolvedNote?: string | null;
}

interface StreamEvent {
  type: "step" | "delta" | "done" | "error";
  label?: string;
  text?: string;
  answer?: string;
  citations?: CitationItem[];
  pending_delete?: unknown;
  pending_range?: PendingRangeData | null;
  message?: string;
}

const MAX_PERSISTED_TURNS = 40;
/** 用户离文档底部超过这个距离就算「上翻看历史」，不再自动拽回底部。 */
const STICK_THRESHOLD_PX = 120;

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

function loadStoredTurns(): ChatTurn[] {
  try {
    const raw = sessionStorage.getItem(ASK_HISTORY_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (t): t is ChatTurn =>
        Boolean(t && typeof t === "object" && typeof t.id === "number" && (t.role === "user" || t.role === "assistant") && typeof t.content === "string"),
    );
  } catch {
    return [];
  }
}

export function AskView({ live, onInspect }: AskViewProps) {
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const pwd = usePasswordPrompt();

  const [turns, setTurns] = useState<ChatTurn[]>(() => loadStoredTurns());
  const [input, setInput] = useState("");
  const [asking, setAsking] = useState(false);
  const [confirmingTurnId, setConfirmingTurnId] = useState<number | null>(null);
  const [openingCitationId, setOpeningCitationId] = useState<string | null>(null);
  const nextIdRef = useRef(
    turns.reduce((max, item) => (item.id >= max ? item.id + 1 : max), 1),
  );
  const abortRef = useRef<AbortController | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  // 用户是否本来就贴着底部：只有这时才自动跟随流式输出，上翻看历史时不再拽回底部。
  const stickToBottomRef = useRef(true);
  // 用户主动发送时，无论之前滚到哪都要跟到新消息。
  const forceScrollRef = useRef(false);
  const viewActive = useViewActive();

  const llmOff = !hasTaskModel(live.status, "ask");

  useEffect(() => {
    if (asking) return;
    try {
      const compact = turns
        .filter((item) => item.content.trim() || item.pendingDelete || item.pendingRange)
        .slice(-MAX_PERSISTED_TURNS);
      sessionStorage.setItem(ASK_HISTORY_KEY, JSON.stringify(compact));
    } catch {
      // Ignore quota errors
    }
  }, [turns, asking]);

  // 只根据用户自己的滚动更新「是否在底部」；流式输出只是把页面撑高，不会触发 scroll 事件。
  useEffect(() => {
    if (!viewActive) return;
    const onScroll = () => {
      const doc = document.documentElement;
      stickToBottomRef.current =
        window.scrollY + window.innerHeight >= doc.scrollHeight - STICK_THRESHOLD_PX;
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, [viewActive]);

  useEffect(() => {
    if (!viewActive) return;
    if (!forceScrollRef.current && !stickToBottomRef.current) return;
    forceScrollRef.current = false;
    const raf = window.requestAnimationFrame(() => {
      bottomRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [turns, asking, viewActive]);

  // 切走时中止流式请求；中止后的收尾在后台完成，回到前台时状态一致。
  useEffect(() => {
    if (!viewActive) abortRef.current?.abort();
  }, [viewActive]);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
    };
  }, []);

  const starterPrompts = [
    t("今天有哪些待办？"),
    t("最近一周的重要决定"),
    t("总结最近的交谈"),
  ];

  const clearHistory = async () => {
    const ok = await confirm({
      title: t("清空对话"),
      message: t("确定清空当前问答对话记录？"),
      confirmLabel: t("清空"),
      danger: true,
    });
    if (!ok) return;
    setTurns([]);
    clearAskHistory();
  };

  const openCitation = async (cit: CitationItem) => {
    if (cit.id.startsWith("ctx:")) {
      navigateTo(`#/journal/context?${new URLSearchParams({ tab: "facts", fact_id: cit.id.slice(4) })}`);
      return;
    }
    setOpeningCitationId(cit.id);
    try {
      const res = await apiGet<{ items: MemoryItem[] }>(
        `/api/admin/items?${new URLSearchParams({ ids: cit.id })}`,
      );
      const mem = res.items?.[0];
      if (!mem) {
        toast(t("没有找到该记忆"), true);
        return;
      }
      const tab: InspectorTab =
        mem.kind === "conversation" || mem.kind === "summary" ? "transcript" : "edit";
      onInspect(mem, tab);
    } catch (err) {
      showError(err);
    } finally {
      setOpeningCitationId(null);
    }
  };

  const sendQuestion = async (questionText: string) => {
    const q = questionText.trim();
    if (!q || asking) return;

    const history: AskMessage[] = turns
      .filter((turn) => turn.content.trim())
      .slice(-20)
      .map((turn) => ({
        role: turn.role,
        content: turn.content,
      }));

    const userTurn: ChatTurn = {
      id: nextIdRef.current++,
      role: "user",
      content: q,
    };
    const assistantId = nextIdRef.current++;
    const placeholderTurn: ChatTurn = {
      id: assistantId,
      role: "assistant",
      content: "",
      steps: [],
      citations: [],
    };

    forceScrollRef.current = true;
    setTurns((prev) => [...prev, userTurn, placeholderTurn]);
    setInput("");
    setAsking(true);

    const controller = new AbortController();
    abortRef.current = controller;
    let doneReceived = false;

    try {
      await apiPostStream<StreamEvent>(
        "/api/admin/ask/stream",
        { question: q, history },
        (ev) => {
          if (ev.type === "step" && ev.label) {
            setTurns((prev) =>
              prev.map((item) =>
                item.id === assistantId
                  ? { ...item, steps: [...(item.steps || []), ev.label as string] }
                  : item,
              ),
            );
          } else if (ev.type === "delta" && ev.text) {
            setTurns((prev) =>
              prev.map((item) =>
                item.id === assistantId
                  ? { ...item, content: item.content + ev.text }
                  : item,
              ),
            );
          } else if (ev.type === "done") {
            doneReceived = true;
            setTurns((prev) =>
              prev.map((item) =>
                item.id === assistantId
                  ? {
                      ...item,
                      content: ev.answer || item.content,
                      citations: ev.citations || [],
                      pendingDelete: normalizePendingDelete(ev.pending_delete),
                      pendingRange: ev.pending_range ?? null,
                    }
                  : item,
              ),
            );
          } else if (ev.type === "error" && ev.message) {
            toast(ev.message, true);
            setTurns((prev) =>
              prev.map((item) =>
                item.id === assistantId && !item.content
                  ? { ...item, content: ev.message as string }
                  : item,
              ),
            );
          }
        },
        controller.signal,
      );
    } catch (err) {
      if ((err as Error).name === "AbortError") {
        if (doneReceived) return;
        // 停止/切走：没吐出任何文字的占位气泡直接移除，半截回答补一句「已停止」。
        setTurns((prev) =>
          prev.flatMap((item) => {
            if (item.id !== assistantId) return [item];
            if (!item.content.trim()) return [];
            return [item.resolvedNote ? item : { ...item, resolvedNote: t("已停止") }];
          }),
        );
      } else {
        showError(err);
        setTurns((prev) => prev.filter((item) => item.id !== assistantId || item.content.trim().length > 0));
      }
    } finally {
      abortRef.current = null;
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
        let password: string | undefined;
        if (turn.pendingDelete.ids.length > 10) {
          const entered = await pwd.prompt({
            message: t("将删除 {0} 条记忆，超过 10 条需要再次输入控制台访问密码。", turn.pendingDelete.ids.length),
            confirmLabel: t("删除"),
          });
          if (entered === null) return;
          password = entered;
        }
        await apiPost(
          "/api/admin/forget",
          password ? { ids: turn.pendingDelete.ids, password } : { ids: turn.pendingDelete.ids },
        );
        setTurns((prev) =>
          prev.map((item) => (item.id === turn.id ? { ...item, pendingDelete: null } : item)),
        );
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
            <Squirrel pose="think" busy={asking} />{t("问记忆")}
          </h1>
          <p className="mt-1 mb-0 text-sm text-[var(--text-muted)]">
            {t("向你的记忆提问，AI 会流式检索上下文并附上可点击原文引用。")}
          </p>
        </div>

        {turns.length > 0 && (
          <Button size="sm" variant="ghost" onClick={() => void clearHistory()} disabled={asking}>
            <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{t("清空对话")}</span>
          </Button>
        )}
      </header>

      {llmOff ? (
        <EmptyState
          icon={<Cpu className="h-5 w-5" aria-hidden="true" />}
          title={t("尚未配置问答模型")}
          description={t("可以先按时间线浏览记录。要直接提问，请启用默认模型或单独配置问答模型。")}
          action={
            <Button variant="primary" onClick={() => navigateTo("#/console/models?tab=organize")}>
              {t("前往配置模型")}
            </Button>
          }
        />
      ) : (
        <div className="mx-auto flex w-full max-w-3xl min-w-0 flex-col gap-4">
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
              {turns.map((turn, idx) => {
                const isLatestStreaming = asking && idx === turns.length - 1 && turn.role === "assistant";
                return (
                  <div
                    key={turn.id}
                    className={`flex flex-col gap-2.5 rounded-xl border p-4 sm:p-5 ${
                      turn.role === "user"
                        ? "ml-auto max-w-[90%] border-[var(--accent)]/35 bg-[var(--accent-soft)]/40"
                        : "border-[var(--border-hairline)] bg-[var(--bg-elevated)]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                      <span>{turn.role === "user" ? t("我") : t("记忆仓库")}</span>
                      {isLatestStreaming && (
                        <span className="inline-flex items-center gap-1.5 font-normal normal-case text-[var(--accent)]">
                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                          <span>{turn.steps?.length ? turn.steps[turn.steps.length - 1] : t("思考中…")}</span>
                        </span>
                      )}
                    </div>

                    {turn.role === "assistant" && turn.steps && turn.steps.length > 0 && (
                      <div className="flex flex-wrap gap-1.5">
                        {turn.steps.map((step, sIdx) => (
                          <Badge key={`${turn.id}-step-${sIdx}`} tone="neutral">
                            {step}
                          </Badge>
                        ))}
                      </div>
                    )}

                    {turn.content ? (
                      <div className="whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed text-[var(--text-primary)]">
                        {turn.content}
                      </div>
                    ) : isLatestStreaming ? (
                      <div className="text-sm text-[var(--text-muted)]">{t("正在检索记忆并组织回答…")}</div>
                    ) : null}

                    {/* Clickable citations */}
                    {turn.citations && turn.citations.length > 0 && (
                      <div className="space-y-1.5 border-t border-[var(--border-hairline)]/60 pt-2.5">
                        <div className="text-xs font-medium text-[var(--text-muted)]">
                          {t("参考记忆")}
                        </div>
                        <div className="flex flex-wrap gap-1.5">
                          {turn.citations.map((cit, cIdx) => (
                            <button
                              key={`${cit.id}-${cIdx}`}
                              type="button"
                              disabled={openingCitationId === cit.id}
                              onClick={() => void openCitation(cit)}
                              className="inline-flex items-center gap-1.5 rounded-full border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-1 text-xs text-[var(--text-primary)] transition-colors hover:border-[var(--accent)] hover:text-[var(--accent)] cursor-pointer"
                            >
                              <BookOpen className="h-3 w-3 text-[var(--accent)]" aria-hidden="true" />
                              <span className="font-mono text-xs text-[var(--text-muted)]">{cit.id}</span>
                              {cit.title && <span className="max-w-44 truncate">{cit.title}</span>}
                            </button>
                          ))}
                        </div>
                      </div>
                    )}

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
                                    <div className="flex items-center gap-1.5 text-xs text-[var(--text-muted)]">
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
                                  "将把 {0} 条转写和 {1} 条记忆移入回收站，并永久删除 {2} 段录音。确定？",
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
                            disabled={confirmingTurnId !== null}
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
                            disabled={confirmingTurnId !== null}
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
                );
              })}

              {/* scroll-mb：停在吸底输入框上方，最后一段文字不被输入框盖住。 */}
              <div ref={bottomRef} className="scroll-mb-40" />
            </div>
          )}

          {/* Input composer */}
          <form
            onSubmit={handleSubmit}
            className="lk-card sticky bottom-0 z-[var(--lk-z-sticky)] flex flex-col gap-2 bg-[var(--surface-glass)] p-3 shadow-md backdrop-blur-xl sm:flex-row sm:items-end"
          >
            <textarea
              rows={2}
              aria-label={t("问记忆")}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  void sendQuestion(input);
                }
              }}
              placeholder={t("输入你想问记忆的问题…（Enter 发送，Shift+Enter 换行）")}
              className="lk-input lk-textarea-autogrow min-h-11 flex-1 resize-none border-0 bg-transparent text-sm"
            />
            {asking ? (
              <Button
                type="button"
                variant="danger"
                onClick={() => abortRef.current?.abort()}
                className="shrink-0"
              >
                <Square className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("停止")}</span>
              </Button>
            ) : (
              <Button
                type="submit"
                variant="primary"
                disabled={!input.trim()}
                className="shrink-0"
              >
                <Send className="h-4 w-4" aria-hidden="true" />
                <span>{t("发送")}</span>
              </Button>
            )}
          </form>
        </div>
      )}
      {pwd.modal}
    </div>
  );
}
