import test from "node:test";
import assert from "node:assert/strict";
import { buildSetupSteps, pickTopAlert, summarizeSetup } from "../src/lib/setupModel.ts";

function baseStatus(overrides = {}) {
  return {
    serve: {
      running: true,
      version: "1.7.38",
      started: null,
      uptime_s: 100,
      last_heartbeat: null,
      listen: "127.0.0.1:8765",
    },
    privacy: {
      asr: { mode: "off", detail: "" },
      llm: { mode: "local", detail: "ollama" },
      speaker: { mode: "off", detail: "" },
    },
    storage: {
      persistent: true,
      warning: null,
      data_dir: "/data",
      in_container: false,
    },
    sources: [],
    pipeline: { alive: true, retryable: 0, queued: 0, failed: 0 },
    mic: { state: "disabled", enabled: false, paused: false, device: "", running: false, error: null },
    network_enabled: false,
    restart_needed: [],
    counts: { segments: 0, summaries: 0, conversations: 0, observations: 0, profiles: 0 },
    audio: { files: 0, bytes: 0, kept: 0, retention_hours: 24 },
    last: { segment: null, summary: null, conversation: null, profile: null },
    timezone: "Asia/Shanghai",
    ...overrides,
  };
}

function baseFeatures(overrides = {}) {
  return {
    scenes: ["agent"],
    enabled: [],
    narrators: [],
    insights: false,
    devices: [],
    components: {},
    routes: {},
    ...overrides,
  };
}

function baseOverview(overrides = {}) {
  return {
    agents: { configured: 0, syncs_24h: 0 },
    transcripts: { segments_24h: 0, queued: 0, failed: 0 },
    sources: { configured: 0, recording: 0 },
    voiceprints: { people: 0 },
    ...overrides,
  };
}

test("agent-only scene omits voice transcription step and targets agent setup", () => {
  const steps = buildSetupSteps({
    status: baseStatus(),
    features: baseFeatures({ scenes: ["agent"] }),
    overview: baseOverview(),
  });
  assert.deepEqual(
    steps.map((s) => s.id),
    ["scenes", "llm", "source", "first_memory"],
  );
  const sourceStep = steps.find((s) => s.id === "source");
  assert.equal(sourceStep?.hash, "#/console/agents");
  assert.equal(sourceStep?.actionLabel, "接入 Agent");
});

test("meetings scene includes asr step and marks attention when source exists but asr is off", () => {
  const steps = buildSetupSteps({
    status: baseStatus({ privacy: { asr: { mode: "off", detail: "" }, llm: { mode: "local", detail: "" }, speaker: { mode: "off", detail: "" } } }),
    features: baseFeatures({ scenes: ["meetings"] }),
    overview: baseOverview({ sources: { configured: 1, recording: 0 } }),
  });
  const asr = steps.find((s) => s.id === "asr");
  assert.ok(asr);
  assert.equal(asr.done, false);
  assert.equal(asr.attention, true);
  assert.equal(steps.find((s) => s.id === "source")?.done, true);
});

test("non-owner features=null omits scenes step and summarizes readiness", () => {
  const steps = buildSetupSteps({
    status: baseStatus({ counts: { segments: 1, summaries: 2, conversations: 0, observations: 0, profiles: 0 } }),
    features: null,
    overview: baseOverview({ agents: { configured: 1, syncs_24h: 3 } }),
  });
  assert.deepEqual(
    steps.map((s) => s.id),
    ["llm", "source", "first_memory"],
  );
  const summary = summarizeSetup(steps);
  assert.deepEqual(summary, { completed: 3, total: 3, ready: true });
});

test("pickTopAlert respects priority order and snoozed keys", () => {
  const baseInput = {
    mode: "journal",
    status: baseStatus({
      serve: { ...baseStatus().serve, running: true },
      privacy: { asr: { mode: "off", detail: "" }, llm: { mode: "off", detail: "" }, speaker: { mode: "off", detail: "" } },
      restart_needed: ["listen"],
    }),
    organize: { pending: 2, materials_pending: 3, materials_failed: 1, materials_paused: true, refresh_pending: 0, busy: false, enabled: true, error: null },
    liveError: false,
    pendingReviewCount: 5,
    hasVoiceSource: true,
  };

  assert.equal(pickTopAlert(baseInput)?.key, "restart_needed");
  assert.equal(pickTopAlert({ ...baseInput, snoozedKeys: new Set(["restart_needed"]) })?.key, "materials_paused");
  assert.equal(
    pickTopAlert({ ...baseInput, snoozedKeys: new Set(["restart_needed", "materials_paused"]) })?.key,
    "materials_failed",
  );
  assert.equal(
    pickTopAlert({
      ...baseInput,
      snoozedKeys: new Set(["restart_needed", "materials_paused", "materials_failed"]),
    })?.key,
    "llm_off",
  );
  assert.equal(
    pickTopAlert({
      ...baseInput,
      snoozedKeys: new Set(["restart_needed", "materials_paused", "materials_failed", "llm_off"]),
    })?.key,
    "asr_off",
  );
  assert.equal(
    pickTopAlert({
      ...baseInput,
      snoozedKeys: new Set(["restart_needed", "materials_paused", "materials_failed", "llm_off", "asr_off"]),
    })?.key,
    "pending_review",
  );
});

test("pickTopAlert skips duplicate console banners and ignores snooze on fatal alerts", () => {
  const downStatus = baseStatus({
    serve: { ...baseStatus().serve, running: false },
    storage: { persistent: false, warning: "ephemeral", data_dir: "/tmp", in_container: true },
    restart_needed: ["port"],
  });
  const journalAlert = pickTopAlert({
    mode: "journal",
    status: downStatus,
    organize: null,
    liveError: false,
    pendingReviewCount: 2,
    hasVoiceSource: false,
    snoozedKeys: new Set(["service_down"]),
  });
  assert.equal(journalAlert?.key, "service_down");

  const consoleAlert = pickTopAlert({
    mode: "console",
    status: downStatus,
    organize: null,
    liveError: false,
    pendingReviewCount: 2,
    hasVoiceSource: false,
  });
  assert.equal(consoleAlert?.key, "pending_review");
});

test("an ask-only model does not complete organizer setup", () => {
  const status = baseStatus({ model_configured: { ask: true, organize: false, summary: false } });
  const input = { status, features: baseFeatures(), overview: baseOverview() };
  const ready = () => buildSetupSteps(input).find(step => step.id === "llm").done;
  assert.equal(ready(), false);
  assert.equal(pickTopAlert({ status, mode: "console" })?.key, "llm_off");
  status.model_configured.organize = true;
  assert.equal(ready(), true);
  input.features.scenes = ["meetings"];
  assert.equal(ready(), false);
  status.model_configured.summary = true;
  assert.equal(ready(), true);
});

test("shared tasks require successful creation and listing on an active credential, no model", async () => {
  const { taskEvidence } = await import("../src/lib/setupModel.ts");
  const input = { goal: "tasks", status: baseStatus(), features: null, overview: baseOverview() };
  assert.equal(taskEvidence(false, ["create_todo", "list_todos"]), false);
  assert.equal(taskEvidence(true, ["list_todos"]), false);
  assert.equal(taskEvidence(true, ["create_todo", "list_todos"]), true);
  for (const check of ["missing", "pending", "error", "idle", "verified"]) {
    const steps = buildSetupSteps({ ...input, check });
    assert.deepEqual(steps.map(s => s.id), ["agent", "test"]);
    assert.equal(summarizeSetup(steps).ready, check === "verified");
  }
});

test("goal-specific model and source checks cannot substitute an unrelated agent or device", () => {
  const status = baseStatus({ model_configured: { ask: true, organize: false, summary: false } });
  const steps = goal => buildSetupSteps({ goal, status, features: null, overview: baseOverview({ agents: { configured: 1, syncs_24h: 2 } }) });
  assert.equal(steps("ask")[0].done, true);
  assert.equal(steps("project")[1].done, false);
  assert.equal(steps("speech").some(s => s.id === "llm"), false);
  assert.equal(steps("meeting").find(s => s.id === "llm").done, false);
  assert.equal(steps("speech").find(s => s.id === "voice").done, false);
  status.privacy.asr.mode = "local";
  assert.equal(steps("speech")[0].done, false);
  status.privacy.speaker.mode = "local";
  assert.equal(steps("speech")[0].done, true);
});
