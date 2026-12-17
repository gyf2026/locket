import React, { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, PenLine, Search, X } from "lucide-react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime } from "../lib/format";
import { CONSOLE_FEATURE_MODULES, CONSOLE_NAV, CONSOLE_TABS, JOURNAL_NAV } from "../lib/nav";
import { useFocusTrap } from "../lib/focusTrap";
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
        ["xiaozhi", "添加其他小智机器人", "xiaozhi 小智 配网"],
        ["phone", "添加手机", "phone 手机 二维码"],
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
    let cancelled = false;
    setSearching(true);
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiGet<{ hits: PaletteHit[] }>(
          `/api/admin/context/facts?${new URLSearchParams({ q: trimmed, limit: "6" })}`,
        );
        if (!cancelled) setHits(res.hits || []);
      } catch {
        if (!cancelled) { setHits([]); setFailed(true); }
      } finally {
        if (!cancelled) setSearching(false);
      }
    }, 200);
    return () => {
      cancelled = true;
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

  if (!open) return null;

  const go = (hash: string) => {
    navigateTo(hash);
    onClose();
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = query.trim();
    if (consoleMode) {
      if (trimmed && filteredCommands[0]) go(filteredCommands[0].hash);
    } else if (trimmed) {
      go(`#/journal/timeline?${new URLSearchParams({ global: "1", q: trimmed })}`);
    } else if (filteredCommands[0]) {
      go(filteredCommands[0].hash);
    }
  };

  return (
    <div
      className="lk-anim-fade fixed inset-0 flex items-start justify-center bg-black/45 px-4 pt-16 sm:pt-24 backdrop-blur-xs"
      data-overlay-level={level}
      role="dialog"
      aria-modal="true"
      aria-label={t("命令面板")}
      {...backdrop}
    >
      <div ref={panelRef} tabIndex={-1} className="lk-card lk-anim-rise w-full max-w-xl overflow-hidden shadow-2xl outline-none">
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
          {!consoleMode && onNewNote && (
            <button
              type="button"
              onClick={() => {
                onClose();
                onNewNote();
              }}
              className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--bg-secondary)] cursor-pointer"
            >
              <span className="flex items-center gap-2.5">
                <PenLine className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                <span className="font-medium text-[var(--text-primary)]">{t("记一条新记忆")}</span>
              </span>
              <span className="text-xs text-[var(--text-muted)]">{t("网页手记")}</span>
            </button>
          )}
          {!consoleMode && query.trim() && (
            <button
              type="button"
              onClick={() => go(`#/journal/timeline?${new URLSearchParams({ global: "1", q: query.trim() })}`)}
              className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--bg-secondary)] cursor-pointer"
            >
              <span className="flex items-center gap-2.5">
                <Search className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
                <span>{t("按回车搜索「{0}」", query.trim())}</span>
              </span>
              <ArrowRight className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
            </button>
          )}

          {failed && <p role="alert">{lang === "en" ? "Fact preview failed" : "事实预览加载失败"}</p>}
          {(hits.length > 0 || searching) && (
            <div>
              <div className="px-3 py-1 text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
                {lang === "en" ? "Fact preview" : "事实预览"} {searching ? `· ${t("读取中…")}` : ""}
              </div>
              <div className="space-y-0.5">
                {hits.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() =>
                      go(
                        `#/journal/context?${new URLSearchParams({
                          tab: "facts",
                          fact_id: String(item.id),
                        })}`,
                      )
                    }
                    className="flex w-full flex-col gap-0.5 rounded-lg px-3 py-2 text-left hover:bg-[var(--bg-secondary)] cursor-pointer"
                  >
                    <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                      <Badge>{item.type}</Badge>
                      <span>{fmtTime(item.event_at, lang)}</span>
                    </div>
                    <div className="line-clamp-1 text-sm font-medium text-[var(--text-primary)]">
                      {item.statement}
                    </div>
                  </button>
                ))}
              </div>
            </div>
          )}

          <div>
            <div className="px-3 py-1 text-xs font-medium uppercase tracking-wider text-[var(--text-muted)]">
              {t("页面跳转")}
            </div>
            {filteredCommands.length > 0 ? (
              <div className="space-y-0.5">
                {filteredCommands.map((cmd) => (
                  <button
                    key={cmd.id}
                    type="button"
                    onClick={() => go(cmd.hash)}
                    className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--bg-secondary)] cursor-pointer"
                  >
                    <span className="flex items-center gap-2.5">
                      <span className="text-[var(--text-muted)]">{cmd.icon}</span>
                      <span className="font-medium text-[var(--text-primary)]">{cmd.label}</span>
                    </span>
                    <span className="text-xs text-[var(--text-muted)]">{cmd.subtitle}</span>
                  </button>
                ))}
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
      </div>
    </div>
  );
}
