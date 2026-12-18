export type PaletteEntryKind = "new-note" | "global-search" | "fact" | "command";

export interface PaletteEntrySpec {
  key: string;
  kind: PaletteEntryKind;
}

export interface BuildPaletteEntriesInput {
  consoleMode: boolean;
  hasNewNote: boolean;
  query: string;
  factIds: Array<number | string>;
  commandIds: string[];
}

export function buildPaletteEntries({
  consoleMode,
  hasNewNote,
  query,
  factIds,
  commandIds,
}: BuildPaletteEntriesInput): PaletteEntrySpec[] {
  const list: PaletteEntrySpec[] = [];
  const trimmed = query.trim();
  if (!consoleMode && trimmed) {
    list.push({ key: "global-search", kind: "global-search" });
  }
  if (!consoleMode && hasNewNote) {
    list.push({ key: "new-note", kind: "new-note" });
  }
  for (const id of factIds) {
    list.push({ key: `hit-${id}`, kind: "fact" });
  }
  for (const id of commandIds) {
    list.push({ key: id, kind: "command" });
  }
  return list;
}

export function defaultActiveIndex(
  entries: ReadonlyArray<PaletteEntrySpec>,
  query: string,
  consoleMode: boolean,
): number {
  if (entries.length === 0) return -1;
  if (!consoleMode && query.trim()) {
    const idx = entries.findIndex((e) => e.kind === "global-search");
    if (idx >= 0) return idx;
  }
  return 0;
}

export function resolveActiveIndex(
  entries: ReadonlyArray<PaletteEntrySpec>,
  selectedKey: string | null,
  query: string,
  consoleMode: boolean,
): number {
  if (entries.length === 0) return -1;
  if (selectedKey !== null) {
    const idx = entries.findIndex((e) => e.key === selectedKey);
    if (idx >= 0) return idx;
  }
  return defaultActiveIndex(entries, query, consoleMode);
}

export function stepActiveIndex(current: number, length: number, key: string): number {
  if (length <= 0) return -1;
  const base = current < 0 || current >= length ? 0 : current;
  if (key === "ArrowDown") return (base + 1) % length;
  if (key === "ArrowUp") return (base - 1 + length) % length;
  if (key === "Home") return 0;
  if (key === "End") return length - 1;
  return base;
}
