import { useEffect, useRef, type RefObject } from "react";
import { restoreFocus } from "./overlay";

const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])';

/** 面板里当前可见、可聚焦的元素。 */
export function focusableWithin(root: HTMLElement | null): HTMLElement[] {
  if (!root) return [];
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
    (node) => node.getClientRects().length > 0 && !node.closest("[inert]"),
  );
}

/**
 * 浮层的焦点管理：打开时把焦点移进面板，Tab / Shift+Tab 在面板内循环，关闭时还原。
 * - 子组件自己的 autoFocus 先于父组件的 effect 执行，焦点已经在面板里就不抢。
 * - 标记了 data-autofocus 的元素优先；否则先找内容区，再退到整个面板。
 */
export function useFocusTrap(
  active: boolean,
  panelRef: RefObject<HTMLElement | null>,
  isTop: boolean,
  contentRef?: RefObject<HTMLElement | null>,
): void {
  const restoreRef = useRef<Element | null>(null);
  const topRef = useRef(isTop);
  topRef.current = isTop;

  useEffect(() => {
    if (!active) return;
    restoreRef.current = document.activeElement;
    const panel = panelRef.current;

    if (panel && !panel.contains(document.activeElement)) {
      const preferred = panel.querySelector<HTMLElement>("[data-autofocus]");
      const first = focusableWithin(contentRef?.current ?? null)[0] ?? focusableWithin(panel)[0];
      (preferred ?? first ?? panel).focus();
    }

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Tab" || !topRef.current) return;
      const nodes = focusableWithin(panel);
      if (nodes.length === 0) {
        e.preventDefault();
        panel?.focus();
        return;
      }
      const firstNode = nodes[0];
      const lastNode = nodes[nodes.length - 1];
      const activeElement = document.activeElement as HTMLElement | null;
      if (e.shiftKey) {
        if (activeElement === firstNode || !panel?.contains(activeElement)) {
          e.preventDefault();
          lastNode.focus();
        }
      } else if (activeElement === lastNode || !panel?.contains(activeElement)) {
        e.preventDefault();
        firstNode.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      restoreFocus(restoreRef.current);
    };
  }, [active, panelRef, contentRef]);
}
