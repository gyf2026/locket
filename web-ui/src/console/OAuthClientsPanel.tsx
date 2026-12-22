import { useCallback, useEffect, useState } from "react";
import { Loader2, Trash2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type { OAuthClientCreateResponse, OAuthClientItem } from "../lib/types";

export interface OAuthClientsManagerProps {
  active: boolean;
  mcpUrl?: string;
  showIntro?: boolean;
  refreshVersion?: number;
  onChanged?: () => void;
}

export function OAuthClientsManager({
  active,
  mcpUrl,
  showIntro = true,
  refreshVersion = 0,
  onChanged,
}: OAuthClientsManagerProps) {
  const { lang } = useI18n();
  const l = (zh: string, en: string) => (lang === "en" ? en : zh);
  const { toast, showError } = useToast();
  const confirm = useConfirm();

  const [items, setItems] = useState<OAuthClientItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [name, setName] = useState("Gemini");
  const [redirectsText, setRedirectsText] = useState("");
  const [created, setCreated] = useState<OAuthClientCreateResponse | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await apiGet<{ items: OAuthClientItem[] }>("/api/admin/oauth/clients");
      setItems(res.items ?? []);
    } catch (err) {
      showError(err);
    } finally {
      setLoading(false);
    }
  }, [showError]);

  useEffect(() => {
    if (active) void load();
  }, [active, refreshVersion, load]);

  async function handleCreate() {
    const cleanedName = name.trim();
    const uris = redirectsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    if (!cleanedName) {
      toast(l("请填写客户端名称", "Enter a client name"), true);
      return;
    }
    if (uris.length === 0) {
      toast(l("请至少填写一个重定向 URI", "Enter at least one redirect URI"), true);
      return;
    }
    setCreating(true);
    try {
      const res = await apiPost<OAuthClientCreateResponse>("/api/admin/oauth/clients", {
        name: cleanedName,
        redirect_uris: uris,
      });
      setCreated(res);
      setRedirectsText("");
      toast(l("已生成 OAuth 客户端凭据", "OAuth client credentials created"));
      await load();
      onChanged?.();
    } catch (err) {
      showError(err);
    } finally {
      setCreating(false);
    }
  }

  async function handleDelete(item: OAuthClientItem) {
    const ok = await confirm({
      title: l("删除 OAuth 客户端？", "Delete OAuth client?"),
      message: l(
        `删除「${item.client_name || item.client_id}」后，该客户端已签发的 OAuth 访问令牌和刷新令牌会立即失效。`,
        `Deleting “${item.client_name || item.client_id}” will immediately revoke its issued OAuth access and refresh tokens.`,
      ),
      confirmLabel: l("删除", "Delete"),
      danger: true,
    });
    if (!ok) return;
    setDeletingId(item.client_id);
    try {
      await apiPost("/api/admin/oauth/clients/delete", { client_id: item.client_id });
      if (created?.client_id === item.client_id) setCreated(null);
      toast(l("已删除 OAuth 客户端", "OAuth client deleted"));
      await load();
      onChanged?.();
    } catch (err) {
      showError(err);
    } finally {
      setDeletingId(null);
    }
  }

  return (
    <div className="space-y-4 text-sm">
      {mcpUrl && <CopyBox label="Streamable HTTP · OAuth MCP" text={mcpUrl} />}
      {showIntro && (
        <p className="m-0 text-xs text-[var(--text-muted)] leading-relaxed">
          {l(
            "支持自动发现与动态注册（DCR）的远程客户端可直接填入公网 HTTPS 的 /mcp 地址连接。若客户端要求手动填写 Client ID 与 Client Secret，请复制对方提供的重定向 URI 在下方生成。",
            "Remote clients supporting OAuth discovery and Dynamic Client Registration (DCR) can connect directly to your public HTTPS /mcp URL. If a client asks for a manual Client ID and Client Secret, paste its Redirect URI below to generate credentials.",
          )}
        </p>
      )}

      <div className="space-y-3 rounded-lg border border-[var(--border-hairline)] p-3">
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-xs font-medium">{l("名称", "Name")}</span>
            <input
              type="text"
              className="lk-input w-full text-xs"
              maxLength={80}
              value={name}
              placeholder="Gemini"
              onChange={(e) => setName(e.target.value)}
            />
          </label>
          <label className="block space-y-1 sm:col-span-2">
            <span className="text-xs font-medium">{l("重定向 URI（每行一个）", "Redirect URIs (one per line)")}</span>
            <textarea
              rows={2}
              className="lk-input w-full text-xs font-mono"
              value={redirectsText}
              placeholder="https://vertexaisearch.cloud.google.com/oauth-redirect"
              onChange={(e) => setRedirectsText(e.target.value)}
            />
          </label>
        </div>
        <div>
          <Button variant="primary" size="sm" disabled={creating} onClick={() => void handleCreate()}>
            {creating && <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />}
            <span>{l("生成客户端凭据", "Create client credentials")}</span>
          </Button>
        </div>
      </div>

      {created && (
        <div className="space-y-2 rounded-lg border border-[var(--accent)]/40 bg-[var(--accent-soft)] p-3">
          <Banner tone="warn">
            {l(
              "客户端密钥仅在生成时显示一次，请立即复制到目标客户端。关闭或刷新页面后无法再次查看。",
              "The client secret is shown only once. Copy it into your client now—it cannot be retrieved later.",
            )}
          </Banner>
          <CopyBox label="Client ID" text={created.client_id} />
          <CopyBox label="Client Secret" text={created.client_secret} />
        </div>
      )}

      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h4 className="m-0 text-xs font-semibold text-[var(--text-muted)]">
            {l("已登记的 OAuth 客户端", "Registered OAuth clients")}
          </h4>
          <Button size="sm" variant="ghost" disabled={loading} onClick={() => void load()}>
            {loading ? l("加载中…", "Loading…") : l("刷新", "Refresh")}
          </Button>
        </div>
        {items.length === 0 ? (
          <p className="m-0 text-xs text-[var(--text-muted)]">
            {loading
              ? l("正在加载…", "Loading…")
              : l("暂无手动创建或持有有效令牌的 OAuth 客户端。", "No manual or active OAuth clients yet.")}
          </p>
        ) : (
          <div className="space-y-2">
            {items.map((item) => (
              <div
                key={item.client_id}
                className="flex flex-wrap items-start justify-between gap-2 rounded-lg border border-[var(--border-hairline)] p-3"
              >
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium break-all">{item.client_name || item.client_id}</span>
                    <Badge tone={item.source === "manual" ? "local" : "cloud"}>
                      {item.source === "manual" ? l("手动", "Manual") : l("动态注册", "Dynamic")}
                    </Badge>
                    <span className="text-xs text-[var(--text-muted)]">
                      {l(`有效令牌 ${item.active_tokens}`, `${item.active_tokens} active token(s)`)}
                    </span>
                  </div>
                  <div className="text-xs font-mono text-[var(--text-muted)] break-all">{item.client_id}</div>
                  {item.token_names.length > 0 && (
                    <div className="text-xs text-[var(--text-muted)]">
                      {l("关联接入：", "Linked connections: ")}
                      {item.token_names.join(", ")}
                    </div>
                  )}
                  {item.created_by && (
                    <div className="text-[11px] text-[var(--text-muted)]">
                      {l("创建者：", "Created by: ")}
                      {item.created_by}
                    </div>
                  )}
                  <div className="text-[11px] text-[var(--text-muted)] break-all">
                    {item.redirect_uris.join(" · ")} · {fmtTime(item.created_at, lang)}
                  </div>
                </div>
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={deletingId === item.client_id}
                  onClick={() => void handleDelete(item)}
                >
                  <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{l("删除", "Delete")}</span>
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

export interface OAuthClientsPanelProps {
  open?: boolean;
  onOpenChange?: (open: boolean) => void;
  mcpUrl?: string;
  refreshVersion?: number;
  onChanged?: () => void;
}

export function OAuthClientsPanel({
  open: controlledOpen,
  onOpenChange,
  mcpUrl,
  refreshVersion = 0,
  onChanged,
}: OAuthClientsPanelProps = {}) {
  const { lang } = useI18n();
  const l = (zh: string, en: string) => (lang === "en" ? en : zh);

  const [internalOpen, setInternalOpen] = useState(false);
  const open = controlledOpen ?? internalOpen;
  const setOpen = useCallback(
    (next: boolean) => {
      if (onOpenChange) onOpenChange(next);
      else setInternalOpen(next);
    },
    [onOpenChange],
  );

  return (
    <details
      className="lk-details"
      open={open}
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{l("OAuth MCP 客户端（Gemini / Claude 等）", "OAuth MCP Clients (Gemini / Claude, etc.)")}</summary>
      {open && (
        <div className="pt-2">
          <OAuthClientsManager
            active={open}
            mcpUrl={mcpUrl}
            refreshVersion={refreshVersion}
            onChanged={onChanged}
          />
        </div>
      )}
    </details>
  );
}
