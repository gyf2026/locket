import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ChevronUp, ClipboardCheck, GitMerge, Loader2, Pencil, Play, Sparkles, Trash2, Users } from "lucide-react";
import { AudioPlayer } from "../components/AudioPlayer";
import { Badge } from "../components/Badge";
import { Banner } from "../components/Banner";
import { Button } from "../components/Button";
import { Card } from "../components/Card";
import { DeviceSourceBadges } from "../components/DeviceSourceBadges";
import { useConfirm } from "../components/ConfirmDialog";
import { EmptyState } from "../components/EmptyState";
import { useViewActive } from "../components/KeepAlive";
import { Modal } from "../components/Modal";
import { SegmentedControl } from "../components/SegmentedControl";
import { SkeletonList } from "../components/Skeleton";
import { useToast } from "../components/Toast";
import { useI18n } from "../i18n";
import { apiGet, apiPost, apiVoiceRecordingBlobUrl } from "../lib/api";
import { fmtTime } from "../lib/format";
import { navigateTo } from "../router";
import { FactEvidenceInline } from "./FactEvidenceInline";
import { HideMemoryButton, useMemoryVisibility } from "./MemoryVisibility";
import { PropagationBar } from "./PropagationBar";
import { factMemoryKind, memoryTone, factDisplayText, SCENE_CLASS } from "./journalContent";
import type { PendingVoiceprint, PropagationInfo } from "../lib/types";

type Source = { source_type: string; source_client: string };
type ConflictTarget = {
  id: number;
  statement: string;
  display_statement?: string;
  event_at: string;
  state: string;
};
type Fact = {
  version?: string;
  id: number;
  type: string;
  statement: string;
  display_statement?: string;
  state: string;
  event_at: string;
  due_at?: string;
  conflict_of?: number | null;
  review_kind?: string;
  review_reason?: string;
  is_voice?: boolean;
  has_agent_project?: boolean;
  scene?: string;
  conflict_target?: ConflictTarget;
  entities: { id: number; name: string; kind: string }[];
  sources?: (Source & { snippet: string })[];
};
type Transcript = {
  version: string;
  id: number;
  segment_id: number;
  source: string;
  started_at: string;
  original: string;
  before: string;
  proposed: string;
  after: string | null;
  reason: string;
  status: string;
};
type ProjectEvidence = Source & { id: number; statement: string; display_statement?: string };
type Project = {
  id: number;
  legacy?: boolean;
  can_undo?: boolean;
  keep_project?: number;
  drop_project?: number;
  keep_name: string;
  drop_name: string;
  keep_evidence: ProjectEvidence[];
  drop_evidence: ProjectEvidence[];
  status: string;
  reason: string;
};
type PersonGroup = {
  id: number;
  name: string;
  note?: string;
  aliases?: string[];
  latest_at: string;
  count: number;
  facts: Fact[];
};
type Queue = { facts: Fact[]; transcripts: Transcript[]; projects: Project[]; voiceprints?: PendingVoiceprint[]; has_more: boolean };

function isVoiceNonAgentProject(item: Fact): boolean {
  const isVoice = item.is_voice ?? (Boolean(item.sources?.length) && item.sources!.every((s) => s.source_type === "voice"));
  return isVoice && !item.has_agent_project;
}

const factURL = (id: number) => `#/journal/context?tab=facts&fact_id=${id}`;
const todoTypes = new Set(["todo", "commitment", "appointment"]);
const projectTypes = new Set(["goal", "progress", "decision", "blocker", "next"]);

function ReviewActions({ busy, label, onAccept, onReject }: {
  busy: boolean; label: string; onAccept: () => void; onReject: () => void;
}) {
  const { t } = useI18n();
  return <div className="flex flex-wrap justify-end gap-2">
    <Button size="sm" disabled={busy} onClick={onReject}>{t("忽略建议")}</Button>
    <Button size="sm" variant="primary" disabled={busy} onClick={onAccept}>{label}</Button>
  </div>;
}

function ReviewFact({ item, history, busy, decide }: {
  item: Fact; history: boolean; busy: boolean; decide: (action: string, statement?: string, personName?: string) => void;
}) {
  const { t, lang } = useI18n();
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(item.statement);
  const people = item.type === "note" ? item.entities.filter((entity) => entity.kind === "person") : [];
  const originalName = people.length === 1 ? people[0].name : "";
  const [name, setName] = useState(originalName);
  const kind = factMemoryKind(item);
  const voiceOnly = isVoiceNonAgentProject(item);
  const sceneKey = item.scene && SCENE_CLASS[item.scene] ? item.scene : "";
  const kindLabel = kind === "note" ? "手记" : kind === "person" ? "人物" : kind === "todo" ? "待办" : "项目";
  return <Card subtitle={fmtTime(item.event_at, lang)} actions={<>
    {voiceOnly && kind === "project" ? (
      sceneKey
        ? <Badge className={SCENE_CLASS[sceneKey]}>{t(sceneKey)}</Badge>
        : <Badge tone={memoryTone("recording")}>{t("录音记忆")}</Badge>
    ) : (
      <>
        <Badge tone={memoryTone(kind)}>{t(kindLabel)}</Badge>
        {voiceOnly && sceneKey && <Badge className={SCENE_CLASS[sceneKey]}>{t(sceneKey)}</Badge>}
      </>
    )}
    <HideMemoryButton id={`fact:${item.id}`} label={factDisplayText(item, t("记忆"))} />
  </>}>
    {!history && item.review_reason && (
      <p className="m-0 mb-2.5 rounded-lg bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs text-[var(--text-muted)]">
        {t(item.review_reason)}
      </p>
    )}
    {!history && item.conflict_target && (
      <div className="mb-3 grid gap-2 sm:grid-cols-2">
        <div className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)] p-2.5 text-xs">
          <div className="mb-1 flex items-center justify-between gap-2 text-[var(--text-muted)]">
            <span className="font-medium">{t("已有记录")}</span>
            <span>{fmtTime(item.conflict_target.event_at, lang)}</span>
          </div>
          <p className="m-0 whitespace-pre-wrap break-words text-sm text-[var(--text-primary)]">
            {item.conflict_target.display_statement || item.conflict_target.statement}
          </p>
        </div>
        <div className="rounded-lg border border-[var(--accent)]/40 bg-[var(--accent-soft)]/30 p-2.5 text-xs">
          <div className="mb-1 flex items-center justify-between gap-2 text-[var(--text-muted)]">
            <span className="font-medium text-[var(--accent-fg)]">{t("新提取记录")}</span>
            <span>{fmtTime(item.event_at, lang)}</span>
          </div>
          <p className="m-0 whitespace-pre-wrap break-words text-sm text-[var(--text-primary)]">
            {factDisplayText(item, t("暂无整理后的摘要"))}
          </p>
        </div>
      </div>
    )}
    {editing ? <div className="space-y-2">
      {originalName && <label className="block text-xs text-[var(--text-muted)]">
        {t("人物姓名")}
        <input className="lk-input mt-1 w-full text-sm" value={name} onChange={(event) => setName(event.target.value)} />
      </label>}
      <textarea autoFocus className="lk-input w-full" rows={3} aria-label={t("修改建议")}
        value={draft} onChange={(event) => setDraft(event.target.value)} />
    </div> : (!item.conflict_target || history) &&
      <p className="m-0 whitespace-pre-wrap break-words text-sm font-medium">{factDisplayText(item, t("暂无整理后的摘要"))}</p>}
    {item.due_at && <p className="text-xs text-[var(--text-muted)]">{t("截止时间")} · {fmtTime(item.due_at, lang)}</p>}
    {(item.sources ?? []).map((source, index) => <div key={index} className="mt-3 border-l-2 border-[var(--border-hairline)] pl-3 text-sm">
      <SourceLabel source={source} />
      {source.snippet && source.source_type !== "agent" &&
        <blockquote className="mt-1 whitespace-pre-wrap break-words">{source.snippet}</blockquote>}
    </div>)}
    <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {history && <Badge>{factStatus(item.state, t)}</Badge>}
        {!history && <Button size="sm" variant="ghost" disabled={busy} onClick={() => { setEditing(!editing); setDraft(item.statement); setName(originalName); }}>
          {editing ? t("取消修改") : t("修改建议")}
        </Button>}
      </div>
      {!history && <ReviewActions
        busy={busy || (editing && (!draft.trim() || (Boolean(originalName) && !name.trim())))}
        label={editing ? t("保存并确认") : item.conflict_target ? t("采用新内容") : t("确认收录")}
        onAccept={() => decide("confirm", editing ? draft : undefined, editing && name.trim() !== originalName ? name.trim() : undefined)}
        onReject={() => decide("reject")}
      />}
    </div>
    <FactEvidenceInline factId={item.id} label={history ? t("查看依据与历史") : t("查看原始材料")} />
  </Card>;
}

function factStatus(state: string, t: (key: string) => string) {
  if (state === "retracted") return t("已忽略");
  if (state === "confirmed") return t("已确认");
  if (state === "done") return t("已完成");
  if (state === "disputed" || state === "proposed") return t("待确认");
  return t("已归档");
}

function SourceLabel({ source }: { source: Source }) {
  const { t } = useI18n();
  const label = source.source_type === "voice" ? t("录音来源") :
    source.source_type === "agent" ? t("Agent 来源") : t("手记");
  return <span className="text-xs text-[var(--text-muted)]">
    {label}{source.source_client ? ` · ${source.source_client}` : ""}
  </span>;
}

function ReviewTranscript({ item, history, busy, decide }: {
  item: Transcript; history: boolean; busy: boolean; decide: (action: string, reading?: string) => void;
}) {
  const { t, lang } = useI18n();
  const [draft, setDraft] = useState(item.proposed);
  const result = item.after ?? item.before;
  return <Card title={<span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1">
    <Badge tone={memoryTone("recording")}>{t("录音记忆")}</Badge>
    <span>{t("转写校对")}</span>
    <DeviceSourceBadges devices={[{ name: item.source || "", kind: "", label: item.source || t("未知设备") }]} />
  </span>}
    subtitle={fmtTime(item.started_at, lang)}
    actions={<>
      {history && <Badge>{item.status === "automatic" ? t("自动校对") : item.status === "accepted" ? t("已确认") : t("已忽略")}</Badge>}
      <HideMemoryButton id={`s:${item.segment_id}`} label={item.before || item.source} />
    </>}>
    <div className="grid gap-3 sm:grid-cols-2">
      <div className="rounded-lg bg-[var(--bg-secondary)] p-3">
        <p className="mb-1 text-xs text-[var(--text-muted)]">{t("校对前")}</p>
        <p className="m-0 whitespace-pre-wrap break-words text-sm">{item.before}</p>
      </div>
      <div>
        <label className="mb-1 block text-xs text-[var(--text-muted)]" htmlFor={`transcript-review-${item.id}`}>
          {history ? t("校对后") : t("建议写法")}
        </label>
        {history ? <p className="whitespace-pre-wrap break-words text-sm">{result}</p> :
          <textarea id={`transcript-review-${item.id}`} className="lk-input w-full" rows={3}
            value={draft} onChange={(event) => setDraft(event.target.value)} />}
      </div>
    </div>
    {item.reason && <p className="mt-2 text-xs text-[var(--text-muted)]">{item.reason}</p>}
    {history && item.original !== item.before && <details className="mt-2 text-xs text-[var(--text-muted)]">
      <summary>{t("查看原始转写")}</summary><p className="whitespace-pre-wrap">{item.original}</p>
    </details>}
    {history && item.proposed !== result && <details className="mt-2 text-xs text-[var(--text-muted)]">
      <summary>{t("建议写法")}</summary><p className="whitespace-pre-wrap">{item.proposed}</p>
    </details>}
    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
      <AudioPlayer segmentId={`s:${item.segment_id}`} compact />
      {!history && <ReviewActions busy={busy || !draft.trim()} label={t("采用校对")}
        onAccept={() => decide("accept", draft)} onReject={() => decide("reject")} />}
    </div>
  </Card>;
}

function projectReviewId(item: Project): string {
  return `review:project:${item.legacy ? "legacy" : "context"}:${item.id}`;
}

function ReviewProject({ item, history, busy, decide }: {
  item: Project; history: boolean; busy: boolean; decide: (action: string) => void;
}) {
  const { t } = useI18n();
  const sides = [
    { name: item.keep_name, label: t("保留项目"), project: item.keep_project, evidence: item.keep_evidence },
    { name: item.drop_name, label: t("合入项目"), project: item.drop_project, evidence: item.drop_evidence },
  ];
  return <Card actions={<>
    <Badge tone={memoryTone("project")}>{t("项目")}</Badge>
    <HideMemoryButton id={projectReviewId(item)} label={`${item.keep_name} · ${item.drop_name}`} />
  </>}>
    <div className="grid gap-3 sm:grid-cols-2">
      {sides.map(({ name, label, evidence, project }) => <div key={label} className="rounded-lg bg-[var(--bg-secondary)] p-3">
        <div className="text-xs text-[var(--text-muted)]">{label}</div>
        <h3 className="mt-1 break-words text-sm font-semibold">
          {project ? <a className="hover:underline" href={`#/journal/projects?id=${project}`}>{name}</a> : name}
        </h3>
        {evidence.map((entry) => <div key={`${entry.id}/${entry.source_type}/${entry.source_client}`} className="mt-2">
          <SourceLabel source={entry} />
          <a href={factURL(entry.id)} className="block break-words text-sm hover:underline">{factDisplayText(entry, t("暂无整理后的摘要"))}</a>
        </div>)}
      </div>)}
    </div>
    {item.reason && <p className="mt-3 break-words text-sm">{item.reason}</p>}
    {!history && !item.reason && <p className="mt-3 text-sm text-[var(--text-muted)]">{t("项目名称相近，请核对两边的记录。")}</p>}
    <div className="mt-4 flex justify-end">
      {history ? (item.status === "merged" ?
        <Button size="sm" disabled={busy || (item.legacy && !item.can_undo)}
          onClick={() => decide("undo")}>{t("撤销合并")}</Button> :
        <Badge>{item.status === "undone" ? t("已撤销") : t("已忽略")}</Badge>) :
        <ReviewActions busy={busy} label={t("确认合并")} onAccept={() => decide("merge")} onReject={() => decide("reject")} />}
    </div>
  </Card>;
}

function ReviewVoiceprintCard({ item, history, busy, onConfirm, onDismiss }: {
  item: PendingVoiceprint;
  history: boolean;
  busy: boolean;
  onConfirm: (ownerType: "me" | "other", person: string) => void;
  onDismiss: () => void;
}) {
  const { t, lang } = useI18n();
  const { showError } = useToast();
  const defaultIsMe = item.origin === "inferred" ? item.suggested_person === "我" : true;
  const [ownerType, setOwnerType] = useState<"me" | "other">(defaultIsMe ? "me" : "other");
  const [person, setPerson] = useState(defaultIsMe ? "" : item.suggested_person || "");
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const urlRef = useRef<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      abortRef.current?.abort();
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
    };
  }, []);

  async function toggleAudio() {
    if (previewUrl) {
      abortRef.current?.abort();
      if (urlRef.current) URL.revokeObjectURL(urlRef.current);
      urlRef.current = null;
      setPreviewUrl(null);
      return;
    }
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setPreviewLoading(true);
    try {
      const url = await apiVoiceRecordingBlobUrl(item.audio_id, ctrl.signal);
      if (ctrl.signal.aborted) {
        URL.revokeObjectURL(url);
        return;
      }
      urlRef.current = url;
      setPreviewUrl(url);
    } catch (err) {
      if (!ctrl.signal.aborted) showError(err);
    } finally {
      if (!ctrl.signal.aborted) setPreviewLoading(false);
    }
  }

  const audioMissing = item.audio_available === false;
  const canConfirm = ownerType === "me" || Boolean(person.trim());
  return <Card
    title={<span className="inline-flex flex-wrap items-center gap-x-1.5 gap-y-1">
      <Badge tone={memoryTone("person")}>{item.origin === "inferred" ? t("推断说话人") : t("待确认声纹")}</Badge>
      {item.suggested_person && <span className="text-sm font-semibold">{item.suggested_person}</span>}
      <DeviceSourceBadges devices={[{ name: item.source, kind: item.device_kind, label: item.source || t("未知设备") }]} />
    </span>}
    subtitle={`${fmtTime(item.created_at, lang)} · ${t("{0} 秒", item.duration_s.toFixed(1))}`}
    actions={<>
      {history && <Badge tone={item.status === "confirmed" ? "ok" : "neutral"}>
        {item.status === "confirmed" ? t("已录入") : t("已忽略")}
      </Badge>}
      {audioMissing && !history && <Badge tone="warn">{t("录音原件已缺失")}</Badge>}
      <HideMemoryButton id={`voiceprint:${item.id}`} label={item.suggested_person || item.source} />
    </>}>
    {item.evidence && (
      <blockquote className="m-0 mb-3 border-l-2 border-[var(--border-hairline)] pl-3 text-sm text-[var(--text-muted)]">
        {item.evidence}
      </blockquote>
    )}
    {history && item.confirmed_person && (
      <p className="m-0 mb-2 text-xs text-[var(--text-muted)]">
        {t("已录入声纹：{0}", item.confirmed_person === "me" ? t("本人") : item.confirmed_person)}
      </p>
    )}
    <div className="mb-3 flex flex-wrap items-center gap-2">
      <Button size="sm" disabled={previewLoading || audioMissing} onClick={() => void toggleAudio()}>
        {previewLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Play className="h-3.5 w-3.5" aria-hidden="true" />}
        <span>{previewUrl ? t("收起试听") : t("试听")}</span>
      </Button>
      {typeof item.confidence === "number" && (
        <span className="text-xs text-[var(--text-muted)] tabular-nums">
          {t("置信度 {0}%", Math.round(item.confidence * 100))}
        </span>
      )}
    </div>
    {previewUrl && <audio controls autoPlay src={previewUrl} className="mb-3 h-9 w-full" />}
    {!history && (
      <div className="space-y-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <SegmentedControl
            size="sm"
            ariaLabel={t("声纹归属")}
            value={ownerType}
            onChange={(val) => setOwnerType(val as "me" | "other")}
            options={[{ value: "me", label: t("本人") }, { value: "other", label: t("其他人") }]}
          />
          {ownerType === "other" && (
            <input
              type="text"
              className="lk-input max-w-56 flex-1 text-sm"
              placeholder={t("人物姓名")}
              value={person}
              onChange={(event) => setPerson(event.target.value)}
            />
          )}
        </div>
        <ReviewActions
          busy={busy || !canConfirm || (!item.has_vector && audioMissing)}
          label={t("确认并录入声纹")}
          onAccept={() => onConfirm(ownerType, ownerType === "me" ? "" : person.trim())}
          onReject={onDismiss}
        />
      </div>
    )}
  </Card>;
}

function ReviewGroup({ title, children }: { title: string; children: ReactNode[] }) {
  if (!children.length) return null;
  return <section className="space-y-3">
    <h2 className="text-base font-semibold">{title}</h2>
    {children}
  </section>;
}

export function JournalReview({ history, projectFilter = "", refreshSignal, onChange }: {
  history: boolean; projectFilter?: string; refreshSignal: number; onChange: () => void;
}) {
  const { isHidden, entries, pending: savingVisibility, failed: visibilityFailed } = useMemoryVisibility();
  const { t } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const active = useViewActive();
  const [offset, setOffset] = useState(0);
  const [queue, setQueue] = useState<Queue | null>(null);
  const [busy, setBusy] = useState(false);
  const [autoBusy, setAutoBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const scopeKeyRef = useRef(`${history}:${offset}`);
  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    const nextScope = `${history}:${offset}`;
    if (scopeKeyRef.current !== nextScope) {
      scopeKeyRef.current = nextScope;
      setQueue(null);
    }
    setFailed(false);
    void apiGet<Queue>(`/api/admin/context/review?history=${history ? "1" : "0"}&offset=${offset}`, abort.signal)
      .then((res) => { if (!abort.signal.aborted) setQueue(res); })
      .catch(() => { if (!abort.signal.aborted) setFailed(true); });
    return () => abort.abort();
  }, [active, history, offset, refreshSignal, retry]);

  async function decide(path: string, request: object) {
    setBusy(true);
    try {
      await apiPost(path, request);
      window.dispatchEvent(new Event("locket:review-changed"));
      onChange();
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  }

  async function autoDecide() {
    if (autoBusy) return;
    const ok = await confirm({
      title: t("交给模型自动判断？"),
      message: t("模型会自动确认或忽略待确认建议（本次最多 30 条）。人工修改过的冲突会保留给你手动核对。"),
      confirmLabel: t("开始自动判断"),
    });
    if (!ok) return;
    setAutoBusy(true);
    try {
      const res = await apiPost<{ confirmed: number; rejected: number; kept: number; remaining: number }>(
        "/api/admin/context/review/auto_decide", { limit: 30 },
      );
      window.dispatchEvent(new Event("locket:review-changed"));
      onChange();
      toast(t("已由模型自动处理：确认 {0} 条，忽略 {1} 条，保留 {2} 条需人工核对", res.confirmed, res.rejected, res.kept));
    } catch (err) {
      showError(err);
    } finally {
      setAutoBusy(false);
    }
  }

  async function rejectSelected(kind: "transcript" | "fact", type = "") {
    const selected = kind === "transcript" ? transcripts : facts.filter(item => item.type === type && item.version);
    const items = selected.map(({ id, version }) => ({ kind, id, version }));
    const label = kind === "transcript" ? t("转写校对") : type === "event" ? t("事件") : t("笔记");
    const ok = await confirm({
      title: t("忽略本页 {0} 条{1}？", items.length, label),
      message: t("只处理当前可见且未变更的建议。隐藏项、其他页面和新到的建议会保留。"),
      confirmLabel: t("确认忽略"),
      danger: true,
    });
    if (!ok) return;
    setBusy(true);
    try {
      const result = await apiPost<{ total: number; skipped: number }>("/api/admin/context/review/reject_selected", { items });
      window.dispatchEvent(new Event("locket:review-changed"));
      onChange();
      toast(t("已忽略 {0} 条，跳过 {1} 条", result.total, result.skipped));
    } catch (err) {
      showError(err);
    } finally {
      setBusy(false);
    }
  }

  const normalizedFilter = !history ? projectFilter.trim().toLowerCase() : "";
  const allFacts = queue?.facts.filter((item) => !isHidden(`fact:${item.id}`)) ?? [];
  const allTranscripts = queue?.transcripts.filter((item) => !isHidden(`s:${item.segment_id}`)) ?? [];
  const allProjects = queue?.projects.filter((item) => !isHidden(projectReviewId(item))) ?? [];
  const allVoiceprints = (queue?.voiceprints ?? []).filter((item) => !isHidden(`voiceprint:${item.id}`));
  const facts = normalizedFilter
    ? allFacts.filter(
        (item) =>
          item.entities.some((e) => e.name.toLowerCase() === normalizedFilter) ||
          factDisplayText(item, "").toLowerCase().includes(normalizedFilter),
      )
    : allFacts;
  const transcripts = normalizedFilter ? [] : allTranscripts;
  const voiceprints = normalizedFilter
    ? allVoiceprints.filter((item) => (item.suggested_person || "").toLowerCase().includes(normalizedFilter))
    : allVoiceprints;
  const projects = normalizedFilter
    ? allProjects.filter(
        (item) =>
          item.keep_name.toLowerCase().includes(normalizedFilter) ||
          item.drop_name.toLowerCase().includes(normalizedFilter),
      )
    : allProjects;
  const hasAnyUnfiltered = allFacts.length + allTranscripts.length + allProjects.length + allVoiceprints.length > 0;
  const batches = [
    { type: "transcript", label: t("转写校对"), count: transcripts.length },
    ...["event", "note"].map(type => ({ type, label: type === "event" ? t("事件") : t("笔记"),
      count: facts.filter(item => item.type === type && item.version).length })),
  ].filter(batch => batch.count > 0);
  const groups = [
    { title: t("待办"), filter: (item: Fact) => todoTypes.has(item.type) },
    { title: t("人物"), filter: (item: Fact) => item.type === "note" && item.entities.some((e) => e.kind === "person") },
    { title: t("录音记录"), filter: (item: Fact) => isVoiceNonAgentProject(item) && !todoTypes.has(item.type) && !(item.type === "note" && item.entities.some((e) => e.kind === "person")) },
    { title: t("项目"), filter: (item: Fact) => projectTypes.has(item.type) && !isVoiceNonAgentProject(item) },
  ];
  return <div className="space-y-6">
    <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-hairline)] pb-4">
      <div>
        <h1 className="font-editorial m-0 text-2xl font-semibold">{t("需要确认")}</h1>
        <p className="m-0 mt-1 text-xs text-[var(--text-muted)]">
          {t("仅列出冲突争议、敏感信息、存疑待办、项目合并与声纹确认，其余记录由模型自动推断收录。")}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {!history && facts.length > 0 && (
          <Button size="sm" variant="primary" disabled={busy || autoBusy} onClick={() => void autoDecide()}>
            {autoBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" /> : <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />}
            <span>{autoBusy ? t("模型判断中…") : t("交给模型自动判断")}</span>
          </Button>
        )}
        <SegmentedControl value={history ? "history" : "pending"} ariaLabel={t("建议状态")}
          options={[{ value: "pending", label: t("待确认") }, { value: "history", label: t("处理历史") }]}
          onChange={(value) => { setOffset(0); navigateTo(`#/journal/review${value === "history" ? "?status=history" : ""}`); }} />
      </div>
    </header>
    {failed ? <Banner tone="warn" actions={<Button onClick={() => setRetry(retry + 1)}>{t("重试")}</Button>}>
      {t("确认记录加载失败。")}
    </Banner> : !queue ? <SkeletonList count={2} /> : <>
      {normalizedFilter && (
        <Banner
          tone="info"
          actions={<Button size="sm" onClick={() => navigateTo("#/journal/review")}>{t("查看全部")}</Button>}
        >
          {t("当前筛选与项目「{0}」相关的待确认项", projectFilter.trim())}
        </Banner>
      )}
      {!history && entries && !savingVisibility && !visibilityFailed && batches.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-secondary)]/60 px-3 py-2 text-sm">
          <span className="text-xs font-medium text-[var(--text-muted)]">{t("批量忽略本页建议")}</span>
          {batches.map(({ type, label, count }) => (
            <Button key={type} size="sm" variant="default" disabled={busy}
              onClick={() => void rejectSelected(type === "transcript" ? "transcript" : "fact", type)}>
              <span>{label}</span>
              <span className="ml-1 rounded-full bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[11px] tabular-nums text-[var(--text-muted)]">{count}</span>
            </Button>
          ))}
        </div>
      )}
      {!facts.length && !transcripts.length && !projects.length && !voiceprints.length && (
        normalizedFilter && hasAnyUnfiltered ? (
          <EmptyState
            icon={<ClipboardCheck />}
            title={t("当前页没有直接命中该项目名称的待确认项，可查看全部待确认记录。")}
            action={<Button size="sm" variant="primary" onClick={() => navigateTo("#/journal/review")}>{t("查看全部")}</Button>}
          />
        ) : (
          <EmptyState icon={<ClipboardCheck />} title={history ? t("暂无处理历史") : t("没有需要确认的内容")} />
        )
      )}
      <ReviewGroup title={t("声纹确认")}>
        {voiceprints.map((item) => <ReviewVoiceprintCard key={item.id} item={item} history={history} busy={busy}
          onConfirm={(ownerType, person) => void decide("/api/admin/voice/pending/confirm", {
            id: item.id, owner_type: ownerType, person, label: item.origin === "inferred" ? t("推断确认") : "",
          })}
          onDismiss={() => void decide("/api/admin/voice/pending/dismiss", { id: item.id })} />)}
      </ReviewGroup>
      <ReviewGroup title={t("转写校对")}>
        {transcripts.map((item) => <ReviewTranscript key={item.id} item={item} history={history} busy={busy}
          decide={(action, reading) => void decide("/api/admin/context/review/transcript", { id: item.id, action, reading })} />)}
      </ReviewGroup>
      <ReviewGroup title={t("项目合并建议")}>
        {projects.map((item) => <ReviewProject key={`${item.legacy ? "legacy" : "context"}:${item.id}`}
          item={item} history={history} busy={busy} decide={(action) => {
            void (async () => {
              if (action === "merge" || action === "undo") {
                const ok = await confirm({
                  title: t(action === "undo" ? "确认撤销项目合并？" : "确认合并项目？"),
                  message: t(action === "undo" ? "将撤销这次项目合并并恢复原来的两个项目。" : "将把两个项目合并，确认继续？"),
                  confirmLabel: t(action === "undo" ? "撤销合并" : "确认合并"),
                  danger: action === "undo",
                });
                if (!ok) return;
              }
              if (!item.legacy) await decide("/api/admin/context/review/project", { id: item.id, action });
              else if (action === "undo") await decide("/api/admin/projects/merges/undo", { id: item.id });
              else await decide("/api/admin/projects/merge_suggestions/resolve", {
                id: item.id, action: action === "merge" ? "accept" : "dismiss",
              });
            })();
          }} />)}
      </ReviewGroup>
      {[...groups, { title: t("其他记录"), filter: (item: Fact) => !groups.some(({ filter }) => filter(item)) }]
        .map(({ title, filter }) => <ReviewGroup key={title} title={title}>
          {facts.filter(filter).map((item) => <ReviewFact key={item.id} item={item} history={history} busy={busy}
            decide={(action, statement, person_name) => void decide("/api/admin/context/confirm", { fact_id: item.id, action, statement, person_name })} />)}
        </ReviewGroup>)}
      <ReviewPagination offset={offset} hasMore={queue.has_more} busy={busy} setOffset={setOffset} />
    </>}
  </div>;
}

function ReviewPagination({ offset, hasMore, busy = false, setOffset }: {
  offset: number; hasMore: boolean; busy?: boolean; setOffset: (value: number) => void;
}) {
  const { t } = useI18n();
  if (!offset && !hasMore) return null;
  return <div className="flex justify-end gap-2">
    <Button size="sm" disabled={busy || !offset} onClick={() => setOffset(Math.max(0, offset - 30))}>{t("上一页")}</Button>
    <Button size="sm" disabled={busy || !hasMore} onClick={() => setOffset(offset + 30)}>{t("下一页")}</Button>
  </div>;
}

function EditPersonDialog({ person, onClose, onSaved }: {
  person: PersonGroup; onClose: () => void; onSaved: (propagation?: PropagationInfo | null) => void;
}) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [name, setName] = useState(person.name);
  const [alias, setAlias] = useState("");
  const [note, setNote] = useState(person.note ?? "");
  const [saving, setSaving] = useState(false);
  const trimmedName = name.trim();
  const trimmedAlias = alias.trim();
  const trimmedNote = note.trim();
  const nameChanged = Boolean(trimmedName) && trimmedName !== person.name;
  const noteChanged = trimmedNote !== (person.note ?? "").trim();
  const changed = nameChanged || Boolean(trimmedAlias) || noteChanged;

  async function save() {
    if (!trimmedName || !changed || saving) return;
    setSaving(true);
    try {
      let mergedProp: PropagationInfo | null = null;
      if (nameChanged || noteChanged) {
        const res = await apiPost<{ propagation?: PropagationInfo }>("/api/admin/context/entity/update", {
          entity_id: person.id,
          name: nameChanged ? trimmedName : undefined,
          attrs: noteChanged ? { note: trimmedNote } : undefined,
        });
        if (res.propagation) mergedProp = res.propagation;
      }
      if (trimmedAlias) {
        const res = await apiPost<{ propagation?: PropagationInfo }>("/api/admin/context/entity/alias", {
          entity_id: person.id,
          alias: trimmedAlias,
        });
        if (res.propagation?.suggestions?.length) {
          mergedProp = {
            ...mergedProp,
            suggestions: [...(mergedProp?.suggestions ?? []), ...res.propagation.suggestions],
          };
        }
      }
      toast(t("人物信息已更新"));
      onSaved(mergedProp);
    } catch (err) {
      showError(err);
      setSaving(false);
    }
  }

  return (
    <Modal open title={t("修改人物")} onClose={() => { if (!saving) onClose(); }} hideCloseButton={saving}
      footer={<>
        <Button disabled={saving} onClick={onClose}>{t("取消")}</Button>
        <Button variant="primary" type="submit" form="edit-journal-person" disabled={saving || !trimmedName || !changed}>
          {t("保存")}
        </Button>
      </>}>
      <form id="edit-journal-person" onSubmit={(e) => { e.preventDefault(); void save(); }} className="space-y-3">
        <label className="block text-sm">
          {t("人物姓名")}
          <input className="lk-input mt-1 block w-full" value={name} onChange={(e) => setName(e.target.value)}
            required maxLength={60} disabled={saving} />
        </label>
        <label className="block text-sm">
          {t("新增别名（可选）")}
          <input className="lk-input mt-1 block w-full" value={alias} onChange={(e) => setAlias(e.target.value)}
            placeholder={t("例如常用称呼或英文名")} maxLength={60} disabled={saving} />
        </label>
        <label className="block text-sm">
          {t("备注（可选）")}
          <textarea className="lk-input mt-1 block w-full" rows={2} value={note} onChange={(e) => setNote(e.target.value)}
            placeholder={t("例如：我的声乐老师、前同事、项目负责人")} maxLength={300} disabled={saving} />
        </label>
      </form>
    </Modal>
  );
}

function MergePersonDialog({ person, others, onClose, onMerged }: {
  person: PersonGroup; others: PersonGroup[]; onClose: () => void; onMerged: (propagation?: PropagationInfo | null) => void;
}) {
  const { t } = useI18n();
  const { toast, showError } = useToast();
  const [keepId, setKeepId] = useState("");
  const [saving, setSaving] = useState(false);

  async function confirmMerge() {
    if (!keepId || saving) return;
    setSaving(true);
    try {
      const res = await apiPost<{ propagation?: PropagationInfo }>("/api/admin/context/entity/merge", {
        keep: Number(keepId),
        drop: person.id,
      });
      toast(t("人物已合并"));
      onMerged(res.propagation ?? null);
    } catch (err) {
      showError(err);
      setSaving(false);
    }
  }

  return (
    <Modal open title={t("合并人物")} onClose={() => { if (!saving) onClose(); }} hideCloseButton={saving}
      footer={<>
        <Button disabled={saving} onClick={onClose}>{t("取消")}</Button>
        <Button variant="primary" disabled={saving || !keepId} onClick={() => void confirmMerge()}>{t("确认合并")}</Button>
      </>}>
      <div className="space-y-3">
        <p className="m-0 text-sm text-[var(--text-muted)]">
          {t("将「{0}」及其关联记录与别名并入另一个人物。", person.name)}
        </p>
        <label className="block text-sm">
          {t("并入到")}
          <select className="lk-input mt-1 block w-full" value={keepId} onChange={(e) => setKeepId(e.target.value)} disabled={saving}>
            <option value="">{t("选择保留的人物")}</option>
            {others.map((item) => (
              <option key={item.id} value={String(item.id)}>{item.name}</option>
            ))}
          </select>
        </label>
      </div>
    </Modal>
  );
}

export function JournalPeople({ refreshSignal }: { refreshSignal: number }) {
  const { isHidden } = useMemoryVisibility();
  const { t, lang } = useI18n();
  const confirm = useConfirm();
  const { toast, showError } = useToast();
  const active = useViewActive();
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<{ facts: Fact[]; people?: PersonGroup[]; has_more: boolean } | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [editingPerson, setEditingPerson] = useState<PersonGroup | null>(null);
  const [mergingPerson, setMergingPerson] = useState<PersonGroup | null>(null);
  const [propagation, setPropagation] = useState<PropagationInfo | null>(null);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [openFacts, setOpenFacts] = useState<Record<number, boolean>>({});
  const offsetRef = useRef(offset);
  useEffect(() => {
    if (!active) return;
    const abort = new AbortController();
    setFailed(false);
    if (offsetRef.current !== offset) {
      offsetRef.current = offset;
      setData(null);
    }
    void apiGet<{ facts: Fact[]; people?: PersonGroup[]; has_more: boolean }>(`/api/admin/context/people?offset=${offset}`, abort.signal)
      .then((res) => { if (!abort.signal.aborted) setData(res); })
      .catch(() => { if (!abort.signal.aborted) setFailed(true); });
    return () => abort.abort();
  }, [active, offset, refreshSignal, retry]);

  async function removePerson(person: PersonGroup) {
    const ok = await confirm({
      title: t("将「{0}」从人物中移除？", person.name),
      message: t("适用于误将软件、工具或无关名词识别为人物的情况。原有记忆会保留为普通记录，后续整理也不会再将其识别为人物。"),
      confirmLabel: t("删除人物"),
      danger: true,
    });
    if (!ok) return;
    setDeletingId(person.id);
    try {
      await apiPost("/api/admin/context/person/delete", { entity_id: person.id });
      toast(t("已从人物中移除"));
      setRetry((n) => n + 1);
    } catch (err) {
      showError(err);
    } finally {
      setDeletingId(null);
    }
  }

  const clustered = (data?.people ?? [])
    .map((person) => ({ ...person, facts: person.facts.filter((item) => !isHidden(`fact:${item.id}`)) }))
    .filter((person) => person.facts.length > 0);
  return <div className="space-y-5">
    <h1 className="font-editorial border-b border-[var(--border-hairline)] pb-4 text-2xl font-semibold">{t("人物")}</h1>
    <PropagationBar info={propagation} onDismiss={() => setPropagation(null)} onChanged={() => setRetry((n) => n + 1)} />
    {failed ? <Banner tone="warn" actions={<Button onClick={() => setRetry(retry + 1)}>{t("重试")}</Button>}>
      {t("人物记录加载失败。")}
    </Banner> : !data ? <SkeletonList count={2} /> :
      !clustered.length && !offset && !data.has_more ? (
        <EmptyState
          icon={<Users />}
          title={t("暂无已收录的人物关系")}
          description={t("人物来自录音转写中的说话人、声纹登记和记忆整理提取。")}
          action={
            <Button size="sm" variant="primary" onClick={() => navigateTo("#/console/devices?tab=voice")}>
              {t("去登记声纹")}
            </Button>
          }
        />
      ) :
      <><div className="space-y-4">
        {clustered.map((person) => {
          const isExpanded = Boolean(expanded[person.id]);
          const shown = isExpanded ? person.facts : person.facts.slice(0, 5);
          const extraCount = person.facts.length - shown.length;
          return <Card key={person.id}
            title={<span className="flex flex-wrap items-center gap-2">
              <span>{person.name}</span>
              <Badge tone={memoryTone("person")}>{t("人物")}</Badge>
              <Badge tone="neutral">{person.facts.length}</Badge>
              {person.aliases && person.aliases.length > 0 && (
                <span className="text-xs font-normal text-[var(--text-muted)]">{person.aliases.join("、")}</span>
              )}
            </span>}
            subtitle={<span>
              {t("最近记录：{0}", fmtTime(person.latest_at, lang))}
              {person.note ? <span className="ml-2 text-[var(--text-primary)]">{person.note}</span> : null}
            </span>}
            actions={<>
              <Button size="sm" variant="ghost" onClick={() => setEditingPerson(person)}>
                <Pencil className="h-3.5 w-3.5" aria-hidden="true" />{t("修改")}
              </Button>
              {clustered.length > 1 && (
                <Button size="sm" variant="ghost" onClick={() => setMergingPerson(person)}>
                  <GitMerge className="h-3.5 w-3.5" aria-hidden="true" />{t("合并")}
                </Button>
              )}
              <Button size="sm" variant="danger-ghost" disabled={deletingId === person.id}
                onClick={() => void removePerson(person)}>
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />{t("删除人物")}
              </Button>
            </>}>
            <ul className="m-0 list-none divide-y divide-[var(--border-hairline)] p-0">
              {shown.map((fact) => {
                const isFactOpen = Boolean(openFacts[fact.id]);
                return (
                  <li key={fact.id} className="py-2.5 first:pt-0 last:pb-0">
                    <div className="flex items-start justify-between gap-3">
                      <button type="button" aria-expanded={isFactOpen}
                        onClick={() => setOpenFacts((prev) => ({ ...prev, [fact.id]: !isFactOpen }))}
                        className="min-w-0 flex-1 cursor-pointer border-0 bg-transparent p-0 text-left hover:text-[var(--accent-fg)]">
                        <div className="text-xs text-[var(--text-muted)]">{fmtTime(fact.event_at, lang)}</div>
                        <div className="mt-0.5 flex items-start justify-between gap-2 text-sm">
                          <span className="min-w-0 wrap-anywhere">{factDisplayText(fact, t("暂无整理后的摘要"))}</span>
                          {isFactOpen
                            ? <ChevronUp className="mt-0.5 h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />
                            : <ChevronDown className="mt-0.5 h-4 w-4 shrink-0 text-[var(--text-muted)]" aria-hidden="true" />}
                        </div>
                      </button>
                      <HideMemoryButton id={`fact:${fact.id}`} label={factDisplayText(fact, person.name)} />
                    </div>
                    <FactEvidenceInline factId={fact.id} open={isFactOpen} hideToggle compact />
                  </li>
                );
              })}
            </ul>
            {person.facts.length > 5 && (
              <div className="mt-2 pt-1">
                <Button size="sm" variant="ghost" onClick={() => setExpanded((prev) => ({ ...prev, [person.id]: !isExpanded }))}>
                  {isExpanded ? t("收起") : t("展开其余 {0} 条", extraCount)}
                </Button>
              </div>
            )}
          </Card>;
        })}
      </div><ReviewPagination offset={offset} hasMore={data.has_more} setOffset={setOffset} /></>}
    {editingPerson && (
      <EditPersonDialog person={editingPerson} onClose={() => setEditingPerson(null)}
        onSaved={(prop) => {
          setEditingPerson(null);
          if (prop) setPropagation(prop);
          setRetry((n) => n + 1);
        }} />
    )}
    {mergingPerson && (
      <MergePersonDialog person={mergingPerson} others={clustered.filter((p) => p.id !== mergingPerson.id)}
        onClose={() => setMergingPerson(null)}
        onMerged={(prop) => {
          setMergingPerson(null);
          if (prop) setPropagation(prop);
          setRetry((n) => n + 1);
        }} />
    )}
  </div>;
}
