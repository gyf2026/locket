import { useEffect, useState } from "react";

export type ThemePreference = "system" | "light" | "dark";
export type ResolvedTheme = "light" | "dark";

const THEME_KEY = "locket-theme";

export function getStoredTheme(): ThemePreference {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === "light" || saved === "dark" || saved === "system") return saved;
  } catch {
    // Ignore storage errors
  }
  return "system";
}

export function resolveTheme(pref: ThemePreference): ResolvedTheme {
  if (pref === "light" || pref === "dark") return pref;
  if (typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)").matches) {
    return "dark";
  }
  return "light";
}

export function applyTheme(pref: ThemePreference): ResolvedTheme {
  const resolved = resolveTheme(pref);
  if (typeof document !== "undefined") {
    document.documentElement.dataset.theme = resolved;
  }
  return resolved;
}

export function useTheme() {
  const [preference, setPreferenceState] = useState<ThemePreference>(() => getStoredTheme());
  const [resolved, setResolved] = useState<ResolvedTheme>(() => applyTheme(getStoredTheme()));

  useEffect(() => {
    setResolved(applyTheme(preference));
    try {
      localStorage.setItem(THEME_KEY, preference);
    } catch {
      // Ignore storage errors
    }
  }, [preference]);

  useEffect(() => {
    if (preference !== "system" || !window.matchMedia) return;
    const mql = window.matchMedia("(prefers-color-scheme: dark)");
    const onChange = () => setResolved(applyTheme("system"));
    mql.addEventListener("change", onChange);
    return () => mql.removeEventListener("change", onChange);
  }, [preference]);

  const cycleTheme = () => {
    setPreferenceState((prev) => (prev === "system" ? "light" : prev === "light" ? "dark" : "system"));
  };

  return {
    themePreference: preference,
    resolvedTheme: resolved,
    setThemePreference: setPreferenceState,
    cycleTheme,
  };
}
