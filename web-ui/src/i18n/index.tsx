import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { errorText, LANG_KEY, tb as translateBackend, type Lang } from "./backend";
import { detectLang } from "../lib/lang";
import { UI_DICT } from "./zh_en";

export type { Lang } from "./backend";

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
