import { Card } from "../components/Card";
import { useI18n } from "../i18n";

export function dialogueHash(agent: string, topic: string): string {
  return `#/journal/dialogues?${new URLSearchParams({ agent, topic })}`;
}

export function AgentSummary({ summary, state }: { summary?: string; state?: string }) {
  const { t } = useI18n();
  return <p className="m-0 max-w-[68ch] whitespace-pre-wrap break-words text-sm leading-relaxed">
    {summary || <span className="text-[var(--text-muted)]">
      {t(state === "failed" ? "摘要生成失败，等待重试" : state === "pending" ? "正在整理摘要" : "暂无整理后的摘要")}
    </span>}
  </p>;
}

export function AgentDialogueCard({ agent, source, topic, title, summary, state, time }: {
  agent: string; source: string; topic: string; title: string; summary?: string; state?: string; time?: string;
}) {
  const { t } = useI18n();
  return <Card title={<a href={dialogueHash(agent, topic)}
    className="break-words text-[var(--accent-fg)] hover:underline">
    {t("Agent 对话")} · {source} · {title || t("未命名会话")}
  </a>} subtitle={time}>
    <AgentSummary summary={summary} state={state} />
  </Card>;
}
