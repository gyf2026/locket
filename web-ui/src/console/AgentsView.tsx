import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, ChevronDown, ExternalLink, KeyRound, Plus, RefreshCw, Shield, Trash2 } from "lucide-react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { Modal } from "../components/Modal";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import { fmtTime } from "../lib/format";
import type {
  AdminLogEntry,
  ConnectionOption,
  ConnectionOptionsResponse,
  ConnectionResult,
  ConnectionSetupBlock,
  TokenInfo,
} from "../lib/types";
import type { LiveStatusState } from "../lib/useLiveStatus";
import { navigateTo, resolveLegacyHash } from "../router";
import { clientLabel, scopeLabel, useConsoleAction, viaLabel } from "./consoleHelpers";

const CLIENT_IDS = ["kiro", "claude-code", "cursor", "vscode", "codex", "other"] as const;
const DEFAULT_NAMES: Record<string, string> = {
  kiro: "kiro",
  "claude-code": "claude-code",
  cursor: "cursor",
  vscode: "vscode",
  codex: "codex",
  other: "agent",
};
const SCOPE_IDS = ["read", "write", "delete", "admin"] as const;

export interface AgentsViewProps {
  live: LiveStatusState;
}

function SetupInstructions({
  clientId,
  setup,
  token,
}: {
  clientId: string;
  setup: ConnectionSetupBlock;
  token: string;
}) {
  const { t } = useI18n();
  const name = clientLabel(clientId, t);

  if (clientId === "kiro") {
    return (
      <div className="space-y-3">
        {setup.link && (
          <div>
            <a
              href={setup.link}
              target={setup.link.startsWith("https:") ? "_blank" : undefined}
              rel="noopener"
              className="lk-btn lk-btn-primary px-3.5 py-1.5 text-sm no-underline"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("添加到 Kiro")}</span>
            </a>
          </div>
        )}
        {setup.path && (
          <p className="m-0 text-xs leading-relaxed text-[var(--text-muted)]">
            {t(
              "链接经过 kiro.dev 网页打开 Kiro,令牌会出现在它的网址里。介意的话,把下面的配置粘贴到 {0}(已有内容时只加 locket 这一项),保存后 Kiro 自动连接。",
              setup.path,
            )}
          </p>
        )}
        {setup.json && <CopyBox text={setup.json} />}
      </div>
    );
  }

  if (clientId === "cursor" || clientId === "vscode") {
    return (
      <div className="space-y-2">
        {setup.link && (
          <div>
            <a
              href={setup.link}
              target={setup.link.startsWith("https:") ? "_blank" : undefined}
              rel="noopener"
              className="lk-btn lk-btn-primary px-3.5 py-1.5 text-sm no-underline"
            >
              <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{t("添加到 {0}", name)}</span>
            </a>
          </div>
        )}
        <p className="m-0 text-xs text-[var(--text-muted)]">
          {t("点击后 {0} 会打开并请你确认添加。", name)}
        </p>
        {setup.json && <CopyBox text={setup.json} />}
      </div>
    );
  }

  if (clientId === "codex" && setup.env_posix) {
    return (
      <div className="space-y-3">
        <CopyBox text={setup.env_posix} label={t("先把令牌设为环境变量。macOS、Linux:")} />
        {setup.env_windows && (
          <CopyBox text={setup.env_windows} label={t("Windows(设置后重新打开终端):")} />
        )}
        {setup.command && (
          <CopyBox text={setup.command} label={t("再运行这条命令,然后重新打开 Codex:")} />
        )}
      </div>
    );
  }

  if (clientId === "claude-code" || clientId === "codex") {
    return (
      <div className="space-y-3">
        {setup.command && (
          <CopyBox text={setup.command} label={t("在终端运行这条命令,然后重新打开 {0}:", name)} />
        )}
      </div>
    );
  }

  return (
    <div className="space-y-3">
      {setup.json && (
        <CopyBox text={setup.json} label={t("HTTP 方式(服务运行时可用,管理工具立即生效):")} />
      )}
      {setup.stdio && (
        <CopyBox text={setup.stdio} label={t("stdio 方式(客户端自己启动 Locket 的 MCP 进程):")} />
      )}
      <CopyBox text={token} label={t("令牌:")} />
    </div>
  );
}

export function AgentsView({ live }: AgentsViewProps) {
  const { t, tb, lang } = useI18n();
  const confirm = useConfirm();
  const act = useConsoleAction(live);

  const [tokens, setTokens] = useState<TokenInfo[]>([]);
  const [logItems, setLogItems] = useState<AdminLogEntry[]>([]);
  const [loading, setLoading] = useState(true);

  // Builder state
  const [client, setClient] = useState<string>("kiro");
  const [name, setName] = useState<string>(DEFAULT_NAMES.kiro);
  const [scopes, setScopes] = useState<string[]>(["read", "write"]);
  const [viaOptions, setViaOptions] = useState<ConnectionOption[]>([]);
  const [via, setVia] = useState<string>("local");
  const [publicAdminConfirmed, setPublicAdminConfirmed] = useState(false);
  const [creating, setCreating] = useState(false);

  // Result card
  const [createdResult, setCreatedResult] = useState<ConnectionResult | null>(null);
  const [promptLang, setPromptLang] = useState<"zh" | "en">(lang);
  const resultRef = useRef<HTMLDivElement | null>(null);

  // Scope edit modal
  const [editingToken, setEditingToken] = useState<TokenInfo | null>(null);
  const [editingScopes, setEditingScopes] = useState<string[]>([]);
  const [savingScopes, setSavingScopes] = useState(false);

  useEffect(() => {
    setPromptLang(lang);
  }, [lang]);

  const loadTokensAndLog = useCallback(async () => {
    try {
      const [tokRes, logRes] = await Promise.all([
        apiGet<{ items: TokenInfo[] }>("/api/admin/tokens"),
        apiGet<{ items: AdminLogEntry[] }>("/api/admin/log").catch(() => ({ items: [] })),
      ]);
      setTokens(tokRes.items ?? []);
      setLogItems(logRes.items ?? []);
    } finally {
      setLoading(false);
    }
  }, []);

  const loadViaOptions = useCallback(async (selectedClient: string) => {
    try {
      const res = await apiGet<ConnectionOptionsResponse>(
        `/api/admin/connections/options?${new URLSearchParams({ client: selectedClient })}`,
      );
      const opts = res.options ?? [];
      setViaOptions(opts);
      setVia((prev) => {
        if (opts.some((o) => o.via === prev && o.available)) return prev;
        if (res.default && opts.some((o) => o.via === res.default && o.available)) return res.default;
        return opts.find((o) => o.available)?.via ?? "local";
      });
    } catch {
      setViaOptions([]);
    }
  }, []);

  useEffect(() => {
    void loadTokensAndLog();
  }, [loadTokensAndLog]);

  useEffect(() => {
    void loadViaOptions(client);
  }, [client, loadViaOptions]);

  const handleClientChange = (nextClient: string) => {
    setClient(nextClient);
    const trimmed = name.trim();
    if (!trimmed || Object.values(DEFAULT_NAMES).includes(trimmed)) {
      setName(DEFAULT_NAMES[nextClient] || "agent");
    }
  };

  const toggleScope = (sc: string) => {
    setScopes((prev) => (prev.includes(sc) ? prev.filter((item) => item !== sc) : [...prev, sc]));
  };

  const needsPublicAdminConfirm = via === "public" && scopes.includes("admin");

  const handleCreate = async () => {
    setCreating(true);
    try {
      const res = await act(() =>
        apiPost<ConnectionResult>("/api/admin/connections", {
          client,
          name: name.trim(),
          via,
          scopes,
          confirm: publicAdminConfirmed,
        }),
      );
      if (res) {
        setCreatedResult(res);
        setPublicAdminConfirmed(false);
        await loadTokensAndLog();
      }
    } finally {
      setCreating(false);
    }
  };

  const openEditScopes = (tok: TokenInfo) => {
    setEditingToken(tok);
    setEditingScopes([...tok.scopes]);
  };

  const handleSaveScopes = async () => {
    if (!editingToken) return;
    setSavingScopes(true);
    try {
      const res = await act(
        () =>
          apiPost("/api/admin/connections/update", {
            name: editingToken.name,
            scopes: editingScopes,
          }),
        t("权限已修改,立即生效"),
      );
      if (res) {
        setEditingToken(null);
        await loadTokensAndLog();
      }
    } finally {
      setSavingScopes(false);
    }
  };

  const handleRotate = async (tok: TokenInfo) => {
    const ok = await confirm({
      title: t("重新获取"),
      message: t(
        "重新获取 {0} 的接入信息?会生成新令牌,旧令牌立即失效,要在客户端里换成新的。",
        tok.name,
      ),
      confirmLabel: t("重新获取"),
    });
    if (!ok) return;
    const res = await act(() =>
      apiPost<ConnectionResult>("/api/admin/connections/rotate", { name: tok.name }),
    );
    if (res) {
      setCreatedResult(res);
      await loadTokensAndLog();
      window.setTimeout(() => {
        resultRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }, 50);
    }
  };

  const handleRevoke = async (tok: TokenInfo) => {
    const ok = await confirm({
      title: t("吊销"),
      message: t("吊销 {0}?使用它的 Agent 或设备会立刻失去访问权限。", tok.name),
      confirmLabel: t("吊销"),
      danger: true,
    });
    if (!ok) return;
    await act(
      () => apiPost("/api/admin/connections/revoke", { name: tok.name }),
      t("已吊销"),
    );
    await loadTokensAndLog();
  };

  const liveTokens = tokens.filter((tok) => !tok.revoked);
  const revokedCount = tokens.length - liveTokens.length;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="m-0 text-xl font-semibold tracking-tight">{t("Agent 与令牌")}</h1>
      </div>

      {/* Connection Builder */}
      <Card
        title={
          <span className="flex items-center gap-1.5">
            <Bot className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
            <span>{t("接入 Agent")}</span>
          </span>
        }
        subtitle={t(
          "选客户端、权限和接入方式,创建后点一下或复制一条命令就能接入,并附推荐提示词。每个 Agent 或设备用一份接入,可以建多份。填写密钥始终只能在这里由你完成。",
        )}
      >
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("客户端")}</span>
              <select
                className="lk-input w-full text-sm"
                value={client}
                onChange={(e) => handleClientChange(e.target.value)}
              >
                {CLIENT_IDS.map((id) => (
                  <option key={id} value={id}>
                    {clientLabel(id, t)}
                  </option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-medium text-[var(--text-muted)]">{t("名称")}</span>
              <input
                type="text"
                className="lk-input w-full text-sm"
                placeholder={t("名称,如 claude、cursor、phone")}
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </label>
          </div>

          <div className="space-y-1.5">
            <div className="text-xs font-medium text-[var(--text-muted)]">{t("权限")}</div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {SCOPE_IDS.map((sc) => (
                <label
                  key={sc}
                  className="flex items-center gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm cursor-pointer"
                >
                  <input
                    type="checkbox"
                    checked={scopes.includes(sc)}
                    onChange={() => toggleScope(sc)}
                  />
                  <span>{scopeLabel(sc, t)}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="space-y-1.5">
            <div className="text-xs font-medium text-[var(--text-muted)]">{t("接入方式")}</div>
            <div className="space-y-2">
              {viaOptions.map((opt) => {
                const targetHash = opt.page
                  ? resolveLegacyHash(`#/${opt.page}`) ?? `#/${opt.page}`
                  : "#/console/devices?tab=network";
                return (
                  <label
                    key={opt.via}
                    className={`flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm ${
                      opt.available ? "cursor-pointer" : "opacity-65"
                    }`}
                  >
                    <input
                      type="radio"
                      name="agent-via"
                      value={opt.via}
                      checked={via === opt.via}
                      disabled={!opt.available}
                      onChange={() => setVia(opt.via)}
                    />
                    <span className="font-medium">{viaLabel(opt.via, t)}</span>
                    {opt.available ? (
                      opt.url && (
                        <span className="font-mono text-xs text-[var(--text-muted)]">
                          {opt.url}
                        </span>
                      )
                    ) : (
                      <span className="text-xs text-[var(--text-muted)]">
                        {opt.reason ? tb(opt.reason) : ""}{" "}
                        {opt.page && (
                          <button
                            type="button"
                            className="cursor-pointer border-0 bg-transparent p-0 text-[var(--accent)] hover:underline"
                            onClick={() => navigateTo(targetHash)}
                          >
                            {t("去设置")}
                          </button>
                        )}
                      </span>
                    )}
                  </label>
                );
              })}
            </div>
          </div>

          {needsPublicAdminConfirm && (
            <Banner tone="warn">
              <label className="inline-flex items-start gap-2 text-xs leading-relaxed cursor-pointer">
                <input
                  type="checkbox"
                  className="mt-0.5 shrink-0"
                  checked={publicAdminConfirmed}
                  onChange={(e) => setPublicAdminConfirmed(e.target.checked)}
                />
                <span>
                  {t(
                    "我了解:公网接入带管理权限,任何拿到令牌的人都能改我的 Locket 设置。",
                  )}
                </span>
              </label>
            </Banner>
          )}

          <div>
            <Button variant="primary" disabled={creating} onClick={handleCreate}>
              <Plus className="h-4 w-4" aria-hidden="true" />
              <span>{t("创建并接入")}</span>
            </Button>
          </div>
        </div>
      </Card>

      {/* Connection Setup Result */}
      {createdResult && (
        <div ref={resultRef}>
          <Card
            title={
              <span className="flex items-center gap-1.5">
                <KeyRound className="h-4 w-4 text-[var(--accent)]" aria-hidden="true" />
                <span>{createdResult.name}</span>
              </span>
            }
          >
            <div className="space-y-4">
              <Banner tone="info">
                {t(
                  "接入 {0} 已创建,令牌只显示这一次。不用时在下面的列表里吊销。",
                  createdResult.name,
                )}
              </Banner>

              <dl className="grid grid-cols-[auto_1fr] gap-x-5 gap-y-1.5 text-sm">
                <dt className="text-[var(--text-muted)]">{t("客户端")}</dt>
                <dd className="m-0 font-medium">{clientLabel(createdResult.client, t)}</dd>
                <dt className="text-[var(--text-muted)]">{t("接入方式")}</dt>
                <dd className="m-0">{viaLabel(createdResult.via, t)}</dd>
                <dt className="text-[var(--text-muted)]">{t("地址")}</dt>
                <dd className="m-0 font-mono text-xs self-center break-all">
                  {createdResult.url}
                </dd>
                <dt className="text-[var(--text-muted)]">{t("权限")}</dt>
                <dd className="m-0 text-xs self-center">
                  {createdResult.scopes.map((sc) => scopeLabel(sc, t)).join(t("、"))}
                </dd>
              </dl>

              {createdResult.notes?.map((note, idx) => (
                <Banner key={idx} tone="warn">
                  {tb(note)}
                </Banner>
              ))}

              <SetupInstructions
                clientId={createdResult.client}
                setup={createdResult.setup}
                token={createdResult.token}
              />

              <div className="space-y-2 border-t border-[var(--border-hairline)] pt-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="m-0 text-sm font-semibold">{t("推荐提示词")}</h3>
                    <p className="mt-0.5 mb-0 text-xs text-[var(--text-muted)]">
                      {t(
                        "粘贴到这个 Agent 的规则、指令或系统提示词里,它就知道什么时候读、写记忆。",
                      )}
                    </p>
                  </div>
                  <div className="flex items-center gap-1">
                    <Button
                      size="sm"
                      variant={promptLang === "zh" ? "primary" : "default"}
                      onClick={() => setPromptLang("zh")}
                    >
                      ZH
                    </Button>
                    <Button
                      size="sm"
                      variant={promptLang === "en" ? "primary" : "default"}
                      onClick={() => setPromptLang("en")}
                    >
                      EN
                    </Button>
                  </div>
                </div>
                <CopyBox text={createdResult.prompt[promptLang]} />
              </div>
            </div>
          </Card>
        </div>
      )}

      {/* Active Connections Table */}
      <Card title={t("已有接入")}>
        {loading ? (
          <p className="m-0 text-sm text-[var(--text-muted)]">{t("加载中…")}</p>
        ) : liveTokens.length > 0 ? (
          <div className="space-y-2.5">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("名称")}</th>
                    <th>{t("客户端")}</th>
                    <th>{t("接入方式")}</th>
                    <th>{t("权限")}</th>
                    <th>{t("创建")}</th>
                    <th className="text-right">{t("操作")}</th>
                  </tr>
                </thead>
                <tbody>
                  {liveTokens.map((tok) => {
                    const isOwner = tok.scopes.includes("owner");
                    return (
                      <tr key={tok.name}>
                        <td className="font-mono text-sm font-medium">{tok.name}</td>
                        <td className="text-sm">
                          {tok.device ? t("小智设备") : clientLabel(tok.client, t)}
                        </td>
                        <td className="text-sm">{viaLabel(tok.via, t)}</td>
                        <td className="text-xs text-[var(--text-muted)]">
                          <div className="flex flex-wrap gap-1">
                            {tok.scopes.map((sc) => (
                              <Badge key={sc}>{sc}</Badge>
                            ))}
                          </div>
                        </td>
                        <td className="text-xs tabular-nums text-[var(--text-muted)]">
                          <div>{fmtTime(tok.created_at, lang)}</div>
                          {tok.created_by && tok.created_by !== "owner" && (
                            <div className="mt-0.5">{t("由 {0} 创建", tok.created_by)}</div>
                          )}
                        </td>
                        <td className="text-right">
                          {isOwner ? (
                            <span className="text-xs text-[var(--text-muted)]">
                              {t("本人令牌,用命令行管理")}
                            </span>
                          ) : (
                            <div className="inline-flex flex-wrap justify-end gap-1.5">
                              <Button size="sm" onClick={() => openEditScopes(tok)}>
                                <Shield className="h-3 w-3" aria-hidden="true" />
                                <span>{t("修改权限")}</span>
                              </Button>
                              {!tok.device && (
                                <Button size="sm" onClick={() => handleRotate(tok)}>
                                  <RefreshCw className="h-3 w-3" aria-hidden="true" />
                                  <span>{t("重新获取")}</span>
                                </Button>
                              )}
                              <Button
                                size="sm"
                                variant="danger"
                                onClick={() => handleRevoke(tok)}
                              >
                                <Trash2 className="h-3 w-3" aria-hidden="true" />
                                <span>{t("吊销")}</span>
                              </Button>
                            </div>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            {revokedCount > 0 && (
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("另有 {0} 份已吊销的接入。", revokedCount)}
              </p>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <p className="m-0 text-sm text-[var(--text-muted)]">{t("还没有接入。")}</p>
            {revokedCount > 0 && (
              <p className="m-0 text-xs text-[var(--text-muted)]">
                {t("另有 {0} 份已吊销的接入。", revokedCount)}
              </p>
            )}
          </div>
        )}
      </Card>

      {/* Collapsible Admin Audit Log */}
      <details className="lk-card overflow-hidden">
        <summary className="flex cursor-pointer items-center justify-between px-4 py-3.5 text-base font-semibold select-none sm:px-5">
          <span>{t("最近的管理操作")}</span>
          <ChevronDown className="h-4 w-4 text-[var(--text-muted)]" aria-hidden="true" />
        </summary>
        <div className="border-t border-[var(--border-hairline)] p-4 sm:p-5">
          {logItems.length > 0 ? (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("时间")}</th>
                    <th>{t("操作者")}</th>
                    <th>{t("操作")}</th>
                    <th>{t("内容")}</th>
                  </tr>
                </thead>
                <tbody>
                  {logItems.map((entry, idx) => (
                    <tr key={`${entry.at}-${idx}`}>
                      <td className="text-xs tabular-nums whitespace-nowrap text-[var(--text-muted)]">
                        {fmtTime(entry.at, lang)}
                      </td>
                      <td className="font-mono text-xs">{entry.actor}</td>
                      <td className="font-mono text-xs">{entry.action}</td>
                      <td className="text-xs text-[var(--text-muted)] break-all">{entry.detail}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <p className="m-0 text-sm text-[var(--text-muted)]">{t("还没有记录。")}</p>
          )}
        </div>
      </details>

      {/* Edit Scopes Modal */}
      <Modal
        open={editingToken !== null}
        onClose={() => setEditingToken(null)}
        title={
          editingToken ? `${t("修改权限")} · ${editingToken.name}` : t("修改权限")
        }
        maxWidthClass="max-w-md"
        footer={
          <>
            <Button onClick={() => setEditingToken(null)}>{t("取消")}</Button>
            <Button variant="primary" disabled={savingScopes} onClick={handleSaveScopes}>
              {t("保存")}
            </Button>
          </>
        }
      >
        <div className="space-y-2.5">
          {SCOPE_IDS.map((sc) => (
            <label
              key={sc}
              className="flex items-center gap-2.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-3 py-2 text-sm cursor-pointer"
            >
              <input
                type="checkbox"
                checked={editingScopes.includes(sc)}
                onChange={() =>
                  setEditingScopes((prev) =>
                    prev.includes(sc) ? prev.filter((item) => item !== sc) : [...prev, sc],
                  )
                }
              />
              <span>{scopeLabel(sc, t)}</span>
            </label>
          ))}
        </div>
      </Modal>
    </div>
  );
}
