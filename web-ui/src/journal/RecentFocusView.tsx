import { useCallback, useEffect, useState } from "react";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { MemoryItem } from "../lib/types";
import { useToast } from "../components/Toast";
import type { InspectorTab } from "./MemoryInspectorDrawer";

interface RecentFocus {
  updated: string | null;
  window_days: number;
  items: Array<{
    project: string;
    summary: string;
    occurred_at: string;
    source: string;
    report_id: number;
    memory_id: string | null;
  }>;
}

interface RecentFocusViewProps {
  refreshSignal: number;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
}

export function RecentFocusView({ refreshSignal, onInspect }: RecentFocusViewProps) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const [data, setData] = useState<RecentFocus | null>(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(true);

  const load = useCallback(async (signal?: AbortSignal) => {
    setBusy(true);
    try {
      const next = await apiGet<RecentFocus>("/api/admin/journal/recent-focus", signal ? AbortSignal.any([signal, AbortSignal.timeout(8000)]) : AbortSignal.timeout(8000));
      if (signal?.aborted) return;
      setData(next);
      setFailed(false);
    } catch {
      if (!signal?.aborted) setFailed(true);
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [load, refreshSignal]);

  async function inspect(id: string) {
    try {
      const response = await apiGet<{ items: MemoryItem[] }>(
        "/api/admin/items?" + new URLSearchParams({ ids: id }), AbortSignal.timeout(8000),
      );
      if (response.items[0]) onInspect(response.items[0], "correct");
    } catch (error) {
      showError(error);
    }
  }

  return (
    <Card title={t("近期关注")} actions={
      <Button size="sm" disabled={busy} onClick={() => void load()}>{t(failed ? "重试" : "刷新")}</Button>
    }>
      {failed && <p role="alert" className="text-sm text-[var(--bad-fg)]">{t("无法读取近期关注。")}</p>}
      {data?.updated && (
        <p className="m-0 mb-4 text-xs text-[var(--text-muted)]">{t("最后更新：{0}", fmtTime(data.updated, lang))}</p>
      )}
      {busy && !data && <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>}
      {!busy && !failed && !data?.items.length && (
        <p className="m-0 text-sm text-[var(--text-muted)]">{t("暂无近期关注。Locket 会从最近的项目进展中整理。")}</p>
      )}
      {data && data.items.length > 0 && (
        <ul className="m-0 list-none space-y-3 p-0">
          {data.items.map((item) => (
            <li key={item.report_id} className="rounded-lg border border-[var(--border-hairline)] p-4">
              <h3 className="m-0 text-sm font-semibold">{item.project}</h3>
              <p className="my-2 whitespace-pre-wrap text-sm">{item.summary}</p>
              <footer className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
                <span>{fmtTime(item.occurred_at, lang)} · {item.source}</span>
                {item.memory_id && (
                  <Button size="sm" variant="ghost" onClick={() => void inspect(item.memory_id!)}>{t("查看依据")}</Button>
                )}
              </footer>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
