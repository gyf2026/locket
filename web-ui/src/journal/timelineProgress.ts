type Row = {
  id: string;
  kind: string;
  occurred_at: string;
  agent?: { id: string };
  body?: string;
  dialogue?: { progress_ids?: string[]; state: string };
};

// Input has already passed visibility filters. Never collapse an independent
// fact on a name match, or behind a hidden or unfinished conversation.
export function groupTimelineProgress<T extends Row>(rows: T[]) {
  const byId = new Map(rows.map(row => [row.id, row]));
  const groups = new Map<string, T[]>();
  const nested = new Set<string>();
  for (const row of rows) {
    if (!row.body?.trim() || !row.agent || row.dialogue?.state !== "done") continue;
    for (const id of row.dialogue.progress_ids ?? []) {
      const fact = byId.get(id);
      if (!fact || nested.has(id) || fact.kind !== "project" || fact.agent?.id !== row.agent.id ||
          fact.occurred_at.slice(0, 16) !== row.occurred_at.slice(0, 16)) continue;
      const group = groups.get(row.id) ?? [];
      group.push(fact);
      groups.set(row.id, group);
      nested.add(id);
    }
  }
  return { items: rows.filter(row => !nested.has(row.id)), groups };
}
