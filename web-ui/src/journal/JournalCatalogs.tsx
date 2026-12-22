import { useDesktop } from "../lib/desktop";
import { useEffect, useState } from "react";
import { ArrowRight, Check, Clock3, ListTodo, RotateCcw } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { useJournalNav } from "./JournalNavContext";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { factHash, factsForTodosHash, type OpenMemory } from "./journalContent";

type Category = "my_todos" | "their_commitments";
type Status = "open" | "done" | "other";
type Props = { refreshSignal: number; onOpenMemory: OpenMemory };
interface Task {
  id: string;
  additional?: number;
  fact_id?: number;
  memory_id?: string;
  title: string;
  text: string;
  context: string;
  at: string;
  due: string | null;
  origin: string;
}
interface TaskPage {
  items: Task[];
  total: number;
  has_more: boolean;
}

export function TaskPanel({
  refreshSignal,
  onOpenMemory,
  preview = false,
  category = "my_todos",
  status = "open",
}: Props & { preview?: boolean; category?: Category; status?: Status }) {
  const { t, lang } = useI18n();
  const { drillTo } = useJournalNav();
  const { showError, toast } = useToast();
  const { entries, isHidden } = useMemoryVisibility();
  const active = useViewActive();
  const [page, setPage] = useState(0);
  const [retry, setRetry] = useState(0);
  const [data, setData] = useState<TaskPage>();
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState<Set<string>>(new Set());
  const [loading, setLoading] = useState(true);
  const limit = preview ? 4 : 30;
  const done = status === "done";
  const desktop = useDesktop();
  // An undo toast can outlive the panel that created it.
  useEffect(() => {
    if (!active || !desktop) return;
    const refresh = () => setRetry(n => n + 1);
    window.addEventListener("locket:task-restored", refresh);
    return () => window.removeEventListener("locket:task-restored", refresh);
  }, [active, desktop]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    const query = new URLSearchParams({ category, status, limit: String(limit), offset: String(page * limit) });
    if (preview) query.set("preview", "1");
    apiGet<TaskPage>(`/api/admin/journal/tasks?${query}`, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        if (!result.items.length && page) setPage(Math.max(0, Math.ceil(result.total / limit) - 1));
        else setData(result);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [active, entries, category, status, page, limit, preview, retry, refreshSignal]);

  async function toggle(item: Task, restore = false, row?: HTMLElement | null) {
    setBusy((prev) => new Set(prev).add(item.id));
    try {
      await apiPost("/api/admin/journal/tasks/toggle", { id: item.id, done: !done && !restore });
      window.dispatchEvent(new Event("locket:task-changed"));
      const completed = status === "open" && !restore && desktop;
      if (completed && row?.isConnected && window.matchMedia("(prefers-reduced-motion: no-preference)").matches) {
        row.classList.add("lk-task-finished");
        await new Promise(resolve => window.setTimeout(resolve, 150));
        row.classList.remove("lk-task-finished");
      }
      setData(
        (prev) =>
          prev && {
            ...prev,
            total: Math.max(0, prev.total - 1),
            items: prev.items.filter((x) => x.id !== item.id),
          },
      );
      toast(t(restore ? "已移入待办" : done ? "已重新打开" : "已移至已完成"), false, completed ? {
        label: t("撤销"),
        onClick: () => {
          void apiPost("/api/admin/journal/tasks/toggle", { id: item.id, done: false })
            .then(() => {
              window.dispatchEvent(new Event("locket:task-restored"));
              window.dispatchEvent(new Event("locket:task-changed"));
              toast(t("已重新打开"));
            })
            .catch(showError);
        },
      } : undefined);
      setRetry((n) => n + 1);
    } catch (e) {
      showError(e);
    } finally {
      setBusy((prev) => {
        const next = new Set(prev);
        next.delete(item.id);
        return next;
      });
    }
  }
  const items = data?.items.filter((x) => !isHidden(x.id)) ?? [];
  const heading = preview ? t("我的待办") : t(done ? "已完成" : status === "other" ? "其他记录" : "待处理事项");
  const time = (text: string) =>
    new Date(text).toLocaleString(lang === "zh" ? "zh-CN" : "en-US", {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    });
  return (
    <section className={`lk-card min-w-0 ${preview ? "" : "px-3 sm:px-4"}`.trim()}>
      <header className={`flex items-center justify-between gap-2 ${preview ? "" : "border-b border-[var(--border-hairline)] px-1 py-2.5"}`.trim()}>
        <h2 className="m-0 flex items-center gap-2 text-sm font-semibold sm:text-base">
          <ListTodo className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
          {heading}
          {!!data?.total && (
            <span className="rounded-full bg-[var(--accent-soft)] px-2 py-0.5 text-xs tabular-nums text-[var(--accent-fg)]">
              {data.total}
            </span>
          )}
        </h2>
        {preview && (
          <Button
            size="sm"
            variant="ghost"
            aria-label={t("查看全部待办")}
            onClick={() => navigateTo("#/journal/todos")}
          >
            {t("查看全部")}
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Button>
        )}
      </header>
      {status === "other" && (
        <p className="my-3 text-xs text-[var(--text-muted)]">
          {t("这些记录可能只是谈话、日常安排或已经完成的事，原文仍保留。")}
        </p>
      )}
      {failed ? (
        <div className="my-3">
          <Banner
            tone="warn"
            actions={
              <Button size="sm" onClick={() => setRetry((n) => n + 1)}>
                {t("重试")}
              </Button>
            }
          >
            {t("待办加载失败。")}
          </Banner>
        </div>
      ) : !data && loading ? (
        <div className="my-3">
          <SkeletonList count={1} />
        </div>
      ) : !items.length ? (
        <p className="my-4 px-1 text-sm text-[var(--text-muted)]">
          {t(done ? "暂无已完成事项" : status === "other" ? "暂无其他记录" : "暂无待办")}
        </p>
      ) : (
        <ul className={`m-0 list-none p-0 ${preview ? "" : "divide-y divide-[var(--border-hairline)]"}`.trim()}>
          {items.map((item) => {
            const overdue = !done && item.due && Date.parse(item.due) < Date.now();
            const source =
              (item.context && !item.title.includes(item.context) && item.context) ||
              (item.origin === "agent_reported"
                ? "Agent"
                : t(
                    item.origin === "voice"
                      ? "录音记忆"
                      : item.origin === "organizer_inferred"
                        ? "整理记录"
                        : "手记",
                  ));
            return (
              <li key={item.id} className={`flex min-w-0 flex-wrap items-start gap-x-3 gap-y-2 ${preview ? "" : "px-1 py-3.5"}`.trim()}>
                <button
                  type="button"
                  title={item.text}
                  onClick={() => {
                    if (item.fact_id) drillTo(factHash(item.fact_id));
                    else if (item.memory_id) void onOpenMemory(item.memory_id);
                  }}
                  className="min-w-0 flex-1 basis-40 cursor-pointer text-left hover:text-[var(--accent-fg)]"
                >
                  <span className={preview ? "line-clamp-2 wrap-anywhere text-sm font-medium leading-relaxed" : "block wrap-anywhere text-sm font-medium leading-relaxed"}>{item.title}</span>
                  <span className="mt-1.5 flex items-center gap-2 text-xs text-[var(--text-muted)]">
                    <time
                      className={`inline-flex shrink-0 items-center gap-1 ${overdue ? "text-[var(--bad-fg)]" : ""}`}
                      dateTime={item.due || item.at}
                      title={fmtTime(item.due || item.at, lang)}
                    >
                      {item.due && <Clock3 className="h-3 w-3" aria-hidden="true" />}
                      {item.due
                        ? t(overdue ? "逾期 · {0}" : "截止 · {0}", time(item.due))
                        : t("记录于 {0}", time(item.at))}
                    </time>
                    <span
                      className="min-w-0 truncate border-l border-[var(--border-hairline)] pl-2"
                      title={source}
                    >
                      {source}
                    </span>
                  </span>
                </button>
                <div className="ml-auto flex shrink-0 items-center gap-2">
                  {status === "other" && (
                    <Button size="sm" disabled={busy.has(item.id)} onClick={() => void toggle(item, true)}>
                      {t("移入待办")}
                    </Button>
                  )}
                  <button
                    type="button"
                    disabled={busy.has(item.id)}
                    onClick={event => void toggle(item, false, event.currentTarget.closest("li"))}
                    className="inline-flex min-h-8 cursor-pointer items-center gap-1 rounded-full bg-[var(--accent-soft)] px-3 text-xs font-semibold text-[var(--accent-fg)] transition-colors hover:bg-[var(--accent)] hover:text-[var(--accent-contrast)] disabled:opacity-50"
                  >
                    {done ? <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" /> : <Check className="h-3.5 w-3.5" aria-hidden="true" />}
                    {t(done ? "重新打开" : "已办")}
                  </button>
                  <HideMemoryButton id={item.id} label={item.text} />
                </div>
                {preview && !!item.additional && (
                  <button
                    type="button"
                    onClick={() => navigateTo("#/journal/todos")}
                    className="basis-full cursor-pointer text-left text-xs text-[var(--accent-fg)]"
                  >
                    {t("同一录音还有 {0} 项", String(item.additional))}
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      {!preview && (page > 0 || data?.has_more) && (
        <div className="flex justify-end gap-2 py-3">
          <Button size="sm" disabled={!page || loading} onClick={() => setPage((p) => p - 1)}>
            {t("上一页")}
          </Button>
          <Button size="sm" disabled={loading || !data?.has_more} onClick={() => setPage((p) => p + 1)}>
            {t("下一页")}
          </Button>
        </div>
      )}
    </section>
  );
}

export function JournalTodos(props: Props) {
  const { t } = useI18n();
  const { drillTo } = useJournalNav();
  const [category, setCategory] = useState<Category>("my_todos");
  const [status, setStatus] = useState<Status>("open");
  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("待办")}</h1>
        <Button size="sm" variant="ghost" onClick={() => drillTo(factsForTodosHash(status === "done"))}>
          {t("查看待办事实")}
          <ArrowRight className="h-4 w-4" aria-hidden="true" />
        </Button>
      </header>
      <div className="flex flex-wrap justify-between gap-2">
        <SegmentedControl<Category>
          value={category}
          onChange={setCategory}
          ariaLabel={t("类型")}
          options={[
            { value: "my_todos", label: t("我的待办") },
            { value: "their_commitments", label: t("他人承诺") },
          ]}
        />
        <SegmentedControl<Status>
          value={status}
          onChange={setStatus}
          ariaLabel={t("状态")}
          options={[
            { value: "open", label: t("待处理") },
            { value: "done", label: t("已完成") },
            { value: "other", label: t("其他记录") },
          ]}
        />
      </div>
      <TaskPanel key={category + status} {...props} category={category} status={status} />
    </div>
  );
}
