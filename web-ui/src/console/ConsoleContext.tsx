import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { useConfirm } from "../components/ConfirmDialog";
import { useI18n } from "../i18n";
import type { ManagementInfo, SessionInfo } from "../lib/types";

export interface ConsoleContextValue {
  session: SessionInfo | null;
  management: ManagementInfo | null;
  isOwner: boolean;
  isAdmin: boolean;
  hasScope: (scope: string) => boolean;
  managerScopes: string[];
  hasDirty: boolean;
  registerDirty: (key: string, dirty: boolean) => void;
  clearAllDirty: () => void;
  confirmLeaveIfDirty: (proceed: () => void) => void;
  discardRevision: number;
  announce: (message: string) => void;
  announcement: string;
}

const ConsoleContext = createContext<ConsoleContextValue | null>(null);

export function ConsoleProvider({
  session,
  management,
  children,
}: {
  session: SessionInfo | null;
  management: ManagementInfo | null;
  children: ReactNode;
}) {
  const { t } = useI18n();
  const confirm = useConfirm();
  const dirtyKeysRef = useRef<Set<string>>(new Set());
  const [hasDirty, setHasDirty] = useState(false);
  const [discardRevision, setDiscardRevision] = useState(0);
  const [announcement, setAnnouncement] = useState("");
  const lastAnnouncementRef = useRef("");

  const isOwner = Boolean(management?.owner ?? session?.can_set_password);
  const isAdmin = isOwner || Boolean(management?.scopes.includes("admin"));

  const hasScope = useCallback(
    (scope: string) => isOwner || Boolean(management?.scopes.includes(scope)),
    [isOwner, management?.scopes],
  );

  const registerDirty = useCallback((key: string, dirty: boolean) => {
    const set = dirtyKeysRef.current;
    const had = set.has(key);
    if (dirty && !had) {
      set.add(key);
      setHasDirty(set.size > 0);
    } else if (!dirty && had) {
      set.delete(key);
      setHasDirty(set.size > 0);
    }
  }, []);

  const clearAllDirty = useCallback(() => {
    if (dirtyKeysRef.current.size === 0) return;
    dirtyKeysRef.current.clear();
    setHasDirty(false);
  }, []);

  const confirmLeaveIfDirty = useCallback(
    (proceed: () => void) => {
      if (dirtyKeysRef.current.size === 0) {
        proceed();
        return;
      }
      void confirm({
        title: t("有未保存的修改"),
        message: t("当前表单包含尚未保存的修改。是否放弃修改并离开？"),
        confirmLabel: t("放弃修改"),
        cancelLabel: t("继续编辑"),
        danger: true,
      }).then((discard) => {
        if (!discard) return;
        dirtyKeysRef.current.clear();
        setHasDirty(false);
        setDiscardRevision((n) => n + 1);
        proceed();
      });
    },
    [confirm, t],
  );

  const announce = useCallback((message: string) => {
    const trimmed = message.trim();
    if (!trimmed || trimmed === lastAnnouncementRef.current) return;
    lastAnnouncementRef.current = trimmed;
    setAnnouncement(trimmed);
  }, []);

  const value = useMemo<ConsoleContextValue>(
    () => ({
      session,
      management,
      isOwner,
      isAdmin,
      hasScope,
      managerScopes: management?.manager_scopes ?? [],
      hasDirty,
      registerDirty,
      clearAllDirty,
      confirmLeaveIfDirty,
      discardRevision,
      announce,
      announcement,
    }),
    [
      session,
      management,
      isOwner,
      isAdmin,
      hasScope,
      hasDirty,
      registerDirty,
      clearAllDirty,
      confirmLeaveIfDirty,
      discardRevision,
      announce,
      announcement,
    ],
  );

  return <ConsoleContext.Provider value={value}>{children}</ConsoleContext.Provider>;
}

const FALLBACK_CONTEXT: ConsoleContextValue = {
  session: null,
  management: null,
  isOwner: false,
  isAdmin: false,
  hasScope: () => false,
  managerScopes: [],
  hasDirty: false,
  registerDirty: () => {},
  clearAllDirty: () => {},
  confirmLeaveIfDirty: (proceed) => proceed(),
  discardRevision: 0,
  announce: () => {},
  announcement: "",
};

export function useConsole(): ConsoleContextValue {
  return useContext(ConsoleContext) ?? FALLBACK_CONTEXT;
}
