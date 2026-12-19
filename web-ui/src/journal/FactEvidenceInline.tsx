import { useEffect, useState } from "react";
import { ChevronDown, ChevronUp } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { SkeletonList } from "../components/Skeleton";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { useJournalNav } from "./JournalNavContext";
import { TurnReading } from "./TurnReading";
import { factHash, memoryTone, PROJECTS_HASH } from "./journalContent";
import { factTypeLabel, reportHints } from "./reportHints";

interface FactDetail {
  id: number;
  type: string;
  statement: string;
  display_statement?: string;
  state: string;
  event_at: string;
  due_at?: string;
  sensitivity?: string;
  entities: { id: number; name: string; kind: string }[];
  evidence_ids: number[];
}

interface EvidenceItem {
  material_id: number;
  source_type: string;
  source_client: string;
  occurred_at: string;
  received_at: string;
  sensitivity: string;
  body?: string;
  redacted?: boolean;
  snippets: { fact_id: number; snippet: string }[];
}

interface FactEditRow {
  id: number;
  at: string;
  actor: string;
  field: string;
  before: string | null;
  after: string | null;
  reason: string;
}

function extractHints(body?: string): { type: string; content: string }[] {
  const text = body?.trim() || "";
  const match = /(?:^|\n)\s*(\{\s*"turn"\s*:[\s\S]+)$/.exec(text);
  if (!match) return [];
  let reply: unknown;
  try {
    const parsed = JSON.parse(match[1]).turn;
    reply = ["compressed", "session"].includes(parsed.source) ? parsed.summary : parsed.reply;
  } catch {
    return [];
  }
  return reportHints(text.slice(0, match.index).trim(), reply) ?? [];
}

export function FactEvidenceInline({
  factId,
  label,
  compact = false,
  open: controlledOpen,
  hideToggle = false,
  shownBody,
  currentProjectId,
  showContextLink = false,
}: {
  factId: number;
  label?: string;
  compact?: boolean;
  open?: boolean;
  hideToggle?: boolean;
  shownBody?: string;
  currentProjectId?: string;
  showContextLink?: boolean;
}) {
  const { t, lang } = useI18n();
  const { drillTo } = useJournalNav();
  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const [attempt, setAttempt] = useState(0);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [fact, setFact] = useState<FactDetail | null>(null);
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [edits, setEdits] = useState<FactEditRow[]>([]);

  const requestKey = `${factId}:${attempt}`;

  useEffect(() => {
    if (!open || loadedKey === requestKey) return;
    const abort = new AbortController();
    setLoading(true);
    setFailed(false);

    void (async () => {
      try {
        const res = await apiGet<{ fact: FactDetail }>(`/api/admin/context/fact?fact_id=${factId}`, abort.signal);
        if (abort.signal.aborted) return;
        setFact(res.fact);
        const [evResults, editResult] = await Promise.all([
          Promise.allSettled(
            res.fact.evidence_ids.map((mid) =>
              apiGet<EvidenceItem>(`/api/admin/context/evidence?id=${mid}`, abort.signal),
            ),
          ),
          apiGet<{ edits: FactEditRow[] }>(`/api/admin/context/fact/edits?fact_id=${factId}`, abort.signal).catch(
            () => ({ edits: [] }),
          ),
        ]);
        if (abort.signal.aborted) return;
        setEvidence(
          evResults
            .filter((item): item is PromiseFulfilledResult<EvidenceItem> => item.status === "fulfilled")
            .map((item) => item.value),
        );
        if (res.fact.evidence_ids.length > 0 && evResults.every((item) => item.status === "rejected")) {
          setFailed(true);
        } else {
          setLoadedKey(requestKey);
        }
        setEdits(editResult.edits ?? []);
      } catch {
        if (!abort.signal.aborted) setFailed(true);
      } finally {
        if (!abort.signal.aborted) setLoading(false);
      }
    })();

    return () => abort.abort();
  }, [open, factId, requestKey, loadedKey]);

  const currentEntityId = currentProjectId?.startsWith("entity:") ? Number(currentProjectId.slice(7)) : null;
  const projectEntities = (fact?.entities ?? []).filter(
    (entity) => entity.kind === "project" && (currentEntityId === null || entity.id !== currentEntityId),
  );
  const sourceLabel = (sourceType: string) =>
    sourceType === "voice" ? t("录音来源") : sourceType === "agent" ? t("Agent 来源") : t("手记");
  const normalizedShownBody = shownBody?.trim() || "";

  return (
    <div className={compact ? "mt-1.5" : "mt-2"}>
      {!hideToggle && (
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setInternalOpen((v) => !v)}
          className="inline-flex cursor-pointer items-center gap-1 border-0 bg-transparent p-0 text-xs text-[var(--accent-fg)] hover:underline"
        >
          <span>{open ? t("收起依据与历史") : label ?? t("查看依据与历史")}</span>
          {open ? <ChevronUp className="h-3.5 w-3.5" aria-hidden="true" /> : <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />}
        </button>
      )}
      {open && (
        <div className="mt-2 space-y-2.5 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/35 p-3 text-sm">
          {loading && !fact ? (
            <SkeletonList count={1} />
          ) : failed && !fact ? (
            <Banner
              tone="warn"
              actions={
                <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
                  {t("重试")}
                </Button>
              }
            >
              {t("依据加载失败")}
            </Banner>
          ) : loading ? (
            <SkeletonList count={1} />
          ) : failed ? (
            <Banner
              tone="warn"
              actions={
                <Button size="sm" onClick={() => setAttempt((n) => n + 1)}>
                  {t("重试")}
                </Button>
              }
            >
              {t("依据加载失败")}
            </Banner>
          ) : evidence.length === 0 ? (
            <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无关联材料")}</p>
          ) : (
            <div className="space-y-2.5">
              {evidence.map((ev) => {
                const hints = extractHints(ev.body);
                const isSameBody = Boolean(normalizedShownBody && ev.body && ev.body.trim() === normalizedShownBody);
                const metaContent = (
                  <div className={isSameBody ? "space-y-2 text-xs text-[var(--text-muted)]" : "mt-2 space-y-2"}>
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                      <span>#{ev.material_id}</span>
                      <span>
                        {sourceLabel(ev.source_type)}
                        {ev.source_client ? ` · ${ev.source_client}` : ""}
                      </span>
                      <span>
                        {t("发生：")}
                        {fmtTime(ev.occurred_at, lang)}
                      </span>
                      <span>
                        {t("接收：")}
                        {fmtTime(ev.received_at, lang)}
                      </span>
                      {ev.sensitivity === "sensitive" && <Badge tone="warn">{t("敏感")}</Badge>}
                      {ev.redacted && <Badge tone="neutral">{t("部分依据已脱敏")}</Badge>}
                    </div>
                    {hints.length > 0 && (
                      <div className="space-y-1 text-[var(--text-primary)]">
                        {hints.map((hint, idx) => (
                          <div key={idx} className="flex items-start gap-2">
                            <span className="mt-0.5 shrink-0 rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[11px] font-medium leading-none text-[var(--text-muted)]">
                              {factTypeLabel(hint.type, t)}
                            </span>
                            <span className="min-w-0 flex-1">{hint.content}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {projectEntities.length > 0 && (
                      <div className="flex flex-wrap items-center gap-1.5">
                        {projectEntities.map((project) => (
                          <button
                            key={project.id}
                            type="button"
                            onClick={() => drillTo(`${PROJECTS_HASH}?${new URLSearchParams({ id: `entity:${project.id}` })}`)}
                            className="cursor-pointer border-0 bg-transparent p-0"
                          >
                            <Badge tone={memoryTone("project")} className="hover:underline">
                              {project.name}
                            </Badge>
                          </button>
                        ))}
                      </div>
                    )}
                    {edits.length > 0 && (
                      <div className="space-y-1">
                        <div className="font-medium text-[var(--text-primary)]">
                          {t("修改历史")}（{edits.length}）
                        </div>
                        <ul className="m-0 space-y-1 pl-4">
                          {edits.map((ed) => (
                            <li key={ed.id} className="break-words">
                              <span className="text-[var(--text-primary)]">{ed.actor}</span> · {fmtTime(ed.at, lang)} ·{" "}
                              <span>
                                {ed.field === "person_name"
                                  ? t("人物姓名")
                                  : ed.field === "statement"
                                    ? t("事实陈述")
                                    : ed.field === "due_at"
                                      ? t("截止时间")
                                      : ed.field}
                              </span>{" "}
                              · {ed.before ?? "∅"} → {ed.after ?? "∅"}
                              {ed.reason ? `（${ed.reason}）` : ""}
                            </li>
                          ))}
                        </ul>
                      </div>
                    )}
                    {showContextLink && (
                      <div>
                        <button
                          type="button"
                          onClick={() => drillTo(factHash(factId))}
                          className="cursor-pointer border-0 bg-transparent p-0 text-xs text-[var(--accent-fg)] hover:underline"
                        >
                          {t("在上下文页打开")}
                        </button>
                      </div>
                    )}
                  </div>
                );
                return (
                  <div
                    key={ev.material_id}
                    className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3"
                  >
                    {!isSameBody && (
                      ev.body ? (
                        <TurnReading body={ev.body} hideHints />
                      ) : ev.snippets.length > 0 ? (
                        <div className="space-y-1.5 text-sm leading-relaxed text-[var(--text-primary)]">
                          {ev.snippets.map((item, idx) => (
                            <blockquote
                              key={`${item.fact_id}-${idx}`}
                              className="m-0 border-l-2 border-[var(--border-hairline)] pl-3 whitespace-pre-wrap wrap-anywhere"
                            >
                              {item.snippet}
                            </blockquote>
                          ))}
                        </div>
                      ) : (
                        <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无关联材料")}</p>
                      )
                    )}
                    {isSameBody ? metaContent : (
                      <details className="border-t border-[var(--border-hairline)] pt-2 text-xs text-[var(--text-muted)]">
                        <summary className="cursor-pointer select-none font-medium text-[var(--accent-fg)] hover:underline">
                          {t("更多")}
                        </summary>
                        {metaContent}
                      </details>
                    )}
                  </div>
                );
              })}
            </div>
          )}
          {!failed && evidence.length === 0 && (edits.length > 0 || projectEntities.length > 0) && (
            <details className="border-t border-[var(--border-hairline)] pt-2 text-xs text-[var(--text-muted)]">
              <summary className="cursor-pointer select-none font-medium text-[var(--accent-fg)] hover:underline">
                {t("更多")}
              </summary>
              <div className="mt-2 space-y-2">
                {edits.length > 0 && (
                  <ul className="m-0 space-y-1 pl-4">
                    {edits.map((ed) => (
                      <li key={ed.id} className="break-words">
                        <span className="text-[var(--text-primary)]">{ed.actor}</span> · {fmtTime(ed.at, lang)} · {ed.before ?? "∅"} → {ed.after ?? "∅"}
                      </li>
                    ))}
                  </ul>
                )}
                {showContextLink && (
                  <button
                    type="button"
                    onClick={() => drillTo(factHash(factId))}
                    className="cursor-pointer border-0 bg-transparent p-0 text-xs text-[var(--accent-fg)] hover:underline"
                  >
                    {t("在上下文页打开")}
                  </button>
                )}
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
