import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { createSerialQueue, type SerialQueue } from "../lib/asyncQueue";
import { HIDDEN_PATH } from "./journalContent";

interface HiddenEntries {
  ids: string[];
  related_ids?: string[];
  labels?: Record<string, string>;
}

interface VisibilityState {
  entries: HiddenEntries | null;
  failed: boolean;
  pending: boolean;
  isPending: (id: string) => boolean;
  isHidden: (id: string) => boolean;
  save: (id: string, hidden: boolean, label?: string) => Promise<void>;
  retry: () => void;
}

const VisibilityContext = createContext<VisibilityState | null>(null);

export function MemoryVisibilityProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [entries, setEntries] = useState<HiddenEntries | null>(null);
  const [failed, setFailed] = useState(false);
  const [pendingIds, setPendingIds] = useState<Set<string>>(() => new Set());
  const [attempt, setAttempt] = useState(0);
  const inFlightIds = useRef<Set<string>>(new Set());
  const writeQueueRef = useRef<SerialQueue | null>(null);
  if (!writeQueueRef.current) writeQueueRef.current = createSerialQueue();
  const entriesRef = useRef<HiddenEntries | null>(null);
  entriesRef.current = entries;
  const latest = useRef(0);

  useEffect(() => {
    if (!enabled) return;
    const abort = new AbortController();
    const request = ++latest.current;
    setFailed(false);
    void apiGet<HiddenEntries>(HIDDEN_PATH, abort.signal).then((result) => {
      if (!abort.signal.aborted && request === latest.current) setEntries(result);
    }).catch(() => {
      if (!abort.signal.aborted && request === latest.current) setFailed(true);
    });
    return () => abort.abort();
  }, [enabled, attempt]);

  const save = useCallback(async (id: string, hidden: boolean, label?: string) => {
    if (!entriesRef.current || inFlightIds.current.has(id)) return;
    inFlightIds.current.add(id);
    setPendingIds((prev) => {
      const next = new Set(prev);
      next.add(id);
      return next;
    });
    ++latest.current;
    try {
      await writeQueueRef.current!.enqueue(async () => {
        const result = await apiPost<HiddenEntries>(HIDDEN_PATH, { id, hidden, label: label?.slice(0, 240) });
        ++latest.current;
        setEntries(result);
        if (hidden) {
          toast(t("已隐藏该条记忆"), false, {
            label: t("撤销"),
            onClick: () => void save(id, false),
          });
        }
      });
    } catch (err) {
      showError(err);
    } finally {
      inFlightIds.current.delete(id);
      setPendingIds((prev) => {
        if (!prev.has(id)) return prev;
        const next = new Set(prev);
        next.delete(id);
        return next;
      });
    }
  }, [showError, t, toast]);

  const ids = useMemo(
    () => new Set([...(entries?.ids ?? []), ...(entries?.related_ids ?? [])]),
    [entries],
  );
  const isHidden = useCallback((id: string) => ids.has(id), [ids]);
  const isPending = useCallback((id: string) => pendingIds.has(id), [pendingIds]);
  const retry = useCallback(() => setAttempt((n) => n + 1), []);
  const pending = pendingIds.size > 0;

  const value = useMemo<VisibilityState>(
    () => ({ entries, failed, pending, isPending, isHidden, save, retry }),
    [entries, failed, pending, isPending, isHidden, save, retry],
  );

  return <VisibilityContext.Provider value={value}>{children}</VisibilityContext.Provider>;
}

export function useMemoryVisibility() {
  const state = useContext(VisibilityContext);
  if (!state) throw new Error("Missing MemoryVisibilityProvider");
  return state;
}

export function HideMemoryButton({ id, label }: { id: string; label: string }) {
  const { t } = useI18n();
  const { entries, isPending, isHidden, save } = useMemoryVisibility();
  const hidden = isHidden(id);
  const Icon = hidden ? Eye : EyeOff;
  return <button type="button" className="lk-pill lk-hide-action shrink-0 cursor-pointer hover:border-[var(--accent)] disabled:cursor-default disabled:opacity-60"
    disabled={!entries || isPending(id)} onClick={() => void save(id, !hidden, hidden ? undefined : label)}>
    <Icon className="h-3 w-3" aria-hidden="true" />{t(hidden ? "恢复记忆" : "隐藏")}
  </button>;
}

export function HiddenMemoriesButton() {
  const { t } = useI18n();
  const { entries, failed, isPending, save, retry } = useMemoryVisibility();
  const [open, setOpen] = useState(false);
  const hiddenCount = entries?.ids.length ?? 0;
  return <>
    <Button
      size="sm"
      variant="ghost"
      className="min-h-8 min-w-8"
      aria-label={t("已隐藏的记忆")}
      title={t("已隐藏的记忆")}
      onClick={() => setOpen(true)}
    >
      <EyeOff className="h-4 w-4" aria-hidden="true" />
      <span className={hiddenCount === 0 ? "hidden xl:inline" : ""}>{t("已隐藏")}</span>
      {hiddenCount > 0 && <Badge tone="neutral">{hiddenCount}</Badge>}
    </Button>
    <Modal open={open} onClose={() => setOpen(false)} title={t("已隐藏的记忆")} maxWidthClass="max-w-2xl">
      {failed ? <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">{t("无法读取隐藏的记忆")}</p>
        <Button size="sm" onClick={retry}>{t("重试")}</Button>
      </div> : !entries?.ids.length ? <p className="text-sm text-[var(--text-muted)]">
        {t(entries ? "暂无隐藏的记忆。被你隐藏的内容会出现在这里，可以随时恢复。" : "读取中…")}
      </p> : <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
        {entries.ids.map((id) => <li className="flex items-start justify-between gap-3 py-2" key={id}>
          <span className="min-w-0 wrap-anywhere text-sm">{entries.labels && Object.hasOwn(entries.labels, id) ? entries.labels[id] : t("记忆 {0}", id)}</span>
          <Button size="sm" className="shrink-0" disabled={isPending(id)} onClick={() => void save(id, false)}>{t("恢复记忆")}</Button>
        </li>)}
      </ul>}
    </Modal>
  </>;
}
