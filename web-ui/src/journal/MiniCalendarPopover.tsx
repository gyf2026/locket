import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Calendar as CalendarIcon, ChevronLeft, ChevronRight } from "lucide-react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { todayStr } from "../lib/format";
import { useOverlayLayer } from "../lib/overlay";
import type { DaysResponse } from "../lib/types";

export interface MiniCalendarPopoverProps {
  selectedDate: string;
  source?: string | null;
  today: string;
  onSelectDate: (date: string) => void;
}

function monthKeyOf(dateStr: string): string {
  return /^\d{4}-\d{2}/.test(dateStr) ? dateStr.slice(0, 7) : todayStr().slice(0, 7);
}

function shiftMonth(monthStr: string, delta: number): string {
  const [y, m] = monthStr.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

export function MiniCalendarPopover({ selectedDate, source, today, onSelectDate }: MiniCalendarPopoverProps) {
  const { t, lang } = useI18n();
  const [open, setOpen] = useState(false);
  const [month, setMonth] = useState(() => monthKeyOf(selectedDate));
  const [daysMap, setDaysMap] = useState<Record<string, { memories: number; segments: number }>>({});
  const [loading, setLoading] = useState(false);
  const rootRef = useRef<HTMLDivElement | null>(null);
  const panelId = useId();

  // Esc 只关日历这一层。
  useOverlayLayer(open, () => setOpen(false));

  useEffect(() => {
    setMonth(monthKeyOf(selectedDate));
  }, [selectedDate]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    // 换月时先清空，避免新月份加载完成前还残留上个月的圆点。
    setDaysMap({});
    apiGet<DaysResponse>(`/api/days?${new URLSearchParams({ month, ...(source ? { source } : {}) })}`)
      .then((res) => {
        if (!cancelled) setDaysMap(res.days || {});
      })
      .catch(() => {
        if (!cancelled) setDaysMap({});
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, month, source]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [open]);

  const displayDate = useMemo(() => {
    const parts = selectedDate.split("-").map(Number);
    if (parts.length !== 3 || parts.some((n) => Number.isNaN(n))) return selectedDate;
    const d = new Date(parts[0], parts[1] - 1, parts[2]);
    return d.toLocaleDateString(lang === "en" ? "en-US" : "zh-CN", {
      year: "numeric",
      month: "long",
      day: "numeric",
      weekday: "short",
    });
  }, [selectedDate, lang]);

  const monthHeading = useMemo(() => {
    const [y, m] = month.split("-").map(Number);
    const d = new Date(y, m - 1, 1);
    return d.toLocaleDateString(lang === "en" ? "en-US" : "zh-CN", {
      year: "numeric",
      month: "long",
    });
  }, [month, lang]);

  const cells = useMemo(() => {
    const [y, m] = month.split("-").map(Number);
    const firstWeekday = new Date(y, m - 1, 1).getDay();
    const totalDays = new Date(y, m, 0).getDate();
    const list: Array<{ day: number | null; iso: string | null }> = [];
    for (let i = 0; i < firstWeekday; i++) {
      list.push({ day: null, iso: null });
    }
    for (let day = 1; day <= totalDays; day++) {
      const iso = `${month}-${String(day).padStart(2, "0")}`;
      list.push({ day, iso });
    }
    return list;
  }, [month]);

  const weekdays = [t("日"), t("一"), t("二"), t("三"), t("四"), t("五"), t("六")];

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={panelId}
        aria-label={t("选择日期")}
        className="inline-flex items-center gap-2 rounded-lg px-2.5 py-1 text-left transition-colors hover:bg-[var(--bg-secondary)] cursor-pointer"
      >
        <CalendarIcon className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
        <span className="font-editorial text-xl sm:text-2xl font-semibold tracking-tight text-[var(--text-primary)]">
          {displayDate}
        </span>
      </button>

      {open && (
        <div
          id={panelId}
          role="dialog"
          aria-label={t("日历")}
          className="lk-card absolute left-0 top-full z-[var(--lk-z-popover)] mt-2 w-72 max-w-[calc(100vw-2rem)] p-3.5 shadow-xl"
        >
          <div className="mb-2.5 flex items-center justify-between">
            <button
              type="button"
              aria-label={t("上个月")}
              onClick={() => setMonth((m) => shiftMonth(m, -1))}
              className="lk-btn lk-btn-ghost p-1"
            >
              <ChevronLeft className="h-4 w-4" aria-hidden="true" />
            </button>
            <div className="text-sm font-semibold text-[var(--text-primary)]">
              {monthHeading}
              {loading ? " ·" : ""}
            </div>
            <button
              type="button"
              aria-label={t("下个月")}
              onClick={() => setMonth((m) => shiftMonth(m, 1))}
              className="lk-btn lk-btn-ghost p-1"
            >
              <ChevronRight className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>

          <div className="grid grid-cols-7 gap-1 text-center text-xs font-medium text-[var(--text-muted)]">
            {weekdays.map((wd) => (
              <div key={wd} className="py-1">
                {wd}
              </div>
            ))}
          </div>

          <div className="mt-1 grid grid-cols-7 gap-1 text-center">
            {cells.map((cell, idx) => {
              if (!cell.day || !cell.iso) {
                return <div key={`empty-${idx}`} className="h-8" />;
              }
              const info = daysMap[cell.iso];
              const hasData = Boolean(info && (info.memories > 0 || info.segments > 0));
              const isSelected = cell.iso === selectedDate;
              const isToday = cell.iso === today;
              const tooltip = info
                ? t("{0} 条记忆 · {1} 句转写", info.memories, info.segments)
                : undefined;

              return (
                <button
                  key={cell.iso}
                  type="button"
                  title={tooltip}
                  onClick={() => {
                    onSelectDate(cell.iso!);
                    setOpen(false);
                  }}
                  className={`relative flex h-8 flex-col items-center justify-center rounded-md text-xs transition-colors cursor-pointer ${
                    isSelected
                      ? "bg-[var(--accent)] font-semibold text-[var(--accent-contrast)]"
                      : isToday
                        ? "border border-[var(--accent)] font-semibold text-[var(--accent)] hover:bg-[var(--accent-soft)]"
                        : "text-[var(--text-primary)] hover:bg-[var(--bg-secondary)]"
                  }`}
                >
                  <span>{cell.day}</span>
                  {hasData && (
                    <span
                      aria-label={t("有记忆或转写")}
                      className={`mt-0.5 h-1 w-1 rounded-full ${
                        isSelected ? "bg-[var(--accent-contrast)]" : "bg-[var(--accent)]"
                      }`}
                    />
                  )}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
