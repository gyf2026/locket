export interface CurrentEndpointOption {
  provider: string;
  providerLabel: string;
  baseUrl: string;
  isLocal: boolean;
  consent: boolean;
  hasKey: boolean;
  keyHint: string;
  label: string;
}

export interface ExistingEndpointLike {
  id: string;
  label: string;
  provider: string;
  base_url: string;
  host: string;
  is_local: boolean;
  consent: boolean;
  has_key: boolean;
  key_hint: string;
}

export interface SavedFallbackLike {
  enabled?: boolean;
  configured?: boolean;
  provider?: string;
  base_url?: string;
  model?: string;
  is_local?: boolean | null;
  local?: boolean;
  consent?: boolean;
  same_endpoint?: boolean;
  has_key?: boolean;
  key_hint?: string;
  key?: { set: boolean; hint: string };
  context_window?: number;
  output_tokens?: number;
}

export interface FallbackDraft {
  enabled: boolean;
  reuseExisting: boolean;
  reuseTarget: string; // "__current__" or existing endpoint id
  provider: string;
  baseUrl: string;
  apiKey: string;
  model: string;
  consent: boolean;
  contextWindow?: number;
  outputTokens?: number;
}

export interface FallbackPayload {
  enabled: boolean;
  reuse_endpoint?: string;
  provider?: string;
  base_url?: string | null;
  api_key?: string | null;
  model?: string;
  consent?: boolean;
  context_window?: number;
  output_tokens?: number;
}

export const CURRENT_ENDPOINT_ID = "__current__";

export function normalizeUrl(url: string): string {
  return (url || "").trim().replace(/\/+$/, "").toLowerCase();
}

export function isLikelyLocalUrl(url: string): boolean {
  return /^https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|host\.docker\.internal|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/i.test(
    (url || "").trim(),
  );
}

export function buildReuseOptions(
  currentEndpoint: CurrentEndpointOption | null,
  existingEndpoints: ExistingEndpointLike[],
): ExistingEndpointLike[] {
  const options: ExistingEndpointLike[] = [];
  const seen = new Set<string>();
  const add = (item: ExistingEndpointLike) => {
    const norm = normalizeUrl(item.base_url);
    const keySig = item.key_hint || (item.has_key ? "1" : "0");
    const sig = `${norm}|${item.provider || ""}|${keySig}`;
    if (item.id !== CURRENT_ENDPOINT_ID && !norm) return;
    if (norm && seen.has(sig)) return;
    if (norm) seen.add(sig);
    options.push(item);
  };
  if (currentEndpoint) {
    add({
      id: CURRENT_ENDPOINT_ID,
      label: currentEndpoint.label,
      provider: currentEndpoint.provider,
      base_url: currentEndpoint.baseUrl,
      host: (() => {
        try {
          return new URL(currentEndpoint.baseUrl).hostname;
        } catch {
          return "";
        }
      })(),
      is_local: currentEndpoint.isLocal,
      consent: currentEndpoint.consent,
      has_key: currentEndpoint.hasKey,
      key_hint: currentEndpoint.keyHint,
    });
  }
  for (const ep of existingEndpoints) {
    add(ep);
  }
  return options;
}

export function resolveFallbackDraft(
  draft: FallbackDraft,
  currentEndpoint: CurrentEndpointOption | null,
  existingEndpoints: ExistingEndpointLike[],
): FallbackDraft {
  if (!draft.enabled || !draft.reuseExisting) return draft;
  const reuseOptions = buildReuseOptions(currentEndpoint, existingEndpoints);
  if (reuseOptions.length === 0) {
    return { ...draft, reuseExisting: false };
  }
  if (!reuseOptions.some((o) => o.id === draft.reuseTarget)) {
    return { ...draft, reuseTarget: reuseOptions[0].id };
  }
  return draft;
}

export function initFallbackDraft(
  saved: SavedFallbackLike | null | undefined,
  existingEndpoints: ExistingEndpointLike[] = [],
  defaultProvider = "custom",
): FallbackDraft {
  const active = Boolean(saved && (saved.enabled ?? saved.configured) && saved.model);
  if (!active || !saved) {
    return {
      enabled: false,
      reuseExisting: true,
      reuseTarget: CURRENT_ENDPOINT_ID,
      provider: defaultProvider || "custom",
      baseUrl: "",
      apiKey: "",
      model: "",
      consent: false,
    };
  }
  const savedCtx = saved.context_window && saved.context_window > 0 ? saved.context_window : undefined;
  const savedOut = saved.output_tokens && saved.output_tokens > 0 ? saved.output_tokens : undefined;
  const limitFields = {
    ...(savedCtx ? { contextWindow: savedCtx } : {}),
    ...(savedOut ? { outputTokens: savedOut } : {}),
  };
  const savedUrl = normalizeUrl(saved.base_url || "");
  if (saved.same_endpoint) {
    return {
      enabled: true,
      reuseExisting: true,
      reuseTarget: CURRENT_ENDPOINT_ID,
      provider: saved.provider || defaultProvider || "custom",
      baseUrl: saved.base_url || "",
      apiKey: "",
      model: saved.model || "",
      consent: Boolean(saved.consent),
      ...limitFields,
    };
  }
  const matched = existingEndpoints.find(
    (ep) => normalizeUrl(ep.base_url) === savedUrl && (!saved.provider || ep.provider === saved.provider),
  );
  if (matched) {
    return {
      enabled: true,
      reuseExisting: true,
      reuseTarget: matched.id,
      provider: saved.provider || matched.provider || "custom",
      baseUrl: saved.base_url || matched.base_url || "",
      apiKey: "",
      model: saved.model || "",
      consent: Boolean(saved.consent || matched.consent),
      ...limitFields,
    };
  }
  return {
    enabled: true,
    reuseExisting: false,
    reuseTarget: CURRENT_ENDPOINT_ID,
    provider: saved.provider || "custom",
    baseUrl: saved.base_url || "",
    apiKey: "",
    model: saved.model || "",
    consent: Boolean(saved.consent),
    ...limitFields,
  };
}

export function buildFallbackPayload(draft: FallbackDraft): FallbackPayload {
  if (!draft.enabled) {
    return { enabled: false };
  }
  const limitFields = {
    ...(draft.contextWindow && draft.contextWindow > 0 ? { context_window: draft.contextWindow } : {}),
    ...(draft.outputTokens && draft.outputTokens > 0 ? { output_tokens: draft.outputTokens } : {}),
  };
  if (draft.reuseExisting) {
    return {
      enabled: true,
      reuse_endpoint: draft.reuseTarget === CURRENT_ENDPOINT_ID ? "primary" : draft.reuseTarget,
      model: draft.model.trim(),
      consent: draft.consent,
      ...limitFields,
    };
  }
  return {
    enabled: true,
    provider: draft.provider || "custom",
    base_url: draft.provider === "custom" ? draft.baseUrl.trim() || null : null,
    api_key: draft.apiKey.trim() || null,
    model: draft.model.trim(),
    consent: draft.consent,
    ...limitFields,
  };
}
