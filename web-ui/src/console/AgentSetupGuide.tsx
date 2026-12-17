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
import type { ConnectionResult } from "../lib/types";
import { firstMcpCallPrompt, setupGuide, tokenSlot } from "./agentSetup";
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
    : !progress.connected ? l("等待 Agent 首次调用", "Waiting for the first MCP call")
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

export function AgentSetupGuide({ name, result }: { name: string; result?: ConnectionResult }) {
  const { t, lang, tb } = useI18n();
  const l = useText();
  const [language, setLanguage] = useState(lang);
  const [include, setInclude] = useState(false);
  const confirm = useConfirm();
  const client = result ? clientLabel(result.client, t) : "";
  const guide = result && setupGuide(result, language, client, include);
  const sync = firstMcpCallPrompt(name, language);
  const warning = l("完整令牌会出现在提示词和配置中，可能留存在聊天记录。持有者可使用此接入的全部权限。请仅交给可信 Agent。", "The full token will be in the prompt and configuration, and may remain in chat history. Anyone with it can exercise this connection’s permissions. Share only with a trusted agent.");
  const fields = result && <div className="space-y-2">
    <CopyBox label="Streamable HTTP · locket" text={result.url} />
    <CopyBox label="Authorization" text={"Bearer " + (include ? result.token : tokenSlot)} />
  </div>;
  const prompt = guide?.prompt ?? sync;
  const directLink = result?.setup.link;
  return <div className="space-y-4">
    <ConnectionProgress name={name} />
    {result?.notes?.map(note => <Banner key={note} tone="warn">{tb(note)}</Banner>)}
    <p className="text-sm">{!result
      ? l("请向已配置的 Agent 发送以下指令。若刚写入配置，请先重载 MCP 或重新打开客户端。", "Send this instruction to the configured agent. If settings just changed, reload MCP or reopen the client first.")
      : guide?.fields
        ? l("在客户端添加 MCP 服务，填入下方地址和认证信息。若 Agent 支持自行配置，也可直接发送配置提示词。", "Add an MCP server with the address and credentials below. If the agent can configure itself, send the setup prompt directly.")
        : l(`在目标电脑上将提示词发给 ${client}。如果它不能修改设置，请展开手动配置。`, `Send the prompt to ${client} on the target computer. If it cannot edit settings, open manual setup.`)}</p>
    {result && <CheckboxRow checked={include} label={l("包含令牌", "Include token")}
      onChange={async checked => {
        if (!checked) { setInclude(false); return; }
        if (await confirm({ title: l("在提示词中包含完整令牌？", "Include the full token?"), message: warning,
          confirmLabel: l("确认包含", "Include token"), danger: true })) setInclude(true);
      }} />}
    {include && <Banner tone="warn">{warning}</Banner>}
    {guide?.fields && fields}
    <div className="flex flex-wrap items-center gap-2">
      <CopyAction key={language + String(include)} text={prompt} label={result ? l("复制配置提示词", "Copy setup prompt") : l("复制首次同步指令", "Copy initial sync instructions")} />
      <Button size="sm" variant="ghost" onClick={() => setLanguage(language === "zh" ? "en" : "zh")}>
        {language === "zh" ? "English" : "中文"}
      </Button>
    </div>
    {result && !include && <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] p-3">
      <p className="text-xs">{l("提示词不含令牌。请在目标客户端的安全输入框填写，或在本机将 <LOCKET_TOKEN> 替换为令牌。", "The prompt has no token. Use the client's secret input or replace <LOCKET_TOKEN> locally.")}</p>
      <CopyAction text={result.token} label={l("单独复制令牌", "Copy token separately")} />
      <details><summary className="cursor-pointer text-xs">{t("显示令牌")}</summary>
        <code className="break-all text-xs">{result.token}</code>
      </details>
    </div>}
    <details className="lk-details">
      <summary>{l("查看提示词", "Preview prompt")}</summary>
      <pre className="whitespace-pre-wrap break-all text-xs leading-relaxed">{prompt}</pre>
    </details>
    {result && guide && <>
      <details className="lk-details">
        <summary>{l("手动配置与其他接入方式", "Manual setup and alternatives")}</summary>
        <div className="space-y-3">
          {!guide.fields && fields}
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
      <details className="lk-details">
        <summary>{l("已配置或重启客户端？单独开始首次同步", "Already configured or restarted? Run initial sync")}</summary>
        <CopyBox text={sync} />
      </details>
    </>}
  </div>;
}
