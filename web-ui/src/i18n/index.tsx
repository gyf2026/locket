import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { errorText, LANG_KEY, tb as translateBackend, type Lang } from "./backend";
import { detectLang } from "../lib/lang";

export type { Lang } from "./backend";

let cachedEnDict: Record<string, string> | null = null;
let loadingEnDict: Promise<Record<string, string>> | null = null;

export function loadEnDict(): Promise<Record<string, string>> {
  if (cachedEnDict) return Promise.resolve(cachedEnDict);
  if (!loadingEnDict) {
    loadingEnDict = import("./zh_en").then((mod) => {
      cachedEnDict = mod.UI_DICT;
      return mod.UI_DICT;
    });
  }
  return loadingEnDict;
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
  /** 把错误对象转成当前语言的说明(按稳定错误码兜底)。 */
  te: (err: unknown) => string;
}

const I18nContext = createContext<I18nContextValue | null>(null);

export function I18nProvider({ children }: { children: React.ReactNode }) {
  const [lang, setLangState] = useState<Lang>(detectLang);
  const [dictReady, setDictReady] = useState<boolean>(() => cachedEnDict !== null);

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
    if (lang === "en" && !cachedEnDict) {
      let active = true;
      void loadEnDict().then(() => {
        if (active) setDictReady(true);
      });
      return () => {
        active = false;
      };
    }
  }, [lang]);

  const t = useCallback(
    (key: string, ...args: Array<string | number>) => {
      const dict = dictReady ? cachedEnDict : null;
      const resolved = lang === "en" && dict && Object.prototype.hasOwnProperty.call(dict, key) ? dict[key] : key;
      return formatMessage(resolved, args);
    },
    [lang, dictReady],
  );

  const tb = useCallback((text: string) => translateBackend(text, lang), [lang]);

  const te = useCallback((err: unknown) => errorText(err, lang), [lang]);

  const value = useMemo<I18nContextValue>(
    () => ({ lang, setLang, toggleLang, t, tb, te }),
    [lang, setLang, toggleLang, t, tb, te],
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
