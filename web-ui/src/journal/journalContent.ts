import type { MemoryItem } from "../lib/types";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export type InspectMemory = (item: MemoryItem, tab: InspectorTab) => void;
export type OpenMemory = (id: string) => Promise<void>;

export interface JournalPage<T> {
  items: T[];
  has_more: boolean;
}

export interface FocusItem {
  project_id: number;
  project: string;
  summary: string;
  occurred_at: string;
  source: string;
  report_id: number;
  memory_id: string | null;
}

export interface JournalFact {
  id: number;
  statement: string;
  display_statement?: string;
  event_at: string;
  state: string;
}

export interface AgentMaterial {
  id: string;
  source: string;
  occurred_at: string;
  received_at: string;
  title?: string | null;
  body: string;
  display_summary?: string;
  state: "pending" | "failed" | "done";
  fact_ids: number[];
}

export const TODO_FACTS_PATH = "/api/admin/context/facts?types=todo,commitment";
export function factsForTodosHash(done: boolean): string {
  const params = new URLSearchParams({ tab: "facts", types: "todo,commitment" });
  if (done) params.set("states", "done");
  return `#/journal/context?${params}`;
}
export const PROJECTS_HASH = "#/journal/projects";
export const FOCUS_PATH = "/api/admin/journal/recent-focus";
export const HIDDEN_PATH = "/api/admin/journal/hidden";
export const AGENT_MATERIALS_PATH = "/api/admin/journal/agent-materials";
export const TRANSCRIPT_HASH = "#/journal/timeline?section=transcript";

export function factHash(id: number): string {
  return `#/journal/context?tab=facts&fact_id=${id}`;
}

export function memoryPreview(item: MemoryItem): { title: string; excerpt: string } {
  if (item.source_kind === "agent") {
    return { title: item.display_title || item.source, excerpt: item.display_summary || "" };
  }
  const body = (item.body || item.text || "").trim();
  const title = item.title?.trim() || body.split("\n")[0] || "";
  return { title, excerpt: body.startsWith(title) ? body.slice(title.length).trim() : body };
}

export function factDisplayText(fact: { statement: string; display_statement?: string }, pending: string): string {
  return (fact.display_statement ?? fact.statement) || pending;
}
