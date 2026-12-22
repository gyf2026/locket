import React, { useId } from "react";
import { m } from "motion/react";
import { SPRING_PILL } from "../lib/motion";

export interface ModuleBarItem<T extends string> {
  key: T;
  label: React.ReactNode;
}

export interface ModuleBarProps<T extends string> {
  active: T;
  items: Array<ModuleBarItem<T>>;
  onSelect: (key: T) => void;
  ariaLabel: string;
  className?: string;
}

/**
 * 「功能设置」顶部 5 模块切换条；窄屏自动收成 3 列网格。
 */
export function ModuleBar<T extends string>({
  active,
  items,
  onSelect,
  ariaLabel,
  className = "",
}: ModuleBarProps<T>) {
  const pillId = useId();
  return (
    <nav aria-label={ariaLabel} className={`lk-module-bar ${className}`.trim()}>
      {items.map((item) => {
        const isCurrent = item.key === active;
        return (
          <button
            key={item.key}
            type="button"
            aria-current={isCurrent ? "page" : undefined}
            onClick={() => onSelect(item.key)}
            className={`lk-module-bar-item ${isCurrent ? "is-active" : ""}`.trim()}
          >
            {isCurrent && (
              <m.span
                layoutId={`mod-${pillId}`}
                transition={SPRING_PILL}
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 rounded-[0.5rem] border border-[var(--border-hairline)] bg-[var(--bg-elevated)] shadow-[0_1px_3px_rgba(15,23,42,0.08)]"
              />
            )}
            <span className="relative z-10 inline-flex items-center gap-1.5">{item.label}</span>
          </button>
        );
      })}
    </nav>
  );
}
