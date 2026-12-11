import React, { createContext, useCallback, useContext, useRef, useState } from "react";
import { useI18n } from "../i18n";
import { Button } from "./Button";
import { Modal } from "./Modal";

export interface ConfirmOptions {
  title?: string;
  message: string;
  confirmLabel?: string;
  cancelLabel?: string;
  danger?: boolean;
}

type ConfirmFn = (options: string | ConfirmOptions) => Promise<boolean>;

const ConfirmContext = createContext<ConfirmFn | null>(null);

export function ConfirmProvider({ children }: { children: React.ReactNode }) {
  const { t } = useI18n();
  const [state, setState] = useState<ConfirmOptions | null>(null);
  const resolverRef = useRef<((value: boolean) => void) | null>(null);

  const settle = useCallback((accepted: boolean) => {
    const resolve = resolverRef.current;
    resolverRef.current = null;
    setState(null);
    resolve?.(accepted);
  }, []);

  const confirm = useCallback<ConfirmFn>((options) => {
    if (resolverRef.current) {
      resolverRef.current(false);
    }
    const normalized: ConfirmOptions =
      typeof options === "string" ? { message: options } : options;
    setState(normalized);
    return new Promise<boolean>((resolve) => {
      resolverRef.current = resolve;
    });
  }, []);

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      <Modal
        open={state !== null}
        onClose={() => settle(false)}
        title={state?.title ?? t("确定")}
        maxWidthClass="max-w-md"
        footer={
          <>
            {/* 危险操作默认聚焦「取消」，误触回车不会直接执行。 */}
            <Button data-autofocus onClick={() => settle(false)}>
              {state?.cancelLabel ?? t("取消")}
            </Button>
            <Button
              variant={state?.danger ? "danger" : "primary"}
              onClick={() => settle(true)}
            >
              {state?.confirmLabel ?? t("确定")}
            </Button>
          </>
        }
      >
        <p className="m-0 text-sm leading-relaxed text-[var(--text-primary)]">
          {state?.message}
        </p>
      </Modal>
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): ConfirmFn {
  const ctx = useContext(ConfirmContext);
  if (!ctx) {
    throw new Error("useConfirm must be used within a ConfirmProvider");
  }
  return ctx;
}
