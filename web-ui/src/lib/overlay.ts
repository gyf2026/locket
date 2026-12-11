import { useEffect, useLayoutEffect, useRef, useState, type MouseEvent } from "react";

/**
 * 浮层（弹窗 / 抽屉 / 命令面板 / 气泡菜单）的统一协调：
 * 1. Esc 只关闭最上面那一层，不会一次关掉多层；
 * 2. 打开期间锁住页面滚动，关闭后还原；
 * 3. 每层按入栈顺序拿到递增的 z-index，后开的永远在上面；
 * 4. 遮罩点击关闭不会因为「在面板里拖选文字后松手在遮罩上」而误触。
 *
 * 层级约定（与 styles/index.css 里的 --lk-z-* 一致）：
 *   页内吸顶/吸底 20 < 顶栏 30 < 气泡 40 < 浮层 50+ < 轻提示 60
 */

const stack: object[] = [];
const listeners = new Set<() => void>();

function notify(): void {
  for (const listener of listeners) listener();
}

/**
 * 把一个浮层登记到全局栈里。`open` 为 false 时不占位。
 * `onEscape` 传了才会接管 Esc；只有栈顶那一层会收到。
 */
export function useOverlayLayer(open: boolean, onEscape?: () => void): { level: number; isTop: boolean } {
  const tokenRef = useRef<object>({});
  const onEscapeRef = useRef(onEscape);
  onEscapeRef.current = onEscape;
  const [layer, setLayer] = useState({ level: 0, isTop: false });
  const hasEscape = Boolean(onEscape);

  useLayoutEffect(() => {
    if (!open) return;
    const token = tokenRef.current;
    stack.push(token);
    const sync = () => {
      const index = stack.indexOf(token);
      const level = Math.max(0, Math.min(index, 4));
      const isTop = stack.at(-1) === token;
      setLayer((previous) => previous.level === level && previous.isTop === isTop ? previous : { level, isTop });
    };
    listeners.add(sync);
    notify();
    return () => {
      listeners.delete(sync);
      const index = stack.indexOf(token);
      if (index >= 0) stack.splice(index, 1);
      notify();
    };
  }, [open]);

  // 捕获阶段处理：栈顶层关掉自己并停止传播，下面的层和其它 Esc 监听不会再响应。
  useEffect(() => {
    if (!open || !hasEscape) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      if (stack[stack.length - 1] !== tokenRef.current) return;
      e.preventDefault();
      e.stopPropagation();
      onEscapeRef.current?.();
    };
    window.addEventListener("keydown", onKeyDown, true);
    return () => window.removeEventListener("keydown", onKeyDown, true);
  }, [open, hasEscape]);

  return layer;
}

let lockCount = 0;
let savedOverflow = "";
let savedPaddingRight = "";

/** 浮层打开期间锁住 body 滚动，并补偿滚动条宽度避免页面横向抖动。 */
export function useScrollLock(open: boolean): void {
  useEffect(() => {
    if (!open) return;
    lockCount += 1;
    if (lockCount === 1) {
      const body = document.body;
      savedOverflow = body.style.overflow;
      savedPaddingRight = body.style.paddingRight;
      const scrollbar = window.innerWidth - document.documentElement.clientWidth;
      body.style.overflow = "hidden";
      if (scrollbar > 0) body.style.paddingRight = `${scrollbar}px`;
    }
    return () => {
      lockCount = Math.max(0, lockCount - 1);
      if (lockCount === 0) {
        document.body.style.overflow = savedOverflow;
        document.body.style.paddingRight = savedPaddingRight;
      }
    };
  }, [open]);
}

/**
 * 遮罩点击关闭：只有「按下」和「松开」都落在遮罩上才算，
 * 避免在面板里拖选文字、松手在遮罩上时把浮层关掉。
 */
export function useBackdropClose(onClose: () => void): {
  onMouseDown: (e: MouseEvent) => void;
  onClick: (e: MouseEvent) => void;
} {
  const startedOnBackdrop = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  return {
    onMouseDown: (e) => {
      startedOnBackdrop.current = e.target === e.currentTarget;
    },
    onClick: (e) => {
      const started = startedOnBackdrop.current;
      startedOnBackdrop.current = false;
      if (started && e.target === e.currentTarget) onCloseRef.current();
    },
  };
}

/** 关闭浮层后把焦点还给打开它的元素；元素已被隐藏（如切走视图）时放弃。 */
export function restoreFocus(target: Element | null): void {
  const node = target as HTMLElement | null;
  if (!node || typeof node.focus !== "function") return;
  if (document.contains(node) && node.getClientRects().length > 0) node.focus();
}
