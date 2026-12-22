import { useEffect, useState } from "react";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { CheckboxRow } from "../components/CheckboxRow";
import { Modal } from "../components/Modal";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";
import type { TokenInfo } from "../lib/types";

type Named = { id: number; name: string };
type Projects = Record<string, "read" | "write"> | null;
type Access = Named & {
  revision: number;
  paused: boolean;
  expired: boolean;
  paused_until: string | null;
  expires_at: string | null;
  projects: Projects;
  last_used: string | null;
  calls24: number;
  calls7: number;
  calls30: number;
  denied: number;
  history?: { at: string; before_value: string; after_value: string }[];
  calls?: { at: string; tool: string; outcome: string; resource: string }[];
  tools?: { tool: string; n: number }[];
};
type Overview = { items: Access[]; projects: Named[] };
type Sharing = { tokens: number[] | null; agents: Named[] };
const path = "/api/admin/agents/";
const date = (at: string | null) => (at ? new Date(at).toLocaleString() : "—");
const field =
  "rounded-md border border-[var(--border-hairline)] bg-[var(--bg-canvas)] p-2 text-sm";
function useLabel() {
  const { lang } = useI18n();
  return (zh: string, en: string) => (lang === "en" ? en : zh);
}

export function AgentAccess({ tokens }: { tokens: TokenInfo[] }) {
  const l = useLabel();
  const { showError } = useToast();
  const [data, setData] = useState<Overview>();
  const [edit, setEdit] = useState<Access>();
  const [pause, setPause] = useState("");
  const [expiry, setExpiry] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const key = JSON.stringify(
    tokens.map((t) => [t.name, t.scopes, t.created_at]),
  );
  useEffect(() => {
    let active = true;
    setLoading(true);
    setLoadFailed(false);
    apiGet<Overview>(path + "access")
      .then((v) => {
        if (active) setData(v);
      })
      .catch(() => {
        if (active) {
          setData(undefined);
          setLoadFailed(true);
        }
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [key, refresh]);
  function agentLabel(name: string) {
    const display = tokens.find(t => t.name === name)?.display_name;
    return display && display !== name ? `${display} (${name})` : name;
  }

  async function open(name: string) {
    setBusy(true);
    try {
      const v = await apiGet<Overview>(
        path + "access?name=" + encodeURIComponent(name),
      );
      setData(v);
      setEdit(v.items.find((a) => a.name === name));
      setPause("");
      setExpiry("");
    } catch (e) {
      showError(e);
    } finally {
      setBusy(false);
    }
  }
  async function save() {
    if (!edit) return;
    setBusy(true);
    try {
      await apiPost(path + "access", {
        name: edit.name,
        token_id: edit.id,
        revision: edit.revision,
        ...(pause ? { pause } : {}),
        ...(expiry
          ? {
              expires_at:
                expiry === "never"
                  ? null
                  : new Date(
                      Date.now() + Number(expiry) * 86400000,
                    ).toISOString(),
            }
          : {}),
        projects: edit.projects,
      });
      setEdit(undefined);
      setRefresh((r) => r + 1);
    } catch (e) {
      showError(e);
    } finally {
      setBusy(false);
    }
  }
  const rows =
    data?.items.filter((a) => tokens.some((t) => t.name === a.name)) || [];
  const admin = (a: Access) =>
    tokens.find((t) => t.name === a.name)?.scopes.includes("admin");
  const dormant = (a: Access) =>
    a.calls30 === 0 &&
    Date.parse(tokens.find((t) => t.name === a.name)?.created_at || "") <
      Date.now() - 30 * 86400000;
  if (!data) {
    if (!loadFailed) return null;
    return (
      <Banner
        tone="warn"
        actions={
          <Button size="sm" disabled={loading} onClick={() => setRefresh((r) => r + 1)}>
            {l("重试", "Retry")}
          </Button>
        }
      >
        {l("授权与访问记录加载失败。", "Failed to load access and activity records.")}
      </Banner>
    );
  }
  return (
    <details className="lk-details">
      <summary>
        <span>
          {l("授权与访问记录", "Access & activity")} · {l("管理权限", "Admin")}{" "}
          {rows.filter(admin).length} · {l("已暂停或到期", "Paused or expired")}{" "}
          {rows.filter((a) => a.paused || a.expired).length}
        </span>
      </summary>
      <p className="mt-1 text-xs text-[var(--text-muted)]">
        {l(
          "自本版本起记录 MCP 工具名、时间、结果和最多 20 个资源标识，明细保留 30 天。修改后由服务端自动下发。",
          "MCP usage starts with this release. Tool names, times, outcomes and up to 20 resource IDs are retained for 30 days. Policy changes apply automatically.",
        )}
      </p>
      <div className="table-wrap mt-3">
        <table>
          <thead>
            <tr>
              <th>Agent</th>
              <th>{l("项目范围", "Projects")}</th>
              <th>{l("到期", "Expires")}</th>
              <th>{l("最近使用", "Last used")}</th>
              <th>MCP 24h / 7d / 30d</th>
              <th>{l("拒绝 30 天", "Denied 30d")}</th>
              <th>
                <Button size="sm" disabled={loading} onClick={() => setRefresh((r) => r + 1)}>
                  {l("刷新", "Refresh")}
                </Button>
              </th>
            </tr>
          </thead>
          <tbody>
            {rows.map((a) => (
              <tr key={a.id}>
                <td>
                  {agentLabel(a.name)}{" "}
                  {admin(a) && (
                    <Badge tone="warn">admin</Badge>
                  )}{" "}
                  {dormant(a) && (
                    <Badge tone="warn">
                      {l("近 30 天无调用记录", "No recorded calls in 30 days")}
                    </Badge>
                  )}{" "}
                  {a.expired && l("已到期", "Expired")}{" "}
                  {a.paused && l("暂停中", "Paused")}
                </td>
                <td>
                  {a.projects === null
                    ? l("不限", "All")
                    : Object.keys(a.projects).length}
                </td>
                <td>{date(a.expires_at)}</td>
                <td>{date(a.last_used)}</td>
                <td>
                  {a.calls24} / {a.calls7} / {a.calls30}
                </td>
                <td>{a.denied}</td>
                <td>
                  <Button
                    size="sm"
                    disabled={busy}
                    onClick={() => open(a.name)}
                  >
                    {l("管理授权", "Manage")}
                  </Button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {edit && (
        <Modal
          open
          title={agentLabel(edit.name)}
          hideCloseButton={busy}
          onClose={() => { if (!busy) setEdit(undefined); }}
          maxWidthClass="max-w-3xl"
          footer={
            <>
              <Button disabled={busy} onClick={() => setEdit(undefined)}>
                {l("取消", "Cancel")}
              </Button>
              <Button variant="primary" disabled={busy} onClick={save}>
                {l("保存授权", "Save access")}
              </Button>
            </>
          }
        >
          <div className="space-y-4 text-sm">
            <div className="flex flex-wrap gap-3">
              <label>
                {l("接入", "Access")}{" "}
                <select
                  className={field}
                  value={pause}
                  onChange={(e) => setPause(e.target.value)}
                >
                  <option value="">
                    {edit.paused
                      ? edit.paused_until === "manual"
                        ? l("已暂停", "Paused")
                        : l("暂停至 ", "Paused until ") +
                          date(edit.paused_until)
                      : l("保持启用", "Enabled")}
                  </option>
                  {edit.paused && (
                    <option value="resume">{l("恢复", "Resume")}</option>
                  )}
                  <option value="hour">
                    {l("暂停 1 小时", "Pause 1 hour")}
                  </option>
                  <option value="day">
                    {l("暂停 24 小时", "Pause 24 hours")}
                  </option>
                  <option value="manual">
                    {l("暂停至手动恢复", "Pause indefinitely")}
                  </option>
                </select>
              </label>
              <label>
                {l("有效期", "Expiry")}{" "}
                <select
                  className={field}
                  value={expiry}
                  onChange={(e) => setExpiry(e.target.value)}
                >
                  <option value="">
                    {edit.expires_at
                      ? date(edit.expires_at)
                      : l("长期", "No expiry")}
                  </option>
                  {[1, 7, 30, 90].map((n) => (
                    <option key={n} value={n}>
                      {n}
                      {l(" 天后", " days from now")}
                    </option>
                  ))}
                  <option value="never">
                    {l("取消到期限制", "Remove expiry")}
                  </option>
                </select>
              </label>
            </div>
            <CheckboxRow
              checked={edit.projects !== null}
              disabled={Boolean(admin(edit))}
              disabledReason={admin(edit) ? l("限制项目前请先移除 admin", "Remove admin before restricting projects") : undefined}
              onChange={(checked) => setEdit({ ...edit, projects: checked ? {} : null })}
              label={l("仅允许指定项目", "Restrict to selected projects")}
            />
            {edit.projects !== null && (
              <>
                <p>
                  {l(
                    "仍需分类授权。未选项目及归属不明的项目记录、原文和旧汇总不可访问。独立画像按分类授权。",
                    "Category permissions still apply. Unselected or unattributed project data, originals and legacy summaries are blocked. Standalone profile access follows category grants.",
                  )}
                </p>
                <div className="max-h-64 overflow-auto">
                  {data.projects.length === 0 && (
                    <p>{l("暂无项目。可在「新增事实」中填写项目名称，保存后回来授权。",
                      "No projects yet. Enter a project name in Add fact, save it, then return to grant access.")}</p>
                  )}
                  {data.projects.map((p) => (
                    <label
                      key={p.id}
                      className="flex justify-between items-center py-1 gap-2"
                    >
                      {p.name} #{p.id}
                      <select
                        className={field}
                        value={edit.projects?.[p.id] || ""}
                        onChange={(e) => {
                          const projects = { ...edit.projects };
                          const mode = e.target.value;
                          if (mode === "read" || mode === "write")
                            projects[p.id] = mode;
                          else delete projects[p.id];
                          setEdit({ ...edit, projects });
                        }}
                      >
                        <option value="">{l("禁止", "Blocked")}</option>
                        <option value="read">{l("只读", "Read")}</option>
                        <option value="write">{l("读写", "Read/write")}</option>
                      </select>
                    </label>
                  ))}
                </div>
              </>
            )}
            <details>
              <summary className="cursor-pointer">
                {l("权限变更", "Permission changes")} ({edit.history?.length})
              </summary>
              {edit.history?.map((h, i) => (
                <p key={i} className="my-2 break-all text-xs">
                  {date(h.at)} · {h.before_value} → {h.after_value}
                </p>
              ))}
            </details>
            <details>
              <summary className="cursor-pointer">
                {l(
                  "近 30 天 MCP 调用与最近 50 条记录",
                  "MCP calls in 30 days and latest 50 events",
                )}
              </summary>
              <p className="my-2">
                {edit.tools?.map((t) => t.tool + " × " + t.n).join(" · ")}
              </p>
              {edit.calls?.map((c, i) => (
                <p key={i} className="break-all text-xs py-1">
                  {date(c.at)} · {c.tool} · {c.outcome} {c.resource}
                </p>
              ))}
            </details>
          </div>
        </Modal>
      )}
    </details>
  );
}

export function FactSharing({ id }: { id: number }) {
  const [state, set] = useState<Sharing>();
  const [busy, setBusy] = useState(false);
  const { showError } = useToast();
  const l = useLabel();
  async function request(save = false) {
    setBusy(true);
    try {
      if (save && state) {
        await apiPost(path + "sharing", { id, tokens: state.tokens });
        set(undefined);
      } else set(await apiGet<Sharing>(path + "sharing?id=" + id));
    } catch (e) {
      showError(e);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <Button size="sm" disabled={busy} onClick={() => request()}>
        {l("共享范围", "Sharing")}
      </Button>
      {state && (
        <Modal
          open
          title={l("这条记忆的共享范围", "Sharing this fact")}
          hideCloseButton={busy}
          onClose={() => { if (!busy) set(undefined); }}
          footer={
            <>
              <Button disabled={busy} onClick={() => set(undefined)}>
                {l("取消", "Cancel")}
              </Button>
              <Button
                variant="primary"
                disabled={busy}
                onClick={() => request(true)}
              >
                {l("保存", "Save")}
              </Button>
            </>
          }
        >
          <div className="space-y-3 text-sm">
            <CheckboxRow
              checked={state.tokens === null}
              onChange={(checked) => set({ ...state, tokens: checked ? null : [] })}
              label={l(
                "沿用分类和项目权限",
                "Follow category and project permissions",
              )}
            />
            {state.tokens !== null && (
              <>
                <p>
                  {l(
                    "不选即仅本人。选中的接入仍需分类和项目权限。未获共享的接入无法读取未分区原文和旧汇总。管理 Agent 仍可调整基础设置和普通授权。",
                    "Leave empty for owner only. Selected agents still need category and project grants. Excluded agents lose access to unpartitioned originals and legacy summaries. Admins retain basic settings and ordinary grants.",
                  )}
                </p>
                {state.agents.map((a) => (
                  <CheckboxRow
                    key={a.id}
                    checked={Boolean(state.tokens?.includes(a.id))}
                    onChange={(checked) =>
                      set({
                        ...state,
                        tokens: checked
                          ? [...(state.tokens || []), a.id]
                          : (state.tokens || []).filter((i) => i !== a.id),
                      })
                    }
                    label={a.name}
                  />
                ))}
              </>
            )}
          </div>
        </Modal>
      )}
    </>
  );
}
