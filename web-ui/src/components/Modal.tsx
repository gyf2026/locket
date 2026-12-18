import React, { useId, useRef } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, m } from "motion/react";
import { X } from "lucide-react";
import { useI18n } from "../i18n";
import { useFocusTrap } from "../lib/focusTrap";
import { EASE_APPLE, SPRING_OVERLAY } from "../lib/motion";
import { useBackdropClose, useOverlayLayer, useScrollLock } from "../lib/overlay";
import { useViewActive } from "./KeepAlive";

export interface ModalProps {
  open: boolean;
  onClose: () => void;
  title?: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  maxWidthClass?: string;
  /** 进行中的操作（如等待重启）不给关闭按钮。 */
  hideCloseButton?: boolean;
}

export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  maxWidthClass = "max-w-lg",
  hideCloseButton = false,
}: ModalProps) {
  const { t } = useI18n();
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // 所在视图被切到后台时，隐藏视图里的弹窗不该继续占着 Esc、焦点和滚动锁。
  const viewActive = useViewActive();
  const visible = open && viewActive;

  const { level, isTop } = useOverlayLayer(visible, hideCloseButton ? undefined : () => onCloseRef.current());
  useScrollLock(visible);
  useFocusTrap(visible, panelRef, isTop, bodyRef);
  const backdrop = useBackdropClose(hideCloseButton ? () => {} : () => onCloseRef.current());

  return createPortal(
    <AnimatePresence>
      {visible && (
        <m.div
          key="modal-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16, ease: EASE_APPLE }}
          className="fixed inset-0 flex items-center justify-center bg-black/40 p-4 backdrop-blur-md"
          data-overlay-level={level}
          role="dialog"
          aria-modal="true"
          aria-labelledby={title !== undefined ? titleId : undefined}
          {...backdrop}
        >
          <m.div
            ref={panelRef}
            tabIndex={-1}
            initial={{ opacity: 0, scale: 0.96, y: 8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.97, y: 4 }}
            transition={SPRING_OVERLAY}
            className={`lk-card w-full ${maxWidthClass} max-h-[90vh] flex flex-col overflow-hidden rounded-2xl shadow-2xl outline-none`}
          >
            {(title !== undefined) && (
              <div className="flex items-center justify-between gap-3 border-b border-[var(--border-hairline)] px-5 py-3.5">
                <h2 id={titleId} className="m-0 min-w-0 flex-1 text-base font-semibold">{title}</h2>
                {!hideCloseButton && (
                  <button
                    type="button"
                    onClick={onClose}
                    aria-label={t("关闭窗口")}
                    className="lk-btn lk-btn-ghost shrink-0 rounded-md p-1.5"
                  >
                    <X className="h-4 w-4" aria-hidden="true" />
                  </button>
                )}
              </div>
            )}
            <div ref={bodyRef} className="overflow-y-auto px-5 py-4">{children}</div>
            {footer && (
              <div className="flex flex-wrap items-center justify-end gap-2 border-t border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-5 py-3">
                {footer}
              </div>
            )}
          </m.div>
        </m.div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
