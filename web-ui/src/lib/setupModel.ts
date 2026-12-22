import type { FeatureState, OrganizeStatus, StatusResponse } from "./types";

export interface OverviewMetrics {
  agents: { configured: number; syncs_24h: number };
  transcripts: { segments_24h: number; queued: number; failed: number };
  sources: { configured: number; recording: number };
  voiceprints: { people: number };
}

export interface SetupStep {
  id: string;
  title: string;
  why: string;
  done: boolean;
  attention?: boolean;
  actionLabel: string;
  hash?: string;
  action?: "quick-note" | "verify";
}

export interface SetupSummary {
  completed: number;
  total: number;
  ready: boolean;
}

export interface TopAlert {
  key: string;
  tone: "bad" | "warn" | "info";
  message: string;
  messageArgs?: Array<string | number>;
  actionLabel: string;
  hash?: string;
  action?: "refresh";
  snoozable: boolean;
}

const SNOOZE_STORAGE_KEY = "locket-alert-snoozes-v1";
export const ALERT_SNOOZE_TTL_MS = 6 * 60 * 60 * 1000;

export function hasTaskModel(status: StatusResponse | null, task: "ask" | "organize" | "summary"): boolean {
  return Boolean(status && (status.model_configured?.[task] ?? (status.privacy.llm.mode !== "off")));
}

export const goals = {
  auto: "按场景推荐", tasks: "共享待办", project: "自动整理项目",
  speech: "录音转文字", meeting: "会议纪要", ask: "问记忆",
};
export type SetupGoal = keyof typeof goals;
export type TaskCheck = "idle" | "checking" | "missing" | "pending" | "verified" | "error";

export function taskEvidence(active: boolean, tools: string[]) {
  return active && tools.includes("create_todo") && tools.includes("list_todos");
}

export function buildSetupSteps(input: {
  status: StatusResponse | null;
  features: FeatureState | null;
  overview: OverviewMetrics | null;
  goal?: SetupGoal;
  check?: TaskCheck;
}): SetupStep[] {
  const { status, features, overview } = input;
  const goal = input.goal ?? "auto";
  const agent = (overview?.agents.configured ?? 0) > 0;
  const voice = (overview?.sources.configured ?? 0) > 0;
  const source: SetupStep = {
    id: "agent", title: "接入 Agent", why: "为助手授权项目上报，再让它报告一条进展。",
    done: agent, hash: "#/console/agents", actionLabel: "接入 Agent",
  };
  if (goal === "tasks") {
    const checked = input.check === "verified";
    return [
      { ...source, title: "选择共享待办权限", done: checked || input.check === "pending",
        why: "添加或编辑助手，选择「共享待办」。允许读写待办、承诺与决定核销，无需模型。" },
      { id: "test", title: checked ? "已验证待办创建和查询调用" : "让同一个助手创建并查询待办",
        why: checked ? "在待办页核对内容。调用记录无法证明查回的是同一条待办。" :
          "发送给助手：请用 Locket 创建待办「周五检查相机电池」，再查询待办并核对这条记录。",
        done: checked, action: "verify", actionLabel: "检查调用记录" },
    ];
  }
  const model = (task: "ask" | "organize" | "summary", title: string): SetupStep => ({
    id: "llm", title, done: hasTaskModel(status, task), actionLabel: "去配置",
    why: "先测试并启用一个默认模型，整理、摘要和问答可以共用。使用云端前请确认数据去向。",
    hash: "#/console/models?tab=organize",
  });
  if (goal === "project") return [
    source, model("organize", "配置整理模型"),
    { id: "report", title: "核对项目进展", why: "收到上报后，打开项目核对整理结果。这里只检查最近一天的同步记录。",
      done: (overview?.agents.syncs_24h ?? 0) > 0, hash: "#/journal/projects", actionLabel: "查看项目" },
  ];
  if (goal === "ask") return [
    model("ask", "配置问答模型"),
    { id: "memory", title: "准备可提问的记忆", why: "在顶部「问记忆」提问并核对来源。",
      done: !!status && status.counts.summaries + status.counts.conversations + status.counts.observations > 0,
      action: "quick-note", hash: "#/journal/overview", actionLabel: "记一条" },
  ];
  if (goal === "speech" || goal === "meeting") {
    const result: SetupStep[] = [
      { id: "asr", title: "配置语音转写", why: "在快速设置选择会议或对话，准备语音识别和说话人处理。无需登记姓名。",
        done: !!status && status.privacy.asr.mode !== "off" && status.privacy.speaker.mode !== "off",
        actionLabel: "快速设置", hash: "#/console/models?tab=scenes" },
      { id: "voice", title: "添加设备", why: "接入麦克风、手机或录音设备以开始采集", done: voice,
        actionLabel: "添加设备", hash: "#/console/devices?tab=add" },
      { id: "text", title: "查看转写", why: "录一小段话，在时间线核对文字。", done: (status?.counts.segments ?? 0) > 0,
        hash: "#/journal/timeline?section=transcript", actionLabel: "查看转写" },
    ];
    if (goal === "meeting") result.push(model("summary", "配置摘要模型"), {
      id: "summary", title: "查看摘要", why: "在时间线核对会议纪要。这里统计已有摘要。", done: (status?.counts.summaries ?? 0) > 0,
      hash: "#/journal/timeline", actionLabel: "查看摘要",
    });
    return result;
  }
  const scenes = (features?.scenes ?? []).filter((scene) => scene !== "auto");
  const hasVoiceScene =
    scenes.includes("meetings") ||
    scenes.includes("conversation") ||
    Boolean(features?.components?.transcription?.selected || features?.components?.devices?.selected) ||
    (overview?.sources.configured ?? 0) > 0;
  const hasAgentScene = scenes.includes("agent") || scenes.length === 0;

  const steps: SetupStep[] = [];

  if (features !== null) {
    steps.push({
      id: "scenes",
      title: "选择你的使用场景",
      why: "按需准备依赖和推荐模型，并只提醒你需要的配置",
      done: scenes.length > 0 || (features.enabled?.length ?? 0) > 0,
      actionLabel: "去选择",
      hash: "#/console/models?tab=scenes",
    });
  }

  if (hasVoiceScene) {
    const asrOff = Boolean(status && status.privacy.asr.mode === "off");
    steps.push({
      id: "asr",
      title: "配置语音转写",
      why: "语音识别把录音转成文字。生成会议摘要还需配置摘要模型。",
      done: Boolean(status && status.privacy.asr.mode !== "off"),
      attention: asrOff && (overview?.sources.configured ?? 0) > 0,
      actionLabel: "配置语音识别",
      hash: "#/console/models?tab=asr",
    });
  }

  const organizerReady = hasTaskModel(status, "organize");
  const needsSummary = hasVoiceScene && !hasTaskModel(status, "summary");
  const modelLabel = organizerReady && needsSummary ? "配置摘要模型" : "配置整理模型";
  steps.push({
    id: "llm",
    title: modelLabel,
    why: organizerReady && needsSummary
      ? "语音识别把录音转成文字。生成会议摘要还需配置摘要模型。"
      : "先试手动待办和已有事实查询。要从上报中自动提取项目进展和待办，请启用整理模型。",
    done: organizerReady && !needsSummary,
    attention: Boolean(status && (!organizerReady || needsSummary)),
    actionLabel: modelLabel,
    hash: "#/console/models?tab=organize",
  });

  const needsAgentFirst = hasAgentScene && (overview?.agents.configured ?? 0) === 0;
  steps.push({
    id: "source",
    title: "接入第一个来源",
    why:
      hasVoiceScene && !hasAgentScene
        ? "接入麦克风、手机或录音设备以开始采集"
        : "接入常用 Agent 或录音设备，让记忆自动流入",
    done: Boolean(
      (overview?.agents.configured ?? 0) > 0 ||
        (overview?.sources.configured ?? 0) > 0 ||
        (status?.sources.length ?? 0) > 0,
    ),
    actionLabel: needsAgentFirst ? "接入 Agent" : "添加设备",
    hash: needsAgentFirst ? "#/console/agents" : "#/console/devices?tab=add",
  });

  steps.push({
    id: "first_memory",
    title: "记下第一条内容",
    why: "产生首条记忆或同步记录后，即可在概要和时间线中回顾",
    done: Boolean(
      (status &&
        status.counts.summaries +
          status.counts.conversations +
          status.counts.observations +
          status.counts.segments >
          0) ||
        (overview?.agents.syncs_24h ?? 0) > 0,
    ),
    actionLabel: "记一条",
    action: "quick-note",
    hash: "#/journal/overview",
  });

  return steps;
}

export function summarizeSetup(steps: SetupStep[]): SetupSummary {
  const total = steps.length;
  const completed = steps.filter((step) => step.done).length;
  return {
    completed,
    total,
    ready: total > 0 && completed === total,
  };
}

export function pickTopAlert(input: {
  mode: "journal" | "console";
  status: StatusResponse | null;
  organize: OrganizeStatus | null;
  liveError: boolean;
  pendingReviewCount: number;
  hasVoiceSource: boolean;
  snoozedKeys?: Set<string>;
}): TopAlert | null {
  const { mode, status, organize, liveError, pendingReviewCount, hasVoiceSource, snoozedKeys } = input;
  const candidates: TopAlert[] = [];

  if (mode !== "console" && status && !status.serve.running) {
    candidates.push({
      key: "service_down",
      tone: "bad",
      message: "服务未运行，请启动 Locket 服务。",
      actionLabel: "查看维护",
      hash: "#/console/system?tab=maintenance",
      snoozable: false,
    });
  }

  if (liveError && !status) {
    candidates.push({
      key: "live_disconnected",
      tone: "warn",
      message: "实时状态连接中断，信息可能不是最新。",
      actionLabel: "重新连接",
      action: "refresh",
      snoozable: false,
    });
  }

  if (mode !== "console" && status && !status.storage.persistent && status.storage.warning) {
    candidates.push({
      key: "storage_warning",
      tone: "bad",
      message: status.storage.warning,
      actionLabel: "查看存储",
      hash: "#/console/system?tab=general",
      snoozable: false,
    });
  }

  if (mode !== "console" && status?.restart_needed?.length) {
    candidates.push({
      key: "restart_needed",
      tone: "warn",
      message: "有配置修改需要重启服务后才能生效。",
      actionLabel: "前往重启",
      hash: "#/console/system?tab=maintenance",
      snoozable: true,
    });
  }

  if (organize?.error) {
    candidates.push({
      key: "organize_error",
      tone: "bad",
      message:
        organize.error === "model"
          ? "整理模型调用失败，请检查模型配置后重试。"
          : "上次整理结果未能保存，请检查整理进度。",
      actionLabel: "查看整理进度",
      hash: "#/journal/organize",
      snoozable: true,
    });
  }

  if (organize?.materials_paused) {
    candidates.push({
      key: "materials_paused",
      tone: "warn",
      message: "整理模型暂时不可用，{0} 条材料等待自动恢复。",
      messageArgs: [organize.materials_pending ?? 0],
      actionLabel: "查看整理进度",
      hash: "#/journal/organize",
      snoozable: true,
    });
  }

  if ((organize?.materials_failed ?? 0) > 0) {
    candidates.push({
      key: "materials_failed",
      tone: "warn",
      message: "{0} 条材料整理失败，可前往查看原因并重试。",
      messageArgs: [organize?.materials_failed ?? 0],
      actionLabel: "查看整理进度",
      hash: "#/journal/organize",
      snoozable: true,
    });
  }

  if (status && !hasTaskModel(status, "organize")) {
    candidates.push({
      key: "llm_off",
      tone: "info",
      message: "未配置整理模型。仍可查已有事实、手动管理待办，新上报暂不自动提取事实。",
      actionLabel: "去配置",
      hash: "#/console/models?tab=organize",
      snoozable: true,
    });
  }

  if (hasVoiceSource && status && status.privacy.asr.mode === "off") {
    candidates.push({
      key: "asr_off",
      tone: "warn",
      message: "已接入声音来源，但尚未开启语音转写模型。",
      actionLabel: "去配置",
      hash: "#/console/models?tab=asr",
      snoozable: true,
    });
  }

  if (pendingReviewCount > 0) {
    candidates.push({
      key: "pending_review",
      tone: "info",
      message: "有 {0} 条待确认事项等待你的核对。",
      messageArgs: [pendingReviewCount],
      actionLabel: "去确认",
      hash: "#/journal/review",
      snoozable: true,
    });
  }

  for (const candidate of candidates) {
    if (!candidate.snoozable || !snoozedKeys?.has(candidate.key)) {
      return candidate;
    }
  }
  return null;
}

export function readSnoozedAlerts(now = Date.now()): Set<string> {
  const result = new Set<string>();
  try {
    const raw = localStorage.getItem(SNOOZE_STORAGE_KEY);
    if (!raw) return result;
    const parsed = JSON.parse(raw) as Record<string, unknown>;
    if (!parsed || typeof parsed !== "object") return result;
    let dirty = false;
    const kept: Record<string, number> = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (typeof value === "number" && value > now) {
        kept[key] = value;
        result.add(key);
      } else {
        dirty = true;
      }
    }
    if (dirty) {
      localStorage.setItem(SNOOZE_STORAGE_KEY, JSON.stringify(kept));
    }
  } catch {
    // Storage may be unavailable.
  }
  return result;
}

export function snoozeAlertKey(key: string, now = Date.now()): Set<string> {
  const next = new Set<string>();
  try {
    const raw = localStorage.getItem(SNOOZE_STORAGE_KEY);
    const parsed = raw ? (JSON.parse(raw) as Record<string, unknown>) : {};
    const kept: Record<string, number> = {};
    if (parsed && typeof parsed === "object") {
      for (const [k, value] of Object.entries(parsed)) {
        if (typeof value === "number" && value > now) {
          kept[k] = value;
          next.add(k);
        }
      }
    }
    kept[key] = now + ALERT_SNOOZE_TTL_MS;
    next.add(key);
    localStorage.setItem(SNOOZE_STORAGE_KEY, JSON.stringify(kept));
  } catch {
    next.add(key);
  }
  return next;
}
