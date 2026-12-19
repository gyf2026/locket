export interface ProjectSessionSummary {
  session_id: string;
  title: string;
  agent: string;
  source: string;
  client: string;
  count: number;
  first_occurred_at: string | null;
  last_occurred_at: string | null;
  latest_summary: string;
}

export interface SessionGroupItem {
  id: string;
  memory_id: string | null;
  agent: string | null;
  source: string;
  summary: string;
  body?: string;
  occurred_at: string;
  session_id?: string;
  session_title?: string;
}

export const STANDALONE_SESSION = "__standalone__";

const SYNTHETIC_TITLE_RE = /^title:[0-9a-f]{32,}$/i;

export function sessionFilterKey(agent: string | null | undefined, sessionId: string | null | undefined): string {
  const sid = (sessionId ?? "").trim();
  if (!sid) return STANDALONE_SESSION;
  return `${(agent ?? "").trim()}::${sid}`;
}

export function parseSessionFilterKey(key: string): { agent: string; sessionId: string } | null {
  if (!key) return null;
  if (key === STANDALONE_SESSION) return { agent: "", sessionId: STANDALONE_SESSION };
  const idx = key.indexOf("::");
  if (idx < 0) return { agent: "", sessionId: key };
  return { agent: key.slice(0, idx), sessionId: key.slice(idx + 2) };
}

export function cleanSessionTitle(title: string | null | undefined, sessionId?: string | null): string {
  const text = (title ?? "").trim();
  if (!text || SYNTHETIC_TITLE_RE.test(text)) return "";
  if (sessionId && text === sessionId && SYNTHETIC_TITLE_RE.test(sessionId)) return "";
  return text;
}

export function matchesSessionFilter(
  item: { agent?: string | null; session_id?: string | null },
  filterKey: string,
): boolean {
  if (!filterKey) return true;
  return sessionFilterKey(item.agent, item.session_id) === filterKey;
}

export interface SessionCardData<T extends SessionGroupItem> {
  key: string;
  session: ProjectSessionSummary;
  items: T[];
  hiddenCount: number;
  needsFetch: boolean;
}

export function buildSessionCards<T extends SessionGroupItem>(
  sessions: ProjectSessionSummary[],
  loadedItems: T[],
  fetchedByKey: Record<string, T[] | undefined>,
  options: {
    isHidden: (item: T) => boolean;
    filterText: string;
    filterSource: string;
  },
): SessionCardData<T>[] {
  const query = options.filterText.trim().toLowerCase();
  const sourceFilter = options.filterSource;
  const loadedByKey = new Map<string, T[]>();

  for (const item of loadedItems) {
    const key = sessionFilterKey(item.agent, item.session_id);
    const bucket = loadedByKey.get(key);
    if (bucket) bucket.push(item);
    else loadedByKey.set(key, [item]);
  }

  const cards: SessionCardData<T>[] = [];
  for (const session of sessions) {
    const key = sessionFilterKey(session.agent, session.session_id);
    const fetched = fetchedByKey[key];
    const rawItems = fetched ?? loadedByKey.get(key) ?? [];
    const fetchedAll = fetched !== undefined;
    const needsFetch = !fetchedAll && session.count > rawItems.length;

    if (sourceFilter) {
      if (session.session_id) {
        const sessionSource = session.source || session.agent || "";
        if (sessionSource !== sourceFilter && !rawItems.some((item) => (item.source || item.agent || "") === sourceFilter)) {
          continue;
        }
      } else if (!rawItems.some((item) => (item.source || item.agent || "") === sourceFilter) && !needsFetch) {
        continue;
      }
    }

    const visibleUnfiltered = rawItems.filter((item) => !options.isHidden(item));
    const hiddenCount = rawItems.length - visibleUnfiltered.length;
    if (!needsFetch && rawItems.length > 0 && visibleUnfiltered.length === 0) {
      continue;
    }

    const sourceMatched = sourceFilter
      ? visibleUnfiltered.filter((item) => (item.source || item.agent || "") === sourceFilter)
      : visibleUnfiltered;

    let finalItems = sourceMatched;
    if (query) {
      const headerMatches = `${cleanSessionTitle(session.title, session.session_id)} ${session.latest_summary} ${session.source} ${session.agent}`
        .toLowerCase()
        .includes(query);
      const itemMatches = sourceMatched.filter((item) =>
        `${item.summary || ""} ${item.body || ""} ${item.source || ""} ${item.session_title || ""}`.toLowerCase().includes(query),
      );
      if (!headerMatches && itemMatches.length === 0) {
        continue;
      }
      finalItems = itemMatches.length > 0 ? itemMatches : sourceMatched;
    } else if (sourceFilter && sourceMatched.length === 0 && !needsFetch) {
      continue;
    }

    cards.push({
      key,
      session,
      items: finalItems,
      hiddenCount,
      needsFetch,
    });
  }
  return cards;
}
