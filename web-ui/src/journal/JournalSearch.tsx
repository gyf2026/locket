import { useEffect, useState } from "react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { Button } from "../components/Button";
import { useViewActive } from "../components/KeepAlive";
import { TurnReading } from "./TurnReading";
import { factHash, type OpenMemory } from "./journalContent";

const scopes = ["facts", "memory", "sources"] as const;
type Hit = { id: string | number; time?: string; event_at?: string; source?: string; statement?: string; text?: string; body?: string };
type Page = { items?: Hit[]; hits?: Hit[]; has_more?: boolean };

export function JournalSearch({ params, openMemory }: {params: URLSearchParams; openMemory: OpenMemory}) {
  const { lang, t } = useI18n();
  const active = useViewActive();
  const q = params.get("q") ?? "";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const scope = scopes.find(key => key === params.get("scope"));
  const [pages, setPages] = useState<(Page | null)[]>([]);
  const [retry, setRetry] = useState(0);
  const labels = lang === "en" ? ["Facts","Memories and transcripts","Original materials and enabled sources"] :
    ["事实","记忆与转写","原始材料与已启用来源"];
  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    const query = new URLSearchParams({q, limit:"15", offset:String(offset)});
    if (offset) query.set("cursor", "o:" + offset);
    setPages([]);
    Promise.all(["context/facts", "search", "search/sources"].map((path, index) =>
      scope && scope !== scopes[index] ? Promise.resolve({}) :
        apiGet<Page>(`/api/admin/${path}?${query}`,abort.signal).catch(() => null)
    )).then(result => { if (!abort.signal.aborted) setPages(result); });
    return () => abort.abort();
  }, [active, q, offset, scope, retry]);
  const go = (filter: string, start = 0) => navigateTo("#/journal/timeline?" +
    new URLSearchParams({global:"1",q,scope:filter,offset:String(start)}));
  return <section className="space-y-4">
    <h2 className="wrap-anywhere">{t("搜索")} · {q}</h2>
    <div className="flex flex-wrap gap-2">{["", ...scopes].map((key,i) =>
      <Button key={key} variant={(scope || "") === key ? "primary" : "default"} onClick={() => go(key)}>{i ? labels[i-1] : t("全部")}</Button>)}</div>
    {!pages.length && <p role="status">{t("读取中…")}</p>}
    {pages.map((page,i) => {
      if (scope && scopes[i] !== scope) return null;
      const items = page?.hits ?? page?.items ?? [];
      return <section key={i} className="lk-card space-y-3 p-4">
        <h3>{labels[i]}</h3>
        {!page ? <div role="alert">{lang === "en" ? "Search failed" : "查询失败"} <Button onClick={() => setRetry(n => n+1)}>{t("重试")}</Button></div> :
          !items.length ? <p>{t("没有匹配的记录")}</p> : items.map(hit =>
          <div key={hit.id} className="border-t border-[var(--border-hairline)] pt-2">
            <p className="text-xs text-[var(--text-muted)]">{fmtTime(hit.time || hit.event_at, lang)} · {hit.source}</p>
            {i === 2 ? <TurnReading body={hit.body} /> :
              <button type="button" className="w-full text-left hover:underline" onClick={() => i === 0 ?
                navigateTo(factHash(Number(hit.id))) : openMemory(String(hit.id))}>
                <TurnReading body={hit.statement || hit.text} />
              </button>}
          </div>)}
        <div className="flex gap-2">
          {!!offset && <Button onClick={() => go(scopes[i],offset-15)}>{t("上一页")}</Button>}
          {(page?.has_more ?? items.length === 15) && <Button onClick={() => go(scopes[i],offset+15)}>{t("下一页")}</Button>}
        </div>
      </section>;
    })}
  </section>;
}
