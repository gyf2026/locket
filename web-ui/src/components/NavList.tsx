import { useEffect, useRef, type ReactNode } from "react";

export interface NavListItem {
  key: string;
  label: string;
  icon?: ReactNode;
  active: boolean;
  disabled?: boolean;
  onClick: () => void;
}

export interface NavListGroup {
  key: string;
  label?: string;
  items: NavListItem[];
}

/**
 * 列表式导航：激活项浅底加左侧色条，不再用整块实心按钮。
 * 窄屏吸在顶栏下方横向滚动成一行，桌面竖排；控制台和记忆仓库共用。
 * 桌面端的吸顶由调用方决定（外层包一个 sticky 容器）。
 */
export function NavList({ groups, label }: { groups: NavListGroup[]; label: string }) {
  const navRef = useRef<HTMLElement | null>(null);
  const activeRef = useRef<HTMLButtonElement | null>(null);
  const activeKey = groups.flatMap((group) => group.items).find((item) => item.active)?.key;

  // 窄屏横向滚动时，把当前项滚进可视区，否则后面的视图入口看起来像不存在。
  useEffect(() => {
    const nav = navRef.current;
    const active = activeRef.current;
    if (!nav || !active || nav.scrollWidth <= nav.clientWidth) return;
    active.scrollIntoView({ block: "nearest", inline: "center" });
  }, [activeKey]);

  return (
    <nav
      ref={navRef}
      aria-label={label}
      className="lk-nav-scroll sticky top-[var(--lk-topbar-h)] z-[var(--lk-z-sticky)] -mx-4 flex shrink-0 gap-3 overflow-x-auto bg-[var(--bg-canvas)] px-4 py-2 md:static md:mx-0 md:w-full md:flex-col md:gap-4 md:overflow-visible md:bg-transparent md:p-0"
    >
      {groups.map((group) => (
        <div key={group.key} className="flex shrink-0 gap-1 md:flex-col">
          {group.label && (
            <span className="hidden px-3 pt-1 pb-0.5 text-xs font-medium text-[var(--text-muted)] md:block">
              {group.label}
            </span>
          )}
          {group.items.map((item) => (
            <button
              key={item.key}
              ref={item.active ? activeRef : undefined}
              type="button"
              disabled={item.disabled}
              aria-current={item.active ? "page" : undefined}
              onClick={item.onClick}
              className={`flex items-center gap-2 rounded-md border-l-2 px-3 py-2 text-sm whitespace-nowrap transition-colors disabled:opacity-50 ${
                item.active
                  ? "border-[var(--accent)] bg-[var(--accent-soft)] font-medium text-[var(--text-primary)]"
                  : "border-transparent text-[var(--text-muted)] hover:bg-[var(--bg-secondary)] hover:text-[var(--text-primary)]"
              }`}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </div>
      ))}
    </nav>
  );
}
