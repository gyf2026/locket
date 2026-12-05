# Changelog

All notable changes to Locket are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- **Activity log across AI clients.** MCP tools `log_activity`, `find_activity` and `get_timeline` record what you finished in an AI client, where to resume and what's next. A portable Agent Skill (`skills/locket/SKILL.md`) tells Kiro, Claude Code, Codex and other clients when to log and what never to log. Activities show on the console's Memories page.
- **Memory corrections.** You (in the console) and agents with `write` scope (MCP `update_memory`) can edit summaries, conversations, observations, profiles and activities. Each edit stores who, when, why and the previous version; `get_memory_history` and the console's edit history can restore any version. The daily profile update treats corrected items as authoritative. The latest profile is now shown on the Memories page.
- **Semantic search.** A local multilingual embedding model (`paraphrase-multilingual-MiniLM-L12-v2` via fastembed, about 220 MB) is downloaded in the background and indexes new and edited memories. Searches with a query merge keyword and semantic results with reciprocal rank fusion, across languages. On by default; switch it off on the Memory organizer page or with `[search] semantic = false`.
- **Background service.** `locket service install|uninstall|start|stop|status` registers Locket to start at login: a LaunchAgent on macOS, a logon task without a window on Windows, a systemd user unit on Linux. It restarts after a crash and logs to a rotating file (`serve --log-file`). The Privacy & settings page has the same switch.
- **One-line install.** `install.sh` (macOS, Linux) and `install.ps1` (Windows) install uv, download Locket without git, install dependencies, offer the mainland China model mirror, and optionally set up the background service. Running them again upgrades and keeps data, config and keys.
- **Continuous integration** on Linux, macOS and Windows with GitHub Actions.
- **MCP connection manager.** Create any number of agent connections, each with its own scopes and network: this computer, LAN, Tailscale (private) or public (Funnel or your own tunnel). Each comes with client-specific setup (Kiro, Claude Code, Cursor, VS Code, Codex, other; adjusted for Windows, macOS and Docker) and a suggested agent prompt written for its scopes. Edit scopes, get fresh details (rotating the token) or revoke from the console, the new `locket connect` command, or MCP admin tools.

- **Per-input pause.** Every input (laptop mic, each phone and device) can be paused and resumed on its own, with pause all and resume all. A paused input's audio is dropped; phones are told and close their mic; the header shows "Partly paused" when only some are paused. MCP `pause_listening` takes an optional `source`.
- **Overlap merge.** When several inputs hear the same speech, only the more complete transcript is kept and it notes who else heard it (`heard_by`); the duplicate transcript and its audio file are deleted. On by default, with a switch and a similarity threshold in the console and `[sources.merge]` in the config. Voice commands to a xiaozhi device still work when its copy is merged away.

### Changed

- Database schema version 3 (memories gain the `activity` kind and edit metadata; new `memory_edits` and `memory_vectors` tables). Existing databases upgrade automatically on start, after a copy of the old file is saved to `data/backups/`.
- `get_day` also returns `activities`.
- The overview's pause button now pauses only the laptop mic; "pause all" pauses everything. `POST /api/admin/listening` and MCP `pause_listening` without a source now apply to all inputs (previously only the laptop mic). Database schema version 5 adds `heard_by` to transcripts.
- **Delete is now a separate `delete` scope.** Existing `write` tokens can no longer delete memories; grant `delete` on the Agents & tokens page if needed. xiaozhi device tokens get `delete` automatically (spoken deletion is still confirmed by voice). Database schema version 4 adds connection metadata to tokens.
- MCP over HTTP now works through Tailscale, LAN and public tunnels when Locket listens on this computer only. Requests were previously rejected by the Host header check (HTTP 421); every request is now checked by its token instead.

## [0.1.0] - 2026-12-04

First public version, submitted to Kiroween 2026: local transcription with faster-whisper, speaker labels from your voiceprint, memory organization with cloud or local LLMs, MCP over stdio and HTTP with per-agent tokens, the admin console with one-click agent setup (Kiro, Cursor, VS Code links; Claude Code, Codex commands), phone and xiaozhi ESP32 inputs, Tailscale access, English and Chinese UI, Docker.

[Unreleased]: https://github.com/gyf2026/locket/compare/a6bd892...HEAD
[0.1.0]: https://github.com/gyf2026/locket/tree/a6bd892
