type Location = "local" | "auto" | "remote" | "online";

const routes: Record<Location, string[]> = {
  local: ["local"],
  auto: ["local"],
  remote: ["lan", "tailscale", "public", "custom"],
  online: ["public", "custom"],
};

// Never give a remote client a loopback URL, or a cloud client a private LAN URL.
export function connectionChoices<T extends { via: string; available: boolean }>(
  location: Location, options: T[],
): T[] {
  return routes[location].flatMap(via => options.filter(option => option.via === via && option.available));
}

export function isAgentCredential(token: { scopes: string[]; device?: unknown; client?: string; revoked?: unknown }) {
  return token.client !== "recorder" && !token.revoked && !token.device && !token.scopes.includes("owner");
}

const reports = ["work:write", "memory:write", "commitments:write", "profile:write"];
const queries = reports.map(scope => scope.replace(":write", ":read"));

export const agentPresets = [
  { label: "仅上报", scopes: reports },
  { label: "仅查询", scopes: queries },
  { label: "双向读写", scopes: [...reports, ...queries] },
  { label: "共享待办", scopes: ["commitments:read", "commitments:write"] },
];

export function agentManagerScopes(available: string[]) {
  return available.filter(scope => scope !== "owner" && scope !== "transcript:write");
}

export function toggleAgentScope(scopes: string[], key: string) {
  const next = new Set(scopes);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  if (!next.has("admin")) next.delete("delete:any");
  if (![...next].some(s => /^(work|memory|profile|commitments|transcript):read$/.test(s))) {
    next.delete("sync:initial");
  }
  return [...next];
}
