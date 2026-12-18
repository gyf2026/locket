import { createContext, useContext, useMemo, type ReactNode } from "react";
import {
  activeJournalNavKey,
  externalJournalNavKey,
  navigateTo,
  resolveJournalBackTarget,
  withJournalNav,
  type JournalNavKey,
  type ParsedRoute,
} from "../router";

export interface JournalNavContextValue {
  activeNav: JournalNavKey | null;
  externalNav: JournalNavKey | null;
  hasBack: boolean;
  drillHref: (targetHash: string) => string;
  drillTo: (targetHash: string) => void;
  goBack: (fallbackHash?: string) => void;
}

const DEFAULT_VALUE: JournalNavContextValue = {
  activeNav: null,
  externalNav: null,
  hasBack: false,
  drillHref: (targetHash) => targetHash,
  drillTo: (targetHash) => navigateTo(targetHash),
  goBack: (fallbackHash = "#/journal/overview") => navigateTo(fallbackHash),
};

const JournalNavContext = createContext<JournalNavContextValue>(DEFAULT_VALUE);

export function JournalNavProvider({ route, children }: { route: ParsedRoute; children: ReactNode }) {
  const value = useMemo<JournalNavContextValue>(() => {
    const activeNav = activeJournalNavKey(route);
    const externalNav = externalJournalNavKey(route);
    const hasBack = Boolean(route.back?.parentHash || externalNav);
    const drillHref = (targetHash: string) => withJournalNav(targetHash, activeNav);
    const drillTo = (targetHash: string) => navigateTo(drillHref(targetHash));
    const goBack = (fallbackHash?: string) => {
      const target = resolveJournalBackTarget(route, fallbackHash);
      if (target.mode === "history") {
        window.history.back();
        return;
      }
      navigateTo(target.hash);
    };
    return { activeNav, externalNav, hasBack, drillHref, drillTo, goBack };
  }, [route]);

  return <JournalNavContext.Provider value={value}>{children}</JournalNavContext.Provider>;
}

export function useJournalNav(): JournalNavContextValue {
  return useContext(JournalNavContext);
}
