import { sourceDisplayName } from "../lib/format";
import type { BadgeTone } from "../components/Badge";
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
  journal_project_id?: string;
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

const memoryTones: Record<string, BadgeTone> = {
  recording: "recording",
  project: "cloud",
  dialogue: "dialogue",
  scheduled: "local",
  todo: "warn",
  person: "person",
  note: "neutral",
  agent: "agent",
};

export function memoryTone(kind: string): BadgeTone {
  return memoryTones[kind] ?? "neutral";
}

export function journalEntryId(id: string): string {
  if (id.startsWith("m:")) return `memory:${id}`;
  if (id.startsWith("f:")) return `fact:${id.slice(2)}`;
  return id;
}

export function projectUpdateEntryId(id: number, memoryId?: string | null): string {
  return memoryId ? journalEntryId(memoryId) : `w:${id}`;
}

export function factMemoryKind(fact: { type: string; entities?: { kind: string }[] }): string {
  if (["todo", "commitment", "appointment"].includes(fact.type)) return "todo";
  if (["goal", "progress", "decision", "blocker", "next"].includes(fact.type)) return "project";
  if (fact.type === "note" && fact.entities?.some((entity) => entity.kind === "person")) return "person";
  return "note";
}

export function commitmentEntryId(item: { memory_id: string; category: string; item_key: string }): string {
  return `todo:${item.memory_id}:${item.category}:${item.item_key}`;
}

export function isRecordingMemory(item: MemoryItem): boolean {
  return ["conversation", "summary", "segment"].includes(item.kind);
}

export function recordingHeading(item: MemoryItem, t: (key: string, ...args: (string | number)[]) => string) {
  const sources = item.sources?.length ? item.sources : [{ name: item.source, kind: item.source_kind }];
  const devices = sources.map(({ name, kind }) => sourceDisplayName(name, kind, t)).filter(Boolean);
  const title = item.title?.trim() || t(item.kind === "segment" ? "录音片段" : "未命名录音");
  return { kind: t("录音记忆"), devices: [...new Set(devices)].join(t("、")) || t("未知设备"), title };
}

export function factDisplayText(fact: { statement: string; display_statement?: string }, pending: string): string {
  return (fact.display_statement ?? fact.statement) || pending;
}
