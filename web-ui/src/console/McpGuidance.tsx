import { useEffect, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Button } from "../components/Button";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";

const endpoint = "/api/admin/context_rules";
type Guidance = { mcp_version: string };

export function McpGuidance() {
  const { lang } = useI18n();
  const en = lang === "en";
  const { toast, showError } = useToast();
  const [version, setVersion] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]);
    apiGet<Guidance>(endpoint, signal)
      .then(res => setVersion(res.mcp_version))
      .catch(() => { if (!controller.signal.aborted) setVersion(""); });
    return () => controller.abort();
  }, []);

  async function update() {
    setBusy(true);
    try {
      const res = await apiPost<Guidance>(endpoint + "/mcp", {});
      setVersion(res.mcp_version);
      toast(res.mcp_version === version
        ? (en ? "MCP guidance is up to date" : "MCP 指引已是最新版本")
        : (en ? "MCP guidance updated" : "MCP 指引已更新"));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="lk-card flex flex-wrap items-center justify-between gap-3 p-4">
      <div className="min-w-0 space-y-1">
        <h2 className="text-base font-semibold">{en ? "MCP reporting and handoff guidance" : "MCP 上报与交接指引"}</h2>
        <p className="text-xs text-[var(--text-muted)]" aria-live="polite">
          {en ? "Current version" : "当前版本"} · <code>{version === null ? "…" : version || (en ? "Unavailable" : "读取失败")}</code>
        </p>
      </div>
      <Button disabled={busy || version === null} onClick={() => void update()}>
        <RefreshCw className={busy ? "h-4 w-4 animate-spin" : "h-4 w-4"} aria-hidden="true" />
        {en ? "Update MCP guidance" : "更新 MCP 指引"}
      </Button>
    </section>
  );
}
