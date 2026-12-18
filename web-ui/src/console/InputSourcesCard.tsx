import { useConsole } from "./ConsoleContext";
import { useCallback, useEffect, useRef, useState } from "react";
import { ChevronDown, ChevronRight, FolderPlus, Loader2, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiDelete, apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type {
  InputAgentOption,
  InputRootEventItem,
  InputRootEventsResponse,
  InputRootItem,
  InputRootPendingAsset,
  InputsOverviewResponse,
} from "../lib/types";

type GrantLevel = "none" | "summary" | "original";

function currentGrantLevel(root: InputRootItem, tokenId: number): GrantLevel {
  const grant = root.grants.find((item) => item.token_id === tokenId);
  if (!grant || grant.actions.length === 0) return "none";
  if (grant.actions.includes("original")) return "original";
  return "summary";
}

function actionsForLevel(level: GrantLevel): string[] {
  if (level === "original") return ["summary", "original"];
  if (level === "summary") return ["summary"];
  return [];
}

export function InputSourcesCard({
  visible,
  onImagesEnabledChange,
}: {
  visible: boolean;
  onImagesEnabledChange?: (enabled: boolean | null) => void;
}) {
  const { management } = useConsole();
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();

  const [roots, setRoots] = useState<InputRootItem[]>([]);
  const [agents, setAgents] = useState<InputAgentOption[]>([]);
  const [loading, setLoading] = useState(true);
  const [pathInput, setPathInput] = useState("");
  const [registering, setRegistering] = useState(false);
  const [busyRoot, setBusyRoot] = useState<{ id: string; action: "scan" | "toggle" | "remove" } | null>(null);
  const [busyGrantKey, setBusyGrantKey] = useState<string | null>(null);
  const [scanWarning, setScanWarning] = useState<{ path: string; files: number; errors: number } | null>(null);

  const [expandedRoot, setExpandedRoot] = useState<string | null>(null);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventsMap, setEventsMap] = useState<Record<string, InputRootEventItem[]>>({});
  const [pendingMap, setPendingMap] = useState<Record<string, InputRootPendingAsset[]>>({});
  const [editingEventId, setEditingEventId] = useState<string | null>(null);
  const [confirmText, setConfirmText] = useState("");
  const [confirmTime, setConfirmTime] = useState("");
  const [savingConfirm, setSavingConfirm] = useState(false);
  const eventsAbortRef = useRef<AbortController | null>(null);
  const onImagesEnabledRef = useRef(onImagesEnabledChange);
  onImagesEnabledRef.current = onImagesEnabledChange;

  const loadOverview = useCallback(async () => {
    try {
      const res = await apiGet<InputsOverviewResponse>("/api/admin/inputs");
      setRoots(res.roots ?? []);
      setAgents(res.agents ?? []);
      onImagesEnabledRef.current?.(res.images_enabled ?? null);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }, [showError]);

  useEffect(() => {
    if (!visible) return;
    void loadOverview();
  }, [visible, loadOverview]);

  useEffect(() => {
    return () => {
      eventsAbortRef.current?.abort();
    };
  }, []);

  const [eventFailure, setEventFailure] = useState("");
  const loadRootEvents = useCallback(
    async (rootId: string) => {
      eventsAbortRef.current?.abort();
      const controller = new AbortController();
      eventsAbortRef.current = controller;
      setEventsLoading(true);
      setEventFailure("");
      try {
        const res = await apiGet<InputRootEventsResponse>(
          `/api/admin/inputs/${encodeURIComponent(rootId)}/events?limit=20`,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setEventsMap((prev) => ({ ...prev, [rootId]: res.items ?? [] }));
        setPendingMap((prev) => ({ ...prev, [rootId]: res.pending_assets ?? [] }));
      } catch (err) {
        if (controller.signal.aborted) return;
        setEventFailure(rootId);
        showError(err);
      } finally {
        if (!controller.signal.aborted) setEventsLoading(false);
      }
    },
    [showError],
  );

  const handleRegister = async () => {
    const trimmed = pathInput.trim();
    if (!trimmed) return;
    setRegistering(true);
    try {
      await apiPost("/api/admin/inputs", { path: trimmed });
      setPathInput("");
      toast(t("已登记本地资料目录"));
      await loadOverview();
    } catch (err) {
      showError(err);
    } finally {
      setRegistering(false);
    }
  };

  const handleScan = async (root: InputRootItem) => {
    setBusyRoot({ id: root.id, action: "scan" });
    setScanWarning(null);
    try {
      const res = await apiPost<{ files?: number; errors?: number }>(
        `/api/admin/inputs/${encodeURIComponent(root.id)}/scan`,
        {},
      );
      const files = res.files ?? 0;
      const errors = res.errors ?? 0;
      if (errors > 0) {
        setScanWarning({ path: root.path, files, errors });
        toast(t("扫描完成：发现 {0} 个文件，{1} 个失败", files, errors), true);
      } else {
        toast(t("扫描完成：发现 {0} 个文件", files));
      }
      await loadOverview();
      if (expandedRoot === root.id) {
        await loadRootEvents(root.id);
      }
    } catch (err) {
      showError(err);
    } finally {
      setBusyRoot(null);
    }
  };

  const handleToggle = async (root: InputRootItem) => {
    setBusyRoot({ id: root.id, action: "toggle" });
    try {
      await apiPost(`/api/admin/inputs/${encodeURIComponent(root.id)}/toggle`, {
        enabled: !root.enabled,
      });
      toast(root.enabled ? t("已暂停该资料来源") : t("已恢复该资料来源"));
      await loadOverview();
    } catch (err) {
      showError(err);
    } finally {
      setBusyRoot(null);
    }
  };

  const handleRemove = async (root: InputRootItem) => {
    const ok = await confirm({
      title: t("移除资料来源"),
      message: t(
        "确定移除「{0}」？仅移除索引和授权记录，本机磁盘中的外部原文件将保留，不会被删除。",
        root.path,
      ),
      confirmLabel: t("移除"),
      danger: true,
    });
    if (!ok) return;
    setBusyRoot({ id: root.id, action: "remove" });
    try {
      await apiDelete(`/api/admin/inputs/${encodeURIComponent(root.id)}`);
      if (expandedRoot === root.id) setExpandedRoot(null);
      if (scanWarning?.path === root.path) setScanWarning(null);
      toast(t("已移除资料来源"));
      await loadOverview();
    } catch (err) {
      showError(err);
    } finally {
      setBusyRoot(null);
    }
  };

  const handleGrant = async (root: InputRootItem, agent: InputAgentOption, level: GrantLevel) => {
    if (currentGrantLevel(root, agent.token_id) === level) return;
    const key = `${root.id}:${agent.token_id}`;
    setBusyGrantKey(key);
    try {
      await apiPost(`/api/admin/inputs/${encodeURIComponent(root.id)}/grant`, {
        token_id: agent.token_id,
        actions: actionsForLevel(level),
      });
      toast(t("已更新 {0} 的资料访问权限", agent.name));
      await loadOverview();
    } catch (err) {
      showError(err);
    } finally {
      setBusyGrantKey(null);
    }
  };

  const toggleExpandEvents = (rootId: string) => {
    if (expandedRoot === rootId) {
      setExpandedRoot(null);
      return;
    }
    setExpandedRoot(rootId);
    setEditingEventId(null);
    void loadRootEvents(rootId);
  };

  const openConfirmEditor = (item: InputRootEventItem) => {
    setEditingEventId(item.id);
    setConfirmText(item.body || "");
    setConfirmTime(item.occurred_at || "");
  };

  const handleSaveConfirm = async (rootId: string, eventId: string) => {
    if (!confirmText.trim()) return;
    setSavingConfirm(true);
    try {
      await apiPost(`/api/admin/inputs/events/${encodeURIComponent(eventId)}/confirm`, {
        text: confirmText.trim(),
        occurred_at: confirmTime.trim() ? confirmTime.trim() : null,
      });
      setEditingEventId(null);
      toast(t("已保存事件确认说明"));
      await Promise.all([loadOverview(), loadRootEvents(rootId)]);
    } catch (err) {
      showError(err);
    } finally {
      setSavingConfirm(false);
    }
  };

  const grantOptions: Array<{ level: GrantLevel; label: string }> = [
    { level: "none", label: t("无权限") },
    { level: "summary", label: t("仅摘要") },
    { level: "original", label: t("含原件") },
  ];

  return (
    <Card
      title={
        <span className="flex items-center gap-1.5">
          <ShieldCheck className="h-4 w-4 text-[var(--accent-fg)]" aria-hidden="true" />
          <span>{t("资料来源与授权")}</span>
        </span>
      }
      subtitle={t("登记服务端图片或资料目录，并按 Agent 单独授予仅摘要或含原件访问权限。未授权目录对 Agent 完全不可见。")}
    >
      <div className="space-y-4">
        {scanWarning && (
          <Banner
            tone="warn"
            actions={
              <Button size="sm" variant="ghost" onClick={() => setScanWarning(null)}>
                {t("关闭提示")}
              </Button>
            }
          >
            {t("扫描完成：发现 {0} 个文件，{1} 个失败", scanWarning.files, scanWarning.errors)}
          </Banner>
        )}

        {loading ? (
          <p className="m-0 text-xs text-[var(--text-muted)]">{t("读取中…")}</p>
        ) : roots.length === 0 ? (
          <p className="m-0 text-xs text-[var(--text-muted)]">{t("尚未登记本地资料目录或受管参考库。")}</p>
        ) : (
          <div className="space-y-3">
            {roots.map((root) => {
              const isExpanded = expandedRoot === root.id;
              const events = eventsMap[root.id] ?? [];
              const pending = pendingMap[root.id] ?? [];
              const rootBusy = busyRoot?.id === root.id;
              const scanning = rootBusy && busyRoot?.action === "scan";
              return (
                <div
                  key={root.id}
                  className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-3 space-y-2.5"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={root.source_kind === "managed" ? "accent" : "neutral"}>
                          {root.source_kind === "managed" ? t("受管参考库") : t("本地目录")}
                        </Badge>
                        <Badge tone={root.enabled ? "ok" : "warn"}>
                          {root.enabled ? t("已启用") : t("已暂停")}
                        </Badge>
                        <span className="text-xs text-[var(--text-muted)]">
                          {t("{0} 个文件 · {1} 条记录", root.asset_count, root.event_count)}
                        </span>
                      </div>
                      <div className="break-all font-mono text-xs text-[var(--text-primary)]">{root.path}</div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      <Button
                        size="sm"
                        disabled={rootBusy || !root.enabled}
                        onClick={() => void handleScan(root)}
                      >
                        <RefreshCw className={`h-3 w-3 ${scanning ? "animate-spin" : ""}`} aria-hidden="true" />
                        <span>{t("扫描")}</span>
                      </Button>
                      <Button size="sm" disabled={rootBusy} onClick={() => void handleToggle(root)}>
                        {root.enabled ? t("暂停") : t("恢复")}
                      </Button>
                      <Button size="sm" variant="ghost" aria-expanded={isExpanded} onClick={() => toggleExpandEvents(root.id)}>
                        {isExpanded ? (
                          <ChevronDown className="h-3.5 w-3.5" aria-hidden="true" />
                        ) : (
                          <ChevronRight className="h-3.5 w-3.5" aria-hidden="true" />
                        )}
                        <span>{t("最近事件")}</span>
                      </Button>
                      <Button size="sm" variant="danger-ghost" disabled={rootBusy} onClick={() => void handleRemove(root)}>
                        <Trash2 className="h-3 w-3" aria-hidden="true" />
                        <span>{t("移除")}</span>
                      </Button>
                    </div>
                  </div>

                  {/* Per-Agent grant switcher */}
                  <div className="border-t border-[var(--border-hairline)] pt-2">
                    {agents.length === 0 ? (
                      <span className="text-xs text-[var(--text-muted)]">
                        {t("暂无已接入的 Agent，可先在「Agent 接入管理」创建接入。")}
                      </span>
                    ) : (
                      <div className="flex flex-wrap items-center gap-2">
                        {agents.map((agent) => {
                          const level = currentGrantLevel(root, agent.token_id);
                          const grantBusy = busyGrantKey === `${root.id}:${agent.token_id}`;
                          return (
                            <div
                              key={agent.token_id}
                              className="inline-flex flex-wrap items-center gap-1.5 rounded-md border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/40 px-2 py-1"
                            >
                              <span className="font-mono text-xs font-medium text-[var(--text-primary)]">
                                {agent.name}
                              </span>
                              <div className="inline-flex rounded border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-0.5">
                                {grantOptions.map((opt) => {
                                  const active = level === opt.level;
                                  return (
                                    <button
                                      key={opt.level}
                                      type="button"
                                      disabled={grantBusy}
                                      onClick={() => void handleGrant(root, agent, opt.level)}
                                      className={`cursor-pointer rounded px-2 py-1 text-xs transition-colors ${
                                        active
                                          ? "bg-[var(--accent)] text-[var(--accent-contrast)] font-medium"
                                          : "text-[var(--text-muted)] hover:text-[var(--text-primary)]"
                                      }`}
                                    >
                                      {opt.label}
                                    </button>
                                  );
                                })}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    )}
                  </div>

                  {/* Expandable events & confirmation panel */}
                  {isExpanded && (
                    <div className="space-y-2 border-t border-[var(--border-hairline)] pt-2.5">
                      {eventsLoading ? (
                        <p className="m-0 text-xs text-[var(--text-muted)]">{t("读取中…")}</p>
                      ) : eventFailure === root.id ? <Button onClick={() => loadRootEvents(root.id)}>{t("重试")}</Button> : events.length === 0 && pending.length === 0 ? (
                        <p className="m-0 text-xs text-[var(--text-muted)]">{t("暂无已索引事件，请先点击扫描。")}</p>
                      ) : (
                        <div className="space-y-2">
                          <p className="text-xs">{t("索引")} · {events.length} / {events.length + pending.length}</p>
                          {pending.map((asset) => (
                            <div
                              key={asset.asset_id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/30 px-2.5 py-1.5 text-xs"
                            >
                              <span className="font-mono break-all">{asset.relative_path}</span>
                              <Badge tone="warn">
                                {asset.task_state === "failed" ? t("处理失败") : t("待处理")}
                              </Badge>
                            </div>
                          ))}
                          {events.map((item) => {
                            const isEditing = editingEventId === item.id;
                            return (
                              <div
                                key={item.id}
                                className="rounded border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/20 p-2.5 space-y-1.5"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                                    <Badge
                                      tone={
                                        item.kind === "confirmation"
                                          ? "ok"
                                          : item.kind === "inference"
                                            ? "warn"
                                            : "neutral"
                                      }
                                    >
                                      {item.kind === "confirmation"
                                        ? t("已确认")
                                        : item.kind === "inference"
                                          ? t("推断")
                                          : t("观察")}
                                    </Badge>
                                    <span className="font-mono text-[var(--text-muted)] break-all">
                                      {item.relative_path}
                                    </span>
                                    <span className="text-[var(--text-muted)]">
                                      · {item.occurred_at ? fmtTime(item.occurred_at, lang) : t("时间未知")}
                                    </span>
                                  </div>
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    onClick={() =>
                                      isEditing ? setEditingEventId(null) : openConfirmEditor(item)
                                    }
                                  >
                                    {isEditing ? t("取消") : t("确认/纠错")}
                                  </Button>
                                </div>
                                <p className="m-0 text-xs leading-relaxed text-[var(--text-primary)] whitespace-pre-wrap break-words">
                                  {item.body}
                                </p>
                                {isEditing && (
                                  <form
                                    className="space-y-2 border-t border-[var(--border-hairline)] pt-2"
                                    onSubmit={(e) => {
                                      e.preventDefault();
                                      void handleSaveConfirm(root.id, item.id);
                                    }}
                                  >
                                    <textarea
                                      rows={2}
                                      className="lk-input w-full text-xs"
                                      value={confirmText}
                                      placeholder={t("填写确认或更正后的说明文字")}
                                      onChange={(e) => setConfirmText(e.target.value)}
                                    />
                                    <div className="flex flex-wrap items-center gap-2">
                                      <input
                                        type="text"
                                        className="lk-input min-w-52 flex-1 font-mono text-xs"
                                        value={confirmTime}
                                        placeholder={t("发生时间（可选，ISO 8601 如 2026-04-01T10:00:00+08:00）")}
                                        onChange={(e) => setConfirmTime(e.target.value)}
                                      />
                                      <Button
                                        type="submit"
                                        size="sm"
                                        variant="primary"
                                        disabled={savingConfirm || !confirmText.trim()}
                                      >
                                        {savingConfirm && (
                                          <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                                        )}
                                        <span>{t("保存确认")}</span>
                                      </Button>
                                    </div>
                                  </form>
                                )}
                              </div>
                            );
                          })}
                        </div>
                      )}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}

        {!loading && (
          <form
            className="space-y-2 rounded-lg border border-dashed border-[var(--border-hairline)] bg-[var(--bg-secondary)]/20 p-3"
            onSubmit={(e) => {
              e.preventDefault();
              void handleRegister();
            }}
          >
            <div className="text-xs font-medium text-[var(--text-primary)]">{t("＋ 添加目录")}</div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="text"
                className="lk-input min-w-56 flex-1 font-mono text-xs"
                value={pathInput}
                placeholder={management?.server?.platform === "Windows" ? "C:\\Users\\me\\Pictures" : "/Users/me/Photos"}
                aria-label={t("服务端资料目录路径")}
                disabled={registering}
                onChange={(e) => setPathInput(e.target.value)}
              />
              <Button type="submit" variant="primary" size="sm" disabled={registering || !pathInput.trim()}>
                {registering ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                ) : (
                  <FolderPlus className="h-3.5 w-3.5" aria-hidden="true" />
                )}
                <span>{t("登记目录")}</span>
              </Button>
            </div>
          </form>
        )}
      </div>
    </Card>
  );
}
