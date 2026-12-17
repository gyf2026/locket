import { SaveRulesButton } from "../console/SaveRulesButton";
import { useState } from "react";
import { Badge } from "../components/Badge";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";

interface ContextRulesResponse {
  mcp_version: string;
  rules: Record<string, string>;
  custom: string[];
  defaults: Record<string, string>;
}

const endpoint = "/api/admin/context_rules";

const SECTION_LABELS: Record<string, string> = {
  project_guidance: "项目整理与归并",
  fact_extraction: "事实抽取规则",
  conflict_guidance: "冲突识别指引",
  snippet_guidance: "证据片段指引",
};

/**
 * 材料整理规则编辑器(WP2)：复刻 MemoryRulesEditor 的编辑 + 从仓库重置范式，
 * 读写 /api/admin/context_rules。保存后立即生效。
 */
export function ContextRulesEditor() {
  const { t, lang } = useI18n();
  const label = (zh: string, en: string) => lang === "en" ? en : zh;
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const [state, setState] = useState<ContextRulesResponse | null>(null);
  const [section, setSection] = useState("fact_extraction");
  const [drafts, setDrafts] = useState<Partial<Record<string, string>>>({});
  const [busy, setBusy] = useState(false);
  const [opened, setOpened] = useState(false);

  async function load() {
    setBusy(true);
    try {
      const res = await apiGet<ContextRulesResponse>(endpoint, AbortSignal.timeout(8000));
      setState(res);
      const first = Object.keys(res.rules ?? {})[0];
      if (first) setSection((prev) => (res.rules[prev] !== undefined ? prev : first));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  const sections = state ? Object.keys(state.rules) : [];
  const current = state && state.rules[section] !== undefined ? section : sections[0] ?? "";
  const draft = state ? (drafts[current] ?? state.rules[current] ?? "") : "";
  const changed =
    state &&
    Object.entries(drafts).some(
      ([key, text]) => (text ?? "").trim() !== (state.rules[key] ?? "").trim(),
    );

  async function save(history: boolean) {
    if (!state) return;
    const touched = Object.keys(drafts);
    if (touched.some((key) => !drafts[key]?.trim())) {
      toast(t("整理规则不能为空"), true);
      return;
    }
    const edited = touched.filter((key) => drafts[key]?.trim() !== (state.rules[key] ?? "").trim());
    const rules = Object.fromEntries(edited.map((key) => [key, drafts[key]?.trim()]));
    if (Object.keys(rules).length === 0) {
      toast(t("没有需要保存的修改"), true);
      return;
    }
    setBusy(true);
    try {
      const res = await apiPost<ContextRulesResponse>(endpoint, { rules, reorganize_history: history });
      setState(res);
      setDrafts({});
      toast(t(history ? "规则已保存，已安排分批整理历史材料" : "整理规则已保存并立即生效"));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function refresh(kind: "refresh" | "mcp") {
    setBusy(true);
    try {
      const res = await apiPost<ContextRulesResponse>(endpoint + "/" + kind, {});
      setState(res);
      setDrafts({});
      toast(label("已从仓库更新，保留自定义规则", "Updated from repository. Local overrides kept."));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    const ok = await confirm({
      title: t("恢复仓库规则"),
      message: t("从 Locket 仓库获取最新的材料整理规则，并替换全部自定义规则。其它分区的未保存修改也会丢弃。"),
      confirmLabel: t("恢复仓库规则"),
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      const res = await apiPost<ContextRulesResponse>(endpoint + "/reset", {});
      setState(res);
      setDrafts({});
      toast(t("已恢复仓库最新规则"));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card
      title={t("材料整理规则")}
      subtitle={t("调整 Agent 上报材料在整理时的抽取、冲突识别与证据片段规则；保存后下一次整理立即生效。")}
    >
      {!opened ? (
        <Button size="sm" onClick={() => { setOpened(true); void load(); }}>
          {t("查看和编辑规则")}
        </Button>
      ) : !state ? (
        <Button size="sm" disabled={busy} onClick={() => void load()}>
          {t(busy ? "加载中…" : "重试")}
        </Button>
      ) : (
        <div className="space-y-3">
          <p className="m-0 text-sm text-[var(--text-muted)]">
            {t("保存时可选择是否重新整理历史材料。")}
          </p>
          <label className="block space-y-1">
            <span className="text-sm">{t("规则类型")}</span>
            <select
              className="lk-select block"
              value={current}
              onChange={(event) => setSection(event.target.value)}
            >
              {sections.map((key) => (
                <option key={key} value={key}>
                  {t(SECTION_LABELS[key] ?? key)}
                  {state.custom?.includes(key) ? ` · ${t("已自定义")}` : ""}
                </option>
              ))}
            </select>
          </label>
          {state.custom?.includes(current) && (
            <div>
              <Badge tone="accent">{t("已自定义")}</Badge>
            </div>
          )}
          <textarea
            aria-label={t(SECTION_LABELS[current] ?? current)}
            className="lk-input w-full resize-y text-sm"
            rows={10}
            maxLength={20000}
            disabled={busy}
            value={draft}
            onChange={(event) => setDrafts({ ...drafts, [current]: event.target.value })}
          />
          <p className="text-xs text-[var(--text-muted)]">
            {label("从 Locket 仓库更新会保留自定义规则。MCP 上报和交接指引版本", "Repository updates keep local overrides. MCP reporting and handoff guidance")} · {state.mcp_version}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button disabled={busy || !!changed} onClick={() => void refresh("refresh")}>
              {label("更新整理规则", "Update organizer rules")}
            </Button>
            <Button disabled={busy || !!changed} onClick={() => void refresh("mcp")}>
              {label("更新 MCP 指引", "Update MCP guidance")}
            </Button>
            <SaveRulesButton disabled={busy || !changed} onSave={save} />
            <Button disabled={busy} onClick={() => void reset()}>
              {t("恢复仓库规则")}
            </Button>
          </div>
        </div>
      )}
    </Card>
  );
}
