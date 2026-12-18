import { factTypeLabel, reportHints } from "./reportHints";
import { useI18n } from "../i18n";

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
      <div key={index}><b>{factTypeLabel(type, t)}</b>　{content}</div>
    ));
  };
  const match = /(?:^|\n)\s*(\{\s*"turn"\s*:[\s\S]+)$/.exec(text);
  const style = "space-y-2 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed";
  if (match) {
    try {
      const { source, user, reply, summary: digest, trigger } = JSON.parse(match[1]).turn;
      const scheduled = trigger === "scheduled";
      const history = ["compressed", "session"].includes(source);
      const message = history ? digest : user;
      if (typeof message === "string" && ["original","structured","compressed","session"].includes(source)) {
        return <div className={style}>
          {scheduled && <strong>{en ? "Scheduled task" : "定时任务"}</strong>}
          <div><b>{history ? (en ? "Historical summary" : "历史摘要") : scheduled ? (en ? "Task" : "任务")
            : source === "original" ? (en ? "Me" : "我") : (en ? "My request (summary)" : "我的要求（整理）")}</b>　{message}</div>
          {!history && <div><b>{scheduled ? (en ? "Result" : "执行结果") : (en ? "Agent (reply summary)" : "Agent（回复摘要）")}</b>　{typeof reply === "string" && reply || (en ? "No reply recorded" : "未记录回复")}</div>}
          {!hideHints && details(text.slice(0, match.index).trim(), history ? message : reply)}
        </div>;
      }
    } catch { /* malformed historical material */ }
  }
  return <div className={style}>{summary && <b>{en ? "Summary" : "摘要"}　</b>}{details(fallback)}</div>;
}
