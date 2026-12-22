import { RecordingDownload } from "./RecordingDownload";
import { memo, useCallback, useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import {
  BookmarkCheck,
  BookmarkPlus,
  Bot,
  Cpu,
  FileAudio,
  History,
  MessageSquareText,
  Mic,
  MoreHorizontal,
  PenLine,
  Pencil,
  RotateCw,
  Smartphone,
  Sparkles,
  Trash2,
} from "lucide-react";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { DeviceSourceBadges } from "../components/DeviceSourceBadges";
import { useConfirm } from "../components/ConfirmDialog";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiPost } from "../lib/api";
import { focusableWithin } from "../lib/focusTrap";
import { editorName, fmtClock, fmtTime, kindLabel, sourceDisplayName, speakerName } from "../lib/format";
import { useOverlayLayer } from "../lib/overlay";
import type { MemoryItem } from "../lib/types";
import { AgentSummary } from "./AgentDialogueCard";
import { useJournalNav } from "./JournalNavContext";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { commitmentEntryId, isRecordingMemory, journalEntryId, memoryTone, recordingHeading, SCENE_CLASS } from "./journalContent";
import type { InspectorTab } from "./MemoryInspectorDrawer";

export interface MemoryCardProps {
  item: MemoryItem;
  showDate?: boolean;
  showHiddenTasks?: boolean;
  transcriptLabel?: string;
  selectable?: boolean;
  selected?: boolean;
  onToggleSelect?: (id: string, checked: boolean) => void;
  onInspect: (item: MemoryItem, tab: InspectorTab) => void;
  onDeleted?: (id: string) => void;
  onReorganized?: (result?: { memory_id: string; memory_ids?: string[]; count?: number; split?: boolean; queued?: boolean }) => void;
  reorganizeStatus?: string;
  onTagClick?: (type: "topic" | "person", name: string) => void;
  onSourceClick?: (source: string) => void;
  timelineHeading?: ReactNode;
  projectNames?: string[];
}

export const MemoryCard = memo(function MemoryCard({
  item,
  showDate = false,
  showHiddenTasks = false,
  transcriptLabel,
  selectable = false,
  selected = false,
  onToggleSelect,
  onInspect,
  onDeleted,
  onReorganized,
  reorganizeStatus,
  onTagClick,
  onSourceClick,
  timelineHeading,
  projectNames,
}: MemoryCardProps) {
  const { t, lang } = useI18n();
  const { drillTo } = useJournalNav();
  const { isHidden } = useMemoryVisibility();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const [deleting, setDeleting] = useState(false);
  const [reorganizing, setReorganizing] = useState(false);
  const [keeping, setKeeping] = useState(false);
  const [kept, setKept] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [menuUp, setMenuUp] = useState(true);
  const menuRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLSpanElement>(null);
  const menuPanelRef = useRef<HTMLDivElement>(null);
  const menuId = useId();

  /** 菜单向上弹出需要的高度（最多 3 项 + 内边距）；上方不够就改为向下。 */
  const MENU_HEIGHT = 160;

  const triggerButton = () => triggerRef.current?.querySelector("button") ?? null;

  const closeMenu = useCallback((restoreFocus = false) => {
    setMenuOpen(false);
    if (restoreFocus) triggerButton()?.focus();
  }, []);

  // Esc 只关菜单这一层；叠在菜单之上的抽屉/弹窗不会被一起关掉。
  useOverlayLayer(menuOpen, () => closeMenu(true));

  useEffect(() => {
    if (!menuOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setMenuOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [menuOpen]);

  // 打开时焦点进入第一项。
  useEffect(() => {
    if (!menuOpen) return;
    focusableWithin(menuPanelRef.current)[0]?.focus();
  }, [menuOpen]);

  const toggleMenu = () => {
    if (menuOpen) {
      setMenuOpen(false);
      return;
    }
    const top = triggerRef.current?.getBoundingClientRect().top ?? 0;
    setMenuUp(top >= MENU_HEIGHT + 64);
    setMenuOpen(true);
  };

  const handleMenuKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    const items = focusableWithin(menuPanelRef.current);
    if (items.length === 0) return;
    const index = items.indexOf(document.activeElement as HTMLElement);
    let next: number;
    if (e.key === "ArrowDown") next = index < 0 ? 0 : (index + 1) % items.length;
    else if (e.key === "ArrowUp") next = index <= 0 ? items.length - 1 : index - 1;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = items.length - 1;
    else if (e.key === "Tab") {
      // Tab 离开菜单：关闭即可，焦点按正常顺序往后走。
      setMenuOpen(false);
      return;
    } else return;
    e.preventDefault();
    items[next].focus();
  };

  const isTranscriptCapable = item.kind === "conversation" || item.kind === "summary";
  const isSegment = item.kind === "segment";
  const recording = isRecordingMemory(item) ? recordingHeading(item, t) : null;
  const displayKind = item.source_kind === "agent" ? t("Agent 记录") :
    item.kind === "observation" ? t("手记") : kindLabel(item.kind, t);
  const speaker = speakerName(item, t);
  const isAgent = item.source_kind === "agent";
  const title = isAgent ? item.display_title : item.title;
  const bodyText = isAgent ? item.display_summary || "" : item.body || item.text;
  const bodyLong = bodyText.length > 180 || bodyText.split("\n").length > 6;
  const details = isAgent ? undefined : item.details;
  const taskGroups = ([
    { category: "my_todos", title: "我的待办", border: "border-[var(--ok-fg)]", textColor: "text-[var(--ok-fg)]" },
    { category: "their_commitments", title: "对方答应", border: "border-[var(--cloud-fg)]", textColor: "text-[var(--cloud-fg)]" },
  ] as const).map((group) => ({
    ...group,
    tasks: (details?.[group.category] ?? []).map((text, index) => {
      const itemKey = item.task_keys?.[group.category]?.[index];
      const id = itemKey ? commitmentEntryId({ memory_id: item.id, category: group.category, item_key: itemKey }) : undefined;
      return { id, text, index };
    }).filter(({ id }) => showHiddenTasks || !id || !isHidden(id)),
  })).filter(({ tasks }) => tasks.length);
  const sceneRaw = item.details?.scene;
  const scene = sceneRaw && Object.hasOwn(SCENE_CLASS, sceneRaw) ? sceneRaw : undefined;
  const topics = (item.tags?.topic ?? []).filter((topic) => !projectNames?.includes(topic));
  const people = item.tags?.person ?? [];
  const displaySources =
    item.sources && item.sources.length > 0
      ? item.sources
      : item.source
        ? [{ name: item.source, kind: item.source_kind }]
        : [];

  const handleSource = (name: string) => {
    if (onSourceClick) {
      onSourceClick(name);
      return;
    }
    drillTo(`#/journal/context?${new URLSearchParams({ tab: "facts", q: name })}`);
  };

  const renderSourceIcon = (name: string, kind: string) => {
    if (kind === "mic") return <Mic className="h-3 w-3" aria-hidden="true" />;
    if (kind === "device") {
      return name.startsWith("phone") ? (
        <Smartphone className="h-3 w-3" aria-hidden="true" />
      ) : (
        <Cpu className="h-3 w-3" aria-hidden="true" />
      );
    }
    if (kind === "file") return <FileAudio className="h-3 w-3" aria-hidden="true" />;
    if (kind === "agent") return <Bot className="h-3 w-3" aria-hidden="true" />;
    if (name === "web") return <PenLine className="h-3 w-3" aria-hidden="true" />;
    return <Sparkles className="h-3 w-3" aria-hidden="true" />;
  };

  const handleTag = (type: "topic" | "person", value: string) => {
    if (onTagClick) {
      onTagClick(type, value);
      return;
    }
    const qs = new URLSearchParams({ tab: "facts", entity: value });
    drillTo(`#/journal/context?${qs.toString()}`);
  };

  const handleDelete = async () => {
    const ok = await confirm({
      title: t("删除"),
      message: t("将这条记录移入回收站？（30 天内可在控制台恢复，关联录音会立即清除）"),
      confirmLabel: t("删除"),
      danger: true,
    });
    if (!ok) return;
    setDeleting(true);
    try {
      await apiPost("/api/admin/forget", { ids: [item.id] });
      toast(t("已移入回收站"));
      onDeleted?.(item.id);
    } catch (err) {
      showError(err);
    } finally {
      setDeleting(false);
    }
  };

  const handleReorganize = async () => {
    const baseMsg = t("将对该卡片对应的所有原始录音转写重新整理；若包含不同设备或不同场景的录音，会自动拆分为多条记忆。");
    const ok = await confirm({
      title: t("重新整理"),
      message: item.edited_by
        ? `${baseMsg} ${t("当前手动修改将被新整理结果替换（旧版本仍保留在修改历史中）。")}`
        : baseMsg,
      confirmLabel: t("确认重新整理"),
    });
    if (!ok) return;
    setReorganizing(true);
    try {
      const res = await apiPost<{
        ok: boolean;
        queued?: boolean;
        memory_id: string;
        task?: { status: string };
        queue?: { all_paused: boolean };
      }>("/api/admin/memories/reorganize", { id: item.id, async: true });
      if (res.queue?.all_paused) {
        toast(t("队列已暂停，任务已加入队列"));
      } else if (res.task?.status === "queued") {
        toast(t("已加入整理队列，等待重新整理"));
      } else {
        toast(t("已开始重新整理该条录音记忆"));
      }
      onReorganized?.(res);
    } catch (err) {
      showError(err);
    } finally {
      setReorganizing(false);
    }
  };

  const handleKeepAudio = async () => {
    setKeeping(true);
    try {
      await apiPost("/api/admin/keep", { ids: [item.id], keep: true });
      setKept(true);
      toast(t("已保存录音,不会被自动删除"));
    } catch (err) {
      showError(err);
    } finally {
      setKeeping(false);
    }
  };

  const startClock = showDate ? fmtTime(item.time, lang) : fmtClock(item.time, lang);
  const endClock = !showDate && item.ended ? fmtClock(item.ended, lang) : "";

  return (
    <article
      className={`group rounded-[1.125rem] border p-4 sm:p-5 shadow-[var(--shadow-sm)] transition-[border-color,box-shadow,background-color] hover:shadow-[var(--shadow-md)] ${
        selected
          ? "border-[var(--accent)] bg-[var(--accent-soft)]"
          : "border-[var(--border-hairline)] bg-[var(--bg-elevated)] hover:border-[var(--text-muted)]/35"
      }`}
    >
      <div className="min-w-0 space-y-3">
        {timelineHeading}
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1.5 text-xs text-[var(--text-muted)]">
          {selectable && <input type="checkbox" checked={selected} aria-label={t("选择记忆")}
            onChange={(e) => onToggleSelect?.(item.id, e.target.checked)}
            className="h-4 w-4 rounded accent-[var(--accent)] cursor-pointer" />}
          {(!timelineHeading || selectable) && <time dateTime={item.time} className="font-mono">{startClock}
            {endClock && endClock !== startClock && `–${endClock}`}
          </time>}
          {!recording && !timelineHeading && <Badge tone={memoryTone(isAgent ? "agent" : "note")}>{displayKind}</Badge>}
          {!timelineHeading && !recording && displaySources.map((src) => (
            <button
              key={src.name}
              type="button"
              onClick={() => handleSource(src.name)}
              title={t("查看来自 {0} 的记忆", sourceDisplayName(src.name, src.kind, t))}
              className="lk-pill hover:border-[var(--accent)] hover:text-[var(--text-primary)] cursor-pointer transition-colors"
            >
              {renderSourceIcon(src.name, src.kind)}
              <span>{sourceDisplayName(src.name, src.kind, t)}</span>
            </button>
          ))}
          {speaker && <Badge tone="accent">{speaker}</Badge>}
          {item.speaker_confirmed && <Badge tone="ok">{t("已确认")}</Badge>}
          {item.heard_by && item.heard_by.length > 0 && (
            <Badge>{t("还被 {0} 听到", item.heard_by.join(t("、")))}</Badge>
          )}
          {item.needs_refresh && <Badge tone="warn">{t("待重新整理")}</Badge>}
          {item.edited_by && <Badge>{t("已由 {0} 修改", editorName(item.edited_by, t))}</Badge>}
        </div>

        {/* Title & Body */}
        <div className="space-y-1.5">
          {recording ? (
            <h3 className="font-editorial m-0 flex flex-wrap items-center gap-x-2 gap-y-1 wrap-anywhere text-lg font-semibold leading-snug">
              <Badge tone={memoryTone("recording")} className="font-sans">{recording.kind}</Badge>
              <span>{recording.title}</span>
              {scene && <Badge className={`${SCENE_CLASS[scene]} font-sans`}>{t(scene)}</Badge>}
              <DeviceSourceBadges devices={recording.deviceList} onSelect={handleSource} />
            </h3>
          ) : title && !projectNames?.includes(title) && (
            <h3 className="font-editorial m-0 wrap-anywhere text-lg font-semibold leading-snug text-[var(--text-primary)]">
              {title}
            </h3>
          )}
          {isAgent ? <AgentSummary summary={bodyText} /> : isTranscriptCapable && bodyText ? (
            <p className="m-0 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed text-[var(--text-primary)]/95">{bodyText}</p>
          ) : bodyText && (
            <div className="space-y-1">
              <p
                className={`m-0 whitespace-pre-wrap wrap-anywhere text-sm leading-relaxed text-[var(--text-primary)]/95 ${
                  bodyLong && !expanded ? "line-clamp-6" : ""
                }`.trim()}
              >
                {bodyText}
              </p>
              {bodyLong && (
                <button
                  type="button"
                  onClick={() => setExpanded((v) => !v)}
                  className="cursor-pointer text-xs text-[var(--accent)] hover:underline"
                >
                  {expanded ? t("收起") : t("展开全文")}
                </button>
              )}
            </div>
          )}
        </div>

        {/* Structured callouts */}
        {details &&
          (details.decisions?.length ||
            taskGroups.length ||
            details.where ||
            details.next?.length) && (
            <div className="space-y-2.5 pt-1 text-sm">
              {details.decisions && details.decisions.length > 0 && (
                <div className="border-l-2 border-[var(--accent)] pl-3">
                  <div className="text-xs font-semibold text-[var(--accent)]">{t("决定")}</div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[var(--text-primary)]">
                    {details.decisions.map((d, idx) => (
                      <li key={idx}>{d}</li>
                    ))}
                  </ul>
                </div>
              )}

              {taskGroups.map(({ category, title, border, textColor, tasks }) => (
                <div key={category} className={`border-l-2 pl-3 ${border}`}>
                  <div className={`text-xs font-semibold ${textColor}`}>{t(title)}</div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[var(--text-primary)]">
                    {tasks.map(({ id, text, index }) => (
                      <li key={index}>
                        <div className="flex items-start justify-between gap-2">
                          <span className="min-w-0 wrap-anywhere">{text}</span>
                          {id && <HideMemoryButton id={id} label={text} />}
                        </div>
                      </li>
                    ))}
                  </ul>
                </div>
              ))}

              {details.where && (
                <div className="border-l-2 border-[var(--border-hairline)] pl-3">
                  <div className="text-xs font-semibold text-[var(--text-muted)]">{t("在哪里接着做")}</div>
                  <div className="mt-0.5 break-all font-mono text-xs text-[var(--text-primary)]">
                    {details.where}
                  </div>
                </div>
              )}

              {details.next && details.next.length > 0 && (
                <div className="border-l-2 border-[var(--warn-fg)] pl-3">
                  <div className="text-xs font-semibold text-[var(--warn-fg)]">{t("下一步")}</div>
                  <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[var(--text-primary)]">
                    {details.next.map((step, idx) => (
                      <li key={idx}>{step}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}

        {/* Clickable Topic & People chips */}
        {(topics.length > 0 || people.length > 0) && (
          <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
            {topics.map((topic) => (
              <button
                key={`t:${topic}`}
                type="button"
                onClick={() => handleTag("topic", topic)}
                className="inline-flex items-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-secondary)] px-2.5 py-0.5 text-xs text-[var(--text-muted)] transition-colors hover:border-[var(--accent)] hover:text-[var(--accent)] cursor-pointer"
              >
                # {topic}
              </button>
            ))}
            {people.map((person) => (
              <button
                key={`p:${person}`}
                type="button"
                onClick={() => handleTag("person", person)}
                className="inline-flex items-center rounded-full border border-[var(--border-hairline)] bg-[var(--accent-soft)]/60 px-2.5 py-0.5 text-xs text-[var(--accent)] transition-colors hover:border-[var(--accent)] cursor-pointer"
              >
                @{person}
              </button>
            ))}
          </div>
        )}

        {/* Audio player when segment search result has audio */}
        {isSegment && item.has_audio && (
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <AudioPlayer segmentId={item.id} />
            <Button size="sm" onClick={handleKeepAudio} disabled={keeping || kept}>
              {kept ? (
                <BookmarkCheck className="h-3.5 w-3.5 text-[var(--ok-fg)]" aria-hidden="true" />
              ) : (
                <BookmarkPlus className="h-3.5 w-3.5" aria-hidden="true" />
              )}
              <span>{kept ? t("已保存录音,不会被自动删除") : t("保存录音")}</span>
            </Button>
          </div>
        )}

        {/* Action bar：录音摘要卡片平铺常用操作；其他卡片保持「更多」菜单 */}
        <div className="flex flex-wrap items-center gap-1.5 border-t border-[var(--border-hairline)]/70 pt-2.5">
          {isTranscriptCapable && (
            <Button size="sm" variant="ghost" onClick={() => onInspect(item, "transcript")}>
              <MessageSquareText className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{transcriptLabel ?? t("原文")}</span>
            </Button>
          )}
          {isTranscriptCapable && <RecordingDownload id={item.id} />}
          {!isSegment && (
            <Button size="sm" variant="ghost" onClick={() => onInspect(item, "edit")}>
              <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("编辑")}</span>
            </Button>
          )}
          {isTranscriptCapable && item.edited_by && (
            <Button size="sm" variant="ghost" onClick={() => onInspect(item, "history")}>
              <History className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("修改历史")}</span>
            </Button>
          )}
          {isTranscriptCapable ? (
            <div className="ml-auto flex flex-wrap items-center gap-1.5">
              <HideMemoryButton id={journalEntryId(item.id)}
                label={recording ? [recording.kind, recording.devices, recording.title].join(" · ") : title || bodyText || displayKind} />
              <Button size="sm" variant="ghost" onClick={() => onInspect(item, "correct")}>
                <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("智能纠正")}</span>
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={reorganizing || deleting || Boolean(reorganizeStatus)}
                onClick={() => void handleReorganize()}
              >
                <RotateCw className={`h-3.5 w-3.5 ${(reorganizing || reorganizeStatus === "running") ? "motion-safe:animate-spin" : ""}`.trim()} aria-hidden="true" />
                <span>
                  {reorganizeStatus === "paused"
                    ? t("已暂停")
                    : reorganizeStatus === "queued"
                      ? t("排队中…")
                      : (reorganizing || reorganizeStatus === "running" || reorganizeStatus === "cancelling")
                        ? t("重新整理中…")
                        : t("重新整理")}
                </span>
              </Button>
              <Button
                size="sm"
                variant="danger-ghost"
                disabled={deleting || reorganizing || Boolean(reorganizeStatus)}
                onClick={() => void handleDelete()}
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{t("删除")}</span>
              </Button>
            </div>
          ) : (
            <>
              <div className="ml-auto"><HideMemoryButton id={journalEntryId(item.id)}
                label={recording ? [recording.kind, recording.devices, recording.title].join(" · ") : title || bodyText || displayKind} /></div>
              <div ref={menuRef} className="relative">
                <span ref={triggerRef} className="inline-flex">
                  <Button
                    size="sm"
                    variant="ghost"
                    aria-haspopup="menu"
                    aria-expanded={menuOpen}
                    aria-controls={menuId}
                    onClick={toggleMenu}
                  >
                    <MoreHorizontal className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t("更多")}</span>
                  </Button>
                </span>
                {menuOpen && (
                  <div
                    id={menuId}
                    ref={menuPanelRef}
                    role="menu"
                    onKeyDown={handleMenuKeyDown}
                    className={`lk-card lk-anim-rise absolute right-0 z-[var(--lk-z-popover)] min-w-36 overflow-hidden p-1 shadow-lg ${
                      menuUp ? "bottom-full mb-1" : "top-full mt-1"
                    }`}
                  >
                    {!isSegment && (
                      <button
                        type="button"
                        role="menuitem"
                        className="lk-menu-item"
                        onClick={() => {
                          setMenuOpen(false);
                          onInspect(item, "correct");
                        }}
                      >
                        <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>{t("纠正")}</span>
                      </button>
                    )}
                    {item.edited_by && (
                      <button
                        type="button"
                        role="menuitem"
                        className="lk-menu-item"
                        onClick={() => {
                          setMenuOpen(false);
                          onInspect(item, "history");
                        }}
                      >
                        <History className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>{t("修改历史")}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      role="menuitem"
                      className="lk-menu-item text-[var(--bad-fg)]"
                      disabled={deleting}
                      onClick={() => {
                        setMenuOpen(false);
                        void handleDelete();
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{t("删除")}</span>
                    </button>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      </div>
    </article>
  );
});
