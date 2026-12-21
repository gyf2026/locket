import test from "node:test";
import assert from "node:assert/strict";
import {
  activeJournalNavKey,
  classifyJournalTransition,
  consoleFeatureModule,
  consoleNavRoot,
  externalJournalNavKey,
  parseHash,
  resolveJournalBackTarget,
  resolveLegacyHash,
  withJournalNav,
} from "../src/router.ts";

test("Current canonical console hashes remain canonical and resolve roots/modules", () => {
  const canonicalCases = [
    ["#/console/overview", "overview", "overview", "models"],
    ["#/console/models", "models", "features", "models"],
    ["#/console/models?tab=scenes", "models", "features", "models"],
    ["#/console/models?tab=organize", "models", "features", "models"],
    ["#/console/models?tab=media", "models", "features", "models"],
    ["#/console/models?tab=asr", "models", "features", "models"],
    ["#/console/devices?tab=voice", "devices", "features", "devices"],
    ["#/console/devices?tab=playback", "devices", "features", "devices"],
    ["#/console/devices?tab=add", "devices", "features", "devices"],
    ["#/console/system?tab=maintenance", "system", "system", "models"],
    ["#/console/agents", "agents", "features", "agents"],
    ["#/console/sources", "sources", "features", "sources"],
    ["#/console/devices", "devices", "features", "devices"],
    ["#/console/devices?tab=capture", "devices", "features", "devices"],
    ["#/console/devices?tab=phone", "devices", "features", "devices"],
    ["#/console/devices?tab=desktop", "devices", "features", "devices"],
    ["#/console/devices?tab=recorder", "devices", "features", "devices"],
    ["#/console/devices?tab=esp32", "devices", "features", "devices"],
    ["#/console/devices?tab=manage&device=desk", "devices", "features", "devices"],
    ["#/console/devices?tab=network", "devices", "features", "network"],
    ["#/console/devices?tab=public", "devices", "features", "network"],
    ["#/console/system", "system", "system", "models"],
    ["#/console/system?tab=general", "system", "system", "models"],
    ["#/console/system?tab=transfer", "system", "system", "models"],
    ["#/console/system?tab=recovery", "system", "system", "models"],
  ];

  for (const [hash, expectedView, expectedRoot, expectedModule] of canonicalCases) {
    assert.equal(resolveLegacyHash(hash), null, `expected canonical: ${hash}`);
    const parsed = parseHash(hash);
    assert.equal(parsed.mode, "console");
    assert.equal(parsed.view, expectedView);
    assert.equal(consoleNavRoot(parsed), expectedRoot);
    assert.equal(consoleFeatureModule(parsed), expectedModule);
  }
});

test("legacy hashes round-trip to current destinations without losing voice/asr/network tabs", () => {
  const redirects = [
    ["#/overview", "#/console/overview"],
    ["#/console/features", "#/console/models"],
    ["#/features", "#/console/models"],
    ["#/console/models?tab=llm", "#/console/models?tab=organize"],
    ["#/console/models/llm", "#/console/models?tab=organize"],
    ["#/models/asr", "#/console/models?tab=asr"],
    ["#/console/all", "#/console/models"],
    ["#/console/models?tab=voice", "#/console/devices?tab=voice"],
    ["#/models/voice", "#/console/devices?tab=voice"],
    ["#/models/media", "#/console/models?tab=media"],
    ["#/asr", "#/console/models?tab=asr"],
    ["#/voice", "#/console/devices?tab=voice"],
    ["#/console/capture?tab=asr", "#/console/models?tab=asr"],
    ["#/console/capture?tab=voice", "#/console/devices?tab=voice"],
    ["#/console/capture", "#/console/devices?tab=capture"],
    ["#/sources", "#/console/sources"],
    ["#/console/vision", "#/console/sources"],
    ["#/console/network", "#/console/devices?tab=network"],
    ["#/access", "#/console/devices?tab=network"],
    ["#/privacy", "#/console/system?tab=general"],
    ["#/transfer", "#/console/system?tab=transfer"],
    ["#/recovery", "#/console/system?tab=recovery"],
    ["#/llm", "#/journal/settings"],
    ["#/console/nonexistent", "#/console/overview"],
  ];

  for (const [from, to] of redirects) {
    const resolved = resolveLegacyHash(from);
    assert.equal(resolved, to, `${from} -> ${to}`);
    assert.equal(resolveLegacyHash(resolved), null, `redirect target must be canonical: ${resolved}`);
  }
});


test("pairing return context and existing voice links retain query parameters", () => {
  const route = parseHash("#/console/devices?tab=network&from=desktop&platform=windows");
  assert.equal(consoleFeatureModule(route), "network");
  assert.equal(route.params.get("from"), "desktop");
  assert.equal(route.params.get("platform"), "windows");
  const voice = parseHash("#/console/models/voice?device=desk");
  assert.equal(voice.view, "devices");
  assert.equal(voice.params.get("tab"), "voice");
  assert.equal(voice.params.get("device"), "desk");
});

test("journal sidebar anchor resolves natural keys, valid nav overrides and ignores invalid nav", () => {
  assert.equal(activeJournalNavKey(parseHash("#/journal/timeline")), "timeline");
  assert.equal(activeJournalNavKey(parseHash("#/journal/timeline?section=transcript")), "transcript");
  assert.equal(activeJournalNavKey(parseHash("#/journal/agents?agent=codex")), "agents");
  assert.equal(activeJournalNavKey(parseHash("#/journal/dialogues?agent=codex&topic=t1")), "dialogues");
  assert.equal(activeJournalNavKey(parseHash("#/journal/scheduled")), "scheduled");
  assert.equal(activeJournalNavKey(parseHash("#/journal/scheduled?agent=codex&topic=sync")), "scheduled");
  assert.equal(activeJournalNavKey(parseHash("#/journal/projects?id=entity:1")), "projects");
  assert.equal(activeJournalNavKey(parseHash("#/journal/conversations")), "conversations");
  assert.equal(activeJournalNavKey(parseHash("#/journal/context?tab=facts")), null);

  const anchored = parseHash("#/journal/dialogues?agent=codex&topic=t1&nav=timeline");
  assert.equal(activeJournalNavKey(anchored), "timeline");
  assert.equal(externalJournalNavKey(anchored), "timeline");

  const invalid = parseHash("#/journal/projects?id=entity:1&nav=bogus");
  assert.equal(activeJournalNavKey(invalid), "projects");
  assert.equal(externalJournalNavKey(invalid), null);

  const sameNav = parseHash("#/journal/agents?agent=codex&nav=agents");
  assert.equal(activeJournalNavKey(sameNav), "agents");
  assert.equal(externalJournalNavKey(sameNav), null);
});

test("withJournalNav preserves anchor on cross-section drill-downs and omits redundant nav", () => {
  assert.equal(
    withJournalNav("#/journal/dialogues?agent=codex&topic=t1", "timeline"),
    "#/journal/dialogues?agent=codex&topic=t1&nav=timeline",
  );
  assert.equal(
    withJournalNav("#/journal/projects?id=entity:1", "timeline"),
    "#/journal/projects?id=entity%3A1&nav=timeline",
  );
  assert.equal(
    withJournalNav("#/journal/agents?agent=codex", "timeline"),
    "#/journal/agents?agent=codex&nav=timeline",
  );
  assert.equal(
    withJournalNav("#/journal/context?tab=facts&fact_id=9", "timeline"),
    "#/journal/context?tab=facts&fact_id=9&nav=timeline",
  );
  assert.equal(
    withJournalNav("#/journal/projects?id=entity:1", "overview"),
    "#/journal/projects?id=entity%3A1&nav=overview",
  );
  assert.equal(
    withJournalNav("#/journal/timeline?manage=1&section=transcript&date=2026-12-18", "conversations"),
    "#/journal/timeline?manage=1&section=transcript&date=2026-12-18&nav=conversations",
  );
  assert.equal(
    withJournalNav("#/journal/agents?agent=codex&kind=dialogue&topic=t1", "agents"),
    "#/journal/agents?agent=codex&kind=dialogue&topic=t1",
  );
  assert.equal(
    withJournalNav("#/journal/dialogues?agent=codex&topic=t1", "dialogues"),
    "#/journal/dialogues?agent=codex&topic=t1",
  );
  assert.equal(withJournalNav("#/console/agents", "timeline"), "#/console/agents");
});

test("journal back transitions handle single-level, multi-level, pagination, rename/merge and deep links", () => {
  const empty = { parentHash: null, backSteps: 0 };

  // Single-level drill-down from Timeline -> Dialogue
  const timeline = parseHash("#/journal/timeline?kind=dialogue");
  const dialogue = parseHash("#/journal/dialogues?agent=codex&topic=t1&nav=timeline");
  const b1 = classifyJournalTransition(timeline, dialogue, empty);
  assert.deepEqual(b1, { parentHash: "#/journal/timeline?kind=dialogue", backSteps: 1 });
  assert.deepEqual(resolveJournalBackTarget({ ...dialogue, back: b1 }), { mode: "history" });

  // Multi-level drill-down: Timeline -> Agent -> Topic -> Fact
  const agentView = parseHash("#/journal/agents?agent=codex&nav=timeline");
  const bAgent = classifyJournalTransition(timeline, agentView, empty);
  assert.deepEqual(bAgent, { parentHash: "#/journal/timeline?kind=dialogue", backSteps: 1 });

  const topicView = parseHash("#/journal/agents?agent=codex&kind=dialogue&topic=t1&nav=timeline");
  const bTopic = classifyJournalTransition(agentView, topicView, bAgent);
  assert.deepEqual(bTopic, { parentHash: "#/journal/agents?agent=codex&nav=timeline", backSteps: 1 });

  const factView = parseHash("#/journal/context?tab=facts&fact_id=9&nav=timeline");
  const bFact = classifyJournalTransition(topicView, factView, bTopic);
  assert.deepEqual(bFact, {
    parentHash: "#/journal/agents?agent=codex&kind=dialogue&topic=t1&nav=timeline",
    backSteps: 1,
  });

  // Same-detail pagination inside project preserves parentHash and increments backSteps
  const projP0 = parseHash("#/journal/projects?id=entity:1&nav=timeline");
  const bProj0 = classifyJournalTransition(timeline, projP0, empty);
  const projP1 = parseHash("#/journal/projects?id=entity:1&nav=timeline&page=1");
  const bProj1 = classifyJournalTransition(projP0, projP1, bProj0);
  assert.deepEqual(bProj1, { parentHash: "#/journal/timeline?kind=dialogue", backSteps: 2 });
  assert.deepEqual(resolveJournalBackTarget({ ...projP1, back: bProj1 }), {
    mode: "navigate",
    hash: "#/journal/timeline?kind=dialogue",
  });

  // Project merge/rename inherits parentHash with backSteps: 0
  const projRenamed = parseHash("#/journal/projects?id=entity:2&nav=timeline");
  const bRenamed = classifyJournalTransition(projP1, projRenamed, bProj1);
  assert.deepEqual(bRenamed, { parentHash: "#/journal/timeline?kind=dialogue", backSteps: 0 });
  assert.deepEqual(resolveJournalBackTarget({ ...projRenamed, back: bRenamed }), {
    mode: "navigate",
    hash: "#/journal/timeline?kind=dialogue",
  });

  // Stepping up from topic to parent agent via breadcrumb does not point back down to the topic
  const bUpToAgent = classifyJournalTransition(topicView, agentView, bTopic);
  assert.deepEqual(bUpToAgent, empty);
  assert.deepEqual(resolveJournalBackTarget({ ...agentView, back: bUpToAgent }), {
    mode: "navigate",
    hash: "#/journal/timeline",
  });

  // Deep link opened in new tab falls back to externalNav root
  assert.deepEqual(resolveJournalBackTarget(parseHash("#/journal/projects?id=entity:1&nav=timeline")), {
    mode: "navigate",
    hash: "#/journal/timeline",
  });

  // Root sidebar click resets back chain
  assert.deepEqual(classifyJournalTransition(factView, parseHash("#/journal/agents"), bFact), empty);
});
