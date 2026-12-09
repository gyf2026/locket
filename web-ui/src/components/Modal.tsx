import React, { useEffect } from "react";
import { X } from "lucide-react";
import { useI18n } from "../i18n";

export interface ModalProps {
  open: boolean;
  onClose: () => void;
  title?: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  maxWidthClass?: string;
}

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  maxWidthClass = "max-w-lg",
}: ModalProps) {
  const { t } = useI18n();

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="lk-anim-fade fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className={`lk-card lk-anim-rise w-full ${maxWidthClass} max-h-[90vh] flex flex-col overflow-hidden shadow-2xl`}
      >
        {(title !== undefined) && (
          <div className="flex items-center justify-between border-b border-[var(--border-hairline)] px-5 py-3.5">
            <h2 className="m-0 text-base font-semibold">{title}</h2>
            <button
              type="button"
              onClick={onClose}
              aria-label={t("关闭窗口")}
              className="lk-btn lk-btn-ghost rounded-md p-1.5"
            >
              <X className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        )}
        <div className="overflow-y-auto px-5 py-4">{children}</div>
        {footer && (
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-5 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>
  );
}
