import React, { createContext, useCallback, useContext, useMemo, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, X } from "lucide-react";
import { useI18n } from "../i18n";

export interface ToastItem {
  id: number;
  message: string;
  bad: boolean;
}

export interface ToastContextValue {
  toast: (message: string, bad?: boolean) => void;
  showError: (err: unknown) => void;
}

const ToastContext = createContext<ToastContextValue | null>(null);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const { tb, t } = useI18n();
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(1);

  const dismiss = useCallback((id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const toast = useCallback(
    (message: string, bad = false) => {
      const id = nextIdRef.current++;
      const text = bad ? tb(message) : message;
      setItems((prev) => [...prev.slice(-3), { id, message: text, bad }]);
      window.setTimeout(() => {
        dismiss(id);
      }, bad ? 7000 : 3200);
    },
    [dismiss, tb],
  );

  const showError = useCallback(
    (err: unknown) => {
      const msg = err instanceof Error ? err.message : String(err);
      toast(msg, true);
    },
    [toast],
  );

  const value = useMemo<ToastContextValue>(() => ({ toast, showError }), [toast, showError]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed right-4 bottom-4 z-[60] flex max-w-md flex-col gap-2"
      >
        {items.map((item) => (
          <div
            key={item.id}
            role="status"
            className={`pointer-events-auto flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-sm shadow-lg ${
              item.bad
                ? "border-[var(--bad-border)] bg-[var(--bad-bg)] text-[var(--bad-fg)]"
                : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-primary)]"
            }`}
          >
            {item.bad ? (
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            ) : (
              <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-[var(--ok-fg)]" aria-hidden="true" />
            )}
            <span className="min-w-0 flex-1 break-words leading-snug">{item.message}</span>
            <button
              type="button"
              onClick={() => dismiss(item.id)}
              aria-label={t("关闭窗口")}
              className="shrink-0 rounded p-0.5 opacity-70 hover:opacity-100"
            >
              <X className="h-3.5 w-3.5" aria-hidden="true" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) {
    throw new Error("useToast must be used within a ToastProvider");
  }
  return ctx;
}
