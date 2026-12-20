import { useEffect, useState } from "react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { useViewActive } from "../components/KeepAlive";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";

interface MaterialStatus {
  pending: number;
  failed: number;
  ignored: number;
  offset?: number;
  failed_samples?: Array<{
    id: number;
    source_client: string;
    occurred_at: string;
    error: string;
    retry_at?: string;
    preview: string;
  }>;
}

export function MaterialFailures({ context = false, ignored = false, refreshSignal = 0 }: {
  context?: boolean; ignored?: boolean; refreshSignal?: number;
}) {
  const { t } = useI18n();
  const active = useViewActive();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const [expanded, setExpanded] = useState(false);
  const [offset, setOffset] = useState(0);
  const [status, setStatus] = useState<MaterialStatus>();
  const [selectedIds, setSelectedIds] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [pageLoading, setPageLoading] = useState(false);
  const [error, setError] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    setSelectedIds([]);
  }, [expanded, ignored, offset, refresh]);

  useEffect(() => {
    if (!active || busy) return;
    const controller = new AbortController();
    let timer: number | undefined;
    const load = async () => {
      if (expanded) setPageLoading(true);
      const query = expanded ? `ignored=${ignored ? 1 : 0}&offset=${offset}` : "counts=1";
      try {
        const data = await apiGet<MaterialStatus>("/api/admin/context/materials/status?" + query, controller.signal);
        if (controller.signal.aborted) return;
        setStatus(data);
        setError(false);
        if (!(ignored ? data.ignored : data.failed)) {
          setExpanded(false);
          setOffset(0);
          setSelectedIds([]);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        if (!controller.signal.aborted) {
          setPageLoading(false);
          timer = window.setTimeout(load, 60_000);
        }
      }
    };
    void load();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [active, busy, expanded, ignored, offset, refresh, refreshSignal]);

  async function act(action: "ignore" | "restore" | "retry" | "retry_selected", id?: number) {
    if (action === "retry" && id === undefined && !await confirm({
      title: t("重试全部未忽略的失败材料？"),
      message: t("包含其他页面的失败材料，已忽略的记录不会重试。"),
      confirmLabel: t("重试失败材料"),
    })) return;
    setBusy(true);
    try {
      if (action === "retry_selected") {
        if (!selectedIds.length) return;
        const result = await apiPost<{ retried: number }>("/api/admin/context/retry_failed", { ids: selectedIds });
        toast(t("已重置 {0} 条失败材料为待整理", result.retried));
        setSelectedIds([]);
      } else if (action === "retry") {
        const result = await apiPost<{ retried: number }>("/api/admin/context/retry_failed", id ? { id } : {});
        toast(t("已重置 {0} 条失败材料为待整理", result.retried));
        setSelectedIds([]);
      } else {
        const result = await apiPost<{ changed: boolean }>("/api/admin/context/materials/" + action, { id });
        toast(!result.changed ? t("记录状态已变化，已刷新列表。")
          : ignored ? t("已恢复提醒，尚未重试。") : t("已忽略，原始记录已保留。"));
      }
      setStatus(previous => previous && ({ ...previous, failed_samples: undefined }));
      setRefresh(n => n + 1);
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  }

  if (error && (expanded || ignored || context)) return <Banner tone="warn" actions={
    <Button size="sm" onClick={() => setRefresh(n => n + 1)}>{t("重试")}</Button>
  }>{t("无法加载整理失败记录")}</Banner>;
  if (!status) return null;
  const count = ignored ? status.ignored : status.failed;
  const start = status.offset ?? 0;
  const rows = status.failed_samples;
  const pageIds = rows ? rows.map((r) => r.id) : [];
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selectedIds.includes(id));

  const toggleSelect = (id: number) => {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
  };

  const toggleSelectPage = () => {
    if (allPageSelected) {
      setSelectedIds((prev) => prev.filter((id) => !pageIds.includes(id)));
    } else {
      setSelectedIds((prev) => Array.from(new Set([...prev, ...pageIds])));
    }
  };

  return <>
    {context && status.pending > 0 && <p className="text-sm">{t("待整理 {0}", status.pending)}</p>}
    {count > 0 && <section className="space-y-2">
      <Banner tone={ignored ? "info" : "warn"} actions={
        <div className="flex flex-wrap items-center gap-2">
          {!ignored && (
            <Button size="sm" variant="primary" disabled={busy} onClick={() => void act("retry")}>
              {t("批量重试全部")}
            </Button>
          )}
          <Button size="sm" aria-expanded={expanded} onClick={() => { setExpanded(!expanded); setOffset(0); }}>
            {expanded ? t("收起") : t("查看并处理")}
          </Button>
        </div>
      }>
        {ignored ? t("已忽略的整理失败记录（{0}）", count) : t("{0} 条材料整理失败，原始记录已保留。", count)}
      </Banner>
      {expanded && <div className="lk-anim-rise rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-elevated)] px-4 py-3 text-sm">
        {!ignored && <p className="text-xs text-[var(--text-muted)]">
          {t("忽略后保留原始记录，停止自动重试，也不会被批量重试。可在「整理设置」恢复提醒。")}
        </p>}
        {!ignored && rows && rows.length > 0 && (
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-hairline)] py-2 text-xs">
            <label className="flex cursor-pointer items-center gap-2 text-[var(--text-muted)]">
              <input
                type="checkbox"
                checked={allPageSelected}
                disabled={busy}
                onChange={toggleSelectPage}
              />
              <span>{t("全选本页")}</span>
              {selectedIds.length > 0 && (
                <span className="text-[var(--text-primary)]">{t("已选 {0} 条", selectedIds.length)}</span>
              )}
            </label>
            <div className="flex flex-wrap items-center gap-2">
              {selectedIds.length > 0 && (
                <Button size="sm" disabled={busy} onClick={() => void act("retry_selected")}>
                  {t("重试已选（{0}）", selectedIds.length)}
                </Button>
              )}
              {count > 1 && (
                <Button size="sm" variant="primary" disabled={busy} onClick={() => void act("retry")}>
                  {t("批量重试全部（{0}）", count)}
                </Button>
              )}
            </div>
          </div>
        )}
        {!rows && <p role="status">{t("读取中…")}</p>}
        {rows?.map(sample => <div key={sample.id} className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] py-3 last:border-b-0">
          {!ignored && (
            <input
              type="checkbox"
              aria-label={t("选择材料 #{0}", sample.id)}
              checked={selectedIds.includes(sample.id)}
              disabled={busy}
              onChange={() => toggleSelect(sample.id)}
            />
          )}
          <div className="min-w-0 flex-1 basis-60 break-words">
            <p>#{sample.id} · {sample.source_client || t("未知设备")} · {new Date(sample.occurred_at).toLocaleString()}</p>
            <p>{sample.preview}</p>
            <p className="text-xs text-[var(--bad-fg)]">{sample.error}</p>
            {sample.retry_at && <p>{t("预计自动重试时间：{0}", new Date(sample.retry_at).toLocaleString())}</p>}
          </div>
          <div className="flex gap-2">
            {ignored ? <Button size="sm" disabled={busy} onClick={() => void act("restore", sample.id)}>{t("恢复提醒")}</Button> : <>
              <Button size="sm" disabled={busy} onClick={() => void act("ignore", sample.id)}>{t("忽略")}</Button>
              <Button size="sm" disabled={busy} onClick={() => void act("retry", sample.id)}>{t("重试")}</Button>
            </>}
          </div>
        </div>)}
        {rows && <div className="mt-2 flex flex-wrap justify-end gap-2">
          {count > 10 && <>
            <Button size="sm" disabled={busy || pageLoading || !start} onClick={() => setOffset(Math.max(0, start - 10))}>{t("上一页")}</Button>
            <Button size="sm" disabled={busy || pageLoading || start + rows.length >= count} onClick={() => setOffset(start + 10)}>{t("下一页")}</Button>
          </>}
        </div>}
      </div>}
    </section>}
  </>;
}
