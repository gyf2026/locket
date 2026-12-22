import { TurnReading } from "./TurnReading";
import { useEffect, useState } from "react";
import { ArrowLeft, Bot, Clock } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet, apiGetSilent } from "../lib/api";
import type { TokenInfo } from "../lib/types";
import { TimelineRail } from "./JournalTimeline";
import { fmtTime } from "../lib/format";
import { JOURNAL_NAV_HASH, navigateTo } from "../router";
import { AgentDialogueCard, AgentSummary } from "./AgentDialogueCard";
import { FactEvidenceInline } from "./FactEvidenceInline";
import { useJournalNav } from "./JournalNavContext";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { factHash, journalEntryId, memoryTone, type AgentMaterial, type OpenMemory } from "./journalContent";

const PAGE_SIZE = 30;

export function AgentMaterialCard({ item, onOpenMemory }: { item: AgentMaterial; onOpenMemory?: OpenMemory }) {
  const { t, lang } = useI18n();
  const { drillTo } = useJournalNav();
  return (
    <Card title={item.title || item.source || t("Agent 上报")}
      subtitle={[fmtTime(item.occurred_at, lang), item.title ? item.source : ""].filter(Boolean).join(" · ")}
      actions={<>
        <Badge tone={memoryTone("agent")}>{t("Agent 上报")}</Badge>
        {item.state !== "done" && <Badge tone={item.state === "failed" ? "bad" : "warn"}>{t(item.state === "failed" ? "整理失败" : "待整理")}</Badge>}
        <HideMemoryButton id={journalEntryId(item.id)} label={item.title || item.display_summary || item.source} />
      </>}>
      <AgentSummary summary={item.display_summary} state={item.state} />
      {(item.fact_ids.length > 0 || (item.id.startsWith("m:") && onOpenMemory)) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {item.fact_ids.map((id) => <Button size="sm" key={id} onClick={() => drillTo(factHash(id))}>{t("事实 #{0}", id)}</Button>)}
          {item.id.startsWith("m:") && onOpenMemory &&
            <Button size="sm" onClick={() => void onOpenMemory(item.id)}>{t("查看原记录")}</Button>}
        </div>
      )}
    </Card>
  );
}

type AgentEntry = {
  id: string;
  agent: string;
  source: string;
  kind: "project" | "dialogue" | "scheduled" | "unclassified";
  topic: string;
  title: string;
  occurred_at: string;
  received_at: string;
  summary: string;
  body?: string;
  fact_id?: number;
  memory_id?: string;
  run_count?: number;
  state: AgentMaterial["state"];
  time_estimated: boolean;
};
type AgentGroup = { agent: string; source: string; occurred_at: string; count: number; items: AgentEntry[] };
type AgentPage = { items?: AgentEntry[]; agents?: AgentGroup[]; has_more: boolean };

function agentEntryId(item: AgentEntry): string {
  if (item.fact_id) return `fact:${item.fact_id}`;
  if (item.id.startsWith("a:")) return item.id.split(":", 3).slice(0, 2).join(":");
  return journalEntryId(item.kind === "dialogue" ? item.id : item.memory_id || item.id);
}

const labels = { project: "项目", dialogue: "对话", scheduled: "定时任务", unclassified: "未归类" };

export function AgentMaterialsView({ params, refreshSignal, onOpenMemory, dialoguesOnly = false, mode }: {
  params: URLSearchParams; refreshSignal: number; onOpenMemory: OpenMemory; dialoguesOnly?: boolean;
  mode?: "agents" | "dialogues" | "scheduled";
}) {
  const { t, lang } = useI18n();
  const { externalNav, drillHref, goBack } = useJournalNav();
  const active = useViewActive();
  const viewMode = mode ?? (dialoguesOnly ? "dialogues" : "agents");
  const isDialogues = viewMode === "dialogues";
  const isScheduled = viewMode === "scheduled";
  const agent = params.get("agent") ?? "";
  const kind = isDialogues ? "dialogue" : isScheduled ? "scheduled" : params.get("kind") ?? "";
  const topic = params.get("topic");
  const isHistory = topic !== null;
  const [page, setPage] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<AgentPage | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);
  const [agentTokens, setAgentTokens] = useState<TokenInfo[]>([]);

  function href(nextAgent = "", nextKind = "", nextTopic: string | null = null) {
    const query = new URLSearchParams();
    if (nextAgent) query.set("agent", nextAgent);
    if (nextKind && !isDialogues && !isScheduled) query.set("kind", nextKind);
    if (nextTopic !== null) query.set("topic", nextTopic);
    const qs = query.toString();
    const raw = `#/journal/${viewMode}${qs ? `?${qs}` : ""}`;
    return nextAgent ? drillHref(raw) : raw;
  }

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(page * PAGE_SIZE) });
    if (agent) query.set("agent", agent);
    if (kind) query.set("kind", kind);
    if (isDialogues && !isHistory) query.set("exclude_projects", "1");
    if (topic !== null) query.set("topic", topic);
    setLoading(true);
    setFailed(false);
    apiGet<AgentPage>(`/api/admin/journal/agents?${query}`, controller.signal)
      .then((res) => { if (!controller.signal.aborted) setResult(res); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, agent, attempt, isDialogues, isHistory, kind, page, refreshSignal, topic]);

  useEffect(() => {
    if (!active || viewMode !== "agents" || agent) return;
    const controller = new AbortController();
    apiGetSilent<{ items: TokenInfo[] }>("/api/admin/tokens", controller.signal)
      .then((res) => {
        if (!controller.signal.aborted && Array.isArray(res?.items)) {
          setAgentTokens(res.items);
        }
      })
      .catch(() => {
        // Non-admin or restricted sessions simply omit sync badges.
      });
    return () => controller.abort();
  }, [active, viewMode, agent, refreshSignal]);

  const tokenByKey = new Map<string, TokenInfo>();
  for (const tok of agentTokens) {
    tokenByKey.set(tok.name.trim().toLowerCase(), tok);
    if (tok.display_name) tokenByKey.set(tok.display_name.trim().toLowerCase(), tok);
  }
  const matchToken = (group: AgentGroup): TokenInfo | undefined =>
    tokenByKey.get(group.source.trim().toLowerCase()) ??
    tokenByKey.get(group.agent.trim().toLowerCase());

  const { isHidden } = useMemoryVisibility();
  const visible = (item: AgentEntry) => !isHidden(agentEntryId(item));
  const items = (result?.items ?? []).filter(visible);
  const groups = (result?.agents ?? [])
    .filter((group) => group.count > group.items.length || group.items.some(visible))
    .map((group) => ({ ...group, items: group.items.filter(visible) }));
  const first = result?.items?.[0];
  const rootLabel = t(isDialogues ? "对话" : isScheduled ? "定时任务" : "Agent 来源");
  const title = isHistory && first ? first.title || t(first.kind === "dialogue" ? "未命名会话" : labels[first.kind])
    : agent ? first?.source || agent : rootLabel;

  const backFallback = isHistory && !isDialogues && !isScheduled
    ? href(agent)
    : externalNav
      ? JOURNAL_NAV_HASH[externalNav]
      : href();

  function preview(item: AgentEntry, showAgent = false) {
    return <div key={`${item.agent}/${item.kind}/${item.topic}`} className="flex items-start gap-2 pr-2">
      <a href={href(item.agent, item.kind, item.topic)}
        className="min-w-0 flex-1 rounded-lg px-2 py-2.5 hover:bg-[var(--bg-secondary)] focus-visible:bg-[var(--bg-secondary)]">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={memoryTone(item.kind === "unclassified" ? "agent" : item.kind)}>{t(labels[item.kind])}</Badge>
          <span className="min-w-0 wrap-anywhere text-sm font-medium">{item.title || t(item.kind === "dialogue" ? "未命名会话" : labels[item.kind])}</span>
          <time className="text-xs text-[var(--text-muted)]" dateTime={item.occurred_at}>{fmtTime(item.occurred_at, lang)}</time>
          {showAgent && <span className="text-xs text-[var(--text-muted)]">{item.source}</span>}
        </div>
        <div className="mt-1 line-clamp-2 text-[var(--text-muted)]"><AgentSummary summary={item.summary} state={item.state} /></div>
      </a>
      <div className="pt-2.5"><HideMemoryButton id={agentEntryId(item)} label={item.title || item.summary || item.source} /></div>
    </div>;
  }

  return <div className="space-y-4">
    <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
      <div>
        {agent && (!externalNav || (isHistory && !isDialogues && !isScheduled)) && (
          <nav className="mb-2 flex flex-wrap items-center gap-2 text-xs text-[var(--accent-fg)]" aria-label={rootLabel}>
            {!externalNav && <a href={href()}>{rootLabel}</a>}
            {!externalNav && isHistory && !isDialogues && !isScheduled && <span aria-hidden="true">/</span>}
            {isHistory && !isDialogues && !isScheduled && <a href={href(agent)}>{first?.source || agent}</a>}
          </nav>
        )}
        <div className="flex flex-wrap items-center gap-2">
          {agent && (
            <Button size="sm" variant="ghost" onClick={() => goBack(backFallback)}>
              <ArrowLeft className="h-4 w-4" aria-hidden="true" />
              {t("返回上一级")}
            </Button>
          )}
          <h1 className="font-editorial m-0 text-2xl font-semibold">{title}</h1>
        </div>
        {!agent && (
          <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">
            {t(
              isDialogues
                ? "未关联具体项目的独立 Agent 对话"
                : isScheduled
                  ? "Agent 的定时同步与巡检任务汇总"
                  : "按接入的 Agent 查看各助手上报的记录与同步状态",
            )}
          </p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {!agent && !isDialogues && !isScheduled && <Button size="sm" variant="default" onClick={() => navigateTo("#/console/agents")}>{t("管理 Agent 接入")}</Button>}
      </div>
    </header>
    {loading ? <SkeletonList /> : failed ? <Banner tone="bad" actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
      {t("Agent 记录加载失败。")}
    </Banner> : !(groups.length || items.length) ? <EmptyState title={t(isDialogues ? "暂无对话" : isScheduled ? "暂无定时任务" : "暂无 Agent 记录")} icon={isScheduled ? <Clock /> : <Bot />} /> :
    groups.length ? <div className="space-y-3">
      {groups.map((group) => {
        const tok = matchToken(group);
        const sync = tok?.sync_config;
        const isSyncError = sync?.client_sync_state === "error";
        const isSyncPending = Boolean(
          !isSyncError && (sync?.initial_sync_required || sync?.initial_history_backfill_required),
        );
        const isSyncOk = Boolean(
          !isSyncError &&
            !isSyncPending &&
            (sync?.initial_sync_completed_at || sync?.initial_history_backfill_completed_at),
        );
        return <Card key={group.agent}
          title={<span className="flex flex-wrap items-center gap-2">
            <a href={href(group.agent)} className="hover:underline">{group.source}</a>
            {isSyncError && <Badge tone="bad">{t("同步异常")}</Badge>}
            {isSyncPending && <Badge tone="warn">{t("等待回执")}</Badge>}
            {isSyncOk && <Badge tone="ok">{t("已同步")}</Badge>}
          </span>}
          subtitle={fmtTime(group.occurred_at, lang)}
          actions={<div className="flex flex-wrap items-center gap-2">
            {(isSyncError || isSyncPending) && (
              <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/agents")}>
                {t("去处理")}
              </Button>
            )}
            <a href={href(group.agent)} className="text-sm text-[var(--accent-fg)]">{t("查看全部 {0} 项", group.count)}</a>
          </div>}>
          <div className="divide-y divide-[var(--border-hairline)]">{group.items.map((item) => preview(item))}</div>
        </Card>;
      })}
    </div> : isHistory ? <TimelineRail entries={items}
      toneOf={(item) => memoryTone(item.kind === "unclassified" ? "agent" : item.kind)}
      render={(item) => <Card
      subtitle={item.time_estimated ? t("时间取自接收时间") : item.source}
      actions={<>
        <Badge tone={memoryTone(item.kind === "unclassified" ? "agent" : item.kind)}>{t(labels[item.kind])}</Badge>
        {item.state !== "done" && <Badge tone="warn">{t(item.state === "failed" ? "整理失败" : "待整理")}</Badge>}
        <HideMemoryButton id={agentEntryId(item)} label={item.title || item.summary || item.source} />
      </>}>
      {item.body ? <TurnReading body={item.body} summary={item.summary} hideHints /> : <AgentSummary summary={item.summary} state={item.state} />}
      {item.fact_id && <FactEvidenceInline factId={item.fact_id} shownBody={item.body} />}
      {item.memory_id && (
        <div className="mt-2 flex flex-wrap gap-3 text-xs">
          <button type="button" className="text-[var(--accent-fg)]"
            onClick={() => void onOpenMemory(item.memory_id!)}>{t("查看原记录")}</button>
        </div>
      )}
    </Card>} /> : isScheduled ? <div className="space-y-3">
      {items.map((item) => <div key={`${item.agent}/${item.topic}`}
        onClick={(event) => {
          if ((event.target as HTMLElement).closest("button,a") || window.getSelection()?.toString()) return;
          navigateTo(href(item.agent, "scheduled", item.topic));
        }}
        className="cursor-pointer rounded-xl">
        <Card
          title={<a href={href(item.agent, "scheduled", item.topic)} className="flex flex-wrap items-center gap-2 hover:underline">
            <Clock className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            <span>{item.title || t("定时任务")}</span>
          </a>}
          actions={<>
            {item.source && <Badge tone="agent">{item.source}</Badge>}
            {typeof item.run_count === "number" && <Badge>{t("共 {0} 次", item.run_count)}</Badge>}
            <HideMemoryButton id={agentEntryId(item)} label={item.title || item.source} />
          </>}>
          <AgentSummary summary={item.summary} state={item.state} />
          <p className="m-0 mt-2 text-xs text-[var(--text-muted)]">{fmtTime(item.occurred_at, lang)}</p>
        </Card>
      </div>)}
    </div> : isDialogues ? <div className="space-y-3">
      {items.map((item) => <AgentDialogueCard key={item.id} id={agentEntryId(item)} agent={item.agent} source={item.source}
        topic={item.topic} title={item.title} summary={item.summary} state={item.state}
        time={fmtTime(item.occurred_at, lang)} />)}
    </div> : <Card className="divide-y divide-[var(--border-hairline)]">
      {items.map((item) => preview(item, !agent))}
    </Card>}
    {(page > 0 || result?.has_more) && <div className="flex justify-end gap-2">
      <Button size="sm" disabled={!page || loading} onClick={() => setPage((n) => n - 1)}>{t("上一页")}</Button>
      <Button size="sm" disabled={loading || failed || !result?.has_more} onClick={() => setPage((n) => n + 1)}>{t("下一页")}</Button>
    </div>}
  </div>;
}
