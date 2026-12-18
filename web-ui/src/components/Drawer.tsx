import React, { useId, useRef } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, m } from "motion/react";
import { X } from "lucide-react";
import { useI18n } from "../i18n";
import { useFocusTrap } from "../lib/focusTrap";
import { EASE_APPLE, SPRING_OVERLAY } from "../lib/motion";
import { useBackdropClose, useOverlayLayer, useScrollLock } from "../lib/overlay";
import { useViewActive } from "./KeepAlive";

export interface DrawerProps {
  open: boolean;
  onClose: () => void;
  title?: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  widthClass?: string;
  /** 叠在抽屉上的弹窗打开时传 false，避免一次 Esc 同时关掉两层 */
  closeOnEscape?: boolean;
}

export function Drawer({
  open,
  onClose,
  title,
  children,
  footer,
  widthClass = "max-w-xl",
  closeOnEscape = true,
}: DrawerProps) {
  const { t } = useI18n();
  const titleId = useId();
  const panelRef = useRef<HTMLElement | null>(null);
  const bodyRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // 所在视图被切到后台时，隐藏视图里的抽屉不该继续占着 Esc、焦点和滚动锁。
  const viewActive = useViewActive();
  const visible = open && viewActive;

  const { level, isTop } = useOverlayLayer(visible, closeOnEscape ? () => onCloseRef.current() : undefined);
  useScrollLock(visible);
  useFocusTrap(visible, panelRef, isTop, bodyRef);
  const backdrop = useBackdropClose(() => onCloseRef.current());

  return createPortal(
    <AnimatePresence>
      {visible && (
        <m.div
          key="drawer-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.16, ease: EASE_APPLE }}
          className="fixed inset-0 flex justify-end bg-black/40 backdrop-blur-xs"
          data-overlay-level={level}
          role="dialog"
          aria-modal="true"
          aria-labelledby={title !== undefined ? titleId : undefined}
          {...backdrop}
        >
          <m.aside
            ref={panelRef}
            tabIndex={-1}
            initial={{ x: "100%" }}
            animate={{ x: 0 }}
            exit={{ x: "100%" }}
            transition={SPRING_OVERLAY}
            className={`flex h-full w-full ${widthClass} flex-col border-l border-[var(--border-hairline)] bg-[var(--bg-elevated)] shadow-2xl outline-none`}
          >
            <div className="flex items-center justify-between gap-3 border-b border-[var(--border-hairline)] px-5 py-4">
              <h2 id={titleId} className="m-0 min-w-0 flex-1 text-base font-semibold">{title}</h2>
              <button
                type="button"
                onClick={onClose}
                aria-label={t("关闭窗口")}
                className="lk-btn lk-btn-ghost shrink-0 rounded-md p-1.5"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
            <div ref={bodyRef} className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
            {footer && (
              <div className="flex items-center justify-end gap-2 border-t border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-5 py-3">
                {footer}
              </div>
            )}
          </m.aside>
        </m.div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
