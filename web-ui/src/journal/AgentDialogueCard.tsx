import type { ReactNode } from "react";
import { Badge } from "../components/Badge";
import { HideMemoryButton } from "./MemoryVisibility";
import { memoryTone, PROJECTS_HASH } from "./journalContent";
import { Card } from "../components/Card";
import { useI18n } from "../i18n";
import { useJournalNav } from "./JournalNavContext";

export function dialogueHash(agent: string, topic: string, kind: "dialogue" | "scheduled" = "dialogue"): string {
  return `#/journal/${kind === "scheduled" ? "scheduled" : "dialogues"}?${new URLSearchParams({ agent, topic })}`;
}

export function AgentSummary({ summary, state }: { summary?: string; state?: string }) {
  const { t } = useI18n();
  return <p className="m-0 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed">
    {summary || <span className="text-[var(--text-muted)]">
      {t(state === "failed" ? "摘要生成失败，等待重试" : state === "pending" ? "正在整理摘要" : "暂无整理后的摘要")}
    </span>}
  </p>;
}

export function AgentDialogueCard({ id, agent, source, topic, title, summary, state, time, projects = [], kind = "dialogue", children }: {
  children?: ReactNode;
  id: string; agent: string; source: string; topic: string; title: string; summary?: string; state?: string; time?: string;
  projects?: { id: string; name: string }[];
  kind?: "dialogue" | "scheduled";
}) {
  const { t } = useI18n();
  const { drillHref } = useJournalNav();
  const isScheduled = kind === "scheduled";
  return <Card title={<span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1">
    {projects.map((project) => (
      <a key={project.id} href={drillHref(`${PROJECTS_HASH}?${new URLSearchParams({ id: project.id })}`)}
        className="inline-flex focus-visible:outline-2 focus-visible:outline-[var(--accent)]">
        <Badge tone={memoryTone("project")} className="hover:underline">{project.name}</Badge>
      </a>
    ))}
    <Badge tone={memoryTone(isScheduled ? "scheduled" : "dialogue")}>
      {t(isScheduled ? "定时任务" : "Agent 对话")}
    </Badge>
    <a
      href={drillHref(dialogueHash(agent, topic, kind))}
      className="wrap-anywhere font-semibold text-[var(--text-primary)] hover:text-[var(--accent-fg)] hover:underline"
    >
      {title || t(isScheduled ? "定时任务" : "未命名会话")}
    </a>
    <span className="text-xs font-medium text-[var(--text-muted)]">{source}</span>
  </span>} subtitle={time} actions={<HideMemoryButton id={id} label={title || source} />}>
    <AgentSummary summary={summary} state={state} />
    {children}
  </Card>;
}
