import type { ReactNode } from "react";

export interface NavListItem {
  key: string;
  label: string;
  icon?: ReactNode;
  active: boolean;
  onClick: () => void;
}

export interface NavListGroup {
  key: string;
  label?: string;
  items: NavListItem[];
}

/**
 * 列表式导航：激活项浅底加左侧色条，不再用整块实心按钮。
 * 窄屏横向滚动成一行，桌面竖排；控制台和记忆仓库共用。
 */
export function NavList({ groups, label }: { groups: NavListGroup[]; label: string }) {
  return (
    <nav
      aria-label={label}
      className="lk-nav-scroll flex shrink-0 gap-3 overflow-x-auto md:w-52 md:flex-col md:gap-4 md:overflow-visible"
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
              type="button"
              aria-current={item.active ? "page" : undefined}
              onClick={item.onClick}
              className={`flex items-center gap-2 rounded-md border-l-2 px-3 py-2 text-sm whitespace-nowrap transition-colors ${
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
