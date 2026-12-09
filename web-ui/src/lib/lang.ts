// 界面语言与请求语言共用的一处定义:本地存储的键、初始检测和 Accept-Language 取值。
export type Lang = "zh" | "en";

export const LANG_KEY = "locket-lang";

export function detectLang(): Lang {
  try {
    const saved = localStorage.getItem(LANG_KEY);
    if (saved === "zh" || saved === "en") return saved;
  } catch {
    // 读不到本地存储时按浏览器语言判断
  }
  if (typeof navigator !== "undefined") {
    return (navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en";
  }
  return "zh";
}

export function acceptLanguage(lang: Lang): string {
  return lang === "en" ? "en-US,en;q=0.9" : "zh-CN,zh;q=0.9";
}
