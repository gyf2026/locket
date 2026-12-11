import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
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

const GOOD_MS = 3200;
const BAD_MS = 7000;
const MAX_ITEMS = 4;

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const { tb, t, te } = useI18n();
  const [items, setItems] = useState<ToastItem[]>([]);
  const nextIdRef = useRef(1);
  const timersRef = useRef(new Map<number, number>());
  // toast / showError 的身份保持稳定：视图里的数据加载函数常把它们放进依赖，
  // 身份一变就会整页重新拉取（切语言时尤其明显）。
  const i18nRef = useRef({ tb, te });
  i18nRef.current = { tb, te };
  const tRef = useRef(t);
  tRef.current = t;

  const clearTimer = useCallback((id: number) => {
    const timer = timersRef.current.get(id);
    if (timer !== undefined) window.clearTimeout(timer);
    timersRef.current.delete(id);
  }, []);

  const dismiss = useCallback((id: number) => {
    clearTimer(id);
    setItems((prev) => prev.filter((item) => item.id !== id));
  }, [clearTimer]);

  useEffect(() => {
    const timers = timersRef.current;
    return () => {
      for (const timer of timers.values()) window.clearTimeout(timer);
      timers.clear();
    };
  }, []);

  const toast = useCallback(
    (message: string, bad = false) => {
      const id = nextIdRef.current++;
      const text = bad ? i18nRef.current.tb(message) : message;
      setItems((prev) => {
        // 同一句话重复出现时只刷新计时，不叠一条新的。
        const index = prev.findIndex((item) => item.message === text && item.bad === bad);
        if (index < 0) return [...prev.slice(-(MAX_ITEMS - 1)), { id, message: text, bad }];
        const next = [...prev];
        next[index] = { id, message: text, bad };
        return next;
      });
      const timer = window.setTimeout(() => dismiss(id), bad ? BAD_MS : GOOD_MS);
      timersRef.current.set(id, timer);
    },
    [dismiss],
  );

  const showError = useCallback(
    (err: unknown) => {
      toast(i18nRef.current.te(err), true);
    },
    [toast],
  );

  const value = useMemo<ToastContextValue>(() => ({ toast, showError }), [toast, showError]);

  return (
    <ToastContext.Provider value={value}>
      {children}
      {/* 顶部居中：底部右侧会压住「问记忆」的发送按钮和录音页的底部操作栏。 */}
      <div
        aria-live="polite"
        className="pointer-events-none fixed top-[calc(var(--lk-topbar-h)+0.75rem)] left-1/2 z-[var(--lk-z-toast)] flex w-[calc(100vw-2rem)] max-w-md -translate-x-1/2 flex-col gap-2"
      >
        {items.map((item) => (
          <div
            key={item.id}
            className={`lk-anim-rise pointer-events-auto flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-sm shadow-lg ${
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
              aria-label={tRef.current("关闭提示")}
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
