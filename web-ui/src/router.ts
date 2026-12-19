import { useEffect, useRef, useState } from "react";

export type AppMode = "journal" | "console";

export type JournalView =
  | "overview"
  | "context"
  | "ask"
  | "timeline"
  | "agents"
  | "todos"
  | "projects"
  | "conversations"
  | "dialogues"
  | "scheduled"
  | "people"
  | "review"
  | "organize"
  | "settings";

export type ConsoleView =
  | "overview"
  | "models"
  | "agents"
  | "sources"
  | "devices"
  | "system"
  | "capture";

export type ConsoleNavRoot = "overview" | "features" | "system";
export type ConsoleFeatureModule = "models" | "agents" | "sources" | "network" | "devices";

export type JournalNavKey =
  | "overview"
  | "timeline"
  | "agents"
  | "transcript"
  | "todos"
  | "projects"
  | "dialogues"
  | "scheduled"
  | "conversations"
  | "people"
  | "review"
  | "organize"
  | "settings";

export interface JournalBackState {
  parentHash: string | null;
  backSteps: number;
}

export interface ParsedRoute {
  mode: AppMode;
  view: string;
  params: URLSearchParams;
  hash: string;
  back?: JournalBackState;
}

const JOURNAL_VIEWS = new Set<string>([
  "overview",
  "context",
  "ask",
  "timeline",
  "agents",
  "todos",
  "projects",
  "conversations",
  "dialogues",
  "scheduled",
  "people",
  "review",
  "organize",
  "settings",
]);

const CONSOLE_VIEWS = new Set<string>([
  "overview",
  "models",
  "agents",
  "sources",
  "devices",
  "system",
]);

function buildHash(path: string, params?: URLSearchParams): string {
  const qs = params ? params.toString() : "";
  return `#${path}${qs ? `?${qs}` : ""}`;
}

function modelDestination(params: URLSearchParams): string {
  return buildHash(params.get("tab") === "voice" ? "/console/devices" : "/console/models", params);
}

function captureDestination(params: URLSearchParams): string {
  const tab = params.get("tab");
  if (tab === "asr" || tab === "voice") {
    return modelDestination(params);
  }
  const next = new URLSearchParams(params);
  next.set("tab", "capture");
  return buildHash("/console/devices", next);
}

/**
 * Resolve legacy hashes to canonical `#/journal/...` or `#/console/...` hashes.
 * Returns null if the hash is already canonical.
 */
export function resolveLegacyHash(rawHash: string): string | null {
  const clean = rawHash.trim();
  if (!clean || clean === "#" || clean === "#/" || clean === "/") {
    return "#/journal/overview";
  }

  const withoutHash = clean.startsWith("#") ? clean.slice(1) : clean;
  const qIndex = withoutHash.indexOf("?");
  const rawPath = (qIndex >= 0 ? withoutHash.slice(0, qIndex) : withoutHash).replace(/^\/+/, "");
  const rawQuery = qIndex >= 0 ? withoutHash.slice(qIndex + 1) : "";
  const params = new URLSearchParams(rawQuery);

  if (rawPath === "" || rawPath === "/") {
    return "#/journal/overview";
  }

  const parts = rawPath.split("/").filter(Boolean);
  if (parts[0] === "journal") {
    const v = parts[1] || "overview";
    if (v === "projects" && params.has("selected") && !params.has("id")) {
      const selected = params.get("selected") ?? "";
      const next = new URLSearchParams();
      if (/^(entity:)?\d+$/.test(selected)) next.set("id", selected.includes(":") ? selected : "entity:" + selected);
      else if (selected) next.set("name", selected);
      return buildHash("/journal/projects", next);
    }
    if (JOURNAL_VIEWS.has(v)) return null;
    if (v === "commitments") {
      return buildHash("/journal/todos", params);
    }
    if (v === "topics" || v === "people") {
      const next = new URLSearchParams({ tab: "entities", kind: v === "topics" ? "topic" : "person" });
      if (params.get("selected")) next.set("q", params.get("selected") || "");
      return buildHash("/journal/context", next);
    }
    if (v === "search") {
      const next = new URLSearchParams({ tab: "facts" });
      const q = params.get("q");
      const ent = params.get("entity") || params.get("person") || params.get("topic") || params.get("source");
      if (q) next.set("q", q);
      if (ent) next.set("entity", ent);
      return buildHash("/journal/context", next);
    }
    if (v === "sources") {
      const next = new URLSearchParams({ tab: "facts" });
      if (params.get("selected")) next.set("q", params.get("selected") || "");
      return buildHash("/journal/context", next);
    }
    if (v === "recent-focus") return buildHash("/journal/overview", params);
    if (v === "profile") return buildHash("/journal/context", new URLSearchParams({ tab: "facts" }));
    return buildHash("/journal/context", params);
  }

  if (parts[0] === "console") {
    const v = parts[1] || "overview";
    if (v === "all") return buildHash("/console/models", params);
    if (v === "models" && params.get("tab") === "voice") return modelDestination(params);
    if (v === "capture") return captureDestination(params);
    if (v === "features") return modelDestination(params);
    if (v === "vision") return buildHash("/console/sources", params);
    if (v === "network") {
      if (!params.get("tab")) params.set("tab", "network");
      return buildHash("/console/devices", params);
    }
    if (v === "models" && (params.get("tab") === "llm" || parts[2] === "llm")) {
      params.set("tab", "organize");
      return modelDestination(params);
    }
    if (v === "models" && parts[2] && ["scenes", "organize", "media", "asr", "voice"].includes(parts[2])) {
      params.set("tab", parts[2]);
      return modelDestination(params);
    }
    return CONSOLE_VIEWS.has(v) ? null : buildHash("/console/overview", params);
  }

  // Legacy un-prefixed route mappings
  switch (parts[0]) {
    case "memories": {
      if (params.get("q") || params.get("topic") || params.get("person")) {
        const next = new URLSearchParams({ tab: "facts" });
        if (params.get("q")) next.set("q", params.get("q") || "");
        const ent = params.get("person") || params.get("topic");
        if (ent) next.set("entity", ent);
        return buildHash("/journal/context", next);
      }
      const next = new URLSearchParams();
      const date = params.get("date");
      if (date) next.set("date", date);
      return buildHash("/journal/timeline", next);
    }
    case "overview":
      return buildHash("/console/overview", params);
    case "features":
      return modelDestination(params);
    case "llm":
      return buildHash("/journal/settings", params);
    case "models":
      if (parts[1] === "llm" || params.get("tab") === "llm") {
        params.set("tab", "organize");
      } else if (parts[1]) {
        params.set("tab", parts[1]);
      }
      return modelDestination(params);
    case "asr":
    case "voice":
      params.set("tab", parts[0]);
      return modelDestination(params);
    case "sources":
    case "vision":
      return buildHash("/console/sources", params);
    case "all":
      return modelDestination(params);
    case "agents":
      return buildHash("/console/agents", params);
    case "devices": {
      if (!params.get("tab")) params.set("tab", "devices");
      return buildHash("/console/devices", params);
    }
    case "access":
    case "network": {
      params.set("tab", "network");
      return buildHash("/console/devices", params);
    }
    case "privacy": {
      params.set("tab", "general");
      return buildHash("/console/system", params);
    }
    case "transfer": {
      params.set("tab", "transfer");
      return buildHash("/console/system", params);
    }
    case "recovery": {
      params.set("tab", "recovery");
      return buildHash("/console/system", params);
    }
    default:
      return "#/journal/overview";
  }
}

export function parseHash(rawHash: string): ParsedRoute {
  const redirected = resolveLegacyHash(rawHash);
  const canonical = redirected ?? rawHash;
  const withoutHash = canonical.startsWith("#") ? canonical.slice(1) : canonical;
  const qIndex = withoutHash.indexOf("?");
  const path = (qIndex >= 0 ? withoutHash.slice(0, qIndex) : withoutHash).replace(/^\/+/, "");
  const query = qIndex >= 0 ? withoutHash.slice(qIndex + 1) : "";
  const parts = path.split("/").filter(Boolean);
  const mode: AppMode = parts[0] === "console" ? "console" : "journal";
  const view = parts[1] || "overview";
  return {
    mode,
    view,
    params: new URLSearchParams(query),
    hash: canonical,
  };
}

/** 控制台一级导航归属：运行概览 / 功能设置 / 系统与数据 */
export function consoleNavRoot(route: ParsedRoute): ConsoleNavRoot {
  if (route.view === "overview") return "overview";
  if (route.view === "system") return "system";
  return "features";
}

/** 控制台「功能设置」内部五大模块定位 */
export function consoleFeatureModule(route: ParsedRoute): ConsoleFeatureModule {
  if (route.view === "agents") return "agents";
  if (route.view === "sources") return "sources";
  if (route.view === "devices") {
    const tab = route.params.get("tab");
    if (tab === "network" || tab === "public") return "network";
    return "devices";
  }
  return "models";
}

export const JOURNAL_NAV_HASH: Record<JournalNavKey, string> = {
  overview: "#/journal/overview",
  timeline: "#/journal/timeline",
  agents: "#/journal/agents",
  transcript: "#/journal/timeline?section=transcript",
  todos: "#/journal/todos",
  projects: "#/journal/projects",
  dialogues: "#/journal/dialogues",
  scheduled: "#/journal/scheduled",
  conversations: "#/journal/conversations",
  people: "#/journal/people",
  review: "#/journal/review",
  organize: "#/journal/organize",
  settings: "#/journal/settings",
};

const JOURNAL_NAV_KEY_SET = new Set<string>(Object.keys(JOURNAL_NAV_HASH));

export function isJournalNavKey(value: string | null | undefined): value is JournalNavKey {
  return typeof value === "string" && JOURNAL_NAV_KEY_SET.has(value);
}

export function naturalJournalNavKey(route: ParsedRoute): JournalNavKey | null {
  if (route.mode !== "journal") return null;
  if (route.view === "timeline") {
    return route.params.get("section") === "transcript" ? "transcript" : "timeline";
  }
  return isJournalNavKey(route.view) ? route.view : null;
}

export function activeJournalNavKey(route: ParsedRoute): JournalNavKey | null {
  if (route.mode !== "journal") return null;
  const nav = route.params.get("nav");
  if (isJournalNavKey(nav)) return nav;
  return naturalJournalNavKey(route);
}

export function externalJournalNavKey(route: ParsedRoute): JournalNavKey | null {
  if (route.mode !== "journal") return null;
  const nav = route.params.get("nav");
  return isJournalNavKey(nav) && nav !== naturalJournalNavKey(route) ? nav : null;
}

export function withJournalNav(targetHash: string, nav: JournalNavKey | null): string {
  if (!nav) return targetHash;
  const parsed = parseHash(targetHash);
  if (parsed.mode !== "journal") return targetHash;
  const next = new URLSearchParams(parsed.params);
  if (naturalJournalNavKey(parsed) === nav) next.delete("nav");
  else next.set("nav", nav);
  return buildHash(`/${parsed.mode}/${parsed.view}`, next);
}

export function journalDetailIdentity(route: ParsedRoute): string | null {
  if (route.mode !== "journal") return null;
  if (route.view === "projects") {
    const id = route.params.get("id");
    return id ? `projects:${id}` : null;
  }
  if (route.view === "agents") {
    const agent = route.params.get("agent");
    if (!agent) return null;
    const topic = route.params.get("topic");
    if (topic !== null) return `agents:${agent}:${route.params.get("kind") ?? ""}:${topic}`;
    return `agents:${agent}`;
  }
  if (route.view === "dialogues" || route.view === "scheduled") {
    const agent = route.params.get("agent");
    if (!agent) return null;
    const topic = route.params.get("topic");
    if (topic !== null) return `${route.view}:${agent}:${topic}`;
    return `${route.view}:${agent}`;
  }
  if (route.view === "timeline") {
    if (["manage", "enroll", "failures"].some((k) => route.params.get(k) === "1")) {
      return "timeline:manage";
    }
    return null;
  }
  if (route.view === "context") {
    const factId = route.params.get("fact_id");
    if (factId) return `context:fact:${factId}`;
    if (route.params.get("nav")) return "context:sub";
    return null;
  }
  return null;
}

const EMPTY_BACK: JournalBackState = { parentHash: null, backSteps: 0 };

export function classifyJournalTransition(
  from: ParsedRoute,
  to: ParsedRoute,
  fromBack: JournalBackState,
): JournalBackState {
  if (from.mode !== "journal" || to.mode !== "journal") return EMPTY_BACK;
  const toDetail = journalDetailIdentity(to);
  if (!toDetail) return EMPTY_BACK;

  const fromDetail = journalDetailIdentity(from);
  if (fromDetail !== null && fromDetail === toDetail) {
    return {
      parentHash: fromBack.parentHash,
      backSteps: fromBack.parentHash ? fromBack.backSteps + 1 : 0,
    };
  }

  if (from.view === "projects" && to.view === "projects" && from.params.get("id") && to.params.get("id")) {
    return { parentHash: fromBack.parentHash, backSteps: 0 };
  }

  if (
    (from.view === "agents" || from.view === "dialogues" || from.view === "scheduled") &&
    from.view === to.view &&
    from.params.get("topic") !== null &&
    to.params.get("topic") === null
  ) {
    return EMPTY_BACK;
  }

  if (from.view === "context" && to.view === "context" && from.params.get("fact_id") && !to.params.get("fact_id")) {
    return { parentHash: fromBack.parentHash, backSteps: 0 };
  }

  const fromNav = activeJournalNavKey(from);
  const toNav = activeJournalNavKey(to);
  if (fromNav === toNav) {
    return { parentHash: from.hash, backSteps: 1 };
  }

  return EMPTY_BACK;
}

export function resolveJournalBackTarget(
  route: ParsedRoute,
  fallbackHash?: string,
): { mode: "history" } | { mode: "navigate"; hash: string } {
  if (route.back?.parentHash && route.back.backSteps === 1) {
    return { mode: "history" };
  }
  if (route.back?.parentHash) {
    return { mode: "navigate", hash: route.back.parentHash };
  }
  const ext = externalJournalNavKey(route);
  return { mode: "navigate", hash: fallbackHash || (ext ? JOURNAL_NAV_HASH[ext] : "#/journal/overview") };
}

function readHistoryBack(): JournalBackState | null {
  if (typeof window === "undefined") return null;
  try {
    const state = window.history.state as { __lkBack?: unknown } | null;
    const raw = state?.__lkBack as Partial<JournalBackState> | undefined;
    if (
      raw &&
      typeof raw === "object" &&
      (raw.parentHash === null || typeof raw.parentHash === "string") &&
      typeof raw.backSteps === "number"
    ) {
      return { parentHash: raw.parentHash, backSteps: raw.backSteps };
    }
  } catch {
    // Ignore history access errors
  }
  return null;
}

function writeHistoryBack(back: JournalBackState): void {
  if (typeof window === "undefined") return;
  try {
    const current =
      window.history.state && typeof window.history.state === "object"
        ? (window.history.state as Record<string, unknown>)
        : {};
    window.history.replaceState({ ...current, __lkBack: back }, "");
  } catch {
    // Ignore history replaceState errors
  }
}

let lastNavWasPush = false;

export function navigateTo(hash: string): void {
  const target = hash.startsWith("#") ? hash : `#${hash}`;
  if (window.location.hash !== target) {
    lastNavWasPush = true;
    window.location.hash = target;
  }
}

/** 换视图、页签或日期时回到顶部；只改选中项之类的参数不算换页。 */
function scrollKey(route: ParsedRoute): string {
  return `${route.mode}/${route.view}?tab=${route.params.get("tab") ?? ""}&date=${route.params.get("date") ?? ""}&section=${route.params.get("section") ?? ""}`;
}

export function useHashRoute(): ParsedRoute {
  const [route, setRoute] = useState<ParsedRoute>(() => {
    const redirect = resolveLegacyHash(window.location.hash);
    if (redirect && window.location.hash !== redirect) {
      window.history.replaceState(window.history.state, "", redirect);
    }
    const parsed = parseHash(window.location.hash);
    return { ...parsed, back: readHistoryBack() ?? EMPTY_BACK };
  });
  const scrollKeyRef = useRef<string | null>(null);
  const previousRouteRef = useRef<ParsedRoute>(route);
  const previousBackRef = useRef<JournalBackState>(route.back ?? EMPTY_BACK);
  const positions = useRef(new Map<string, number>());

  useEffect(() => {
    let cleanupScrollWatch: (() => void) | null = null;
    const sync = () => {
      cleanupScrollWatch?.();
      cleanupScrollWatch = null;
      const navWasPush = lastNavWasPush;
      lastNavWasPush = false;
      const redirect = resolveLegacyHash(window.location.hash);
      if (redirect && window.location.hash !== redirect) {
        window.history.replaceState(window.history.state, "", redirect);
      }
      const next = parseHash(window.location.hash);
      const key = scrollKey(next);
      const existingBack = readHistoryBack();
      if (previousRouteRef.current.hash === next.hash) {
        if (!existingBack) {
          writeHistoryBack(previousBackRef.current);
        }
        scrollKeyRef.current = key;
        return;
      }

      const saved = positions.current;
      saved.set(previousRouteRef.current.hash, window.scrollY);
      if (saved.size > 80) saved.delete(saved.keys().next().value!);

      const isPush = navWasPush || !existingBack;
      const nextBack =
        existingBack ?? classifyJournalTransition(previousRouteRef.current, next, previousBackRef.current);
      if (!existingBack) {
        writeHistoryBack(nextBack);
      }
      previousRouteRef.current = next;
      previousBackRef.current = nextBack;

      const y = isPush ? undefined : saved.get(next.hash);
      const isDetailPush =
        isPush &&
        (next.params.has("id") ||
          next.params.has("agent") ||
          next.params.has("topic") ||
          next.params.has("fact_id"));
      if (y !== undefined || scrollKeyRef.current !== key || next.params.has("id") || isDetailPush) {
        window.scrollTo(0, 0);
        if (y) {
          const observer = new ResizeObserver(() => {
            if (previousRouteRef.current.hash !== next.hash) return cleanup();
            window.scrollTo(0, y);
            if (Math.abs(window.scrollY - y) < 2) cleanup();
          });
          const timer = window.setTimeout(() => cleanup(), 1800);
          const onUserInput = () => cleanup();
          const cleanup = () => {
            observer.disconnect();
            window.clearTimeout(timer);
            window.removeEventListener("wheel", onUserInput);
            window.removeEventListener("touchstart", onUserInput);
            window.removeEventListener("keydown", onUserInput);
          };
          window.addEventListener("wheel", onUserInput, { passive: true, once: true });
          window.addEventListener("touchstart", onUserInput, { passive: true, once: true });
          window.addEventListener("keydown", onUserInput, { passive: true, once: true });
          observer.observe(document.body);
          cleanupScrollWatch = cleanup;
        }
      }
      scrollKeyRef.current = key;
      setRoute({ ...next, back: nextBack });
    };
    sync();
    window.addEventListener("hashchange", sync);
    return () => {
      cleanupScrollWatch?.();
      window.removeEventListener("hashchange", sync);
    };
  }, []);

  return route;
}
