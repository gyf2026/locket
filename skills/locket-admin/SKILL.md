---
name: locket-admin
description: Manage a user-authorized Locket server over HTTPS. Diagnose alerts and stalled summaries, retry failed materials, adjust settings and grants, and verify component, backup or upgrade status. Use ordinary MCP tools for memory and project handoffs.
---

# Locket administration

Use the owner's configured HTTPS origin and the designated Agent's Bearer secret from the client's credential store. Append `/api/admin` to the application base. All paths below are relative to that prefix. Verify TLS, disable redirects and send no console cookies. Never paste a token in a URL, prompt, log or report. Send `Authorization: Bearer <token>` on every request. For writes also send `X-Locket-Admin: 1` and JSON with `Content-Type: application/json`.

Start with `GET /management`. Check the expected name, `owner=false` and actual `scopes`. Stop on unexpected identity. The manager preset lists possible grants. Use `GET /connections/verify` for effective MCP permissions. A 401 requires a valid credential. A 403 requires checking scope or an owner action. Never substitute an owner credential or use SSH. On a missing management endpoint, check the installed version. If offline, report unreachable and the last verified state.

## First run

A deployment agent with explicit host access can follow the repository installer and check the local console and `locket doctor`. An application token alone cannot install a server. The owner creates the connection and reviews grants in Console → Features → Agents. Ordinary memory clients only need their intended categories.

1. Read `GET /settings` or MCP `get_settings` if allowed. Check `model_configured.organize`, `.summary` and `.ask` separately. A true value means a model and endpoint are configured. It does not verify credentials or connectivity. On older servers missing these fields, check task overrides with the owner.
2. If all are false, existing facts and direct to-dos still work within grants. Speech transcription needs its own ASR setup. Reports can be accepted while automatic extraction waits. Tell the owner which requested task needs a model.
3. For automatic processing, configure one default model in Console → Features → Models → Memory organization. Check task overrides if a single task fails. Use the authorized provider switch below when permitted. The owner enters new keys and approves cloud use.
4. Verify the requested result with an authorized example. A successful report receipt or a past model call cannot verify a new summary. Report what works and what still needs owner action.

## Download a summary recording

For a requested recording export, verify `admin`, `memory:read` and `transcript:read`. Find the card with MCP `get_conversation` or `GET /conversation`. Use the same authorized origin and Bearer header for `GET /conversation/audio`. For both GET requests, pass the card ID as the `id` query parameter (for example, `id=m:123`). The returned `audio_export_path` already includes the admin prefix. Save only a successful `audio/wav` response. HTTP 410 means the complete recording is unavailable. Downloading does not extend retention.

## Diagnose before changing anything

Use `GET /health` for active incidents, task status, backup time, preparation and update operations. To follow changes including recoveries, pass `after=0`, then the returned cursor while `more` is true. For a requested personal acknowledgement, send `POST /health/respond` with the current id, version and action `ack` or `snooze` with seconds. Acknowledgement leaves the fault open.

For a missing meeting summary, compare `GET /transcription/failures`, `GET /organize`, `GET /organize/failures` and the configured model in `GET /settings`. Page failures with offset. Distinguish missing audio, pending transcription, model failure and pending organization. Do not guess a material ID from a timestamp alone. Use authorized MCP evidence if needed.

For one authorized failed material, generate a unique operation_id and send `POST /organize/retry` with that ID, material_id and its version. Poll the same endpoint with only operation_id. Reuse the ID after uncertain delivery. Stop on completion, failure, lost authorization or a changed version. If still queued after a short bounded wait, report pending with the ID. Verify the requested summary separately.

## Apply only the requested change

- General settings. Send the changed fields to `POST /general` with expected_version from settings_version. Compare desired, effective and restart_needed. Re-read on conflict. Check the impact before shortening retention.
- Models and rules. Use `GET /doctor` for local diagnostics. Use probe=true only for an authorized connectivity test. With a previously authorized provider, `POST /llm/models` takes provider and `POST /llm/use` takes provider and model. Read back settings. Read `GET /context_rules` or `GET /memory_rules` before saving a rules object to the same path. Preserve unrelated overrides.
- Connections. Read `GET /connections/grants`. Show the intended permission difference. On authorization send `POST /connections/update` with name, grant_version from version and the full replacement scopes or just the changed sync_policy. Re-read the grants. Never mint a management credential. For remote OAuth MCP clients (Gemini/Claude Web), non-bounded managers can list/create/delete their own pre-registered clients via `GET/POST /oauth/clients`, `POST /oauth/clients/delete`, or MCP `list_oauth_clients`/`create_oauth_client`/`delete_oauth_client`. Final authorization still requires owner consent at `/oauth/authorize`.
- Devices. Inspect `GET /devices` and `GET /inputs`. Use the console to pair ESP32 recording firmware or a custom recorder. Keep pairing URLs and tokens private. Check for a successful audio upload separately.
- Components. Send `POST /features/prepare` with action preview and requested scenes. Explain missing packages, outbound access and restart needs. The owner starts installation. Check preparation in health, matching operation_id.
- Updates. Inspect `GET /update` and health.backup_at. Use `POST /update/check` only when an external release check is authorized. After an owner applies or rolls back, reconnect and compare operation_id, target, current_version and state. A restarting operation is pending. An error with recovery=files_restored means the attempted update failed. Check the running version again.

For owner-only steps such as initial cloud consent, key entry, component installation, backup download or applying an upgrade, give the owner the specific console action and resume by reading its result. A confirm flag cannot replace owner authentication. Never restore a backup over live data. If the schema changed, preserve the database and have the owner verify a matching backup in a new directory.

Report the observed impact, action taken, evidence of recovery and anything still pending. Omit raw records and credentials.
