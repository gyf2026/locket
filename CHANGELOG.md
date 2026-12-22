# Changelog

All notable changes to Locket are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [1.7.67] - 2026-12-22

- Upgraded the Journal and Console visual system across Light and Dark modes: unified surface/color tokens with `oklab` mixing, clearer button and input boundary contrast, clickable overview metric cards with semantic color dots, refreshed status strips and Console settings rows, single-layer timeline filter chips inside an elevated filter bar, sticky day-grouped timeline rails with type-colored accents, cleaner dialogue/project/insight card hierarchy, and hover-revealed secondary actions.
- Added inline OAuth MCP client credentials configuration inside **Console → Agents → Online → OAuth MCP (Gemini / Claude, etc.)** and renamed the token-based cloud MCP preset to **Other MCP (Token)** (`其他 MCP（令牌）`).
- Backend and bundled console release. Locket Desktop stays at 1.7.66.

## [1.7.66] - 2026-12-22

- Unblocked `LLMTaskQueue.wait()` immediately on shutdown when a background worker thread is stalled on an in-flight LLM request.
- Added bounded shutdown timeouts in `_shutdown()` so online updates and restarts can finish cleanly even when a background task, audio pipeline, or store call hangs.
- Fixed Locket Desktop keeping **Check backend update** disabled after a backend restart timeout or failed update check; stale apply state is now cleared and backend update status auto-refreshes once reconnected.
- Combined backend and Locket Desktop release.

## [1.7.65] - 2026-12-22

- Added built-in MCP OAuth 2.1 authorization server and RFC 9728 protected resource metadata (`/.well-known/oauth-protected-resource/mcp`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, `/oauth/register`, `/oauth/authorize`, `/oauth/token`, `/oauth/revoke`) so remote OAuth-only MCP clients such as Gemini Web and Claude Web can connect while keeping static Bearer tokens on `/mcp` fully compatible.
- Scoped OAuth access tokens (`lko_...`) strictly to `/mcp` (rejected by `/api/admin/*`, `/api/skill/*`, and `/api/recordings`), stored only SHA-256 hashes (schema v38), enforced PKCE `S256` on dynamic/public clients, rotated refresh tokens with a 60-second grace window, and revoked linked OAuth tokens on code replay or underlying connection revoke/rotate/pause.
- Added an OAuth 2.1 section in **Console → Agents → Online** with the public HTTPS `/mcp` URL and a collapsible **OAuth MCP Clients** management panel for creating/deleting pre-registered client credentials.
- Enabled non-bounded `admin` management agents and deployment agents to manage OAuth clients (`created_by`-scoped for non-owner managers) via REST (`/api/admin/oauth/clients*`), MCP tools (`list_oauth_clients`, `create_oauth_client`, `delete_oauth_client`), and CLI (`locket oauth add/list/delete --json`).
- Backend and bundled console release. Locket Desktop stays at 1.7.64.

## [1.7.64] - 2026-12-22

- Start with a goal in the console and try shared tasks without a model. The new preset is opt-in.
- Locket Desktop provides server installation, voice capture and updates. Existing recorder filenames and data locations remain compatible.
- Simplify the English and Chinese installation guides and retire superseded console reviews.

## [1.7.63] - 2026-12-22

- Improved speaker continuity across recordings and handling of brief replies in multi-speaker conversations. Punctuation no longer creates speaker identities.
- Added WAV downloads from recording summary cards and transcript panels. Authorized management agents can retrieve the same file through the authenticated conversation audio endpoint. Incomplete or expired recordings cannot be exported.
- Backend and bundled console release. Desktop recorder stays at 1.7.59.

## [1.7.62] - 2026-12-22

- Moved the **Copy setup prompt** (+ language toggle) and **Copy token separately / Show token** controls directly below **Include token** across all Agent setup guides.
- Reclassified cloud Agent setup options into **Muse** (`muse`, MCP), **Today** (`today`, MCP), **Other MCP-capable agent** (`other`, MCP), and **Other Skill-only agent** (`skill-agent`, Skill) while keeping legacy `xiaodou` (routed to Skill-only) and `doubao-work` (MCP) compatible.
- Added `skills/locket-http/SKILL.md` and `GET /skills/{skill_name}/SKILL.md` serving, with distinct ZH/EN Skill setup prompts for token-omitted vs. token-included flows (including instance & repository Skill URLs, risk confirmation/warning, and step-by-step operations).
- Added the stateless HTTPS+JSON Skill compatibility API (`/api/skill/tools`, `/api/skill/permissions`, `/api/skill/tools/{tool_name}`, `/api/skill/call`) reusing the MCP tool registry, Bearer-only auth, permissions, audit logging, `_locket_update`, and `_locket_health` without interfering with `/mcp`.
- Backend and bundled console release. Desktop recorder stays at 1.7.59.

## [1.7.61] - 2026-12-22

- Split simultaneous multi-device recordings into separate scene cards with accurate per-device source attribution.
- Added `LLMTaskQueue` (up to 3 concurrent LLM jobs, FIFO queuing, cooperative pause/resume/cancel) with live queue management in **Organize progress**.

## [1.7.60] - 2026-12-21

- **Breaking change**. Removed stock Xiaozhi activation codes, WebSocket conversations and device playback. The Locket ESP32 recorder still supports HTTP uploads. The flashing guide now includes an agent prompt and board-specific source examples.
- Added single-use pairing links for custom recording clients. Redeem within ten minutes and keep the upload token on the client.
- Paired phone and desktop browsers can reopen `/record` from a bookmark or return QR code. Forget the pairing locally or revoke access from the device list.
- Recording organization and journal UI: split simultaneous multi-source recordings into separate scene cards (`sources` and `merge_previous`), reorganized **Organize progress** into 3 action cards with `scope`-aware organize triggers, and flattened recording card actions (**Smart correct**, single-card **Reorganize**, **Delete**).
- Added bilingual AI Agent deployment guides (`docs/AGENT_DEPLOY.md`, `docs/AGENT_DEPLOY.zh-CN.md`) covering a recommended 3-stage flow, local `/api/admin/*` hot-configuration reference, and synced EN/ZH README, docs, and `skills/locket/SKILL.md`.
- Updated MCP turn reporting limits: raised the recommended `turn.reply` limit to 500 characters (no structured compression needed up to 500 chars), accepted 501–1000 characters for `turn.user` (`source="original"`) and `turn.reply` with soft warnings (`turn_user_over_500` / `turn_reply_over_500`), and rejected values over 1000 characters.
- Backend and bundled console release. Desktop recorder stays at 1.7.59.

## [1.7.59] - 2026-12-21

- Reopen model settings from completed setup steps and go directly from Q&A to model configuration.
- Check model configuration separately for extraction, summaries and Q&A in the console, management API and MCP. Added a two-assistant to-do walkthrough and setup guidance for installations without a backend LLM.
- Ship the desktop recorder repository update prepared for 1.7.58.

## [1.7.58] - Unpublished

- Combined release aligning the desktop recorder (previously 1.7.38) with the backend; the recorder now checks updates and releases at `gyf2026/locket-memory`. No backend behavior changes beyond the version.

## [1.7.57] - 2026-12-21

- Added MCP todo tools (create, update, complete) with project-bounded token checks, `journal_hidden` handling and permission scopes; documented in the API contract.
- Renamed the GitHub repository to `locket-memory` (brand unchanged, now "Locket Memory"). Installers, online update checks, rule updates, web UI links and docs point to `gyf2026/locket-memory`; old URLs keep redirecting.

## [1.7.56] - 2026-12-21

- Added self-evolving speaker and relationship inference: expanded vocabulary with confirmed people, aliases, and projects; enabled 2-char Mandarin fuzzy phonetic matching strictly for person terms with up to 3 homophone candidates; injected 3-way person reference cards (`[人工确认]` vs `[自动推断]`); applied high-confidence `speaker_inferences` (including diarization `speaker:<N>` labels) without overriding confirmed/enrolled anchors; allowed auto-populated person notes (`note_origin="auto"`) without overwriting user notes; promoted recurring auto-corrections after 2 independent occurrences; and suppressed rejected/undone pairs via `rejected_glossary`.
- Queued clean single-speaker audio for high-confidence inferred anonymous speakers into `pending_voiceprints` (never auto-enrolling `voice_samples`), skipping sources already at the per-person sample cap, and surfaced pending voiceprint confirmation and audio preview (including non-device sources like `mic`) in Pending Review and Overview/sidebar counts.
- Streamlined Pending Review by excluding plain unconfirmed person notes and replaced the `项目` badge on voice-sourced items not linked to an Agent-reported project with their scene badge (falling back to `录音记忆`).
- Moved recording device sources after the scene badge in Overview, MemoryCard, Timeline, and Transcript Review headings using shared device-source badge colors matching Device Management (prioritizing desktop/mic as `local`).

## [1.7.55] - 2026-12-21

- Included active people's relationship notes (`attrs.note`) in daily profile generation and triggered profile refresh when notes change.
- Kept annotated people in the organizer's known-entities block even when there are more than 50 active projects.
- Enabled relationship-note matching in `resolve_entity`, `list_entities`, and `query_facts` keyword search for non-bounded callers.

## [1.7.54] - 2026-12-21

- Added cross-layer propagation for corrections and person updates while keeping raw transcripts/reports immutable and protecting human-edited records by default.
- Preserved old person names as confirmed aliases on rename/merge and synced voice samples, speaker labels, participants, tags, bound facts, related summaries (including polished transcripts), and active insights with compact batch undo support.
- Added term propagation preview/apply/undo APIs and inline UI (`PropagationBar`) across people, memory inspector, transcript review, and context views, plus person note editing and debounced background calibration for recent unedited records.
- Added active-insight dirty debouncing, safe JSON guards, and `sensitive:edit` scope enforcement for propagation updates.

## [1.7.53] - 2026-12-21

- Clarified recording organization controls and moved the recording organization settings entry next to voice transcription.
- Made organization interval, quiet settling time, and candidate segment gap editable with immediate runtime updates.
- Let organization prompts use source-aware semantic topic and chapter splitting while preserving multi-source provenance.

## [1.7.52] - 2026-12-21

- Hardened incremental Agent backfill by distinguishing the Locket-received session list from the client session index.
- Extended `list_agent_conversations` to compare a supplied client index and blocked history-backfill acknowledgement without `session_index_complete=true`.
- Refreshed console organization settings, bilingual labels, and generated web assets.

## [1.7.51] - 2026-12-21

- Moved ESP32 offline recording cache settings into Console device management.
- Kept HTTP recording devices connected while recent configuration contact is present, even when no new audio has arrived, and added clearer semantic status colors for healthy and problematic device states.


## [1.7.41] - 2026-12-20

- Repaired current-schema databases that were missing the upload transcription queue table, preventing backend startup failures after upgrade.

## [1.7.40] - 2026-12-20

- Improved speaker labeling by embedding up to 20 seconds of non-overlapping audio per diarized speaker, while retaining the original diarization intervals for word attribution.
- Added a source-specific speaker threshold for Xiaozhi devices (`0.55`) while preserving the global threshold for other sources.
- Voice-only monologues and one-way voice input remain summaries or notes and no longer create to-dos or commitments without evidence of another participant.

## [1.7.39] - 2026-12-20

- Added a scene-aware getting-started checklist (`SetupChecklist`, `setupModel.ts`, replacing the retired `OnboardingCard`) shown on both Journal Overview and Console Overview, plus a global single-line priority status alert bar (`StatusAlertBar`) beneath the top bar with 6-hour snooze support and console-mode banner deduplication.
- Polished the top bar and memory visibility controls: stronger active indicator for Ask Locket, unified `⌘K` / `Ctrl+K` Search trigger across Journal and Console, separated transcription service status from per-source last-audio timestamps in the listening popover, compact Hidden Memories button on narrow viewports with empty-state guidance, and extended undo toast duration (5s).
- Improved Journal navigation and workflows: sidebar hover descriptions, pending review count badge, clickable pending organize status linking to Organize Progress, clarifying subtitles and search placeholders separating Recording Sources and Voice Transcripts, Agent Sources sync/receipt badges with direct remediation links, project name caching to prevent detail title flicker, and `?project=` review filtering with fixed conflict link navigation (clearing `?nav=projects`).
- Streamlined Organize Settings and review/value surfaces: combined the three organizing rule editors into `KeepAlive` tabs (preserving unsaved drafts), demoted "Disable the Language Model" to a secondary `danger-ghost` action, added cross-links between Journal Organize Settings and Console Organize Model settings, added a 4-metric 24-hour value strip on Journal Overview (preserving the 4-card masonry board), added confirmation before model auto-decision in Needs Review, added People empty-state voiceprint guidance, and added 5-second delayed-commit undo for dismissing proactive insights.
- Refined Console Overview and System & Data views: pill badge for the managed server indicator, improved Features heading spacing, yellow "unverified" badge with direct "Verify now" CTA for remote access, compact single-line healthy state for Pending Items, moved Environment Check (`doctor`) to the top of System Maintenance, and clarified backup listing metadata and retention counting rules, with matching bilingual (`zh`/`en`) dictionary entries.

## [1.7.38] - 2026-12-20

- Added configurable LLM fallback endpoints and token budgets (`llm.fallback`, `routes.<task>.fallback`, `context_window`, `output_tokens`), console fallback management (`FallbackConfigSection`), and batch failed-material retry (`POST /api/admin/context/retry_failed` with chunked `ids` support and automatic organizer unpause).
- Added dynamic model context/output limit detection from `/models` metadata and local Ollama `/api/show`, middle-content trimming when failing over to smaller fallback windows, structured dual-leg `LLMError` retry/circuit-breaker matching, single fallback retry on non-JSON replies, `<think>`-tolerant `parse_json_object`, leading-whitespace stream buffering, bounded LLM response reads, client `close()` cleanup, and same-origin API key isolation for custom endpoint probes.
- Hardened storage, search, and lifecycle reliability: nested `Store._tx()` savepoints, unified `sqlite3`/`sqlcipher3` error handling and clean WAL flush before encryption, early `busy_timeout=5000`, DDL skip on current schema version, 11 secondary performance indexes, non-blocking WAL backups/exports, lock-free cached vector ranking, SQL-filtered `ctx_fact_search` keyword lookup, `ctx_fact_privacy` exclusion in organizer/review prompts, `full` rebuild self-FK and `organized_at` fixes, `diarizer` idle release, `input_audit` retention pruning, and safer shutdown ordering.
- Improved desktop, installers, and frontend stability: switched POSIX desktop self-updater scripts to positional arguments and Windows portable copies to `-LiteralPath`; capped `desktop/src/queue.cjs` rejected clips (`50`) with `.tmp` cleanup and non-hardlink fallback; added UTF-8 `chcp 65001` `locket.cmd` generation for non-ASCII Windows paths, HTTPS mirror validation, optional `LOCKET_SHA256` support, and `fullUpdateRequired` handling in `install-recorder.sh`; bound `docker-compose.yml` to `127.0.0.1:8765:8765` by default; synced frontend fallback drafts with saved payloads, fixed `SystemView` SSE polling restarts, handled CRLF SSE frames in `apiPostStream`, reset `JournalTimeline` offset on refresh, and lazy-loaded the English dictionary (`zh_en`) to shrink the initial entry chunk to ~25 kB.

## [1.7.37] - 2026-12-20

- Merged the Console Agent Access card client label, route badge, sync receipt badge, and action buttons into a single header row (`AgentsView.tsx`), fixed duplicate client labels after renaming a connection (suppressing matching labels and moving the internal `tok.name` into Sync details as "Connection ID" / `接入标识`), and opened the Add Connection picker directly at the top of the Connections card right under the button instead of at the bottom of the list.

## [1.7.36] - 2026-12-19

- Moved Timeline project badges to the far left of card headers (`AgentDialogueCard`, `CollectionHeading`), collapsed same-turn progress inside `kind=project`, replaced generic "Agent record" labels with semantic `fact_type` badges (`Progress` / `Decision` / `Blocker` / `Goal` / `Next step` / `To-do` / `Summary`), removed the redundant `Agent 上报` filter chip (retaining legacy `?kind=agent` compatibility), and eliminated duplicate badges on legacy `MemoryCard` and agent-material rows.
- Ensured conversations inside project workspaces—including discussions without code or feature changes—stay grouped under their project: updated `mcp_rules.json` and the MCP `report` tool description to require `device_id` + `workspace_path` (plus `entity_id` when known), added `FACT_PROJECTS_CTE` in `journal_browse.py` to inherit `ctx_material_projects` and same-session project links, and extended `journal_projects.py` (`_MATERIAL_PROJECT_FACTS` and `_MATERIAL_PROJECT_DIALOGUES`, restricted to unbounded tokens and honoring sensitivity isolation) so pure discussions and unconfirmed (`proposed`) discussion turns remain visible in project detail.
- Updated Console Agent Access (`AgentsView.tsx`, `Button.tsx`, `index.css`) with vivid semantic colors for routes (`local` green, remote `cloud` blue), sync receipt status (`ok` / `warn` / `accent`), and permissions (`read/write` green, `write-only` blue, `read-only` purple, `delete:own` amber), plus a formal `.lk-btn-accent` variant for the initial-sync check button and valid muted text variables.
- Polished Journal UX from multi-page inspection: added daily batch keywords (`每日跑批`, `跑批`, `无人值守`) to scheduled task detection, stripped cited internal ref IDs (`F*`/`M*`/`S*`) from proactive insights without touching common tech tokens (`M3`, `S3`, `F12`, `S24`), removed duplicate agent evidence expanders in Needs Review, spaced the Overview welcome date, deduplicated substring client labels in Project Overview, tightened punctuation-aware project card heading truncation (preserving version numbers and timestamps), and removed the redundant "View project" button on project list cards.

## [1.7.35] - 2026-12-19

- Moved mutable MCP initialization, session policy, milestone sync, work sync, and scheduled-task instruction templates into `mcp_rules.json` (`mcp_init`, `session_policy`, `turn_sync`, `work_sync`, `schedule_sync`, `schedule_action`; `schema: 1` with backward-compatible optional-key defaults) and live-updated MCP server `instructions` on `notify_changed()`, eliminating the need for backend releases when tuning MCP sync/policy guidance.
- Tuned default MCP sync guidance (`INSTRUCTIONS_VERSION = 7`) to balance timeliness and token usage: report proactively only at key milestones (skipping small talk, read-only exploration, and intermediate retries), skip redundant routine session-start `get_my_permissions` calls in favor of `_locket_update`, and prefer fast, low-cost models (`flash`/`mini`) for scheduled catch-ups.
- Added independent cloud rule update checking (`mcp`, `context`, `memory` repository base rules, ignoring user custom overrides) alongside the existing periodic and manual release check (`UpdateManager.rules_update`, `mirror`/`repo` support), plus owner-only one-click non-restarting sync (`POST /api/admin/update/rules`, TopBar indicator, and Console System maintenance UI).
- Updated proactive insights ("Worth your attention") to run every 2 hours instead of 3 hours, strictly skipping when no new or updated content exists (including when older items merely expire out of the sliding window). Kept MCP `get_insights` access to `proactive_advice` and added `submit_insight` (protected from periodic refresh sweeps and respecting dismissed/suppressed items), with explicit `advisory_only` / `advisory_notice` stating that suggestions are for reference only and do not represent the user's true intent or authorization.

## [1.7.34] - 2026-12-19

- Extended `GET /api/admin/journal/projects/detail` (`journal_projects.py`, `admin_api.py`) to return per-item `session_id` and resolved `session_title` (filtering out synthetic `title:<hash>` IDs), project-wide `overview.session_count` and `sessions` summaries (grouped by agent + session ID plus a standalone records bucket), and optional `session` / `agent` query filtering (including `__standalone__`). MCP read tools are unaffected.
- Added multi-session dual view to the Journal project detail page (`JournalProjects.tsx`, `projectSessions.ts`, `journal_dict.ts`): a `Timeline` / `By session` `SegmentedControl`, clickable lightweight session pills and a session filter dropdown in Timeline view, collapsible `<details>` session cards (latest session expanded by default, expand/collapse all, summary previews, on-demand full-session loading, and jump links to timeline filtering or full conversation), and matching bilingual labels.

## [1.7.33] - 2026-12-19

- Upgraded the Journal project detail view: flattened inline evidence metadata without repeating the already-shown conversation turn, hid self-referencing project badges and trailing machine suffixes, replaced "Latest Agent reports" with a Project Overview aligned to `occurred_at` while deprioritizing routine keepalive probes and deduplicating synonymous Agent/client badges, removed redundant `Project` badges and repeated Agent card titles in favor of concise progress headings, aligned multi-line `Me` / `Agent` turn rows, removed timeline rail dots with tighter spacing and a spaced Chinese date label, added a desktop sticky header with rename/merge/handoff actions, and added inline keyword/source filtering.
- Synchronized to-do completion between Overview and Timeline: `GET /api/admin/journal/timeline?kind=todo` now includes `fact_state`, hides `done` and `current_items.projection`-superseded to-dos by default with an "Include done" toggle, and refreshes automatically via `locket:task-changed`. During material organization (`context/organizer.py`), open to-dos in the same project/session (or unscoped general to-dos for projectless materials) are supplied to the LLM so completed items can be auto-resolved via `resolves_fact_ids` while protecting newer items, permissions, and human reopens.
- Added the "Scheduled tasks" category across Journal navigation (`#/journal/scheduled`), timeline filters (`kind=scheduled`), and `agent_index`: groups scheduled runs (including `turn.trigger="scheduled"` and scheduled sync/probe reports) by normalized task name with `run_count`, falls back to turn content for skipped probes so cards never stay stuck in `pending`, separates scheduled tasks from ordinary dialogues and `dialogue_candidates`, and routes timeline scheduled-task cards to `#/journal/scheduled`.

## [1.7.32] - 2026-12-19

- Redesigned Overview "Worth your attention" proactive insights (`proactive_insights.py`) as an independent 3-hour holistic cross-source analysis combining user profile, recent open to-dos, active project progress, and voice transcripts/summaries into `proactive_advice` items with category tags, collapsible evidence previews, manual refresh (`POST /api/admin/insights/refresh`), and helpful/dismiss actions. Never triggered by material organization.
- Replaced read-only task routing in Console with editable per-module model routing (`POST /api/admin/routes`, `/routes/models`, `/routes/test`) covering `insights`, `organize`, `summary`, `ask`, and `dimensions` with default, same-endpoint model override, and custom endpoint modes plus hot-swap.
- Reduced Needs Review noise and clarified review UX: broadened routine scheduled keepalive probe skipping, stopped automatic `conflict_of` on sequential `progress`/`event`/`note`/`next` facts and newer automatic stateful updates, relaxed direct-evidence `todo`/`commitment`/`appointment` auto-publish threshold to `0.8`, added `review_reason` and side-by-side `conflict_target` comparison, and added LLM batch triage (`POST /api/admin/context/review/auto_decide`) preserving sensitive items and human-edited conflicts.
- Upgraded multi-speaker diarization with `sherpa-onnx` `OfflineSpeakerDiarization` (falling back to 1.5s sliding windows when unavailable), added selectable speaker embedding presets (`CAM++`, `ERes2NetV2`, `WeSpeaker ResNet34-LM`), added optional local ASR models (`paraformer-zh-int8`, `funasr-nano-int8`, `fire-red-asr-large-zh-en-int8`) with host hardware readiness hints and CUDA/CPU fallback, and corrected cross-device voiceprint wording.

## [1.7.31] - 2026-12-19

- Structured project reports matched to a single project now form proposed facts directly, returning project ID receipts, supporting workspace device+path matching, and surfacing ID-change hints when projects are merged or split.
- Material organization fetches up to 30 candidates per round and batches by scope, source, session, project, and model window. Consecutive connection failures or HTTP 408/502/503/504 responses pause material extraction with 1/5/15/30-minute probe backoff, surfaced via `materials_paused` in Journal Overview and Organize Progress.
- Added daily project review (`project_review.py`, after 03:00 local time) to merge duplicate projects or split independent deliverables while keeping branches and worktrees under the same project ID, respecting user edits, and excluding private or project-scoped projects.
- Default `preserve_user` rebuild keeps existing facts and recording summaries visible until replacements are saved; `full` rebuild continues to back up and clear before rebuilding cleanly from raw materials.

## [1.7.30] - 2026-12-19

- Organization Progress (`#/journal/organize`) now provides three explicit actions: "Organize new materials now", "Rebuild memory store (keep manual edits & confirmations)" (requires confirmation), and "Full rebuild (re-extract cleanly from raw materials)" (danger confirmation).
- Both rebuild modes (`POST /api/admin/organize/history` with `mode="preserve_user"` or `"full"`) create an automatic SQLite safety backup first, clear stale auto-organized facts/entities/review queues/auto-summaries cleanly, and regenerate from raw materials.
- In `preserve_user` mode, manually edited, confirmed, or rejected facts/summaries and non-person markings (`not_person`) are preserved and passed to the organization LLM so it can decide on its own whether to keep them unchanged or fuse non-conflicting supplementary details while deferring to user edits on conflicts.
- Added admin MCP tool `rebuild_memory(mode, confirm=True)` requiring explicit user consent before clearing and rebuilding organized memory.

## [1.7.29] - 2026-12-18

- Journal Highlights cards now pack adaptively across responsive columns without forcing Recent Activity full-width when Insights is empty.
- Timeline Project filter shows only active project records and project dialogues with clickable project badges; Dialogue filters and views exclude project-linked dialogues (`exclude_projects=1` on `/api/admin/journal/agents`); project and Agent detail pages place the back button in the top-left.
- Clicking View Evidence & History expands the original conversation (`Me / Agent`) inline with secondary metadata, structured hints, edit history, and context link tucked under a "More" disclosure.
- People view clusters records per person with inline edit, alias, merge, and remove-misidentified-person controls (`POST /api/admin/context/person/delete`, preventing future person re-classification).
- Routine grounded facts auto-confirm during organization; Review focuses on high-impact items (conflicts, sensitive facts, uncertain people or commitments, project merges, and critical transcript edits), and project cards only show actionable conflict review badges.

## [1.7.28] - 2026-12-18

- MCP `recall` now searches indexed user inputs in default mode and adds `mode="user_inputs"` to page through chronological user inputs and Agent replies with `alignment_guidance` for one-time requirement confirmation.
- Requirements reconcile by explicit expression time during organization without manual per-item web review. Top-level project scope passes into background organization, and the built-in AI assistant exposes `recall`.
- Desktop Journal (1024px and wider) adds the squirrel companion, forest and studio backdrops, welcome banner, module transitions, to-do completion animation with undo, and top-right quick note and search controls while preserving the mobile layout and reduced-motion settings.

## [1.7.27] - 2026-12-18

- Journal now shows project progress alongside Agent conversations without a spurious parse error. Progress that repeats the reply summary is omitted.

## [1.7.26] - 2026-12-18

- Journal and Console now load views on demand. If a script or stylesheet fails to load after an update, the page offers a refresh.
- The command palette keeps the selected action when search previews arrive. Pressing Enter with a query defaults to global search in Journal.
- General settings preserve drafts across refreshes and lock the fields while saving. Journal queues hide and restore actions to keep the list in sync.
- Updated navigation, dialogs, recording level meters and error messages across the web interface.

## [1.7.25] - 2026-12-18

- Journal Highlights now places to-dos, project progress, insights and recent activity in separate cards. New cards fill the shorter column as content changes and stack in one column on narrow screens.
- Updated card colors, headings, list spacing and action controls for light and dark themes.

## [1.7.24] - 2026-12-18

- New voice samples trigger a background check of anonymous turns with retained audio. Matching turns refresh linked summaries without overwriting confirmed identities or regenerating manually edited summaries.
- Local spelling corrections can carry between a summary and its linked transcript reading. The original transcript is preserved. Ambiguous changes and changes to dates, amounts or commitments are not copied automatically.

## [1.7.23] - 2026-12-18

- Ask a focused question with the MCP `recall` tool and follow evidence IDs to verify results. Authorized readers can also see matching conversation summaries.
- Apply project and access filters before ranking facts. Page through keyword matches and histories beyond 500 records.
- Support quoted phrases, Chinese and English search terms, intent ranking and batched vector comparisons.
- Retain source-backed technical keywords during organization and guide agents on when to check history or retry a search.

## [1.7.22] - 2026-12-18

- View pending materials, transcript sentences and memory refreshes. Start an incremental pass or queue historical reprocessing, preserving manual edits and ignored materials.
- Restore the selected rule section or the entire rule group from the repository.
- Apply explicit corrections within their original scope and distinguish routine retries from new progress.
- Expand project progress under the conversation that supplied its evidence in the timeline. Individual facts and source links remain available.

## [1.7.21] - 2026-12-18

- Protect archive previews, unsaved configuration, recording retention and deadlines against unintended writes.
- Match speaker samples across devices on the same backend. New phone QR codes expire after ten minutes and work once.
- Read project and conversation turns, open corrected transcripts from recording summaries, and search original materials alongside facts and transcripts.
- Page through actionable reminders and reconcile related facts by occurrence time. Group compatible short reports into one extraction request with separate evidence checks.
- Distinguish failed checks from empty results and send speech tests to a selected playback device.

## [1.7.20] - 2026-12-17

- Component switches show whether each feature is enabled and which features the selected scenarios recommend. Turning off transcription asks for confirmation when it would also disable audio inputs.

## [1.7.19] - 2026-12-17

- Owners can check the MCP guidance version and update it at the top of **Agents**. The material rules editor now focuses on organizing stored content.
- Ask agents to exclude archived and deleted sessions from initial and scheduled backfills, including summaries and cached copies. These exclusions do not block completion.

## [1.7.18] - 2026-12-17

- Report chat and task turns through MCP. With memory write access and no project restriction, original user messages up to 500 characters can be stored and sent to the configured organizer. Longer messages use structured summaries. Agent replies are summarized in up to 200 characters.
- Mark compressed or session-only history, deduplicate retries by session and message ID, and support incremental turn and scheduled reporting for memory-only connections.

## [1.7.17] - 2026-12-17

- Choose whether saved organization rules apply only to future runs or also reprocess history in batches. Manually edited summaries and ignored materials are preserved.
- Filter journal reminders and project insights to reduce noise from session-only updates.

## [1.7.16] - 2026-12-17

- Guide users through trusting and enabling Locket in WorkBuddy and other MCP clients. Local setup now offers manual configuration if the client cannot load the settings.
- Owners can change an Agent’s display name without changing its MCP identity, token, permissions or sync instructions. The server upgrades its database to schema 37.
- Prevent duplicate custom names across active Agents and recording clients. Deleted names can be reused. Memory organization tracks source IDs and labels at ingestion, so identical summaries from separate recording inputs remain distinct.

## [1.7.15] - 2026-12-17

- Show connection settings and available sync options directly in the Agent setup form. Local setup also shows the configuration path and backup notice before writing. Permission defaults are unchanged.

## [1.7.14] - 2026-12-17

- Choose report-only, query-only, read/write or admin access in the console. New Agent connections default to reporting without queries. Audio upload is excluded from the presets.
- Use live MCP policy for onboarding and sync. Default prompts verify the connection identity and policy version without embedding a stale permission list or fixed backfill window.

## [1.7.13] - 2026-12-17

- Discover recorder and backend releases without consuming GitHub REST quota during routine checks. Backend-only releases advance a separate verified index.
- Pin recorder downloads to the selected version and checksum. A failed check no longer prompts a full reinstall.

## [1.7.12] - 2026-12-17

- Retry slow desktop shortcut probes and check whether the local port is free before starting the backend after a connection timeout.
- Detect local Locket installations even when stopped. The desktop recorder now offers installation, startup or shutdown based on local status and keeps remote connections separate.
- Check for an existing installation again before downloading. Include backend-only releases when selecting the latest official server package.
- Prefer the windowless Windows interpreter when restarting the backend after an update. Run update checks and dependency installation without opening a console window.

## [1.7.11] - 2026-12-17

- Show all models returned by the gateway in a scrollable list, even when the console has prefilled a model name. You can still enter a model ID manually.

## [1.7.10] - 2026-12-17

- Fix console navigation overlap, hide console login credentials from the Agent list and simplify setup with recommended defaults and expandable settings.
- Improve local MCP client detection and configuration on Windows and macOS. Provide client-specific remote setup prompts in Chinese and English. Keep tokens separate by default and confirm before including them.
- Show MCP connection, policy confirmation and sync receipts. Agents with reporting permission are asked to backfill authorized conversation summaries from the last 30 days by default, including ongoing project progress when permitted.

## [1.7.9] - 2026-12-17

- Keep the destination folder's inherited Windows permissions when updating or rolling back program files. On the first upgrade from older versions, check for private staging permissions left by an elevated updater.
- Check the console and recording pages and their linked assets before switching versions and again before confirming a successful restart on Windows, macOS and Linux.
- Restore a missing Locket console shortcut after a verified update on installer-managed Windows and macOS desktops. Keep existing shortcuts.

## [1.7.8] - 2026-12-17

- Fix background restarts after Windows server updates. The recorder can authorize itself after verifying the local server it manages. Revoked devices still need manual pairing.
- Selecting a scenario in Quick setup now installs dependencies and downloads recommended models automatically. Existing cloud settings and custom model paths are preserved.
- Transcription now requires voiceprint processing. Number unmatched speakers within a recording and keep the original text when timing is too uncertain to assign speakers.

## [1.7.7] - 2026-12-16

- Start with Quick setup in the console. Preview the components used or removed by selected scenarios before applying changes.
- Manage agents, terminals, network access and directory permissions from Features. Move desktop authorization links to Terminals → Add device, voiceprints to audio capture settings, and updates to Maintenance.
- Track Xiaozhi and ESP32 pairing, connection and audio reception separately. Confirm changes that could disconnect devices or discard recordings.
- Show the server identity to owners and distinguish the newest backup from the last automatic snapshot.

## [1.7.6] - 2026-12-16

- Generate a one-time desktop authorization link directly on the Public access page. Paste it into the existing Windows or Mac recorder within 10 minutes.
- Keep the admin token backup separate from recorder setup. Desktop links allow recording uploads by default, with optional console access.

## [1.7.5] - 2026-12-16

- Set the Windows recorder’s multi-size squirrel icon before showing the window. Verify the large window icon on startup and after restoring from the tray.
- Refresh existing recorder shortcuts while respecting shortcuts removed after the previous icon migration.

## [1.7.4] - 2026-12-16

- Prefer verified recorder code updates and offer the official script when the incremental update fails. Wait for PowerShell to load before quitting and retry temporary Windows file locks.
- Restore missing Windows recorder shortcuts, use a dedicated squirrel icon for the taskbar and switch saved connections to Electron’s asynchronous encryption API.
- Run the Windows server in the background after installation. Start and stop the local server from the recorder with confirmation and owner authorization for shutdown.

## [1.7.3] - 2026-12-16

- Install only the core on Windows and configure features from the console. Respect saved microphone and network settings when the recorder starts a local server.
- Open the console with the Locket desktop shortcut on Windows and macOS. Close the recorder window to keep recording and uploading from the tray or menu bar. Choose Quit to exit.
- Share the Windows taskbar identity with installed shortcuts and verify the embedded squirrel icon. Uninstall the Windows recorder and server separately while retaining data.
- Check for occupied ports before replacing a running Windows installation and request a clean recorder exit during terminal updates.

## [1.7.1] - 2026-12-16

- Update the Windows and macOS recorder with the shared squirrel icon and current installer scripts using a full client package.
- Add a confirmed [clean reinstall](docs/REINSTALL-1.7.1.md) for recorder-managed local servers older than 1.7.0. Verify the release and running replacement before removing old data. Preserve external folders and the desktop upload queue.

## [1.7.0] - 2026-12-16

- **Reconfiguration required for v1.6.4.** Follow the [fresh installation steps](docs/REINSTALL-1.7.0.md) to retain the old installation separately.
- Include current managed images in manual, scheduled and pre-update snapshots. Validate images before publishing a backup and on restore.
- Verify the running version and update operation after restarting. Distinguish Skill updates from organizer rules and MCP guidance in the redesigned console.

- Add an explicit manager preset and a separate HTTPS administration skill. Check alerts, retry individual failed materials and verify settings changes across REST and MCP.
- Guard native POSIX update restarts. Restore program files after failed startup only when the live schema, database check, operation and installed files match.

- Group tagged project requirements, failed attempts and verification records in handoffs. Page through requirements and resolve revisions by owner-verified time and condition.
- Show project failure reminders and search authorized image descriptions, notes and OCR text. Database schema 36 stores requirement reviews.
- Apply the insights switch across HTTP and stdio, including existing connections.

## [1.6.4] - 2026-12-14

- Report insufficient server disk space during recorder health checks and uploads. Keep recordings queued locally and resume delivery when storage recovers.
- Distinguish upload failures from connectivity on desktop, including failed saves reported by older servers. Preserve SQLite errors and roll back failed commits safely.

## [1.6.3] - 2026-12-14

- Show one task per recording on the overview. Keep independent actions in the full list and move unmatched legacy automatic copies to Other records.
- Use confirmed speakers and corrected transcript readings when organizing recordings and correcting memories. Refresh unedited summaries after transcript edits.
- Avoid assigning near-tied voice matches to an enrolled person and preserve short speaker turns.

## [1.6.2] - 2026-12-14

- Mark tasks done directly from the journal overview or task list and reopen them from Completed. Show concise titles, sources and due dates.
- Separate personal tasks from other people's commitments. Reduce speculative tasks during organization and let users move misclassified entries from Other records back to the active list.

## [1.6.1] - 2026-12-14

- Add MCP management tools for live settings, organization rules, individual failed materials, legacy memory revisions, commitments and versioned access changes for ordinary Agents. Keep credential rotation and revocation limited to the creator or owner. Report when a configuration change requires a running HTTP service.

## [1.6.0] - 2026-12-14

- Delegate one-time baseline sync, fact review, project management, device management and system inspection independently. Restrict project access and individual facts, pause or expire credentials, and review MCP activity and grant changes in the console.
- Refresh MCP policy on existing connections and enforce current grants on every call. Limit ordinary status responses, omit unpartitioned data for restricted clients and preserve existing credentials during migration.
- Review failed materials inline on the overview. Dismiss individual failures without deleting the source or retrying them, and restore reminders in organization settings. Bulk and automatic retries skip dismissed items.

## [1.5.16] - 2026-12-13

- Apply confident local transcription fixes to the reading only, preserve the original, and keep uncertain cosmetic edits out of the review queue. Archive identifiable older cosmetic suggestions without treating them as human feedback.
- Replace the global review dismissal endpoint with a versioned selection on the current page. Batch actions are limited to transcript corrections, ordinary notes and events.
- Keep rejected phone uploads in the pairing's bounded local cache for WAV export, retry or deletion. Preserve explicit microphone and device reception pauses across restarts.
- Show failed material counts on the overview, support individual retries, and retry transient connection or gateway errors up to three times.

## [1.5.15] - 2026-12-12

- Reuse project IDs, confirmed aliases, and full repository addresses when organizing Agent reports. Reconcile existing project duplicates backed by an unambiguous work-project identity or repository, and leave name-only similarities for review.
- Drag a project onto another in the journal to preview the latest reports from each Agent client and confirm the merge. Existing history and subsequent reports use the retained project.
- Rename a project from its details page. Retain previous names as aliases and keep the linked Agent clients and reports under the new name.

## [1.5.14] - 2026-12-12

- Preserve the projects explicitly identified in structured Agent reports so confirmed progress appears in the journal overview.
- Restore missing project links on existing reports when the saved evidence identifies the original report item, preserving each fact's review state.
- Use the project's display name in the overview so renamed projects can share a single entry with their newer progress.

## [1.5.13] - 2026-12-12

- Restrict transcript correction proposals to key proper nouns (people, projects, products, places, organizations, terminology) instead of prompting for ordinary typos, homophones, or colloquial wording.
- Add a one-click "Ignore all" button on the Review page (`POST /api/admin/context/review/reject_all`) to dismiss all pending transcript, project-merge, and record suggestions at once.
- Lower the minimum recording voiceprint enrollment duration from 10s to 8s so single 10s ESP32 uploads can enroll, and add an adaptive RMS fallback so quieter ESP32 recordings are no longer falsely rejected as under 2 seconds.

## [1.5.12] - 2026-12-12

- Replace the web console, mobile recorder, and browser favicon logos with the same green circular emblem used by the desktop recorder client.
- Make `transcript:read` (raw recording and transcript access) an independent optional permission instead of being automatically forced whenever `memory:read` is enabled.
- Improve online update detection reliability by reducing the GitHub releases query to `per_page=10` and raising the metadata timeout to 15 seconds.

## [1.5.11] - 2026-12-11

- Shorten the default voice-summary quiet settle buffer from 5 minutes to 1 minute, and count only transcribed segments with more than 2 non-punctuation characters as active speech so short fillers or noise do not keep delaying organization.
- Update default memory and context organization rules to refer to the owner in the first person ("我") instead of "用户", and avoid creating tasks or decisions from non-conversational voice dictation or Agent commands.

## [1.5.10] - 2026-12-11

- Keep a task hidden across the timeline, task list, and recording card when the organized fact and extracted task share recording evidence. Search and restore still work.
- Show inferred scene labels on organized recordings, including work chats, meetings, small talk, family conversations, and arguments.
- Fix online update detection on Windows: select the backend package by exact name so firmware ZIPs in a release are never mistaken for it.

## [1.5.9] - 2026-12-11

- Let memory cards use the available page width and give each memory type its own label color.
- Use one layout for recordings and other memories. Recording headings show the type, device, and title on one line when space allows.
- Hide individual entries from journal lists and restore them from the Hidden menu. Hidden entries remain searchable, and visibility preferences are saved per account.

## [1.5.8] - 2026-12-11

- Show one latest organized summary per Agent conversation in the timeline and conversation list. Open a conversation to browse its earlier summaries, including project conversations from older clients.
- Accept conversation reports without a title and return a format warning. Use stable session IDs when available and let the organizer match reports with missing session metadata when the evidence supports it.
- Show model-written summaries in the journal and project history. Backfill older Agent records in batches and keep original reports available for review.

## [1.5.7] - 2026-12-11

- Show Agent sources and project names together in timeline cards, with direct links to their collections and access to the supporting facts.
- Make outstanding tasks easier to scan with due dates and overdue indicators. Show the latest update per project and add quick access to recordings and items awaiting review.

## [1.5.6] - 2026-12-11

- Write WorkBuddy’s desktop configuration to `~/.workbuddy/mcp.json` with the Streamable HTTP transport.
- Resolve user-level MCP configuration for installed TRAE editions, Claude Desktop MSIX on Windows, and supported VS Code and Copilot variants. Honor configuration directory overrides for supported command-line clients.
- Preserve unrelated DeepSeek Harness servers and accept configuration files with a UTF-8 byte-order mark.
- Reconfigure from the console and keep the previous token valid until the new configuration and Skill are written.

## [1.5.5] - 2026-12-11

- Configure how many days of local history each Agent connection should backfill. The default is 30 days. The console shows the latest accepted report.
- Use one `cursor` / `next_cursor` convention for MCP pagination and incremental changes. HTTP APIs keep their existing pagination.
- Refresh cached Agent instructions when built-in rules change. Use shared backfill guidance for authorized workspaces and sessions, with an English entry in the MCP handshake.
- Deduplicate retried historical reports with explicit event times and merge highly similar reports of the same event during organization.

## [1.5.4] - 2026-12-11

- First connection now reads on demand: only connections with `admin` receive a one-time baseline full sync, while other Agents query just what the current task needs.
- Connections with write scopes get a separate one-time `initial_history_backfill` task that lists a 30-day window and asks the Agent to report missing items completed in the past.
- Confirm a finished history backfill with `ack_sync_status(mode='initial_history_backfill')`; the Agent instructions now state the scheduled-sync acknowledgement explicitly.
- Show per-connection "on demand" / "backfill pending" sync status in the console, and migrate existing databases so already acknowledged backfills are not re-requested.

## [1.5.3] - 2026-12-11

- Rename an external Agent connection without rotating its token; the rename keeps its sync policy and existing record ownership, and rejects names already in use.
- Deleting a connection now removes only the client config entry that actually holds that token, and fully removes connections that own no history instead of leaving revoked entries behind.
- Show the scheduled-sync cleanup action when an Agent loses `work:write`, and let it confirm the local task is disabled without regaining write access.
- Clean up revoked local MCP connections that own no history when upgrading older databases.

## [1.5.2] - 2026-12-11

- Search both corrected and original transcripts from MCP, with the same results as the journal and the original wording preserved.
- Include visible project to-dos in handoffs and expose historical work projects and non-project Agent conversations through MCP.
- Publish backend packages independently of the recording clients.

## [1.5.1] - 2026-12-11

- Match recording filters against the devices associated with an organized memory.
- Open the original transcript in a single detail view. Show the latest lines first, load earlier pages on demand, and keep audio, corrections, and speaker labeling available.
- Limit the transcript fallback for older memories to their known recording sources.

## [1.5.0] - 2026-12-11

- Stack each connection's controls vertically in the External Agent integration table so the action buttons no longer wrap awkwardly.
- Expose the timeline type filter as a row of one-click chips in place of the suggested tag row, keeping the active type highlighted.
- Show organized memories first on Recording sources and Audio transcripts; expand a record to load its raw recording transcript on demand instead of listing raw segments up front.
- Filter the organized recording timeline by recording source on the server so the device selector narrows the history correctly.

## [1.4.0] - 2026-12-11

- Browse a continuous, newest-first journal or recording timeline. Filter by date, type, keyword, topic, person, or recording source as appropriate.
- Group reports by Agent and preview the five most recent projects or conversations. Open a group to see every topic, then browse its history by occurrence time.
- Separate non-project Agent conversations from audio transcripts. The organizing model can recognize recurring conversation topics from verbatim evidence, and older reports without a reliable classification remain accessible.
- Order project cards and update histories by occurrence time, including late reports and merged projects.

## [1.3.0] - 2026-12-11

- Reorganize the memory library around Overview, Timeline, sources, and content types. Show saved notes immediately and open citations at the exact fact or transcript.
- Add a review queue for inferred tasks, transcript corrections, and relationships. Publish high-confidence facts with direct evidence and an edit entry. Preserve original transcripts and use confirmed corrections when organizing future records.
- Suggest likely duplicate projects across Agent reports and recordings. Show evidence from both sides and support undo from review history.
- Simplify the console overview around Agent sync, transcription, audio sources, and voiceprints. Put capture settings alongside devices and move model settings for organizing and Q&A into the memory library.

## [1.2.1] - 2026-12-10

- Use the Agent's reported completion time to select the current status of the same task, even when reports arrive out of order.
- Organize large structured reports in batches and preserve reported event times, due dates, and topic keys.
- Open the local console without a password by default. Password authentication can be enabled from System settings.

## [1.2.0] - 2026-12-10

### Changed
- Unified ingestion: every report (structured `items` or free `text`) is stored as a pending material and organized by the configured LLM; facts are proposed and normalized instead of written directly.
- `get_evidence` now returns only the source snippets of facts the caller may read; mixed materials are redacted, closing a cross-category / cross-sensitive leak.
- A conflicting report no longer downgrades a confirmed fact; it is marked `conflict_of` for review. The latest state is always decided by the latest event (completion) time, not submission time.
- Agent permissions are presented as four roles (report-only / read-only / collaborate / admin) with per-category granularity and separate sensitive consent.
- Console access now requires a password (PBKDF2 + HMAC session); automatic backups run every 12 hours; deleting more than 10 records at once requires re-entering the password.
- Deleting a connection now reads "删除": the device can no longer connect, its reported records are kept, and a new token must be generated.

### Added
- Semantic dedup/merge: similar facts auto-merge (>=0.86), ambiguous pairs wait for owner confirmation in the memory page (0.55-0.86), and confirmed pairs auto-merge future similar facts.
- The organizing model now tags each fact's sensitivity; sensitive facts require the token's `sensitive:write` and are never stored as normal.
- Customizable material-organizing rules with "restore repository rules".
- Token reveal ("eye") on the connections page; orphan-token cleanup; connection verification; per-category sync baseline refresh after permission expansion.
- `_locket_update` carries reporting guidance so agents learn policy and rule changes without manual re-notification.
- Optional memory-database encryption (SQLCipher) with capability detection; runs on plain SQLite until `sqlcipher3-binary` is installed, then `locket db encrypt` enables it.

### Fixed
- One-click connection formats for WorkBuddy (`~/.codebuddy/mcp.json`), OpenClaw (`mcp.servers` + `transport`), DeepSeek Harness (`cordis.patch.yml` insert array), Claude Desktop remote (`mcp-remote`) and Codex local (stdio command/env).
- False supersede of complementary notes sharing a topic; permission laundering through the organizer; rotate privilege escalation; `apply_local` partial-failure rollback; orphan tokens; cross-client token deletion.

## [1.1.5] - 2026-12-10

- Review category permissions, sensitive data access, and sync settings before writing one-click Agent configuration.
- Show transcript access separately and reflect the permission that reading daily memories also grants transcript access.
- Refresh the bilingual default prompt when permissions or sync settings change. The shorter prompt asks the Agent to verify its identity and retrieve the current policy from MCP.

## [1.1.4] - 2026-12-10

- Guide agents to start authorized sync from the connection dialog. The onboarding message verifies the connection identity and follows the initial, per-turn, and scheduled sync policies returned by MCP.
- Keep scheduled setup pending when the client cannot create a task. Confirm initial sync or scheduling only after the corresponding work succeeds.

## [1.1.3] - 2026-12-10

- Let the macOS and Windows recorders download updates during recording. Installation waits for the final audio to be saved and stops if saving fails.
- Show when all recordings have reached the backend, and distinguish pending recordings from failed recordings kept on the device.
- Show the voiceprint indicator beside its heading only during capture. Move the language switch to the far right and keep backend update progress visible during restarts.

## [1.1.2] - 2026-12-10

- Show a copyable MCP verification message after guided or one-click Agent setup. One `get_my_permissions` call returns the current instructions and pending sync actions.
- Align generated Agent instructions, MCP tool discovery, and sync guidance with the token's category, management, deletion, and sensitive permissions.
- Revalidate stdio MCP tokens on every call so permission changes and revocations take effect in open sessions.

## [1.1.1] - 2026-12-10

- Fix native backend updates by creating a SQLite snapshot before replacing program files. If the snapshot fails, the updater stops before replacing those files.

## [1.1.0] - 2026-12-10

- Introduce the `Materials -> Facts -> Evidence` cross-agent context layer (`ctx_*` tables, Schema v20 with automatic backup and migration, and `locket context reset`).
- Replace the fragmented MCP toolset with focused context and evidence tools (`report`, `query_facts`, `resolve_entity`, `get_evidence`, `get_handoff`, `list_changes`, `confirm_fact`, `update_fact`, `delete_fact`), alongside transcript, status, and admin tools.
- Enforce explicit `sensitive:write`, `sensitive:read`, and `sensitive:edit` agent permissions and restrict fact confirmation and entity merging to `admin`/owner tokens.
- Enhance `ContextOrganizer` with active entity injection, non-destructive entity attribute merging, and unconfirmed alias proposals; upgrade `MemoryAgent` Q&A (`ask`) to query `ctx_facts` and attach `[ctx:<id>]` citations.
- Cut the Web UI over to `#/journal/context` (Facts & Evidence, Project Handoff, Entities & Merge, Metrics, pending/failed material queue status & retry, uncollapsed sensitive facts), `#/journal/ask`, and `#/journal/timeline`; retire 9 legacy journal views with automatic hash redirects and update Quick Note to report directly to `/api/admin/context/report`.

## [1.0.26] - 2026-12-10

- Release the updater lock before returning cached status. A skipped background version check no longer blocks the console status and remote update checks.
- Load System & Data settings independently of update and autostart status, and allow retrying an unavailable update status.
- Bound GitHub update metadata requests and explain backend check timeouts in the desktop recorder.
- Preserve macOS installation paths containing shell metacharacters during recorder updates and test the update helper with packaged Electron on macOS and Windows.

## [1.0.25] - 2026-12-10

- Fix desktop incremental updates that failed with `Invalid package` on macOS and Windows when Electron treated the temporary download path as an ASAR archive before it was written.
- Write Windows update helpers with a UTF-8 BOM so Windows PowerShell can read installation paths containing accented or Chinese characters.
- Use a new recorder update manifest so older clients use the full installer once and install the corrected updater.
- Show a copyable recovery command and a link to the official macOS or Windows installation script when the in-app update fails.

## [1.0.22] - 2026-12-09

- Document current user workflows and platform boundaries in both repository READMEs and the new capabilities guide. Update the desktop guide to match one-time pairing links.
- Keep recording retries idempotent when the server corrects a device clock. Use the original capture timestamp to identify retries and the corrected time for storage.
- Stop browser voiceprint capture when leaving the voiceprint page while preserving the form draft. Restore playback of historical recordings used for enrollment.
- Restrict update cancellation to the phase before file replacement. Restore the installed files if a rollback fails mid-copy, and refresh installed Skills and active MCP sessions after a successful rollback.

- Make the web console and memory journal feel faster: skeleton placeholders while data loads, keep the current view alive when switching tabs, scroll back to the top on navigation, apply high-frequency toggles immediately, and stop refetching everything on every status push.
- Simplify the web console and memory journal: four key numbers on the overview, one list-style navigation shared by both, toggle switches for on/off settings, network access configured in a single place, the agent integration page reduced to existing connections with "Add connection" in a drawer, and one look for collapsible sections and empty lists. Memory cards clamp long text with an expand toggle and keep "Original / Edit" visible with the rest in a "More" menu, the memory inspector keeps its save buttons pinned, and search filters collapse into one row.
- Polish the web look: readable accent text in light and dark themes, one small-text size, table headers with a background and row hover, 150 ms transitions for dialogs, drawers, banners and toasts, hover states on clickable cards, and a favicon with page descriptions.

- Unify the API contract across web, desktop, phone and MCP: stable error codes with `retry` and `X-Locket-Retry`, recording status fields (`version`, `paused_reason`, `source_name`, `server_time`, `timezone`), shared pagination (`limit` / `offset` / `has_more` / `next_offset`, MCP included) and user-timezone ISO 8601 timestamps.
- Return runtime messages in the requested language: MCP `lang` and `Accept-Language`, recording-channel errors in Chinese or English, error-code based translations in the web console, and `Accept-Language` on every desktop and phone request.
- Unify wording and navigation: `docs/GLOSSARY.md` and `docs/API_CONTRACT.md`, one navigation source for sidebar, command palette and tabs, "Remove / Move to Trash / Delete permanently" for deletions, consistent microphone status and organize button wording, and a shared `danger-ghost` button style.
- Serve voiceprint reading text and ASR language recommendations from the backend (`GET /api/recordings/voice-sample`, `GET /api/admin/asr/recommend`) so the web console and desktop client no longer hardcode them.
- Return `502 upstream_error` from `POST /api/admin/ask` when the model call fails instead of a 200 answer containing the failure text. The streaming endpoint already emitted an error event.
- Page source details by the raw fetched count so "Load more" no longer re-fetches records it already has.
- Prevent repeated submissions on the semantic search switch and download, phone QR code and general settings save, and confirm before closing unsaved edits in the memory inspector, project editor and connection permissions dialog.
- Ignore stale responses when filters or selection change in commitments, projects and the memory inspector, and validate numeric inputs before submitting.
- Count audio dropped by the built-in microphone when transcription cannot keep up, and show the dropped seconds in `locket doctor` and the console capture settings.
- Add transcription backlog, version update and pending voiceprint checks to `locket doctor`, and an "Open log folder" entry to the desktop client.
- Keep a reconnected device registered when its previous connection is closed afterwards, so model and wake-word changes still reach the live connection.
- Retry SQLite writes with backoff when another process holds the write lock instead of failing immediately.
- Add the `revert_memory` MCP tool so an agent can undo its own edit using an entry from `get_memory_history` (same permission as `update_memory`).
- Reduce console status push overhead: the models folder is no longer scanned unless a model is downloading, and concurrent status streams share one snapshot.
- Desktop recorder explains microphone failures by cause (permission denied, no device, device in use, interrupted) and no longer reports a slow-starting local server as unsupported.
- Stop showing the "Live status disconnected" badge while fallback polling still delivers status.
- Delete recording upload receipts older than 30 days during the scheduled purge (schema v18) instead of keeping every receipt forever. Retention counts from the moment a receipt was written, so late uploads of offline recordings are still recognised.
- Keep a snapshot of the previous files after an online update (`.locket-rollback/`, last two kept) and add a one-click rollback in the console; updates can be cancelled while downloading or before files are replaced, interrupted downloads resume from where they stopped, and an update now aborts if the pre-update data backup fails.
- Accept recording clips of up to 60 seconds (was 15). The desktop recorder now cuts a clip every 30 seconds while online and every 60 seconds while offline, and allows 180 seconds for an upload to finish.
- Let the desktop recorder choose how long it caches recordings while the server is unreachable (15 minutes, 1 hour or 3 hours; 1 hour by default). It warns at 80% of the cache, stops recording when the cache is full, and still writes the clip being recorded so no audio is lost.
- Timestamp desktop clips with a monotonic clock that re-anchors after the system clock changes or the machine wakes from sleep, and send the device's current time (`Device-Now-Ms`) so the server can correct a device clock that is off by more than a minute.
- Keep every version of a memory's edit history instead of only the latest 20, and stop deleting recordings whose transcription failed after the audio retention period: they have no text, so the audio is kept until the user deletes it.

- Surface saved recordings with failed transcriptions and let the owner retry them. Show recent organization failures in the console.
- Restore and validate a SQLite backup in a fresh data directory, and guide new users through recording, organizing and finding their first memory.

- Mobile recording keeps a bounded local queue and retries short-outage recordings with the original ID and capture time.
- Phone and desktop distinguish microphone pause, server reception pause and offline recording. Recording and pairing errors carry stable codes across clients.

- Preserve the transcription worker after per-clip failures and expose its health.
- Move range-deleted transcripts and daily memories into trash, protect long-term profiles and agent activity, and retain pending voice samples until review.
- Use authenticated recording identities and scopes, stop invalid phone sessions, and report offline audio gaps and console connection failures.
- Flush pending desktop audio before a normal exit or client update, isolate failed uploads, and fetch release checksums directly from GitHub.

## [1.0.21] - 2026-12-09

- Add incremental `app.asar` delta self-updates (~150 KB, with automatic full-package fallback when the Electron runtime version changes) plus 6-connection parallel `HTTP Range` downloads with real-time progress display across Desktop Recorder (`desktop/src/updater.cjs`) and `install-recorder.sh` / `install-recorder.ps1`.
- Publish `recorder-locket-app.asar`, `recorder-locket-manifest.json`, and `locket-{tag}-manifest.json` in GitHub Releases and expand `/downloads/{filename}` to serve incremental assets and respect configured download mirrors.
- Add file-level SHA-256 diffing (`all` / `core` / `rules`) in `UpdateManager`, enabling restart-free hot updates for rules and installed local Skills (`refresh_installed_skills`) alongside core-code-only updates.
- Make local Desktop Recorder setup bypass system proxies on loopback requests, auto-clear stale browser tokens on loopback 401s, provide a one-click local console button when token auth is enabled, and default console access ON for local pairing links.
- Revamp Web Console Agents Quick Connect into 3 columns (Local AI Platforms, Remote Terminal AI, Personal Agents), replace configured local actions with a single 「撤销」 button (`POST /api/admin/connections/remove_local` removing the `locket` MCP entry safely with backup, revoking tokens, and cleaning unshared Skills), and show in-modal configs + agent auto-setup prompts.
- Include `allowed_tools` in `compute_policy_version`, piggyback self-contained `_locket_update` payloads across tool responses (including list-returning tools), and push `notifications/tools/list_changed` + `resources/updated` to active MCP sessions (`McpNotifier`).

## [1.0.20] - 2026-12-09

- Add on-demand self-update support to Desktop Recorder (`desktop/src/updater.cjs`) with SHA-256 verification and mirror fallback across macOS (`.app` atomic swap with rollback), Windows (silent installer & portable `.zip` rollback swap), and Linux (`.tar.gz`), keeping zero background update probes.
- Allow admin-authorized Desktop Recorder clients (local `console: true` or remote `console_token`) to check and trigger updates on both local and remote Locket backends (`/api/admin/update/check`, `/api/admin/update/apply`, `/api/admin/update`) with active-only restart polling and clean fallback guidance for Docker or unprivileged clients.

## [1.0.19] - 2026-12-09

- Upgrade Desktop Recorder to a lightweight dual-mode flow (Local Service auto-detection/auto-start/install-confirmation with default Web Console access vs. Remote one-time pairing link only), removing JSON config file import/download from both Desktop and Web Console, adding a lightweight cross-platform system tray, Linux packaging, and global `locket` CLI shims with install-time mirror fallback in `install.sh` / `install.ps1`.
- Add cross-platform local AI client auto-detection and safe atomic MCP + Skill installation (`WorkBuddy`, `Codex`, `Claude Code`, `Claude Desktop`, `Kiro`, `Antigravity`, `Gemini CLI`, `DeepSeek Harness`, `Hermes`, `OpenClaw`, `Cursor`, `VS Code`, `Windsurf`, `Trae`, `Cherry Studio`), while keeping universal one-click MCP setup for online Agents (`Muse`, `Xiaodou`, `Doubao Work`, `Other`).
- Add on-demand adaptive mirror resolution (strictly triggered during install, model download, or update checks with zero background probes) across ASR, semantic embeddings, speaker CAM++, MeloTTS, and GitHub updates.
- Add language-first adaptive ASR recommendations (`SenseVoiceSmall-int8` vs `faster-whisper`) and paste-key-ready LLM configuration with automatic Ollama local model detection.
- Add Web UI 3-scenario onboarding card, actionable TopBar/Overview mic controls, persistent login option, inline network quick-enable, Journal sidebar grouping, and `locket doctor` / Console diagnostics.

## [1.0.18] - 2026-12-09

- Restructure the Console Voice tab into four distinct voiceprint enrollment method cards (Mac/Windows desktop client, Xiaozhi/ESP32 hold-to-record, Transcript >15-character sentence enrollment with a direct jump button, and Browser Mic / historical recording backfill) with live connected-device badges.
- Support direct deep-linking (`#/journal/timeline?section=transcript&enroll=1`) from the Voice tab so the Raw Transcripts section automatically expands, scrolls into view, and pre-enables speaker labeling with voiceprint enrollment checked.
- Clarify each saved voiceprint sample in the samples table with explicit enrollment method (`录入方式`) and applicable source/device type (`适用来源`) badges.
- Update ESP32-S3 Xingzhi Cube firmware (`firmware/esp32s3-xingzhi-cube-1.54tft-wifi/locket-recorder.bin`, verified via `SHA256SUMS`) to support holding the `+` button for 1.5s to record and submit voiceprint samples to `POST /xiaozhi/recording/voice-sample` with offline queuing.

## [1.0.17] - 2026-12-08

- Reduce conversation fragmentation during periodic summarization: raise `settle` wait buffer to 5 minutes and window `max_chars` to 50,000, compare new windows against recent same-source unedited summaries, and let the LLM merge continuations or split scene boundaries.
- Auto-login to Admin Console from remote desktop clients by passing `console_token` in the URL hash (stripped cleanly on load) and upgrading `desktop-console` tokens to full `owner` permissions so External Agents and system settings work identically to local access.
- Include active Mac and Windows desktop recorders alongside ESP32/Xiaozhi devices on the Console Voice tab, add a clear 3-way enrollment guide, and highlight >15-character transcript sentences for direct voiceprint enrollment.
- Add device-initiated voiceprint recording with a pending confirmation queue (Schema v17 `pending_voiceprints`): Mac/Windows client `录制声纹` button & upload (`POST /api/recordings/voice-sample`), ESP32/Xiaozhi long-press WebSocket (`voice_sample`) & HTTP adaptation (`docs/esp32-voice-capture-protocol.md`), inline WAV preview playback, and confirm/assign owner (`本人` / `其他人`) or dismiss controls in Console.

## [1.0.16] - 2026-12-08

- Unify one-time pairing links across local, LAN, and public desktop recorders: local mode now issues a real recording token (`via="local"`) so local clients register consistently in the console.
- Simplify the paired desktop recorder UI: hide pairing/config controls once authorized, show live `已连接` / `未连接` status via periodic `/api/recordings/status` heartbeat checks, and add a top-right `重新授权` action.
- Automatically hand off and disable the backend's built-in microphone when a local desktop recorder is connected (shown as `已启用本地客户端` in Console).
- Show per-device access type (`本机` / `局域网` / `Tailscale` / `公网`), live connection state (`已连接` / `未连接`), and test verification state (`测试通过` / `待连接测试`) in the Console device list, and exclude desktop recorder tokens from the External Agents table.

## [1.0.15] - 2026-12-08

- Add one-line CLI recorder installers (`install-recorder.sh` for macOS and `install-recorder.ps1` for Windows) with SHA-256 verification and put browser downloads behind a secondary disclosure with security-prompt guidance.
- Add one-click local access token protection (`POST /api/admin/access/enable_protection`) so owner tokens can be generated and signed in directly from the local console.
- Add 10-minute single-use desktop pairing links (Schema v16 `desktop_pairing_links`, server pairing endpoints, console link generator, and Electron recorder pairing input) while keeping `.locket.json` download/import as an option.
- Isolate per-connection MCP token environment variables (`LOCKET_TOKEN_<NAME>`) and add principal identity verification hints so multiple Agents on one machine do not collide.

## [1.0.14] - 2026-12-08

- Unify the desktop recorder setup selector to always present Local, LAN, and Public (including Tailscale Funnel) modes, with inline enablement for LAN, token protection, automatic Tailscale Funnel setup, and custom public HTTPS addresses.

## [1.0.13] - 2026-12-08

- Remove raw stage badges from project board cards, hide redundant status badges on single-status tabs, localize stage labels in project detail/timeline views, normalize client display names on origin pills, and standardize canonical stage values in MCP/Skill guidance.

## [1.0.12] - 2026-12-08

- Publish a per-user Windows recorder installer with Simplified Chinese and English setup, desktop and Start menu shortcuts, and standard Windows uninstall support. Keep a portable ZIP available.

## [1.0.7] - 2026-12-08

- Group project reporting agents by device in color-coded badges and show the latest project report and next step on a compact board card.

## [1.0.6] - 2026-12-08

- Temporarily release the local server microphone during desktop recording and restore its configured state when recording ends. Remote recording connections leave the server microphone alone.

## [1.0.5] - 2026-12-08

- Package the Windows recorder as a standard ZIP and verify that Windows Explorer can find the executable at the root.
- Add a language switch to the desktop recorder with Chinese and English interface translations.

## [1.0.4] - 2026-12-08

- Keep the update page open during service downtime. Show a countdown to the next readiness check and reload after the upgraded backend responds.
- On Windows, wait for the old service to exit before syncing dependencies without sending it a termination signal.

## [1.0.3] - 2026-12-08

- Defer loading the Opus codec until a device needs it. Give the desktop recorder more time to await a first local backend startup and stop a managed process that never becomes ready.

## [1.0.2] - 2026-12-08

- Add native desktop recorders for macOS and Windows with explicit microphone activation, background recording, and retryable uploads. The recorder can reuse a local server or install the latest verified backend release. Remote recorders import narrowly scoped credentials.
- Add a separate custom HTTPS access option for Agents, phone capture and device pairing. Publishing a custom origin requires token authentication.
- Move the default topic of project-linked memories when projects merge and restore it on undo, while retaining unrelated tags.
- Relicense the Locket project under Apache-2.0 and retain third-party notices.

## [1.0.1] - 2026-12-08

- Choose which project to keep when accepting a duplicate suggestion. Merge history supports undo, including reports matched to the restored project while it was merged.
- Set a board display name without changing Agent matching. The board labels the reporting sources and device platforms it can identify.
- Topic cards show a one-line preview and expand to show related memories. Remove a topic label or move its tagged memories to Trash directly from the card.
- When the memory organization model is configured, review the long-term profile and commitments every six hours using recent memories and Agent reports. Commitment suggestions include links to the evidence and preserve manually recorded status.
- Rename the Journal to Memory Library.

### Added

- **Initial full sync -> incremental sync for first-time MCP Agents.** First-time Agents (`sync_policy.sync_mode == "initial_full"`, `pending_actions` includes `initial_full_sync`, or `_locket_update` on first normal tool call) perform a one-time baseline full sync strictly within their authorized read/write categories, confirm via `ack_sync_status(mode="initial_full", initial_sync_completed=True)`, and automatically transition to configured incremental sync (`sync_policy.recommended_since`, turn sync, scheduled digest catch-up, auto profile reporting).
- **Database schema version 13.** Adds `initial_sync_completed_at` and `initial_sync_scopes_json` tracking columns to `agent_sync_configs`, plus corresponding status badges (`待首次全量同步` / `增量同步中`) in the Agents & tokens console view.

### Changed

- Updated `README.md`, `README.zh-CN.md`, `CHANGELOG.md`, `docs/PRIVACY*.md`, and `skills/locket/SKILL.md` with complete v1.0.0 feature & platform support matrices and the two-stage MCP sync protocol.

## [1.0.0] - 2026-12-08

First formal release after Kiroween 2026: multi-agent work & profile hub, live MCP policy push, cross-platform online updater, hardened privacy & project matching, and ESP32/Docker enhancements.

### Added

- **Cross-platform release & online auto-updater.** Automated GitHub Actions workflow (`release.yml`) builds `web-ui`, runs the full test suite, and publishes signed SHA-256 `locket-vX.Y.Z.tar.gz` / `.zip` releases. Native installs (Windows, macOS, Linux) receive update badges in the console header and System page with one-click SHA-256-verified auto-update and automatic database backup/rollback while preserving `data/`, `locket.toml`, `.env`, `.venv/`, and local models; Docker installs display copyable upgrade commands. Includes opt-out toggle and optional GitHub download mirror prefix (`[updates]`).
- **Multi-agent work & structured profile hub.** Granular category permissions (`profile`, `work`, `commitments`, `memory`, `transcript` read/write plus `delete:own` vs `admin` + `delete:any`), `get_handoff_context`, `report_work_progress` (strict event-time state replay by `occurred_at`), `report_user_profile` (with owner-verification locks and conflict resolution), project merging, and a dedicated Projects / Profile console view.
- **Dynamic MCP policy push & auto-discovery.** Console global instructions (`app_kv`), per-agent prompts, and sync policies (`sync_on_turn`, `sync_scheduled`, `sync_profile_auto`) compute a deterministic `policy_version`; changes trigger piggybacked `_locket_update` notices, `pending_actions` diffs (`configure_schedule`, `update_schedule`, `disable_schedule`), MCP resources (`locket://instructions/{lang}`, `locket://policy/{lang}`), and the `locket_rules` prompt without regenerating tokens or re-pasting prompts.
- **All-client & universal MCP setup.** Tailored setup generators for 15+ clients (Kiro, Claude Code, Cursor, VS Code, Codex, Antigravity, WorkBuddy, Doubao Work, Xiaodou, Muse, OpenClaw, Windsurf, Trae, Gemini CLI, Cherry Studio) plus universal HTTP & stdio MCP guides.
- **Activity log across AI clients.** MCP tools `log_activity`, `find_activity` and `get_timeline` record what you finished in an AI client, where to resume and what's next. A portable Agent Skill (`skills/locket/SKILL.md`) tells Kiro, Claude Code, Codex and other clients when to log and what never to log. Activities show on the console's Memories page.
- **Memory corrections.** You (in the console) and agents with `write` scope (MCP `update_memory`) can edit summaries, conversations, observations, profiles and activities. Each edit stores who, when, why and the previous version; `get_memory_history` and the console's edit history can restore any version.
- **Semantic search.** A local multilingual embedding model (`paraphrase-multilingual-MiniLM-L12-v2` via fastembed, about 220 MB) is downloaded in the background and indexes new and edited memories. Searches with a query merge keyword and semantic results with reciprocal rank fusion, across languages.
- **Background service.** `locket service install|uninstall|start|stop|status` registers Locket to start at login: a LaunchAgent on macOS, a logon task without a window on Windows, a systemd user unit on Linux.
- **One-line install.** `install.sh` (macOS, Linux) and `install.ps1` (Windows) install uv, download Locket without git, install dependencies, offer the mainland China model mirror, and optionally set up the background service.
- **MCP connection manager & per-input pause / overlap merge.** Create any number of agent connections across localhost, LAN, Tailscale Serve/Funnel, or custom HTTPS tunnels; pause individual inputs (`pause_listening`); auto-merge duplicate transcripts across simultaneous inputs (`heard_by`).
- **ESP32 management & Docker host pairing.** Dedicated device management view with offline cache limit control (`ESP32_CACHE_MAX_MINUTES`), per-device connection method badges, voiceprint capture isolation, and Docker host LAN / public HTTPS setup support.

### Changed

- **Safer capture & storage defaults.** Laptop microphone auto-start is now opt-in (`sources.mic.auto_start = false`) and local ASR models are downloaded on demand from the Speech Recognition page rather than eagerly on first launch. Server-side redaction scrubs tokens/secrets/long code blocks before storing MCP writes, and repository fingerprint normalization avoids duplicate projects.
- **Database schema upgrades through v12.** Added `memory_edits`, `memory_vectors`, `commitment_states`, `heard_by`, `work_projects`, `work_updates`, `user_profile_facts`, `agent_sync_configs`, `app_kv`, and `project_merge_suggestions` with automatic pre-migration backups in `data/backups/`.
- **Delete is a separate scope (`delete:own` / `delete:any`).** `write` tokens can no longer delete records unless `delete:own` (or `admin` + `delete:any`) is granted.
- **Compact `get_handoff_context` & incremental sync cursor.** Returns deduplicated `sync_policy`, compact capability matrix, `recommended_since` lookback window, and standardized `event_id` conventions.

## [0.1.0] - 2026-12-04

First public version, submitted to Kiroween 2026: local transcription with faster-whisper, speaker labels from your voiceprint, memory organization with cloud or local LLMs, MCP over stdio and HTTP with per-agent tokens, the admin console with one-click agent setup (Kiro, Cursor, VS Code links; Claude Code, Codex commands), phone and xiaozhi ESP32 inputs, Tailscale access, English and Chinese UI, Docker.

[Unreleased]: https://github.com/gyf2026/locket/compare/v1.7.12...HEAD
[1.7.12]: https://github.com/gyf2026/locket/compare/v1.7.11...v1.7.12
[1.7.11]: https://github.com/gyf2026/locket/compare/v1.7.10...v1.7.11
[1.7.7]: https://github.com/gyf2026/locket/compare/v1.7.6...v1.7.7
[1.7.6]: https://github.com/gyf2026/locket/compare/v1.7.5...v1.7.6
[1.7.5]: https://github.com/gyf2026/locket/compare/v1.7.4...v1.7.5
[1.7.4]: https://github.com/gyf2026/locket/compare/v1.7.3...v1.7.4
[1.7.3]: https://github.com/gyf2026/locket/compare/v1.7.1...v1.7.3
[1.7.1]: https://github.com/gyf2026/locket/compare/v1.7.0...v1.7.1
[1.7.0]: https://github.com/gyf2026/locket/compare/v1.6.4...v1.7.0
[1.5.10]: https://github.com/gyf2026/locket/compare/v1.5.9...v1.5.10
[1.5.9]: https://github.com/gyf2026/locket/compare/v1.5.8...v1.5.9
[1.5.8]: https://github.com/gyf2026/locket/compare/v1.5.7...v1.5.8
[1.5.7]: https://github.com/gyf2026/locket/compare/v1.5.6...v1.5.7
[1.1.5]: https://github.com/gyf2026/locket/compare/v1.1.4...v1.1.5
[1.1.4]: https://github.com/gyf2026/locket/compare/v1.1.3...v1.1.4
[1.1.3]: https://github.com/gyf2026/locket/compare/v1.1.2...v1.1.3
[1.1.2]: https://github.com/gyf2026/locket/compare/v1.1.1...v1.1.2
[1.1.1]: https://github.com/gyf2026/locket/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/gyf2026/locket/compare/v1.0.26...v1.1.0
[1.0.26]: https://github.com/gyf2026/locket/compare/v1.0.25...v1.0.26
[1.0.25]: https://github.com/gyf2026/locket/compare/v1.0.22...v1.0.25
[1.0.22]: https://github.com/gyf2026/locket/compare/v1.0.21...v1.0.22
[1.0.21]: https://github.com/gyf2026/locket/compare/v1.0.20...v1.0.21
[1.0.20]: https://github.com/gyf2026/locket/compare/v1.0.19...v1.0.20
[1.0.19]: https://github.com/gyf2026/locket/compare/v1.0.18...v1.0.19
[1.0.18]: https://github.com/gyf2026/locket/compare/v1.0.17...v1.0.18
[1.0.17]: https://github.com/gyf2026/locket/compare/v1.0.16...v1.0.17
[1.0.16]: https://github.com/gyf2026/locket/compare/v1.0.15...v1.0.16
[1.0.15]: https://github.com/gyf2026/locket/compare/v1.0.14...v1.0.15
[1.0.14]: https://github.com/gyf2026/locket/compare/v1.0.13...v1.0.14
[1.0.13]: https://github.com/gyf2026/locket/compare/v1.0.12...v1.0.13
[1.0.12]: https://github.com/gyf2026/locket/compare/v1.0.7...v1.0.12
[1.0.7]: https://github.com/gyf2026/locket/compare/v1.0.6...v1.0.7
[1.0.6]: https://github.com/gyf2026/locket/compare/v1.0.5...v1.0.6
[1.0.5]: https://github.com/gyf2026/locket/compare/v1.0.4...v1.0.5
[1.0.4]: https://github.com/gyf2026/locket/compare/v1.0.3...v1.0.4
[1.0.3]: https://github.com/gyf2026/locket/compare/v1.0.2...v1.0.3
[1.0.2]: https://github.com/gyf2026/locket/compare/v1.0.1...v1.0.2
[1.0.1]: https://github.com/gyf2026/locket/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/gyf2026/locket/compare/a6bd892...v1.0.0
[0.1.0]: https://github.com/gyf2026/locket/tree/a6bd892
