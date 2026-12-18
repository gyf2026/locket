import { useCallback, useEffect, useState } from "react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { LiveStatusState } from "../lib/useLiveStatus";

interface Failure {
  id: number;
  source: string;
  started_at: string;
  stage: "recognition" | "processing";
  available: boolean;
  retrying: boolean;
}

export function TranscriptionFailures({ live }: { live: LiveStatusState }) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const [items, setItems] = useState<Failure[]>([]);
  const [loading, setLoading] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [submitting, setSubmitting] = useState<number | null>(null);
  const pipeline = live.status?.pipeline;
  const count = pipeline?.retryable ?? 0;
  const failures = pipeline?.failed;

  const load = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    try {
      const response = await apiGet<{ items: Failure[] }>("/api/admin/transcription/failures", signal);
      if (!signal?.aborted) {
        setItems(response.items);
        setLoadFailed(false);
      }
    } catch {
      if (!signal?.aborted) setLoadFailed(true);
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!count) {
      setItems([]);
      return;
    }
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [count, failures, load]);

  async function retry(id: number) {
    setSubmitting(id);
    try {
      await apiPost("/api/admin/transcription/retry", { audio_id: id });
      await load();
      await live.refreshNow();
    } catch (error) {
      showError(error);
    } finally {
      setSubmitting(null);
    }
  }

  if (!count) return null;
  return (
    <section id="lk-transcription-failures" className="space-y-2">
      <p className="m-0 text-sm font-semibold">{t("{0} 段录音转写失败", count)}</p>
      {loadFailed ? (
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-xs text-[var(--bad-fg)]">{t("暂时无法读取转写失败记录。")}</span>
          <Button size="sm" disabled={loading} onClick={() => void load()}>{t("重新加载")}</Button>
        </div>
      ) : loading && !items.length ? (
        <p className="m-0 text-xs text-[var(--text-muted)]">{t("加载中…")}</p>
      ) : !items.length ? null : (
        <ul className="m-0 list-none space-y-1.5 p-0">
          {items.map((item) => (
            <li key={item.id} className="flex flex-wrap items-center justify-between gap-2 text-sm">
              <span>
                {item.source} · {fmtTime(item.started_at, lang)} · {t(
                  !item.available ? "录音原件已缺失" : item.stage === "recognition" ? "语音识别失败" : "转写结果保存失败",
                )}
              </span>
              <Button size="sm" disabled={!item.available || submitting !== null || item.retrying || pipeline?.alive === false}
                onClick={() => void retry(item.id)}>
                {t(item.retrying ? "已加入转写队列" : "重新转写")}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
