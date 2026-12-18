export interface CalendarCacheEntry<T> {
  data: T;
  fetchedAt: number;
}

export const CURRENT_MONTH_TTL_MS = 30_000;
export const HISTORY_MONTH_TTL_MS = 300_000;

export function isCalendarCacheFresh<T>(
  entry: CalendarCacheEntry<T> | undefined,
  month: string,
  todayMonth: string,
  now = Date.now(),
): boolean {
  if (!entry) return false;
  const ttl = month < todayMonth ? HISTORY_MONTH_TTL_MS : CURRENT_MONTH_TTL_MS;
  return now - entry.fetchedAt < ttl;
}
