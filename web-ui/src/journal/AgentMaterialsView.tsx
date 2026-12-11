import { useEffect, useState } from "react";
import { Bot } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { AGENT_MATERIALS_PATH, factHash, type AgentMaterial, type JournalPage, type OpenMemory } from "./journalContent";

const PAGE_SIZE = 30;

export function AgentMaterialCard({ item, onOpenMemory }: { item: AgentMaterial; onOpenMemory?: OpenMemory }) {
  const { t, lang } = useI18n();
  return (
    <Card title={item.title || item.source || t("Agent 上报")}
      subtitle={[fmtTime(item.occurred_at, lang), item.title ? item.source : ""].filter(Boolean).join(" · ")}
      actions={item.state === "failed" || item.state === "pending"
        ? <Badge tone={item.state === "failed" ? "bad" : "warn"}>{t(item.state === "failed" ? "整理失败" : "待整理")}</Badge>
        : undefined}>
      <p className="m-0 whitespace-pre-wrap break-words text-sm leading-relaxed">{item.body}</p>
      {(item.fact_ids.length > 0 || (item.id.startsWith("m:") && onOpenMemory)) && (
        <div className="mt-3 flex flex-wrap gap-2">
          {item.fact_ids.map((id) => <Button size="sm" key={id} onClick={() => navigateTo(factHash(id))}>{t("事实 #{0}", id)}</Button>)}
          {item.id.startsWith("m:") && onOpenMemory &&
            <Button size="sm" onClick={() => void onOpenMemory(item.id)}>{t("查看原记录")}</Button>}
        </div>
      )}
    </Card>
  );
}

export function AgentMaterialsView({ refreshSignal, onOpenMemory }: { refreshSignal: number; onOpenMemory: OpenMemory }) {
  const { t } = useI18n();
  const active = useViewActive();
  const [page, setPage] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const [result, setResult] = useState<JournalPage<AgentMaterial> | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setLoading(true);
    setFailed(false);
    apiGet<JournalPage<AgentMaterial>>(`${AGENT_MATERIALS_PATH}?limit=${PAGE_SIZE}&offset=${page * PAGE_SIZE}`, controller.signal)
      .then((res) => { if (!controller.signal.aborted) setResult(res); })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [active, page, refreshSignal, attempt]);

  return (
    <div className="space-y-4">
      <header className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] pb-4">
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("Agent 来源")}</h1>
        <Button size="sm" variant="ghost" onClick={() => navigateTo("#/console/agents")}>{t("管理 Agent 接入")}</Button>
      </header>
      {loading ? <SkeletonList /> : failed ? <Banner tone="bad"
        actions={<Button size="sm" onClick={() => setAttempt((n) => n + 1)}>{t("重试")}</Button>}>
        {t("Agent 记录加载失败。")}
      </Banner> : result?.items.length ? (
        <div className="space-y-3">
          {result.items.map((item) => <AgentMaterialCard key={item.id} item={item} onOpenMemory={onOpenMemory} />)}
        </div>
      ) : <EmptyState title={t("暂无 Agent 记录")} icon={<Bot className="h-5 w-5" aria-hidden="true" />} />}
      {(page > 0 || result?.has_more) && <div className="flex justify-between">
        <Button size="sm" disabled={!page || loading} onClick={() => setPage((n) => n - 1)}>{t("上一页")}</Button>
        <Button size="sm" disabled={loading || failed || !result?.has_more} onClick={() => setPage((n) => n + 1)}>{t("下一页")}</Button>
      </div>}
    </div>
  );
}
