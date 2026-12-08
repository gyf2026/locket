---
name: locket
description: Use the user's Locket memory hub through its MCP tools. Check permissions and sync_policy with get_my_permissions, load cross-client context with get_handoff_context, log structured project progress with report_work_progress (or log_activity) using true occurred_at timestamps, report user preferences with report_user_profile, and search past work with get_project_state, find_activity, get_timeline, and search_memory.
license: MIT
metadata:
  homepage: https://github.com/gyf2026/locket
---

# Locket: shared memory across AI clients

Locket is the user's personal memory hub. It holds what the user said out loud during the day (summaries, conversations, to-dos, people, a long-term profile), structured user facts/preferences, and **shared project work progress** across every AI client (`claude-code`, `codex`, `cursor`, `kiro`, `vscode`).

All tools below come from the `locket` MCP server. If they are missing, tell the user to connect Locket first (console page **Agents & tokens**, "Create and connect") and stop.

## Session start, permissions & dynamic sync discovery

1. Call `get_my_permissions` (or `get_handoff_context` with `known_policy_version`) to inspect your granted category scopes (`profile`, `work`, `commitments`, `memory`, `transcript`, `delete:own`/`delete:any`), `sync_policy`, `policy_version`, and `pending_actions`. Permissions, global rules, and sync rules can change in the console without rotating your token.
2. If any MCP tool response carries `_locket_update`, immediately call `get_my_permissions` to fetch the updated `instructions`, `sync_policy`, and `pending_actions`.
3. Call `get_handoff_context` (passing `project`, `repo`, or `path` when working in a repository) to load the authorized user profile, matched project state and chronological updates (or active projects), and optional recent memories in one shot.
4. Also use `get_current_context` or `get_profile` when you need recent audio context or category/project-filtered profile facts.

## Initial full sync -> incremental sync

Every first-time Agent connected to Locket MCP (`sync_policy.sync_mode == "initial_full"`, `sync_policy.initial_sync_required == true`, or `pending_actions` containing `initial_full_sync`) must perform **one full baseline sync strictly scoped to its granted permissions**, then transition to **incremental sync**:

1. Inspect `sync_policy.authorized_sync_scopes` (or `pending_actions[0].read_scopes` / `write_scopes` / `read_tools` / `write_tools`):
   - **Within granted `*:read` scopes**: pull a complete baseline (`profile:read` -> `get_profile`; `work:read` -> `list_projects` / `get_project_state` / `find_activity`; `commitments:read` -> `list_commitments`; `memory:read` -> `get_timeline` / `get_day` / `search_memory`; plus `get_conversation` if `transcript:read` is also granted).
   - **Within granted `*:write` scopes**: organize and backfill non-secret local workspace history/decisions (`work:write` -> `report_work_progress` with true `occurred_at`), observed lasting preferences (`profile:write` -> `report_user_profile`), or open observations (`memory:write` -> `add_observation`). Never read or upload secrets, raw source code, or verbatim chat logs.
2. Once the baseline sync completes, call `ack_sync_status(mode="initial_full", initial_sync_completed=True, cursor=<ISO8601>)` so Locket records your `initial_sync_completed_at` and baseline `last_sync_cursor`.
3. From that point onward, `sync_policy.sync_mode` switches to `"incremental"`, and subsequent syncs follow your configured `sync_policy` (`recommended_since`, `sync_on_turn`, `sync_scheduled`, `sync_profile_auto`).

## Reporting work progress

Prefer `report_work_progress` when finishing a task, reaching a meaningful checkpoint, switching tasks, ending a session, or following `sync_on_turn` / `sync_scheduled`:

| Field | What to put in it |
|---|---|
| `summary` | Concise summary of what was done and the result (<= 100 words for turn sync). Plain words, no code. |
| `project`, `repo`, `path` | Project name/slug, credential-stripped git remote URL, and **absolute workspace root path** (never put prose/branch notes in `path`; put resume notes in `where`) so cross-client updates link to the same project. |
| `stage`, `goal` | Current project stage using canonical lowercase values (`planning` \| `setup` \| `implementing` \| `testing` \| `blocked` \| `releasing` \| `released` \| `maintaining` \| `done`) — put version numbers or extra details in `summary`/`where` instead — and project goal. |
| `decisions` | List of decisions (strings or `{"key": "...", "text": "...", "supersedes": "..."}` to supersede an earlier decision). |
| `completed`, `blockers`, `resolved_blockers`, `next_steps` | Structured lists of completed items, active blockers, resolved blockers, and ordered next steps. |
| `where` | Where the user can resume: path + branch, PR, doc link, or session name. |
| `occurred_at` | **Required for accurate ordering**: ISO 8601 timestamp of when the work **actually occurred** (for backfills, use the historical event time; never pass a future time > 5 min ahead). |
| `report_kind`, `event_id`, `session_id`, `turn_id` | Use `checkpoint` (default), `turn`, `digest`, or `handoff`; supply `event_id` or `session_id`+`turn_id` for idempotent deduplication. |

For simple standalone activity notes, `log_activity` also works (`what`, `title`, `where`, `next_steps`, `started`, `ended`, `topics`). Do not log trivial exchanges twice; use `update_memory` to amend an existing memory entry.

## Reporting user profile & preferences

When `profile:write` is granted (especially if `sync_profile_auto` is enabled), report newly observed lasting preferences, workflows, constraints, tech stack, or goals via `report_user_profile`:

- Each item in `facts`: `{"category": "identity|preference|workflow|tech_stack|constraint|goal", "key": "...", "statement": "...", "confidence": 0.8, "project": "...", "evidence": "...", "observed_at": "..."}`.
- Owner-verified facts (`verified_by_owner`) are locked against silent overwrites; conflicting reports are queued for the user to resolve.

## Sync confirmation & scheduled catch-up protocol

If `sync_scheduled` is active in `sync_policy`:

1. Once your client configures its recurring schedule (e.g. at `12:00`, `18:00`), call `ack_sync_status(mode="scheduled", schedule_confirmed=True)` so the console shows the sync rule is active.
2. Do **not** rely solely on Locket records to find missed work (scheduled tasks often run in an isolated session). Instead, gather local read-only signals since `sync_policy.recommended_since` (falling back to the last 24 hours):
   - Local client active session/conversation summaries (titles/metadata only, no raw logs or secrets);
   - Each workspace's git activity (`git log --no-patch` commit titles and timestamps + credential-stripped remote URL). You can run the bundled read-only helper `scripts/collect_daily_activity.py --roots <workspace_root>... --since <recommended_since>`.
3. Compare collected local projects against `get_timeline` and `find_activity`, and backfill **only missing** progress using `report_kind="digest"`, idempotent `event_id="digest:<client>:<YYYY-MM-DD>:<project_slug>"`, and the true historical `occurred_at`.

## Never log

- secrets: API keys, tokens, passwords, private URLs with credentials;
- source code, file contents, or long excerpts from documents;
- the conversation itself, or anything said by people other than the user;
- anything the user asked you not to record, or work the user marked private.

## Finding past work & memories

- "Where did we leave off on X?": `get_handoff_context` or `get_project_state` (`project` name/slug/id), or `list_projects` to browse active projects.
- "Where did I work on X?", "What was I doing in Kiro yesterday?": `find_activity` with `query`, `project`, `since`/`until`, and `client`.
- "What did I do on Tuesday?": `get_timeline` with the date.
- Broader questions about what the user said or decided: `search_memory` with short terms and aliases in `alternatives`. Use `get_conversation` (requires `memory:read` + `transcript:read`) to verify statements against the transcript, preferring `speaker_confirmed` labels and citing evidence ID, time, and source.

## Fixing & deleting records

- If a memory is wrong, tell the user what you want to change, then call `update_memory` with only the changed fields and a short `reason`.
- Only delete (`forget`, `delete_work_update`, `delete_profile_fact`) when the user explicitly asks and confirms after you list the items. `delete:own` only deletes records created by your token; deleting another source requires `admin` + `delete:any`.
