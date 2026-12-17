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

export function isAgentCredential(token: { scopes: string[]; device?: unknown; revoked?: unknown }) {
  return !token.revoked && !token.device && !token.scopes.includes("owner");
}
