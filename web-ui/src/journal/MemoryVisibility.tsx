import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { Eye, EyeOff } from "lucide-react";
import { Button } from "../components/Button";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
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
  isHidden: (id: string) => boolean;
  save: (id: string, hidden: boolean, label?: string) => Promise<void>;
  retry: () => void;
}

const VisibilityContext = createContext<VisibilityState | null>(null);

export function MemoryVisibilityProvider({ enabled, children }: { enabled: boolean; children: ReactNode }) {
  const { showError } = useToast();
  const [entries, setEntries] = useState<HiddenEntries | null>(null);
  const [failed, setFailed] = useState(false);
  const [pending, setPending] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const inFlight = useRef(false);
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

  async function save(id: string, hidden: boolean, label?: string) {
    if (!entries || inFlight.current) return;
    inFlight.current = true;
    setPending(true);
    ++latest.current;
    try {
      const result = await apiPost<HiddenEntries>(HIDDEN_PATH, { id, hidden, label: label?.slice(0, 240) });
      ++latest.current;
      setEntries(result);
    } catch (err) {
      showError(err);
    } finally {
      inFlight.current = false;
      setPending(false);
    }
  }

  const ids = new Set([...(entries?.ids ?? []), ...(entries?.related_ids ?? [])]);
  return <VisibilityContext.Provider value={{
    entries, failed, pending, isHidden: (id) => ids.has(id), save, retry: () => setAttempt((n) => n + 1),
  }}>{children}</VisibilityContext.Provider>;
}

export function useMemoryVisibility() {
  const state = useContext(VisibilityContext);
  if (!state) throw new Error("Missing MemoryVisibilityProvider");
  return state;
}

export function HideMemoryButton({ id, label }: { id: string; label: string }) {
  const { t } = useI18n();
  const { entries, pending, isHidden, save } = useMemoryVisibility();
  const hidden = isHidden(id);
  const Icon = hidden ? Eye : EyeOff;
  return <button type="button" className="lk-pill shrink-0 cursor-pointer hover:border-[var(--accent)] disabled:cursor-default disabled:opacity-60"
    disabled={!entries || pending} onClick={() => void save(id, !hidden, hidden ? undefined : label)}>
    <Icon className="h-3 w-3" aria-hidden="true" />{t(hidden ? "恢复记忆" : "隐藏")}
  </button>;
}

export function HiddenMemoriesButton() {
  const { t } = useI18n();
  const { entries, failed, pending, save, retry } = useMemoryVisibility();
  const [open, setOpen] = useState(false);
  return <>
    <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
      <EyeOff className="h-4 w-4" aria-hidden="true" />{t("已隐藏")}
    </Button>
    <Modal open={open} onClose={() => setOpen(false)} title={t("已隐藏的记忆")} maxWidthClass="max-w-2xl">
      {failed ? <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">{t("无法读取隐藏的记忆")}</p>
        <Button size="sm" onClick={retry}>{t("重试")}</Button>
      </div> : !entries?.ids.length ? <p className="text-sm text-[var(--text-muted)]">
        {t(entries ? "暂无隐藏的记忆" : "读取中…")}
      </p> : <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
        {entries.ids.map((id) => <li className="flex items-start justify-between gap-3 py-2" key={id}>
          <span className="min-w-0 wrap-anywhere text-sm">{entries.labels && Object.hasOwn(entries.labels, id) ? entries.labels[id] : t("记忆 {0}", id)}</span>
          <Button size="sm" disabled={pending} onClick={() => void save(id, false)}>{t("恢复记忆")}</Button>
        </li>)}
      </ul>}
    </Modal>
  </>;
}
