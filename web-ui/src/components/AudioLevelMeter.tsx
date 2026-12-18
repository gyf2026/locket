import { useEffect, useRef, type RefObject } from "react";

export interface AudioLevelMeterProps {
  levelRef: RefObject<number>;
  active: boolean;
  ariaLabel: string;
  className?: string;
}

export function AudioLevelMeter({ levelRef, active, ariaLabel, className = "" }: AudioLevelMeterProps) {
  const barRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const bar = barRef.current;
    if (!bar) return;
    if (!active) {
      bar.style.transform = "scaleX(0)";
      return;
    }

    let rafId = 0;
    let display = 0;

    const tick = () => {
      const raw = Math.max(0, levelRef.current ?? 0);
      const target = Math.min(1, Math.max(0, Math.log10(1 + raw * 9)));
      display += (target - display) * (target > display ? 0.45 : 0.14);
      if (display < 0.002 && target === 0) display = 0;
      bar.style.transform = `scaleX(${display.toFixed(4)})`;
      rafId = window.requestAnimationFrame(tick);
    };

    rafId = window.requestAnimationFrame(tick);
    return () => {
      window.cancelAnimationFrame(rafId);
      bar.style.transform = "scaleX(0)";
    };
  }, [active, levelRef]);

  return (
    <div
      role="meter"
      aria-label={ariaLabel}
      aria-valuemin={0}
      aria-valuemax={1}
      className={`h-2 overflow-hidden rounded-full border border-[var(--border-hairline)] bg-[var(--bg-secondary)] ${className}`.trim()}
    >
      <div
        ref={barRef}
        className="h-full w-full origin-left rounded-full bg-[var(--accent)] will-change-transform"
      />
    </div>
  );
}
