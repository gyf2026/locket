import type { ReactNode } from "react";
import { Badge } from "../components/Badge";
import { HideMemoryButton } from "./MemoryVisibility";
import { memoryTone } from "./journalContent";
import { Card } from "../components/Card";
import { useI18n } from "../i18n";
import { useJournalNav } from "./JournalNavContext";

export function dialogueHash(agent: string, topic: string): string {
  return `#/journal/dialogues?${new URLSearchParams({ agent, topic })}`;
}

export function AgentSummary({ summary, state }: { summary?: string; state?: string }) {
  const { t } = useI18n();
  return <p className="m-0 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed">
    {summary || <span className="text-[var(--text-muted)]">
      {t(state === "failed" ? "摘要生成失败，等待重试" : state === "pending" ? "正在整理摘要" : "暂无整理后的摘要")}
    </span>}
  </p>;
}

export function AgentDialogueCard({ id, agent, source, topic, title, summary, state, time, children }: {
  children?: ReactNode;
  id: string; agent: string; source: string; topic: string; title: string; summary?: string; state?: string; time?: string;
}) {
  const { t } = useI18n();
  const { drillHref } = useJournalNav();
  return <Card title={<a href={drillHref(dialogueHash(agent, topic))}
    className="wrap-anywhere text-[var(--accent-fg)] hover:underline">
    <Badge tone={memoryTone("dialogue")}>{t("Agent 对话")}</Badge> · {source} · {title || t("未命名会话")}
  </a>} subtitle={time} actions={<HideMemoryButton id={id} label={title || source} />}>
    <AgentSummary summary={summary} state={state} />
    {children}
  </Card>;
}
