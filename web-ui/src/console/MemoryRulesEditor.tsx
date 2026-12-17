import { SaveRulesButton } from "../console/SaveRulesButton";
import { useState } from "react";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { useConfirm } from "../components/ConfirmDialog";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost } from "../lib/api";

const sections = {
  summary: "对话与摘要",
  profile: "长期画像",
  recent_focus: "近期关注",
  commitments: "待办与承诺复核",
} as const;

type RuleKey = keyof typeof sections;
type RuleSettings = { rules: Record<RuleKey, string>; custom: RuleKey[] };
const endpoint = "/api/admin/memory_rules";

export function MemoryRulesEditor() {
  const { t } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const [state, setState] = useState<RuleSettings | null>(null);
  const [section, setSection] = useState<RuleKey>("summary");
  const [drafts, setDrafts] = useState<Partial<Record<RuleKey, string>>>({});
  const [busy, setBusy] = useState(false);

  async function load() {
    setBusy(true);
    try {
      setState(await apiGet<RuleSettings>(endpoint, AbortSignal.timeout(8000)));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  const [opened, setOpened] = useState(false);
  const draft = state ? (drafts[section] ?? state.rules[section]) : "";
  const changed = state && Object.entries(drafts).some(([key, text]) => text.trim() !== state.rules[key as RuleKey]);

  async function save(history: boolean) {
    if (!state) return;
    const touched = Object.keys(drafts) as RuleKey[];
    if (touched.some((key) => !drafts[key]?.trim())) {
      toast(t("整理规则不能为空"), true);
      return;
    }
    const edited = touched.filter((key) => drafts[key]?.trim() !== state.rules[key]);
    const rules = Object.fromEntries(edited.map((key) => [key, drafts[key]?.trim()]));
    setBusy(true);
    try {
      setState(await apiPost<RuleSettings>(endpoint, { rules, reorganize_history: history }));
      setDrafts({});
      toast(t(history ? "规则已保存，已安排分批整理历史材料" : "整理规则已保存并立即生效"));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  async function reset() {
    const ok = await confirm({
      title: t("恢复仓库规则"),
      message: t("从 Locket 仓库获取最新规则，并替换全部自定义规则。其它分区的未保存修改也会丢弃。"),
      confirmLabel: t("恢复仓库规则"),
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      setState(await apiPost<RuleSettings>(endpoint + "/reset", {}));
      setDrafts({});
      toast(t("已恢复仓库最新规则"));
    } catch (error) {
      showError(error);
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card title={t("大模型整理规则")}>
      {!opened ? (
        <Button size="sm" onClick={() => { setOpened(true); void load(); }}>{t("查看和编辑规则")}</Button>
      ) : !state ? (
        <Button size="sm" disabled={busy} onClick={() => void load()}>{t(busy ? "加载中…" : "重试")}</Button>
      ) : (
        <div className="space-y-3">
          <p className="m-0 text-sm text-[var(--text-muted)]">
            {t("保存时可选择是否重新整理历史材料。")}
          </p>
          <label className="block space-y-1">
            <span className="text-sm">{t("整理类型")}</span>
            <select className="lk-select block" value={section} onChange={(event) => setSection(event.target.value as RuleKey)}>
              {Object.entries(sections).map(([key, name]) => <option key={key} value={key}>{t(name)}</option>)}
            </select>
          </label>
          <textarea
            aria-label={t(sections[section])}
            className="lk-input w-full resize-y text-sm"
            rows={8}
            maxLength={12000}
            disabled={busy}
            value={draft}
            onChange={(event) => setDrafts({ ...drafts, [section]: event.target.value })}
          />
          <div className="flex flex-wrap gap-2">
            <SaveRulesButton disabled={busy || !changed} onSave={save} />
            <Button disabled={busy} onClick={() => void reset()}>{t("恢复仓库规则")}</Button>
          </div>
        </div>
      )}
    </Card>
  );
}
