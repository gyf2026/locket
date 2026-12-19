import type { ReactNode } from "react";
import { factTypeLabel, reportHints } from "./reportHints";
import { useI18n } from "../i18n";

function RoleRow({ label, badge, tone = "neutral", children }: {
  label: string;
  badge?: string;
  tone?: "me" | "neutral" | "scheduled";
  children: ReactNode;
}) {
  const pillClass = tone === "me"
    ? "bg-[var(--accent-soft,rgba(26,115,82,0.1))] text-[var(--accent-fg)]"
    : tone === "scheduled"
      ? "bg-[var(--bg-secondary)] text-[var(--text-primary)]"
      : "bg-[var(--bg-secondary)]/80 text-[var(--text-muted)]";
  return (
    <div className="flex items-start gap-2.5">
      <div className="mt-0.5 flex w-14 shrink-0 flex-col items-start gap-0.5">
        <span className={`inline-flex rounded px-1.5 py-0.5 text-[11px] font-medium leading-none ${pillClass}`}>
          {label}
        </span>
        {badge && (
          <span className="px-1 text-[10px] leading-tight text-[var(--text-muted)]/80">{badge}</span>
        )}
      </div>
      <div className="min-w-0 flex-1 whitespace-pre-wrap wrap-anywhere">{children}</div>
    </div>
  );
}

export function TurnReading({ body, summary, hideHints = false }: { body?: string; summary?: string; hideHints?: boolean }) {
  const { lang, t } = useI18n();
  const en = lang === "en";
  const text = body?.trim() || "";
  const fallback = (summary || text).trim();
  const safe = (s: string) => /^[{\[]/.test(s) || /"turn"\s*:/.test(s)
    ? (en ? "Unable to read this entry" : "暂无法解析") : s;
  const details = (value: string, reply?: string) => {
    if (!value) return null;
    const hints = reportHints(value, reply);
    if (!hints) return safe(value);
    return hints.map(({ type, content }, index) => (
      <div key={index} className="flex items-start gap-2.5">
        <span className="mt-0.5 inline-flex w-14 shrink-0 justify-center rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[11px] font-medium leading-none text-[var(--text-muted)]">
          {factTypeLabel(type, t)}
        </span>
        <span className="min-w-0 flex-1">{content}</span>
      </div>
    ));
  };
  const match = /(?:^|\n)\s*(\{\s*"turn"\s*:[\s\S]+)$/.exec(text);
  const style = "space-y-2 text-sm leading-relaxed";
  if (match) {
    try {
      const { source, user, reply, summary: digest, trigger } = JSON.parse(match[1]).turn;
      const scheduled = trigger === "scheduled";
      const history = ["compressed", "session"].includes(source);
      const message = history ? digest : user;
      if (typeof message === "string" && ["original", "structured", "compressed", "session"].includes(source)) {
        return <div className={style}>
          {scheduled && (
            <div className="inline-flex rounded-full border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-muted)]">
              {t("定时任务")}
            </div>
          )}
          <RoleRow
            label={history ? t("摘要") : scheduled ? (en ? "Task" : "任务") : (en ? "Me" : "我")}
            badge={!history && !scheduled && source !== "original" ? t("整理") : undefined}
            tone={scheduled ? "scheduled" : history ? "neutral" : "me"}
          >
            {message}
          </RoleRow>
          {!history && (
            <RoleRow
              label={scheduled ? (en ? "Result" : "结果") : "Agent"}
              badge={scheduled ? undefined : t("摘要")}
              tone="neutral"
            >
              {typeof reply === "string" && reply || (en ? "No reply recorded" : "未记录回复")}
            </RoleRow>
          )}
          {!hideHints && details(text.slice(0, match.index).trim(), history ? message : reply)}
        </div>;
      }
    } catch { /* malformed historical material */ }
  }
  return <div className={style}>
    {summary ? (
      <RoleRow label={t("摘要")} tone="neutral">{details(fallback)}</RoleRow>
    ) : (
      <div className="whitespace-pre-wrap wrap-anywhere">{details(fallback)}</div>
    )}
  </div>;
}
