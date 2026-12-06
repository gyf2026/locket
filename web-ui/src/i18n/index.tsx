import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { tb as translateBackend, type Lang } from "./backend";
import { UI_DICT } from "./zh_en";

export type { Lang } from "./backend";

const LANG_KEY = "locket-lang";

function detectInitialLang(): Lang {
  try {
    const saved = localStorage.getItem(LANG_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    // Ignore storage errors
  }
  if (typeof navigator !== "undefined") {
    return (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en";
  }
  return "zh";
}

function formatMessage(template: string, args: Array<string | number>): string {
  if (!args.length) return template;
  return template.replace(/\{(\d+)\}/g, (match, indexStr) => {
    const idx = Number(indexStr);
    return args[idx] === undefined ? match : String(args[idx]);
  });
}

export interface I18nContextValue {
  lang: Lang;
  setLang: (next: Lang) => void;
  toggleLang: () => void;
  t: (key: string, ...args: Array<string | number>) => string;
  tb: (text: string) => string;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>(detectInitialLang);

  const setLang = useCallback((next: Lang) => {
    setLangState(next);
    try {
      localStorage.setItem(LANG_KEY, next);
    } catch {
      // Ignore storage errors
    }
  }, []);

  const toggleLang = useCallback(() => {
    setLang(lang === "en" ? "zh" : "en");
  }, [lang, setLang]);

  useEffect(() => {
    document.documentElement.lang = lang === "en" ? "en" : "zh-CN";
  }, [lang]);

  const t = useCallback(
    (key: string, ...args: Array<string | number>) => {
      const resolved = lang === "en" && Object.prototype.hasOwnProperty.call(UI_DICT, key) ? UI_DICT[key] : key;
      return formatMessage(resolved, args);
    },
    [lang],
  );

  const tb = useCallback((text: string) => translateBackend(text, lang), [lang]);

  const value = useMemo<I18nContextValue>(
    () => ({ lang, setLang, toggleLang, t, tb }),
    [lang, setLang, toggleLang, t, tb],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) {
    throw new Error("useI18n must be used within an I18nProvider");
  }
  return ctx;
}
