import { useEffect, useState } from "react";
import { Check, Copy } from "lucide-react";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { CheckboxRow } from "../components/CheckboxRow";
import { useConfirm } from "../components/ConfirmDialog";
import { CopyBox } from "../components/CopyBox";
import { useViewActive } from "../components/KeepAlive";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet } from "../lib/api";
import { copyText } from "../lib/copyText";
import type { ConnectionOptionsResponse, ConnectionResult } from "../lib/types";
import {
  activationSteps,
  firstMcpCallPrompt,
  firstSkillCallPrompt,
  isSkillOnlyClient,
  setupGuide,
  tokenSlot,
} from "./agentSetup";
import { clientLabel } from "./consoleHelpers";

function useText() {
  const { lang } = useI18n();
  return (zh: string, en: string) => lang === "zh" ? zh : en;
}

type Progress = {
  active: boolean;
  connected: boolean;
  policy_confirmed: boolean;
  pending_read: boolean;
  pending_write: boolean;
  history_days: number;
  has_receipt: boolean;
};

function ConnectionProgress({ name }: { name: string }) {
  const active = useViewActive();
  const [progress, setProgress] = useState<Progress>();
  const [offline, setOffline] = useState(false);
  const [retry, setRetry] = useState(0);
  const l = useText();
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    let timer: number;
    async function refresh() {
      if (document.visibilityState !== "hidden") {
        try {
          const status = await apiGet<Progress>("/api/admin/connections/progress?" + new URLSearchParams({ name }), controller.signal);
          if (controller.signal.aborted) return;
          setOffline(false);
          setProgress(status);
          if (!status.active || (status.policy_confirmed && !status.pending_read && !status.pending_write)) return;
        } catch {
          if (controller.signal.aborted) return;
          setOffline(true);
          return;
        }
      }
      timer = window.setTimeout(refresh, 5000);
    }
    void refresh();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [active, name, retry]);
  const state = offline ? l("暂时无法读取接入进度", "Cannot refresh progress")
    : !progress ? l("检查接入进度…", "Checking progress…")
    : !progress.active ? l("请检查接入授权", "Check access")
    : !progress.connected ? l("等待 Agent 首次调用", "Waiting for the first call")
    : !progress.policy_confirmed ? l("已连接，等待 Agent 确认权限和同步规则", "Connected. Waiting for policy confirmation")
    : progress.pending_read ? l("权限已确认，等待首次读取回执", "Policy confirmed. Waiting for the initial read receipt")
    : progress.pending_write ? l(`等待最近 ${progress.history_days} 天的历史补报回执`, `Waiting for the ${progress.history_days}-day backfill receipt`)
    : progress.has_receipt ? l("已收到首次同步回执", "Initial sync acknowledged")
    : l("权限已确认，无需首次同步", "Policy confirmed. No initial sync required");
  return <div className="flex flex-wrap items-center gap-2 rounded-lg bg-[var(--accent-soft)] p-3 text-sm">
    <span role="status" className="min-w-0 flex-1 break-all">{name} · {state}</span>
    <Button size="sm" variant="ghost" onClick={() => setRetry(x => x + 1)}>{l("刷新", "Refresh")}</Button>
  </div>;
}

function CopyAction({ text, label }: { text: string; label: string }) {
  const { toast } = useToast();
  const { t } = useI18n();
  const [copied, setCopied] = useState(false);
  return <Button variant="primary" onClick={async () => {
    try {
      await copyText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      toast(t("复制失败,请手动选中复制"), true);
    }
  }}>
    {copied ? <Check className="h-4 w-4" /> : <Copy className="h-4 w-4" />}
    {copied ? t("已复制") : label}
  </Button>;
}

function McpFields({ url, token }: { url: string; token: string }) {
  return <div className="space-y-2">
    <CopyBox label="Streamable HTTP · locket" text={url} />
    <CopyBox label="Authorization" text={"Bearer " + token} />
  </div>;
}

function SkillFields({ skillUrl, skillRepoUrl, apiBase, token }: {
  skillUrl: string;
  skillRepoUrl: string;
  apiBase: string;
  token: string;
}) {
  const l = useText();
  return <div className="space-y-2">
    {skillUrl && <CopyBox label={l("Skill 地址（实例直链）", "Skill URL (direct)")} text={skillUrl} />}
    {skillRepoUrl && <CopyBox label={l("Skill 地址（仓库）", "Skill URL (repository)")} text={skillRepoUrl} />}
    {apiBase && <CopyBox label="Skill HTTP API" text={apiBase} />}
    <CopyBox label="Authorization" text={"Bearer " + token} />
  </div>;
}

export function LocalManualSetup({ connection, copyToken }: {
  connection?: ConnectionResult;
  copyToken: () => void;
}) {
  const l = useText();
  const { lang } = useI18n();
  const [open, setOpen] = useState(false);
  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!open || connection) return;
    const controller = new AbortController();
    setUrl(null);
    apiGet<ConnectionOptionsResponse>("/api/admin/connections/options?client=other", controller.signal)
      .then(res => {
        if (!controller.signal.aborted) setUrl(res.options.find(o => o.via === "local" && o.available)?.url || "");
      })
      .catch(() => { if (!controller.signal.aborted) setUrl(""); });
    return () => controller.abort();
  }, [open, connection]);
  const address = connection?.url || url;
  const guide = open && connection && setupGuide(connection, lang, connection.client);
  return <details className="lk-details" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{l("手动添加自定义 MCP 服务", "Add a custom MCP server manually")}</summary>
    {open && <div className="space-y-3 text-sm">
      <p>{l("在本机客户端选择「添加 MCP」，名称填 locket，类型选 Streamable HTTP。已有 locket 时请编辑原条目，保留其他服务。", "On this computer, choose Add MCP, name it locket and select Streamable HTTP. Edit an existing locket entry in place and keep other servers.")}</p>
      {address ? <>
        <McpFields url={address} token={tokenSlot} />
        {guide && guide.config && <details className="lk-details">
          <summary>{l(`或使用客户端配置片段（${guide.format}）`, `Or use the client configuration snippet (${guide.format})`)}</summary>
          <CopyBox text={guide.config} />
        </details>}
        <p className="text-xs">{l("将 <LOCKET_TOKEN> 替换为下方复制的令牌，保留一个 Bearer 前缀。保存后按上方步骤启用并同步。", "Replace <LOCKET_TOKEN> with the token copied below. Keep one Bearer prefix. Save, then follow the steps above to enable and sync.")}</p>
        {connection
          ? <CopyAction text={connection.token} label={l("单独复制令牌", "Copy token separately")} />
          : <Button size="sm" onClick={copyToken}>{l("单独复制令牌（仅限本机本人）", "Copy token separately (local owner only)")}</Button>}
      </> : <p role="status">{address === null ? l("正在读取本机地址…", "Loading local address…") : l("无法读取本机地址，请收起后重试。", "Local address unavailable. Collapse and reopen to retry.")}</p>}
    </div>}
  </details>;
}

export function AgentSetupGuide({ name, result, clientId }: { name: string; result?: ConnectionResult; clientId?: string }) {
  const { t, lang, tb } = useI18n();
  const l = useText();
  const [language, setLanguage] = useState(lang);
  const [include, setInclude] = useState(false);
  const confirm = useConfirm();
  const client = result ? clientLabel(result.client, t) : "";
  const guide = result && setupGuide(result, language, client, include);
  const skillOnly = Boolean(guide?.isSkill || isSkillOnlyClient(result?.client ?? clientId));
  const sync = guide?.sync ?? (skillOnly ? firstSkillCallPrompt(name, language) : firstMcpCallPrompt(name, language));
  const warning = l("完整令牌会出现在提示词和配置中，可能留存在聊天记录。持有者可使用此接入的全部权限。请仅交给可信 Agent。", "The full token will be in the prompt and configuration, and may remain in chat history. Anyone with it can exercise this connection’s permissions. Share only with a trusted agent.");
  const fields = result && (guide?.isSkill
    ? <SkillFields
        skillUrl={guide.skillUrl}
        skillRepoUrl={guide.skillRepoUrl}
        apiBase={guide.apiBase}
        token={include ? result.token : tokenSlot}
      />
    : <McpFields url={result.url} token={include ? result.token : tokenSlot} />);
  const showFields = guide?.fields || result?.via === "local";
  const prompt = guide?.prompt ?? sync;
  const directLink = result?.setup.link;
  return <div className="space-y-4">
    <ConnectionProgress name={name} />
    {result?.notes?.map(note => <Banner key={note} tone="warn">{tb(note)}</Banner>)}
    {result && <p className="text-sm">{skillOnly
      ? l("当前客户端仅支持 Skill（不支持 MCP）。请发送下方配置提示词给 Agent，并在提示词中提供或让其安全获取下方 Skill 地址与令牌。", "This client supports Skill only (not MCP). Send the setup prompt below so the agent can read the Skill URL and connect with your token.")
      : guide?.fields
      ? l("在客户端添加 MCP 服务，填入下方地址和认证信息。若 Agent 支持自行配置，也可直接发送配置提示词。", "Add an MCP server with the address and credentials below. If the agent can configure itself, send the setup prompt directly.")
      : l(`在目标电脑上将提示词发给 ${client}。如果它不能修改设置，请展开手动配置。`, `Send the prompt to ${client} on the target computer. If it cannot edit settings, open manual setup.`)}</p>}
    <section className="space-y-2 text-sm leading-relaxed">
      <h3 className="font-medium">{skillOnly
        ? l("导入 Skill 并完成首次同步", "Import the Skill and run initial sync")
        : l("配置保存后，在客户端启用 locket", "After saving, enable locket in the client")}</h3>
      <ol className="list-decimal space-y-1 pl-5">
        {activationSteps(result?.client ?? clientId, lang).map(step => <li key={step}>{step}</li>)}
        <li>{result
          ? l("若还未同步，展开下方「单独开始首次同步」，复制指令发给 Agent。", "If sync hasn’t started, open “Run initial sync” below and send the instruction to your agent.")
          : l("复制下方首次同步指令，发给 Agent，再回到这里查看进度。", "Send the initial sync instructions below to your agent, then return here to check progress.")}</li>
      </ol>
    </section>
    {result && <CheckboxRow checked={include} label={l("包含令牌", "Include token")}
      onChange={async checked => {
        if (!checked) { setInclude(false); return; }
        if (await confirm({ title: l("在提示词中包含完整令牌？", "Include the full token?"), message: warning,
          confirmLabel: l("确认包含", "Include token"), danger: true })) setInclude(true);
      }} />}
    {include && <Banner tone="warn">{warning}</Banner>}
    <div className="flex flex-wrap items-center gap-2">
      <CopyAction key={language + String(include)} text={prompt} label={result ? l("复制配置提示词", "Copy setup prompt") : l("复制首次同步指令", "Copy initial sync instructions")} />
      <Button size="sm" variant="ghost" onClick={() => setLanguage(language === "zh" ? "en" : "zh")}>
        {language === "zh" ? "English" : "中文"}
      </Button>
    </div>
    {result && !include && <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] p-3">
      <p className="text-xs">{skillOnly
        ? l("提示词不含令牌。请引导 Agent 使用安全输入/密钥存储获取下方令牌，或将 <LOCKET_TOKEN> 替换为令牌。", "The prompt has no token. Have the agent obtain it via secure input/secret storage or replace <LOCKET_TOKEN> locally.")
        : l("提示词不含令牌。请在目标客户端的安全输入框填写，或在本机将 <LOCKET_TOKEN> 替换为令牌。", "The prompt has no token. Use the client's secret input or replace <LOCKET_TOKEN> locally.")}</p>
      <CopyAction text={result.token} label={l("单独复制令牌", "Copy token separately")} />
      <details><summary className="cursor-pointer text-xs">{t("显示令牌")}</summary>
        <code className="break-all text-xs">{result.token}</code>
      </details>
    </div>}
    {showFields && fields}
    <details className="lk-details">
      <summary>{l("查看提示词", "Preview prompt")}</summary>
      <pre className="whitespace-pre-wrap break-all text-xs leading-relaxed">{prompt}</pre>
    </details>
    {result && guide && !guide.isSkill && <>
      <details className="lk-details">
        <summary>{l("手动配置与其他接入方式", "Manual setup and alternatives")}</summary>
        <div className="space-y-3">
          {!showFields && fields}
          {guide.where && <p className="break-all text-xs">{guide.where}</p>}
          {guide.config && <CopyBox label={guide.format} text={guide.config} />}
          {guide.command && <details className="lk-details">
            <summary>{l("通过命令行添加", "Add via command line")}</summary>
            {guide.posix && <CopyBox label="macOS / Linux" text={guide.posix} />}
            {guide.windows && <CopyBox label={l("Windows（设置后重开终端）", "Windows (reopen terminal afterwards)")} text={guide.windows} />}
            <CopyBox text={guide.command} />
          </details>}
          {include && directLink && /^(cursor|vscode):/.test(directLink) &&
            <a className="text-sm underline" href={directLink}>{t("添加到 {0}", client)}</a>}
        </div>
      </details>
    </>}
    {result && guide && <details className="lk-details">
      <summary>{l("已配置或重启客户端？单独开始首次同步", "Already configured or restarted? Run initial sync")}</summary>
      <CopyBox text={sync} />
    </details>}
  </div>;
}
