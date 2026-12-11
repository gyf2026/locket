import { useState } from "react";
import { PenLine } from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import type { MemoryItem } from "../lib/types";

export function TranscriptReading({ segment }: { segment: MemoryItem }) {
  const { t } = useI18n();
  const { showError } = useToast();
  const [saved, setSaved] = useState<string | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const reading = saved ?? segment.text;
  const original = segment.original_text ?? segment.text;

  async function save() {
    if (!draft?.trim()) return;
    setSaving(true);
    try {
      const res = await apiPost<{ reading: string }>("/api/admin/context/review/transcript", {
        segment_id: Number(segment.id.slice(2)),
        action: "edit",
        expected: reading,
        reading: draft,
      });
      setSaved(res.reading);
      setDraft(null);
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
        className="shrink-0 md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100"
        onClick={() => setDraft(reading)}>
        <PenLine className="h-4 w-4" aria-hidden="true" />
      </Button>
    </div> : <form className="space-y-2" onSubmit={(event) => { event.preventDefault(); void save(); }}>
      <textarea autoFocus rows={3} className="lk-input w-full" aria-label={t("校对转写")}
        value={draft} onChange={(event) => setDraft(event.target.value)} />
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="primary" type="submit" disabled={saving || !draft.trim() || draft.trim() === reading}>{t("保存")}</Button>
        <Button size="sm" onClick={() => setDraft(null)} disabled={saving}>{t("取消")}</Button>
      </div>
    </form>}
    {original !== reading && <details className="text-xs text-[var(--text-muted)]">
      <summary className="cursor-pointer">{t("查看原始转写")}</summary>
      <p className="mt-1 whitespace-pre-wrap break-words">{original}</p>
    </details>}
  </div>;
}
