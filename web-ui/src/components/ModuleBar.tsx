import React from "react";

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
 * V7「场景与功能」顶部 6 模块切换条；窄屏自动收成 3 列网格。
 */
export function ModuleBar<T extends string>({
  active,
  items,
  onSelect,
  ariaLabel,
  className = "",
}: ModuleBarProps<T>) {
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
            {item.label}
          </button>
        );
      })}
    </nav>
  );
}
