import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { AnimatePresence, m } from "motion/react";
import { ArrowRight, PenLine, Search, X } from "lucide-react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { CONSOLE_FEATURE_MODULES, CONSOLE_NAV, CONSOLE_TABS, JOURNAL_NAV } from "../lib/nav";
import { useFocusTrap } from "../lib/focusTrap";
import { EASE_APPLE, SPRING_OVERLAY } from "../lib/motion";
import { buildPaletteEntries, resolveActiveIndex, stepActiveIndex } from "../lib/commandPaletteModel";
import { useBackdropClose, useOverlayLayer, useScrollLock } from "../lib/overlay";
import { navigateTo } from "../router";
import { Badge } from "./Badge";

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onNewNote?: () => void;
}

interface PaletteHit {
  id: number;
  type: string;
  statement: string;
  event_at: string;
}

interface NavCommand {
  id: string;
  label: string;
  subtitle: string;
  hash: string;
  keywords: string;
  icon: React.ReactNode;
}

export function CommandPalette({ open, onClose, onNewNote }: CommandPaletteProps) {
  const { t, lang } = useI18n();
  const consoleMode = window.location.hash.startsWith("#/console/");
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<PaletteHit[]>([]);
  const [failed, setFailed] = useState(false);
  const [searching, setSearching] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  // 页面与页签的名称来自 lib/nav.tsx,与侧栏保持一致。
  const commands = useMemo<NavCommand[]>(
    () => [
      ...JOURNAL_NAV.map((item) => ({
        id: item.hash,
        label: t(item.label),
        subtitle: t(item.group || "记忆仓库"),
        hash: item.hash,
        keywords: item.keywords,
        icon: item.icon,
      })),
      ...CONSOLE_NAV.map((item) => ({
        id: `console-root-${item.view}`,
        label: t(item.label),
        subtitle: t(item.group),
        hash: item.hash,
        keywords: item.keywords,
        icon: item.icon,
      })),
      ...CONSOLE_FEATURE_MODULES.flatMap((mod) => [
        {
          id: `console-mod-${mod.key}`,
          label: t(mod.label),
          subtitle: t("功能设置"),
          hash: mod.hash,
          keywords: mod.keywords,
          icon: mod.icon,
        },
        ...(mod.key === "models"
          ? CONSOLE_TABS.models.map((tab) => ({
              id: `console-models-${tab.tab}`,
              label: t(tab.label),
              subtitle: t(mod.label),
              hash: tab.hash,
              keywords: `${tab.keywords}`,
              icon: mod.icon,
            }))
          : mod.key === "devices"
            ? CONSOLE_TABS.devices.map((tab) => ({
                id: `console-devices-${tab.tab}`,
                label: t(tab.label),
                subtitle: t(mod.label),
                hash: tab.hash,
                keywords: `${tab.keywords}`,
                icon: mod.icon,
              }))
            : []),
      ]),
      ...[
        ["voice", "声纹管理", "voiceprint speaker 声纹 说话人"],
        ["esp32", "添加 ESP32", "esp32 配网 固件"],
        ["recorder", "通用录音", "recorder 录音 HTTP API"],
        ["phone", "手机或电脑浏览器", "phone 手机 二维码"],
      ].map(([tab, label, keywords]) => ({
        id: "terminal-" + tab, label: t(label), subtitle: t("终端接入管理"), keywords,
        hash: "#/console/devices?tab=" + tab, icon: CONSOLE_FEATURE_MODULES.find(m => m.key === "devices")?.icon,
      })),
      ...CONSOLE_TABS.system.map((tab) => ({
        id: `console-system-${tab.tab}`,
        label: t(tab.label),
        subtitle: t("系统与数据"),
        hash: tab.hash,
        keywords: tab.keywords,
        icon: CONSOLE_NAV[2].icon,
      })),
    ],
    [t],
  );

  useEffect(() => {
    if (!open) {
      setQuery("");
      setHits([]);
    }
  }, [open]);

  // 与弹窗、抽屉共用一套浮层规则：Esc 只关最上面一层、锁背景滚动、焦点留在面板里。
  const { level, isTop } = useOverlayLayer(open, () => onCloseRef.current());
  useScrollLock(open);
  useFocusTrap(open, panelRef, isTop);
  const backdrop = useBackdropClose(() => onCloseRef.current());

  useEffect(() => {
    if (!open) return;
    setFailed(false);
    const trimmed = query.trim();
    if (consoleMode || trimmed.length < 2) {
      setHits([]);
      setSearching(false);
      return;
    }
    setHits([]);
    const controller = new AbortController();
    setSearching(true);
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiGet<{ hits: PaletteHit[] }>(
          `/api/admin/context/facts?${new URLSearchParams({ q: trimmed, limit: "6" })}`,
          controller.signal,
        );
        if (!controller.signal.aborted) setHits(res.hits || []);
      } catch {
        if (!controller.signal.aborted) {
          setHits([]);
          setFailed(true);
        }
      } finally {
        if (!controller.signal.aborted) setSearching(false);
      }
    }, 200);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [open, query, consoleMode]);

  const filteredCommands = useMemo(() => {
    const q = query.trim().toLowerCase();
    const pages = consoleMode ? commands.filter(c => c.hash.startsWith("#/console/")) : commands;
    if (!q) return pages;
    return pages.filter(
      (cmd) =>
        cmd.label.toLowerCase().includes(q) ||
        cmd.subtitle.toLowerCase().includes(q) ||
        cmd.keywords.toLowerCase().includes(q),
    );
  }, [commands, query, consoleMode]);

  const go = useCallback((hash: string) => {
    navigateTo(hash);
    onCloseRef.current();
  }, []);

  const entrySpecs = useMemo(
    () =>
      buildPaletteEntries({
        consoleMode,
        hasNewNote: Boolean(onNewNote),
        query,
        factIds: hits.map((item) => item.id),
        commandIds: filteredCommands.map((cmd) => cmd.id),
      }),
    [consoleMode, onNewNote, query, hits, filteredCommands],
  );

  const entries = useMemo(() => {
    const hitMap = new Map(hits.map((item) => [`hit-${item.id}`, item]));
    const cmdMap = new Map(filteredCommands.map((cmd) => [cmd.id, cmd]));
    return entrySpecs.map((spec) => {
      if (spec.kind === "global-search") {
        return {
          key: spec.key,
          run: () => go(`#/journal/timeline?${new URLSearchParams({ global: "1", q: query.trim() })}`),
        };
      }
      if (spec.kind === "new-note") {
        return {
          key: spec.key,
          run: () => {
            onCloseRef.current();
            onNewNote?.();
          },
        };
      }
      if (spec.kind === "fact") {
        const item = hitMap.get(spec.key);
        return {
          key: spec.key,
          run: () => {
            if (!item) return;
            go(
              `#/journal/context?${new URLSearchParams({
                tab: "facts",
                fact_id: String(item.id),
              })}`,
            );
          },
        };
      }
      const cmd = cmdMap.get(spec.key);
      return {
        key: spec.key,
        run: () => {
          if (cmd) go(cmd.hash);
        },
      };
    });
  }, [entrySpecs, hits, filteredCommands, query, onNewNote, go]);

  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const itemRefs = useRef(new Map<string, HTMLButtonElement>());
  const keyboardNavRef = useRef(false);

  useEffect(() => {
    setSelectedKey(null);
  }, [open, query, consoleMode]);

  const clampedIndex = resolveActiveIndex(entrySpecs, selectedKey, query, consoleMode);

  useEffect(() => {
    if (!keyboardNavRef.current || clampedIndex < 0) return;
    keyboardNavRef.current = false;
    const key = entries[clampedIndex]?.key;
    if (key) itemRefs.current.get(key)?.scrollIntoView({ block: "nearest" });
  }, [clampedIndex, entries]);

  const setItemRef = (key: string) => (el: HTMLButtonElement | null) => {
    if (el) itemRefs.current.set(key, el);
    else itemRefs.current.delete(key);
  };

  const entryIndex = (key: string) => entries.findIndex((e) => e.key === key);

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (clampedIndex >= 0 && entries[clampedIndex]) {
      entries[clampedIndex].run();
      return;
    }
    const trimmed = query.trim();
    if (!consoleMode && trimmed) {
      go(`#/journal/timeline?${new URLSearchParams({ global: "1", q: trimmed })}`);
    }
  };

  const handleInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (entries.length === 0) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp" || e.key === "Home" || e.key === "End") {
      e.preventDefault();
      keyboardNavRef.current = true;
      const nextIdx = stepActiveIndex(clampedIndex, entrySpecs.length, e.key);
      setSelectedKey(entrySpecs[nextIdx]?.key ?? null);
    } else if (e.key === "Enter" && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (clampedIndex >= 0 && entries[clampedIndex]) {
        entries[clampedIndex].run();
      }
    }
  };

  return createPortal(
    <AnimatePresence>
      {open && (
        <m.div
          key="palette-backdrop"
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.15, ease: EASE_APPLE }}
          className="fixed inset-0 flex items-start justify-center bg-black/45 px-4 pt-16 sm:pt-24 backdrop-blur-md"
          data-overlay-level={level}
          role="dialog"
          aria-modal="true"
          aria-label={t("命令面板")}
          {...backdrop}
        >
          <m.div
            ref={panelRef}
            tabIndex={-1}
            initial={{ opacity: 0, scale: 0.97, y: -8 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98, y: -4 }}
            transition={SPRING_OVERLAY}
            className="lk-card w-full max-w-xl overflow-hidden rounded-2xl shadow-2xl outline-none"
          >
            <form
              onSubmit={handleSearchSubmit}
              className="flex items-center gap-2.5 border-b border-[var(--border-hairline)] px-4 py-3"
            >
              <Search className="h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
              <input
                ref={inputRef}
                type="text"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={handleInputKeyDown}
                placeholder={consoleMode ? t("查找设置，例如配网、声纹、备份…") : t("输入页面名称或关键词搜索记忆…")}
                className="min-w-0 flex-1 border-0 bg-transparent text-sm outline-none"
              />
              <button
                type="button"
                onClick={onClose}
                aria-label={t("关闭窗口")}
                className="lk-btn lk-btn-ghost rounded p-1"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            </form>

            <div className="max-h-[60vh] overflow-y-auto p-2 space-y-3">
              {!consoleMode && query.trim() && (() => {
                const idx = entryIndex("global-search");
                const isSelected = idx === clampedIndex;
                return (
                  <button
                    ref={setItemRef("global-search")}
                    type="button"
                    onMouseEnter={() => setSelectedKey("global-search")}
                    onClick={() => go(`#/journal/timeline?${new URLSearchParams({ global: "1", q: query.trim() })}`)}
                    className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm cursor-pointer transition-colors ${
                      isSelected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--bg-secondary)]"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      <Search className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                      <span>{t("按回车搜索「{0}」", query.trim())}</span>
                    </span>
                    <ArrowRight className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
                  </button>
                );
              })()}
              {!consoleMode && onNewNote && (() => {
                const idx = entryIndex("new-note");
                const isSelected = idx === clampedIndex;
                return (
                  <button
                    ref={setItemRef("new-note")}
                    type="button"
                    onMouseEnter={() => setSelectedKey("new-note")}
                    onClick={() => {
                      onClose();
                      onNewNote();
                    }}
                    className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm cursor-pointer transition-colors ${
                      isSelected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--bg-secondary)]"
                    }`}
                  >
                    <span className="flex items-center gap-2.5">
                      <PenLine className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                      <span className="font-medium text-[var(--text-primary)]">{t("记一条新记忆")}</span>
                    </span>
                    <span className="text-xs text-[var(--text-muted)]">{t("网页手记")}</span>
                  </button>
                );
              })()}

              {failed && (
                <p
                  role="alert"
                  className="mx-2 rounded-lg border border-[var(--bad-border)] bg-[var(--bad-bg)] px-3 py-2 text-xs text-[var(--bad-fg)]"
                >
                  {lang === "en" ? "Fact preview failed" : "事实预览加载失败"}
                </p>
              )}
              {(hits.length > 0 || searching) && (
                <div>
                  <div className="px-3 py-1 text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                    {lang === "en" ? "Fact preview" : "事实预览"} {searching ? `· ${t("读取中…")}` : ""}
                  </div>
                  <div className="space-y-0.5">
                    {hits.map((item) => {
                      const key = `hit-${item.id}`;
                      const idx = entryIndex(key);
                      const isSelected = idx === clampedIndex;
                      return (
                        <button
                          key={item.id}
                          ref={setItemRef(key)}
                          type="button"
                          onMouseEnter={() => setSelectedKey(key)}
                          onClick={() =>
                            go(
                              `#/journal/context?${new URLSearchParams({
                                tab: "facts",
                                fact_id: String(item.id),
                              })}`,
                            )
                          }
                          className={`flex w-full flex-col gap-0.5 rounded-lg px-3 py-2 text-left cursor-pointer transition-colors ${
                            isSelected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--bg-secondary)]"
                          }`}
                        >
                          <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                            <Badge>{item.type}</Badge>
                            <span>{fmtTime(item.event_at, lang)}</span>
                          </div>
                          <div className="line-clamp-1 text-sm font-medium text-[var(--text-primary)]">
                            {item.statement}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              <div>
                <div className="px-3 py-1 text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                  {t("页面跳转")}
                </div>
                {filteredCommands.length > 0 ? (
                  <div className="space-y-0.5">
                    {filteredCommands.map((cmd) => {
                      const idx = entryIndex(cmd.id);
                      const isSelected = idx === clampedIndex;
                      return (
                        <button
                          key={cmd.id}
                          ref={setItemRef(cmd.id)}
                          type="button"
                          onMouseEnter={() => setSelectedKey(cmd.id)}
                          onClick={() => go(cmd.hash)}
                          className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm cursor-pointer transition-colors ${
                            isSelected ? "bg-[var(--accent-soft)]" : "hover:bg-[var(--bg-secondary)]"
                          }`}
                        >
                          <span className="flex items-center gap-2.5">
                            <span className="text-[var(--text-muted)]">{cmd.icon}</span>
                            <span className="font-medium text-[var(--text-primary)]">{cmd.label}</span>
                          </span>
                          <span className="text-xs text-[var(--text-muted)]">{cmd.subtitle}</span>
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="px-3 py-4 text-center text-xs text-[var(--text-muted)]">
                    {t("没有匹配的页面或命令。")}
                  </div>
                )}
              </div>
            </div>

            <div className="flex items-center justify-between border-t border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-4 py-2 text-xs text-[var(--text-muted)]">
              <span>⌘K / Ctrl+K</span>
              <span>{t("按 Esc 关闭")}</span>
            </div>
          </m.div>
        </m.div>
      )}
    </AnimatePresence>,
    document.body,
  );
}
