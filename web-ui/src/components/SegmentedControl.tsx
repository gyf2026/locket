import React, { useId } from "react";
import { m } from "motion/react";
import { SPRING_PILL } from "../lib/motion";

export interface SegmentedOption<T extends string> {
  value: T;
  label: React.ReactNode;
}

export interface SegmentedControlProps<T extends string> {
  value: T;
  onChange: (value: T) => void;
  options: Array<SegmentedOption<T>>;
  ariaLabel?: string;
  size?: "sm" | "md";
  className?: string;
  /**
   * tablist：切换下方的面板（页签）。
   * group：只是切换一个状态（如顶栏的「记忆仓库 / 控制台」），没有对应的 tabpanel。
   */
  role?: "tablist" | "group";
}

export function SegmentedControl<T extends string>({
  value,
  onChange,
  options,
  ariaLabel,
  size = "md",
  className = "",
  role = "tablist",
}: SegmentedControlProps<T>) {
  const pillId = useId();
  const padClass = size === "sm" ? "px-2.5 py-1 text-xs" : "px-3 py-1.5 text-sm";
  const isTabs = role === "tablist";

  // 左右方向键在选项间移动并选中，Home / End 跳到首尾。
  const handleKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    const current = options.findIndex((opt) => opt.value === value);
    if (current < 0 || options.length === 0) return;
    let next = -1;
    if (e.key === "ArrowRight" || e.key === "ArrowDown") next = (current + 1) % options.length;
    else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = (current - 1 + options.length) % options.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = options.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const target = options[next];
    onChange(target.value);
    const buttons = e.currentTarget.querySelectorAll<HTMLButtonElement>("button");
    buttons[next]?.focus();
  };

  return (
    <div
      role={role}
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      className={`inline-flex items-center rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-secondary)] p-0.5 ${className}`.trim()}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role={isTabs ? "tab" : undefined}
            aria-selected={isTabs ? active : undefined}
            aria-pressed={isTabs ? undefined : active}
            tabIndex={isTabs && !active ? -1 : undefined}
            onClick={() => onChange(opt.value)}
            className={`relative inline-flex items-center gap-1.5 rounded-md font-medium whitespace-nowrap transition-colors cursor-pointer ${padClass} ${
              active
                ? "text-[var(--text-primary)]"
                : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            }`}
          >
            {active && (
              <m.span
                layoutId={`seg-${pillId}`}
                transition={SPRING_PILL}
                aria-hidden="true"
                className="pointer-events-none absolute inset-0 rounded-[0.55rem] bg-[var(--bg-elevated)] shadow-[0_1px_3px_rgba(15,23,42,0.10),0_0_0_1px_var(--border-hairline)]"
              />
            )}
            <span className="relative z-10 inline-flex items-center gap-1.5">{opt.label}</span>
          </button>
        );
      })}
    </div>
  );
}
