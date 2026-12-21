import { useState } from "react";
import { PenLine } from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { MemoryItem, PropagationInfo } from "../lib/types";
import { PropagationBar } from "./PropagationBar";

export function TranscriptReading({ segment }: { segment: MemoryItem }) {
  const { t } = useI18n();
  const { showError } = useToast();
  const [saved, setSaved] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [propagation, setPropagation] = useState<PropagationInfo | null>(null);
  const reading = saved ?? segment.text;
  const original = segment.original_text ?? segment.text;
  const segNum = Number(segment.id.slice(2));

  async function save() {
    if (!draft?.trim()) return;
    setSaving(true);
    try {
      const res = await apiPost<{ reading: string; propagation?: PropagationInfo }>("/api/admin/context/review/transcript", {
        segment_id: segNum,
        action: "edit",
        expected: reading,
        reading: draft,
      });
      setSaved(res.reading);
      setDraft(null);
      setPropagation(res.propagation ?? null);
    } catch (err) {
      showError(err);
    } finally {
      setSaving(false);
    }
  }

  return <div className="space-y-1.5">
    {draft === null ? <div className="group flex items-start gap-2">
      <p className="m-0 min-w-0 flex-1 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed">{reading}</p>
      <Button size="sm" variant="ghost" title={t("校对转写")} aria-label={t("校对转写")}
        className="shrink-0 transition-opacity [@media(hover:hover)]:opacity-0 [@media(hover:hover)]:group-hover:opacity-100 [@media(hover:hover)]:focus-visible:opacity-100"
        onClick={() => setDraft(reading)}>
        <PenLine className="h-4 w-4" aria-hidden="true" />
      </Button>
    </div> : <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <textarea
        autoFocus
        rows={3}
        className="lk-input w-full text-sm leading-relaxed"
        aria-label={t("校对转写")}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.stopPropagation();
            setDraft(null);
          } else if ((event.metaKey || event.ctrlKey) && event.key === "Enter") {
            event.preventDefault();
            void save();
          }
        }}
      />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="primary" type="submit" disabled={saving || !draft.trim() || draft.trim() === reading}>{t("保存")}</Button>
        <Button size="sm" onClick={() => setDraft(null)} disabled={saving}>{t("取消")}</Button>
      </div>
    </form>}
    <PropagationBar compact info={propagation} excludeSegmentId={segNum} onDismiss={() => setPropagation(null)} />
    {original !== reading && <details className="text-xs text-[var(--text-muted)]">
      <summary className="cursor-pointer">{t("查看原始转写")}</summary>
      <p className="mt-1 whitespace-pre-wrap break-words">{original}</p>
    </details>}
  </div>;
}
