import { useEffect, useRef, useState } from "react";

export type AppMode = "journal" | "console";

export type JournalView = "overview" | "context" | "ask" | "timeline" | "agents" | "todos" | "projects" | "conversations" | "dialogues" | "people" | "review" | "settings";
export type ConsoleView = "overview" | "models" | "capture" | "agents" | "devices" | "system";

export interface ParsedRoute {
  mode: AppMode;
  view: string;
  params: URLSearchParams;
  hash: string;
}

const JOURNAL_VIEWS = new Set<string>(["overview", "context", "ask", "timeline", "agents", "todos", "projects", "conversations", "dialogues", "people", "review", "settings"]);
const CONSOLE_VIEWS = new Set<string>(["overview", "models", "capture", "agents", "devices", "system"]);

function buildHash(path: string, params?: URLSearchParams): string {
  const qs = params ? params.toString() : "";
  return `#${path}${qs ? `?${qs}` : ""}`;
}

function captureDestination(params: URLSearchParams): string {
  if (params.get("tab") === "asr" || params.get("tab") === "voice") {
    return buildHash("/console/models", params);
  }
  params.set("tab", "devices");
  params.set("section", "capture");
  return buildHash("/console/devices", params);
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

  // Already canonical?
  const parts = rawPath.split("/").filter(Boolean);
  if (parts[0] === "journal") {
    const v = parts[1] || "overview";
    if (v === "projects" && params.has("selected") && !params.has("id")) {
      const next = new URLSearchParams({ tab: "handoff" });
      const selected = params.get("selected") ?? "";
      if (/^\d+$/.test(selected)) next.set("entity_id", selected);
      else if (selected) next.set("entity", selected);
      return buildHash("/journal/context", next);
    }
    if (v === "projects" && params.has("selected") && !params.has("id")) {
      const selected = params.get("selected");
      const next = new URLSearchParams({ tab: "handoff" });
      if (selected) next.set(/^\d+$/.test(selected) ? "entity_id" : "entity", selected);
      return buildHash("/journal/context", next);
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
    if (v === "capture") return captureDestination(params);
    if (v === "devices" && params.get("tab") === "capture") return captureDestination(params);
    if (v === "models" && (params.get("tab") === "llm" || parts[2] === "llm")) {
      params.delete("tab");
      return buildHash("/journal/settings", params);
    }
    return CONSOLE_VIEWS.has(v) ? null : buildHash("/console/overview", params);
  }

  // Legacy route mappings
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
    case "llm":
      return buildHash("/journal/settings", params);
    case "models":
      if (parts[1] === "llm" || params.get("tab") === "llm") {
        params.delete("tab");
        return buildHash("/journal/settings", params);
      }
      if (parts[1]) params.set("tab", parts[1]);
      return buildHash("/console/models", params);
    case "sources":
    case "asr":
    case "voice":
      params.set("tab", parts[0]);
      return captureDestination(params);
    case "agents":
      return buildHash("/console/agents", params);
    case "devices": {
      if (!params.get("tab")) params.set("tab", "devices");
      return buildHash("/console/devices", params);
    }
    case "access": {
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
  const defaultView = "overview";
  const view = parts[1] || defaultView;
  return {
    mode,
    view,
    params: new URLSearchParams(query),
    hash: canonical,
  };
}

export function navigateTo(hash: string): void {
  const target = hash.startsWith("#") ? hash : `#${hash}`;
  if (window.location.hash !== target) {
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
      window.history.replaceState(null, "", redirect);
    }
    return parseHash(window.location.hash);
  });
  const scrollKeyRef = useRef<string | null>(null);

  useEffect(() => {
    const sync = () => {
      const redirect = resolveLegacyHash(window.location.hash);
      if (redirect && window.location.hash !== redirect) {
        window.history.replaceState(null, "", redirect);
      }
      const next = parseHash(window.location.hash);
      const key = scrollKey(next);
      if (scrollKeyRef.current !== null && scrollKeyRef.current !== key) {
        window.scrollTo(0, 0);
      }
      scrollKeyRef.current = key;
      setRoute(next);
    };
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  return route;
}
