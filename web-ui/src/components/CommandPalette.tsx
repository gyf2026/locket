import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Bot,
  Cpu,
  HardDrive,
  Layers,
  MessageSquare,
  Mic,
  Network,
  PenLine,
  Search,
  Sparkles,
  Terminal,
  X,
} from "lucide-react";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { fmtTime, kindLabel } from "../lib/format";
import type { MemoryItem } from "../lib/types";
import { navigateTo } from "../router";
import { Badge } from "./Badge";

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  onNewNote?: () => void;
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
  const [query, setQuery] = useState("");
  const [hits, setHits] = useState<MemoryItem[]>([]);
  const [searching, setSearching] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);

  const commands = useMemo<NavCommand[]>(
    () => [
      {
        id: "journal-timeline",
        label: t("时间线"),
        subtitle: t("记忆仓库"),
        hash: "#/journal/timeline",
        keywords: "timeline journal memories 记忆 时间线",
        icon: <Sparkles className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "journal-ask",
        label: t("问记忆"),
        subtitle: t("记忆仓库"),
        hash: "#/journal/ask",
        keywords: "ask ai chat qa 问答 问记忆",
        icon: <MessageSquare className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "journal-search",
        label: t("检索"),
        subtitle: t("记忆仓库"),
        hash: "#/journal/search",
        keywords: "search find filter 检索 搜索",
        icon: <Search className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "journal-sources",
        label: t("来源"),
        subtitle: t("记忆仓库"),
        hash: "#/journal/sources",
        keywords: "sources devices agents origin 来源 设备",
        icon: <Layers className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-overview",
        label: t("概览"),
        subtitle: t("控制台"),
        hash: "#/console/overview",
        keywords: "overview status console 概览 控制台",
        icon: <Terminal className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-models",
        label: t("模型与检索"),
        subtitle: t("控制台"),
        hash: "#/console/models",
        keywords: "llm models semantic search openrouter 模型 语义检索",
        icon: <Cpu className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-capture-sources",
        label: t("输入源"),
        subtitle: t("采集与声纹"),
        hash: "#/console/capture?tab=sources",
        keywords: "sources mic input merge 输入源 麦克风",
        icon: <Mic className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-capture-asr",
        label: t("语音识别"),
        subtitle: t("采集与声纹"),
        hash: "#/console/capture?tab=asr",
        keywords: "asr speech recognition whisper sensevoice 语音识别",
        icon: <Mic className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-capture-voice",
        label: t("声纹"),
        subtitle: t("采集与声纹"),
        hash: "#/console/capture?tab=voice",
        keywords: "voiceprint speaker enroll 声纹 说话人",
        icon: <Mic className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-agents",
        label: t("Agent 与令牌"),
        subtitle: t("控制台"),
        hash: "#/console/agents",
        keywords: "agents tokens mcp cursor claude kiro codex 令牌",
        icon: <Bot className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-devices",
        label: t("设备与网络"),
        subtitle: t("控制台"),
        hash: "#/console/devices?tab=devices",
        keywords: "devices xiaozhi network tailscale funnel lan phone 设备 网络 手机",
        icon: <Network className="h-4 w-4" aria-hidden="true" />,
      },
      {
        id: "console-system",
        label: t("系统与迁移"),
        subtitle: t("控制台"),
        hash: "#/console/system?tab=general",
        keywords: "system privacy general autostart transfer export import 系统 隐私 迁移",
        icon: <HardDrive className="h-4 w-4" aria-hidden="true" />,
      },
    ],
    [t],
  );

  useEffect(() => {
    if (!open) {
      setQuery("");
      setHits([]);
      return;
    }
    const id = window.setTimeout(() => inputRef.current?.focus(), 10);
    return () => window.clearTimeout(id);
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return;
    const trimmed = query.trim();
    if (trimmed.length < 2) {
      setHits([]);
      setSearching(false);
      return;
    }
    let cancelled = false;
    setSearching(true);
    const timer = window.setTimeout(async () => {
      try {
        const res = await apiGet<{ items: MemoryItem[] }>(
          `/api/admin/search?${new URLSearchParams({ q: trimmed, limit: "6" })}`,
        );
        if (!cancelled) setHits(res.items || []);
      } catch {
        if (!cancelled) setHits([]);
      } finally {
        if (!cancelled) setSearching(false);
      }
    }, 200);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [open, query]);

  const filteredCommands = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return commands;
    return commands.filter(
      (cmd) =>
        cmd.label.toLowerCase().includes(q) ||
        cmd.subtitle.toLowerCase().includes(q) ||
        cmd.keywords.toLowerCase().includes(q),
    );
  }, [commands, query]);

  if (!open) return null;

  const go = (hash: string) => {
    navigateTo(hash);
    onClose();
  };

  const handleSearchSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = query.trim();
    if (trimmed) {
      go(`#/journal/search?${new URLSearchParams({ q: trimmed })}`);
    } else if (filteredCommands[0]) {
      go(filteredCommands[0].hash);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/45 px-4 pt-16 sm:pt-24 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-label={t("命令面板")}
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="lk-card w-full max-w-xl overflow-hidden shadow-2xl">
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
            placeholder={t("输入页面名称或关键词搜索记忆…")}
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
          {onNewNote && (
            <button
              type="button"
              onClick={() => {
                onClose();
                onNewNote();
              }}
              className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--bg-secondary)] cursor-pointer"
            >
              <span className="flex items-center gap-2.5">
                <PenLine className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                <span className="font-medium text-[var(--text-primary)]">{t("记一条新记忆")}</span>
              </span>
              <span className="text-xs text-[var(--text-muted)]">{t("网页手记")}</span>
            </button>
          )}
          {query.trim() && (
            <button
              type="button"
              onClick={() => go(`#/journal/search?${new URLSearchParams({ q: query.trim() })}`)}
              className="flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm hover:bg-[var(--bg-secondary)] cursor-pointer"
            >
              <span className="flex items-center gap-2.5">
                <Search className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                <span>{t("按回车搜索「{0}」", query.trim())}</span>
              </span>
              <ArrowRight className="h-3.5 w-3.5 text-[var(--text-muted)]" aria-hidden="true" />
            </button>
          )}

          {(hits.length > 0 || searching) && (
            <div>
              <div className="px-3 py-1 text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
                {t("搜索记忆")} {searching ? `· ${t("读取中…")}` : ""}
              </div>
              <div className="space-y-0.5">
                {hits.map((item) => {
                  const datePart = item.time ? item.time.slice(0, 10) : "";
                  return (
                    <button
                      key={item.id}
                      type="button"
                      onClick={() =>
                        go(
                          datePart
                            ? `#/journal/timeline?${new URLSearchParams({ date: datePart })}`
                            : `#/journal/search?${new URLSearchParams({ q: query.trim() })}`,
                        )
                      }
                      className="flex w-full flex-col gap-0.5 rounded-lg px-3 py-2 text-left hover:bg-[var(--bg-secondary)] cursor-pointer"
                    >
                      <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                        <Badge>{kindLabel(item.kind, t)}</Badge>
                        <span>{fmtTime(item.time, lang)}</span>
                      </div>
                      <div className="line-clamp-1 text-sm font-medium text-[var(--text-primary)]">
                        {item.title || item.body || item.text}
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div>
            <div className="px-3 py-1 text-[11px] font-medium uppercase tracking-wider text-[var(--text-muted)]">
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

        <div className="flex items-center justify-between border-t border-[var(--border-hairline)] bg-[var(--bg-secondary)]/50 px-4 py-2 text-[11px] text-[var(--text-muted)]">
          <span>⌘K / Ctrl+K</span>
          <span>{t("按 Esc 关闭")}</span>
        </div>
      </div>
    </div>
  );
}
