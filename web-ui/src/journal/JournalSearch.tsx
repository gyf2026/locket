import { Squirrel } from "../components/Squirrel";
import { useCallback, useEffect, useRef, useState } from "react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { SkeletonList } from "../components/Skeleton";
import { TurnReading } from "./TurnReading";
import { useJournalNav } from "./JournalNavContext";
import { factHash, type OpenMemory } from "./journalContent";

const scopes = ["facts", "memory", "sources"] as const;
const paths = ["context/facts", "search", "search/sources"] as const;
type Hit = { id: string | number; time?: string; event_at?: string; source?: string; statement?: string; text?: string; body?: string };
type Page = { items?: Hit[]; hits?: Hit[]; has_more?: boolean };
interface ScopeState {
  loading: boolean;
  error: boolean;
  page: Page | null;
}

export function JournalSearch({ params, openMemory }: {params: URLSearchParams; openMemory: OpenMemory}) {
  const { lang, t } = useI18n();
  const { drillTo } = useJournalNav();
  const active = useViewActive();
  const q = params.get("q") ?? "";
  const offset = Math.max(0, Number(params.get("offset")) || 0);
  const scope = scopes.find(key => key === params.get("scope"));
  const [states, setStates] = useState<ScopeState[]>(() =>
    scopes.map(() => ({ loading: true, error: false, page: null })),
  );
  const controllersRef = useRef<Array<AbortController | null>>([null, null, null]);
  const labels = [t("事实"), t("记忆与转写"), t("原始材料与已启用来源")];

  const fetchScope = useCallback(
    (index: number, clearPage: boolean) => {
      controllersRef.current[index]?.abort();
      const abort = new AbortController();
      controllersRef.current[index] = abort;
      const query = new URLSearchParams({ q, limit: "15", offset: String(offset) });
      if (offset) query.set("cursor", "o:" + offset);

      setStates((prev) =>
        prev.map((s, idx) =>
          idx === index ? { loading: true, error: false, page: clearPage ? null : s.page } : s,
        ),
      );

      void apiGet<Page>(`/api/admin/${paths[index]}?${query}`, abort.signal)
        .then((res) => {
          if (abort.signal.aborted) return;
          setStates((prev) =>
            prev.map((s, idx) => (idx === index ? { loading: false, error: false, page: res } : s)),
          );
        })
        .catch(() => {
          if (abort.signal.aborted) return;
          setStates((prev) =>
            prev.map((s, idx) => (idx === index ? { loading: false, error: true, page: null } : s)),
          );
        });
    },
    [q, offset],
  );

  useEffect(() => {
    if (!active) return;
    scopes.forEach((sc, index) => {
      if (scope && scope !== sc) {
        controllersRef.current[index]?.abort();
        controllersRef.current[index] = null;
        setStates((prev) =>
          prev.map((s, idx) => (idx === index ? { loading: false, error: false, page: null } : s)),
        );
        return;
      }
      fetchScope(index, true);
    });

    return () => {
      controllersRef.current.forEach((ctrl, idx) => {
        ctrl?.abort();
        controllersRef.current[idx] = null;
      });
    };
  }, [active, scope, fetchScope]);

  const go = (filter: string, start = 0) => navigateTo("#/journal/timeline?" +
    new URLSearchParams({ global: "1", q, scope: filter, offset: String(Math.max(0, start)) }));

  return <section className="space-y-4">
    <h1 className="font-editorial border-b border-[var(--border-hairline)] pb-3 text-2xl font-semibold wrap-anywhere"><Squirrel pose="search" busy={states.some(s => s.loading)} />{t("搜索")} · {q}</h1>
    <div className="flex flex-wrap gap-2">{["", ...scopes].map((key, i) =>
      <Button key={key} size="sm" variant={(scope || "") === key ? "primary" : "default"} aria-pressed={(scope || "") === key} onClick={() => go(key)}>
        {i ? labels[i - 1] : t("全部")}
      </Button>)}</div>
    {states.map((state, i) => {
      if (scope && scopes[i] !== scope) return null;
      const items = state.page?.hits ?? state.page?.items ?? [];
      return <section key={scopes[i]} className="lk-card space-y-3 p-4">
        <h2 className="m-0 text-base font-semibold">{labels[i]}</h2>
        {state.loading && !state.page ? (
          <SkeletonList count={1} />
        ) : state.error ? (
          <Banner tone="warn" actions={<Button size="sm" onClick={() => fetchScope(i, true)}>{t("重试")}</Button>}>
            {t("查询失败")}
          </Banner>
        ) : !items.length ? (
          <EmptyState title={t("没有匹配的记录")} className="py-4" />
        ) : items.map(hit =>
          <div key={hit.id} className="border-t border-[var(--border-hairline)] pt-2">
            <p className="text-xs text-[var(--text-muted)]">
              {fmtTime(hit.time || hit.event_at, lang)}
              {hit.source ? ` · ${hit.source}` : ""}
            </p>
            {i === 2 ? <TurnReading body={hit.body} /> :
              <button type="button" className="w-full cursor-pointer text-left hover:underline" onClick={() => i === 0 ?
                drillTo(factHash(Number(hit.id))) : openMemory(String(hit.id))}>
                <TurnReading body={hit.statement || hit.text} />
              </button>}
          </div>)}
        {!state.error && (
          <div className="flex gap-2">
            {!!offset && <Button size="sm" disabled={state.loading} onClick={() => go(scope ?? scopes[i], Math.max(0, offset - 15))}>{t("上一页")}</Button>}
            {(state.page?.has_more ?? items.length === 15) && (
              <Button size="sm" disabled={state.loading} onClick={() => go(scopes[i], offset + 15)}>
                {scope ? t("下一页") : `${t("下一页")} (${labels[i]})`}
              </Button>
            )}
          </div>
        )}
      </section>;
    })}
  </section>;
}
